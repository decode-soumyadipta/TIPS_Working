"""
TIPS Vector Exporter Engine
===========================
Converts raster binary masks (anomaly hotspots, activity structures) into clean,
georeferenced vector datasets in ESRI Shapefile (.shp) and Google Earth (.kml) formats.
Uses native GDAL/OGR polygonization and coordinate transformations.
"""

from __future__ import annotations

import os
import sys
import logging
from pathlib import Path
from typing import Dict, Any, Optional

try:
    from osgeo import gdal, ogr, osr
    HAS_GDAL_OGR = True
except ImportError:
    HAS_GDAL_OGR = False

logger = logging.getLogger(__name__)


def export_mask_to_shp_and_kml(
    raster_mask_path: str | Path,
    output_shp_path: str | Path,
    output_kml_path: str | Path,
    layer_name: str = "Hotspots",
    min_pixel_area: int = 1
) -> Dict[str, Any]:
    """
    Polygonizes a binary/integer GeoTIFF mask and writes both .shp and .kml vector files.

    Args:
        raster_mask_path: Path to input binary mask GeoTIFF (0=background, 1=detection).
        output_shp_path: Destination path for .shp file.
        output_kml_path: Destination path for .kml file.
        layer_name: Layer name in vector metadata.
        min_pixel_area: Minimum area in pixels to retain a polygon.

    Returns:
        Dict with status, feature_count, shp_path, and kml_path.
    """
    if not HAS_GDAL_OGR:
        raise ImportError("GDAL and OGR are required for vector polygonization.")

    r_path = str(raster_mask_path)
    if not os.path.isfile(r_path):
        raise FileNotFoundError(f"Mask raster not found: {r_path}")

    # Open raster dataset
    ds = gdal.Open(r_path, gdal.GA_ReadOnly)
    if ds is None:
        raise IOError(f"GDAL could not open raster: {r_path}")

    src_band = ds.GetRasterBand(1)
    gt = ds.GetGeoTransform()
    proj_wkt = ds.GetProjection()

    # Source spatial reference
    src_srs = osr.SpatialReference()
    if proj_wkt:
        src_srs.ImportFromWkt(proj_wkt)
    else:
        src_srs.ImportFromEPSG(4326)

    # Calculate pixel area in square meters / units
    pixel_width = abs(gt[1]) if gt else 1.0
    pixel_height = abs(gt[5]) if gt else 1.0
    px_area_units = pixel_width * pixel_height

    # Geometry area is computed directly in the source SRS units. For a geographic
    # (lat/lon) source CRS that is degrees^2, not square meters -- reproject each
    # polygon to an appropriate UTM zone (derived from the raster center) before
    # measuring area so "Area_sqm" is actually in square meters.
    area_transform = None
    if src_srs.IsGeographic() and gt:
        center_lon = gt[0] + gt[1] * (ds.RasterXSize / 2.0)
        center_lat = gt[3] + gt[5] * (ds.RasterYSize / 2.0)
        utm_zone = int((center_lon + 180.0) / 6.0) + 1
        utm_epsg = (32600 if center_lat >= 0 else 32700) + utm_zone
        area_srs = osr.SpatialReference()
        area_srs.ImportFromEPSG(utm_epsg)
        area_transform = osr.CoordinateTransformation(src_srs, area_srs)
        # px_area_units was computed in degrees^2; convert the pixel-area estimate
        # to the same UTM meters via a 1-pixel-wide probe geometry at the center.
        probe = ogr.Geometry(ogr.wkbLinearRing)
        probe.AddPoint(center_lon, center_lat)
        probe.AddPoint(center_lon + pixel_width, center_lat)
        probe.AddPoint(center_lon + pixel_width, center_lat + pixel_height)
        probe.AddPoint(center_lon, center_lat + pixel_height)
        probe.AddPoint(center_lon, center_lat)
        probe_poly = ogr.Geometry(ogr.wkbPolygon)
        probe_poly.AddGeometry(probe)
        probe_poly.Transform(area_transform)
        px_area_units = probe_poly.GetArea()

    # ── 1. Create In-Memory OGR Layer for Polygonization ───────────────────
    mem_driver = ogr.GetDriverByName("Memory")
    mem_ds = mem_driver.CreateDataSource("mem_poly")
    if mem_ds is None:
        raise IOError("GDAL/OGR 'Memory' driver failed to create the in-memory polygonization datasource.")
    mem_layer = mem_ds.CreateLayer("polys", srs=src_srs, geom_type=ogr.wkbPolygon)
    if mem_layer is None:
        raise IOError("Failed to create the in-memory polygonization layer.")

    # Add attribute fields
    field_id = ogr.FieldDefn("DN", ogr.OFTInteger)
    mem_layer.CreateField(field_id)

    # Perform Polygonization
    mask_band = src_band  # Polygonize where src_band != 0
    gdal.Polygonize(src_band, mask_band, mem_layer, 0, [], callback=None)

    # ── 2. Create ESRI Shapefile Output ────────────────────────────────────
    shp_p = Path(output_shp_path)
    shp_p.parent.mkdir(parents=True, exist_ok=True)
    if shp_p.exists():
        # Remove existing shapefile components
        for ext in [".shp", ".shx", ".dbf", ".prj", ".cpg"]:
            comp = shp_p.with_suffix(ext)
            if comp.exists():
                try:
                    comp.unlink()
                except Exception:
                    pass

    shp_driver = ogr.GetDriverByName("ESRI Shapefile")
    shp_ds = shp_driver.CreateDataSource(str(shp_p))
    if shp_ds is None:
        raise IOError(f"Failed to create Shapefile datasource at '{shp_p}' (path may be locked or invalid).")
    shp_layer = shp_ds.CreateLayer(layer_name, srs=src_srs, geom_type=ogr.wkbPolygon)
    if shp_layer is None:
        raise IOError(f"Failed to create Shapefile layer '{layer_name}' at '{shp_p}'.")

    f_id = ogr.FieldDefn("Hotspot_ID", ogr.OFTInteger)
    f_area_px = ogr.FieldDefn("Area_Px", ogr.OFTInteger)
    f_area_sqm = ogr.FieldDefn("Area_sqm", ogr.OFTReal)
    f_area_sqm.SetPrecision(2)
    shp_layer.CreateField(f_id)
    shp_layer.CreateField(f_area_px)
    shp_layer.CreateField(f_area_sqm)

    # ── 3. Prepare WGS84 Coordinate Transformation for KML ─────────────────
    wgs84_srs = osr.SpatialReference()
    wgs84_srs.ImportFromEPSG(4326)
    coord_trans = osr.CoordinateTransformation(src_srs, wgs84_srs)

    kml_p = Path(output_kml_path)
    kml_p.parent.mkdir(parents=True, exist_ok=True)
    if kml_p.exists():
        try:
            kml_p.unlink()
        except Exception:
            pass

    kml_driver = ogr.GetDriverByName("KML")
    kml_ds = kml_driver.CreateDataSource(str(kml_p))
    if kml_ds is None:
        raise IOError(f"Failed to create KML datasource at '{kml_p}' (path may be locked or invalid).")
    kml_layer = kml_ds.CreateLayer(layer_name, srs=wgs84_srs, geom_type=ogr.wkbPolygon)
    if kml_layer is None:
        raise IOError(f"Failed to create KML layer '{layer_name}' at '{kml_p}'.")
    kml_layer.CreateField(f_id)
    kml_layer.CreateField(f_area_sqm)

    # ── 4. Filter Background (DN == 0) and Populate Vector Layers ──────────
    feat_count = 0
    mem_layer.ResetReading()

    for mem_feat in mem_layer:
        dn_val = mem_feat.GetField("DN")
        if dn_val <= 0:
            continue  # Skip 0 / background

        geom = mem_feat.GetGeometryRef()
        if geom is None or geom.IsEmpty():
            continue

        geo_area = geom.GetArea()
        # Area in pixels estimate
        est_px = int(round(geo_area / px_area_units)) if px_area_units > 0 else 1
        if est_px < min_pixel_area:
            continue

        feat_count += 1

        # Write to Shapefile
        shp_feat = ogr.Feature(shp_layer.GetLayerDefn())
        shp_feat.SetGeometry(geom)
        shp_feat.SetField("Hotspot_ID", feat_count)
        shp_feat.SetField("Area_Px", est_px)
        shp_feat.SetField("Area_sqm", float(geo_area))
        shp_layer.CreateFeature(shp_feat)
        shp_feat = None

        # Transform and Write to KML (KML strictly requires WGS84)
        geom_kml = geom.Clone()
        geom_kml.Transform(coord_trans)
        kml_feat = ogr.Feature(kml_layer.GetLayerDefn())
        kml_feat.SetGeometry(geom_kml)
        kml_feat.SetField("Hotspot_ID", feat_count)
        kml_feat.SetField("Area_sqm", float(geo_area))
        kml_layer.CreateFeature(kml_feat)
        kml_feat = None

    # Sync and close
    shp_ds = None
    kml_ds = None
    mem_ds = None
    ds = None

    logger.info(f"Vector polygonization complete: {feat_count} features written to {shp_p.name} and {kml_p.name}")

    return {
        "status": "SUCCESS",
        "feature_count": feat_count,
        "shp_path": str(shp_p),
        "kml_path": str(kml_p),
    }


def export_mask_to_shapefile(
    raster_mask_path: str | Path,
    output_shp_path: str | Path,
    layer_name: str = "Mask",
    min_area_pixels: int = 1,
    value_raster_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Polygonizes a binary mask raster into a single ESRI Shapefile.

    This is the shapefile-only counterpart to ``export_mask_to_shp_and_kml``.
    Anomaly and activity-mask extraction deliberately emit exactly two
    artefacts -- a mask raster and this matching mask vector -- so a run
    produces one unambiguous pair rather than a spread of intermediate score,
    probability and preview products the analyst then has to sort through.

    Geometry is written in the raster's own CRS, so each polygon is exactly
    coincident with the mask pixels it came from.

    Connected components are labelled with 8-connectivity *before*
    polygonizing, and GDAL is told to polygonize with the same connectivity.
    Without that, one diagonally-touching hotspot becomes several polygons under
    GDAL's default 4-connectivity, and per-object statistics would be split
    across fragments of the same physical structure.

    When ``value_raster_path`` is supplied (the thermal raster the mask was
    extracted from, on the same grid), each polygon also carries exact zonal
    temperature statistics computed over its own pixels -- these are attributes
    of the one vector file, not additional output files.

    Args:
        raster_mask_path: Binary/integer mask GeoTIFF; non-zero means "in mask".
        output_shp_path: Destination .shp path.
        layer_name: Layer name written into the shapefile.
        min_area_pixels: Components smaller than this are discarded as noise.
        value_raster_path: Optional co-registered thermal raster for zonal stats.

    Returns:
        Dict with status, shp_path, feature_count, crs and pixel_area_sqm.

    Raises:
        ImportError: If GDAL/OGR is unavailable.
        IOError: If any GDAL datasource or layer cannot be created.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(str(raster_mask_path), "vectorize", "Vectorizing the mask")
    if not HAS_GDAL_OGR:
        raise ImportError(
            "GDAL/OGR is required to export mask vectors but is not available "
            "in this Python environment."
        )

    import numpy as np

    try:
        from scipy import ndimage
        HAS_NDIMAGE = True
    except ImportError:
        HAS_NDIMAGE = False

    src_p = Path(raster_mask_path)
    if not src_p.is_file():
        raise FileNotFoundError("Mask raster not found: {}".format(src_p))

    ds = gdal.Open(str(src_p), gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("GDAL could not open the mask raster '{}'.".format(src_p))

    band = ds.GetRasterBand(1)
    if band is None:
        raise IOError("Mask raster '{}' has no readable band 1.".format(src_p))

    gt = ds.GetGeoTransform()
    proj_wkt = ds.GetProjection()
    width, height = ds.RasterXSize, ds.RasterYSize

    src_srs = osr.SpatialReference()
    if proj_wkt:
        src_srs.ImportFromWkt(proj_wkt)
    else:
        src_srs.ImportFromEPSG(4326)

    px_w = abs(gt[1]) if gt else 1.0
    px_h = abs(gt[5]) if gt else 1.0

    # Area is reported in square metres. For a geographic CRS the native polygon
    # area is in square degrees, which is not an area at all, so geometry is
    # reprojected to the local UTM zone before measuring.
    area_transform = None
    if src_srs.IsGeographic() and gt:
        center_lon = gt[0] + gt[1] * (width / 2.0)
        center_lat = gt[3] + gt[5] * (height / 2.0)
        utm_zone = int((center_lon + 180.0) / 6.0) + 1
        utm_epsg = (32600 if center_lat >= 0 else 32700) + utm_zone
        area_srs = osr.SpatialReference()
        area_srs.ImportFromEPSG(utm_epsg)
        if hasattr(src_srs, "SetAxisMappingStrategy"):
            src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            area_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        area_transform = osr.CoordinateTransformation(src_srs, area_srs)

    mask = band.ReadAsArray()
    if mask is None:
        raise IOError("Could not read pixels from '{}'.".format(src_p))
    mask_bool = mask != 0

    # ── Label connected components (8-connectivity) ─────────────────────────
    if HAS_NDIMAGE:
        labels, n_labels = ndimage.label(mask_bool, structure=np.ones((3, 3), dtype=bool))
    else:
        labels, n_labels = mask_bool.astype(np.int32), int(mask_bool.any())

    if n_labels == 0:
        labels = labels.astype(np.int32)
        sizes = np.zeros(1, dtype=np.int64)
    else:
        sizes = np.bincount(labels.ravel(), minlength=n_labels + 1)

    # Drop components under the minimum size before polygonizing.
    min_px = max(1, int(min_area_pixels))
    if n_labels and min_px > 1:
        small = sizes < min_px
        small[0] = False
        if small.any():
            labels[small[labels]] = 0

    # ── Exact zonal statistics per component ────────────────────────────────
    zonal = {}
    if value_raster_path and HAS_NDIMAGE and n_labels:
        v_ds = gdal.Open(str(value_raster_path), gdal.GA_ReadOnly)
        if v_ds is not None and v_ds.RasterXSize == width and v_ds.RasterYSize == height:
            v_band = v_ds.GetRasterBand(1)
            vals = v_band.ReadAsArray().astype(np.float64)
            v_nd = v_band.GetNoDataValue()
            valid = np.isfinite(vals)
            if v_nd is not None and np.isfinite(v_nd):
                valid &= vals != v_nd
            stat_labels = np.where(valid, labels, 0)
            idx = np.arange(1, n_labels + 1)
            counts = np.bincount(stat_labels.ravel(), minlength=n_labels + 1)[1:]
            present = idx[counts > 0]
            if present.size:
                means = ndimage.mean(vals, stat_labels, present)
                maxs = ndimage.maximum(vals, stat_labels, present)
                mins = ndimage.minimum(vals, stat_labels, present)
                for lab, mn, mx, mi in zip(present, means, maxs, mins):
                    zonal[int(lab)] = (float(mn), float(mx), float(mi))
        v_ds = None

    # ── Polygonize the label raster in memory ───────────────────────────────
    mem_r = gdal.GetDriverByName("MEM").Create("", width, height, 1, gdal.GDT_Int32)
    mem_r.SetGeoTransform(gt)
    mem_r.SetProjection(proj_wkt)
    lab_band = mem_r.GetRasterBand(1)
    lab_band.WriteArray(labels.astype(np.int32))
    lab_band.SetNoDataValue(0)

    ogr_mem_name = "MEM" if ogr.GetDriverByName("MEM") is not None else "Memory"
    mem_ds = ogr.GetDriverByName(ogr_mem_name).CreateDataSource("mask_poly")
    if mem_ds is None:
        raise IOError("GDAL/OGR in-memory driver failed to create a polygonization datasource.")
    mem_layer = mem_ds.CreateLayer("polys", srs=src_srs, geom_type=ogr.wkbPolygon)
    if mem_layer is None:
        raise IOError("Failed to create the in-memory polygonization layer.")
    mem_layer.CreateField(ogr.FieldDefn("DN", ogr.OFTInteger))

    # The label band doubles as its own mask (0 = no polygon).
    gdal.Polygonize(lab_band, lab_band, mem_layer, 0, ["8CONNECTED=8"], callback=None)

    # ── Write the shapefile ─────────────────────────────────────────────────
    shp_p = Path(output_shp_path)
    shp_p.parent.mkdir(parents=True, exist_ok=True)
    for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix"):
        comp = shp_p.with_suffix(ext)
        if comp.exists():
            try:
                comp.unlink()
            except OSError as exc:
                logger.debug("Could not remove existing %s: %s", comp, exc)

    shp_driver = ogr.GetDriverByName("ESRI Shapefile")
    shp_ds = shp_driver.CreateDataSource(str(shp_p))
    if shp_ds is None:
        raise IOError("Failed to create the Shapefile datasource at '{}' (path may be locked).".format(shp_p))
    shp_layer = shp_ds.CreateLayer(layer_name[:60], srs=src_srs, geom_type=ogr.wkbPolygon)
    if shp_layer is None:
        raise IOError("Failed to create the Shapefile layer '{}' at '{}'.".format(layer_name, shp_p))

    def _real(name, prec):
        f = ogr.FieldDefn(name, ogr.OFTReal)
        f.SetWidth(14)
        f.SetPrecision(prec)
        return f

    shp_layer.CreateField(ogr.FieldDefn("Mask_ID", ogr.OFTInteger))
    shp_layer.CreateField(ogr.FieldDefn("Area_Px", ogr.OFTInteger))
    shp_layer.CreateField(_real("Area_sqm", 2))
    if zonal:
        shp_layer.CreateField(_real("T_Mean", 3))
        shp_layer.CreateField(_real("T_Max", 3))
        shp_layer.CreateField(_real("T_Min", 3))

    feat_count = 0
    mem_layer.ResetReading()
    for feat in mem_layer:
        lab = int(feat.GetField("DN") or 0)
        if lab == 0:
            continue
        geom = feat.GetGeometryRef()
        if geom is None or geom.IsEmpty():
            continue

        if area_transform is not None:
            measured = geom.Clone()
            measured.Transform(area_transform)
            area_sqm = abs(measured.GetArea())
        else:
            area_sqm = abs(geom.GetArea())

        feat_count += 1
        out_feat = ogr.Feature(shp_layer.GetLayerDefn())
        out_feat.SetGeometry(geom.Clone())
        out_feat.SetField("Mask_ID", feat_count)
        # Pixel count comes from the label raster itself: exact, independent of
        # any projection distortion in the metric area above.
        out_feat.SetField("Area_Px", int(sizes[lab]) if lab < len(sizes) else 0)
        out_feat.SetField("Area_sqm", float(area_sqm))
        if lab in zonal:
            mn, mx, mi = zonal[lab]
            out_feat.SetField("T_Mean", mn)
            out_feat.SetField("T_Max", mx)
            out_feat.SetField("T_Min", mi)
        shp_layer.CreateFeature(out_feat)
        out_feat = None

    shp_ds = None
    mem_ds = None
    mem_r = None
    ds = None

    px_area_sqm = (px_w * px_h) if area_transform is None else None
    logger.info("Exported %d mask polygons to %s", feat_count, shp_p)
    return {
        "status": "SUCCESS",
        "shp_path": str(shp_p),
        "feature_count": feat_count,
        "crs": src_srs.GetAttrValue("AUTHORITY", 1) or "unknown",
        "pixel_area_sqm": round(px_area_sqm, 4) if px_area_sqm else None,
        "has_zonal_stats": bool(zonal),
    }


def rasterize_vector_to_mask(
    vector_path: str | Path,
    reference_raster_path: str | Path,
    output_raster_path: str | Path,
    burn_value: int = 255,
) -> Dict[str, Any]:
    """Burns a mask vector back into a raster aligned to a reference grid.

    This is the return leg of mask editing. After an analyst adds, reshapes or
    deletes polygons in the vector layer, the raster mask would otherwise still
    describe the original extraction -- the two artefacts would disagree, and
    any downstream area or pixel-count statistic would be computed from stale
    data. Re-burning the edited geometry onto the reference grid keeps the pair
    consistent, so "edit once, both stay in sync" holds in practice.

    The output grid (size, transform, CRS) is copied from the reference raster,
    guaranteeing the regenerated mask stays pixel-coincident with the scene it
    was extracted from.

    Args:
        vector_path: Edited polygon vector (any OGR-readable format).
        reference_raster_path: Raster defining the output grid.
        output_raster_path: Destination mask GeoTIFF.
        burn_value: Value written inside polygons; 0 is left as background.

    Returns:
        Dict with status, output_path and burned_pixels.
    """
    if not HAS_GDAL_OGR:
        raise ImportError(
            "GDAL/OGR is required to synchronise the mask raster but is not "
            "available in this Python environment."
        )

    ref_p = Path(reference_raster_path)
    vec_p = Path(vector_path)
    out_p = Path(output_raster_path)

    if not ref_p.is_file():
        raise FileNotFoundError(f"Reference raster not found: {ref_p}")
    if not vec_p.exists():
        raise FileNotFoundError(f"Vector layer not found: {vec_p}")

    ref_ds = gdal.Open(str(ref_p), gdal.GA_ReadOnly)
    if ref_ds is None:
        raise IOError(f"GDAL could not open the reference raster '{ref_p}'.")

    vec_ds = ogr.Open(str(vec_p), 0)
    if vec_ds is None:
        raise IOError(f"OGR could not open the vector layer '{vec_p}'.")
    layer = vec_ds.GetLayer(0)
    if layer is None:
        raise IOError(f"Vector source '{vec_p}' contains no readable layer.")

    out_p.parent.mkdir(parents=True, exist_ok=True)

    driver = gdal.GetDriverByName("GTiff")
    out_ds = driver.Create(
        str(out_p), ref_ds.RasterXSize, ref_ds.RasterYSize, 1, gdal.GDT_Byte,
        options=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"],
    )
    if out_ds is None:
        raise IOError(f"Failed to create the output mask raster '{out_p}' (path may be locked).")

    out_ds.SetGeoTransform(ref_ds.GetGeoTransform())
    out_ds.SetProjection(ref_ds.GetProjection())
    band = out_ds.GetRasterBand(1)
    band.SetNoDataValue(0)
    band.Fill(0)

    err = gdal.RasterizeLayer(out_ds, [1], layer, burn_values=[int(burn_value)])
    if err != 0:
        out_ds = None
        raise IOError(f"GDAL rasterization of '{vec_p}' failed with error code {err}.")

    band.FlushCache()
    arr = band.ReadAsArray()
    burned = int((arr != 0).sum()) if arr is not None else 0
    n_feats = layer.GetFeatureCount() if layer else 0

    out_ds = None
    vec_ds = None
    ref_ds = None

    logger.info("Rasterized %s onto %s: %d mask pixels", vec_p.name, ref_p.name, burned)
    return {
        "status": "SUCCESS",
        "output_path": str(out_p),
        "burned_pixels": burned,
        "feature_count": n_feats,
    }
