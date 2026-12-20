"""
TIPS Automated Geospatial Thermal Anomaly Detection Engine
==========================================================
Detects spatial thermal anomalies, industrial hotspot emissions, flares,
equipment overheating, and localized thermal signatures from satellite and aerial
infrared rasters with minimal user input.

Outputs:
  1. Continuous Thermal Anomaly Score Raster (float32 GeoTIFF, Z-score / statistical deviation).
  2. Binary Anomaly Hotspot Mask Raster (uint8 GeoTIFF, 0=normal background, 1=thermal anomaly).
"""

from __future__ import annotations

import os
import sys
import logging
from pathlib import Path
from typing import Optional, Dict, Any, Tuple

import numpy as np

try:
    import rasterio
    HAS_RASTERIO = True
except ImportError:
    rasterio = None
    HAS_RASTERIO = False

try:
    from osgeo import gdal
    HAS_GDAL = True
except ImportError:
    HAS_GDAL = False

try:
    from scipy.ndimage import uniform_filter, binary_opening, binary_closing, binary_fill_holes, label
    HAS_SCIPY = True
except ImportError:
    HAS_SCIPY = False

logger = logging.getLogger(__name__)


def detect_thermal_anomalies(
    data: np.ndarray,
    valid_mask: np.ndarray,
    k_sigma: float = 2.5,
    window_size: int = 51,
    min_area_pixels: int = 3,
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    Computes continuous anomaly score map and binary hotspot detection mask.

    Returns:
        anomaly_score: float32 array of continuous statistical anomaly scores (Z-score >= 0)
        binary_mask: uint8 array (0 or 1) of detected thermal hotspots
        stats: diagnostic dictionary
    """
    H, W = data.shape
    anomaly_score = np.zeros((H, W), dtype=np.float32)
    binary_mask = np.zeros((H, W), dtype=np.uint8)

    if not np.any(valid_mask):
        return anomaly_score, binary_mask, {"num_anomalies": 0, "max_score": 0.0}

    valid_vals = data[valid_mask]
    bg_median = float(np.median(valid_vals))
    bg_mean = float(np.mean(valid_vals))
    bg_std = float(np.std(valid_vals))

    # Replace nodata with background median for spatial filtering
    clean_data = np.where(valid_mask, data, bg_median).astype(np.float32)

    # ── 1. Local Adaptive Moving Window Background Estimation ──────────────
    ws = max(5, int(window_size) | 1)
    if HAS_SCIPY:
        local_mean = uniform_filter(clean_data, size=ws, mode='reflect')
        local_sq_mean = uniform_filter(clean_data ** 2, size=ws, mode='reflect')
        local_var = np.maximum(0.0, local_sq_mean - (local_mean ** 2))
        local_std = np.sqrt(local_var)
    else:
        local_mean = np.full_like(clean_data, bg_mean)
        local_std = np.full_like(clean_data, max(bg_std, 1e-3))

    # Noise floor: prevent division by zero in ultra-flat water/sand bodies
    min_sigma_floor = max(0.25 * bg_std, 0.5)
    effective_std = np.maximum(local_std, min_sigma_floor)

    # Continuous positive statistical anomaly score: Z = (T - mu_local) / sigma_effective
    raw_z = (clean_data - local_mean) / effective_std
    raw_z[~valid_mask] = 0.0
    anomaly_score = np.maximum(0.0, raw_z).astype(np.float32)

    # ── 2. Binary Thresholding & Contrast Verification ─────────────────────
    # Pixel is an anomaly if Z >= k_sigma AND (T - local_mean) > 1.0K (anti-sensor-noise)
    detected = (raw_z >= float(k_sigma)) & ((clean_data - local_mean) >= 1.0) & valid_mask

    # ── 3. Morphological Cleanup (Filter single-pixel detector glitches) ───
    if HAS_SCIPY and np.any(detected):
        struct = np.ones((3, 3), dtype=bool)
        detected = binary_opening(detected, structure=struct)
        detected = binary_closing(detected, structure=struct)
        detected = binary_fill_holes(detected)

        if min_area_pixels > 1:
            labeled_arr, num_features = label(detected)
            if num_features > 0:
                sizes = np.bincount(labeled_arr.ravel())
                mask_sizes = sizes >= min_area_pixels
                mask_sizes[0] = False
                detected = mask_sizes[labeled_arr]

    binary_mask[detected] = 1

    max_score = float(np.max(anomaly_score[valid_mask])) if np.any(valid_mask) else 0.0
    num_hotspot_pixels = int(np.sum(binary_mask))

    stats = {
        "num_hotspot_pixels": num_hotspot_pixels,
        "max_anomaly_score": max_score,
        "bg_mean": bg_mean,
        "bg_std": bg_std,
        "k_sigma_used": float(k_sigma),
    }
    return anomaly_score, binary_mask, stats


def run_thermal_anomaly_detection(
    input_path: str | Path,
    output_mask_path: Optional[str | Path] = None,
    output_vector_path: Optional[str | Path] = None,
    sensitivity: str = "balanced",  # "high_confidence" (3.0), "balanced" (2.5), "sensitive" (2.0)
    window_size: int = 51,
    min_area_pixels: int = 3,
    progress_callback=None
) -> Dict[str, Any]:
    """Automated Thermal Anomaly Detection pipeline.

    Produces exactly two artefacts, and nothing else:

      1. a binary hotspot **mask raster** (GeoTIFF, 0 = background, 255 = anomaly)
      2. the matching **mask vector** (ESRI Shapefile) polygonized from that raster

    The continuous anomaly-score raster that earlier versions also wrote has
    been removed. It was an intermediate confidence surface, not a decision, and
    shipping it alongside the mask left the analyst with two disagreeing
    products and no guidance on which one was authoritative. The thresholded
    mask is the decision; the vector is that same decision in editable form.

    Args:
        input_path: Thermal raster to analyse.
        output_mask_path: Destination mask GeoTIFF. Derived from the input when omitted.
        output_vector_path: Destination mask Shapefile. Derived from the input when omitted.
        sensitivity: ``high_confidence`` (k=3.0), ``balanced`` (2.5) or ``sensitive`` (2.0).
        window_size: Local statistics window in pixels.
        min_area_pixels: Minimum connected-component size retained.
        progress_callback: Optional ``(percent, message)`` reporter.

    Returns:
        Dict with ``status``, ``mask_path``, ``vector_path``, ``num_hotspots``
        and ``num_polygons``.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(str(input_path), "anomaly", "Thermal Anomaly Detection")
    in_p = Path(input_path)
    if not in_p.is_file():
        raise FileNotFoundError(f"Input thermal raster not found: {input_path}")

    def _emit(p: float, m: str):
        if progress_callback:
            progress_callback(p, m)
        logger.info(f"[{p:.1f}%] {m}")

    k_sigma_map = {
        "high_confidence": 3.0,
        "balanced": 2.5,
        "sensitive": 2.0,
    }
    k_sigma = k_sigma_map.get(str(sensitivity).lower(), 2.5)

    _emit(10.0, "Opening thermal raster dataset...")
    meta = None
    geotransform = None
    projection = None

    if HAS_RASTERIO and rasterio is not None:
        with rasterio.open(in_p) as src:
            raw_arr = src.read(1)
            meta = src.meta.copy()
            nodata = src.nodata
    elif HAS_GDAL:
        ds = gdal.Open(str(in_p), gdal.GA_ReadOnly)
        if ds is None:
            raise IOError(f"GDAL failed to open raster: {in_p}")
        band = ds.GetRasterBand(1)
        nodata = band.GetNoDataValue()
        raw_arr = band.ReadAsArray()
        geotransform = ds.GetGeoTransform()
        projection = ds.GetProjection()
        ds = None
    else:
        raise ImportError("Neither rasterio nor GDAL is available.")

    valid_mask = np.isfinite(raw_arr)
    if nodata is not None and np.isfinite(nodata):
        valid_mask &= (raw_arr != nodata)
    valid_mask &= (raw_arr > -9000)

    _emit(35.0, f"Modeling background statistics and scoring anomalies (Sensitivity: {k_sigma}σ)...")
    anomaly_score, binary_mask, stats = detect_thermal_anomalies(
        data=raw_arr,
        valid_mask=valid_mask,
        k_sigma=k_sigma,
        window_size=window_size,
        min_area_pixels=min_area_pixels
    )

    base_dir = in_p.parent
    base_stem = in_p.stem

    if not output_mask_path:
        output_mask_path = base_dir / f"{base_stem}_anomaly_mask.tif"
    if not output_vector_path:
        output_vector_path = Path(output_mask_path).with_suffix(".shp")

    out_mask_p = Path(output_mask_path)
    out_vec_p = Path(output_vector_path)
    out_mask_p.parent.mkdir(parents=True, exist_ok=True)
    out_vec_p.parent.mkdir(parents=True, exist_ok=True)

    _emit(85.0, "Writing binary hotspot mask GeoTIFF...")
    # 255 rather than 1 so the mask renders visibly in any viewer and
    # polygonizes cleanly (non-zero = in mask).
    mask_clean = (binary_mask.astype(np.uint8) > 0).astype(np.uint8) * 255

    if HAS_RASTERIO and rasterio is not None and meta is not None:
        meta_mask = meta.copy()
        meta_mask.update({
            "driver": "GTiff",
            "count": 1,
            "dtype": "uint8",
            "nodata": 0
        })
        with rasterio.open(out_mask_p, "w", **meta_mask) as dst:
            dst.write(mask_clean, 1)
    elif HAS_GDAL:
        driver = gdal.GetDriverByName("GTiff")
        h, w = mask_clean.shape
        out_ds = driver.Create(str(out_mask_p), w, h, 1, gdal.GDT_Byte, options=["COMPRESS=LZW", "TILED=YES"])
        if geotransform:
            out_ds.SetGeoTransform(geotransform)
        if projection:
            out_ds.SetProjection(projection)
        b = out_ds.GetRasterBand(1)
        b.SetNoDataValue(0.0)
        b.WriteArray(mask_clean)
        b.FlushCache()
        out_ds = None

    _emit(92.0, "Polygonizing hotspot mask to vector...")
    n_polygons = 0
    try:
        try:
            from .vector_exporter import export_mask_to_shapefile
        except (ImportError, ValueError):
            from core.vector_exporter import export_mask_to_shapefile
        vec_res = export_mask_to_shapefile(
            raster_mask_path=out_mask_p,
            output_shp_path=out_vec_p,
            layer_name=f"Anomaly_{base_stem}"[:60],
            min_area_pixels=max(1, int(min_area_pixels)),
        )
        n_polygons = int(vec_res.get("feature_count", 0))
    except Exception as exc:
        # The raster mask is already on disk and valid; surface the vector
        # failure rather than discarding a completed detection run.
        logger.warning("Anomaly mask vectorization failed: %s", exc)
        _emit(95.0, f"Mask raster written, but vectorization failed: {exc}")

    _emit(
        100.0,
        f"Anomaly detection completed: {stats['num_hotspot_pixels']} hotspot pixels "
        f"in {n_polygons} polygons.",
    )

    return {
        "status": "SUCCESS",
        "mask_path": str(out_mask_p),
        "vector_path": str(out_vec_p) if n_polygons else "",
        "num_hotspots": stats["num_hotspot_pixels"],
        "num_polygons": n_polygons,
        "max_score": stats["max_anomaly_score"],
        "sensitivity": sensitivity,
        "k_sigma": k_sigma,
        "input_path": str(in_p),
    }
