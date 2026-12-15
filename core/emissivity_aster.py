"""
TIPS ASTER GED Emissivity
=========================

Builds an emissivity layer for a scene from a local ASTER GED (AG100 v003)
tile library. Nothing here touches the network: the tiles are downloaded once,
elsewhere, and this reads them from disk.

Tile library layout
-------------------
::

    <library>/
        AG100.v003.N32E054.h5      (or .tif)
        AG100.v003.S26W051.h5
        ...

Each tile covers one degree of latitude by one of longitude on a 1000 x 1000
grid, so a pixel is 0.001 degrees, about 100 m. The tile's position is carried
in its name, which is what this module uses to place it: the name is the one
piece of georeferencing that is always present and unambiguous, whatever the
file format.

A caution that matters more than the code
------------------------------------------
ASTER GED reports emissivity for ASTER bands 10 to 14, which lie between about
8 and 12 micrometres -- the *long-wave* infrared. A mid-wave instrument observes
near 4 micrometres, and the emissivity of the same material is not the same in
the two regions; for many natural surfaces it differs by several hundredths,
which is several kelvin of retrieved temperature. The processing guide says so
explicitly.

So this module is honest about what it provides: a long-wave measurement, used
as a stand-in. Every layer it produces is labelled with the band it came from,
and the label travels into the output raster's description. Where a mid-wave
emissivity source exists, prefer it.
"""

from __future__ import annotations

import glob
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio

from osgeo import gdal, osr

gdal.UseExceptions()


#: Default library location. Overridden by the TIPS_ASTER_GED environment
#: variable or by an explicit argument.
DEFAULT_LIBRARY = os.environ.get("TIPS_ASTER_GED", os.path.join("data", "emissivity", "aster_ged"))

#: Tiles are one degree square on a 1000 x 1000 grid.
TILE_DEGREES = 1.0
TILE_PIXELS = 1000

#: AG100 stores emissivity as a scaled integer with an explicit fill value.
EMISSIVITY_SCALE = 0.001
FILL_VALUE = -9999

#: ASTER thermal bands, with the wavelength each is centred on.
ASTER_BANDS = {
    10: 8.30, 11: 8.65, 12: 9.10, 13: 10.60, 14: 11.30,
}

#: Selectable products. "mean_13_14" is the usual choice for land surface
#: temperature work because those two bands sit in the atmospheric window.
BAND_CHOICES = [
    ("Mean of bands 13 and 14 (10.6 and 11.3 um)", "mean_13_14"),
    ("Mean of all five bands (8.3 to 11.3 um)", "mean_all"),
    ("Band 10 (8.3 um)", "10"),
    ("Band 11 (8.65 um)", "11"),
    ("Band 12 (9.1 um)", "12"),
    ("Band 13 (10.6 um)", "13"),
    ("Band 14 (11.3 um)", "14"),
]

_TILE_RE = re.compile(r"(?P<ns>[NS])(?P<lat>\d{2})(?P<ew>[EW])(?P<lon>\d{3})", re.IGNORECASE)


# ─────────────────────────────────────────────────────────────────────────────
# Tile naming and coverage
# ─────────────────────────────────────────────────────────────────────────────

def tile_name(lat: int, lon: int) -> str:
    """Tile identifier for the degree square whose south-west corner is given."""
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return "{}{:02d}{}{:03d}".format(ns, abs(int(lat)), ew, abs(int(lon)))


def parse_tile_name(name: str) -> Optional[Tuple[int, int]]:
    """South-west corner of a tile, from its file name. None if not a tile."""
    m = _TILE_RE.search(os.path.basename(str(name)))
    if not m:
        return None
    lat = int(m.group("lat")) * (1 if m.group("ns").upper() == "N" else -1)
    lon = int(m.group("lon")) * (1 if m.group("ew").upper() == "E" else -1)
    return lat, lon


def tile_geotransform(lat: int, lon: int) -> Tuple[float, ...]:
    """Geotransform of a tile, derived from its south-west corner.

    The corner is exact by definition of the tile grid, so this is preferable
    to trusting whatever georeferencing a particular file format carries.
    """
    step = TILE_DEGREES / float(TILE_PIXELS)
    return (float(lon), step, 0.0, float(lat) + TILE_DEGREES, 0.0, -step)


def required_tiles(ri: "rio.RasterInfo") -> List[Tuple[int, int]]:
    """Every degree square the raster's footprint touches, in geographic terms."""
    x0, y0, x1, y1 = ri.bounds
    if ri.wkt:
        src = osr.SpatialReference()
        src.ImportFromWkt(ri.wkt)
        dst = osr.SpatialReference()
        dst.ImportFromEPSG(4326)
        if hasattr(src, "SetAxisMappingStrategy"):
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if not src.IsSame(dst):
            ct = osr.CoordinateTransformation(src, dst)
            n = 16
            e = np.linspace(0.0, 1.0, n)
            xs = np.concatenate([x0 + (x1 - x0) * e, x0 + (x1 - x0) * e,
                                 np.full(n, x0), np.full(n, x1)])
            ys = np.concatenate([np.full(n, y0), np.full(n, y1),
                                 y0 + (y1 - y0) * e, y0 + (y1 - y0) * e])
            pts = ct.TransformPoints(list(zip(xs.tolist(), ys.tolist())))
            lons = [p[0] for p in pts if math.isfinite(p[0])]
            lats = [p[1] for p in pts if math.isfinite(p[1])]
            if not lons or not lats:
                raise ValueError("The scene footprint could not be expressed in degrees.")
            x0, x1 = min(lons), max(lons)
            y0, y1 = min(lats), max(lats)

    out = []
    for lat in range(int(math.floor(y0)), int(math.floor(y1)) + 1):
        for lon in range(int(math.floor(x0)), int(math.floor(x1)) + 1):
            out.append((lat, lon))
    return out


def find_tile_file(library: str, lat: int, lon: int) -> Optional[str]:
    """The file for one tile, whatever supported extension it uses."""
    name = tile_name(lat, lon)
    for pattern in ("*{}*.h5", "*{}*.hdf", "*{}*.tif", "*{}*.tiff"):
        hits = sorted(glob.glob(os.path.join(library, pattern.format(name))))
        if hits:
            return hits[0]
    return None


def library_status(library: str = None) -> Dict[str, Any]:
    """What the tile library contains, for the panel to report."""
    lib = library or DEFAULT_LIBRARY
    if not os.path.isdir(lib):
        return {"path": lib, "exists": False, "tiles": 0, "names": []}
    names = []
    for f in sorted(os.listdir(lib)):
        parsed = parse_tile_name(f)
        if parsed and f.lower().endswith((".h5", ".hdf", ".tif", ".tiff")):
            names.append(tile_name(*parsed))
    return {"path": lib, "exists": True, "tiles": len(set(names)),
            "names": sorted(set(names))}


# ─────────────────────────────────────────────────────────────────────────────
# Reading a tile
# ─────────────────────────────────────────────────────────────────────────────

def _emissivity_subdataset(path: str) -> Optional[str]:
    """The mean-emissivity subdataset inside an ASTER GED HDF5 file."""
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        return None
    subs = ds.GetSubDatasets() or []
    ds = None
    for name, _desc in subs:
        low = name.lower()
        if "emissivity" in low and ("mean" in low or low.endswith("/mean")):
            return name
    for name, _desc in subs:
        if "emissivity" in name.lower():
            return name
    return None


def read_tile(path: str, product: str = "mean_13_14") -> Tuple[np.ndarray, Tuple[float, ...]]:
    """Emissivity for one tile as a float array, with its geotransform.

    Handles the packed HDF5 distribution and a plain GeoTIFF export alike:
    the scale factor and fill value are applied in both cases, because an
    exported tile normally keeps the same packing.
    """
    corner = parse_tile_name(path)
    if corner is None:
        raise ValueError(
            "'{}' is not an ASTER GED tile name; expected something like "
            "AG100.v003.N32E054.h5".format(os.path.basename(path)))
    gt = tile_geotransform(*corner)

    target = path
    if path.lower().endswith((".h5", ".hdf")):
        sub = _emissivity_subdataset(path)
        if sub is None:
            raise ValueError(
                "No emissivity dataset inside '{}'. This GDAL build may lack HDF5 "
                "support, or the file is not an AG100 product.".format(os.path.basename(path)))
        target = sub

    ds = gdal.Open(target, gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("Could not open '{}'.".format(target))
    count = ds.RasterCount
    arrays = {}
    band_order = sorted(ASTER_BANDS)          # 10, 11, 12, 13, 14
    for idx in range(1, count + 1):
        arr = ds.GetRasterBand(idx).ReadAsArray().astype(np.float64)
        label = band_order[idx - 1] if idx - 1 < len(band_order) else idx
        arrays[label] = arr
    ds = None
    if not arrays:
        raise ValueError("'{}' contains no readable bands.".format(os.path.basename(path)))

    def _scaled(a):
        a = np.where(a == FILL_VALUE, np.nan, a)
        # A tile already stored as physical emissivity is left alone; a packed
        # one is scaled. Values above 1.5 can only be the packed form.
        finite = a[np.isfinite(a)]
        if finite.size and np.nanmedian(finite) > 1.5:
            a = a * EMISSIVITY_SCALE
        return a

    if product == "mean_all":
        stack = np.stack([_scaled(arrays[b]) for b in sorted(arrays)], axis=0)
        eps = np.nanmean(stack, axis=0)
    elif product == "mean_13_14":
        keys = [b for b in (13, 14) if b in arrays] or sorted(arrays)[-2:]
        stack = np.stack([_scaled(arrays[b]) for b in keys], axis=0)
        eps = np.nanmean(stack, axis=0)
    else:
        try:
            want = int(product)
        except (TypeError, ValueError):
            raise ValueError("Unknown emissivity product '{}'.".format(product))
        if want not in arrays:
            raise ValueError(
                "Band {} is not present in '{}' (it has {}).".format(
                    want, os.path.basename(path), sorted(arrays)))
        eps = _scaled(arrays[want])

    return eps, gt


# ─────────────────────────────────────────────────────────────────────────────
# Building a layer for a scene
# ─────────────────────────────────────────────────────────────────────────────

def build_emissivity(ri: "rio.RasterInfo", library: str = None,
                     product: str = "mean_13_14",
                     resampling: str = "bilinear",
                     progress_callback=None) -> Dict[str, Any]:
    """Emissivity on the reference grid, mosaicked from the local tile library.

    Returns:
        ``{"array", "tiles_used", "tiles_missing", "coverage", "label"}``.
        ``coverage`` is the fraction of valid scene pixels that received a
        value; a partly covered scene is reported rather than quietly filled.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    lib = library or DEFAULT_LIBRARY
    if not os.path.isdir(lib):
        raise ValueError(
            "No ASTER GED library at '{}'. Download the tiles once (see "
            "docs/EMISSIVITY_SETUP.md) and point the panel at that folder.".format(lib))

    wanted = required_tiles(ri)
    _emit(5, "Scene needs {} tile(s).".format(len(wanted)))

    used, missing = [], []
    # Tiles are staged as named in-memory GeoTIFFs. A mosaic needs sources it
    # can refer to by name, and an unnamed in-memory dataset has none.
    drv = gdal.GetDriverByName("GTiff")
    tag = "{}_{}".format(os.getpid(), id(ri))
    pieces = []
    for i, (lat, lon) in enumerate(wanted):
        path = find_tile_file(lib, lat, lon)
        if not path:
            missing.append(tile_name(lat, lon))
            continue
        try:
            eps, gt = read_tile(path, product)
        except Exception as exc:
            missing.append("{} ({})".format(tile_name(lat, lon), exc))
            continue
        vsi = "/vsimem/aster_{}_{}.tif".format(tag, tile_name(lat, lon))
        ds = drv.Create(vsi, eps.shape[1], eps.shape[0], 1, gdal.GDT_Float32)
        ds.SetGeoTransform(gt)
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4326)
        ds.SetProjection(srs.ExportToWkt())
        band = ds.GetRasterBand(1)
        band.WriteArray(eps.astype(np.float32))
        band.SetNoDataValue(float("nan"))
        band.FlushCache()
        ds = None
        pieces.append(vsi)
        used.append(tile_name(lat, lon))
        _emit(5 + 60.0 * (i + 1) / max(1, len(wanted)),
              "Read tile {}.".format(tile_name(lat, lon)))

    if not pieces:
        raise ValueError(
            "None of the {} tile(s) this scene needs are in '{}'. Missing: {}.".format(
                len(wanted), lib, ", ".join(tile_name(a, b) for a, b in wanted)))

    _emit(70, "Placing emissivity on the scene grid...")
    vrt_path = "/vsimem/aster_ged_{}.vrt".format(tag)
    if len(pieces) == 1:
        source = pieces[0]
    else:
        vrt = gdal.BuildVRT(vrt_path, pieces)
        if vrt is None:
            raise IOError("The tiles could not be mosaicked.")
        vrt.FlushCache()
        vrt = None
        source = vrt_path

    x0, y0, x1, y1 = ri.bounds
    warp_path = "/vsimem/aster_ged_warp_{}.tif".format(tag)
    warped = gdal.Warp(
        warp_path, source,
        options=gdal.WarpOptions(
            format="GTiff", outputBounds=(x0, y0, x1, y1),
            width=ri.width, height=ri.height, dstSRS=ri.wkt,
            resampleAlg=resampling, srcNodata=float("nan"), dstNodata=float("nan"),
            outputType=gdal.GDT_Float32))
    if warped is None:
        raise IOError("The emissivity mosaic could not be placed on the scene grid.")
    arr = warped.GetRasterBand(1).ReadAsArray().astype(np.float64)
    warped = None
    source = None
    for tmp in [vrt_path, warp_path] + pieces:
        try:
            gdal.Unlink(tmp)
        except Exception:
            pass
    pieces = []

    arr = np.where(np.isfinite(arr) & (arr > 0.5) & (arr <= 1.0), arr, np.nan)
    coverage = float(np.isfinite(arr).mean())

    names = {k: v for v, k in BAND_CHOICES}
    label = "ASTER GED {} (long-wave; see the mid-wave caution)".format(
        names.get(product, product))
    _emit(100, "Emissivity ready ({:.0%} of the scene covered).".format(coverage))
    return {"array": arr, "tiles_used": used, "tiles_missing": missing,
            "coverage": coverage, "label": label, "library": lib,
            "product": product}
