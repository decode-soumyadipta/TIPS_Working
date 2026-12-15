"""
TIPS Radiometric Temperature Unit Converter
===========================================

Converts thermal rasters between Kelvin and degrees Celsius in either direction
while preserving the GeoTIFF's CRS, geotransform and NoData definition exactly.

    Kelvin  -> Celsius :  C = K - 273.15
    Celsius -> Kelvin  :  K = C + 273.15

Numerical accuracy
------------------
The offset 273.15 is not representable in float32 (the nearest value is
273.149994...), so subtracting it in float32 biases every pixel by ~6e-6 K and
compounds with the input's own float32 rounding. The arithmetic is therefore
performed in float64 and the result rounded to the output type exactly once, at
write time, which is the minimum error achievable for a float32 product.

Physical plausibility
---------------------
Converting a raster that is already in the target unit is the most common and
most damaging mistake with this tool: a Celsius scene run through K->C comes out
near -270 C and still looks like a valid raster. The median of the valid pixels
is checked against the physically possible range for Earth surface temperature
before anything is written, and an implausible input is rejected with an
explanation rather than silently converted.

Scalability
-----------
The raster is processed block-by-block with GDAL, so memory stays bounded by a
single block regardless of scene size. GDAL is used rather than rasterio because
it is always present in QGIS's own Python, so the conversion runs natively
without a subprocess hand-off.
"""

from __future__ import annotations

import math
import os
from typing import Callable, Optional

import numpy as np

try:
    from osgeo import gdal
    gdal.UseExceptions()
    HAS_GDAL = True
except ImportError:  # pragma: no cover
    HAS_GDAL = False


KELVIN_OFFSET = 273.15

# Median-value guard bands. Earth's surface temperature spans roughly 180-340 K
# (-93 to +67 C). A Kelvin scene therefore has a median far above 150, and a
# Celsius scene far below it; 150 cleanly separates the two with a wide margin
# on both sides, including polar night and active fire scenes.
_UNIT_SPLIT = 150.0

DIRECTIONS = {
    "k2c": ("Kelvin", "Celsius", -KELVIN_OFFSET),
    "c2k": ("Celsius", "Kelvin", +KELVIN_OFFSET),
}


def _iter_blocks(band, width: int, height: int):
    bx, by = band.GetBlockSize()
    bx = max(512, int(bx or 512))
    by = max(512, int(by or 512))
    for yoff in range(0, height, by):
        ysize = min(by, height - yoff)
        for xoff in range(0, width, bx):
            yield xoff, yoff, min(bx, width - xoff), ysize


def _is_nan(v) -> bool:
    return isinstance(v, float) and math.isnan(v)


def _valid(arr: np.ndarray, nodata) -> np.ndarray:
    mask = np.isfinite(arr)
    if nodata is not None and not _is_nan(nodata):
        mask &= arr != nodata
    return mask


def _sample_median(band, width: int, height: int, nodata) -> Optional[float]:
    """Median of valid pixels from a decimated read -- enough to identify the
    unit unambiguously without scanning the whole scene."""
    step = max(1, int(math.sqrt((width * height) / 250000.0)))
    buf_w = max(1, width // step)
    buf_h = max(1, height // step)
    arr = band.ReadAsArray(0, 0, width, height, buf_xsize=buf_w, buf_ysize=buf_h)
    if arr is None:
        return None
    arr = arr.astype(np.float64, copy=False)
    vals = arr[_valid(arr, nodata)].astype(np.float64) * (band.GetScale() or 1.) + (band.GetOffset() or 0.)
    return float(np.median(vals)) if vals.size else None


def convert_temperature(
    input_path: str,
    output_path: Optional[str] = None,
    direction: str = "k2c",
    progress_callback: Optional[Callable[[float, str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    skip_unit_check: bool = False,
) -> Optional[str]:
    """Converts a single-band thermal raster between Kelvin and Celsius.

    Args:
        input_path: Source raster.
        output_path: Destination GeoTIFF. Derived from the input when omitted.
        direction: ``"k2c"`` (Kelvin to Celsius) or ``"c2k"`` (Celsius to Kelvin).
        progress_callback: Optional ``(percent, message)`` reporter.
        is_cancelled: Optional cancellation check.
        skip_unit_check: Bypass the physical plausibility check. Only for inputs
            known to be outside Earth-surface ranges (e.g. laboratory data).

    Returns:
        Absolute output path, or None if cancelled.

    Raises:
        ValueError: On an unknown direction, or an input already in the target unit.
        IOError: If the raster cannot be read or written.
    """
    if not HAS_GDAL:
        raise ImportError("GDAL is not available in this Python environment.")
    if direction not in DIRECTIONS:
        raise ValueError("Unknown direction '{}'; expected 'k2c' or 'c2k'.".format(direction))

    src_unit, dst_unit, offset = DIRECTIONS[direction]

    def _emit(pct: float, msg: str) -> None:
        if progress_callback:
            progress_callback(float(pct), str(msg))

    if not os.path.exists(input_path):
        raise FileNotFoundError("Input thermal raster not found: {}".format(input_path))

    if not output_path:
        base_dir = os.path.dirname(input_path)
        stem = os.path.splitext(os.path.basename(input_path))[0]
        output_path = os.path.join(base_dir, "{}_{}.tif".format(stem, dst_unit))
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    if os.path.abspath(output_path) == os.path.abspath(input_path):
        raise ValueError("Output path must differ from the input path.")

    _emit(5.0, "Opening thermal raster...")
    src = gdal.Open(input_path, gdal.GA_ReadOnly)
    if src is None:
        raise IOError("GDAL failed to open raster: {}".format(input_path))

    band = src.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    width, height = src.RasterXSize, src.RasterYSize

    # ── Unit plausibility guard ─────────────────────────────────────────────
    if not skip_unit_check:
        _emit(10.0, "Verifying input unit...")
        median = _sample_median(band, width, height, nodata)
        if median is None:
            src = None
            raise ValueError("'{}' contains no valid pixels to convert.".format(os.path.basename(input_path)))
        looks_kelvin = median > _UNIT_SPLIT
        if direction == "k2c" and not looks_kelvin:
            src = None
            raise ValueError(
                "This raster already appears to be in Celsius (median value {:.2f}). "
                "Converting it from Kelvin would produce values near -{:.0f} C. "
                "Use Celsius to Kelvin instead, or select the original Kelvin raster."
                .format(median, KELVIN_OFFSET - median)
            )
        if direction == "c2k" and looks_kelvin:
            src = None
            raise ValueError(
                "This raster already appears to be in Kelvin (median value {:.2f}). "
                "Converting it from Celsius would produce values near {:.0f} K. "
                "Use Kelvin to Celsius instead, or select the original Celsius raster."
                .format(median, median + KELVIN_OFFSET)
            )

    # NaN is the natural NoData for a float temperature product; keep an
    # existing finite NoData value if the source declares one.
    out_nodata = nodata if (nodata is not None and not _is_nan(nodata)) else float("nan")

    driver = gdal.GetDriverByName("GTiff")
    if os.path.exists(output_path):
        try:
            driver.Delete(output_path)
        except Exception:
            try:
                os.remove(output_path)
            except OSError as exc:
                src = None
                raise IOError(
                    "Cannot overwrite '{}': {}. Remove it from the project and retry."
                    .format(os.path.basename(output_path), exc)
                )

    dst = driver.Create(
        output_path, width, height, 1, gdal.GDT_Float32,
        options=["COMPRESS=DEFLATE", "PREDICTOR=3", "TILED=YES",
                 "BLOCKXSIZE=256", "BLOCKYSIZE=256", "BIGTIFF=IF_SAFER"],
    )
    if dst is None:
        src = None
        raise IOError("Failed to create output raster: {}".format(output_path))

    dst.SetGeoTransform(src.GetGeoTransform())
    dst.SetProjection(src.GetProjection())
    out_band = dst.GetRasterBand(1)
    out_band.SetNoDataValue(out_nodata)
    out_band.SetDescription("Temperature ({})".format(dst_unit))
    out_band.SetUnitType("K" if dst_unit == "Kelvin" else "C")

    blocks = list(_iter_blocks(band, width, height))
    n_blocks = max(1, len(blocks))
    _emit(15.0, "Converting {} to {}...".format(src_unit, dst_unit))

    try:
        for i, (xo, yo, xs, ys) in enumerate(blocks):
            if is_cancelled and is_cancelled():
                out_band = None
                dst = None
                src = None
                try:
                    driver.Delete(output_path)
                except Exception:
                    pass
                return None

            arr = band.ReadAsArray(xo, yo, xs, ys)
            if arr is None:
                continue
            # float64 arithmetic; a single rounding to float32 happens on write.
            arr = arr.astype(np.float64, copy=False)
            valid = _valid(arr, nodata)
            if not band.GetMaskFlags() & (gdal.GMF_ALL_VALID | gdal.GMF_NODATA):
                valid &= band.GetMaskBand().ReadAsArray(xo,yo,xs,ys) != 0
            arr = arr * (band.GetScale() or 1.) + (band.GetOffset() or 0.)

            out = np.empty(arr.shape, dtype=np.float64)
            out[valid] = arr[valid] + offset
            out[~valid] = out_nodata

            out_band.WriteArray(out.astype(np.float32), xo, yo)

            if i % 4 == 0:
                _emit(15.0 + 80.0 * (i + 1) / n_blocks,
                      "Converting block {}/{}...".format(i + 1, n_blocks))

        out_band.FlushCache()
        # Fresh statistics so QGIS styles the new layer on the converted range
        # immediately instead of the stale source range.
        try:
            out_band.ComputeStatistics(False)
        except Exception:
            pass
    finally:
        out_band = None
        dst = None
        src = None

    _emit(100.0, "{} to {} conversion complete: {}".format(src_unit, dst_unit, os.path.basename(output_path)))
    return os.path.abspath(output_path)


def convert_kelvin_to_celsius(input_path, output_path=None, progress_callback=None, is_cancelled=None):
    """Backwards-compatible Kelvin -> Celsius entry point."""
    return convert_temperature(input_path, output_path, "k2c", progress_callback, is_cancelled)


def convert_celsius_to_kelvin(input_path, output_path=None, progress_callback=None, is_cancelled=None):
    """Celsius -> Kelvin entry point."""
    return convert_temperature(input_path, output_path, "c2k", progress_callback, is_cancelled)
