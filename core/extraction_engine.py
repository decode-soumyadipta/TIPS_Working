"""
TIPS Extraction Engine
======================

Three ArcGIS-style extraction tools for single-band rasters.

Extract by Mask
    Cuts a raster to a polygon (drawn, a rectangle, or read from a vector file
    such as .shp, .kml, .geojson or .gpkg). Output cells keep their original
    values; cells outside the polygon become NoData, and the output extent is
    cropped to the polygon. The output grid is snapped to the *source* pixel
    grid (same origin phase and cell size), so every retained pixel is exactly
    the source pixel -- nothing is resampled or shifted.

Raster to Point
    One point per valid cell, at the cell centre, carrying the cell value, row,
    column and (optionally) WGS 84 latitude/longitude.

Extract Values to Points
    Samples one or more rasters at point locations -- the thermal equivalent of
    reading instrument values at monitoring sites. Points are reprojected into
    each raster's CRS individually, and sampling is nearest-cell (exact source
    values) or bilinear.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio

from osgeo import gdal, ogr, osr

gdal.UseExceptions()


def _srs(wkt_or_epsg) -> "osr.SpatialReference":
    s = osr.SpatialReference()
    if isinstance(wkt_or_epsg, int) or (isinstance(wkt_or_epsg, str) and wkt_or_epsg.upper().startswith("EPSG:")):
        s.ImportFromEPSG(int(str(wkt_or_epsg).split(":")[-1]))
    else:
        s.ImportFromWkt(wkt_or_epsg)
    if hasattr(s, "SetAxisMappingStrategy"):
        s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


# ─────────────────────────────────────────────────────────────────────────────
# Extract by Mask
# ─────────────────────────────────────────────────────────────────────────────

def extract_by_mask(
    input_path: str,
    output_path: str,
    mask_wkt: Optional[str] = None,
    mask_crs_wkt: Optional[str] = None,
    mask_vector_path: Optional[str] = None,
    crop: bool = True,
    all_touched: bool = False,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Clips a raster to a polygon mask.

    Provide either ``mask_wkt`` (+ ``mask_crs_wkt``) for a drawn geometry, or
    ``mask_vector_path`` for a polygon file (all polygon features are used).

    Args:
        crop: Crop the output extent to the mask (otherwise keep the full extent).
        all_touched: Include every cell touched by the polygon boundary, not only
            cells whose centre lies inside (ArcGIS default is centre-inside).
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    ri = rio.info(input_path)
    ras_srs = _srs(ri.wkt)

    _emit(5, "Preparing mask geometry...")
    geoms = []
    if mask_vector_path:
        vds = ogr.Open(str(mask_vector_path))
        if vds is None:
            raise IOError("Could not open mask file '{}'.".format(mask_vector_path))
        for li in range(vds.GetLayerCount()):
            lyr = vds.GetLayer(li)
            lsrs = lyr.GetSpatialRef()
            tr = None
            if lsrs is not None:
                if hasattr(lsrs, "SetAxisMappingStrategy"):
                    lsrs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
                if not lsrs.IsSame(ras_srs):
                    tr = osr.CoordinateTransformation(lsrs, ras_srs)
            for feat in lyr:
                g = feat.GetGeometryRef()
                if g is None:
                    continue
                g = g.Clone()
                g.FlattenTo2D()
                if tr is not None:
                    g.Transform(tr)
                if g.GetGeometryType() in (ogr.wkbPolygon, ogr.wkbMultiPolygon) or "POLYGON" in g.GetGeometryName():
                    geoms.append(g)
        vds = None
    elif mask_wkt:
        g = ogr.CreateGeometryFromWkt(mask_wkt)
        if g is None:
            raise ValueError("Invalid mask geometry.")
        if mask_crs_wkt:
            msrs = _srs(mask_crs_wkt)
            if not msrs.IsSame(ras_srs):
                g.Transform(osr.CoordinateTransformation(msrs, ras_srs))
        geoms.append(g)
    if not geoms:
        raise ValueError("No polygon found to use as a mask.")

    union = geoms[0]
    for g in geoms[1:]:
        union = union.Union(g)
    if union.IsEmpty():
        raise ValueError("The mask polygon is empty.")

    x0, y0, x1, y1 = ri.bounds
    ras_box = ogr.CreateGeometryFromWkt(
        "POLYGON(({0} {1},{2} {1},{2} {3},{0} {3},{0} {1}))".format(x0, y0, x1, y1))
    if not union.Intersects(ras_box):
        raise ValueError("The mask does not overlap the raster.")

    # Write the cutline to an in-memory dataset in the raster CRS.
    cut_path = "/vsimem/tips_cut_{}.geojson".format(uuid.uuid4().hex)
    drv = ogr.GetDriverByName("GeoJSON")
    cds = drv.CreateDataSource(cut_path)
    clyr = cds.CreateLayer("cut", srs=ras_srs, geom_type=ogr.wkbMultiPolygon)
    f = ogr.Feature(clyr.GetLayerDefn())
    f.SetGeometry(union)
    clyr.CreateFeature(f)
    cds = None

    rx, ry = ri.res
    is_float = ri.dtype.startswith("Float")
    nodata = ri.nodata
    if nodata is None:
        nodata = float("nan") if is_float else _int_nodata(ri.dtype)

    warp_kw = dict(
        format="GTiff",
        cutlineDSName=cut_path,
        cropToCutline=bool(crop),
        dstNodata=nodata,
        srcNodata=ri.nodata,
        xRes=rx, yRes=ry,
        targetAlignedPixels=False,
        resampleAlg="near",
        warpOptions=["CUTLINE_ALL_TOUCHED={}".format("TRUE" if all_touched else "FALSE")],
        creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"],
        multithread=True,
        callback=lambda c, m, d: (_emit(10 + 85 * c, "Extracting masked cells..."), 1)[1],
    )
    if crop:
        # Snap the output window to the source grid: expand the mask bounds
        # outward to whole source cells measured from the source origin, so the
        # extracted pixels are the source pixels themselves.
        mx0, mx1, my0, my1 = union.GetEnvelope()
        gx0, gy1 = ri.gt[0], ri.gt[3]
        cx0 = gx0 + math.floor((max(mx0, x0) - gx0) / rx) * rx
        cx1 = gx0 + math.ceil((min(mx1, x1) - gx0) / rx) * rx
        cy1 = gy1 - math.floor((gy1 - min(my1, y1)) / ry) * ry
        cy0 = gy1 - math.ceil((gy1 - max(my0, y0)) / ry) * ry
        warp_kw["outputBounds"] = (cx0, cy0, cx1, cy1)
        warp_kw["cropToCutline"] = False

    if os.path.exists(str(output_path)):
        gdal.GetDriverByName("GTiff").Delete(str(output_path))
    os.makedirs(os.path.dirname(os.path.abspath(str(output_path))), exist_ok=True)
    ds = gdal.Warp(str(output_path), ri.path, **warp_kw)
    if ds is None:
        raise IOError("Extraction failed.")
    b = ds.GetRasterBand(1)
    original = gdal.Open(ri.path)
    src_band = original.GetRasterBand(1)
    if src_band.GetScale() is not None:
        b.SetScale(src_band.GetScale())
    if src_band.GetOffset() is not None:
        b.SetOffset(src_band.GetOffset())
    if src_band.GetUnitType():
        b.SetUnitType(src_band.GetUnitType())
    arr = rio.read_block(ds, 0, 0, ds.RasterXSize, ds.RasterYSize)
    n_valid = int((~np.isnan(arr)).sum())
    try:
        b.ComputeStatistics(False)
    except Exception:
        pass
    out_w, out_h = ds.RasterXSize, ds.RasterYSize
    ds = None
    gdal.Unlink(cut_path)

    area = abs(union.GetArea())
    _emit(100, "Extraction complete.")
    return {
        "status": "SUCCESS",
        "output_path": str(output_path),
        "valid_pixels": n_valid,
        "size": [out_w, out_h],
        "mask_area": area,
        "mask_area_units": "square degrees" if ri.is_geographic() else "square map units",
    }


def _int_nodata(dtype: str):
    return {"Byte": 0, "UInt16": 65535, "Int16": -32768, "UInt32": 4294967295, "Int32": -2147483648}.get(dtype, 0)


# ─────────────────────────────────────────────────────────────────────────────
# Raster to Point
# ─────────────────────────────────────────────────────────────────────────────

def raster_to_point(
    input_path: str,
    output_path: str,
    value_min: Optional[float] = None,
    value_max: Optional[float] = None,
    step: int = 1,
    add_latlon: bool = True,
    max_points: int = 20_000_000,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Converts valid raster cells to points at cell centres.

    Output format follows the extension: ``.gpkg`` (recommended: fast, no size
    limit), ``.shp`` or ``.csv``. ``step`` keeps every Nth row and column.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    ri = rio.info(input_path)
    step = max(1, int(step))
    src = gdal.Open(ri.path)
    band = src.GetRasterBand(1)
    gt = ri.gt

    # Count first so an unexpectedly huge output is refused before writing.
    _emit(2, "Counting qualifying cells...")
    total = 0
    for xo, yo, xs, ys in rio.iter_windows(ri.width, ri.height, 2048):
        a = rio.read_block(src,xo,yo,xs,ys)
        m = _point_mask(a, xo, yo, step, value_min, value_max)
        total += int(m.sum())
    if total == 0:
        raise ValueError("No cells qualify for conversion (check NoData or the value range).")
    if total > max_points:
        raise ValueError(
            "{:,} points would be created (limit {:,}). Use a value range or a larger step.".format(total, max_points))

    ext = os.path.splitext(str(output_path))[1].lower()
    ras_srs = _srs(ri.wkt)
    to_wgs = osr.CoordinateTransformation(ras_srs, _srs("EPSG:4326")) if add_latlon else None

    if ext == ".csv":
        import csv
        fh = open(str(output_path), "w", newline="", encoding="utf-8")
        writer = csv.writer(fh)
        writer.writerow(["id", "x", "y"] + (["lat", "lon"] if add_latlon else []) + ["row", "col", "value"])
        lyr = None
        ds_out = None
    else:
        driver_name = "GPKG" if ext == ".gpkg" else "ESRI Shapefile"
        drv = ogr.GetDriverByName(driver_name)
        if os.path.exists(str(output_path)):
            drv.DeleteDataSource(str(output_path))
        ds_out = drv.CreateDataSource(str(output_path))
        if ds_out is None:
            raise IOError("Could not create '{}'.".format(output_path))
        lyr = ds_out.CreateLayer("points", srs=ras_srs, geom_type=ogr.wkbPoint)
        lyr.CreateField(ogr.FieldDefn("VALUE", ogr.OFTReal))
        lyr.CreateField(ogr.FieldDefn("ROW", ogr.OFTInteger))
        lyr.CreateField(ogr.FieldDefn("COL", ogr.OFTInteger))
        if add_latlon:
            lyr.CreateField(ogr.FieldDefn("LAT", ogr.OFTReal))
            lyr.CreateField(ogr.FieldDefn("LON", ogr.OFTReal))
        defn = lyr.GetLayerDefn()
        writer = None
        fh = None

    written = 0
    try:
        if lyr is not None:
            lyr.StartTransaction()
        for xo, yo, xs, ys in rio.iter_windows(ri.width, ri.height, 1024):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Conversion cancelled.")
            a = rio.read_block(src,xo,yo,xs,ys)
            m = _point_mask(a, xo, yo, step, value_min, value_max)
            rr, cc = np.nonzero(m)
            if not rr.size:
                continue
            rows = rr + yo
            cols = cc + xo
            # Cell-centre coordinates from the full affine geotransform.
            px = cols + 0.5
            py = rows + 0.5
            xs_ = gt[0] + px * gt[1] + py * gt[2]
            ys_ = gt[3] + px * gt[4] + py * gt[5]
            vals = a[rr, cc]
            if add_latlon:
                ll = to_wgs.TransformPoints(np.column_stack([xs_, ys_]).tolist())
            for i in range(rr.size):
                if writer is not None:
                    row = [written + 1, repr(float(xs_[i])), repr(float(ys_[i]))]
                    if add_latlon:
                        row += [repr(ll[i][1]), repr(ll[i][0])]
                    row += [int(rows[i]), int(cols[i]), repr(float(vals[i]))]
                    writer.writerow(row)
                else:
                    feat = ogr.Feature(defn)
                    feat.SetField("VALUE", float(vals[i]))
                    feat.SetField("ROW", int(rows[i]))
                    feat.SetField("COL", int(cols[i]))
                    if add_latlon:
                        feat.SetField("LAT", float(ll[i][1]))
                        feat.SetField("LON", float(ll[i][0]))
                    g = ogr.Geometry(ogr.wkbPoint)
                    g.AddPoint_2D(float(xs_[i]), float(ys_[i]))
                    feat.SetGeometry(g)
                    lyr.CreateFeature(feat)
                written += 1
            if lyr is not None and written % 200000 < rr.size:
                lyr.CommitTransaction()
                lyr.StartTransaction()
            _emit(5 + 93.0 * written / total, "Writing points {:,}/{:,}".format(written, total))
        if lyr is not None:
            lyr.CommitTransaction()
    finally:
        if fh is not None:
            fh.close()
        ds_out = None
        src = None

    _emit(100, "Raster to point complete.")
    return {"status": "SUCCESS", "output_path": str(output_path), "points": written}


def _point_mask(a, xo, yo, step, vmin, vmax):
    m = ~np.isnan(a)
    if vmin is not None:
        m &= a >= vmin
    if vmax is not None:
        m &= a <= vmax
    if step > 1:
        rr = (np.arange(a.shape[0]) + yo) % step == 0
        cc = (np.arange(a.shape[1]) + xo) % step == 0
        m &= rr[:, None] & cc[None, :]
    return m


# ─────────────────────────────────────────────────────────────────────────────
# Extract Values to Points
# ─────────────────────────────────────────────────────────────────────────────

def sample_rasters(
    points: Sequence[Tuple[float, float]],
    points_crs_wkt: str,
    raster_paths: Sequence[str],
    method: str = "nearest",
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Samples each raster at each point.

    Returns ``{"values": [[v_r1, v_r2, ...], ...], "rasters": [...]}`` where a
    value is None when the point is outside the raster or on NoData.

    ``bilinear`` interpolates between the four surrounding cell centres and
    returns None if any of them is NoData, rather than blending NoData into a
    plausible-looking temperature.
    """
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    psrs = _srs(points_crs_wkt)
    values = [[None] * len(raster_paths) for _ in range(len(pts))]

    for ri_idx, path in enumerate(raster_paths):
        if is_cancelled and is_cancelled():
            raise RuntimeError("Sampling cancelled.")
        ri = rio.info(path)
        rsrs = _srs(ri.wkt)
        if psrs.IsSame(rsrs):
            xy = pts
        else:
            tr = osr.CoordinateTransformation(psrs, rsrs)
            xy = np.asarray([p[:2] for p in tr.TransformPoints(pts.tolist())], dtype=np.float64)

        gt = ri.gt
        det = gt[1] * gt[5] - gt[2] * gt[4]
        dx = xy[:, 0] - gt[0]
        dy = xy[:, 1] - gt[3]
        col_f = (dx * gt[5] - dy * gt[2]) / det
        row_f = (dy * gt[1] - dx * gt[4]) / det

        ds = gdal.Open(ri.path)
        band = ds.GetRasterBand(1)

        if method == "bilinear":
            c0 = np.floor(col_f - 0.5).astype(int)
            r0 = np.floor(row_f - 0.5).astype(int)
            need_rows = np.concatenate([r0, r0 + 1])
            need_cols = np.concatenate([c0, c0 + 1])
        else:
            c0 = np.floor(col_f).astype(int)
            r0 = np.floor(row_f).astype(int)
            need_rows, need_cols = r0, c0

        inside = (need_rows >= 0) & (need_rows < ri.height) & (need_cols >= 0) & (need_cols < ri.width)
        if inside.any():
            ry0, ry1 = int(need_rows[inside].min()), int(need_rows[inside].max())
            rx0, rx1 = int(need_cols[inside].min()), int(need_cols[inside].max())
            # Read only the window covering the points.
            win = rio.read_block(ds,rx0,ry0,rx1-rx0+1,ry1-ry0+1)

            def cell(r, c):
                if r < 0 or c < 0 or r >= ri.height or c >= ri.width:
                    return np.nan
                return win[r - ry0, c - rx0]

            for i in range(len(pts)):
                if method == "bilinear":
                    fx = (col_f[i] - 0.5) - c0[i]
                    fy = (row_f[i] - 0.5) - r0[i]
                    q = [cell(r0[i], c0[i]), cell(r0[i], c0[i] + 1), cell(r0[i] + 1, c0[i]), cell(r0[i] + 1, c0[i] + 1)]
                    if any(np.isnan(v) for v in q):
                        v = np.nan
                    else:
                        v = (q[0] * (1 - fx) * (1 - fy) + q[1] * fx * (1 - fy)
                             + q[2] * (1 - fx) * fy + q[3] * fx * fy)
                else:
                    v = cell(r0[i], c0[i])
                values[i][ri_idx] = None if np.isnan(v) else float(v)
        ds = None
        if progress_callback:
            progress_callback(100.0 * (ri_idx + 1) / len(raster_paths),
                              "Sampled {}/{} rasters".format(ri_idx + 1, len(raster_paths)))

    return {"values": values, "rasters": [str(p) for p in raster_paths], "method": method}
