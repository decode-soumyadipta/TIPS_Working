"""
TIPS Zonal Statistics Engine
============================

Per-polygon statistics of one or more single-band thermal rasters, meant for
following a specific site (a facility, a chimney, a water body) across a time
series rather than the whole scene.

Geometric correctness
----------------------
Each zone polygon is rasterised onto *that raster's own grid* with GDAL
``RasterizeLayer`` (the same mechanism the Reclassify and mask-editor tools
already use), never the other way around -- the raster is never resampled onto
the zone, so reported values are the raster's own pixel values, not
interpolated approximations. A zone's pixel count is therefore the exact count
of thermal cells whose centre falls inside (or, with ``all_touched``, is
touched by) that polygon on that specific raster's grid.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio

from osgeo import gdal, ogr, osr

gdal.UseExceptions()


def _srs(wkt: str) -> "osr.SpatialReference":
    s = osr.SpatialReference()
    s.ImportFromWkt(wkt)
    if hasattr(s, "SetAxisMappingStrategy"):
        s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def rasterize_zone_mask(geom_wkt: str, geom_crs_wkt: str, ri: "rio.RasterInfo",
                        all_touched: bool = False) -> Optional[np.ndarray]:
    """Boolean mask, shape (height, width), True where the zone covers a cell.

    Returns None if the zone does not intersect the raster at all.
    """
    ras_srs = _srs(ri.wkt)
    geom = ogr.CreateGeometryFromWkt(geom_wkt)
    if geom is None or geom.IsEmpty():
        return None
    zsrs = _srs(geom_crs_wkt)
    if not zsrs.IsSame(ras_srs):
        geom.Transform(osr.CoordinateTransformation(zsrs, ras_srs))

    x0, y0, x1, y1 = ri.bounds
    gx0, gx1, gy0, gy1 = geom.GetEnvelope()
    if gx1 < x0 or gx0 > x1 or gy1 < y0 or gy0 > y1:
        return None

    mem_ds = ogr.GetDriverByName("Memory").CreateDataSource("zone")
    layer = mem_ds.CreateLayer("z", srs=ras_srs, geom_type=ogr.wkbPolygon)
    feat = ogr.Feature(layer.GetLayerDefn())
    feat.SetGeometry(geom)
    layer.CreateFeature(feat)

    target = gdal.GetDriverByName("MEM").Create("", ri.width, ri.height, 1, gdal.GDT_Byte)
    target.SetGeoTransform(ri.gt)
    target.SetProjection(ri.wkt)
    opts = ["ALL_TOUCHED={}".format("TRUE" if all_touched else "FALSE")]
    gdal.RasterizeLayer(target, [1], layer, burn_values=[1], options=opts)
    mask = target.GetRasterBand(1).ReadAsArray().astype(bool)
    target = None
    mem_ds = None
    return mask if mask.any() else None


def zone_statistics(raster_path: str, geom_wkt: str, geom_crs_wkt: str,
                    all_touched: bool = False) -> Dict[str, Any]:
    """Exact statistics of one raster's valid pixels within one zone polygon."""
    arr, ri = rio.read_float(raster_path)
    mask = rasterize_zone_mask(geom_wkt, geom_crs_wkt, ri, all_touched)
    if mask is None:
        return {"count": 0, "mean": None, "std": None, "min": None, "max": None,
                "median": None, "sum": None, "total_cells": 0}
    vals = arr[mask & ~np.isnan(arr)]
    total_cells = int(mask.sum())
    if vals.size == 0:
        return {"count": 0, "mean": None, "std": None, "min": None, "max": None,
                "median": None, "sum": None, "total_cells": total_cells}
    return {
        "count": int(vals.size),
        "total_cells": total_cells,
        "mean": float(vals.mean()),
        "std": float(vals.std()),
        "min": float(vals.min()),
        "max": float(vals.max()),
        "median": float(np.median(vals)),
        "sum": float(vals.sum()),
    }


def zonal_time_series(
    zones: List[Dict[str, Any]],
    raster_entries: List[Dict[str, Any]],
    all_touched: bool = False,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Computes zone x raster statistics for a set of zones and dated rasters.

    Args:
        zones: ``[{"id": ..., "name": ..., "wkt": ..., "crs_wkt": ...}, ...]``
        raster_entries: ``[{"path": ..., "label": ..., "time": iso-or-None}, ...]``,
            ideally pre-sorted chronologically by the caller.

    Returns:
        ``{"rows": [...], "zones": [...], "rasters": [...]}`` where ``rows`` has
        one entry per (zone, raster) with the full statistics dict plus
        ``zone_id``, ``zone_name``, ``raster_label``, ``time``.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(raster_entries[0]["path"], "zonal", "Zonal Statistics", factor=1)
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    total = max(1, len(zones) * len(raster_entries))
    rows = []
    done = 0
    for r in raster_entries:
        if is_cancelled and is_cancelled():
            raise RuntimeError("Zonal statistics cancelled.")
        arr, ri = rio.read_float(r["path"])
        for z in zones:
            mask = rasterize_zone_mask(z["wkt"], z["crs_wkt"], ri, all_touched)
            if mask is None:
                stats = {"count": 0, "mean": None, "std": None, "min": None, "max": None,
                        "median": None, "sum": None, "total_cells": 0}
            else:
                vals = arr[mask & ~np.isnan(arr)]
                total_cells = int(mask.sum())
                if vals.size == 0:
                    stats = {"count": 0, "mean": None, "std": None, "min": None, "max": None,
                            "median": None, "sum": None, "total_cells": total_cells}
                else:
                    stats = {
                        "count": int(vals.size), "total_cells": total_cells,
                        "mean": float(vals.mean()), "std": float(vals.std()),
                        "min": float(vals.min()), "max": float(vals.max()),
                        "median": float(np.median(vals)), "sum": float(vals.sum()),
                    }
            row = dict(stats)
            row.update({"zone_id": z["id"], "zone_name": z["name"],
                       "raster_path": r["path"], "raster_label": r["label"], "time": r.get("time")})
            rows.append(row)
            done += 1
            _emit(100.0 * done / total, "Zone {} x {}".format(z["name"], r["label"]))

    return {"status": "SUCCESS", "rows": rows,
            "zones": [{"id": z["id"], "name": z["name"]} for z in zones],
            "rasters": [{"label": r["label"], "time": r.get("time")} for r in raster_entries]}
