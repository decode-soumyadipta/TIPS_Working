"""
TIPS In-Place Geographic Reprojection Engine
============================================

Reprojects rasters of any GDAL-readable format to geographic decimal degrees
(EPSG:4326 by default) and replaces the source file in place, so the reprojected
raster keeps its original path and no second copy accumulates on disk.

Built directly on GDAL rather than rasterio: GDAL ships inside every QGIS
installation, so this runs natively in the QGIS Python interpreter with no
subprocess hand-off, and ``gdal.Warp`` is the reference warping implementation
that every other raster library ultimately wraps.

Accuracy notes
--------------
* The output grid comes from ``GDALSuggestedWarpOutput2`` (what ``gdal.Warp``
  uses when no resolution is forced), which derives the pixel size from the
  source's true ground resolution along the scene diagonal. A scene therefore
  neither silently loses nor gains resolution moving from a projected to a
  geographic CRS.
* Resampling defaults to bilinear for continuous data (temperature, radiance)
  and nearest for integer rasters, because interpolating class codes fabricates
  categories that never existed.
* NoData is carried through explicitly so the reprojection padding does not
  turn into a ring of spurious zero-valued pixels around the scene.

The replacement is transactional: output is written to a temporary file beside
the original and only swapped in after it has been written and verified, so a
failure part-way through leaves the original intact.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    from osgeo import gdal, osr
    gdal.UseExceptions()
    HAS_GDAL = True
except ImportError:  # pragma: no cover - surfaced to the user by the caller
    HAS_GDAL = False


_INTEGER_TYPES = {
    "Byte", "Int8", "UInt16", "Int16", "UInt32", "Int32", "UInt64", "Int64",
}

_RESAMPLING = {
    "nearest": "near",
    "bilinear": "bilinear",
    "cubic": "cubic",
    "cubic_spline": "cubicspline",
    "lanczos": "lanczos",
    "average": "average",
}


def _safe_unlink(path: Path) -> None:
    """Deletes a file if present. ``Path.unlink(missing_ok=True)`` needs
    Python 3.8, and QGIS 3.16 ships Python 3.7."""
    try:
        if path.exists():
            path.unlink()
    except OSError as exc:
        logger.debug("Could not remove %s: %s", path, exc)


def _pick_resampling(gdal_type_name: str, requested: str) -> str:
    if requested == "auto":
        return "near" if gdal_type_name in _INTEGER_TYPES else "bilinear"
    return _RESAMPLING.get(requested, "bilinear")


def _same_crs(wkt_a: str, epsg_b: int) -> bool:
    if not wkt_a:
        return False
    a = osr.SpatialReference()
    a.ImportFromWkt(wkt_a)
    b = osr.SpatialReference()
    b.ImportFromEPSG(int(epsg_b))
    # Traditional GIS axis order on both, so a lat/lon vs lon/lat declaration
    # difference is not mistaken for a genuinely different CRS.
    for srs in (a, b):
        if hasattr(srs, "SetAxisMappingStrategy"):
            srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return bool(a.IsSame(b))


def reproject_raster_to_degrees(
    input_path,
    target_epsg: int = 4326,
    resampling: str = "auto",
    in_place: bool = True,
    output_path=None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, Any]:
    """Reprojects a raster to a geographic CRS, replacing it in place by default.

    Args:
        input_path: Raster to reproject. Any GDAL-readable format.
        target_epsg: Destination EPSG code (4326 = WGS 84 decimal degrees).
        resampling: ``auto``/``nearest``/``bilinear``/``cubic``/``cubic_spline``/
            ``lanczos``/``average``.
        in_place: Overwrite the source file. When False, ``output_path`` is used.
        output_path: Destination when ``in_place`` is False.
        progress_callback: Optional ``(percent, message)`` reporter.

    Returns:
        Result dictionary with ``status`` of ``SUCCESS``, ``SKIPPED`` or ``FAILED``.

    Raises:
        RuntimeError: If GDAL is unavailable.
        ValueError: If the source raster has no CRS to reproject from.
    """
    if not HAS_GDAL:
        raise RuntimeError("GDAL is not available in this Python environment; reprojection cannot run.")

    def _emit(pct: float, msg: str) -> None:
        if progress_callback:
            progress_callback(float(pct), str(msg))

    src_path = Path(input_path)
    if not src_path.is_file():
        return {"status": "FAILED", "path": str(src_path), "reason": "File not found: {}".format(src_path)}

    _emit(5.0, "Inspecting {}...".format(src_path.name))

    src_ds = gdal.Open(str(src_path), gdal.GA_ReadOnly)
    if src_ds is None:
        return {"status": "FAILED", "path": str(src_path), "reason": "GDAL could not open the file."}

    src_wkt = src_ds.GetProjection()
    if not src_wkt:
        src_ds = None
        raise ValueError(
            "'{}' has no coordinate reference system. Assign a CRS before "
            "reprojecting; guessing one would silently mis-georeference the "
            "output.".format(src_path.name)
        )

    src_srs = osr.SpatialReference()
    src_srs.ImportFromWkt(src_wkt)
    src_crs_label = "EPSG:{}".format(src_srs.GetAuthorityCode(None)) if src_srs.GetAuthorityCode(None) else "custom CRS"

    if _same_crs(src_wkt, target_epsg):
        src_ds = None
        _emit(100.0, "{} is already in EPSG:{}.".format(src_path.name, target_epsg))
        return {
            "status": "SKIPPED",
            "path": str(src_path),
            "reason": "Already in EPSG:{}".format(target_epsg),
            "src_crs": src_crs_label,
            "dst_crs": "EPSG:{}".format(target_epsg),
        }

    calibration = [(b.GetScale(), b.GetOffset(), b.GetUnitType()) for b in
                   (src_ds.GetRasterBand(i+1) for i in range(src_ds.RasterCount))]
    band1 = src_ds.GetRasterBand(1)
    type_name = gdal.GetDataTypeName(band1.DataType)
    resample_alg = _pick_resampling(type_name, resampling)
    nodata = band1.GetNoDataValue()
    is_float = type_name.startswith("Float")
    src_ds = None

    tmp_dir = src_path.parent if os.access(str(src_path.parent), os.W_OK) else Path(tempfile.gettempdir())
    fd, tmp_name = tempfile.mkstemp(suffix=".tif", prefix=".{}_reproj_".format(src_path.stem), dir=str(tmp_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    # gdal.Warp refuses to overwrite a pre-existing (empty) target by default.
    _safe_unlink(tmp_path)

    def _gdal_progress(complete, _msg, _data):
        _emit(15.0 + 75.0 * float(complete), "Warping to EPSG:{} ({})...".format(target_epsg, resample_alg))
        return 1

    warp_kwargs = dict(
        format="GTiff",
        dstSRS="EPSG:{}".format(int(target_epsg)),
        resampleAlg=resample_alg,
        multithread=True,
        warpOptions=["NUM_THREADS=ALL_CPUS"],
        creationOptions=[
            "COMPRESS=DEFLATE",
            "PREDICTOR={}".format(3 if is_float else 2),
            "TILED=YES",
            "BLOCKXSIZE=256",
            "BLOCKYSIZE=256",
            "BIGTIFF=IF_SAFER",
        ],
        callback=_gdal_progress,
    )
    if nodata is not None:
        warp_kwargs["srcNodata"] = nodata
        warp_kwargs["dstNodata"] = nodata

    elif is_float:
        warp_kwargs["dstNodata"] = float("nan")

    _emit(15.0, "Warping {} -> EPSG:{}...".format(src_crs_label, target_epsg))
    try:
        out_ds = gdal.Warp(str(tmp_path), str(src_path), **warp_kwargs)
        if out_ds is None:
            raise RuntimeError("gdal.Warp returned no dataset.")
        # GDAL 3.1 Warp may discard calibration even when it preserves packed DNs.
        for i, (scale, offset, unit) in enumerate(calibration, 1):
            dest_band = out_ds.GetRasterBand(i)
            if scale is not None:
                dest_band.SetScale(scale)
            if offset is not None:
                dest_band.SetOffset(offset)
            if unit:
                dest_band.SetUnitType(unit)
        out_ds.FlushCache()
        out_ds = None
    except Exception:
        _safe_unlink(tmp_path)
        raise

    # Verify before letting the result replace anything.
    _emit(92.0, "Verifying reprojected output...")
    chk = gdal.Open(str(tmp_path), gdal.GA_ReadOnly)
    try:
        if chk is None or chk.RasterXSize == 0 or chk.RasterYSize == 0:
            raise ValueError("Reprojected output failed validation.")
        if not _same_crs(chk.GetProjection(), target_epsg):
            raise ValueError("Reprojected output does not carry EPSG:{}.".format(target_epsg))
        gt = chk.GetGeoTransform()
        width, height = chk.RasterXSize, chk.RasterYSize
        bounds = [gt[0], gt[3] + gt[5] * height, gt[0] + gt[1] * width, gt[3]]
        pixel_size = [abs(gt[1]), abs(gt[5])]
    except Exception:
        chk = None
        _safe_unlink(tmp_path)
        raise
    finally:
        chk = None

    if in_place:
        _emit(96.0, "Replacing {} in place...".format(src_path.name))
        try:
            os.replace(str(tmp_path), str(src_path))
        except OSError as exc:
            # Windows holds a lock while any GDAL dataset still has the file
            # open; the caller must remove the QGIS layer first.
            _safe_unlink(tmp_path)
            raise OSError(
                "Could not replace '{}' in place: {}. Remove the layer from the "
                "project and try again.".format(src_path.name, exc)
            )
        final_path = src_path
        # A stale statistics/overview sidecar would describe the old grid.
        for sidecar in (
            Path(str(src_path) + ".aux.xml"),
            src_path.with_suffix(".aux.xml"),
            Path(str(src_path) + ".ovr"),
        ):
            _safe_unlink(sidecar)
    else:
        final_path = Path(output_path) if output_path else src_path.with_name(
            "{}_epsg{}.tif".format(src_path.stem, target_epsg)
        )
        final_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_path), str(final_path))

    _emit(100.0, "Reprojected to EPSG:{}: {}".format(target_epsg, final_path.name))
    return {
        "status": "SUCCESS",
        "path": str(final_path),
        "original_path": str(src_path),
        "src_crs": src_crs_label,
        "dst_crs": "EPSG:{}".format(target_epsg),
        "width": width,
        "height": height,
        "pixel_size_deg": [round(pixel_size[0], 10), round(pixel_size[1], 10)],
        "bounds": [float(b) for b in bounds],
        "resampling": resample_alg,
        "in_place": bool(in_place),
    }


def reproject_batch(
    input_paths: List[str],
    target_epsg: int = 4326,
    resampling: str = "auto",
    in_place: bool = True,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Reprojects several rasters, continuing past individual failures.

    One unreadable or locked file should not abort a 40-scene batch, so each
    result is recorded independently and reported back to the caller.
    """
    results: List[Dict[str, Any]] = []
    total = max(1, len(input_paths))

    for idx, path in enumerate(input_paths):
        if is_cancelled and is_cancelled():
            results.append({"status": "CANCELLED", "path": path})
            break

        base = 100.0 * idx / total
        span = 100.0 / total

        def _sub(pct, msg, _b=base, _s=span):
            if progress_callback:
                progress_callback(_b + (pct / 100.0) * _s, msg)

        try:
            results.append(
                reproject_raster_to_degrees(
                    path, target_epsg=target_epsg, resampling=resampling,
                    in_place=in_place, progress_callback=_sub,
                )
            )
        except Exception as exc:
            logger.warning("Reprojection failed for %s: %s", path, exc)
            results.append({"status": "FAILED", "path": path, "reason": str(exc)})

    n_ok = sum(1 for r in results if r.get("status") == "SUCCESS")
    n_skip = sum(1 for r in results if r.get("status") == "SKIPPED")
    n_fail = sum(1 for r in results if r.get("status") == "FAILED")

    if progress_callback:
        progress_callback(
            100.0,
            "Reprojection finished: {} converted, {} already geographic, {} failed.".format(n_ok, n_skip, n_fail),
        )

    return {
        "status": "SUCCESS" if n_fail == 0 else ("PARTIAL" if (n_ok or n_skip) else "FAILED"),
        "n_converted": n_ok,
        "n_skipped": n_skip,
        "n_failed": n_fail,
        "results": results,
    }
