"""Tile-based versions of the whole-scene analyses, for rasters too large for memory.

The mathematics is the same as the in-memory implementations in advanced_engine.py. Each
tile is read with a halo wide enough that every output pixel sees exactly the neighbours it
would see on the whole scene, and scene-wide quantities (mean, standard deviation, the
empirical null, the false-discovery-rate threshold) are gathered in a first pass. Only one
tile is ever in memory, so peak memory does not grow with the size of the scene.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import numpy as np

try:
    from . import raster_io as rio
    from .gpu_utils import gpu_horn_gradient, gpu_disk_convolve, gpu_getis_ord_convolve
    from .naming import tagged as _tagged
except (ImportError, ValueError):
    from core import raster_io as rio
    from core.gpu_utils import gpu_horn_gradient, gpu_disk_convolve, gpu_getis_ord_convolve
    from core.naming import tagged as _tagged
try:
    from scipy import ndimage
    from scipy.special import erfc
except ImportError:  # pragma: no cover
    ndimage = erfc = None

TILE = 1024
Z_LIMIT, Z_BIN = 200.0, 0.002           # z histogram for the empirical null: 0.002 resolution


def _disk(r):
    r = int(r)
    y, x = np.ogrid[-r:r + 1, -r:r + 1]
    return (x * x + y * y <= r * r).astype(np.float64)


def _tiles(w, h, tile):
    for y in range(0, h, tile):
        for x in range(0, w, tile):
            yield x, y, min(tile, w - x), min(tile, h - y)


def _region(ds, w, h, x, y, xs, ys, margin):
    """Read the tile plus a margin (clipped to the scene). Returns array and core offset in it."""
    x0, y0 = max(0, x - margin), max(0, y - margin)
    x1, y1 = min(w, x + xs + margin), min(h, y + ys + margin)
    return rio.read_block(ds, x0, y0, x1 - x0, y1 - y0), x - x0, y - y0


def _band_writer(ri, path, dtype, nodata, desc):
    ds = rio.create_like(ri, path, dtype, nodata)
    b = ds.GetRasterBand(1)
    if desc:
        b.SetDescription(desc)
    return ds, b


def _finish(ds, band):
    band.FlushCache()
    try:
        band.ComputeStatistics(False)
    except Exception:
        pass
    return getattr(ds, "_actual_path", None)


def _hist_median(hist, edges):
    c = np.cumsum(hist)
    total = c[-1]
    i = int(np.searchsorted(c, total / 2.0))
    prev = c[i - 1] if i else 0
    frac = (total / 2.0 - prev) / max(hist[i], 1)
    return float(edges[i] + frac * (edges[i + 1] - edges[i]))


def hotspot_tiled(input_path, out_prefix, radius_px=5, fdr=True, background_radius_px=0,
                  empirical_null=True, progress_callback=None, is_cancelled=None, tile=TILE) -> Dict[str, Any]:
    def emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    def cancelled():
        return bool(is_cancelled and is_cancelled())

    ri = rio.info(input_path)
    ds = rio.gdal.Open(ri.path)
    w, h = ri.width, ri.height
    bg = int(background_radius_px or 0)
    halo_bg = int(4 * bg + 1) if bg > 0 else 0       # gaussian_filter truncates at 4 sigma
    margin = int(radius_px) + halo_bg
    kernel = _disk(radius_px)
    tiles = list(_tiles(w, h, tile))

    def tile_x(x, y, xs, ys):
        a, cx, cy = _region(ds, w, h, x, y, xs, ys, margin)
        if bg > 0:
            vm = ~np.isnan(a)
            num = ndimage.gaussian_filter(np.where(vm, a, 0.0), bg, mode="nearest")
            den = ndimage.gaussian_filter(vm.astype(np.float64), bg, mode="nearest")
            with np.errstate(invalid="ignore", divide="ignore"):
                a = a - num / den
        return a, cx, cy

    # pass 1: scene mean and standard deviation (combined per tile, numerically stable)
    n, mean, m2 = 0, 0.0, 0.0
    for k, (x, y, xs, ys) in enumerate(tiles):
        if cancelled():
            return {"status": "CANCELLED"}
        a, cx, cy = tile_x(x, y, xs, ys)
        v = a[cy:cy + ys, cx:cx + xs]
        v = v[~np.isnan(v)]
        if v.size:
            tm, tv = float(v.mean()), float(v.var())
            tn = v.size
            delta = tm - mean
            tot = n + tn
            m2 += tv * tn + delta * delta * n * tn / tot
            mean += delta * tn / tot
            n = tot
        emit(2 + 18 * (k + 1) / len(tiles), "Scene statistics...")
    if n < 30:
        raise ValueError("Too few valid pixels for a reliable Gi* analysis.")
    xbar = mean
    s = math.sqrt(m2 / n)
    if s <= 0:
        raise ValueError("The raster is constant; no hot spots can exist.")

    # pass 2: Gi* z-scores per tile, written straight to disk, plus a histogram of z
    z_path = _tagged(out_prefix, "z") + ".tif"
    dz, bz = _band_writer(ri, z_path, "Float32", float("nan"), "Gi* z-score")
    z_path = getattr(dz, "_actual_path", z_path)
    nb = int(2 * Z_LIMIT / Z_BIN)
    edges = np.linspace(-Z_LIMIT, Z_LIMIT, nb + 1)
    hist = np.zeros(nb, dtype=np.int64)
    for k, (x, y, xs, ys) in enumerate(tiles):
        if cancelled():
            return {"status": "CANCELLED"}
        a, cx, cy = tile_x(x, y, xs, ys)
        valid = ~np.isnan(a)
        xf = np.where(valid, a, 0.0)
        vf = valid.astype(np.float64)
        g = gpu_getis_ord_convolve(xf, vf, radius_px)
        if g is not None:
            sum_wx, wt = g
        else:
            sum_wx = ndimage.convolve(xf, kernel, mode="constant", cval=0.0)
            wt = ndimage.convolve(vf, kernel, mode="constant", cval=0.0)
        sl = (slice(cy, cy + ys), slice(cx, cx + xs))
        sum_wx, wt, vcore = sum_wx[sl], wt[sl], valid[sl]
        with np.errstate(invalid="ignore", divide="ignore"):
            z = (sum_wx - xbar * wt) / (s * np.sqrt((n * wt - wt * wt) / (n - 1.0)))
        z[~vcore | (wt < 2)] = np.nan
        bz.WriteArray(z.astype(np.float32), x, y)
        zf = z[np.isfinite(z)]
        if zf.size:
            hist += np.histogram(np.clip(zf, -Z_LIMIT + 1e-6, Z_LIMIT - 1e-6), bins=edges)[0]
        emit(20 + 40 * (k + 1) / len(tiles), "Gi* z-scores...")
    _finish(dz, bz)
    dz = None
    m = int(hist.sum())
    if m == 0:
        raise ValueError("No valid Gi* values could be computed.")

    # scene-wide calibration from the z histogram (0.002 resolution)
    centres = 0.5 * (edges[:-1] + edges[1:])
    null_centre, null_scale = 0.0, 1.0
    if empirical_null:
        null_centre = _hist_median(hist, edges)
        dev = np.abs(centres - null_centre)
        order = np.argsort(dev)
        c = np.cumsum(hist[order])
        j = int(np.searchsorted(c, m / 2.0))
        mad = float(dev[order][min(j, nb - 1)])
        null_scale = 1.4826 * mad if mad > 0 else 1.0
    p_bin = erfc(np.abs((centres - null_centre) / null_scale) / math.sqrt(2.0))
    if fdr:
        crit = {}
        order = np.argsort(p_bin)
        pc = p_bin[order]
        rank_hi = np.cumsum(hist[order])
        for alpha in (0.10, 0.05, 0.01):
            ok = np.nonzero((hist[order] > 0) & (pc <= alpha * rank_hi / m))[0]
            crit[alpha] = float(pc[ok[-1]]) if ok.size else 0.0
    else:
        crit = {0.10: 0.10, 0.05: 0.05, 0.01: 0.01}

    # pass 3: p-values and confidence classes per tile
    p_path = _tagged(out_prefix, "p") + ".tif"
    b_path = _tagged(out_prefix, "class") + ".tif"
    dp, bp = _band_writer(ri, p_path, "Float32", float("nan"), "Gi* p-value")
    db, bb = _band_writer(ri, b_path, "Byte", 0, "Gi* confidence bin")
    p_path, b_path = getattr(dp, "_actual_path", p_path), getattr(db, "_actual_path", b_path)
    dzr = rio.gdal.Open(z_path)
    bzr = dzr.GetRasterBand(1)
    counts = np.zeros(8, dtype=np.int64)
    for k, (x, y, xs, ys) in enumerate(tiles):
        z = bzr.ReadAsArray(x, y, xs, ys).astype(np.float64)
        z[~np.isfinite(z)] = np.nan
        zt = (z - null_centre) / null_scale
        p = erfc(np.abs(zt) / math.sqrt(2.0))
        bins = np.zeros(z.shape, dtype=np.float64)
        for level, conf in ((0.10, 1), (0.05, 2), (0.01, 3)):
            sig = (p <= crit[level]) & ~np.isnan(z)
            bins[sig & (zt > 0)] = conf
            bins[sig & (zt < 0)] = -conf
        bins[np.isnan(z)] = np.nan
        coded = np.where(np.isnan(bins), 0, bins + 4)
        bp.WriteArray(p.astype(np.float32), x, y)
        bb.WriteArray(coded.astype(np.uint8), x, y)
        counts += np.bincount(coded.astype(np.int64).ravel(), minlength=8)[:8]
        emit(60 + 38 * (k + 1) / len(tiles), "Confidence classes...")
    _finish(dp, bp)
    _finish(db, bb)
    dp = db = dzr = None
    names = ["", "Cold spot 99%", "Cold spot 95%", "Cold spot 90%", "Not significant",
             "Hot spot 90%", "Hot spot 95%", "Hot spot 99%"]
    colors = {1: (69, 117, 181), 2: (132, 158, 194), 3: (192, 204, 190), 4: (200, 200, 200),
              5: (250, 185, 132), 6: (237, 117, 81), 7: (214, 47, 39)}
    rio.set_categories(b_path, names, colors)
    emit(100, "Hot spot analysis complete.")
    return {"status": "SUCCESS", "outputs": {"z": z_path, "p": p_path, "bins": b_path},
            "counts": {names[c]: int(counts[c]) for c in range(1, 8)}, "mean": xbar, "std": s, "n": n,
            "fdr": fdr, "null_centre": null_centre, "null_scale": null_scale,
            "critical_p": {str(k): v for k, v in crit.items()}, "legend": names, "colors": colors,
            "tiled": True}


def gradient_tiled(input_path, out_prefix, contrast_radius_px=7, progress_callback=None,
                   is_cancelled=None, tile=TILE) -> Dict[str, Any]:
    def emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    ri = rio.info(input_path)
    ds = rio.gdal.Open(ri.path)
    w, h = ri.width, ri.height
    cx, cy = rio.cell_size_metres(ri)
    R = int(contrast_radius_px)
    margin = max(1, R)
    kernel = _disk(R)
    tiles = list(_tiles(w, h, tile))

    n, tot = 0, 0.0                                   # scene mean fills NoData for the Horn operator
    for k, (x, y, xs, ys) in enumerate(tiles):
        a = rio.read_block(ds, x, y, xs, ys)
        v = a[~np.isnan(a)]
        n += v.size
        tot += float(v.sum(dtype=np.float64))
        emit(2 + 8 * (k + 1) / len(tiles), "Scene statistics...")
    gmean = tot / n if n else 0.0

    outs, bands, dss, paths = {}, {}, {}, {}
    spec = {"magnitude": ("mag", "Thermal gradient (deg per m)"), "direction": ("dir", "Warming direction (deg from north)"),
            "contrast": ("contrast", "Local contrast T - focal mean")}
    for key, (tag, desc) in spec.items():
        p = _tagged(out_prefix, tag) + ".tif"
        d, b = _band_writer(ri, p, "Float32", float("nan"), desc)
        dss[key], bands[key], paths[key] = d, b, getattr(d, "_actual_path", p)
    max_g, samples = 0.0, []
    for k, (x, y, xs, ys) in enumerate(tiles):
        if is_cancelled and is_cancelled():
            return {"status": "CANCELLED"}
        t, ox, oy = _region(ds, w, h, x, y, xs, ys, margin)
        # Horn: scene-mean fill, edge replication only at the true scene border
        fill = np.where(np.isnan(t), gmean, t)
        top, left = (1 if y == 0 else 0), (1 if x == 0 else 0)
        bottom, right = (1 if y + ys >= h else 0), (1 if x + xs >= w else 0)
        fp = np.pad(fill, ((top, bottom), (left, right)), mode="edge")
        # the 1-px ring around the core, expressed in fp coordinates
        r0, c0 = oy - 1 + top, ox - 1 + left
        ring = fp[r0:r0 + ys + 2, c0:c0 + xs + 2]
        g = gpu_horn_gradient(ring, cx, cy)
        if g is not None:
            mag, direction = g[0][1:-1, 1:-1], g[1][1:-1, 1:-1]
        else:
            a_, b_, c_ = ring[:-2, :-2], ring[:-2, 1:-1], ring[:-2, 2:]
            d_, f_ = ring[1:-1, :-2], ring[1:-1, 2:]
            g_, h_, i_ = ring[2:, :-2], ring[2:, 1:-1], ring[2:, 2:]
            dx = ((c_ + 2 * f_ + i_) - (a_ + 2 * d_ + g_)) / (8.0 * cx)
            dy = ((a_ + 2 * b_ + c_) - (g_ + 2 * h_ + i_)) / (8.0 * cy)
            mag = np.hypot(dx, dy)
            direction = (np.degrees(np.arctan2(dx, dy)) + 360.0) % 360.0
        core = t[oy:oy + ys, ox:ox + xs]
        mag = np.where(np.isnan(core), np.nan, mag)
        direction = np.where(np.isnan(core), np.nan, direction)
        valid = ~np.isnan(t)
        s_ = ndimage.convolve(np.where(valid, t, 0.0), kernel, mode="constant")
        wt = ndimage.convolve(valid.astype(np.float64), kernel, mode="constant")
        with np.errstate(invalid="ignore", divide="ignore"):
            local = (t - s_ / wt)[oy:oy + ys, ox:ox + xs]
        local[np.isnan(core)] = np.nan
        bands["magnitude"].WriteArray(mag.astype(np.float32), x, y)
        bands["direction"].WriteArray(direction.astype(np.float32), x, y)
        bands["contrast"].WriteArray(local.astype(np.float32), x, y)
        mv = mag[np.isfinite(mag)]
        if mv.size:
            max_g = max(max_g, float(mv.max()))
            samples.append(mv[::max(1, mv.size // 20000)])
        emit(10 + 88 * (k + 1) / len(tiles), "Gradient and local contrast...")
    for key in spec:
        _finish(dss[key], bands[key])
    dss.clear()
    p99 = float(np.percentile(np.concatenate(samples), 99)) if samples else float("nan")
    emit(100, "Gradient analysis complete.")
    return {"status": "SUCCESS", "outputs": paths, "cell_size_m": [cx, cy],
            "max_gradient": max_g, "p99_gradient": p99, "tiled": True}
