"""
TIPS Diurnal Contrast Engine
============================

Day-versus-night temperature contrast: ``day_mean - night_mean`` on a common
grid, computed from two or more thermal rasters of the same site bucketed into
day and night groups by their acquisition metadata.

Materials with high thermal inertia (concrete, water, active machinery) stay
warm at night relative to their daytime temperature; bare soil and vegetation
cool rapidly after sunset. This contrast is one of the most diagnostic signals
in thermal remote sensing and is not derivable from any single scene.

Bucketing correctness
----------------------
Day/night classification is *not* reimplemented here. It calls the same
``metadata_reader.read_acquisition_info()`` used throughout TIPS (vendor
metadata, or the offline NOAA solar-position calculation as a fallback), so a
bucketing bug cannot be introduced by this tool independently of the
already-tested classification. A raster whose day/night status cannot be
determined is excluded from the average with a explicit reason, never silently
dropped or silently guessed.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

try:
    from .naming import tagged as _tagged
except ImportError:
    from core.naming import tagged as _tagged


try:
    from . import raster_io as rio
    from .metadata_reader import read_acquisition_info
except (ImportError, ValueError):
    from core import raster_io as rio
    from core.metadata_reader import read_acquisition_info


def classify_rasters(paths: List[str]) -> Dict[str, Any]:
    """Buckets rasters into day/night groups using their acquisition metadata.

    Returns ``{"day": [...], "night": [...], "excluded": [(path, reason), ...]}``.
    """
    day, night, excluded = [], [], []
    for p in paths:
        try:
            info = read_acquisition_info(p)
        except Exception as exc:
            excluded.append((p, "Metadata read failed: {}".format(exc)))
            continue
        if not info.get("found"):
            excluded.append((p, info.get("message", "No acquisition metadata found.")))
            continue
        dn = str(info.get("day_night", "")).strip()
        if dn.startswith("Day"):
            day.append(p)
        elif dn.startswith("Night"):
            night.append(p)
        else:
            excluded.append((p, "Ambiguous illumination: {}".format(dn or "unknown")))
    return {"day": day, "night": night, "excluded": excluded}


def diurnal_contrast(
    day_paths: List[str],
    night_paths: List[str],
    out_prefix: str,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Computes day-mean, night-mean and their difference on a common grid.

    The grid is that of the first day raster; every other raster is aligned
    (bilinear) onto it before averaging, and NoData never contributes to a mean.

    Raises:
        ValueError: If either group is empty.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    if not day_paths or not night_paths:
        raise ValueError(
            "Diurnal contrast needs at least one Day and one Night raster; "
            "got {} day and {} night.".format(len(day_paths), len(night_paths)))

    ref = rio.info(day_paths[0])

    def _group_mean(paths, base_pct, span_pct, label):
        sum_arr = np.zeros((ref.height, ref.width), dtype=np.float64)
        cnt_arr = np.zeros((ref.height, ref.width), dtype=np.float64)
        for i, p in enumerate(paths):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Diurnal contrast cancelled.")
            ds = rio.aligned_dataset(ref, p, "bilinear")
            a = rio.read_block(ds, 0, 0, ref.width, ref.height)
            valid = ~np.isnan(a)
            sum_arr[valid] += a[valid]
            cnt_arr += valid
            _emit(base_pct + span_pct * (i + 1) / len(paths),
                 "Averaging {} raster {}/{}...".format(label, i + 1, len(paths)))
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = sum_arr / cnt_arr
        mean[cnt_arr == 0] = np.nan
        return mean, cnt_arr

    day_mean, day_n = _group_mean(day_paths, 5, 40, "day")
    night_mean, night_n = _group_mean(night_paths, 45, 40, "night")

    contrast = day_mean - night_mean
    both = (day_n > 0) & (night_n > 0)
    contrast[~both] = np.nan

    outs = {
        "day_mean": rio.write_array(ref, _tagged(out_prefix, "day") + ".tif", day_mean, "Float32", float("nan"),
                                    "Mean of {} day scene(s)".format(len(day_paths))),
        "night_mean": rio.write_array(ref, _tagged(out_prefix, "night") + ".tif", night_mean, "Float32", float("nan"),
                                      "Mean of {} night scene(s)".format(len(night_paths))),
        "contrast": rio.write_array(ref, _tagged(out_prefix, "contrast") + ".tif", contrast, "Float32", float("nan"),
                                    "Day mean minus night mean"),
    }

    valid_contrast = contrast[~np.isnan(contrast)]
    _emit(100.0, "Diurnal contrast complete.")
    return {
        "status": "SUCCESS",
        "outputs": outs,
        "n_day": len(day_paths),
        "n_night": len(night_paths),
        "valid_pixels": int(valid_contrast.size),
        "mean_contrast": float(valid_contrast.mean()) if valid_contrast.size else None,
        "max_contrast": float(valid_contrast.max()) if valid_contrast.size else None,
        "min_contrast": float(valid_contrast.min()) if valid_contrast.size else None,
    }
