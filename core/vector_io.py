"""
TIPS Vector I/O
===============

The plugin's single vector layer: reading, writing, converting, and turning
rasters into polygons.

Design rules
------------
* **One writer.** Every vector the plugin produces is written through
  :func:`write_layer`, so format quirks are handled in exactly one place --
  notably Shapefile's 10-character field-name limit and its one-geometry-type
  rule, which silently corrupt attribute names if each tool handles them alone.
* **CRS is never invented.** A layer is written in a stated CRS, and
  reprojection only happens when a target is explicitly requested. A source
  with no CRS is reported as such rather than being assumed to be WGS 84.
* **Geometry is validated before it is written.** Polygonisation of real data
  produces self-intersections often enough that an unchecked write leaves files
  other software refuses to open.

Everything uses GDAL/OGR only, so it works in QGIS's bundled Python with no
extra packages.
"""

from __future__ import annotations

import logging
import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()

logger = logging.getLogger(__name__)

try:
    from scipy import ndimage
except ImportError:  # pragma: no cover
    ndimage = None


# ─────────────────────────────────────────────────────────────────────────────
# Formats
# ─────────────────────────────────────────────────────────────────────────────

#: Writable formats: label -> (extension, OGR driver, supports multiple layers).
WRITE_FORMATS = [
    ("GeoPackage", ".gpkg", "GPKG", True),
    ("ESRI Shapefile", ".shp", "ESRI Shapefile", False),
    ("GeoJSON", ".geojson", "GeoJSON", False),
    ("KML", ".kml", "KML", True),
    ("Comma-separated values", ".csv", "CSV", False),
]

#: Extensions accepted on import. KMZ and zipped shapefiles are read through
#: GDAL's virtual file system, so no unpacking step is needed.
READ_EXTENSIONS = [".gpkg", ".shp", ".geojson", ".json", ".kml", ".kmz", ".gml",
                   ".gpx", ".dxf", ".tab", ".mif", ".zip", ".csv", ".sqlite", ".fgb"]

_VSI_PREFIX = {".kmz": "/vsizip/", ".zip": "/vsizip/"}


def driver_for(path: str) -> Tuple[str, str]:
    """Returns ``(ogr_driver_name, extension)`` implied by a path's extension."""
    ext = os.path.splitext(str(path))[1].lower()
    for _label, e, drv, _multi in WRITE_FORMATS:
        if e == ext:
            return drv, e
    return "GPKG", ".gpkg"


def read_filter() -> str:
    """Qt file dialog filter covering every readable vector format."""
    return ("Vector layers (*.gpkg *.shp *.geojson *.json *.kml *.kmz *.gml *.gpx "
            "*.dxf *.tab *.mif *.zip *.csv *.sqlite *.fgb);;"
            "GeoPackage (*.gpkg);;Shapefile (*.shp);;GeoJSON (*.geojson *.json);;"
            "KML / KMZ (*.kml *.kmz);;GML (*.gml);;GPX (*.gpx);;DXF (*.dxf);;"
            "MapInfo (*.tab *.mif);;Zipped shapefile (*.zip);;All files (*)")


def resolve_source(path: str) -> str:
    """Path GDAL should open, adding the zip virtual prefix where needed."""
    p = str(path)
    if p.startswith("/vsi"):
        return p
    ext = os.path.splitext(p)[1].lower()
    prefix = _VSI_PREFIX.get(ext)
    return (prefix + p) if prefix else p


# ─────────────────────────────────────────────────────────────────────────────
# Reading
# ─────────────────────────────────────────────────────────────────────────────

_GEOM_NAMES = {
    ogr.wkbPoint: "Point", ogr.wkbMultiPoint: "MultiPoint",
    ogr.wkbLineString: "Line", ogr.wkbMultiLineString: "MultiLine",
    ogr.wkbPolygon: "Polygon", ogr.wkbMultiPolygon: "MultiPolygon",
    ogr.wkbUnknown: "Mixed", ogr.wkbNone: "Table",
}


def _srs_label(srs) -> str:
    if srs is None:
        return "Unknown"
    code = srs.GetAuthorityCode(None)
    auth = srs.GetAuthorityName(None)
    if auth and code:
        return "{}:{}".format(auth, code)
    name = srs.GetName() if hasattr(srs, "GetName") else None
    return name or "Custom"


def list_layers(path: str) -> List[Dict[str, Any]]:
    """Describes every layer in a vector source.

    Formats such as GeoPackage, KML and DXF routinely hold several layers in one
    file; opening only the first silently loads the wrong data, so callers are
    given the whole list and pick explicitly.

    Returns:
        One dict per layer with ``name``, ``geometry``, ``features``, ``crs``,
        ``crs_wkt`` and ``fields``.
    """
    src = resolve_source(path)
    ds = ogr.Open(src, 0)
    if ds is None:
        raise IOError("No vector layers could be read from '{}'.".format(path))
    out = []
    for i in range(ds.GetLayerCount()):
        lyr = ds.GetLayerByIndex(i)
        if lyr is None:
            continue
        defn = lyr.GetLayerDefn()
        srs = lyr.GetSpatialRef()
        out.append({
            "index": i,
            "name": lyr.GetName(),
            "geometry": _GEOM_NAMES.get(lyr.GetGeomType(), "Geometry {}".format(lyr.GetGeomType())),
            "features": int(lyr.GetFeatureCount()),
            "crs": _srs_label(srs),
            "crs_wkt": srs.ExportToWkt() if srs else "",
            "fields": [defn.GetFieldDefn(f).GetName() for f in range(defn.GetFieldCount())],
        })
    ds = None
    if not out:
        raise IOError("'{}' contains no vector layers.".format(path))
    return out


def _srs_from(wkt_or_epsg) -> Optional["osr.SpatialReference"]:
    if wkt_or_epsg in (None, "", 0):
        return None
    srs = osr.SpatialReference()
    if isinstance(wkt_or_epsg, int):
        srs.ImportFromEPSG(int(wkt_or_epsg))
    else:
        text = str(wkt_or_epsg)
        if text.upper().startswith("EPSG:"):
            srs.ImportFromEPSG(int(text.split(":")[1]))
        else:
            srs.ImportFromWkt(text)
    if hasattr(srs, "SetAxisMappingStrategy"):
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def layer_extent(path: str, layer: Optional[str] = None,
                 target_crs_wkt: Optional[str] = None) -> Dict[str, Any]:
    """Bounding box of a vector layer, optionally in another CRS.

    This is what "use a vector as an extent" needs: the outline is densified
    before transforming, so a box that is a rectangle in one projection does not
    lose its bulging edges in another and end up clipping real data away.

    Returns:
        ``{"bounds": (minx, miny, maxx, maxy), "crs_wkt": ..., "features": n}``
    """
    src = resolve_source(path)
    ds = ogr.Open(src, 0)
    if ds is None:
        raise IOError("Could not open '{}'.".format(path))
    lyr = ds.GetLayerByName(layer) if layer else ds.GetLayerByIndex(0)
    if lyr is None:
        raise IOError("Layer '{}' not found in '{}'.".format(layer, path))
    x0, x1, y0, y1 = lyr.GetExtent()
    n = int(lyr.GetFeatureCount())
    src_srs = lyr.GetSpatialRef()
    out_wkt = src_srs.ExportToWkt() if src_srs else ""

    if target_crs_wkt and src_srs:
        dst = _srs_from(target_crs_wkt)
        if dst is not None and not src_srs.IsSame(dst):
            s = src_srs.Clone()
            if hasattr(s, "SetAxisMappingStrategy"):
                s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            ct = osr.CoordinateTransformation(s, dst)
            k = 24
            e = np.linspace(0.0, 1.0, k)
            xs = np.concatenate([x0 + (x1 - x0) * e, x0 + (x1 - x0) * e, np.full(k, x0), np.full(k, x1)])
            ys = np.concatenate([np.full(k, y0), np.full(k, y1), y0 + (y1 - y0) * e, y0 + (y1 - y0) * e])
            pts = ct.TransformPoints(list(zip(xs.tolist(), ys.tolist())))
            px = [p[0] for p in pts if math.isfinite(p[0])]
            py = [p[1] for p in pts if math.isfinite(p[1])]
            if not px or not py:
                raise ValueError("The extent could not be transformed into the target CRS.")
            x0, x1, y0, y1 = min(px), max(px), min(py), max(py)
            out_wkt = dst.ExportToWkt()
    ds = None
    return {"bounds": (x0, y0, x1, y1), "crs_wkt": out_wkt, "features": n}


def dissolved_geometry(path: str, layer: Optional[str] = None,
                       target_crs_wkt: Optional[str] = None) -> Tuple[str, str]:
    """All features of a layer merged into one geometry, as ``(wkt, crs_wkt)``.

    Used wherever a vector defines a *shape* to clip or summarise by, rather
    than a mere bounding box.
    """
    src = resolve_source(path)
    ds = ogr.Open(src, 0)
    if ds is None:
        raise IOError("Could not open '{}'.".format(path))
    lyr = ds.GetLayerByName(layer) if layer else ds.GetLayerByIndex(0)
    if lyr is None:
        raise IOError("Layer '{}' not found in '{}'.".format(layer, path))
    src_srs = lyr.GetSpatialRef()
    union = None
    lyr.ResetReading()
    for feat in lyr:
        g = feat.GetGeometryRef()
        if g is None or g.IsEmpty():
            continue
        g = g.Clone()
        if not g.IsValid():
            g = g.Buffer(0)
        union = g if union is None else union.Union(g)
    if union is None:
        raise ValueError("'{}' contains no usable geometry.".format(path))

    crs_wkt = src_srs.ExportToWkt() if src_srs else ""
    if target_crs_wkt and src_srs:
        dst = _srs_from(target_crs_wkt)
        s = src_srs.Clone()
        if hasattr(s, "SetAxisMappingStrategy"):
            s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if dst is not None and not s.IsSame(dst):
            union.Transform(osr.CoordinateTransformation(s, dst))
            crs_wkt = dst.ExportToWkt()
    wkt = union.ExportToWkt()
    ds = None
    return wkt, crs_wkt


# ─────────────────────────────────────────────────────────────────────────────
# Writing
# ─────────────────────────────────────────────────────────────────────────────

def _unique_field_names(names: Sequence[str], limit: int) -> List[str]:
    """Truncates names to ``limit`` characters while keeping them distinct.

    Shapefile allows only 10-character field names. Truncating blindly turns
    ``Temp_Mean_C`` and ``Temp_Max_C`` into the same name and the second column
    is silently dropped, so collisions are resolved with a numeric suffix.
    """
    out, seen = [], {}
    for n in names:
        base = n[:limit]
        if base not in seen:
            seen[base] = 0
            out.append(base)
            continue
        seen[base] += 1
        suffix = str(seen[base])
        out.append(base[:max(1, limit - len(suffix))] + suffix)
    return out


_OGR_TYPES = {"int": ogr.OFTInteger, "float": ogr.OFTReal, "str": ogr.OFTString}


def write_layer(out_path: str, geometries: Sequence[str], crs_wkt: str,
                fields: Optional[Sequence[Tuple[str, str]]] = None,
                records: Optional[Sequence[Dict[str, Any]]] = None,
                layer_name: str = "layer", geom_type=ogr.wkbPolygon,
                overwrite: bool = True) -> Dict[str, Any]:
    """Writes geometries and attributes to any supported vector format.

    Args:
        geometries: WKT strings, all in ``crs_wkt``.
        fields: ``[(name, "int"|"float"|"str"), ...]`` in column order.
        records: One dict per geometry, keyed by the *original* field names.
        geom_type: OGR geometry type for the layer.

    Returns:
        ``{"status", "path", "features", "layer", "renamed_fields"}`` where
        ``renamed_fields`` reports any name a format forced to change, so the
        caller can tell the user rather than leaving them to discover it.
    """
    drv_name, ext = driver_for(out_path)
    out_path = os.path.splitext(str(out_path))[0] + ext
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)

    if overwrite and os.path.exists(out_path):
        drv = ogr.GetDriverByName(drv_name)
        try:
            drv.DeleteDataSource(out_path)
        except Exception:
            for e in (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix"):
                side = os.path.splitext(out_path)[0] + e
                if os.path.exists(side):
                    try:
                        os.remove(side)
                    except OSError:
                        pass

    driver = ogr.GetDriverByName(drv_name)
    if driver is None:
        raise IOError("This GDAL build has no '{}' driver.".format(drv_name))
    ds = driver.CreateDataSource(out_path)
    if ds is None:
        raise IOError("Could not create '{}' (the path may be locked or read-only).".format(out_path))

    srs = _srs_from(crs_wkt) if crs_wkt else None
    lyr = ds.CreateLayer(str(layer_name)[:60], srs=srs, geom_type=geom_type)
    if lyr is None:
        raise IOError("Could not create layer '{}' in '{}'.".format(layer_name, out_path))

    fields = list(fields or [])
    orig = [f[0] for f in fields]
    limit = 10 if drv_name == "ESRI Shapefile" else 60
    final = _unique_field_names(orig, limit)
    renamed = {o: f for o, f in zip(orig, final) if o != f}

    for (name, kind), fname in zip(fields, final):
        fd = ogr.FieldDefn(fname, _OGR_TYPES.get(kind, ogr.OFTString))
        if kind == "float":
            fd.SetWidth(20)
            fd.SetPrecision(6)
        elif kind == "str":
            fd.SetWidth(80)
        lyr.CreateField(fd)

    defn = lyr.GetLayerDefn()
    written = 0
    lossy = 0
    for i, wkt in enumerate(geometries):
        geom = ogr.CreateGeometryFromWkt(wkt) if isinstance(wkt, str) else wkt
        if geom is None or geom.IsEmpty():
            continue
        if not geom.IsValid():
            # Buffer(0) is the standard repair, but on a shape that merely
            # touches itself it can quietly discard a lobe. A repair that loses
            # area is rejected: reporting a slightly non-OGC-strict geometry is
            # far better than silently shrinking the measured feature.
            try:
                before = geom.GetArea()
                fixed = geom.Buffer(0)
                if (fixed is not None and not fixed.IsEmpty() and fixed.IsValid()
                        and (before <= 0 or abs(fixed.GetArea() - before) <= 0.005 * before)):
                    geom = fixed
                else:
                    lossy += 1
            except Exception:
                lossy += 1
        feat = ogr.Feature(defn)
        feat.SetGeometry(geom)
        if records:
            rec = records[i] if i < len(records) else {}
            for (name, kind), fname in zip(fields, final):
                v = rec.get(name)
                if v is None:
                    continue
                try:
                    if kind == "int":
                        feat.SetField(fname, int(v))
                    elif kind == "float":
                        fv = float(v)
                        if math.isfinite(fv):
                            feat.SetField(fname, fv)
                    else:
                        feat.SetField(fname, str(v))
                except (ValueError, TypeError):
                    pass
        lyr.CreateFeature(feat)
        feat = None
        written += 1

    lyr.SyncToDisk()
    ds = None
    if lossy:
        logger.info("%d geometry/ies kept unrepaired to preserve their exact area", lossy)
    return {"status": "SUCCESS", "path": out_path, "features": written,
            "layer": layer_name, "renamed_fields": renamed, "unrepaired": lossy}


def convert(src_path: str, out_path: str, layer: Optional[str] = None,
            target_crs_wkt: Optional[str] = None,
            progress_callback=None, is_cancelled=None) -> Dict[str, Any]:
    """Converts a vector layer to another format and optionally another CRS.

    Attributes and geometry are carried across unchanged; only the container
    and, if asked, the coordinate system change.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    _emit(5, "Opening the source layer...")
    src = resolve_source(src_path)
    ds = ogr.Open(src, 0)
    if ds is None:
        raise IOError("Could not open '{}'.".format(src_path))
    lyr = ds.GetLayerByName(layer) if layer else ds.GetLayerByIndex(0)
    if lyr is None:
        raise IOError("Layer '{}' not found in '{}'.".format(layer, src_path))

    src_srs = lyr.GetSpatialRef()
    if target_crs_wkt and not src_srs:
        raise ValueError(
            "'{}' has no coordinate reference system, so it cannot be reprojected. "
            "Load it, set its CRS, and convert again.".format(os.path.basename(src_path)))

    transform = None
    out_srs = src_srs
    if target_crs_wkt and src_srs:
        dst = _srs_from(target_crs_wkt)
        s = src_srs.Clone()
        if hasattr(s, "SetAxisMappingStrategy"):
            s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if dst is not None and not s.IsSame(dst):
            transform = osr.CoordinateTransformation(s, dst)
            out_srs = dst

    defn = lyr.GetLayerDefn()
    fields = []
    for i in range(defn.GetFieldCount()):
        fd = defn.GetFieldDefn(i)
        t = fd.GetType()
        kind = "int" if t in (ogr.OFTInteger, ogr.OFTInteger64) else (
            "float" if t == ogr.OFTReal else "str")
        fields.append((fd.GetName(), kind))

    total = max(1, int(lyr.GetFeatureCount()))
    geoms, recs = [], []
    lyr.ResetReading()
    for n, feat in enumerate(lyr):
        if is_cancelled and is_cancelled():
            raise RuntimeError("Vector conversion cancelled.")
        g = feat.GetGeometryRef()
        if g is None or g.IsEmpty():
            continue
        g = g.Clone()
        if transform is not None:
            g.Transform(transform)
        geoms.append(g.ExportToWkt())
        recs.append({name: feat.GetField(name) for name, _k in fields})
        if n % 500 == 0:
            _emit(5 + 80.0 * n / total, "Converting feature {} of {}...".format(n, total))

    geom_type = lyr.GetGeomType()
    name = layer or os.path.splitext(os.path.basename(src_path))[0]
    ds = None

    _emit(90, "Writing the output layer...")
    res = write_layer(out_path, geoms, out_srs.ExportToWkt() if out_srs else "",
                      fields, recs, layer_name=name, geom_type=geom_type)
    _emit(100, "Converted {} feature(s).".format(res["features"]))
    res["source"] = src_path
    return res


# ─────────────────────────────────────────────────────────────────────────────
# Raster -> vector
# ─────────────────────────────────────────────────────────────────────────────

VECTORIZE_MODES = [
    ("Distinct values (classified raster or levels)", "values"),
    ("Above a threshold (detections, hot areas)", "threshold"),
    ("Value ranges", "ranges"),
]


def mask_polygons(
    raster_path: str,
    mode: str = "values",
    band: int = 1,
    threshold: Optional[float] = None,
    ranges: Optional[Sequence[Tuple[float, float, str]]] = None,
    min_area_pixels: int = 1,
    simplify_tolerance: float = 0.0,
    separate_parts: bool = True,
    value_raster_path: Optional[str] = None,
    class_labels: Optional[Dict[int, str]] = None,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Builds polygons for a mask, activity-level, detection or classified raster.

    Args:
        mode: ``"values"`` gives one polygon set per distinct pixel value (the
            right choice for classified rasters and multi-level activity maps);
            ``"threshold"`` extracts everything at or above ``threshold`` as one
            class (detections); ``"ranges"`` groups values into named bands.
        min_area_pixels: Parts smaller than this are dropped as noise.
        simplify_tolerance: Optional geometry simplification, in CRS units.
            0 keeps the exact pixel boundaries.
        separate_parts: When true each connected region becomes its own polygon
            with its own statistics; when false all regions of a value are one
            multi-part feature.
        value_raster_path: A co-registered raster (typically the original
            values the mask came from) to summarise per polygon.

    Returns:
        ``{"geometries", "records", "fields", "crs_wkt", "per_class",
        "cell_area_sqm"}`` -- the features, not a file.

    Every polygon is in the raster's own CRS with vertices on exact pixel
    corners, so the vector and the raster overlay without any shift. This is the
    single place mask geometry is derived; both the Vectorize tool and the mask
    editor's rebuild call it, so an edited mask and a freshly vectorised one can
    never disagree about how pixels become polygons.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    _emit(4, "Reading the raster...")
    arr, ri = rio.read_float(raster_path, band)
    if not np.isfinite(arr).any():
        raise ValueError("'{}' has no valid pixels to vectorize.".format(os.path.basename(raster_path)))

    # ── Reduce the raster to integer class codes ────────────────────────────
    labels_by_class: Dict[int, str] = {}
    if mode == "threshold":
        if threshold is None:
            raise ValueError("A threshold value is required for threshold mode.")
        codes = np.where(np.isfinite(arr) & (arr >= float(threshold)), 1, 0).astype(np.int32)
        labels_by_class[1] = "at or above {:g}".format(threshold)
    elif mode == "ranges":
        if not ranges:
            raise ValueError("At least one value range is required for range mode.")
        codes = np.zeros(arr.shape, dtype=np.int32)
        for i, item in enumerate(ranges, start=1):
            lo, hi = float(item[0]), float(item[1])
            name = item[2] if len(item) > 2 and item[2] else "{:g} to {:g}".format(lo, hi)
            codes[np.isfinite(arr) & (arr >= lo) & (arr <= hi)] = i
            labels_by_class[i] = name
    else:
        finite = np.isfinite(arr)
        vals = arr[finite]
        # Value mode assumes each pixel already carries a class code. Rounding
        # continuous measurements to integers would produce a plausible-looking
        # but meaningless result, so it is refused with a usable alternative
        # rather than silently accepted.
        if vals.size and np.abs(vals - np.rint(vals)).max() > 1e-6:
            raise ValueError(
                "This raster holds continuous measurements, not class codes, so "
                "'distinct values' would invent classes by rounding. Classify or "
                "reclassify it first, or use threshold or range mode instead.")
        distinct = np.unique(np.rint(vals)) if vals.size else np.array([])
        if distinct.size > 256:
            raise ValueError(
                "This raster holds {} distinct values, which is too many to treat as "
                "classes. Reclassify it into fewer classes first.".format(distinct.size))
        codes = np.where(finite, np.rint(arr), 0).astype(np.int32)
        for v in np.unique(codes):
            if int(v) != 0:
                labels_by_class[int(v)] = (class_labels or {}).get(int(v), "value {}".format(int(v)))

    if class_labels:
        labels_by_class.update({int(k): str(v) for k, v in class_labels.items()})

    present = [int(v) for v in np.unique(codes) if int(v) != 0]
    if not present:
        raise ValueError("Nothing matched: the result would contain no polygons.")

    # ── Connected components, so each region is its own feature ─────────────
    _emit(20, "Finding connected regions...")
    min_px = max(1, int(min_area_pixels))
    if separate_parts and ndimage is not None:
        struct = np.ones((3, 3), dtype=bool)          # 8-connectivity
        region = np.zeros(codes.shape, dtype=np.int32)
        region_class: Dict[int, int] = {}
        next_id = 0
        for cls in present:
            lab, n = ndimage.label(codes == cls, structure=struct)
            if not n:
                continue
            sizes = np.bincount(lab.ravel(), minlength=n + 1)
            keep = np.zeros(n + 1, dtype=np.int32)
            for j in range(1, n + 1):
                if sizes[j] >= min_px:
                    next_id += 1
                    keep[j] = next_id
                    region_class[next_id] = cls
            region = np.where(lab > 0, keep[lab], region)
        if next_id == 0:
            raise ValueError(
                "Every region was smaller than the {}-pixel minimum. Lower it to keep "
                "smaller features.".format(min_px))
    else:
        region = codes.copy()
        if min_px > 1 and ndimage is not None:
            for cls in present:
                lab, n = ndimage.label(codes == cls, structure=np.ones((3, 3), dtype=bool))
                if n:
                    sizes = np.bincount(lab.ravel(), minlength=n + 1)
                    small = np.isin(lab, np.nonzero(sizes < min_px)[0])
                    region[small & (codes == cls)] = 0
        region_class = {int(v): int(v) for v in present}

    if is_cancelled and is_cancelled():
        raise RuntimeError("Vectorization cancelled.")

    # ── Per-region statistics ───────────────────────────────────────────────
    _emit(45, "Measuring regions...")
    stats: Dict[int, Dict[str, float]] = {}
    ids = np.array(sorted(region_class.keys()), dtype=np.int64)
    pixel_counts = np.bincount(region.ravel(), minlength=int(ids.max()) + 1 if ids.size else 1)

    values = None
    if value_raster_path:
        try:
            vals, vri = rio.read_float(value_raster_path, 1)
            if vri.width == ri.width and vri.height == ri.height:
                values = vals
            else:
                ds = rio.aligned_dataset(ri, value_raster_path, "bilinear")
                values = rio.read_block(ds, 0, 0, ri.width, ri.height)
                ds = None
        except Exception as exc:
            logger.warning("Could not summarise values from %s: %s", value_raster_path, exc)

    if values is not None and ndimage is not None and ids.size:
        valid = np.isfinite(values)
        sl = np.where(valid, region, 0)
        counts = np.bincount(sl.ravel(), minlength=int(ids.max()) + 1)
        usable = [int(i) for i in ids if counts[i] > 0]
        if usable:
            means = ndimage.mean(values, sl, usable)
            mins = ndimage.minimum(values, sl, usable)
            maxs = ndimage.maximum(values, sl, usable)
            sums = ndimage.sum(values, sl, usable)
            for i, m, lo, hi, sm in zip(usable, means, mins, maxs, sums):
                stats[int(i)] = {"mean": float(m), "min": float(lo), "max": float(hi),
                                 "sum": float(sm)}

    cx, cy = rio.cell_size_metres(ri)
    cell_area = abs(cx * cy)

    # ── Polygonize ──────────────────────────────────────────────────────────
    _emit(62, "Tracing polygon boundaries...")
    mem_r = gdal.GetDriverByName("MEM").Create("", ri.width, ri.height, 1, gdal.GDT_Int32)
    mem_r.SetGeoTransform(ri.gt)
    if ri.wkt:
        mem_r.SetProjection(ri.wkt)
    rb = mem_r.GetRasterBand(1)
    rb.WriteArray(region)
    rb.SetNoDataValue(0)

    srs = _srs_from(ri.wkt) if ri.wkt else None
    mem_name = "MEM" if ogr.GetDriverByName("MEM") is not None else "Memory"
    mem_v = ogr.GetDriverByName(mem_name).CreateDataSource("vec")
    if mem_v is None:
        raise IOError("GDAL's in-memory vector driver is unavailable.")
    mem_l = mem_v.CreateLayer("p", srs=srs, geom_type=ogr.wkbPolygon)
    mem_l.CreateField(ogr.FieldDefn("RID", ogr.OFTInteger))
    # Regions are grouped with 8-connectivity (two cells meeting at a corner are
    # one physical feature) but traced with 4-connectivity, which is the only
    # way to get simple, valid rings: a diagonal join traced as one ring touches
    # itself, and repairing that shape afterwards silently discards one of its
    # lobes. The 4-connected parts of a region are re-assembled below into a
    # single multi-part feature, so the grouping is preserved and the area comes
    # out exactly equal to the pixels it was made from.
    gdal.Polygonize(rb, rb, mem_l, 0, [], callback=None)

    _emit(80, "Building features...")
    parts: Dict[int, List[Any]] = {}
    mem_l.ResetReading()
    for feat in mem_l:
        rid = int(feat.GetField("RID") or 0)
        if rid <= 0:
            continue
        g = feat.GetGeometryRef()
        if g is None or g.IsEmpty():
            continue
        parts.setdefault(rid, []).append(g.Clone())

    geoms, recs = [], []
    per_class: Dict[str, int] = {}
    for rid in sorted(parts.keys()):
        pieces = parts[rid]
        if len(pieces) == 1:
            g = pieces[0]
        else:
            g = ogr.Geometry(ogr.wkbMultiPolygon)
            for piece in pieces:
                if piece.GetGeometryType() in (ogr.wkbMultiPolygon, ogr.wkbMultiPolygon25D):
                    for j in range(piece.GetGeometryCount()):
                        g.AddGeometry(piece.GetGeometryRef(j))
                else:
                    g.AddGeometry(piece)
        if simplify_tolerance and simplify_tolerance > 0:
            simplified = g.SimplifyPreserveTopology(float(simplify_tolerance))
            if simplified is not None and not simplified.IsEmpty():
                g = simplified
        cls = int(region_class.get(rid, rid))
        npx = int(pixel_counts[rid]) if rid < pixel_counts.size else 0
        label = labels_by_class.get(cls, "value {}".format(cls))
        rec = {"ID": rid, "Class": cls, "ClassName": label,
               "PixelCount": npx, "AreaSqM": npx * cell_area}
        st = stats.get(rid)
        if st:
            rec.update({"ValueMean": st["mean"], "ValueMin": st["min"],
                        "ValueMax": st["max"], "ValueSum": st["sum"]})
        geoms.append(g.ExportToWkt())
        recs.append(rec)
        per_class[label] = per_class.get(label, 0) + 1

    mem_v = None
    mem_r = None

    fields = [("ID", "int"), ("Class", "int"), ("ClassName", "str"),
              ("PixelCount", "int"), ("AreaSqM", "float")]
    if stats:
        fields += [("ValueMean", "float"), ("ValueMin", "float"),
                   ("ValueMax", "float"), ("ValueSum", "float")]

    _emit(90, "Built {} region(s).".format(len(geoms)))
    return {"geometries": geoms, "records": recs, "fields": fields, "crs_wkt": ri.wkt,
            "per_class": per_class, "cell_area_sqm": cell_area,
            "source_raster": raster_path}


def vectorize_raster(
    raster_path: str,
    out_path: str,
    mode: str = "values",
    band: int = 1,
    threshold: Optional[float] = None,
    ranges: Optional[Sequence[Tuple[float, float, str]]] = None,
    min_area_pixels: int = 1,
    simplify_tolerance: float = 0.0,
    separate_parts: bool = True,
    value_raster_path: Optional[str] = None,
    layer_name: str = "vectorized",
    class_labels: Optional[Dict[int, str]] = None,
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Turns a raster into polygons and writes them to a vector file.

    A thin wrapper over :func:`mask_polygons` plus :func:`write_layer`, so the
    geometry it produces is identical to what the mask editor rebuilds.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(raster_path, "vectorize", "Vectorize Raster")
    built = mask_polygons(
        raster_path, mode=mode, band=band, threshold=threshold, ranges=ranges,
        min_area_pixels=min_area_pixels, simplify_tolerance=simplify_tolerance,
        separate_parts=separate_parts, value_raster_path=value_raster_path,
        class_labels=class_labels, progress_callback=progress_callback,
        is_cancelled=is_cancelled)

    if progress_callback:
        progress_callback(92.0, "Writing the vector layer...")
    res = write_layer(out_path, built["geometries"], built["crs_wkt"], built["fields"],
                      built["records"], layer_name=layer_name, geom_type=ogr.wkbMultiPolygon)
    res.update({"per_class": built["per_class"], "classes": len(built["per_class"]),
                "cell_area_sqm": built["cell_area_sqm"], "source_raster": raster_path,
                "crs_wkt": built["crs_wkt"]})
    if progress_callback:
        progress_callback(100.0, "Vectorized {} region(s) in {} class(es).".format(
            res["features"], len(built["per_class"])))
    return res
