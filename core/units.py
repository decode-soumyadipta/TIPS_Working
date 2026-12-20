"""Quantity and unit labels for result rasters.

QGIS prints the GDAL band description in the Layers panel legend
("Band 1: Temperature (K)"). Every raster TIPS loads is given such a label,
so a user can always tell temperatures from z-scores, class codes or 0-1
indices when the legend range changes. Existing labels are never replaced.
"""
import os

try:
    from osgeo import gdal
except ImportError:          # pragma: no cover
    gdal = None

_UNIT_NAMES = {"k": "K", "kelvin": "K", "c": "°C", "celsius": "°C", "°c": "°C", "degc": "°C"}


def _name_hint(path):
    """Label implied by a TIPS product name, e.g. Hotspot-z_r5_x -> z-score."""
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    head = stem.split("_", 1)[0]
    table = {
        "-z": "Z-score (σ)", "-p": "p-value", "-slope": "Trend (per time unit)",
        "-class": "Class code", "-mag": "Gradient magnitude (per metre)",
        "-dir": "Gradient direction (°)", "-contrast": "Local contrast",
        "-hillshade": "Hillshade (0-255)", "-height": "Surface height",
        "-diff": "Difference",
    }
    for tag, label in table.items():
        if head.endswith(tag):
            return label
    if head in ("classes", "reclass"):
        return "Class code"
    if head in ("anomaly", "activity"):
        return "Mask (1 = detected)"
    return None


def infer_label(path):
    """Return a '<quantity> (<unit>)' label for a raster file, or None when unknown."""
    if gdal is None:
        return None
    ds = gdal.Open(path)
    if ds is None or ds.RasterCount != 1:
        return None
    b = ds.GetRasterBand(1)
    desc = (b.GetDescription() or "").strip()
    if "(" in desc and ")" in desc:
        return None                                   # already labelled
    unit = _UNIT_NAMES.get((b.GetUnitType() or "").strip().lower(), (b.GetUnitType() or "").strip())
    if unit:
        return "{} ({})".format(desc or "Value", unit)
    hint = _name_hint(path)
    if hint:
        return hint
    if b.DataType in (gdal.GDT_Byte,):
        return "Class code"
    try:
        lo, hi = b.ComputeRasterMinMax(True)
    except Exception:
        return None
    if desc and "temperature" not in desc.lower():
        return None
    if 0.0 <= lo and hi <= 1.0:
        return "Index (0-1)"
    if 150.0 <= lo and hi <= 450.0:
        return "Temperature (K)"
    if -120.0 <= lo and hi <= 150.0:
        return "Temperature (°C)"
    return None


def _is_tips_output(path):
    """Only files TIPS itself wrote are ever edited; user data is never touched."""
    try:
        try:
            from .path_manager import PathManager
        except ImportError:
            from core.path_manager import PathManager
        root = os.path.realpath(PathManager.get_default_output_dir())
        a = os.path.normcase(os.path.realpath(path))      # Windows paths are case-insensitive
        return a.startswith(os.path.normcase(root) + os.sep)
    except Exception:
        return False


def ensure_label(path):
    """Write the label into the file's band description when it has none. Never raises."""
    try:
        if not _is_tips_output(path):
            return None
        label = infer_label(path)
        if not label or gdal is None:
            return None
        ds = gdal.Open(path, gdal.GA_Update)
        if ds is None:
            return None
        b = ds.GetRasterBand(1)
        b.SetDescription(label)
        ds.SetMetadataItem("TIPS_QUANTITY", label)
        b.FlushCache()
        ds = None
        return label
    except Exception:
        return None
