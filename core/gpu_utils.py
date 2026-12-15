"""
TIPS GPU Acceleration Module
============================
Provides PyTorch CUDA accelerated kernels for heavy raster processing and 3D rendering:
- Horn gradient (magnitude and direction)
- Spatial circular convolutions & local contrast
- Spatial Getis-Ord Gi* hotspot analysis
- Normalized Gaussian smoothing (DEM surface)
- 3D perspective terrain raymarching & projection

Every routine checks active device configuration and PyTorch CUDA availability.
All operations are wrapped in safe try/except blocks to ensure 100% fail-safe fallback
to CPU (numpy / scipy) with zero crashes.
"""

from __future__ import annotations

import logging
import math
from typing import Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

# Lazy torch import
_TORCH_AVAILABLE = None
_torch = None
_F = None


def _get_torch():
    global _TORCH_AVAILABLE, _torch, _F
    if _TORCH_AVAILABLE is None:
        try:
            import torch
            import torch.nn.functional as F
            _torch = torch
            _F = F
            _TORCH_AVAILABLE = True
        except ImportError:
            _TORCH_AVAILABLE = False
    return _torch, _F


def is_gpu_active() -> bool:
    """Returns True if CUDA is available, initialized, and active device preference is GPU."""
    try:
        from .device_utils import get_active_device
    except (ImportError, ValueError):
        try:
            from core.device_utils import get_active_device
        except Exception:
            return False

    dev = get_active_device()
    if dev != "cuda":
        return False

    torch, _ = _get_torch()
    if torch is None or not torch.cuda.is_available():
        return False

    return True


def gpu_horn_gradient(t: np.ndarray, cx: float, cy: float) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Calculates Horn 2D gradient magnitude and direction on GPU via PyTorch CUDA.

    Returns (mag, direction) as numpy float32 arrays, or None to fall back to CPU.
    """
    if not is_gpu_active():
        return None

    torch, F = _get_torch()
    try:
        device = torch.device("cuda")
        nan_mask = np.isnan(t)
        fill_val = float(np.nanmean(t)) if not np.all(nan_mask) else 0.0
        t_clean = np.where(nan_mask, fill_val, t).astype(np.float32)

        # Pad 1 px border with replicate (edge) mode
        # Shape: (1, 1, H, W)
        tensor = torch.from_numpy(t_clean).unsqueeze(0).unsqueeze(0).to(device)
        tensor_padded = F.pad(tensor, (1, 1, 1, 1), mode="replicate")

        # 3x3 Horn kernels:
        # kx: [-1, 0, 1; -2, 0, 2; -1, 0, 1] / (8 * cx)
        # ky: [ 1, 2, 1;  0, 0, 0; -1, -2, -1] / (8 * cy)
        kx = torch.tensor([[-1.0, 0.0, 1.0],
                           [-2.0, 0.0, 2.0],
                           [-1.0, 0.0, 1.0]], dtype=torch.float32, device=device).unsqueeze(0).unsqueeze(0) / (8.0 * cx)

        ky = torch.tensor([[ 1.0,  2.0,  1.0],
                           [ 0.0,  0.0,  0.0],
                           [-1.0, -2.0, -1.0]], dtype=torch.float32, device=device).unsqueeze(0).unsqueeze(0) / (8.0 * cy)

        dx = F.conv2d(tensor_padded, kx).squeeze()
        dy = F.conv2d(tensor_padded, ky).squeeze()

        mag = torch.hypot(dx, dy)
        direction = (torch.rad2deg(torch.atan2(dx, dy)) + 360.0) % 360.0

        mag_np = mag.cpu().numpy()
        dir_np = direction.cpu().numpy()

        mag_np[nan_mask] = np.nan
        dir_np[nan_mask] = np.nan
        return mag_np, dir_np
    except Exception as e:
        logger.debug("GPU Horn gradient failed, falling back to CPU: %s", e)
        return None


def gpu_disk_convolve(data: np.ndarray, radius_px: int) -> Optional[np.ndarray]:
    """Applies a circular disk convolution filter on GPU via PyTorch CUDA.

    Returns filtered array as float32 numpy array, or None to fall back to CPU.
    """
    if not is_gpu_active():
        return None

    torch, F = _get_torch()
    try:
        device = torch.device("cuda")
        # Build 2D disk kernel
        r = int(radius_px)
        y, x = np.ogrid[-r:r + 1, -r:r + 1]
        kernel_np = ((x * x + y * y) <= r * r).astype(np.float32)
        k_tensor = torch.from_numpy(kernel_np).unsqueeze(0).unsqueeze(0).to(device)

        valid_mask = ~np.isnan(data)
        d_clean = np.where(valid_mask, data, 0.0).astype(np.float32)
        v_clean = valid_mask.astype(np.float32)

        t_data = torch.from_numpy(d_clean).unsqueeze(0).unsqueeze(0).to(device)
        t_valid = torch.from_numpy(v_clean).unsqueeze(0).unsqueeze(0).to(device)

        pad = r
        t_data_padded = F.pad(t_data, (pad, pad, pad, pad), mode="constant", value=0.0)
        t_valid_padded = F.pad(t_valid, (pad, pad, pad, pad), mode="constant", value=0.0)

        s = F.conv2d(t_data_padded, k_tensor).squeeze()
        w = F.conv2d(t_valid_padded, k_tensor).squeeze()

        with torch.no_grad():
            res = torch.where(w > 0, t_data.squeeze() - s / w, torch.tensor(float("nan"), device=device))
            res[~torch.from_numpy(valid_mask).to(device)] = float("nan")

        return res.cpu().numpy()
    except Exception as e:
        logger.debug("GPU disk convolve failed, falling back to CPU: %s", e)
        return None


def gpu_nan_gaussian(data: np.ndarray, sigma: float) -> Optional[np.ndarray]:
    """Applies normalized 2D Gaussian smoothing on GPU (ignoring NaNs).

    Returns smoothed array as float32 numpy array, or None to fall back to CPU.
    """
    if not is_gpu_active() or sigma <= 0:
        return None

    torch, F = _get_torch()
    try:
        device = torch.device("cuda")
        radius = int(math.ceil(3.0 * sigma))
        x = torch.arange(-radius, radius + 1, dtype=torch.float32, device=device)
        kernel_1d = torch.exp(-0.5 * (x / sigma) ** 2)
        kernel_1d = kernel_1d / kernel_1d.sum()

        k_row = kernel_1d.view(1, 1, 1, -1)
        k_col = kernel_1d.view(1, 1, -1, 1)

        valid_mask = ~np.isnan(data)
        d_clean = np.where(valid_mask, data, 0.0).astype(np.float32)
        v_clean = valid_mask.astype(np.float32)

        t_data = torch.from_numpy(d_clean).unsqueeze(0).unsqueeze(0).to(device)
        t_valid = torch.from_numpy(v_clean).unsqueeze(0).unsqueeze(0).to(device)

        # Separable convolution with replicate padding
        t_data_p = F.pad(t_data, (radius, radius, radius, radius), mode="replicate")
        t_valid_p = F.pad(t_valid, (radius, radius, radius, radius), mode="replicate")

        # Row pass
        num = F.conv2d(t_data_p, k_row)
        den = F.conv2d(t_valid_p, k_row)

        # Col pass
        num = F.conv2d(num, k_col).squeeze()
        den = F.conv2d(den, k_col).squeeze()

        res = torch.where(den > 0, num / den, torch.tensor(float("nan"), device=device))
        res[~torch.from_numpy(valid_mask).to(device)] = float("nan")

        return res.cpu().numpy()
    except Exception as e:
        logger.debug("GPU Gaussian filter failed, falling back to CPU: %s", e)
        return None


def gpu_getis_ord_convolve(xf: np.ndarray, vf: np.ndarray, radius_px: int) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Calculates sum_wx and w for Getis-Ord Gi* using GPU 2D convolution.

    Returns (sum_wx, w) as float64 numpy arrays, or None to fall back to CPU.
    """
    if not is_gpu_active():
        return None

    torch, F = _get_torch()
    try:
        device = torch.device("cuda")
        r = int(radius_px)
        y, x = np.ogrid[-r:r + 1, -r:r + 1]
        kernel_np = ((x * x + y * y) <= r * r).astype(np.float32)
        k_tensor = torch.from_numpy(kernel_np).unsqueeze(0).unsqueeze(0).to(device)

        t_xf = torch.from_numpy(xf.astype(np.float32)).unsqueeze(0).unsqueeze(0).to(device)
        t_vf = torch.from_numpy(vf.astype(np.float32)).unsqueeze(0).unsqueeze(0).to(device)

        t_xf_p = F.pad(t_xf, (r, r, r, r), mode="constant", value=0.0)
        t_vf_p = F.pad(t_vf, (r, r, r, r), mode="constant", value=0.0)

        sum_wx = F.conv2d(t_xf_p, k_tensor).squeeze().cpu().numpy().astype(np.float64)
        w = F.conv2d(t_vf_p, k_tensor).squeeze().cpu().numpy().astype(np.float64)

        return sum_wx, w
    except Exception as e:
        logger.debug("GPU Getis-Ord convolve failed, falling back to CPU: %s", e)
        return None


def gpu_render_perspective(height: np.ndarray, colors: np.ndarray, yaw_deg: float = 30.0,
                           pitch: float = 0.45, zoom: float = 1.0, exaggeration: float = 1.0,
                           width: int = 800, height_px: int = 500, sky=(20, 21, 24)) -> Optional[np.ndarray]:
    """GPU-accelerated perspective terrain projection using PyTorch CUDA tensors."""
    if not is_gpu_active():
        return None

    torch, F = _get_torch()
    try:
        device = torch.device("cuda")
        mh, mw = height.shape

        size = float(max(mh, mw))
        valid_h = height[~np.isnan(height)]
        zmax = float(valid_h.max()) * exaggeration if valid_h.size else 1.0
        hz = np.nan_to_num(height, nan=-1e9) * exaggeration

        yaw = math.radians(yaw_deg)
        dist = size * 1.7 / max(zoom, 0.05)
        elev = math.radians(12.0 + 63.0 * min(max(pitch, 0.0), 1.0))
        ground = dist * math.cos(elev)
        cam_h = zmax * 0.5 + dist * math.sin(elev)
        cx = mw / 2.0 - math.sin(yaw) * ground
        cy = mh / 2.0 + math.cos(yaw) * ground

        focal = width * 0.75
        horizon = height_px * 0.42 - focal * math.tan(elev)

        n_z = 480
        near = max(1.0, ground - size * 0.9)
        far = ground + size * 0.9

        t_zs = torch.tensor(near * (far / near) ** (np.arange(n_z) / (n_z - 1.0)), dtype=torch.float32, device=device)

        sin_y, cos_y = math.sin(yaw), math.cos(yaw)
        fx, fy = sin_y, -cos_y
        rx, ry = cos_y, sin_y
        u = torch.tensor((np.arange(width) - width / 2.0) / focal, dtype=torch.float32, device=device)

        # 2D ray coordinates (n_z, width)
        mx = cx + t_zs.unsqueeze(1) * (fx + u.unsqueeze(0) * rx)
        my = cy + t_zs.unsqueeze(1) * (fy + u.unsqueeze(0) * ry)

        gx = mx - 0.5
        gy = my - 0.5
        ix = torch.floor(gx).long()
        iy = torch.floor(gy).long()
        fxw = gx - ix.float()
        fyw = gy - iy.float()

        inside = (ix >= 0) & (ix < mw - 1) & (iy >= 0) & (iy < mh - 1)
        ixc = torch.clamp(ix, 0, mw - 2)
        iyc = torch.clamp(iy, 0, mh - 2)

        t_hz = torch.from_numpy(hz.astype(np.float32)).to(device)
        h00 = t_hz[iyc, ixc]
        h10 = t_hz[iyc, ixc + 1]
        h01 = t_hz[iyc + 1, ixc]
        h11 = t_hz[iyc + 1, ixc + 1]

        corner_ok = (h00 > -1e8) & (h10 > -1e8) & (h01 > -1e8) & (h11 > -1e8)
        hsamp = (h00 * (1 - fxw) * (1 - fyw) + h10 * fxw * (1 - fyw)
                 + h01 * (1 - fxw) * fyw + h11 * fxw * fyw)
        valid = inside & corner_ok
        hsamp = torch.where(valid, hsamp, torch.tensor(-1e9, device=device))

        ixn = torch.clamp(torch.round(gx).long(), 0, mw - 1)
        iyn = torch.clamp(torch.round(gy).long(), 0, mh - 1)

        tops = (cam_h - hsamp) / t_zs.unsqueeze(1) * focal + horizon
        tops = torch.where(valid, tops, torch.tensor(float("inf"), device=device))

        # Vectorized runmin along axis 0
        runmin, _ = torch.cummin(tops, dim=0)

        # Transfer back to numpy for final scanline composition
        runmin_np = runmin.cpu().numpy()
        valid_np = valid.cpu().numpy()
        edge_limit_np = (tops + 2.0).cpu().numpy()
        ixn_np = ixn.cpu().numpy()
        iyn_np = iyn.cpu().numpy()

        prev_valid = np.vstack([np.zeros((1, width), dtype=bool), valid_np[:-1]])
        img = np.empty((height_px, width, 3), dtype=np.uint8)
        img[:] = sky
        rows = np.arange(height_px, dtype=np.float64)

        for c in range(width):
            idx = np.searchsorted(-runmin_np[:, c], -rows, side="left")
            hit = idx < n_z
            if not hit.any():
                continue
            k = idx[hit]
            r = rows[hit]
            keep = prev_valid[k, c] | (r <= edge_limit_np[k, c])
            if not keep.any():
                continue
            yy = np.nonzero(hit)[0][keep]
            kk = k[keep]
            img[yy, c] = colors[iyn_np[kk, c], ixn_np[kk, c]]

        return img
    except Exception as e:
        logger.debug("GPU render_perspective failed, falling back to CPU: %s", e)
        return None

