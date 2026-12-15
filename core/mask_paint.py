"""
TIPS Mask Painting
==================

Direct pixel editing of a mask raster with a round brush.

Why edit the raster and not only the vector
--------------------------------------------
A mask has two artefacts that must agree: the raster and its polygons. Drawing a
polygon is the right tool for adding or removing a *region*; it is the wrong
tool for tidying an edge, where what you actually want is to say "these pixels,
not those". A brush works in the mask's own units -- pixels -- so a stroke lands
exactly where it is drawn with no polygon approximation in between.

The raster is the authority for a brush stroke, and the polygons are rebuilt
from it afterwards through the same code path the Vectorize tool uses, so the
pair cannot drift apart.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio

from osgeo import gdal, osr

gdal.UseExceptions()


def _inverse_geotransform(gt):
    det = gt[1] * gt[5] - gt[2] * gt[4]
    if abs(det) < 1e-30:
        raise ValueError("The mask raster has a degenerate geotransform.")
    return det


def map_to_pixel(ri, xs: np.ndarray, ys: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Converts map coordinates to fractional pixel coordinates on ``ri``'s grid."""
    gt = ri.gt
    det = _inverse_geotransform(gt)
    dx = xs - gt[0]
    dy = ys - gt[3]
    px = (dx * gt[5] - dy * gt[2]) / det
    py = (dy * gt[1] - dx * gt[4]) / det
    return px, py


def transform_points(points_xy: Sequence[Tuple[float, float]], src_wkt: str,
                     dst_wkt: str) -> List[Tuple[float, float]]:
    """Reprojects stroke points into the mask raster's CRS."""
    if not src_wkt or not dst_wkt:
        return list(points_xy)
    a = osr.SpatialReference(); a.ImportFromWkt(src_wkt)
    b = osr.SpatialReference(); b.ImportFromWkt(dst_wkt)
    if hasattr(a, "SetAxisMappingStrategy"):
        a.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        b.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    if a.IsSame(b):
        return list(points_xy)
    ct = osr.CoordinateTransformation(a, b)
    out = ct.TransformPoints([(float(x), float(y)) for x, y in points_xy])
    return [(p[0], p[1]) for p in out]


def stroke_mask(width: int, height: int, px: np.ndarray, py: np.ndarray,
                radius_px: float) -> Tuple[Optional[Tuple[int, int, int, int]], Optional[np.ndarray]]:
    """Boolean stamp of a round-capped stroke, plus the window it occupies.

    The stroke is the set of pixels within ``radius_px`` of the polyline through
    ``(px, py)``. Distance is measured to each *segment*, not to the sampled
    points, so a fast drag cannot leave gaps between mouse positions.

    Returns:
        ``((xoff, yoff, xsize, ysize), stamp)``, or ``(None, None)`` if the
        stroke falls entirely outside the raster.
    """
    r = max(0.5, float(radius_px))
    x0 = int(math.floor(px.min() - r)) - 1
    x1 = int(math.ceil(px.max() + r)) + 1
    y0 = int(math.floor(py.min() - r)) - 1
    y1 = int(math.ceil(py.max() + r)) + 1
    x0 = max(0, min(width, x0)); x1 = max(0, min(width, x1))
    y0 = max(0, min(height, y0)); y1 = max(0, min(height, y1))
    if x1 <= x0 or y1 <= y0:
        return None, None

    xs = np.arange(x0, x1, dtype=np.float64) + 0.5
    ys = np.arange(y0, y1, dtype=np.float64) + 0.5
    gx, gy = np.meshgrid(xs, ys)
    stamp = np.zeros(gx.shape, dtype=bool)
    r2 = r * r

    n = len(px)
    if n == 1:
        stamp |= ((gx - px[0]) ** 2 + (gy - py[0]) ** 2) <= r2
        return (x0, y0, x1 - x0, y1 - y0), stamp

    for i in range(n - 1):
        ax, ay = px[i], py[i]
        bx, by = px[i + 1], py[i + 1]
        vx, vy = bx - ax, by - ay
        seg2 = vx * vx + vy * vy
        wx, wy = gx - ax, gy - ay
        if seg2 <= 1e-12:
            d2 = wx * wx + wy * wy
        else:
            # Projection parameter clamped to the segment gives the true
            # point-to-segment distance, which is what makes the stroke a
            # capsule rather than a string of disconnected discs.
            t = np.clip((wx * vx + wy * vy) / seg2, 0.0, 1.0)
            dx = wx - t * vx
            dy = wy - t * vy
            d2 = dx * dx + dy * dy
        stamp |= d2 <= r2

    return (x0, y0, x1 - x0, y1 - y0), stamp


def paint_stroke(raster_path: str, points_xy: Sequence[Tuple[float, float]],
                 points_crs_wkt: str, radius_px: float, erase: bool = False,
                 paint_value: int = 255, band: int = 1) -> Dict[str, Any]:
    """Paints or erases a brush stroke directly into a mask raster, in place.

    The file is updated through GDAL in update mode rather than rewritten, which
    is what allows editing a raster that the map is currently drawing -- the
    operating system will not let an open file be replaced.

    Returns:
        ``{"changed", "painted", "erased", "mask_pixels"}`` -- how many pixels
        the stroke actually altered and the mask's new total.
    """
    ri = rio.info(raster_path, band)
    pts = transform_points(points_xy, points_crs_wkt, ri.wkt)
    if not pts:
        return {"changed": 0, "painted": 0, "erased": 0, "mask_pixels": None}

    px, py = map_to_pixel(ri, np.array([p[0] for p in pts], dtype=np.float64),
                          np.array([p[1] for p in pts], dtype=np.float64))
    window, stamp = stroke_mask(ri.width, ri.height, px, py, radius_px)
    if window is None:
        return {"changed": 0, "painted": 0, "erased": 0, "mask_pixels": None}

    xoff, yoff, xs, ys = window
    ds = gdal.Open(ri.path, gdal.GA_Update)
    if ds is None:
        raise IOError("'{}' could not be opened for editing.".format(raster_path))
    try:
        b = ds.GetRasterBand(band)
        block = b.ReadAsArray(xoff, yoff, xs, ys)
        if block is None:
            raise IOError("Could not read the mask area being edited.")
        target = 0 if erase else int(paint_value)
        before_on = int((block != 0).sum())
        new = np.where(stamp, target, block).astype(block.dtype)
        changed = int((new != block).sum())
        if changed:
            b.WriteArray(new, xoff, yoff)
            b.FlushCache()
        after_on = int((new != 0).sum())
        ds.FlushCache()
    finally:
        ds = None

    total = None
    try:
        arr, _ = rio.read_float(raster_path, band)
        total = int(np.count_nonzero(np.nan_to_num(arr, nan=0.0)))
    except Exception:
        total = None

    return {
        "changed": changed,
        "painted": 0 if erase else max(0, after_on - before_on),
        "erased": max(0, before_on - after_on) if erase else 0,
        "mask_pixels": total,
        "window": window,
    }


def radius_map_units(ri, radius_px: float) -> float:
    """Brush radius converted from mask pixels into the raster's map units."""
    rx, _ry = ri.res
    return float(radius_px) * float(rx)
