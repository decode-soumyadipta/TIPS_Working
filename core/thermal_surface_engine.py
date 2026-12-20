"""
TIPS Thermal Surface Engine
===========================

Builds a *thermal surface model* from a single-band temperature raster: a
DEM-like surface whose height is proportional to temperature, so heat
structure reads as relief -- warm plumes become ridges, cold water bodies
become basins.

Height model
    ``z = (T - T_low) * vertical_scale`` metres, where ``T_low`` is the lower
    clip percentile and ``vertical_scale`` is metres per degree. ``"auto"``
    chooses a scale giving a relief of 8% of the scene's ground width, which
    keeps the terrain legible whatever the temperature range.

Hillshade
    Horn (1981) slope/aspect on the surface, using the true ground size of a
    cell in metres (geographic rasters are converted at the scene latitude), so
    shading is geometrically consistent with the exported surface.

Products (all on the thermal raster's exact grid)
    surface GeoTIFF (float32 metres), hillshade GeoTIFF, colour relief RGB
    GeoTIFF, and optionally the EO image draped onto the relief.

Interactive rendering
    :func:`render_perspective` is a column-based perspective renderer (the
    "voxel space" technique) vectorised in NumPy. It needs no OpenGL, no QGIS
    3D view and no extra packages, and renders at interactive rates on a
    downsampled surface.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

import numpy as np

try:
    from .naming import tagged as _tagged
except ImportError:
    from core.naming import tagged as _tagged


try:
    from . import raster_io as rio
    from .classification_engine import COLOR_RAMPS
    from .gpu_utils import gpu_nan_gaussian, gpu_render_perspective
except (ImportError, ValueError):
    from core import raster_io as rio
    from core.classification_engine import COLOR_RAMPS
    from core.gpu_utils import gpu_nan_gaussian, gpu_render_perspective

try:
    from scipy import ndimage
except ImportError:  # pragma: no cover
    ndimage = None


RAMPS = dict(COLOR_RAMPS)
RAMPS["ironbow"] = [(4, 6, 38), (46, 8, 110), (140, 12, 150), (214, 48, 68),
                    (246, 124, 18), (255, 206, 52), (255, 252, 224)]
RAMPS["rainbow"] = [(64, 0, 160), (0, 80, 255), (0, 200, 200), (0, 200, 0),
                    (255, 230, 0), (255, 120, 0), (220, 0, 0)]
RAMPS["hot"] = [(0, 0, 0), (180, 0, 0), (255, 120, 0), (255, 230, 60), (255, 255, 255)]


def ramp_lut(name: str) -> np.ndarray:
    anchors = np.asarray(RAMPS.get(name, RAMPS["ironbow"]), dtype=np.float64)
    pos = np.linspace(0, 1, len(anchors))
    x = np.linspace(0, 1, 256)
    return np.stack([np.interp(x, pos, anchors[:, c]) for c in range(3)], axis=1).round().astype(np.uint8)


def _nan_gaussian(a: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian smoothing that ignores NaN (normalised convolution).
    Attempts GPU CUDA acceleration first, safely falling back to CPU scipy.
    """
    if sigma <= 0:
        return a
    # Attempt GPU acceleration
    gpu_res = gpu_nan_gaussian(a, sigma)
    if gpu_res is not None:
        return gpu_res

    if ndimage is None:
        return a
    valid = ~np.isnan(a)
    filled = np.where(valid, a, 0.0)
    num = ndimage.gaussian_filter(filled, sigma, mode="nearest")
    den = ndimage.gaussian_filter(valid.astype(np.float64), sigma, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        out = num / den
    out[~valid] = np.nan
    return out


# Relief height as a fraction of the scene's ground width when the vertical
# scale is chosen automatically. Enough for heat structure to read as terrain,
# low enough that residual sensor noise does not dominate the silhouette.
AUTO_RELIEF_FRACTION = 0.035

# Smoothing applied to the *geometry* only, in cells of the displayed grid.
# Relief and colour are smoothed separately and deliberately differently: a
# thermal scene is full of genuine single-pixel contrast (roofs, vehicles,
# vents), and carrying all of it into the height field turns the surface into
# speckle that hides the structure the view exists to show. Blurring the
# colours to match would instead throw away real radiometric detail. So the
# geometry is smoothed enough to read as terrain while the colours stay at the
# user's own smoothing setting, keeping displayed values faithful.
RELIEF_SIGMA_CELLS = 3.0

# Least smoothing applied to the *preview's* colours, in cells of the preview
# grid. Single-cell speckle survives the decimated read and, painted onto an
# already-smooth surface, is what makes a preview look pixelated. Exports are
# not floored: a written product keeps exactly the smoothing that was asked for.
PREVIEW_COLOUR_MIN_SIGMA = 1.0

# Camera distance at zoom 1.0, expressed in surface widths.
FRAMING_DISTANCE = 1.25


def build_surface(thermal_path: str, smooth_sigma: float = 1.0, clip_percent: float = 1.0,
                  vertical_scale="auto", max_cells: Optional[int] = None,
                  relief_sigma_cells: Optional[float] = None) -> Dict[str, Any]:
    """Height model of a thermal raster: ``z = (T - T_low) * vertical_scale``.

    Args:
        smooth_sigma: Smoothing of the *colour* field, in source pixels.
        max_cells: When set, the raster is read decimated so its longer side is
            at most this many cells. The decimation happens inside GDAL (using
            the file's overviews when present), so an interactive preview of a
            very large scene costs a small fraction of a full-resolution read
            and never holds the full raster in memory.
        relief_sigma_cells: Smoothing of the *height* field, in cells of the
            grid actually used. Defaults to :data:`RELIEF_SIGMA_CELLS`.

    Returns:
        The grid actually used (``info``), the raw values on it, the smoothed
        values used for colour, the height field, and the clip range. Heights
        and colours share one clip range, so a colour read off the ramp and a
        height read off the relief always mean the same value.
    """
    if max_cells:
        t, ri, step = rio.read_float_preview(thermal_path, int(max_cells), 1, "average")
        sigma = max(float(smooth_sigma) / float(step), PREVIEW_COLOUR_MIN_SIGMA)
    else:
        t, ri = rio.read_float(thermal_path)
        step, sigma = 1, float(smooth_sigma)
    if not np.isfinite(t).any():
        raise ValueError("The thermal raster has no valid pixels.")

    relief_sigma = RELIEF_SIGMA_CELLS if relief_sigma_cells is None else float(relief_sigma_cells)
    ts_colour = _nan_gaussian(t, sigma)
    ts_relief = ts_colour if relief_sigma <= sigma else _nan_gaussian(t, relief_sigma)

    lo, hi = np.nanpercentile(ts_colour, [clip_percent, 100.0 - clip_percent])
    if hi <= lo:
        hi = lo + 1e-6
    cx, cy = rio.cell_size_metres(ri)
    if vertical_scale == "auto" or vertical_scale is None:
        ground_w = cx * ri.width
        vs = AUTO_RELIEF_FRACTION * ground_w / (hi - lo)
    else:
        vs = float(vertical_scale)
    z = (np.clip(ts_relief, lo, hi) - lo) * vs
    z[np.isnan(ts_relief)] = np.nan
    return {
        "info": ri, "temperature": t, "smoothed": ts_colour, "z": z,
        "t_low": float(lo), "t_high": float(hi), "vertical_scale": float(vs),
        "cell_x_m": cx, "cell_y_m": cy, "step": step, "sigma_applied": float(sigma),
        "relief_sigma": float(relief_sigma),
    }


def height_field(temperature: np.ndarray, t_low: float, t_high: float, vertical_scale: float,
                 relief_sigma_cells: float) -> np.ndarray:
    """Recomputes the height field alone, for the viewer's relief-smoothing control.

    Kept separate from :func:`build_surface` so adjusting smoothing in the 3D
    view never re-reads the raster.
    """
    sm = _nan_gaussian(temperature, max(0.0, float(relief_sigma_cells)))
    z = (np.clip(sm, t_low, t_high) - t_low) * float(vertical_scale)
    z[np.isnan(sm)] = np.nan
    return z


def hillshade(z: np.ndarray, cell_x: float, cell_y: float, azimuth: float = 315.0,
              altitude: float = 45.0) -> np.ndarray:
    """Horn (1981) hillshade in [0, 1]; NaN where the surface is NoData."""
    zf = np.where(np.isnan(z), np.nanmean(z), z)
    p = np.pad(zf, 1, mode="edge")
    a, b, c = p[:-2, :-2], p[:-2, 1:-1], p[:-2, 2:]
    d, f = p[1:-1, :-2], p[1:-1, 2:]
    g, h, i = p[2:, :-2], p[2:, 1:-1], p[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * cell_x)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8.0 * cell_y)
    slope = np.arctan(np.hypot(dzdx, dzdy))
    aspect = np.arctan2(dzdy, -dzdx)
    zen = math.radians(90.0 - altitude)
    az = math.radians((360.0 - azimuth + 90.0) % 360.0)
    hs = np.cos(zen) * np.cos(slope) + np.sin(zen) * np.sin(slope) * np.cos(az - aspect)
    hs = np.clip(hs, 0.0, 1.0)
    hs[np.isnan(z)] = np.nan
    return hs


def colorize(t: np.ndarray, t_low: float, t_high: float, ramp: str = "ironbow",
             stretch: str = "linear") -> np.ndarray:
    """RGB uint8 from temperatures using a colour ramp and stretch."""
    lut = ramp_lut(ramp)
    x = (np.clip(t, t_low, t_high) - t_low) / (t_high - t_low)
    if stretch == "equalize":
        v = t[~np.isnan(t)]
        qs = np.percentile(v, np.linspace(0, 100, 257))
        x = np.interp(np.nan_to_num(t, nan=t_low), qs, np.linspace(0, 1, 257))
    elif stretch == "sqrt":
        x = np.sqrt(x)
    elif stretch == "log":
        x = np.log1p(9.0 * x) / math.log(10.0)
    idx = np.nan_to_num(x * 255.0, nan=0.0).astype(np.int32).clip(0, 255)
    rgb = lut[idx]
    rgb[np.isnan(t)] = 0
    return rgb


def drape_rgb(thermal_info, eo_path: str) -> np.ndarray:
    """Optical image (first three bands, or grey) on ``thermal_info``'s grid.

    The warp targets whatever grid it is handed, so passing a decimated preview
    grid produces only the pixels the viewer needs -- the optical image is never
    resampled to full thermal resolution just to be shrunk again afterwards.
    """
    return rio.read_rgb_preview(thermal_info, eo_path, 2.0)


def shade_rgb(rgb: np.ndarray, hs: np.ndarray, strength: float = 0.6) -> np.ndarray:
    """Multiplies colour by hillshade; strength 0 = flat colour, 1 = full shading."""
    shade = (1.0 - strength) + strength * np.nan_to_num(hs, nan=1.0) * 1.35
    return np.clip(rgb.astype(np.float64) * shade[..., None], 0, 255).astype(np.uint8)


def export_products(thermal_path: str, out_prefix: str, smooth_sigma=1.0, clip_percent=1.0,
                    vertical_scale="auto", ramp="ironbow", stretch="linear", azimuth=315.0,
                    altitude=45.0, shade_strength=0.6, eo_path: Optional[str] = None,
                    eo_opacity=0.7, progress_callback=None, is_cancelled=None) -> Dict[str, Any]:
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    _emit(5, "Building thermal surface...")
    s = build_surface(thermal_path, smooth_sigma, clip_percent, vertical_scale)
    ri = s["info"]
    _emit(35, "Computing hillshade...")
    hs = hillshade(s["z"], s["cell_x_m"], s["cell_y_m"], azimuth, altitude)
    out = {}
    out["surface"] = rio.write_array(ri, _tagged(out_prefix, "height") + ".tif", s["z"], "Float32", float("nan"),
                                     "Thermal surface height (m) = (T - {:.3f}) x {:.4f}".format(
                                         s["t_low"], s["vertical_scale"]))
    out["hillshade"] = rio.write_array(ri, _tagged(out_prefix, "hillshade") + ".tif", hs, "Float32", float("nan"), "Hillshade")
    _emit(55, "Colour relief...")
    rgb = shade_rgb(colorize(s["smoothed"], s["t_low"], s["t_high"], ramp, stretch), hs, shade_strength)
    out["relief"] = _write_rgb(ri, _tagged(out_prefix, "relief") + ".tif", rgb, np.isnan(s["z"]))
    if eo_path:
        _emit(75, "Draping EO image...")
        eo = drape_rgb(ri, eo_path)
        base = colorize(s["smoothed"], s["t_low"], s["t_high"], ramp, stretch).astype(np.float64)
        mix = eo.astype(np.float64) * eo_opacity + base * (1.0 - eo_opacity)
        draped = shade_rgb(mix.astype(np.uint8), hs, shade_strength)
        out["draped"] = _write_rgb(ri, _tagged(out_prefix, "draped") + ".tif", draped, np.isnan(s["z"]))
    _emit(100, "Thermal surface products written.")
    return {"status": "SUCCESS", "outputs": out, "t_low": s["t_low"], "t_high": s["t_high"],
            "vertical_scale": s["vertical_scale"]}


def _write_rgb(ri, path, rgb, nodata_mask):
    ds = rio.create_like(ri, path, "Byte", None, bands=4)
    for i in range(3):
        ds.GetRasterBand(i + 1).WriteArray(rgb[..., i])
        ds.GetRasterBand(i + 1).SetColorInterpretation(rio.gdal.GCI_RedBand + i)
    alpha = np.where(nodata_mask, 0, 255).astype(np.uint8)
    ds.GetRasterBand(4).WriteArray(alpha)
    ds.GetRasterBand(4).SetColorInterpretation(rio.gdal.GCI_AlphaBand)
    ds = None
    return path


# ─────────────────────────────────────────────────────────────────────────────
# Perspective renderer
# ─────────────────────────────────────────────────────────────────────────────

def camera_basis(yaw_deg: float, pitch: float, zoom: float, mw: int, mh: int, zmax: float,
                 pan=(0.0, 0.0), width: int = 800, height_px: int = 500):
    """Camera placement shared by the renderer and by screen-to-surface picking.

    Args:
        pan: Offset of the look-at point from the surface centre, in cell units
            of the surface's own grid, already expressed in world axes.

    Returns:
        Dict with the camera position, forward/right unit vectors in the
        surface plane, focal length and horizon row.
    """
    size = float(max(mw, mh))
    yaw = math.radians(yaw_deg)
    pitch = min(1.0, max(0.0, pitch))
    # Camera distance at zoom 1.0, in surface widths. Chosen so the surface
    # fills the frame on opening rather than sitting small in a field of sky.
    dist = size * FRAMING_DISTANCE / max(zoom, 0.05)
    elev = math.radians(12.0 + 63.0 * pitch)
    ground = dist * math.cos(elev)
    cam_h = zmax * 0.5 + dist * math.sin(elev)
    tx = mw / 2.0 + pan[0]
    ty = mh / 2.0 + pan[1]
    sin_y, cos_y = math.sin(yaw), math.cos(yaw)
    return {
        "cx": tx - sin_y * ground, "cy": ty + cos_y * ground,
        "cam_h": cam_h, "ground": ground, "size": size, "elev": elev,
        "fx": sin_y, "fy": -cos_y, "rx": cos_y, "ry": sin_y,
        "focal": width * 0.75,
        "horizon": height_px * 0.42 - width * 0.75 * math.tan(elev),
    }


def _first_hit_index(runmin: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """For every (screen row, column), the nearest depth slice covering it.

    ``runmin[k, c]`` is the highest (smallest-row) screen position reached by
    depth slices up to ``k``, so it decreases monotonically with ``k``. The
    answer is therefore a binary search per column. Doing that column by column
    in Python costs one ``searchsorted`` call per screen column and dominated
    the old frame time; instead every column's sorted run is offset into one
    globally sorted array so a single vectorised ``searchsorted`` answers all
    columns at once.

    Returns:
        ``(height_px, width)`` int array; a value equal to ``n_z`` means the
        ray missed the surface entirely.
    """
    n_z, width = runmin.shape
    # ``runmin`` is non-increasing, so ``-runmin`` is non-decreasing: exactly the
    # sorted input searchsorted needs. Its leading entries are -inf (the ray has
    # not reached the surface yet); they are replaced by a large *negative*
    # sentinel, which preserves the ordering and keeps every finite query above
    # them, so a column that never hits the surface correctly reports a miss.
    asc = -runmin
    ok = np.isfinite(asc)
    big = float(np.abs(asc[ok]).max()) if ok.any() else 1.0
    sentinel = big + abs(float(rows[-1])) + 10.0
    asc = np.where(ok, asc, -sentinel)
    span = 4.0 * (sentinel + 1.0)

    col_off = (np.arange(width, dtype=np.float64) * span)[:, None]
    flat_sorted = (asc.T + col_off).ravel()                       # (width * n_z,)
    queries = (-rows[None, :] + col_off).ravel()                  # (width * height_px,)
    idx = np.searchsorted(flat_sorted, queries, side="left")
    idx -= np.repeat(np.arange(width) * n_z, rows.size)
    return idx.reshape(width, rows.size).T


def render_perspective(height: np.ndarray, colors: np.ndarray, yaw_deg: float = 30.0,
                       pitch: float = 0.45, zoom: float = 1.0, exaggeration: float = 1.0,
                       width: int = 800, height_px: int = 500, sky=(20, 21, 24),
                       pan=(0.0, 0.0), quality: float = 1.0, depth_cue: float = 0.35,
                       smooth_colour: bool = True) -> np.ndarray:
    """Renders a coloured height field in perspective.

    A column-based ("voxel space") renderer: for each screen column a ray is
    marched away from the camera and the nearest surface sample covering each
    screen row is painted. It needs no OpenGL, no QGIS 3D view and no extra
    packages, which is what makes the viewer work on any machine.

    Working arrays are float32 and the depth-sample count scales with
    ``quality``; a frame drawn while the user is dragging therefore costs a
    fraction of a final frame without changing the geometry, so the image does
    not shift when the interaction ends.

    Args:
        height: (h, w) surface in cell units (NaN = no data).
        colors: (h, w, 3) uint8 colours (pre-shaded).
        yaw_deg: View direction around the look-at point.
        pitch: 0 (low, horizontal) .. 1 (steep, top-down).
        zoom: Camera distance factor (higher = closer).
        exaggeration: Vertical multiplier.
        pan: Look-at offset from the surface centre, in cell units.
        quality: 0.25 .. 1.0 depth-sampling density.
        depth_cue: 0 .. 1 strength of the distance haze. A perspective view of a
            surface with no distance cue reads as a flat pattern; fading far
            ground toward the background colour is what makes the relief legible
            as depth rather than as texture.
        smooth_colour: Sample the colour field bilinearly. Nearest-cell lookup
            paints each surface cell as a flat block, which is the main reason a
            preview-resolution surface looks pixelated.
    """
    gpu_img = gpu_render_perspective(
        height, colors, yaw_deg=yaw_deg, pitch=pitch, zoom=zoom,
        exaggeration=exaggeration, width=width, height_px=height_px, sky=sky
    )
    if gpu_img is not None:
        return gpu_img

    mh, mw = height.shape
    img = np.empty((height_px, width, 3), dtype=np.uint8)
    img[:] = sky

    finite = np.isfinite(height)
    zmax = float(height[finite].max()) * exaggeration if finite.any() else 1.0
    MISS = np.float32(-3.0e8)
    hz = np.where(finite, height, MISS).astype(np.float32) * np.float32(exaggeration)

    cam = camera_basis(yaw_deg, pitch, zoom, mw, mh, zmax, pan, width, height_px)
    cx, cy, cam_h = cam["cx"], cam["cy"], cam["cam_h"]
    focal, horizon, ground, size = cam["focal"], cam["horizon"], cam["ground"], cam["size"]

    # Depth samples: enough to resolve one surface cell at the far edge, capped
    # so a huge surface cannot make a frame unbounded in cost.
    n_z = int(max(96, min(512, 480 * max(0.2, min(1.0, quality)))))
    near = max(1.0, ground - size * 0.9)
    far = ground + size * 0.9
    zs = (near * (far / near) ** (np.arange(n_z, dtype=np.float32) / (n_z - 1.0))).astype(np.float32)

    u = ((np.arange(width, dtype=np.float32) - width / 2.0) / np.float32(focal))
    gx = (np.float32(cx - 0.5) + zs[:, None] * (np.float32(cam["fx"]) + u[None, :] * np.float32(cam["rx"])))
    gy = (np.float32(cy - 0.5) + zs[:, None] * (np.float32(cam["fy"]) + u[None, :] * np.float32(cam["ry"])))

    # Bilinear sampling of the height field: nearest-cell lookup renders each
    # cell as a flat-topped column, which reads as spikes at oblique angles.
    ix = np.floor(gx).astype(np.int32)
    iy = np.floor(gy).astype(np.int32)
    fxw = (gx - ix).astype(np.float32)
    fyw = (gy - iy).astype(np.float32)
    inside = (ix >= 0) & (ix < mw - 1) & (iy >= 0) & (iy < mh - 1)
    ixc = np.clip(ix, 0, mw - 2)
    iyc = np.clip(iy, 0, mh - 2)
    h00 = hz[iyc, ixc]; h10 = hz[iyc, ixc + 1]; h01 = hz[iyc + 1, ixc]; h11 = hz[iyc + 1, ixc + 1]
    corner_ok = (h00 > MISS / 2) & (h10 > MISS / 2) & (h01 > MISS / 2) & (h11 > MISS / 2)
    hsamp = (h00 * (1 - fxw) * (1 - fyw) + h10 * fxw * (1 - fyw)
             + h01 * (1 - fxw) * fyw + h11 * fxw * fyw)
    valid = inside & corner_ok

    tops = np.where(valid, (np.float32(cam_h) - hsamp) / zs[:, None] * np.float32(focal)
                    + np.float32(horizon), np.float32(np.inf))
    runmin = np.minimum.accumulate(tops, axis=0)

    rows = np.arange(height_px, dtype=np.float64)
    idx = _first_hit_index(runmin.astype(np.float64), rows)
    hit = idx < n_z
    if not hit.any():
        return img

    kk = np.where(hit, idx, 0)
    cc = np.broadcast_to(np.arange(width)[None, :], (height_px, width))

    # A depth sample whose predecessor is also on the surface is a genuine
    # terrain face. At the surface boundary (predecessor off the surface) only a
    # thin edge is drawn -- otherwise boundary samples smear vertical "curtains"
    # down to the bottom of the screen.
    prev_valid = np.vstack([np.zeros((1, width), dtype=bool), valid[:-1]])
    keep = hit & (prev_valid[kk, cc] | (rows[:, None] <= tops[kk, cc] + 2.0))
    if not keep.any():
        return img

    kk_s = kk[keep]
    cc_s = cc[keep]

    # Sub-slice refinement. The ray is marched in discrete depth steps, so every
    # screen row between two steps would otherwise be painted with the nearer
    # step's colour -- which is what draws the surface as a stack of horizontal
    # terraces. The true crossing lies between step k-1 and step k, so its
    # fractional position is solved for and the sample point is interpolated
    # there. This removes the terracing at no extra depth samples, which is far
    # cheaper than marching finely enough to hide it.
    rows_s = np.repeat(rows[:, None], width, axis=1)[keep].astype(np.float32)
    kk_prev = np.maximum(kk_s - 1, 0)
    t_prev = tops[kk_prev, cc_s]
    t_curr = tops[kk_s, cc_s]
    denom = t_curr - t_prev
    with np.errstate(invalid="ignore", divide="ignore"):
        frac = np.where(np.isfinite(denom) & (np.abs(denom) > 1e-6),
                        (rows_s - t_prev) / denom, 0.0)
    # Only meaningful where the previous step was also on the surface.
    frac = np.where(prev_valid[kk_s, cc_s], np.clip(frac, 0.0, 1.0), 0.0).astype(np.float32)

    if smooth_colour:
        # Bilinear colour lookup over the same continuous grid coordinates the
        # height was sampled from, so colour and relief stay registered.
        cgx = gx[kk_prev, cc_s] * (1.0 - frac) + gx[kk_s, cc_s] * frac
        cgy = gy[kk_prev, cc_s] * (1.0 - frac) + gy[kk_s, cc_s] * frac
        cx0 = np.clip(np.floor(cgx), 0, mw - 2).astype(np.int32)
        cy0 = np.clip(np.floor(cgy), 0, mh - 2).astype(np.int32)
        wx = np.clip(cgx - cx0, 0.0, 1.0).astype(np.float32)[:, None]
        wy = np.clip(cgy - cy0, 0.0, 1.0).astype(np.float32)[:, None]
        c00 = colors[cy0, cx0].astype(np.float32)
        c10 = colors[cy0, cx0 + 1].astype(np.float32)
        c01 = colors[cy0 + 1, cx0].astype(np.float32)
        c11 = colors[cy0 + 1, cx0 + 1].astype(np.float32)
        shade = (c00 * (1 - wx) * (1 - wy) + c10 * wx * (1 - wy)
                 + c01 * (1 - wx) * wy + c11 * wx * wy)
    else:
        ixn = np.clip(np.rint(gx).astype(np.int32), 0, mw - 1)
        iyn = np.clip(np.rint(gy).astype(np.int32), 0, mh - 1)
        shade = colors[iyn[kk_s, cc_s], ixn[kk_s, cc_s]].astype(np.float32)

    if depth_cue > 0.0:
        # Fade with distance from the camera, between the nearest and furthest
        # depth actually drawn, so the cue is consistent at any zoom.
        depth = (zs[kk_prev] * (1.0 - frac) + zs[kk_s] * frac).astype(np.float32)
        d0 = float(depth.min())
        d1 = float(depth.max())
        if d1 > d0:
            t = ((depth - d0) / (d1 - d0))[:, None]
            fade = np.float32(min(1.0, max(0.0, depth_cue))) * t
            shade = shade * (1.0 - fade) + np.asarray(sky, dtype=np.float32)[None, :] * fade

    img[keep] = np.clip(shade, 0, 255).astype(np.uint8)
    return img
