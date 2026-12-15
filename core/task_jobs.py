"""
TIPS Background Job Adapters
============================

Thin adapters that give every processing engine the same call signature,
``job(progress_callback=..., is_cancelled=..., **params)``, so they can all run
through the single generic :class:`core.background_tasks.FunctionTask`.

Each adapter also owns the *output contract* of its tool: what files are
written, and what the result dictionary returned to the GUI contains. Keeping
that here rather than in the widgets means the contract is testable without a
running QGIS interface.

All adapters run in QGIS's own Python interpreter and depend only on GDAL,
NumPy and SciPy, which every QGIS installation provides.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    from .kelvin_converter import convert_temperature
    from .reprojection_engine import reproject_batch
    from .classification_engine import classify_raster, compute_breaks, compute_histogram, sample_ramp
    from .thermal_anomaly_engine import run_thermal_anomaly_detection
    from .activity_mask_engine import run_activity_mask_extraction
    from .vector_exporter import export_mask_to_shapefile
except (ImportError, ValueError):
    from core.kelvin_converter import convert_temperature
    from core.reprojection_engine import reproject_batch
    from core.classification_engine import classify_raster, compute_breaks, compute_histogram, sample_ramp
    from core.thermal_anomaly_engine import run_thermal_anomaly_detection
    from core.activity_mask_engine import run_activity_mask_extraction
    from core.vector_exporter import export_mask_to_shapefile


ProgressCb = Optional[Callable[[float, str], None]]
CancelCb = Optional[Callable[[], bool]]


# ─────────────────────────────────────────────────────────────────────────────
# Conversion & projection
# ─────────────────────────────────────────────────────────────────────────────

def job_temperature_conversion(
    input_path: str,
    output_path: str,
    direction: str = "k2c",
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    out = convert_temperature(
        input_path, output_path, direction,
        progress_callback=progress_callback, is_cancelled=is_cancelled,
    )
    return {"output_path": out, "direction": direction}


def job_reproject(
    paths: List[str],
    target_epsg: int = 4326,
    resampling: str = "auto",
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    return reproject_batch(
        paths, target_epsg=target_epsg, resampling=resampling, in_place=True,
        progress_callback=progress_callback, is_cancelled=is_cancelled,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Distribution & classification
# ─────────────────────────────────────────────────────────────────────────────

def job_histogram(
    input_path: str,
    band: int = 1,
    bins: int = 256,
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    return compute_histogram(input_path, band=band, bins=bins, progress_callback=progress_callback)


def job_classification_analyse(
    input_path: str,
    band: int = 1,
    bins: int = 1024,
    method: str = "natural_breaks",
    n_classes: int = 5,
    ramp: str = "thermal",
    manual_breaks: Optional[List[float]] = None,
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    hist = compute_histogram(input_path, band=band, bins=bins, progress_callback=progress_callback)
    breaks = _safe_breaks(hist, method, n_classes, manual_breaks)
    return {
        "hist": hist,
        "breaks": breaks,
        "colors": sample_ramp(ramp, breaks["n_classes"]) if breaks else [],
    }


def compute_breaks_now(
    hist: Dict[str, Any],
    method: str,
    n_classes: int,
    ramp: str,
    manual_breaks: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """Synchronous break computation from an existing histogram.

    Cheap enough for the GUI thread (a vectorised Jenks pass over 1024 bins
    takes ~0.1 s), so interactive edits -- dragging a manual break, changing the
    class count -- update without spawning a task per mouse movement.
    """
    breaks = _safe_breaks(hist, method, n_classes, manual_breaks)
    return {
        "breaks": breaks,
        "colors": sample_ramp(ramp, breaks["n_classes"]) if breaks else [],
    }


def _safe_breaks(hist, method, n_classes, manual_breaks):
    if method == "manual" and not manual_breaks:
        # Nothing placed yet: seed an even split so there are handles to drag.
        lo, hi = float(hist["min"]), float(hist["max"])
        n = max(2, int(n_classes))
        manual_breaks = [lo + (hi - lo) * i / n for i in range(1, n)]
    return compute_breaks(
        hist, method=method, n_classes=n_classes, manual_breaks=manual_breaks,
    )


def job_classification_apply(
    input_path: str,
    output_path: str,
    edges: List[float],
    band: int = 1,
    ramp: str = "thermal",
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    return classify_raster(
        input_path, output_path, edges, band=band, ramp_name=ramp,
        progress_callback=progress_callback, is_cancelled=is_cancelled,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Mask extraction -- exactly two outputs: mask raster + mask vector
# ─────────────────────────────────────────────────────────────────────────────

def job_anomaly_detection(
    input_path: str,
    output_mask_path: str,
    output_vector_path: str,
    sensitivity: str = "balanced",
    window_size: int = 51,
    min_area_pixels: int = 3,
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    res = run_thermal_anomaly_detection(
        input_path=input_path,
        output_mask_path=output_mask_path,
        output_vector_path=output_vector_path,
        sensitivity=sensitivity,
        window_size=window_size,
        min_area_pixels=min_area_pixels,
        progress_callback=progress_callback,
    )
    # Re-export the vector with zonal temperature attributes. The engine writes
    # geometry only; adding T_Mean/T_Max/T_Min here keeps the output to the
    # same single shapefile while making each polygon self-describing.
    if res.get("mask_path") and os.path.isfile(res["mask_path"]):
        try:
            vec = export_mask_to_shapefile(
                res["mask_path"], output_vector_path,
                layer_name="Anomaly_{}".format(Path(input_path).stem)[:60],
                min_area_pixels=max(1, int(min_area_pixels)),
                value_raster_path=input_path,
            )
            res["vector_path"] = vec["shp_path"] if vec["feature_count"] else ""
            res["num_polygons"] = vec["feature_count"]
        except Exception as exc:
            logger.warning("Anomaly zonal re-export failed: %s", exc)
    return res


def job_activity_mask(
    input_path: str,
    output_raster_path: str,
    output_vector_path: str,
    k_sigma: float = 2.8,
    window_size: int = 51,
    min_area_pixels: int = 4,
    min_delta_t: float = 0.0,
    abs_temp_thresh: float = 300.0,
    roi_bbox: Optional[List[float]] = None,
    progress_callback: ProgressCb = None,
    is_cancelled: CancelCb = None,
) -> Dict[str, Any]:
    """Activity-mask extraction producing exactly a mask raster and a mask vector.

    The engine is run for the raster only. Its own vector branch depends on
    rasterio, which QGIS's Python does not ship -- inside QGIS that branch
    silently produced zero polygons. Vectorizing here through the GDAL-based
    exporter works in every environment and yields the same single shapefile.
    """
    payload = run_activity_mask_extraction(
        input_path=input_path,
        output_raster_path=output_raster_path,
        output_vector_path=None,
        output_type="raster",
        method="local_stat",
        k_sigma=k_sigma,
        window_size=window_size,
        abs_temp_thresh=abs_temp_thresh,
        min_delta_t=min_delta_t,
        min_area_pixels=min_area_pixels,
        roi_bbox=roi_bbox,
        progress_callback=progress_callback,
        is_cancelled=is_cancelled,
    )
    if payload is None:
        if is_cancelled and is_cancelled():
            return {"status": "CANCELLED"}
        raise RuntimeError("Activity mask extraction returned no result.")

    raster_path = payload.get("output_raster")
    if not raster_path or not os.path.isfile(raster_path):
        raise RuntimeError("Activity mask extraction did not write a mask raster.")

    if progress_callback:
        progress_callback(90.0, "Polygonizing activity mask to vector...")

    # Zonal statistics need the value raster on the mask's grid. With an ROI
    # the mask is a clipped subset, so stats are only attached for full scenes.
    value_raster = input_path if not roi_bbox else None
    vec = export_mask_to_shapefile(
        raster_path, output_vector_path,
        layer_name="Activity_{}".format(Path(input_path).stem)[:60],
        min_area_pixels=max(1, int(min_area_pixels)),
        value_raster_path=value_raster,
    )

    if progress_callback:
        progress_callback(
            100.0,
            "Activity mask complete: {:,} pixels in {} polygons.".format(
                int(payload.get("hotspot_pixel_count", 0)), vec["feature_count"]),
        )

    return {
        "status": "SUCCESS",
        "input_path": input_path,
        "mask_path": raster_path,
        "vector_path": vec["shp_path"] if vec["feature_count"] else "",
        "num_hotspots": int(payload.get("hotspot_pixel_count", 0)),
        "num_polygons": int(vec["feature_count"]),
        "roi": bool(roi_bbox),
    }
