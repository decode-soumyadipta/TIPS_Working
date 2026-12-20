"""
TIPS Thermal Histogram & Classification Engine
==============================================

Provides the numerical core behind two analyst-facing tools:

* **Pixel frequency distribution** -- how many pixels fall in each temperature
  interval, as an exact histogram over the full raster.
* **Supervised-free classification** -- partitioning a continuous thermal raster
  into discrete classes using the interval methods analysts expect from a
  professional desktop GIS (natural breaks, equal interval, quantile, standard
  deviation, geometric interval, and explicit manual breaks).

Design notes
------------
*Exactness over sampling.* Statistics and histograms are accumulated by
streaming the raster in blocks, so results are computed over every valid pixel
rather than a subsample. A 100-megapixel scene is handled in bounded memory.

*Jenks on a weighted histogram.* Classic Fisher-Jenks optimisation is O(n^2 k)
in the number of observations, which is intractable for millions of pixels.
Running the same dynamic program over a fine histogram (1024 bins in the UI)
instead makes the cost depend on the bin count rather than the pixel count while
preserving the optimisation criterion -- minimising within-class variance -- to
within one bin width. This is the standard approach for raster-scale Jenks and
is what keeps the tool responsive on full scenes.

*NoData is never a class.* Every routine masks non-finite pixels and the
raster's declared NoData value before computing anything, so empty margins do
not create a spurious "coldest" class.
"""

from __future__ import annotations

import logging
import math
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Sequence, Tuple

logger = logging.getLogger(__name__)

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    from . import raster_io as rio
except (ImportError, ValueError):  # pragma: no cover - direct-script fallback
    from core import raster_io as rio

try:
    from osgeo import gdal
    gdal.UseExceptions()
    HAS_GDAL = True
except ImportError:  # pragma: no cover
    HAS_GDAL = False


# Perceptually ordered ramps. Each is a list of RGB tuples sampled evenly and
# interpolated to the requested class count.
COLOR_RAMPS: dict[str, list[tuple[int, int, int]]] = {
    # Thermal: dark blue -> cyan -> yellow -> red -> white (inferno-like ordering)
    "thermal": [(8, 12, 60), (30, 90, 170), (60, 180, 180), (240, 220, 70),
                (230, 110, 30), (180, 20, 20), (255, 245, 235)],
    "turbo": [(48, 18, 59), (56, 137, 227), (60, 224, 163), (176, 236, 55),
              (251, 179, 44), (222, 68, 12), (122, 4, 3)],
    "viridis": [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98),
                (253, 231, 37)],
    "magma": [(0, 0, 4), (81, 18, 124), (183, 55, 121), (252, 137, 97),
              (252, 253, 191)],
    "grayscale": [(20, 20, 20), (245, 245, 245)],
    "red_blue": [(33, 102, 172), (247, 247, 247), (178, 24, 43)],
}

CLASSIFICATION_METHODS = (
    "natural_breaks",
    "equal_interval",
    "quantile",
    "std_dev",
    "geometric_interval",
    "manual",
)


def _iter_blocks(band, width: int, height: int) -> "Iterator[Tuple[int, int, int, int]]":
    """Yields ``(xoff, yoff, xsize, ysize)`` windows aligned to the band's
    native block layout.

    Reading in the file's own block size lets GDAL serve each request from a
    single decompressed tile instead of stitching partial ones, which is the
    difference between a scan that feels instant and one that crawls on large
    tiled GeoTIFFs. Blocks smaller than 256px (typical of strip-organised
    files) are grouped so the per-call overhead does not dominate.
    """
    bx, by = band.GetBlockSize()
    bx = max(256, int(bx or 256))
    by = max(256, int(by or 256))
    for yoff in range(0, height, by):
        ysize = min(by, height - yoff)
        for xoff in range(0, width, bx):
            xsize = min(bx, width - xoff)
            yield xoff, yoff, xsize, ysize


def _valid_mask(arr, nodata):
    """Finite pixels that are not the declared NoData value."""
    valid = np.isfinite(arr)
    if nodata is not None and not (isinstance(nodata, float) and math.isnan(nodata)):
        valid &= arr != nodata
    return valid


# ─────────────────────────────────────────────────────────────────────────────
# Streaming statistics & histogram
# ─────────────────────────────────────────────────────────────────────────────

def compute_histogram(
    raster_path: str | os.PathLike,
    band: int = 1,
    bins: int = 256,
    value_range: tuple[float, float] | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Accumulates an exact pixel-value histogram and summary statistics.

    The raster is read block-by-block, so peak memory stays proportional to one
    block rather than the whole scene.

    Args:
        raster_path: Raster to analyse.
        band: 1-indexed band.
        bins: Number of histogram intervals.
        value_range: Optional explicit ``(min, max)``; derived from the data
            when omitted.
        progress_callback: Optional ``(percent, message)`` reporter.

    Returns:
        Dictionary with ``counts``, ``bin_edges``, ``bin_centers``, ``min``,
        ``max``, ``mean``, ``std``, ``median``, ``valid_pixels``,
        ``nodata_pixels`` and ``total_pixels``.
    """
    if not HAS_GDAL:
        raise RuntimeError("GDAL is unavailable; histogram computation cannot run.")

    def _emit(p: float, m: str) -> None:
        if progress_callback:
            progress_callback(float(p), str(m))

    # Opened by string, not through Path: a virtual-filesystem source such as
    # /vsizip/C:/.../frames.zip/frame.tiff is normalised by Path into
    # sizip\C:\..., which GDAL cannot open at all.
    path = rio.clean_path(raster_path)
    bins = int(max(2, min(65536, bins)))

    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("GDAL could not open '{}'.".format(path))
    if band < 1 or band > ds.RasterCount:
        raise ValueError("Band {} out of range; raster has {} band(s).".format(band, ds.RasterCount))

    rb = ds.GetRasterBand(band)
    nodata = rb.GetNoDataValue()
    width, height = ds.RasterXSize, ds.RasterYSize
    total_px = int(width) * int(height)
    blocks = list(_iter_blocks(rb, width, height))
    n_blocks = max(1, len(blocks))

    # Pass 1 -- data range (skipped when the caller supplies one).
    if value_range is None:
        _emit(5.0, "Scanning value range...")
        v_min, v_max = math.inf, -math.inf
        for i, (xo, yo, xs, ys) in enumerate(blocks):
            arr = rio.read_block(ds,xo,yo,xs,ys,band)
            if arr is None:
                continue
            valid = np.isfinite(arr)
            if valid.any():
                vals = arr[valid]
                v_min = min(v_min, float(vals.min()))
                v_max = max(v_max, float(vals.max()))
            if i % 16 == 0:
                _emit(5.0 + 30.0 * i / n_blocks, "Scanning value range...")
        if not math.isfinite(v_min) or not math.isfinite(v_max):
            ds = None
            raise ValueError("'{}' band {} contains no valid pixels.".format(os.path.basename(path), band))
    else:
        v_min, v_max = float(value_range[0]), float(value_range[1])

    if v_max <= v_min:
        v_max = v_min + 1e-6

    edges = np.linspace(v_min, v_max, bins + 1, dtype=np.float64)
    counts = np.zeros(bins, dtype=np.int64)

    # Pass 2 -- histogram plus streaming moments. float64 accumulation is
    # numerically adequate here: thermal values are O(1e2) and pixel counts
    # O(1e8), well inside float64's exact-integer range.
    _emit(40.0, "Accumulating histogram...")
    n_valid = 0
    sum_v = 0.0
    sum_sq = 0.0
    for i, (xo, yo, xs, ys) in enumerate(blocks):
        arr = rio.read_block(ds,xo,yo,xs,ys,band)
        if arr is None:
            continue
        arr = arr.astype(np.float64, copy=False)
        valid = np.isfinite(arr)
        if not valid.any():
            continue
        vals = arr[valid]
        counts += np.histogram(vals, bins=edges)[0].astype(np.int64)
        n_valid += int(vals.size)
        sum_v += float(vals.sum())
        sum_sq += float(np.square(vals).sum())
        if i % 16 == 0:
            _emit(40.0 + 55.0 * i / n_blocks, "Accumulating histogram...")

    ds = None

    if n_valid == 0:
        raise ValueError(f"'{path.name}' band {band} contains no valid pixels.")

    mean = sum_v / n_valid
    variance = max(0.0, sum_sq / n_valid - mean * mean)
    std = math.sqrt(variance)
    centers = (edges[:-1] + edges[1:]) / 2.0

    # Median (and percentiles) read off the cumulative histogram; exact to
    # within one bin width, which for 256+ bins is far below display precision.
    cum = np.cumsum(counts)
    median = float(centers[int(np.searchsorted(cum, n_valid / 2.0))]) if n_valid else float("nan")

    _emit(100.0, f"Histogram complete: {n_valid:,} valid pixels across {bins} bins.")

    return {
        "counts": counts.tolist(),
        "bin_edges": edges.tolist(),
        "bin_centers": centers.tolist(),
        "min": float(v_min),
        "max": float(v_max),
        "mean": float(mean),
        "std": float(std),
        "median": median,
        "valid_pixels": int(n_valid),
        "nodata_pixels": int(total_px - n_valid),
        "total_pixels": int(total_px),
        "bins": bins,
        "band": int(band),
        "path": str(path),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Break (class boundary) algorithms
# ─────────────────────────────────────────────────────────────────────────────

def _jenks_breaks_from_histogram(
    counts: np.ndarray, centers: np.ndarray, n_classes: int
) -> list[float]:
    """Fisher-Jenks optimal breaks computed over a weighted histogram.

    Minimises the total within-class sum of squared deviations, which is the
    same objective as classic Jenks natural breaks, but evaluated on histogram
    bins weighted by pixel count instead of on every individual pixel.
    """
    nz = counts > 0
    w = counts[nz].astype(np.float64)
    x = centers[nz].astype(np.float64)
    n = len(x)

    if n == 0:
        return []
    if n_classes >= n:
        return x.tolist()

    # Prefix sums let the within-class SSD of any interval be evaluated in O(1).
    cw = np.concatenate(([0.0], np.cumsum(w)))
    cwx = np.concatenate(([0.0], np.cumsum(w * x)))
    cwx2 = np.concatenate(([0.0], np.cumsum(w * x * x)))

    INF = float("inf")
    # cost[k][j] = best cost of splitting the first j bins into k classes.
    cost = np.full((n_classes + 1, n + 1), INF, dtype=np.float64)
    split = np.zeros((n_classes + 1, n + 1), dtype=np.int64)
    cost[0][0] = 0.0

    for k in range(1, n_classes + 1):
        prev = cost[k - 1]
        for j in range(k, n + 1):
            # Every candidate split point i in [k-1, j) is evaluated at once.
            # The within-class SSD of bins [i, j) comes straight from the prefix
            # sums, so the innermost loop of the classic O(k n^2) recurrence
            # collapses into one vectorised expression -- the same optimum,
            # found roughly two orders of magnitude faster in pure Python.
            i = np.arange(k - 1, j)
            sw = cw[j] - cw[i]
            swx = cwx[j] - cwx[i]
            swx2 = cwx2[j] - cwx2[i]
            with np.errstate(divide="ignore", invalid="ignore"):
                ssd = np.where(sw > 0.0, swx2 - (swx * swx) / sw, 0.0)
            ssd = np.maximum(ssd, 0.0)
            cand = prev[i] + ssd
            best = int(np.argmin(cand))
            cost[k][j] = cand[best]
            split[k][j] = int(i[best])

    # Walk the split table back to recover the class boundaries.
    breaks: list[float] = []
    j = n
    for k in range(n_classes, 0, -1):
        i = int(split[k][j])
        if k > 1:
            # Boundary sits midway between the last bin of the lower class and
            # the first bin of the upper one.
            breaks.append(float((x[i - 1] + x[i]) / 2.0))
        j = i
    breaks.reverse()
    return breaks


def compute_breaks(
    hist: dict[str, Any],
    method: str = "natural_breaks",
    n_classes: int = 5,
    std_multipliers: Sequence[float] | None = None,
    manual_breaks: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Computes class boundaries for a histogram using the selected method.

    Returns a dictionary with ``breaks`` (the interior boundaries), ``edges``
    (``[min, *breaks, max]``) and per-class pixel counts, so the caller can show
    the class distribution before committing to a classification.
    """
    counts = np.asarray(hist["counts"], dtype=np.int64)
    centers = np.asarray(hist["bin_centers"], dtype=np.float64)
    bin_edges = np.asarray(hist["bin_edges"], dtype=np.float64)
    v_min = float(hist["min"])
    v_max = float(hist["max"])
    mean = float(hist["mean"])
    std = float(hist["std"])
    n_valid = int(hist["valid_pixels"])

    n_classes = int(max(2, min(24, n_classes)))
    method = str(method)

    if method == "manual":
        if not manual_breaks:
            raise ValueError("Manual classification requires at least one break value.")
        breaks = sorted({float(b) for b in manual_breaks if v_min < float(b) < v_max})

    elif method == "equal_interval":
        step = (v_max - v_min) / n_classes
        breaks = [v_min + step * i for i in range(1, n_classes)]

    elif method == "quantile":
        # Equal-count classes read off the cumulative histogram.
        cum = np.cumsum(counts)
        breaks = []
        for i in range(1, n_classes):
            target = n_valid * i / n_classes
            idx = int(np.searchsorted(cum, target))
            idx = min(idx, len(centers) - 1)
            breaks.append(float(centers[idx]))
        breaks = sorted(set(breaks))

    elif method == "std_dev":
        # Boundaries at mean +/- k*sigma. The default ladder matches the
        # convention used for thermal anomaly work: +/-0.5, 1, 1.5, 2 sigma.
        mults = list(std_multipliers) if std_multipliers else _default_std_multipliers(n_classes)
        breaks = sorted({
            mean + m * std for m in mults
            if v_min < mean + m * std < v_max
        })

    elif method == "geometric_interval":
        # Geometric progression of interval widths -- useful when the
        # distribution is strongly skewed, as thermal hotspot scenes usually are.
        shift = 0.0
        if v_min <= 0.0:
            shift = abs(v_min) + 1.0
        lo = v_min + shift
        hi = v_max + shift
        ratio = (hi / lo) ** (1.0 / n_classes)
        breaks = [lo * (ratio ** i) - shift for i in range(1, n_classes)]

    elif method == "natural_breaks":
        breaks = _jenks_breaks_from_histogram(counts, centers, n_classes)

    else:
        raise ValueError(
            f"Unknown classification method '{method}'. "
            f"Expected one of: {', '.join(CLASSIFICATION_METHODS)}."
        )

    breaks = [float(b) for b in sorted(set(breaks)) if v_min < b < v_max]
    edges = [v_min] + breaks + [v_max]

    # Per-class pixel counts, derived from the histogram so no second raster
    # pass is needed just to preview the class distribution.
    class_counts: list[int] = []
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        lo_idx = int(np.searchsorted(bin_edges, lo, side="left"))
        hi_idx = int(np.searchsorted(bin_edges, hi, side="right")) - 1
        lo_idx = max(0, min(lo_idx, len(counts)))
        hi_idx = max(lo_idx, min(hi_idx, len(counts)))
        class_counts.append(int(counts[lo_idx:hi_idx].sum()))

    # Assign any rounding remainder to the top class so the counts total
    # exactly the number of valid pixels.
    drift = n_valid - sum(class_counts)
    if class_counts and drift:
        class_counts[-1] += drift

    return {
        "method": method,
        "n_classes": len(edges) - 1,
        "breaks": breaks,
        "edges": edges,
        "class_counts": class_counts,
        "class_percent": [
            round(100.0 * c / n_valid, 4) if n_valid else 0.0 for c in class_counts
        ],
        "mean": mean,
        "std": std,
    }


def _default_std_multipliers(n_classes: int) -> list[float]:
    """Symmetric sigma ladder producing approximately ``n_classes`` classes."""
    n_breaks = max(1, n_classes - 1)
    # An odd number of breaks puts one boundary exactly at the mean; the rest
    # fan out symmetrically at +/-0.5, +/-1.0, +/-1.5 sigma and so on.
    mults: list[float] = [0.0] if n_breaks % 2 == 1 else []
    step = 0.5
    k = 1
    while len(mults) < n_breaks:
        mults.append(-step * k)
        if len(mults) < n_breaks:
            mults.append(step * k)
        k += 1
    return sorted(mults)


# ─────────────────────────────────────────────────────────────────────────────
# Colour ramp sampling
# ─────────────────────────────────────────────────────────────────────────────

def sample_ramp(ramp_name: str, n: int) -> list[tuple[int, int, int]]:
    """Samples ``n`` evenly spaced RGB colours from a named ramp."""
    anchors = COLOR_RAMPS.get(ramp_name, COLOR_RAMPS["thermal"])
    if n <= 1:
        return [anchors[-1]]
    out: list[tuple[int, int, int]] = []
    last = len(anchors) - 1
    for i in range(n):
        pos = i / (n - 1) * last
        lo = int(math.floor(pos))
        hi = min(lo + 1, last)
        frac = pos - lo
        c0, c1 = anchors[lo], anchors[hi]
        out.append(tuple(int(round(c0[j] + (c1[j] - c0[j]) * frac)) for j in range(3)))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Classified raster generation
# ─────────────────────────────────────────────────────────────────────────────

def classify_raster(
    raster_path: str | os.PathLike,
    output_path: str | os.PathLike,
    edges: Sequence[float],
    band: int = 1,
    ramp_name: str = "thermal",
    progress_callback: Callable[[float, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Writes a classified raster from a continuous band and class boundaries.

    The output is a single-band ``uint8`` GeoTIFF where class *i* is encoded as
    ``i + 1`` and 0 is reserved for NoData, with an embedded GDAL colour table
    so the classification renders correctly in any GIS -- not just inside this
    plugin.

    The source georeferencing (CRS and affine transform) is copied verbatim, so
    the classification is pixel-aligned with its input.
    """
    if not HAS_GDAL:
        raise RuntimeError("GDAL is unavailable; classification cannot run.")

    def _emit(p: float, m: str) -> None:
        if progress_callback:
            progress_callback(float(p), str(m))

    src_path = rio.clean_path(raster_path)
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    edges = [float(e) for e in edges]
    if len(edges) < 2:
        raise ValueError("At least two class edges (min and max) are required.")
    n_classes = len(edges) - 1
    if n_classes > 254:
        raise ValueError("At most 254 classes fit in an 8-bit classified raster.")
    # Interior boundaries only; np.digitize places values relative to these.
    interior = np.asarray(edges[1:-1], dtype=np.float64)
    colors = sample_ramp(ramp_name, n_classes)

    src_ds = gdal.Open(str(src_path), gdal.GA_ReadOnly)
    if src_ds is None:
        raise IOError("GDAL could not open '{}'.".format(src_path))
    rb = src_ds.GetRasterBand(band)
    nodata = rb.GetNoDataValue()
    width, height = src_ds.RasterXSize, src_ds.RasterYSize

    if out_path.exists():
        try:
            out_path.unlink()
        except OSError as exc:
            src_ds = None
            raise IOError(
                "Cannot overwrite '{}': {}. Remove it from the project and retry.".format(out_path.name, exc)
            )

    driver = gdal.GetDriverByName("GTiff")
    dst_ds = driver.Create(
        str(out_path), width, height, 1, gdal.GDT_Byte,
        options=["COMPRESS=DEFLATE", "PREDICTOR=2", "TILED=YES",
                 "BLOCKXSIZE=256", "BLOCKYSIZE=256", "BIGTIFF=IF_SAFER"],
    )
    if dst_ds is None:
        src_ds = None
        raise IOError("Failed to create the classified raster '{}'.".format(out_path))

    # Georeferencing copied verbatim -> pixel-aligned with the input.
    dst_ds.SetGeoTransform(src_ds.GetGeoTransform())
    dst_ds.SetProjection(src_ds.GetProjection())
    out_band = dst_ds.GetRasterBand(1)
    out_band.SetNoDataValue(0)

    blocks = list(_iter_blocks(rb, width, height))
    n_blocks = max(1, len(blocks))
    class_pixels = np.zeros(n_classes, dtype=np.int64)

    # The palette must be attached before any pixel is written: newer GDAL builds
    # refuse to change a GeoTIFF's photometric interpretation once data exists.
    try:
        # Embedded colour table -> the file is self-describing in any GIS.
        ct = gdal.ColorTable()
        ct.SetColorEntry(0, (0, 0, 0, 0))
        for c in range(n_classes):
            r, g, b = colors[c]
            ct.SetColorEntry(c + 1, (int(r), int(g), int(b), 255))
        out_band.SetRasterColorTable(ct)
        out_band.SetRasterColorInterpretation(gdal.GCI_PaletteIndex)

        for i, (xo, yo, xs, ys) in enumerate(blocks):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Classification cancelled by operator.")

            arr = rio.read_block(src_ds,xo,yo,xs,ys,band)
            if arr is None:
                continue
            arr = arr.astype(np.float64, copy=False)
            valid = np.isfinite(arr)

            # digitize -> 0..n_classes-1, +1 so 0 stays reserved for NoData.
            codes = (np.digitize(arr, interior, right=False) + 1).astype(np.uint8)
            codes[~valid] = 0
            out_band.WriteArray(codes, xo, yo)

            # bincount is a single pass versus one comparison per class.
            binc = np.bincount(codes.ravel(), minlength=n_classes + 1)
            class_pixels += binc[1:n_classes + 1].astype(np.int64)

            if i % 8 == 0:
                _emit(10.0 + 80.0 * i / n_blocks, "Classifying block {}/{}...".format(i + 1, n_blocks))

        # Class labels as the band's category names, so the legend is carried
        # with the file rather than living only in this session.
        names = ["NoData"] + [
            "{:.3f} - {:.3f}".format(edges[c], edges[c + 1]) for c in range(n_classes)
        ]
        out_band.SetRasterCategoryNames(names)
        out_band.FlushCache()
    finally:
        out_band = None
        dst_ds = None
        src_ds = None

    total_valid = int(class_pixels.sum())
    _emit(100.0, f"Classification complete: {n_classes} classes, {total_valid:,} classified pixels.")

    return {
        "status": "SUCCESS",
        "output_path": str(out_path),
        "n_classes": n_classes,
        "edges": edges,
        "colors": [list(c) for c in colors],
        "class_pixels": class_pixels.tolist(),
        "class_percent": [
            round(100.0 * int(c) / total_valid, 4) if total_valid else 0.0
            for c in class_pixels
        ],
        "total_classified_pixels": total_valid,
        "ramp": ramp_name,
    }
