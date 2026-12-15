"""
TIPS Aggregation Engine
=======================

Block aggregation of a single-band raster, following ArcGIS *Aggregate*.

Every ``factor x factor`` block of input cells is summarised into one value
using the selected statistic. Two output layouts are offered:

``grid="original"`` (default)
    The output keeps the input's exact dimensions and geotransform; each block's
    statistic is written to every cell of that block. Effective resolution
    becomes ``factor x`` coarser while the image size, extent and pixel grid are
    unchanged -- the product overlays and compares cell-for-cell with its source.

``grid="coarse"``
    ArcGIS behaviour: one output cell per block, cell size multiplied by factor.

Extent handling (ArcGIS ``EXPAND`` / ``TRUNCATE``)
    Blocks that overhang the right or bottom edge are either computed from the
    cells they do contain (expand) or dropped (truncate).

NoData handling (ArcGIS "Ignore NoData")
    When ignored, statistics use only the valid cells of a block; otherwise any
    NoData cell makes the whole block NoData.
"""

from __future__ import annotations

import math
import warnings
from typing import Any, Dict

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio


def _mode(block_values: np.ndarray, minority: bool) -> np.ndarray:
    """Majority / minority per row of an (n, k) array, ignoring NaN.

    Ties resolve to the smallest value, which makes the result deterministic.
    """
    out = np.full(block_values.shape[0], np.nan)
    srt = np.sort(block_values, axis=1)
    for i in range(srt.shape[0]):
        v = srt[i][~np.isnan(srt[i])]
        if not v.size:
            continue
        u, c = np.unique(v, return_counts=True)
        pick = np.argmin(c) if minority else np.argmax(c)
        out[i] = u[pick]
    return out


def _centre(blocks: np.ndarray, f: int) -> np.ndarray:
    # Cell nearest the geometric centre of the block (index f//2, f//2).
    return blocks[:, (f // 2) * f + (f // 2)]


STATISTICS = {
    "mean": ("Mean", lambda b, f: np.nanmean(b, axis=1)),
    "median": ("Median", lambda b, f: np.nanmedian(b, axis=1)),
    "min": ("Minimum", lambda b, f: np.nanmin(b, axis=1)),
    "max": ("Maximum", lambda b, f: np.nanmax(b, axis=1)),
    "sum": ("Sum", lambda b, f: np.where(np.all(np.isnan(b), axis=1), np.nan, np.nansum(b, axis=1))),
    "range": ("Range", lambda b, f: np.nanmax(b, axis=1) - np.nanmin(b, axis=1)),
    "std": ("Standard deviation", lambda b, f: np.nanstd(b, axis=1)),
    "variety": ("Variety (distinct values)", None),
    "majority": ("Majority", lambda b, f: _mode(b, False)),
    "minority": ("Minority", lambda b, f: _mode(b, True)),
    "count": ("Count of valid cells", lambda b, f: np.sum(~np.isnan(b), axis=1).astype(np.float64)),
    "centre": ("Centre cell (preserve original value)", lambda b, f: _centre(b, f)),
}


def _variety(b: np.ndarray) -> np.ndarray:
    out = np.full(b.shape[0], np.nan)
    for i in range(b.shape[0]):
        v = b[i][~np.isnan(b[i])]
        if v.size:
            out[i] = float(np.unique(v).size)
    return out


def aggregate(
    input_path: str,
    output_path: str,
    factor: int = 3,
    statistic: str = "mean",
    grid: str = "original",
    extent: str = "expand",
    ignore_nodata: bool = True,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    f = int(factor)
    if f < 2:
        raise ValueError("The cell factor must be 2 or greater.")
    if statistic not in STATISTICS:
        raise ValueError("Unknown statistic '{}'.".format(statistic))
    ri = rio.info(input_path)

    if extent == "truncate":
        nby, nbx = ri.height // f, ri.width // f
    else:
        nby, nbx = int(math.ceil(ri.height / float(f))), int(math.ceil(ri.width / float(f)))
    if nby == 0 or nbx == 0:
        raise ValueError("The cell factor is larger than the raster.")

    gt = ri.gt
    if grid == "coarse":
        out_gt = (gt[0], gt[1] * f, gt[2] * f, gt[3], gt[4] * f, gt[5] * f)
        out_w, out_h = nbx, nby
    else:
        out_gt = gt
        out_w, out_h = ri.width, ri.height

    src = rio.gdal.Open(ri.path)
    band = src.GetRasterBand(1)
    out = rio.create_like(ri, output_path, "Float32", float("nan"), width=out_w, height=out_h, gt=out_gt)
    ob = out.GetRasterBand(1)

    # Process whole block-rows at a time so memory is bounded by one strip.
    rows_per_strip = max(1, 2048 // f)
    fn = STATISTICS[statistic][1]
    try:
        for s0 in range(0, nby, rows_per_strip):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Aggregation cancelled.")
            s1 = min(nby, s0 + rows_per_strip)
            y0 = s0 * f
            y1 = min(ri.height, s1 * f)
            x1 = min(ri.width, nbx * f)
            a = rio.to_float(band.ReadAsArray(0, y0, x1, y1 - y0), ri.nodata)

            ph, pw = (s1 - s0) * f, nbx * f
            if a.shape != (ph, pw):
                padded = np.full((ph, pw), np.nan)
                padded[:a.shape[0], :a.shape[1]] = a
                a = padded

            blocks = a.reshape(s1 - s0, f, nbx, f).transpose(0, 2, 1, 3).reshape(-1, f * f)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=RuntimeWarning)
                vals = _variety(blocks) if statistic == "variety" else fn(blocks, f)
            if not ignore_nodata:
                vals = np.where(np.any(np.isnan(blocks), axis=1), np.nan, vals)
            vals = vals.reshape(s1 - s0, nbx)

            if grid == "coarse":
                ob.WriteArray(vals.astype(np.float32), 0, s0)
            else:
                full = np.repeat(np.repeat(vals, f, axis=0), f, axis=1)
                h = min(ph, ri.height - y0)
                w = min(pw, ri.width)
                strip = full[:h, :w].astype(np.float32)
                if extent == "truncate":
                    # Cells outside complete blocks carry no aggregate.
                    strip_full = np.full((min(y1 - y0, ri.height - y0), ri.width), np.nan, dtype=np.float32)
                    strip_full[:strip.shape[0], :strip.shape[1]] = strip
                    strip = strip_full
                ob.WriteArray(strip, 0, y0)
            _emit(3 + 95.0 * s1 / nby, "Aggregating block rows {}/{}".format(s1, nby))
        if grid != "coarse" and extent == "truncate" and nby * f < ri.height:
            tail = np.full((ri.height - nby * f, ri.width), np.nan, dtype=np.float32)
            ob.WriteArray(tail, 0, nby * f)
        ob.FlushCache()
        try:
            ob.ComputeStatistics(False)
        except Exception:
            pass
    finally:
        ob = None
        out = None
        src = None

    rx, ry = ri.res
    _emit(100, "Aggregation complete.")
    return {
        "status": "SUCCESS",
        "output_path": str(output_path),
        "factor": f,
        "statistic": statistic,
        "grid": grid,
        "output_size": [out_w, out_h],
        "effective_resolution": [rx * f, ry * f],
        "blocks": [nbx, nby],
    }
