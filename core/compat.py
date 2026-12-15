"""
TIPS Environment Compatibility Check
====================================

Verifies, at load time, that the host actually provides what the plugin needs.

Why this exists
---------------
The plugin is built to be carried to another machine with a different QGIS
version. When something there is not what was expected, the difference between
a good and a bad experience is entirely in the reporting: an unguarded call
fails somewhere deep in a tool with a traceback about a missing attribute,
while a check at load time can say "this QGIS build has no gamma control; the
Display panel will hide it".

So this module never *prevents* loading. It reports, and the panel shows what
it found. Anything genuinely optional degrades; anything genuinely required is
named plainly.
"""

from __future__ import annotations

import sys
from typing import Any, Dict, List

#: Oldest QGIS this plugin is tested against.
MIN_QGIS = (3, 16)

#: Oldest Python the code is written for.
MIN_PYTHON = (3, 7)


def qgis_version() -> Dict[str, Any]:
    try:
        from qgis.core import Qgis
        return {"text": Qgis.QGIS_VERSION, "int": int(Qgis.QGIS_VERSION_INT)}
    except Exception:
        return {"text": "unknown", "int": 0}


def _version_tuple(v_int: int):
    """QGIS packs its version as MMmmpp, e.g. 32200 for 3.22.0."""
    if not v_int:
        return (0, 0, 0)
    return (v_int // 10000, (v_int // 100) % 100, v_int % 100)


#: Capabilities that are checked individually. Each entry is
#: ``(key, human name, import path, attribute chain, required)``.
_CHECKS = [
    ("brightness_gamma", "Display gamma control",
     "qgis.core", ["QgsBrightnessContrastFilter", "setGamma"], False),
    ("hue_saturation", "Saturation and greyscale control",
     "qgis.core", ["QgsHueSaturationFilter", "setGrayscaleMode"], False),
    ("cumulative_cut", "Percent-clip stretch",
     "qgis.core", ["QgsRasterDataProvider", "cumulativeCut"], False),
    ("paletted_renderer", "Classified raster legend",
     "qgis.core", ["QgsPalettedRasterRenderer", "classes"], True),
    ("contrast_enhancement", "Raster stretch",
     "qgis.core", ["QgsContrastEnhancement", "setContrastEnhancementAlgorithm"], True),
    ("raster_transparency", "Per-value transparency",
     "qgis.core", ["QgsRasterTransparency", "setTransparentSingleValuePixelList"], False),
    ("distance_area", "Ellipsoidal distance measurement",
     "qgis.core", ["QgsDistanceArea", "convertLengthMeasurement"], True),
    ("task_manager", "Background operations",
     "qgis.core", ["QgsApplication", "taskManager"], True),
    ("color_button", "Colour pickers",
     "qgis.gui", ["QgsColorButton", "setAllowOpacity"], False),
    ("projection_widget", "CRS selector",
     "qgis.gui", ["QgsProjectionSelectionWidget", "setOptionVisible"], False),
    ("map_tool", "Map canvas tools",
     "qgis.gui", ["QgsMapTool", "canvasPressEvent"], True),
]


def _has(module: str, chain: List[str]) -> bool:
    try:
        obj = __import__(module, fromlist=[chain[0]])
        for name in chain:
            obj = getattr(obj, name)
        return True
    except Exception:
        return False


def check() -> Dict[str, Any]:
    """Inspects the host and returns a structured report.

    Returns:
        ``{"ok", "qgis", "python", "gdal", "missing_required", "missing_optional",
        "capabilities", "messages"}``. ``ok`` is False only when something the
        plugin genuinely cannot work without is absent.
    """
    qv = qgis_version()
    py = sys.version_info[:3]
    messages: List[str] = []

    gdal_ver = "unknown"
    try:
        from osgeo import gdal
        gdal_ver = gdal.__version__
    except Exception:
        messages.append("GDAL's Python bindings are not importable; the plugin cannot run.")

    caps: Dict[str, bool] = {}
    missing_required: List[str] = []
    missing_optional: List[str] = []
    for key, label, module, chain, required in _CHECKS:
        present = _has(module, chain)
        caps[key] = present
        if present:
            continue
        (missing_required if required else missing_optional).append(label)

    if qv["int"] and _version_tuple(qv["int"])[:2] < MIN_QGIS:
        messages.append(
            "This QGIS is {}, older than the {}.{} this plugin is built for. "
            "Some tools may not work.".format(qv["text"], MIN_QGIS[0], MIN_QGIS[1]))
    if py < MIN_PYTHON:
        messages.append("Python {} is older than the {}.{} required.".format(
            ".".join(map(str, py)), MIN_PYTHON[0], MIN_PYTHON[1]))
    if missing_required:
        messages.append("Missing required capabilities: " + ", ".join(missing_required))
    if missing_optional:
        messages.append("Unavailable on this build (those controls are hidden): "
                        + ", ".join(missing_optional))

    return {
        "ok": not missing_required and gdal_ver != "unknown",
        "qgis": qv["text"],
        "qgis_int": qv["int"],
        "python": ".".join(map(str, py)),
        "gdal": gdal_ver,
        "capabilities": caps,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "messages": messages,
    }


def summary_line(report: Dict[str, Any] = None) -> str:
    r = report or check()
    base = "QGIS {}, Python {}, GDAL {}".format(r["qgis"], r["python"], r["gdal"])
    if r["missing_required"]:
        return base + " - MISSING: " + ", ".join(r["missing_required"])
    if r["missing_optional"]:
        return base + " - limited: " + ", ".join(r["missing_optional"])
    return base + " - all capabilities present"
