"""
TIPS Mid-Wave Emissivity (CAMEL)
================================

Surface emissivity at 4.3 micrometres, read from a local CAMEL library.

Why this and not ASTER GED
--------------------------
ASTER GED reports emissivity for ASTER bands 10-14, which sit between 8 and 12
micrometres. A mid-wave instrument observes near 4.3 micrometres, where many
surfaces -- bare soil and sand especially -- are markedly less emissive. Using a
long-wave figure in a mid-wave inversion is a real error, not a rounding one:
at 300 K, mistaking an emissivity of 0.93 for 0.97 moves the retrieved surface
temperature by roughly a degree. CAMEL (the Combined ASTER and MODIS Emissivity
over Land climatology, product ``CAM5K30EM``) gives emissivity at ten hinge
wavelengths, one of which is 4.3 micrometres, so it is the right source here.

Expected layout (nothing is ever downloaded at run time)::

    data/emissivity/camel/
        CAM5K30EM_emis_2023_07_V003.nc
        CAM5K30EM_emis_2023_08_V003.nc
        ...

Any NetCDF or HDF5 file whose name carries the two-digit month is accepted, and
the year is preferred but not required: CAMEL is a climatology, so the same
month from a neighbouring year is a far better estimate than no emissivity at
all. When that substitution happens it is reported, never hidden.

See ``docs/EMISSIVITY_SETUP.md`` for the one-time download.

This module uses only GDAL and numpy, so it runs inside QGIS's own Python with
nothing installed.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

import numpy as np

try:
    from osgeo import gdal, osr
    gdal.UseExceptions()
except ImportError:  # pragma: no cover - GDAL is always present inside QGIS
    gdal = osr = None


#: Folder searched for CAMEL files. Overridable per installation.
DEFAULT_LIBRARY = os.environ.get(
    "TIPS_CAMEL", os.path.join("data", "emissivity", "camel"))

#: CAMEL's ten hinge wavelengths, in micrometres, in file band order.
HINGE_UM = (3.6, 4.3, 5.0, 5.8, 7.6, 8.3, 9.3, 10.8, 12.1, 14.3)

#: The wavelength this instrument observes.
TARGET_UM = 4.3

#: Names the emissivity variable goes by across CAMEL distributions.
_VARIABLES = ("camel_emis", "emis", "emissivity", "Emissivity", "aster_emis")

_EXTENSIONS = (".nc", ".nc4", ".h5", ".hdf", ".hdf5", ".tif", ".tiff")


# ─────────────────────────────────────────────────────────────────────────────
# Library discovery
# ─────────────────────────────────────────────────────────────────────────────

def hinge_index(target_um: float = TARGET_UM) -> int:
    """1-based band number of the hinge nearest a wavelength.

    For 4.3 micrometres this is band 2.
    """
    diffs = [abs(w - float(target_um)) for w in HINGE_UM]
    return int(np.argmin(diffs)) + 1


def available(library: str = None) -> List[str]:
    """CAMEL files present in the library, sorted."""
    lib = library or DEFAULT_LIBRARY
    if not os.path.isdir(lib):
        return []
    return sorted(f for f in os.listdir(lib) if f.lower().endswith(_EXTENSIONS))


def find_month(year: int, month: int, library: str = None) -> Optional[str]:
    """The file covering a month: this year's if present, else any year's."""
    lib = library or DEFAULT_LIBRARY
    if not os.path.isdir(lib):
        return None
    mm = "{:02d}".format(int(month))
    exact, same_month = [], []
    for f in available(lib):
        if not re.search(r"(?<!\d)" + mm + r"(?!\d)", f):
            continue
        same_month.append(f)
        if str(int(year)) in f:
            exact.append(f)
    pick = sorted(exact)[0] if exact else (sorted(same_month)[0] if same_month else None)
    return os.path.join(lib, pick) if pick else None


def library_status(library: str = None) -> Dict[str, Any]:
    """What the panel needs to tell the analyst about the local library."""
    lib = library or DEFAULT_LIBRARY
    files = available(lib)
    months = sorted({m for f in files for m in re.findall(r"(?<!\d)(0[1-9]|1[0-2])(?!\d)", f)})
    return {
        "library": lib,
        "exists": os.path.isdir(lib),
        "files": len(files),
        "months": months,
        "ready": bool(files),
        "hinge_band": hinge_index(),
        "hinge_um": HINGE_UM[hinge_index() - 1],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Reading
# ─────────────────────────────────────────────────────────────────────────────

def _emissivity_subdataset(path: str) -> Optional[str]:
    """The subdataset holding emissivity inside a NetCDF/HDF5 file.

    A scientific container holds many variables; opening the file itself yields
    no raster bands. The subdataset list is searched by name rather than taken
    by position, because the ordering differs between distributions.
    """
    try:
        ds = gdal.Open(path)
    except Exception:
        return None
    if ds is None:
        return None
    subs = ds.GetSubDatasets() or []
    ds = None
    if not subs:
        return None
    for name, _desc in subs:
        tail = name.split(":")[-1].strip('"').lstrip("/").lower()
        if tail in [v.lower() for v in _VARIABLES]:
            return name
    for name, desc in subs:
        if "emis" in (name + " " + desc).lower():
            return name
    return None


def _open(path: str):
    """An open GDAL dataset positioned on the emissivity variable."""
    if gdal is None:
        raise ImportError("GDAL is required to read the CAMEL library.")
    sub = _emissivity_subdataset(path)
    candidates = [sub] if sub else []
    if path.lower().endswith((".nc", ".nc4", ".h5", ".hdf", ".hdf5")):
        for var in _VARIABLES:
            candidates.append('NETCDF:"{}":{}'.format(path, var))
            candidates.append('HDF5:"{}"://{}'.format(path, var))
    candidates.append(path)
    last = None
    for cand in candidates:
        if not cand:
            continue
        try:
            ds = gdal.Open(cand)
        except Exception as exc:
            last = exc
            continue
        if ds is not None and ds.RasterCount >= 1:
            return ds
    raise IOError(
        "Could not read emissivity from '{}'{}.".format(
            os.path.basename(path), ": {}".format(last) if last else ""))


def _global_geotransform(width: int, height: int):
    """Geotransform for a whole-Earth grid of this size.

    CAMEL is global on a regular latitude/longitude grid. Some distributions
    omit the geotransform, in which case it follows from the raster size, and
    assuming it is safer than refusing a file that is in fact well defined.
    """
    return (-180.0, 360.0 / float(width), 0.0, 90.0, 0.0, -180.0 / float(height))


def read_emissivity(path: str, band: int = None, target_um: float = TARGET_UM):
    """Emissivity array and geotransform for one CAMEL file.

    Returns ``(array, geotransform, band_used)`` with emissivity as a fraction
    and anything outside a physically sensible range set to NaN.
    """
    ds = _open(path)
    try:
        want = int(band or hinge_index(target_um))
        used = want if ds.RasterCount >= want else 1
        rb = ds.GetRasterBand(used)
        arr = rb.ReadAsArray().astype(np.float64)
        nodata = rb.GetNoDataValue()
        gt = ds.GetGeoTransform()
        width, height = ds.RasterXSize, ds.RasterYSize
        wkt = ds.GetProjection()
    finally:
        ds = None

    if not gt or gt == (0.0, 1.0, 0.0, 0.0, 0.0, 1.0):
        gt = _global_geotransform(width, height)
    if nodata is not None:
        arr = np.where(arr == nodata, np.nan, arr)
    # Some distributions store emissivity as a scaled integer.
    finite = arr[np.isfinite(arr)]
    if finite.size and np.nanmedian(finite) > 1.5:
        arr = arr * 0.001
    arr = np.where(np.isfinite(arr) & (arr > 0.5) & (arr <= 1.0), arr, np.nan)
    return arr, gt, used, wkt


# ─────────────────────────────────────────────────────────────────────────────
# Placing it on a scene
# ─────────────────────────────────────────────────────────────────────────────

def build_emissivity(ri, year: int, month: int, library: str = None,
                     target_um: float = TARGET_UM, resampling: str = "bilinear",
                     progress_callback=None) -> Dict[str, Any]:
    """Mid-wave emissivity on a scene's own grid.

    Args:
        ri: raster information for the scene (``rio.RasterInfo``): its bounds,
            size and projection define the output grid exactly, so the result
            can be used pixel-for-pixel with the image.
        year, month: acquisition date, used to choose the monthly file.

    Returns:
        ``{"array", "coverage", "label", "file", "substituted", "band"}``.
        ``coverage`` is the fraction of the scene that received a value; a
        partly covered scene is reported rather than quietly filled.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    lib = library or DEFAULT_LIBRARY
    if not os.path.isdir(lib):
        raise ValueError(
            "No CAMEL library at '{}'. Download the monthly files once (see "
            "docs/EMISSIVITY_SETUP.md) and point the panel at that folder.".format(lib))

    path = find_month(year, month, lib)
    if not path:
        raise ValueError(
            "No CAMEL file for month {:02d} in '{}'. Present: {}.".format(
                int(month), lib, ", ".join(available(lib)) or "none"))
    substituted = str(int(year)) not in os.path.basename(path)
    _emit(10, "Reading {}.".format(os.path.basename(path)))

    arr, gt, band, wkt = read_emissivity(path, target_um=target_um)

    _emit(55, "Placing emissivity on the scene grid...")
    tag = "{}_{}".format(os.getpid(), id(ri))
    src_path = "/vsimem/camel_src_{}.tif".format(tag)
    warp_path = "/vsimem/camel_warp_{}.tif".format(tag)
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(src_path, arr.shape[1], arr.shape[0], 1, gdal.GDT_Float32)
    ds.SetGeoTransform(gt)
    if not wkt:
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4326)
        wkt = srs.ExportToWkt()
    ds.SetProjection(wkt)
    rb = ds.GetRasterBand(1)
    rb.WriteArray(arr.astype(np.float32))
    rb.SetNoDataValue(float("nan"))
    rb.FlushCache()
    ds = None

    try:
        x0, y0, x1, y1 = ri.bounds
        warped = gdal.Warp(
            warp_path, src_path,
            options=gdal.WarpOptions(
                format="GTiff", outputBounds=(x0, y0, x1, y1),
                width=ri.width, height=ri.height, dstSRS=ri.wkt,
                resampleAlg=resampling, srcNodata=float("nan"),
                dstNodata=float("nan"), outputType=gdal.GDT_Float32))
        if warped is None:
            raise IOError("The emissivity grid could not be placed on the scene.")
        out = warped.GetRasterBand(1).ReadAsArray().astype(np.float64)
        warped = None
    finally:
        for tmp in (src_path, warp_path):
            try:
                gdal.Unlink(tmp)
            except Exception:
                pass

    out = np.where(np.isfinite(out) & (out > 0.5) & (out <= 1.0), out, np.nan)
    coverage = float(np.isfinite(out).mean())
    label = "CAMEL {:.1f} um hinge (band {}) from {}".format(
        HINGE_UM[band - 1] if band <= len(HINGE_UM) else target_um,
        band, os.path.basename(path))
    if substituted:
        label += ", a different year's month {:02d} used as a climatology".format(int(month))
    _emit(100, "Emissivity ready ({:.0%} of the scene covered).".format(coverage))
    return {"array": out, "coverage": coverage, "label": label, "file": path,
            "substituted": substituted, "band": band, "library": lib}
