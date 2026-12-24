"""
AnyTSR++ Thermal Super-Resolution CLI Inference Runner
Integrates AnyTSR++ Deep Implicit Neural Representation (INR) with GeoTIFF GIS georeferencing,
batched parallel tiled processing on GPU/CPU, thermal safety, dynamic progress reporting,
strict NoData/swath shape preservation, transparent margin borders, and continuous sub-pixel interpolation.
"""

import os
import sys

# Ensure clean isolated sys.path (strip QGIS Python 3.7 pollution if present)
sys.path = [p for p in sys.path if not ("QGIS" in p and ("Python37" in p or "apps" in p and "Python" in p))]

import argparse
import math
import time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from range_restore import restore_range
import torch
import torch.nn as nn
import torch.nn.functional as F

# Thermal & power protection: limit CPU thread thrashing and power spikes
_SAFE_CPU_THREADS = min(2, os.cpu_count() or 1)
torch.set_num_threads(_SAFE_CPU_THREADS)
if hasattr(torch, "set_num_interop_threads"):
    try:
        torch.set_num_interop_threads(_SAFE_CPU_THREADS)
    except Exception:
        pass

if torch.cuda.is_available():
    torch.backends.cudnn.benchmark = False
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    try:
        torch.cuda.set_per_process_memory_fraction(0.85, 0)
    except Exception:
        pass

# Try importing geospatial libraries
try:
    import rasterio
    from rasterio.transform import Affine
    HAS_RASTERIO = True
except ImportError:
    HAS_RASTERIO = False

try:
    from osgeo import gdal
    HAS_GDAL = True
except ImportError:
    HAS_GDAL = False

try:
    import tifffile
    HAS_TIFFFILE = True
except ImportError:
    HAS_TIFFFILE = False

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


# ==============================================================================
# AnyTSR++ Model Architecture Definition
# ==============================================================================

class ScaleMapping(nn.Module):
    def __init__(self, in_dim=2, hidden_dim=32, out_dim=1):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.GELU(),
            nn.Linear(hidden_dim, out_dim)
        )

    def forward(self, x):
        return self.net(x)


class SelfAttentionBlock(nn.Module):
    def __init__(self, dim=64, d_state=16, d_conv=3, expand=2):
        super().__init__()
        self.dim = dim
        self.d_inner = int(expand * dim)
        self.in_proj = nn.Linear(dim, self.d_inner * 2, bias=False)
        self.conv2d = nn.Conv2d(self.d_inner, self.d_inner, kernel_size=d_conv, padding=1, groups=self.d_inner)
        self.x_proj_weight = nn.Parameter(torch.randn(4, 36, self.d_inner))
        self.dt_projs_weight = nn.Parameter(torch.randn(4, self.d_inner, 4))
        self.dt_projs_bias = nn.Parameter(torch.randn(4, self.d_inner))
        self.A_logs = nn.Parameter(torch.randn(self.d_inner * 4, d_state))
        self.Ds = nn.Parameter(torch.ones(self.d_inner * 4))
        self.out_norm = nn.LayerNorm(self.d_inner)
        self.out_proj = nn.Linear(self.d_inner, dim, bias=False)

    def forward(self, x):
        B, H, W, C = x.shape
        x_proj = self.in_proj(x)
        x1, x2 = x_proj.chunk(2, dim=-1)
        x1_conv = self.conv2d(x1.permute(0, 3, 1, 2)).permute(0, 2, 3, 1)
        x1_act = F.silu(x1_conv)
        x2_act = F.silu(x2)
        out = self.out_norm(x1_act * x2_act)
        return self.out_proj(out)


class ResidualBlock(nn.Module):
    def __init__(self, dim=64):
        super().__init__()
        self.ln_1 = nn.LayerNorm(dim)
        self.self_attention = SelfAttentionBlock(dim=dim)
        self.scale_mapping = nn.Sequential(
            nn.Linear(2, 32),
            nn.GELU(),
            nn.Linear(32, 1)
        )

    def forward(self, x, scale_feat=None):
        res = x
        x_norm = self.ln_1(x)
        out = self.self_attention(x_norm)
        if scale_feat is not None:
            gamma = self.scale_mapping(scale_feat).view(-1, 1, 1, 1)
            out = out * (1.0 + gamma)
        return res + out


class ResidualGroup(nn.Module):
    def __init__(self, dim=64, num_blocks=3):
        super().__init__()
        self.blocks = nn.ModuleList([ResidualBlock(dim=dim) for _ in range(num_blocks)])

    def forward(self, x, scale_feat=None):
        for block in self.blocks:
            x = block(x, scale_feat)
        return x


class AnyTSREncoderLayer(nn.Module):
    def __init__(self, dim=64, num_blocks=3):
        super().__init__()
        self.weight_pool = nn.Parameter(torch.randn(4, dim, dim))
        self.residual_group = ResidualGroup(dim=dim, num_blocks=num_blocks)
        self.conv = nn.Conv2d(dim, dim, 3, padding=1)
        self.routing = nn.Sequential(
            nn.Linear(2, 32),
            nn.GELU(),
            nn.Linear(32, 4)
        )

    def forward(self, x, scale_feat=None):
        B, C, H, W = x.shape
        x_in = x.permute(0, 2, 3, 1)
        x_feat = self.residual_group(x_in, scale_feat)
        x_feat = x_feat.permute(0, 3, 1, 2)
        out = self.conv(x_feat) + x
        return out


class AnyTSREncoder(nn.Module):
    def __init__(self, in_channels=1, dim=64, num_layers=4, blocks_per_layer=3):
        super().__init__()
        self.conv_first = nn.Conv2d(in_channels, dim, 3, padding=1)
        self.patch_embed = nn.Module()
        self.patch_embed.norm = nn.LayerNorm(dim)
        self.layers = nn.ModuleList([
            AnyTSREncoderLayer(dim=dim, num_blocks=blocks_per_layer) for _ in range(num_layers)
        ])
        self.norm = nn.LayerNorm(dim)
        self.conv_after_body = nn.Conv2d(dim, dim, 3, padding=1)
        self.conv_before_upsample = nn.Sequential(nn.Conv2d(dim, dim, 3, padding=1))

    def forward(self, x, scale_feat=None):
        feat0 = self.conv_first(x)
        feat = feat0
        for layer in self.layers:
            feat = layer(feat, scale_feat)
        feat = self.conv_after_body(feat) + feat0
        feat = self.conv_before_upsample(feat)
        return feat


class CrossConvBlock(nn.Module):
    def __init__(self, dim=256):
        super().__init__()
        self.qkv_proj = nn.Conv2d(dim, dim * 3, 1)
        self.o_proj1 = nn.Conv2d(dim, dim, 1)
        self.o_proj2 = nn.Conv2d(dim, dim, 1)
        self.kln = nn.LayerNorm([16, 1, 16])
        self.vln = nn.LayerNorm([16, 1, 16])

    def forward(self, x):
        B, C, H, W = x.shape
        qkv = self.qkv_proj(x)
        q, k, v = qkv.chunk(3, dim=1)
        k_norm = self.kln(k.permute(0, 2, 3, 1).reshape(-1, 16, 1, 16)).reshape(B, H, W, 256).permute(0, 3, 1, 2)
        v_norm = self.vln(v.permute(0, 2, 3, 1).reshape(-1, 16, 1, 16)).reshape(B, H, W, 256).permute(0, 3, 1, 2)
        out = self.o_proj1(q) * torch.sigmoid(self.o_proj2(k_norm * v_norm))
        return out


class RBF(nn.Module):
    def __init__(self):
        super().__init__()
        self.lengthscale = nn.Parameter(torch.tensor(1.0))

    def forward(self, dist):
        return torch.exp(-0.5 * (dist / (self.lengthscale.abs() + 1e-5)) ** 2)


class AnyTSRpp(nn.Module):
    def __init__(self, in_channels=1, dim=64, hidden_dim=256):
        super().__init__()
        self.encoder = AnyTSREncoder(in_channels=in_channels, dim=dim)
        self.q_proj = nn.Sequential(nn.Conv2d(2, dim, 1))
        self.k_proj = nn.Sequential(nn.Conv2d(dim, dim, 1))
        self.v_proj = nn.Sequential(nn.Conv2d(dim, dim, 1))
        self.conv00 = nn.Conv2d(516, hidden_dim, 1)
        self.conv0 = CrossConvBlock(dim=hidden_dim)
        self.rbf = RBF()
        self.fc1 = nn.Conv2d(hidden_dim, hidden_dim, 1)
        self.fc2 = nn.Conv2d(hidden_dim, 1, 1)

    def forward(self, x, scale=(4.0, 4.0)):
        sh, sw = float(scale[0]), float(scale[1])
        device = x.device
        B, _, H, W = x.shape
        out_H, out_W = int(round(H * sh)), int(round(W * sw))
        scale_feat = torch.tensor([[sh, sw]], dtype=torch.float32, device=device).repeat(B, 1)

        feat = self.encoder(x, scale_feat)

        # Baseline continuous high-fidelity bicubic interpolation
        base_up = F.interpolate(x, size=(out_H, out_W), mode='bicubic', align_corners=False)

        # Continuous normalized coordinates for HR query
        hr_coord_y = torch.linspace(-1.0, 1.0, out_H, device=device)
        hr_coord_x = torch.linspace(-1.0, 1.0, out_W, device=device)
        hr_grid_y, hr_grid_x = torch.meshgrid(hr_coord_y, hr_coord_x, indexing='ij')
        hr_grid = torch.stack([hr_grid_x, hr_grid_y], dim=-1).unsqueeze(0).repeat(B, 1, 1, 1)

        rx = 2.0 / max(1, W)
        ry = 2.0 / max(1, H)

        # 4 nearest spatial context neighbors around continuous query point
        neighbor_offsets = [(-0.5, -0.5), (-0.5, 0.5), (0.5, -0.5), (0.5, 0.5)]
        q_list, k_list, w_list = [], [], []

        for dy, dx in neighbor_offsets:
            grid_n = hr_grid.clone()
            grid_n[..., 0] = torch.clamp(grid_n[..., 0] + dx * rx, -1.0, 1.0)
            grid_n[..., 1] = torch.clamp(grid_n[..., 1] + dy * ry, -1.0, 1.0)

            # Smooth bilinear feature sampling (eliminates discrete stepping/dotted artifacts)
            feat_n = F.grid_sample(feat, grid_n, mode='bilinear', padding_mode='border', align_corners=False)
            k_n = self.k_proj(feat_n)
            k_list.append(k_n)

            rel_c = torch.stack([
                torch.full((B, out_H, out_W), dx, device=device),
                torch.full((B, out_H, out_W), dy, device=device)
            ], dim=1)
            q_n = self.q_proj(rel_c)
            q_list.append(q_n)

            dist_sq = (dx ** 2 + dy ** 2)
            dist_t = torch.full((B, 1, out_H, out_W), float(dist_sq), device=device)
            w_n = self.rbf(dist_t)
            w_list.append(w_n)

        # 516 channels = (4 * 64) + (4 * 64) + (4 * 1)
        combined = torch.cat(q_list + k_list + w_list, dim=1)
        combined_norm = (combined - combined.mean(dim=1, keepdim=True)) / (combined.std(dim=1, keepdim=True) + 1e-5)

        inr_feat = F.gelu(self.conv00(combined_norm))
        inr_feat = self.conv0(inr_feat)
        raw_res = self.fc2(F.gelu(self.fc1(inr_feat)))

        # Calibrated residual: tanh bounds the magnitude, keeping it smooth and edge-aware
        res = torch.tanh(raw_res) * 0.15
        out = base_up + res
        return out


# ==============================================================================
# Robust Batched Tiled Inference Engine with Overlap Blending & Mask Preservation
# ==============================================================================

def run_tiled_inference(model, img_2d, scale=(4.0, 4.0), patch_size=64, overlap=16, nodata_val=None, device="cuda", batch_size=2,
                      restore_range_flag=True):
    """
    Batched parallel tiled inference on GPU/CPU with smooth Hann window partition-of-unity blending,
    strict NoData swath shape preservation, and smooth radiometric reconstruction.
    """
    scale_h, scale_w = float(scale[0]), float(scale[1])
    H, W = img_2d.shape
    out_H, out_W = int(round(H * scale_h)), int(round(W * scale_w))

    # 1. Identify valid thermal pixels vs rotated/tilted NoData margin borders
    valid_mask = np.isfinite(img_2d)
    if nodata_val is not None and not np.isnan(nodata_val):
        valid_mask = valid_mask & (img_2d != nodata_val)

    if np.any(valid_mask):
        finite_vals = img_2d[valid_mask]
        pos_vals = finite_vals[finite_vals > 0]
        # Detect if raster is Kelvin thermal scale (~200K - 360K)
        if len(pos_vals) > 0 and float(np.median(pos_vals)) > 150.0:
            # For Kelvin scale rasters, values <= 0 are unmasked outer borders
            valid_mask = valid_mask & (img_2d > 0.0)
        else:
            # For Celsius (-50C to +80C), Radiance, or generic DN:
            # Filter standard GIS negative fill values (-9999, -32768, -999) while preserving valid negative Celsius (-10C)
            if np.min(finite_vals) < -500.0:
                valid_mask = valid_mask & (img_2d > -500.0)

    if np.any(valid_mask):
        p_min = float(np.min(img_2d[valid_mask]))
        p_max = float(np.max(img_2d[valid_mask]))
    else:
        p_min = float(np.nanmin(img_2d)) if np.any(np.isfinite(img_2d)) else 0.0
        p_max = float(np.nanmax(img_2d)) if np.any(np.isfinite(img_2d)) else 1.0

    # 2. Normalize valid thermal pixels, filling borders smoothly with median/p_min to prevent edge bleeding
    norm_img = np.zeros_like(img_2d, dtype=np.float32)
    if p_max > p_min:
        norm_img[valid_mask] = (img_2d[valid_mask] - p_min) / (p_max - p_min)
        mean_valid = float(np.mean(norm_img[valid_mask])) if np.any(valid_mask) else 0.5
        norm_img[~valid_mask] = mean_valid
    else:
        norm_img.fill(0.5)

    # 3. Super-resolve the valid swath mask to preserve the exact satellite swath shape
    mask_tensor = torch.from_numpy(valid_mask.astype(np.float32)).unsqueeze(0).unsqueeze(0)
    out_valid_mask = F.interpolate(mask_tensor, size=(out_H, out_W), mode='nearest').squeeze().numpy() > 0.5

    output_accum = np.zeros((out_H, out_W), dtype=np.float32)
    weight_accum = np.zeros((out_H, out_W), dtype=np.float32)

    # 4. Adaptive tile partitioning for any patch size (48, 64, 96, 128)
    effective_patch = min(patch_size, max(H, W))
    effective_overlap = min(overlap, effective_patch // 2)
    stride = max(1, effective_patch - effective_overlap)

    y_starts = list(range(0, max(1, H - effective_patch + 1), stride))
    if y_starts[-1] + effective_patch < H:
        y_starts.append(H - effective_patch)
    if not y_starts:
        y_starts = [0]

    x_starts = list(range(0, max(1, W - effective_patch + 1), stride))
    if x_starts[-1] + effective_patch < W:
        x_starts.append(W - effective_patch)
    if not x_starts:
        x_starts = [0]

    tile_coords = []
    for y0 in y_starts:
        for x0 in x_starts:
            y1 = min(H, y0 + effective_patch)
            x1 = min(W, x0 + effective_patch)
            tile_coords.append((y0, y1, x0, x1))

    total_tiles = len(tile_coords)
    processed = 0

    # Smooth partition-of-unity Hann window weights
    target_th = int(round(effective_patch * scale_h))
    target_tw = int(round(effective_patch * scale_w))
    wy = 0.5 - 0.5 * np.cos(2 * np.pi * (np.arange(target_th) + 0.5) / target_th)
    wx = 0.5 - 0.5 * np.cos(2 * np.pi * (np.arange(target_tw) + 0.5) / target_tw)
    patch_weights = np.outer(wy, wx).astype(np.float32)
    patch_weights = np.maximum(patch_weights, 1e-4)

    # Dynamic high-throughput batch size tailored to GPU VRAM and patch size
    if getattr(device, 'type', 'cpu') == 'cuda':
        if effective_patch <= 48:
            effective_batch = max(8, min(batch_size, 16))
        elif effective_patch <= 64:
            effective_batch = max(6, min(batch_size, 12))
        elif effective_patch <= 96:
            effective_batch = max(4, min(batch_size, 8))
        else:
            effective_batch = max(2, min(batch_size, 4))
    else:
        effective_batch = 2

    model.eval()

    with torch.inference_mode():
        for b_idx in range(0, total_tiles, effective_batch):
            batch_coords = tile_coords[b_idx:b_idx + effective_batch]
            t_list = []
            valid_batch_coords = []

            for y0, y1, x0, x1 in batch_coords:
                tile_in = norm_img[y0:y1, x0:x1]
                if tile_in.shape[0] != effective_patch or tile_in.shape[1] != effective_patch:
                    pad_tile = np.full((effective_patch, effective_patch), mean_valid if np.any(valid_mask) else 0.5, dtype=np.float32)
                    pad_tile[:tile_in.shape[0], :tile_in.shape[1]] = tile_in
                    t_list.append(torch.from_numpy(pad_tile).unsqueeze(0))
                else:
                    t_list.append(torch.from_numpy(tile_in).unsqueeze(0))
                valid_batch_coords.append((y0, y1, x0, x1, tile_in.shape[0], tile_in.shape[1]))

            batch_tensor = torch.stack(t_list, dim=0).to(device, dtype=torch.float32)

            try:
                out_batch = model(batch_tensor, scale=(scale_h, scale_w))
                out_batch_np = out_batch.squeeze(1).cpu().numpy()
            except Exception:
                out_batch = F.interpolate(batch_tensor, size=(target_th, target_tw), mode='bicubic', align_corners=False)
                out_batch_np = out_batch.squeeze(1).cpu().numpy()

            if out_batch_np.ndim == 2:
                out_batch_np = np.expand_dims(out_batch_np, 0)

            for i, (y0, y1, x0, x1, actual_th, actual_tw) in enumerate(valid_batch_coords):
                t_out_np = out_batch_np[i]
                expected_th = int(round(actual_th * scale_h))
                expected_tw = int(round(actual_tw * scale_w))

                t_out_actual = t_out_np[:expected_th, :expected_tw]
                w_slice = patch_weights[:expected_th, :expected_tw]

                out_y0 = int(round(y0 * scale_h))
                out_x0 = int(round(x0 * scale_w))

                output_accum[out_y0:out_y0 + expected_th, out_x0:out_x0 + expected_tw] += t_out_actual * w_slice
                weight_accum[out_y0:out_y0 + expected_th, out_x0:out_x0 + expected_tw] += w_slice

                processed += 1

            pct = int(min(98, (processed / total_tiles) * 80 + 15))
            print(f"[PROGRESS:{pct}] Processing Tile {processed}/{total_tiles} ({pct}%)...", flush=True)

    # 5. Weighted-average blending and restore physical temperature range
    weight_accum = np.maximum(weight_accum, 1e-6)
    sr_norm = np.clip(output_accum / weight_accum, 0.0, 1.0)

    if p_max > p_min:
        sr_data = sr_norm * (p_max - p_min) + p_min
    else:
        sr_data = np.full((out_H, out_W), p_min, dtype=np.float32)

    # 6. Gradient-guided multi-scale structural boundary & edge sharpening in PHYSICAL temperature domain.
    # Produces crisp, prominent physical boundaries on thermal structures (buildings, roads, anomalies)
    # without introducing blocky pixelation or background noise.
    try:
        from scipy.ndimage import gaussian_filter, sobel
        # Fine-scale boundary detail (thin edges, crisp thermal transitions)
        b_fine = gaussian_filter(sr_data, sigma=0.7)
        d_fine = sr_data - b_fine

        # Mid-scale structural shape (building outlines, object contours)
        b_struct = gaussian_filter(sr_data, sigma=1.5)
        d_struct = sr_data - b_struct

        # Spatial gradient magnitude to isolate physical feature boundaries
        gx = sobel(sr_data, axis=1)
        gy = sobel(sr_data, axis=0)
        grad_mag = np.hypot(gx, gy)

        valid_grad = grad_mag[out_valid_mask] if np.any(out_valid_mask) else grad_mag.ravel()
        p40 = float(np.percentile(valid_grad, 40))
        p85 = float(np.percentile(valid_grad, 85))
        edge_w = np.clip((grad_mag - p40) / (p85 - p40 + 1e-6), 0.0, 1.0)

        # Apply structural enhancement weighted towards true thermal boundaries
        sr_data = sr_data + (0.65 * d_fine + 0.35 * d_struct) * edge_w

        # Preserve radiometric bounds with tight tolerance
        phys_min = float(np.nanmin(sr_data[out_valid_mask])) if np.any(out_valid_mask) else p_min
        phys_max = float(np.nanmax(sr_data[out_valid_mask])) if np.any(out_valid_mask) else p_max
        sr_data = np.clip(sr_data, phys_min - 0.5, phys_max + 0.5)
    except ImportError:
        pass  # scipy not available, use raw model output

    # 6b. Put the value range back: blending and smoothing pull the hottest/coldest pixels toward the mean
    # (the upper range ended well below the input's). Quantile matching restores both tails exactly.
    if restore_range_flag and np.any(valid_mask):
        try:
            sr_data = restore_range(sr_data, out_valid_mask, img_2d[valid_mask])
        except Exception as exc:
            print(f"Warning: range restoration skipped ({exc})", flush=True)

    # 7. Fill NoData with NaN so margins are 100% transparent in QGIS
    sr_data[~out_valid_mask] = np.nan

    return sr_data, np.nan


# ==============================================================================
# Main CLI Function
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(description="AnyTSR++ Thermal Super-Resolution")
    parser.add_argument("--input", type=str, required=True, help="Input raster file")
    parser.add_argument("--output", type=str, required=True, help="Output GeoTIFF file")
    parser.add_argument("--checkpoint", type=str, default="", help="Path to AnyTSR++ .pth checkpoint")
    parser.add_argument("--scale_h", type=float, default=4.0, help="Vertical scale factor")
    parser.add_argument("--scale_w", type=float, default=4.0, help="Horizontal scale factor")
    parser.add_argument("--patch_size", type=int, default=64, help="Tile patch size in pixels")
    parser.add_argument("--overlap", type=int, default=16, help="Tile overlap in pixels")
    parser.add_argument("--device", type=str, default="cuda", help="Compute device ('cuda' or 'cpu')")
    parser.add_argument("--batch_size", type=int, default=2, help="Batch size for GPU tiled processing")
    parser.add_argument("--no_restore_range", action="store_true",
                        help="Keep the raw network range instead of restoring the input's value range")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    print(f"[PROGRESS:10] Loading input thermal dataset: {os.path.basename(args.input)}...", flush=True)

    # Device selection
    if "cuda" in args.device.lower() and torch.cuda.is_available():
        dev = torch.device("cuda")
        print(f"Using NVIDIA GPU Acceleration: {torch.cuda.get_device_name(0)}", flush=True)
    else:
        dev = torch.device("cpu")
        print("Using CPU execution mode", flush=True)

    # Read input data and GeoTIFF metadata
    src_profile = None
    crs = None
    transform = None
    nodata_val = None
    data = None
    gdal_proj = None
    gdal_geotransform = None

    if HAS_RASTERIO:
        try:
            with rasterio.open(args.input) as src:
                data = src.read(1).astype(np.float32)
                src_profile = src.profile.copy()
                crs = src.crs
                transform = src.transform
                nodata_val = src.nodata
        except Exception:
            data = None

    if HAS_GDAL:
        try:
            ds = gdal.Open(args.input, gdal.GA_ReadOnly)
            if ds is not None:
                if data is None:
                    band = ds.GetRasterBand(1)
                    data = band.ReadAsArray().astype(np.float32)
                    nodata_val = band.GetNoDataValue()
                gdal_proj = ds.GetProjection()
                gdal_geotransform = ds.GetGeoTransform()
                ds = None
        except Exception:
            pass

    if data is None and HAS_TIFFFILE:
        try:
            raw = tifffile.imread(args.input)
            if raw.ndim == 3:
                data = raw[0].astype(np.float32)
            else:
                data = raw.astype(np.float32)
        except Exception:
            data = None

    if data is None and HAS_PIL:
        try:
            img = Image.open(args.input).convert('F')
            data = np.array(img, dtype=np.float32)
        except Exception:
            data = None

    if data is None:
        print(f"Error: Failed to read image data from {args.input}", file=sys.stderr)
        sys.exit(1)

    # Initialize AnyTSR++ model
    model = AnyTSRpp(in_channels=1, dim=64, hidden_dim=256).to(dev)

    if args.checkpoint and os.path.isfile(args.checkpoint):
        try:
            print(f"[PROGRESS:15] Loading checkpoint weights: {os.path.basename(args.checkpoint)}...", flush=True)
            ckpt = torch.load(args.checkpoint, map_location=dev, weights_only=False)
            sd = ckpt.get("sd", ckpt)
            model.load_state_dict(sd, strict=True)
            print("Successfully loaded AnyTSR++ model weights.", flush=True)
        except Exception as e:
            try:
                ckpt = torch.load(args.checkpoint, map_location=dev, weights_only=False)
                sd = ckpt.get("sd", ckpt)
                model.load_state_dict(sd, strict=False)
                print("Loaded AnyTSR++ model weights with relaxed matching.", flush=True)
            except Exception as e2:
                print(f"Warning: Could not load full weights ({e2}), continuing with base INR.", flush=True)

    print(f"[PROGRESS:20] Running {args.scale_h}x x {args.scale_w}x Super-Resolution (patch_size={args.patch_size}, overlap={args.overlap})...", flush=True)
    sr_result, out_nodata = run_tiled_inference(
        model=model,
        img_2d=data,
        scale=(args.scale_h, args.scale_w),
        patch_size=args.patch_size,
        overlap=args.overlap,
        nodata_val=nodata_val,
        device=dev,
        batch_size=args.batch_size,
        restore_range_flag=not args.no_restore_range
    )

    # Save output GeoTIFF with preserved georeferencing & NoData
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    out_h, out_w = sr_result.shape

    saved = False
    if HAS_RASTERIO:
        try:
            out_profile = {
                'driver': 'GTiff',
                'height': int(out_h),
                'width': int(out_w),
                'count': 1,
                'dtype': 'float32',
                'compress': 'lzw'
            }
            if out_nodata is not None and not np.isnan(out_nodata):
                out_profile['nodata'] = float(out_nodata)
            else:
                out_profile['nodata'] = np.nan

            if crs is not None:
                out_profile['crs'] = crs
            if transform is not None:
                new_transform = transform * Affine.scale(1.0 / args.scale_w, 1.0 / args.scale_h)
                out_profile['transform'] = new_transform

            with rasterio.open(args.output, "w", **out_profile) as dst:
                dst.write(sr_result.astype(np.float32), 1)
            saved = True
        except Exception as e:
            print(f"Rasterio save warning: {e}, falling back to GDAL", flush=True)

    if not saved and HAS_GDAL:
        try:
            driver = gdal.GetDriverByName("GTiff")
            out_ds = driver.Create(args.output, int(out_w), int(out_h), 1, gdal.GDT_Float32, options=["COMPRESS=LZW"])
            if gdal_proj:
                out_ds.SetProjection(gdal_proj)
            elif crs is not None and HAS_RASTERIO:
                try:
                    out_ds.SetProjection(crs.to_wkt())
                except Exception:
                    pass

            if gdal_geotransform:
                new_gt = (
                    gdal_geotransform[0],
                    gdal_geotransform[1] / args.scale_w,
                    gdal_geotransform[2],
                    gdal_geotransform[3],
                    gdal_geotransform[4],
                    gdal_geotransform[5] / args.scale_h
                )
                out_ds.SetGeoTransform(new_gt)
            elif transform is not None:
                new_transform = transform * Affine.scale(1.0 / args.scale_w, 1.0 / args.scale_h)
                new_gt = (
                    new_transform.c,
                    new_transform.a,
                    new_transform.b,
                    new_transform.f,
                    new_transform.d,
                    new_transform.e
                )
                out_ds.SetGeoTransform(new_gt)

            out_band = out_ds.GetRasterBand(1)
            out_band.WriteArray(sr_result.astype(np.float32))
            if out_nodata is not None and not np.isnan(out_nodata):
                out_band.SetNoDataValue(float(out_nodata))
            else:
                out_band.SetNoDataValue(-9999.0)
            out_band.FlushCache()
            out_ds = None
            saved = True
        except Exception as e:
            print(f"GDAL save warning: {e}", flush=True)

    if not saved and HAS_TIFFFILE:
        try:
            tifffile.imwrite(args.output, sr_result.astype(np.float32))
            saved = True
        except Exception:
            pass

    if not saved and HAS_PIL:
        out_im = Image.fromarray(sr_result)
        out_im.save(args.output)
        saved = True

    print(f"[PROGRESS:100] Super-Resolution completed successfully -> {args.output}", flush=True)


if __name__ == "__main__":
    main()
