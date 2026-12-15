"""
Production EO-Thermal Fusion Engine
====================================
Fuses high-resolution Optical (EO) imagery with Thermal Infrared (TIR) imagery
to create high-fidelity fused GeoTIFFs that combine optical structural clarity
(edges, roads, building outlines) with thermal radiance contrast and activity signatures.

Features two distinct scientific fusion methods:
  1. Natural Structural Radiance Fusion (IHS/Brovey Spatial Detail Injection):
     Preserves photorealistic optical colors while modulating the luminance channel
     with thermal radiance contrast and high-frequency optical details.
  2. Activity Heatmap Pan-Sharpening (False-Color Thermal Activity Fusion):
     Maps the thermal activity into a vivid colormap (Turbo, Inferno, Ironbow, Magma)
     and pan-sharpens it with the optical spatial luminance, allowing operational
     facilities and thermal hotspots to pop out vividly over sharp optical terrain.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import rasterio
    from rasterio.transform import Affine
    from rasterio.warp import Resampling, reproject
except ImportError:
    rasterio = None

logger = logging.getLogger(__name__)

COLORMAP_MAP = {}
if cv2 is not None:
    COLORMAP_MAP = {
        "turbo": getattr(cv2, "COLORMAP_TURBO", getattr(cv2, "COLORMAP_JET", 2)),
        "inferno": getattr(cv2, "COLORMAP_INFERNO", getattr(cv2, "COLORMAP_HOT", 11)),
        "magma": getattr(cv2, "COLORMAP_MAGMA", getattr(cv2, "COLORMAP_HOT", 11)),
        "rainbow": getattr(cv2, "COLORMAP_RAINBOW", getattr(cv2, "COLORMAP_JET", 2)),
        "hot": getattr(cv2, "COLORMAP_HOT", 11),
        "jet": getattr(cv2, "COLORMAP_JET", 2),
    }


def get_ironbow_lut() -> np.ndarray:
    """Returns a 256x1x3 uint8 array representing the standard FLIR Ironbow colormap."""
    points = np.array([
        [0,   0,   0,   0],    # 0.00: Black
        [32,  15,  0,   75],   # 0.12: Deep Indigo / Violet
        [76,  80,  0,   130],  # 0.30: Purple
        [128, 185, 15,  55],   # 0.50: Crimson / Red
        [178, 245, 110, 0],    # 0.70: Hot Orange
        [225, 255, 220, 25],   # 0.88: Bright Yellow
        [255, 255, 255, 255],  # 1.00: White Hot
    ], dtype=np.float32)
    x = points[:, 0]
    lut = np.zeros((256, 1, 3), dtype=np.uint8)
    for c in range(3):
        lut[:, 0, c] = np.clip(np.interp(np.arange(256), x, points[:, c + 1]), 0, 255).astype(np.uint8)
    return lut


def get_vibgyor_lut() -> np.ndarray:
    """Returns a 256x1x3 uint8 array representing pure, vibrant VIBGYOR.
    (Violet -> Indigo -> Blue -> Green -> Yellow -> Orange -> Vivid Red #FF0000).
    Eliminates brownish/maroon artifacts entirely.
    """
    points = np.array([
        [0,   148, 0,   211],  # 0.00: Violet
        [42,  75,  0,   130],  # 0.16: Indigo
        [85,  0,   50,  255],  # 0.33: Pure Blue
        [128, 0,   215, 40],   # 0.50: Vivid Green
        [170, 255, 235, 0],    # 0.67: Bright Pure Yellow
        [212, 255, 120, 0],    # 0.83: Radiant Orange
        [255, 255, 0,   0],    # 1.00: Pure Vivid Red (#FF0000)
    ], dtype=np.float32)
    x = points[:, 0]
    lut = np.zeros((256, 1, 3), dtype=np.uint8)
    for c in range(3):
        lut[:, 0, c] = np.clip(np.interp(np.arange(256), x, points[:, c + 1]), 0, 255).astype(np.uint8)
    return lut


def normalize_band_u8(arr: np.ndarray, clip_percentiles: tuple[float, float] = (2.0, 98.0)) -> np.ndarray:
    """Normalize a 2D float array to uint8 [0, 255] using percentile dynamic range clipping."""
    valid_mask = np.isfinite(arr)
    valid_vals = arr[valid_mask]
    if len(valid_vals) == 0:
        return np.zeros_like(arr, dtype=np.uint8)

    p_low, p_high = np.percentile(valid_vals, clip_percentiles)
    denom = max(p_high - p_low, 1e-6)

    norm_f = np.zeros_like(arr, dtype=np.float32)
    norm_f[valid_mask] = np.clip((arr[valid_mask].astype(np.float32) - p_low) / denom * 255.0, 0.0, 255.0)
    return norm_f.astype(np.uint8)


def guided_filter(
    guide: np.ndarray,
    src: np.ndarray,
    radius: int = 8,
    eps: float = 1e-3,
) -> np.ndarray:
    """Edge-preserving guided filter (He, Sun & Tang, 2010).

    Transfers the *structure* of ``guide`` onto ``src`` while preserving the
    values of ``src``. The output is a locally linear function of the guide,
    ``q = a * guide + b``, with coefficients fitted per window -- so edges
    present in the guide appear crisply in the output, but the output's
    radiometry stays anchored to the source.

    This is what lets a coarse thermal band be resampled onto a fine optical
    grid without either blurring into mush (plain bicubic) or fabricating
    temperatures that were never measured: sharpness comes from the optical
    guide, magnitude comes from the thermal source.

    Implemented directly on box filters rather than via ``cv2.ximgproc`` so the
    plugin does not depend on opencv-contrib being installed.

    Args:
        guide: Guide image, float32 in [0, 1].
        src: Source image to filter, float32 in [0, 1], same shape as guide.
        radius: Box window radius in pixels.
        eps: Regularisation. Larger values mean smoother, less guide-driven output.

    Returns:
        Filtered float32 array with the shape of ``src``.
    """
    k = (2 * int(radius) + 1, 2 * int(radius) + 1)
    guide = guide.astype(np.float32, copy=False)
    src = src.astype(np.float32, copy=False)

    mean_g = cv2.boxFilter(guide, cv2.CV_32F, k)
    mean_s = cv2.boxFilter(src, cv2.CV_32F, k)
    corr_gg = cv2.boxFilter(guide * guide, cv2.CV_32F, k)
    corr_gs = cv2.boxFilter(guide * src, cv2.CV_32F, k)

    var_g = corr_gg - mean_g * mean_g
    cov_gs = corr_gs - mean_g * mean_s

    a = cov_gs / (var_g + eps)
    b = mean_s - a * mean_g

    mean_a = cv2.boxFilter(a, cv2.CV_32F, k)
    mean_b = cv2.boxFilter(b, cv2.CV_32F, k)
    return mean_a * guide + mean_b


def prepare_aligned_pair(
    eo_path: Path | str,
    thermal_path: Path | str,
    target_grid: str = "eo",
    guided_sharpen: bool = True,
    progress: Callable[[float, str], None] | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Open EO and Thermal rasters and co-align them onto a common pixel grid.

    The fused product is generated on the **optical** grid by default, so it
    retains the full native resolution of the high-quality base layer. The
    thermal band is resampled *up* to that grid and then structurally sharpened
    against the optical luminance with a guided filter, which is the internal
    super-resolution step: it recovers sub-thermal-pixel edge detail that a
    plain interpolation would leave as blocky, soft squares.

    Resampling the optical band *down* onto the thermal grid -- the previous
    behaviour -- discarded most of the base layer's information and produced a
    fused image no sharper than the thermal input, which defeats the purpose of
    fusing against a high-resolution reference at all.

    Args:
        eo_path: Optical reference raster.
        thermal_path: Thermal raster.
        target_grid: ``"eo"`` (default, full optical resolution) or
            ``"thermal"`` (legacy coarse behaviour).
        guided_sharpen: Apply guided-filter structural transfer after upsampling.

    Returns:
        ``(eo_rgb, th_u8, meta)`` -- both arrays share the target grid, and
        ``meta`` carries the georeferencing for that grid.
    """
    th_p = Path(thermal_path)
    eo_p = Path(eo_path)

    with rasterio.open(th_p) as th_src:
        th_crs = th_src.crs
        th_transform = th_src.transform
        th_h, th_w = th_src.height, th_src.width
        th_res = abs(float(th_src.transform.a))

    if th_crs is None:
        raise ValueError(
            f"Thermal raster '{th_p}' has no coordinate reference system defined. "
            "Assign a CRS to the raster before fusion; a fallback CRS cannot be assumed "
            "without silently mis-georeferencing the output."
        )

    with rasterio.open(eo_p) as eo_src:
        if eo_src.crs is None:
            raise ValueError(
                f"Optical raster '{eo_p}' has no coordinate reference system defined. "
                "Assign a CRS to the raster before fusion."
            )
        eo_count = eo_src.count
        eo_res_native = abs(float(eo_src.transform.a))

        if str(target_grid).lower() == "thermal":
            dst_crs = th_crs
            dst_transform = th_transform
            dst_h, dst_w = th_h, th_w
        else:
            # Fuse on the optical grid, clipped to the thermal footprint -- a
            # full optical mosaic would otherwise inflate the output into a
            # mostly-empty raster many times the size of the thermal coverage.
            from rasterio.warp import transform_bounds
            from rasterio.transform import from_origin

            dst_crs = eo_src.crs
            left, bottom, right, top = transform_bounds(
                th_crs, dst_crs,
                th_transform.c,
                th_transform.f + th_transform.e * th_h,
                th_transform.c + th_transform.a * th_w,
                th_transform.f,
                densify_pts=21,
            )
            res = eo_res_native
            dst_w = int(max(1, round((right - left) / res)))
            dst_h = int(max(1, round((top - bottom) / res)))

            # Guard against a pathological resolution ratio producing a
            # gigapixel output that would exhaust memory.
            max_px = 120_000_000
            if dst_w * dst_h > max_px:
                shrink = math.sqrt((dst_w * dst_h) / max_px)
                res *= shrink
                dst_w = int(max(1, round((right - left) / res)))
                dst_h = int(max(1, round((top - bottom) / res)))
                logger.warning(
                    "Fusion grid capped at %d px; output resolution relaxed to %.4f units/px.",
                    max_px, res,
                )
            dst_transform = from_origin(left, top, res, res)

        # -- Optical bands onto the target grid ------------------------------
        if eo_count >= 3:
            chans = []
            for band_idx in (1, 2, 3):
                if progress:
                    progress(16.0 + 3.0 * (band_idx - 1),
                             "Resampling EO band {}/3 onto the {}x{} grid...".format(band_idx, dst_w, dst_h))
                buf = np.zeros((dst_h, dst_w), dtype=np.float32)
                reproject(
                    rasterio.band(eo_src, band_idx), buf,
                    dst_transform=dst_transform, dst_crs=dst_crs,
                    resampling=Resampling.cubic,
                )
                chans.append(normalize_band_u8(buf))
            eo_rgb = cv2.merge(chans)
        else:
            pan = np.zeros((dst_h, dst_w), dtype=np.float32)
            reproject(
                rasterio.band(eo_src, 1), pan,
                dst_transform=dst_transform, dst_crs=dst_crs,
                resampling=Resampling.cubic,
            )
            pan_u8 = normalize_band_u8(pan)
            eo_rgb = cv2.merge([pan_u8, pan_u8, pan_u8])

    # -- Thermal band onto the same grid -------------------------------------
    if progress:
        progress(25.0, "Upsampling thermal band onto the EO grid (Lanczos)...")
    th_on_grid = np.zeros((dst_h, dst_w), dtype=np.float32)
    with rasterio.open(th_p) as th_src:
        reproject(
            rasterio.band(th_src, 1), th_on_grid,
            dst_transform=dst_transform, dst_crs=dst_crs,
            # Lanczos retains more high-frequency content than cubic when
            # upsampling by a large factor, which is exactly this case.
            resampling=Resampling.lanczos,
        )

    th_u8 = normalize_band_u8(th_on_grid)

    dst_res = abs(float(dst_transform.a))
    upsample_factor = (th_res / dst_res) if dst_res > 0 else 1.0

    # Guided structural transfer -- only worthwhile when the thermal really is
    # coarser than the target grid; at parity it would only add noise.
    if guided_sharpen and upsample_factor > 1.2:
        guide = cv2.cvtColor(eo_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
        src_f = th_u8.astype(np.float32) / 255.0
        # Window scaled to the thermal footprint so each local fit spans about
        # one original thermal pixel -- the scale at which detail is recovered.
        radius = int(max(2, min(32, round(upsample_factor))))
        # Strip-wise evaluation. The guided filter is two box passes of radius
        # r, so each output row depends only on rows within 2r of it; strips
        # overlapping by more than that reproduce the full-frame result exactly
        # while allowing continuous progress on very large grids.
        sharpened = np.empty_like(src_f)
        strip = 1024
        pad = 2 * radius + 2
        n_strips = max(1, int(math.ceil(dst_h / float(strip))))
        for si in range(n_strips):
            y0 = si * strip
            y1 = min(dst_h, y0 + strip)
            a0 = max(0, y0 - pad)
            a1 = min(dst_h, y1 + pad)
            part = guided_filter(guide[a0:a1], src_f[a0:a1], radius=radius, eps=1e-3)
            sharpened[y0:y1] = part[y0 - a0:y1 - a0]
            if progress:
                progress(28.0 + 10.0 * (si + 1) / n_strips,
                         "Guided sharpening strip {}/{}...".format(si + 1, n_strips))
        th_u8 = np.clip(sharpened * 255.0, 0, 255).astype(np.uint8)

    meta = {
        "height": dst_h,
        "width": dst_w,
        "crs": dst_crs,
        "transform": dst_transform,
        "driver": "GTiff",
        "count": 3,
        "dtype": "uint8",
        "compress": "DEFLATE",
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "BIGTIFF": "IF_SAFER",
    }
    meta["_fusion_info"] = {
        "target_grid": str(target_grid).lower(),
        "output_res": round(dst_res, 6),
        "thermal_native_res": round(th_res, 6),
        "eo_native_res": round(eo_res_native, 6),
        "thermal_upsample_factor": round(upsample_factor, 3),
        "guided_sharpen": bool(guided_sharpen and upsample_factor > 1.2),
    }
    return eo_rgb, th_u8, meta


def fuse_natural_structural(
    eo_rgb: np.ndarray,
    th_u8: np.ndarray,
    blend_weight: float = 0.5,
    enhance_contrast: bool = True,
) -> np.ndarray:
    """Method 1: Natural Structural Radiance Fusion.

    Modulates optical luminance with thermal radiance and extracts high-pass
    optical spatial details to preserve pin-sharp edges and realistic colors.
    """
    eo_lum = cv2.cvtColor(eo_rgb, cv2.COLOR_RGB2GRAY)

    if enhance_contrast:
        clahe = cv2.createCLAHE(clipLimit=2.8, tileGridSize=(16, 16))
        th_proc = clahe.apply(th_u8)
    else:
        th_proc = th_u8

    th_f = th_proc.astype(np.float32) / 255.0
    eo_lum_f = eo_lum.astype(np.float32) / 255.0

    # Extract high-frequency optical details
    blur_eo = cv2.GaussianBlur(eo_lum, (0, 0), 2.5)
    detail_eo = cv2.subtract(eo_lum, blur_eo).astype(np.float32) / 255.0

    # Modulate luminance
    w = np.clip(float(blend_weight), 0.1, 1.0)
    fused_lum_f = (1.0 - w) * eo_lum_f + w * th_f + 0.8 * detail_eo
    fused_lum_f = np.clip(fused_lum_f, 0.0, 1.0)

    # Brovey color scaling
    denom = np.maximum(eo_lum_f, 0.04)
    lum_ratio = np.clip(fused_lum_f / denom, 0.25, 2.5)[:, :, np.newaxis]

    fused_rgb = np.clip(eo_rgb.astype(np.float32) * lum_ratio, 0.0, 255.0).astype(np.uint8)
    return fused_rgb


def fuse_activity_heatmap(
    eo_rgb: np.ndarray,
    th_u8: np.ndarray,
    blend_weight: float = 0.65,
    colormap_name: str = "turbo",
    enhance_contrast: bool = True,
) -> np.ndarray:
    """Method 2: False-Color Thermal Activity Pan-Sharpening.

    Maps thermal activity into a vivid colormap (Turbo, Inferno, Ironbow, Magma)
    and pan-sharpens it with the optical luminance so operational hotspots stand out.
    """
    eo_lum = cv2.cvtColor(eo_rgb, cv2.COLOR_RGB2GRAY)

    if enhance_contrast:
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(16, 16))
        th_proc = clahe.apply(th_u8)
    else:
        th_proc = th_u8

    # Apply colormap
    c_lower = str(colormap_name).lower()
    if c_lower in ("vibgyor", "rainbow"):
        lut = get_vibgyor_lut()  # Pure VIBGYOR ending in pure vivid red (#FF0000)
        th_cm_rgb = np.zeros((th_proc.shape[0], th_proc.shape[1], 3), dtype=np.uint8)
        for c in range(3):
            th_cm_rgb[:, :, c] = lut[th_proc, 0, c]
    elif c_lower in ("ironbow", "flir", "flir_ironbow"):
        lut = get_ironbow_lut()  # Standard FLIR Ironbow
        th_cm_rgb = np.zeros((th_proc.shape[0], th_proc.shape[1], 3), dtype=np.uint8)
        for c in range(3):
            th_cm_rgb[:, :, c] = lut[th_proc, 0, c]
    else:
        cm_id = COLORMAP_MAP.get(c_lower, getattr(cv2, "COLORMAP_TURBO", 20))
        th_cm_bgr = cv2.applyColorMap(th_proc, cm_id)
        th_cm_rgb = cv2.cvtColor(th_cm_bgr, cv2.COLOR_BGR2RGB)

    # Activity weighting: areas warmer than background get higher heatmap weight
    valid_mask = th_proc > 0
    med = np.median(th_proc[valid_mask]) if np.any(valid_mask) else 128.0
    activity_weight = np.clip((th_proc.astype(np.float32) - med) / max(255.0 - med, 1.0), 0.0, 1.0)
    activity_weight = cv2.GaussianBlur(activity_weight, (5, 5), 1.0)[:, :, np.newaxis]

    # Pan-sharpen the thermal colormap with EO spatial luminance
    eo_norm = eo_rgb.astype(np.float32) / 255.0
    th_cm_norm = th_cm_rgb.astype(np.float32) / 255.0
    lum_ratio = (eo_lum.astype(np.float32) / 255.0)[:, :, np.newaxis]

    pansharpened_th = th_cm_norm * (0.35 + 0.65 * lum_ratio)

    w = np.clip(float(blend_weight), 0.1, 1.0)
    fused_float = (1.0 - w * activity_weight) * eo_norm + (w * activity_weight) * pansharpened_th
    fused_rgb = np.clip(fused_float * 255.0, 0, 255).astype(np.uint8)
    return fused_rgb


def run_eo_thermal_fusion(
    eo_path: str | Path,
    thermal_path: str | Path,
    output_path: str | Path,
    method: str = "activity_heatmap",
    blend_weight: float = 0.60,
    colormap_name: str = "turbo",
    enhance_contrast: bool = True,
    target_grid: str = "eo",
    guided_sharpen: bool = True,
    progress_callback: Callable[[float, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Execute complete EO-Thermal Fusion and save georeferenced GeoTIFF.

    Args:
        eo_path: Path to optical (EO) GeoTIFF.
        thermal_path: Path to thermal (TIR) GeoTIFF.
        output_path: Destination path for the fused GeoTIFF.
        method: 'natural_structural' (Method 1) or 'activity_heatmap' (Method 2).
        blend_weight: Thermal influence factor (0.1 to 1.0).
        colormap_name: Colormap for Method 2 ('turbo', 'inferno', 'ironbow', 'magma').
        enhance_contrast: Whether to apply CLAHE contrast enhancement to thermal.
        target_grid: ``"eo"`` keeps the optical base layer's native resolution
            (default); ``"thermal"`` reproduces the earlier coarse behaviour.
        guided_sharpen: Structurally sharpen the upsampled thermal against the
            optical luminance using a guided filter.
        progress_callback: Progress callable (pct, msg).
        is_cancelled: Cancellation checker.

    Returns:
        Structured result dict with status, output_path, preview_path, and metadata.
    """
    def _emit(pct: float, msg: str):
        if progress_callback:
            progress_callback(pct, msg)

    try:
        from .path_manager import PathManager
    except (ImportError, ValueError):
        try:
            from core.path_manager import PathManager
        except (ImportError, ValueError):
            PathManager = None

    # Check for file locks or existing files and auto-resolve to non-colliding path
    out_p_candidate = Path(output_path)
    if PathManager is not None and not PathManager.is_path_writable(str(out_p_candidate)):
        output_path = PathManager.resolve_output_path(
            "fusion",
            out_p_candidate.stem,
            ext=out_p_candidate.suffix or ".tif"
        )

    has_deps = (cv2 is not None) and (rasterio is not None)
    try:
        from .device_utils import get_conda_python_path, close_process
    except (ImportError, ValueError):
        from core.device_utils import get_conda_python_path, close_process
    py_exe = get_conda_python_path()

    repo_root = Path(__file__).resolve().parent.parent

    # If running inside an environment missing cv2/rasterio (e.g. QGIS Python), delegate to TIPS_env
    if not has_deps and os.path.exists(py_exe) and Path(py_exe).resolve() != Path(sys.executable).resolve():
        _emit(5.0, "Launching EO-Thermal Fusion worker in TIPS_env...")
        cmd = [
            py_exe,
            "-u",
            "-m",
            "core.fusion_engine",
            "--eo", str(eo_path),
            "--thermal", str(thermal_path),
            "--out", str(output_path),
            "--method", str(method),
            "--weight", str(blend_weight),
            "--colormap", str(colormap_name),
            "--target-grid", str(target_grid),
        ]
        if not enhance_contrast:
            cmd.append("--no-clahe")
        if not guided_sharpen:
            cmd.append("--no-guided-sharpen")

        env = os.environ.copy()
        for k in ["PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE"]:
            env.pop(k, None)
        env["PYTHONPATH"] = str(repo_root)
        env["PYTHONIOENCODING"] = "utf-8"
        py_dir = str(Path(py_exe).parent)
        env["PATH"] = f"{py_dir};{py_dir}\\Scripts;{py_dir}\\Library\\bin;" + env.get("PATH", "")

        creationflags = 0
        startupinfo = None
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(repo_root),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
            startupinfo=startupinfo,
        )

        final_json = None
        worker_output = []
        for line in proc.stdout:
            line_str = line.strip()
            if not line_str:
                continue
            worker_output.append(line_str)
            if line_str.startswith("PROGRESS:"):
                parts = line_str.split(":", 2)
                if len(parts) == 3:
                    try:
                        p_val = float(parts[1])
                        _emit(p_val, parts[2])
                    except ValueError:
                        pass
            elif line_str.startswith("RESULT_JSON:"):
                final_json = line_str[len("RESULT_JSON:"):]
            else:
                logger.info(f"[FusionWorker] {line_str}")

        proc.wait()
        # Release the pipe rather than leaving it for the collector.
        close_process(proc)
        if proc.returncode == 0 and final_json:
            try:
                return json.loads(final_json)
            except Exception as e:
                logger.error(f"Failed to parse worker output: {e}")
                raise RuntimeError(f"Fusion worker produced invalid output: {e}")
        else:
            err_msg = "\n".join(worker_output[-8:]) or f"Process exited with returncode {proc.returncode}"
            raise RuntimeError(f"EO-Thermal Fusion worker failed (code {proc.returncode}):\n{err_msg}")

    if not has_deps:
        raise ImportError("EO-Thermal Fusion requires 'cv2' and 'rasterio', and external TIPS_env python was not found.")

    _emit(5.0, "Loading Optical and Thermal rasters...")
    eo_p = Path(eo_path)
    th_p = Path(thermal_path)
    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    _emit(15.0, "Co-aligning datasets onto the optical grid (full base-layer resolution)...")
    eo_rgb, th_u8, meta = prepare_aligned_pair(
        eo_p, th_p, target_grid=target_grid, guided_sharpen=guided_sharpen, progress=_emit,
    )
    _fi = meta.get("_fusion_info", {})
    _emit(
        39.0,
        f"Fusion grid: {meta['width']}x{meta['height']} px at {_fi.get('output_res')} units/px "
        f"(thermal upsampled {_fi.get('thermal_upsample_factor')}x"
        f"{', guided-sharpened' if _fi.get('guided_sharpen') else ''})."
    )

    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    _emit(40.0, f"Executing {method.replace('_', ' ').title()}...")
    if str(method).lower() in ("natural_structural", "structural", "method1"):
        method_key = "natural_structural"
        fused_rgb = fuse_natural_structural(
            eo_rgb=eo_rgb,
            th_u8=th_u8,
            blend_weight=blend_weight,
            enhance_contrast=enhance_contrast,
        )
    else:
        method_key = "activity_heatmap"
        fused_rgb = fuse_activity_heatmap(
            eo_rgb=eo_rgb,
            th_u8=th_u8,
            blend_weight=blend_weight,
            colormap_name=colormap_name,
            enhance_contrast=enhance_contrast,
        )

    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    _emit(75.0, "Writing georeferenced fused GeoTIFF...")
    # rasterio expects [channels, height, width]
    out_data = np.transpose(fused_rgb, (2, 0, 1))

    fusion_info = meta.pop("_fusion_info", {})
    with rasterio.open(out_p, "w", **meta) as dst:
        dst.write(out_data)

    _emit(90.0, "Generating visual preview PNG...")
    preview_path = out_p.parent / (out_p.stem + "_preview.png")
    try:
        cv2.imwrite(str(preview_path), cv2.cvtColor(fused_rgb, cv2.COLOR_RGB2BGR))
    except Exception as e:
        logger.warning(f"Could not save preview PNG: {e}")

    _emit(100.0, f"EO-Thermal Fusion completed: {out_p.name}")

    return {
        "status": "SUCCESS",
        "output_path": str(out_p),
        "preview_path": str(preview_path) if preview_path.exists() else "",
        "method": method_key,
        "blend_weight": float(blend_weight),
        "colormap": colormap_name if method_key == "activity_heatmap" else "N/A",
        "width": meta["width"],
        "height": meta["height"],
        "crs": str(meta["crs"]),
        "output_resolution": fusion_info.get("output_res"),
        "thermal_native_resolution": fusion_info.get("thermal_native_res"),
        "eo_native_resolution": fusion_info.get("eo_native_res"),
        "thermal_upsample_factor": fusion_info.get("thermal_upsample_factor"),
        "guided_sharpen": fusion_info.get("guided_sharpen"),
        "target_grid": fusion_info.get("target_grid"),
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="TIPS EO-Thermal Fusion CLI")
    parser.add_argument("--eo", required=True, help="Path to EO / Optical GeoTIFF")
    parser.add_argument("--thermal", required=True, help="Path to Thermal GeoTIFF")
    parser.add_argument("--out", required=True, help="Path to output fused GeoTIFF")
    parser.add_argument("--method", default="activity_heatmap", choices=["activity_heatmap", "natural_structural"])
    parser.add_argument("--weight", type=float, default=0.60)
    parser.add_argument("--colormap", default="vibgyor", choices=["vibgyor", "turbo", "inferno", "ironbow", "magma", "rainbow"])
    parser.add_argument("--no-clahe", action="store_true")
    parser.add_argument("--target-grid", default="eo", choices=["eo", "thermal"],
                        help="Grid the fused output is written on. 'eo' keeps the "
                             "optical base layer's native resolution.")
    parser.add_argument("--no-guided-sharpen", action="store_true",
                        help="Disable guided-filter structural sharpening of the "
                             "upsampled thermal band.")

    args = parser.parse_args()

    def _cli_progress(pct: float, msg: str) -> None:
        print(f"PROGRESS:{pct:.1f}:{msg}", flush=True)

    res = run_eo_thermal_fusion(
        eo_path=args.eo,
        thermal_path=args.thermal,
        output_path=args.out,
        method=args.method,
        blend_weight=args.weight,
        colormap_name=args.colormap,
        enhance_contrast=not args.no_clahe,
        target_grid=args.target_grid,
        guided_sharpen=not args.no_guided_sharpen,
        progress_callback=_cli_progress,
    )
    print(f"RESULT_JSON:{json.dumps(res)}", flush=True)
