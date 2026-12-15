"""
TIPS Raster I/O
===============

Shared GDAL helpers for the raster-processing engines. Everything here runs in
QGIS's bundled Python (GDAL + NumPy only).

Geometric fidelity rules applied by every writer:

* Output grids copy the reference raster's geotransform and CRS WKT verbatim, so
  derived products are pixel-coincident with their source -- no half-pixel shift
  and no silent datum substitution.
* Secondary rasters are warped onto the reference grid through an in-memory VRT
  with an explicit output extent, size and CRS. Pixels are never compared by
  array index across rasters that merely *look* aligned.
* NoData is carried as NaN in float processing and written back explicitly.
"""

from __future__ import annotations

import datetime
import math
import os
import re
import uuid
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import numpy as np

try:
    from osgeo import gdal, osr
    gdal.UseExceptions()
except ImportError:  # pragma: no cover
    gdal = None
    osr = None


try:
    from . import perf
except (ImportError, ValueError):  # pragma: no cover - direct-script fallback
    from core import perf

perf.configure()


def _warp_memory_limit() -> int:
    """Bytes a single GDAL warp may use, kept well inside the array budget."""
    return int(min(256 * 1024 * 1024, max(32 * 1024 * 1024, perf.array_budget_bytes() // 4)))


ProgressCb = Optional[Callable[[float, str], None]]
CancelCb = Optional[Callable[[], bool]]

_RESAMPLE = {
    "nearest": "near", "bilinear": "bilinear", "cubic": "cubic",
    "cubicspline": "cubicspline", "lanczos": "lanczos", "average": "average",
}

GDT_NAMES = {
    "Byte": "Byte", "UInt16": "UInt16", "Int16": "Int16", "UInt32": "UInt32",
    "Int32": "Int32", "Float32": "Float32", "Float64": "Float64",
}


class RasterInfo(object):
    """Grid description of a raster."""

    __slots__ = ("path", "width", "height", "gt", "wkt", "nodata", "dtype", "bands",
                 "rpc")

    def __init__(self, path, width, height, gt, wkt, nodata, dtype, bands, rpc=None):
        self.path = path
        self.width = width
        self.height = height
        self.gt = tuple(gt)
        self.wkt = wkt
        self.nodata = nodata
        self.dtype = dtype
        self.bands = bands
        #: Rational polynomial coefficients, when the image is located by a
        #: sensor model rather than by a geotransform.
        self.rpc = dict(rpc or {})

    def has_geotransform(self):
        """Whether the grid is actually placed on the ground.

        GDAL reports the identity transform for an image that carries no
        geolocation at all, so an image is only georeferenced if it has a
        projection as well as a transform that is not that placeholder.
        """
        identity = (0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        return bool(self.wkt) and tuple(self.gt) != identity

    def rpc_height(self):
        """Reference height of the sensor model, in metres."""
        try:
            return float(self.rpc.get("HEIGHT_OFF"))
        except (TypeError, ValueError):
            return 0.0

    @property
    def res(self):
        return abs(self.gt[1]), abs(self.gt[5])

    @property
    def bounds(self):
        x0, y0 = self.gt[0], self.gt[3]
        x1 = x0 + self.gt[1] * self.width + self.gt[2] * self.height
        y1 = y0 + self.gt[4] * self.width + self.gt[5] * self.height
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def is_geographic(self):
        if not self.wkt:
            return False
        srs = osr.SpatialReference()
        srs.ImportFromWkt(self.wkt)
        return bool(srs.IsGeographic())

    def same_grid(self, other, tol=1e-9):
        if (self.width, self.height) != (other.width, other.height):
            return False
        if any(abs(a - b) > tol * max(1.0, abs(a)) for a, b in zip(self.gt, other.gt)):
            return False
        a = osr.SpatialReference(); a.ImportFromWkt(self.wkt or "")
        b = osr.SpatialReference(); b.ImportFromWkt(other.wkt or "")
        return bool(a.IsSame(b)) if (self.wkt and other.wkt) else self.wkt == other.wkt


def clean_path(path: str) -> str:
    """Strips QGIS provider suffixes such as ``|layername=...``."""
    return str(path).split("|")[0]


#: Virtual filesystem prefixes GDAL uses to address a file inside a container.
_VSI_PREFIXES = ("/vsizip/", "/vsigzip/", "/vsitar/", "/vsicurl/")
_ARCHIVE_RE = re.compile(r"^(.*\.(?:zip|tar|tar\.gz|tgz))[\\/]", re.IGNORECASE)


def local_source_path(path: str) -> str:
    """The real file on disk that a raster reference points at.

    A raster inside an archive is addressed as
    ``/vsizip/C:/.../frames.zip/frame_0001.tiff``. The archive is the thing that
    exists on disk, so the member name is dropped: otherwise the containing
    folder resolves to the archive itself, which is not a directory, and
    anything looking for a sidecar beside the image finds nothing.

    Passing ``pathlib.Path`` over such a reference is never safe on Windows --
    it rewrites the separators and destroys the ``/vsizip/`` prefix -- so this
    is the function to normalise with first.
    """
    p = clean_path(path)
    for prefix in _VSI_PREFIXES:
        if p.startswith(prefix):
            p = p[len(prefix):]
    m = _ARCHIVE_RE.search(p)
    if m:
        p = m.group(1)
    return p


def archive_member(path: str) -> Optional[str]:
    """Name of the member when a raster is addressed inside an archive."""
    p = clean_path(path)
    m = re.search(r"\.(?:zip|tar|tgz)[\\/]+(.+)$", p, re.IGNORECASE)
    return os.path.basename(m.group(1)) if m else None


def info(path: str, band: int = 1) -> RasterInfo:
    ds = gdal.Open(clean_path(path), gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("GDAL could not open '{}'.".format(path))
    b = ds.GetRasterBand(band)
    ri = RasterInfo(clean_path(path), ds.RasterXSize, ds.RasterYSize, ds.GetGeoTransform(),
                    ds.GetProjection(), b.GetNoDataValue(), gdal.GetDataTypeName(b.DataType),
                    ds.RasterCount, rpc=ds.GetMetadata("RPC"))
    ds = None
    return ri


def to_float(arr: np.ndarray, nodata) -> np.ndarray:
    """float64 copy with NoData and non-finite values as NaN."""
    out = arr.astype(np.float64, copy=True)
    if nodata is not None and not (isinstance(nodata, float) and math.isnan(nodata)):
        out[arr == nodata] = np.nan
    out[~np.isfinite(out)] = np.nan
    return out


def read_float(path: str, band: int = 1) -> Tuple[np.ndarray, RasterInfo]:
    ri = info(path, band)
    ds = gdal.Open(ri.path, gdal.GA_ReadOnly)
    return read_block(ds, 0, 0, ri.width, ri.height, band), ri


def decimated_info(ri: RasterInfo, out_width: int, out_height: int) -> RasterInfo:
    """Grid covering exactly ``ri``'s extent at a coarser size.

    The geotransform is rescaled rather than copied, so the decimated grid has
    the same outer bounds as the source -- no drift of the scene corner, which
    would silently misplace anything later drawn on top of it.
    """
    gt = list(ri.gt)
    sx = ri.width / float(out_width)
    sy = ri.height / float(out_height)
    gt[1] *= sx
    gt[2] *= sy
    gt[4] *= sx
    gt[5] *= sy
    # The sensor model is deliberately not carried onto a decimated grid: its
    # coefficients are stated in the source's own pixel coordinates, so they
    # would place a coarser image wrongly.
    return RasterInfo(ri.path, int(out_width), int(out_height), tuple(gt), ri.wkt,
                      ri.nodata, ri.dtype, ri.bands)


def read_float_preview(path: str, max_cells: int, band: int = 1,
                       resample: str = "average") -> Tuple[np.ndarray, RasterInfo, int]:
    """Reads a raster decimated so its longer side is at most ``max_cells``.

    The decimation happens inside GDAL, which uses the file's overviews when it
    has them, so a very large raster is read in a fraction of a second and never
    occupies full resolution in RAM. ``average`` resampling is the correct
    low-pass filter for display: plain subsampling keeps one cell in N and
    aliases sensor noise into sharp artefacts.

    Returns:
        ``(array, grid_of_that_array, decimation_step)``. The returned grid
        covers the source's exact extent, so anything derived from it stays
        geographically correct.
    """
    ri = info(path, band)
    step = 1
    longest = max(ri.width, ri.height)
    if max_cells and longest > max_cells:
        step = int(math.ceil(longest / float(max_cells)))
    out_w = max(1, int(math.ceil(ri.width / float(step))))
    out_h = max(1, int(math.ceil(ri.height / float(step))))

    ds = gdal.Open(ri.path, gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("GDAL could not open '{}'.".format(path))
    b = ds.GetRasterBand(band)
    kwargs = {"buf_xsize": out_w, "buf_ysize": out_h}
    alg = {"average": gdal.GRIORA_Average, "bilinear": gdal.GRIORA_Bilinear,
           "cubic": gdal.GRIORA_Cubic, "nearest": gdal.GRIORA_NearestNeighbour}.get(resample)
    if step > 1 and alg is not None:
        kwargs["resample_alg"] = alg
    try:
        arr = b.ReadAsArray(**kwargs)
    except (RuntimeError, TypeError):
        # Older GDAL builds reject resample_alg on some drivers; decimation
        # without it is still correct, only slightly noisier.
        kwargs.pop("resample_alg", None)
        arr = b.ReadAsArray(**kwargs)
    arr = to_float(arr, b.GetNoDataValue())
    if not b.GetMaskFlags() & (gdal.GMF_ALL_VALID | gdal.GMF_NODATA):
        arr[b.GetMaskBand().ReadAsArray(buf_xsize=out_w,buf_ysize=out_h)==0] = np.nan
    arr = arr*(b.GetScale() or 1.) + (b.GetOffset() or 0.)
    ds = None
    return arr, decimated_info(ri, out_w, out_h), step


def read_rgb_preview(ref: RasterInfo, src_path: str, stretch_percent: float = 2.0) -> np.ndarray:
    """Reads any raster as 8-bit RGB resampled onto ``ref``'s grid.

    ``ref`` is normally an already-decimated preview grid, so the warp produces
    only the pixels the display needs instead of a full-resolution intermediate.
    """
    ds = aligned_dataset(ref, src_path, "cubic")
    n = ds.RasterCount
    chans = []
    for bidx in ((1, 2, 3) if n >= 3 else (1, 1, 1)):
        b = ds.GetRasterBand(bidx)
        a = to_float(b.ReadAsArray(), b.GetNoDataValue())
        v = a[np.isfinite(a)]
        if v.size:
            lo, hi = np.percentile(v, [stretch_percent, 100.0 - stretch_percent])
        else:
            lo, hi = 0.0, 1.0
        chans.append(np.nan_to_num((np.clip(a, lo, hi) - lo) / max(hi - lo, 1e-9) * 255.0, nan=0.0))
    ds = None
    return np.stack(chans, axis=2).astype(np.uint8)


def iter_windows(width: int, height: int, block: int = 1024) -> Iterator[Tuple[int, int, int, int]]:
    for yoff in range(0, height, block):
        ys = min(block, height - yoff)
        for xoff in range(0, width, block):
            yield xoff, yoff, min(block, width - xoff), ys


def _source_window(ref: RasterInfo, src: RasterInfo):
    """Pixel window of ``src`` covering ``ref``'s extent, or None if unknown.

    The reference outline is densified before transforming so a curved
    reprojection cannot clip the window at the corners, and the result is
    clamped to the source raster.
    """
    if not ref.wkt or not src.wkt:
        return None
    try:
        a = osr.SpatialReference(); a.ImportFromWkt(ref.wkt)
        b = osr.SpatialReference(); b.ImportFromWkt(src.wkt)
        if hasattr(a, "SetAxisMappingStrategy"):
            a.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            b.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        x0, y0, x1, y1 = ref.bounds
        n = 16
        edge = np.linspace(0.0, 1.0, n)
        xs = np.concatenate([x0 + (x1 - x0) * edge, x0 + (x1 - x0) * edge,
                             np.full(n, x0), np.full(n, x1)])
        ys = np.concatenate([np.full(n, y0), np.full(n, y1),
                             y0 + (y1 - y0) * edge, y0 + (y1 - y0) * edge])
        if not a.IsSame(b):
            ct = osr.CoordinateTransformation(a, b)
            pts = ct.TransformPoints(list(zip(xs.tolist(), ys.tolist())))
            xs = np.array([p[0] for p in pts])
            ys = np.array([p[1] for p in pts])
        if not (np.isfinite(xs).all() and np.isfinite(ys).all()):
            return None

        gt = src.gt
        det = gt[1] * gt[5] - gt[2] * gt[4]
        if abs(det) < 1e-30:
            return None
        dx, dy = xs - gt[0], ys - gt[3]
        px = (dx * gt[5] - dy * gt[2]) / det
        py = (dy * gt[1] - dx * gt[4]) / det
        px0 = int(math.floor(px.min())) - 1
        px1 = int(math.ceil(px.max())) + 1
        py0 = int(math.floor(py.min())) - 1
        py1 = int(math.ceil(py.max())) + 1
        px0 = max(0, min(src.width, px0)); px1 = max(0, min(src.width, px1))
        py0 = max(0, min(src.height, py0)); py1 = max(0, min(src.height, py1))
        if px1 <= px0 or py1 <= py0:
            return None
        return px0, py0, px1 - px0, py1 - py0
    except Exception:
        return None


def _decimated_source(ref: RasterInfo, src: RasterInfo, oversample: float = 2.0):
    """A coarse in-memory copy of the part of ``src`` that ``ref`` covers.

    GDAL's warper reads its source at full resolution unless the file has
    overviews. Downsampling a very large image onto a much smaller grid
    therefore costs the whole source read every single time -- the difference
    between a preview appearing at once and the window appearing to hang.

    This builds, on the fly, what an overview would have provided: the
    overlapping window read decimated (area-averaged, so nothing aliases) to
    roughly ``oversample`` times the target resolution. Warping that small
    dataset onto the reference grid gives the same result as an overview-backed
    read, and leaves enough oversampling that the final resampling step still
    has detail to work with.

    Returns:
        A MEM dataset, or None when decimation would not help or is not safe
        (rotated source grids and unknown CRS fall through to a plain warp).
    """
    if abs(src.gt[2]) > 1e-12 or abs(src.gt[4]) > 1e-12:
        return None
    win = _source_window(ref, src)
    if win is None:
        return None
    xoff, yoff, xs, ys = win
    ratio = min(xs / float(max(ref.width, 1)), ys / float(max(ref.height, 1)))
    if ratio < 2.0 * oversample:
        return None

    step = max(1, int(ratio / oversample))
    ow = max(1, int(math.ceil(xs / float(step))))
    oh = max(1, int(math.ceil(ys / float(step))))

    ds = gdal.Open(src.path, gdal.GA_ReadOnly)
    if ds is None:
        return None
    band1 = ds.GetRasterBand(1)
    mem = gdal.GetDriverByName("MEM").Create("", ow, oh, ds.RasterCount, band1.DataType)
    gt = src.gt
    mem.SetGeoTransform((
        gt[0] + xoff * gt[1] + yoff * gt[2], gt[1] * xs / float(ow), gt[2] * ys / float(oh),
        gt[3] + xoff * gt[4] + yoff * gt[5], gt[4] * xs / float(ow), gt[5] * ys / float(oh),
    ))
    if src.wkt:
        mem.SetProjection(src.wkt)
    try:
        for i in range(1, ds.RasterCount + 1):
            sb = ds.GetRasterBand(i)
            try:
                arr = sb.ReadAsArray(xoff, yoff, xs, ys, buf_xsize=ow, buf_ysize=oh,
                                     resample_alg=gdal.GRIORA_Average)
            except (RuntimeError, TypeError):
                arr = sb.ReadAsArray(xoff, yoff, xs, ys, buf_xsize=ow, buf_ysize=oh)
            if arr is None:
                return None
            mem.GetRasterBand(i).WriteArray(arr)
            nd = sb.GetNoDataValue()
            if nd is not None:
                mem.GetRasterBand(i).SetNoDataValue(nd)
    except Exception:
        return None
    finally:
        ds = None
    return mem


def aligned_dataset(ref: RasterInfo, src_path: str, resampling: str = "bilinear", exact=False):
    """Opens ``src_path`` warped onto the reference grid as an in-memory VRT.

    When the source already shares the grid exactly it is opened directly, so
    identical-grid inputs are read without any resampling at all. When the
    source is very much finer than the reference grid it is first reduced (see
    :func:`_decimated_source`), which is what makes aligning a small analysis
    window against a very large base image fast.
    """
    src = info(src_path)
    if ref.same_grid(src):
        return gdal.Open(src.path, gdal.GA_ReadOnly)
    warp_src = src.path if exact else (_decimated_source(ref, src) or src.path)
    x0, y0, x1, y1 = ref.bounds
    vrt = "/vsimem/tips_align_{}.vrt".format(uuid.uuid4().hex)
    opts = gdal.WarpOptions(
        format="VRT",
        outputBounds=(x0, y0, x1, y1),
        width=ref.width, height=ref.height,
        dstSRS=ref.wkt,
        resampleAlg=_RESAMPLE.get(resampling, "bilinear"),
        srcNodata=src.nodata,
        dstNodata=np.nan,
        outputType=gdal.GDT_Float64,
        overviewLevel="NONE" if exact else "AUTO",
        multithread=True,
        # Bounded so a warp in a worker thread cannot starve the map canvas.
        warpMemoryLimit=_warp_memory_limit(),
    )
    ds = gdal.Warp(vrt, warp_src, options=opts)
    if ds is None:
        raise IOError("Could not align '{}' to the reference grid.".format(src_path))
    # A VRT over a MEM dataset only stays valid while that dataset lives, so it
    # is kept alive by the returned handle rather than by the caller.
    original = gdal.Open(src.path)
    ds._tips_cal = {i: (original.GetRasterBand(i).GetScale(), original.GetRasterBand(i).GetOffset())
                    for i in range(1, original.RasterCount+1)}
    if warp_src is not src.path:
        ds._tips_source = warp_src
    return ds


def read_block(ds, xoff, yoff, xs, ys, band=1) -> np.ndarray:
    b = ds.GetRasterBand(band)
    a = to_float(b.ReadAsArray(xoff, yoff, xs, ys), b.GetNoDataValue())
    if not b.GetMaskFlags() & (gdal.GMF_ALL_VALID | gdal.GMF_NODATA):
        a[b.GetMaskBand().ReadAsArray(xoff, yoff, xs, ys) == 0] = np.nan
    scale, offset = getattr(ds, "_tips_cal", {}).get(band, (b.GetScale(), b.GetOffset()))
    if scale is not None:
        a *= scale
    if offset:
        a += offset
    return a


def is_file_locked(path: str) -> bool:
    """Tests if path exists and is locked by another process on Windows."""
    if not os.path.exists(path):
        return False
    probe = path + f".tips_probe_{os.getpid()}"
    try:
        os.rename(path, probe)
        os.rename(probe, path)
        return False
    except (PermissionError, OSError):
        return True


def resolve_writable_tiff_path(out_path: str) -> str:
    """Verifies that out_path can be written. If it exists and is locked by another process
    (such as a raster currently open in QGIS), automatically auto-increments:
    _1.tif, _2.tif, etc., guaranteeing zero [WinError 32] crashes.
    """
    path = str(out_path)
    if not os.path.exists(path):
        return path

    if not is_file_locked(path):
        # File is not locked; test if it can be safely overwritten or removed
        try:
            drv = gdal.GetDriverByName("GTiff") if gdal else None
            if drv:
                drv.Delete(path)
            elif os.path.exists(path):
                os.remove(path)
            return path
        except Exception:
            pass

    # File is locked or deletion was blocked: auto-increment suffix
    base_dir, filename = os.path.split(path)
    name, ext = os.path.splitext(filename)
    m = re.match(r"^(.*?)(?:_(\d+))?$", name)
    root_name = m.group(1) if m else name
    idx = 1
    if m and m.group(2):
        try:
            idx = int(m.group(2)) + 1
        except Exception:
            idx = 1

    while True:
        candidate = os.path.join(base_dir, f"{root_name}_{idx}{ext}")
        if not os.path.exists(candidate) or not is_file_locked(candidate):
            return candidate
        idx += 1
        if idx > 9999:
            ts = datetime.datetime.now().strftime("%H%M%S")
            return os.path.join(base_dir, f"{root_name}_{ts}{ext}")


def create_like(ref: RasterInfo, out_path: str, dtype: str = "Float32", nodata=float("nan"),
                width: int = None, height: int = None, gt=None, bands: int = 1):
    """Creates a tiled, compressed GeoTIFF on the reference CRS with WinError 32 immunity."""
    out_path = resolve_writable_tiff_path(out_path)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    drv = gdal.GetDriverByName("GTiff")
    if os.path.exists(out_path):
        try:
            drv.Delete(out_path)
        except Exception:
            try:
                os.remove(out_path)
            except Exception:
                out_path = resolve_writable_tiff_path(out_path)
    gdt = gdal.GetDataTypeByName(dtype)
    is_float = dtype.startswith("Float")
    ds = drv.Create(
        out_path, width or ref.width, height or ref.height, bands, gdt,
        options=["COMPRESS=DEFLATE", "PREDICTOR={}".format(3 if is_float else 2), "TILED=YES",
                 "BLOCKXSIZE=256", "BLOCKYSIZE=256", "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"],
    )
    if ds is None:
        out_path = resolve_writable_tiff_path(out_path)
        ds = drv.Create(
            out_path, width or ref.width, height or ref.height, bands, gdt,
            options=["COMPRESS=DEFLATE", "PREDICTOR={}".format(3 if is_float else 2), "TILED=YES",
                     "BLOCKXSIZE=256", "BLOCKYSIZE=256", "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"],
        )
        if ds is None:
            raise IOError("Could not create '{}' (path locked or invalid).".format(out_path))
    ds.SetGeoTransform(gt if gt is not None else ref.gt)
    if ref.wkt:
        ds.SetProjection(ref.wkt)
    # An image located by a sensor model rather than a geotransform must hand
    # that model on, or the product it produces is the only thing in the chain
    # that cannot be placed on the ground.
    if ref.rpc and gt is None and not ref.has_geotransform():
        ds.SetMetadata({k: str(v) for k, v in ref.rpc.items()}, "RPC")
    if nodata is not None:
        for i in range(1, bands + 1):
            ds.GetRasterBand(i).SetNoDataValue(float(nodata))
    ds._actual_path = out_path
    return ds


def write_array(ref: RasterInfo, out_path: str, arr: np.ndarray, dtype: str = "Float32",
                nodata=float("nan"), description: str = "", gt=None) -> str:
    """Writes a single-band array on the reference grid (NaN -> NoData), returning actual path."""
    h, w = arr.shape
    ds = create_like(ref, out_path, dtype, nodata, width=w, height=h, gt=gt)
    actual_path = getattr(ds, "_actual_path", str(out_path))
    data = arr
    if not dtype.startswith("Float") and nodata is not None:
        data = np.where(np.isfinite(arr), arr, nodata)
    band = ds.GetRasterBand(1)
    band.WriteArray(data.astype(np.dtype(_np_dtype(dtype))))
    if description:
        band.SetDescription(description)
    band.FlushCache()
    try:
        band.ComputeStatistics(False)
    except Exception:
        pass
    ds = None
    return str(actual_path)


def georeference_with_rpc(src_path: str, out_path: str, ref: "RasterInfo" = None,
                          dst_epsg: int = 4326, resampling: str = "bilinear",
                          nodata=float("nan"), dem_path: str = None):
    """Places an image on the ground using its rational polynomial coefficients.

    Some products are delivered as raw sensor frames: the pixels are real but
    the file carries no geotransform, only the sensor model that relates pixel
    to ground. QGIS cannot draw such a file in a map, which is why it reports
    no coordinate reference system. Applying the model resolves that properly,
    rather than stretching the image across a bounding box and calling it
    georeferenced -- a frame is rotated and distorted with respect to north, so
    a corner-to-corner fit would be visibly wrong across the scene.

    Without a terrain model the sensor model is evaluated at the scene's own
    reference height, which is what ``HEIGHT_OFF`` records. That is the
    standard approximation for a near-nadir frame; supply ``dem_path`` when
    terrain relief matters.

    Returns ``{"output_path", "method", "epsg", "height_m", "width", "height"}``.
    """
    ri = ref if ref is not None else info(src_path)
    if not ri.rpc:
        raise ValueError(
            "'{}' has no sensor model, so it cannot be placed on the ground "
            "from its own contents.".format(os.path.basename(str(src_path))))

    out_path = resolve_writable_tiff_path(out_path)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)

    opts = []
    if dem_path:
        opts.append("RPC_DEM=" + str(dem_path))
        method = "sensor model over the supplied terrain model"
    else:
        opts.append("RPC_HEIGHT={:.6f}".format(ri.rpc_height()))
        method = "sensor model at the scene reference height"

    warped = gdal.Warp(
        out_path, clean_path(src_path),
        options=gdal.WarpOptions(
            format="GTiff", dstSRS="EPSG:{}".format(int(dst_epsg)),
            rpc=True, transformerOptions=opts, resampleAlg=resampling,
            dstNodata=nodata, outputType=gdal.GDT_Float32,
            creationOptions=["COMPRESS=DEFLATE", "PREDICTOR=3", "TILED=YES",
                             "BLOCKXSIZE=256", "BLOCKYSIZE=256",
                             "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"]))
    if warped is None:
        raise IOError("The sensor model could not be applied to '{}'.".format(src_path))
    res = {"output_path": out_path, "method": method, "epsg": int(dst_epsg),
           "height_m": ri.rpc_height(), "width": warped.RasterXSize,
           "height": warped.RasterYSize, "dem": dem_path}
    warped = None
    return res


def _np_dtype(gdal_name: str):
    return {
        "Byte": np.uint8, "UInt16": np.uint16, "Int16": np.int16, "UInt32": np.uint32,
        "Int32": np.int32, "Float32": np.float32, "Float64": np.float64,
    }[gdal_name]


def cell_size_metres(ri: RasterInfo) -> Tuple[float, float]:
    """Ground size of one pixel in metres (x, y), correct for geographic CRS.

    Degrees are converted at the scene-centre latitude using the WGS 84
    ellipsoid meridional and prime-vertical radii of curvature, which is
    accurate to well under 0.1% across a single scene.
    """
    rx, ry = ri.res
    if not ri.is_geographic():
        return rx, ry
    x0, y0, x1, y1 = ri.bounds
    lat = math.radians((y0 + y1) / 2.0)
    a, e2 = 6378137.0, 0.00669437999014
    m = a * (1 - e2) / (1 - e2 * math.sin(lat) ** 2) ** 1.5
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return math.radians(rx) * n * math.cos(lat), math.radians(ry) * m


def set_categories(path: str, names: List[str], colors: Dict[int, Tuple[int, int, int]] = None):
    """Attaches category names (index = pixel value) and an optional colour table.

    The colour table is stored inside the GeoTIFF (update mode). Category names
    are not a native GeoTIFF tag -- GDAL keeps them in the ``.aux.xml`` sidecar,
    and that sidecar is only written for a dataset opened read-only, so the two
    are applied through separate handles.
    """
    if colors:
        ds = gdal.Open(path, gdal.GA_Update)
        b = ds.GetRasterBand(1)
        ct = gdal.ColorTable()
        for v, rgb in colors.items():
            ct.SetColorEntry(int(v), (int(rgb[0]), int(rgb[1]), int(rgb[2]), 255))
        b.SetRasterColorTable(ct)
        b.SetRasterColorInterpretation(gdal.GCI_PaletteIndex)
        b.FlushCache()
        b = None
        ds = None
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    ds.GetRasterBand(1).SetRasterCategoryNames(list(names))
    ds = None
