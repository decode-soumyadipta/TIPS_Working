"""
TIPS Advanced Thermal Analysis
==============================

Statistically rigorous analyses for single-band thermal rasters.

Hot Spot Analysis (Getis-Ord Gi*)
    Tests, for every cell, whether the local neighbourhood sum is significantly
    higher (hot spot) or lower (cold spot) than expected under spatial
    randomness. Unlike a fixed temperature threshold, it identifies *clusters*
    of unusual heat with a z-score and p-value, following Getis & Ord (1992)
    and Ord & Getis (1995), as in ArcGIS Hot Spot Analysis. Binary weights over
    a circular neighbourhood; optional Benjamini-Hochberg FDR correction for the
    multiple testing inherent in evaluating every cell.

Temporal Trend (Theil-Sen + Mann-Kendall)
    Per-pixel warming/cooling rate from a time series, using the Theil-Sen
    median slope (robust to outliers such as a single cloudy or mis-registered
    date) and the Mann-Kendall test for monotonic trend significance.

Change Detection (robust standardised difference)
    ``D = after - before``, standardised by the scene's median and MAD:
    ``z = (D - median(D)) / (1.4826 * MAD(D))``. Removing the scene-wide shift
    means a globally warmer acquisition (season, time of day) is not mistaken
    for change; only locally anomalous change remains significant.

Thermal Gradient & Local Contrast
    Gradient magnitude (degrees per metre) and direction (Horn operator, true
    metric cell size) to delineate thermal fronts, plume edges and boundaries;
    and local contrast ``T - focal mean`` to isolate objects warmer than their
    immediate surroundings.
"""

from __future__ import annotations

import math
import warnings
from typing import Any, Dict, List, Optional

import numpy as np

try:
    from .naming import tagged as _tagged
except ImportError:
    from core.naming import tagged as _tagged


try:
    from . import raster_io as rio
    from .gpu_utils import gpu_horn_gradient, gpu_disk_convolve, gpu_getis_ord_convolve
except (ImportError, ValueError):
    from core import raster_io as rio
    from core.gpu_utils import gpu_horn_gradient, gpu_disk_convolve, gpu_getis_ord_convolve

try:
    from . import resources as _res
    from . import tiled_engine as _tiled
except (ImportError, ValueError):
    from core import resources as _res
    from core import tiled_engine as _tiled

try:
    from scipy import ndimage
    from scipy.special import erfc
except ImportError:  # pragma: no cover
    ndimage = None
    erfc = None


def _p_two_sided(z: np.ndarray) -> np.ndarray:
    return erfc(np.abs(z) / math.sqrt(2.0))


def _disk(radius: int) -> np.ndarray:
    r = int(radius)
    y, x = np.ogrid[-r:r + 1, -r:r + 1]
    return (x * x + y * y <= r * r).astype(np.float64)


def _bh_threshold(p: np.ndarray, alpha: float) -> float:
    """Benjamini-Hochberg critical p for a set of p-values."""
    v = np.sort(p[~np.isnan(p)])
    n = v.size
    if n == 0:
        return 0.0
    crit = alpha * np.arange(1, n + 1) / n
    ok = np.nonzero(v <= crit)[0]
    return float(v[ok[-1]]) if ok.size else 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Getis-Ord Gi*
# ─────────────────────────────────────────────────────────────────────────────

def hotspot_gi_star(input_path: str, out_prefix: str, radius_px: int = 5, fdr: bool = True,
                    background_radius_px: int = 0, empirical_null: bool = True,
                    progress_callback=None, is_cancelled=None, _force_tiles: int = 0) -> Dict[str, Any]:
    """Getis-Ord Gi* hot spot analysis.

    Args:
        background_radius_px: When > 0, a Gaussian regional background of this
            scale is subtracted first. Thermal scenes carry strong regional
            gradients (land cover, terrain, viewing geometry); without removing
            them Gi* reports whole warm regions as "hot spots". With it, hot
            spots mean clusters that are warm *relative to their surroundings*.
        empirical_null: Calibrate significance against the empirical null of
            the z-scores (Efron 2004, "Large-scale simultaneous hypothesis
            testing"). The theoretical N(0, 1) null assumes independent
            neighbours; thermal rasters are strongly autocorrelated, which
            inflates every Gi* z-score so that most of a scene tests
            "significant". Estimating the null centre and spread robustly from
            the bulk of the z-scores (median, 1.4826 x MAD) restores a
            calibrated false-positive rate. The raw z-score raster is still
            written unchanged.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    if _res.fits_in_memory(input_path, "hotspot") is False or _force_tiles:
        _emit(1, "Large scene: processing in tiles...")
        return _tiled.hotspot_tiled(input_path, out_prefix, radius_px, fdr, background_radius_px,
                                    empirical_null, progress_callback, is_cancelled,
                                    **({"tile": _force_tiles} if _force_tiles else {}))

    x, ri = rio.read_float(input_path)
    if background_radius_px and background_radius_px > 0:
        _emit(4, "Removing regional background...")
        vmask = ~np.isnan(x)
        num = ndimage.gaussian_filter(np.where(vmask, x, 0.0), background_radius_px, mode="nearest")
        den = ndimage.gaussian_filter(vmask.astype(np.float64), background_radius_px, mode="nearest")
        with np.errstate(invalid="ignore", divide="ignore"):
            x = x - num / den
    valid = ~np.isnan(x)
    n = int(valid.sum())
    if n < 30:
        raise ValueError("Too few valid pixels for a reliable Gi* analysis.")
    _emit(10, "Global statistics...")
    xbar = float(np.nanmean(x))
    s = float(np.sqrt(np.nanmean(np.square(x)) - xbar * xbar))
    if s <= 0:
        raise ValueError("The raster is constant; no hot spots can exist.")

    kernel = _disk(radius_px)
    xf = np.where(valid, x, 0.0)
    vf = valid.astype(np.float64)

    gpu_sums = gpu_getis_ord_convolve(xf, vf, radius_px)
    if gpu_sums is not None:
        sum_wx, w = gpu_sums
    else:
        _emit(30, "Neighbourhood sums (radius {} px)...".format(radius_px))
        sum_wx = ndimage.convolve(xf, kernel, mode="constant", cval=0.0)
        _emit(55, "Neighbourhood weights...")
        # Binary weights: sum(w) = sum(w^2) = number of valid neighbours (incl. self).
        w = ndimage.convolve(vf, kernel, mode="constant", cval=0.0)

    _emit(75, "Gi* z-scores...")
    with np.errstate(invalid="ignore", divide="ignore"):
        num = sum_wx - xbar * w
        den = s * np.sqrt((n * w - w * w) / (n - 1.0))
        z = num / den
    z[~valid | (w < 2)] = np.nan
    null_centre, null_scale = 0.0, 1.0
    if empirical_null:
        zv = z[~np.isnan(z)]
        null_centre = float(np.median(zv))
        mad = float(np.median(np.abs(zv - null_centre)))
        null_scale = 1.4826 * mad if mad > 0 else 1.0
    z_test = (z - null_centre) / null_scale
    p = _p_two_sided(z_test)

    if fdr:
        # Significance levels corrected for multiple testing.
        crit = {a: _bh_threshold(p, a) for a in (0.10, 0.05, 0.01)}
    else:
        crit = {0.10: 0.10, 0.05: 0.05, 0.01: 0.01}

    _emit(88, "Confidence bins...")
    bins = np.zeros(x.shape, dtype=np.float64)
    for level, conf in ((0.10, 1), (0.05, 2), (0.01, 3)):
        sig = (p <= crit[level]) & ~np.isnan(z)
        bins[sig & (z_test > 0)] = conf
        bins[sig & (z_test < 0)] = -conf
    bins[np.isnan(z)] = np.nan

    out_z = rio.write_array(ri, _tagged(out_prefix, "z") + ".tif", z, "Float32", float("nan"), "Gi* z-score")
    out_p = rio.write_array(ri, _tagged(out_prefix, "p") + ".tif", p, "Float32", float("nan"), "Gi* p-value")
    # Bins stored with an offset (+4) so every class is a positive Byte code.
    coded = np.where(np.isnan(bins), 0, bins + 4)
    out_bin = rio.write_array(ri, _tagged(out_prefix, "class") + ".tif", coded, "Byte", 0, "Gi* confidence bin")
    names = ["", "Cold spot 99%", "Cold spot 95%", "Cold spot 90%", "Not significant",
             "Hot spot 90%", "Hot spot 95%", "Hot spot 99%"]
    colors = {1: (69, 117, 181), 2: (132, 158, 194), 3: (192, 204, 190), 4: (200, 200, 200),
              5: (250, 185, 132), 6: (237, 117, 81), 7: (214, 47, 39)}
    rio.set_categories(out_bin, names, colors)

    counts = {names[int(c)]: int((coded == c).sum()) for c in range(1, 8)}
    _emit(100, "Hot spot analysis complete.")
    return {"status": "SUCCESS", "outputs": {"z": out_z, "p": out_p, "bins": out_bin},
            "counts": counts, "mean": xbar, "std": s, "n": n, "fdr": fdr,
            "null_centre": null_centre, "null_scale": null_scale,
            "critical_p": {str(k): v for k, v in crit.items()}, "legend": names, "colors": colors}


# ─────────────────────────────────────────────────────────────────────────────
# Theil-Sen + Mann-Kendall
# ─────────────────────────────────────────────────────────────────────────────

def temporal_trend(raster_paths: List[str], times_days: List[float], out_prefix: str,
                   per: str = "year", alpha: float = 0.05, progress_callback=None,
                   is_cancelled=None) -> Dict[str, Any]:
    """Per-pixel Theil-Sen slope and Mann-Kendall significance.

    Args:
        times_days: Acquisition time of each raster in days (any origin).
        per: ``"year"`` or ``"day"`` for the slope unit.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(raster_paths[0], "trend", "Temporal Trend", factor=max(1.0, len(raster_paths) / 3.0))
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    n = len(raster_paths)
    if n < 4:
        raise ValueError("A trend needs at least 4 dates.")
    order = np.argsort(times_days)
    paths = [raster_paths[i] for i in order]
    t = np.asarray([times_days[i] for i in order], dtype=np.float64)
    if np.unique(t).size != n:
        raise ValueError("Acquisition times must be distinct.")
    scale = 365.25 if per == "year" else 1.0

    ref = rio.info(paths[0])
    dss = [rio.aligned_dataset(ref, p, "bilinear") for p in paths]
    slope_out = np.full((ref.height, ref.width), np.nan, dtype=np.float32)
    p_out = np.full((ref.height, ref.width), np.nan, dtype=np.float32)

    pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
    dt = np.asarray([t[j] - t[i] for i, j in pairs])
    # Pairwise slopes need (pairs x block pixels) memory; shrink blocks for long series.
    block = 512 if len(pairs) <= 45 else (256 if len(pairs) <= 190 else 128)
    windows = list(rio.iter_windows(ref.width, ref.height, block))

    for wi, (xo, yo, xs, ys) in enumerate(windows):
        if is_cancelled and is_cancelled():
            raise RuntimeError("Trend analysis cancelled.")
        stack = np.stack([rio.read_block(d, xo, yo, xs, ys) for d in dss], axis=0).reshape(n, -1)
        diffs = np.stack([stack[j] - stack[i] for i, j in pairs], axis=0)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            slopes = np.nanmedian(diffs / dt[:, None], axis=0) * scale
            sgn = np.sign(diffs)
            S = np.nansum(sgn, axis=0)
            m = np.sum(~np.isnan(stack), axis=0).astype(np.float64)
            # Variance of S without ties (ties are measure-zero for float data).
            var = m * (m - 1) * (2 * m + 9) / 18.0
            z = np.where(S > 0, (S - 1) / np.sqrt(var), np.where(S < 0, (S + 1) / np.sqrt(var), 0.0))
            p = _p_two_sided(z)
        insufficient = m < 4
        slopes[insufficient] = np.nan
        p[insufficient] = np.nan
        slope_out[yo:yo + ys, xo:xo + xs] = slopes.reshape(ys, xs)
        p_out[yo:yo + ys, xo:xo + xs] = p.reshape(ys, xs)
        _emit(95.0 * (wi + 1) / len(windows), "Trend block {}/{}".format(wi + 1, len(windows)))

    sig = np.where(np.isnan(p_out), 0, np.where(p_out <= alpha, np.where(slope_out > 0, 3, 1), 2))
    unit = "deg per {}".format(per)
    outs = {
        "slope": rio.write_array(ref, _tagged(out_prefix, "slope") + ".tif", slope_out, "Float32", float("nan"),
                                 "Theil-Sen slope ({})".format(unit)),
        "p": rio.write_array(ref, _tagged(out_prefix, "p") + ".tif", p_out, "Float32", float("nan"), "Mann-Kendall p"),
        "class": rio.write_array(ref, _tagged(out_prefix, "class") + ".tif", sig, "Byte", 0, "Trend class"),
    }
    rio.set_categories(outs["class"], ["", "Significant cooling", "No significant trend", "Significant warming"],
                       {1: (69, 117, 181), 2: (190, 190, 190), 3: (214, 47, 39)})
    _emit(100, "Trend analysis complete.")
    return {"status": "SUCCESS", "outputs": outs, "unit": unit, "dates": n,
            "warming_px": int((sig == 3).sum()), "cooling_px": int((sig == 1).sum())}


# ─────────────────────────────────────────────────────────────────────────────
# Change detection
# ─────────────────────────────────────────────────────────────────────────────

def change_detection(before_path: str, after_path: str, out_prefix: str, z_threshold: float = 2.5,
                     min_area_px: int = 4, progress_callback=None, is_cancelled=None) -> Dict[str, Any]:
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(before_path, "change", "Change Detection")
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    a, ri = rio.read_float(before_path)
    _emit(15, "Aligning after-image to the before-image grid...")
    ds = rio.aligned_dataset(ri, after_path, "bilinear")
    b = rio.read_block(ds, 0, 0, ri.width, ri.height)
    ds = None
    d = b - a
    v = d[~np.isnan(d)]
    if v.size < 30:
        raise ValueError("The two rasters overlap in too few valid pixels.")
    _emit(45, "Robust standardisation...")
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med)))
    sigma = 1.4826 * mad if mad > 0 else float(np.std(v))
    if sigma <= 1e-9:
        # The rasters differ only by a constant offset: nothing changed locally.
        z = np.where(np.isnan(d), np.nan, 0.0)
    else:
        z = (d - med) / sigma

    cls = np.where(np.isnan(z), 0, np.where(z >= z_threshold, 3, np.where(z <= -z_threshold, 1, 2))).astype(np.float64)
    if ndimage is not None and min_area_px > 1:
        for code in (1, 3):
            lab, nlab = ndimage.label(cls == code, structure=np.ones((3, 3)))
            if nlab:
                sizes = np.bincount(lab.ravel())
                small = sizes < min_area_px
                small[0] = False
                cls[small[lab]] = 2
    _emit(80, "Writing change products...")
    outs = {
        "difference": rio.write_array(ri, _tagged(out_prefix, "diff") + ".tif", d, "Float32", float("nan"),
                                      "After minus before"),
        "z": rio.write_array(ri, _tagged(out_prefix, "z") + ".tif", z, "Float32", float("nan"), "Robust change z-score"),
        "class": rio.write_array(ri, _tagged(out_prefix, "class") + ".tif", cls, "Byte", 0, "Change class"),
    }
    rio.set_categories(outs["class"], ["", "Significant cooling", "No significant change", "Significant warming"],
                       {1: (69, 117, 181), 2: (190, 190, 190), 3: (214, 47, 39)})
    _emit(100, "Change detection complete.")
    return {"status": "SUCCESS", "outputs": outs, "scene_shift": med, "robust_sigma": sigma,
            "warming_px": int((cls == 3).sum()), "cooling_px": int((cls == 1).sum())}


# ─────────────────────────────────────────────────────────────────────────────
# Gradient & local contrast
# ─────────────────────────────────────────────────────────────────────────────

def thermal_gradient(input_path: str, out_prefix: str, contrast_radius_px: int = 7,
                     progress_callback=None, is_cancelled=None, _force_tiles: int = 0) -> Dict[str, Any]:
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    if _res.fits_in_memory(input_path, "gradient") is False or _force_tiles:
        _emit(1, "Large scene: processing in tiles...")
        return _tiled.gradient_tiled(input_path, out_prefix, contrast_radius_px, progress_callback,
                                     is_cancelled, **({"tile": _force_tiles} if _force_tiles else {}))

    t, ri = rio.read_float(input_path)
    cx, cy = rio.cell_size_metres(ri)
    fill = np.where(np.isnan(t), np.nanmean(t), t)
    _emit(20, "Horn gradient...")
    gpu_res = gpu_horn_gradient(t, cx, cy)
    if gpu_res is not None:
        mag, direction = gpu_res
    else:
        p = np.pad(fill, 1, mode="edge")
        a, b, c = p[:-2, :-2], p[:-2, 1:-1], p[:-2, 2:]
        d, f = p[1:-1, :-2], p[1:-1, 2:]
        g, h, i = p[2:, :-2], p[2:, 1:-1], p[2:, 2:]
        dx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * cx)
        dy = ((a + 2 * b + c) - (g + 2 * h + i)) / (8.0 * cy)   # north-positive
        mag = np.hypot(dx, dy)
        # Direction of steepest warming, compass degrees clockwise from north.
        direction = (np.degrees(np.arctan2(dx, dy)) + 360.0) % 360.0
        mag[np.isnan(t)] = np.nan
        direction[np.isnan(t)] = np.nan

    _emit(55, "Local thermal contrast...")
    gpu_contrast = gpu_disk_convolve(t, contrast_radius_px)
    if gpu_contrast is not None:
        local = gpu_contrast
    else:
        kernel = _disk(contrast_radius_px)
        valid = ~np.isnan(t)
        s = ndimage.convolve(np.where(valid, t, 0.0), kernel, mode="constant")
        w = ndimage.convolve(valid.astype(np.float64), kernel, mode="constant")
        with np.errstate(invalid="ignore", divide="ignore"):
            local = t - s / w
        local[~valid] = np.nan

    outs = {
        "magnitude": rio.write_array(ri, _tagged(out_prefix, "mag") + ".tif", mag, "Float32", float("nan"),
                                     "Thermal gradient (deg per m)"),
        "direction": rio.write_array(ri, _tagged(out_prefix, "dir") + ".tif", direction, "Float32", float("nan"),
                                     "Warming direction (deg from north)"),
        "contrast": rio.write_array(ri, _tagged(out_prefix, "contrast") + ".tif", local, "Float32", float("nan"),
                                    "Local contrast T - focal mean"),
    }
    _emit(100, "Gradient analysis complete.")
    return {"status": "SUCCESS", "outputs": outs, "cell_size_m": [cx, cy],
            "max_gradient": float(np.nanmax(mag)), "p99_gradient": float(np.nanpercentile(mag, 99))}
