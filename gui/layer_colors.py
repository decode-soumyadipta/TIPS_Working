"""
TIPS Layer Colour Lookup
========================

Answers one question: *what colour is this raster value being drawn in right
now?*

It matters wherever a panel asks the analyst to reason about classes they can
see on the map. A remap table that lists "value 3, 41,282 pixels" and nothing
else makes the reader cross-reference the legend by eye; showing the swatch the
map is actually using removes that step, and removes the mistakes that come
with it.

The layer's own renderer is consulted first, because that is what is on screen.
Only if it cannot answer does this fall back to the colour table stored in the
file, which is what the raster would look like if loaded fresh.
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsMultiBandColorRenderer, QgsPalettedRasterRenderer, QgsRasterLayer,
    QgsSingleBandGrayRenderer, QgsSingleBandPseudoColorRenderer,
)


def file_color_table(path: str) -> Dict[int, Tuple[int, int, int]]:
    """Colour table stored inside the raster, as ``{value: (r, g, b)}``."""
    out: Dict[int, Tuple[int, int, int]] = {}
    try:
        from osgeo import gdal
        ds = gdal.Open(str(path).split("|")[0])
        if ds is None:
            return out
        # Category names and colour tables live in the sidecar, which GDAL reads
        # lazily; touching the geotransform first guarantees they are loaded.
        ds.GetGeoTransform()
        band = ds.GetRasterBand(1)
        ct = band.GetRasterColorTable()
        if ct is not None:
            for i in range(ct.GetCount()):
                e = ct.GetColorEntry(i)
                if e is not None:
                    out[i] = (int(e[0]), int(e[1]), int(e[2]))
        ds = None
    except Exception:
        return {}
    return out


def renderer_color(layer: QgsRasterLayer, value: float) -> Optional[QColor]:
    """Colour the layer's current renderer gives this value, if it can say."""
    try:
        renderer = layer.renderer()
    except Exception:
        return None
    if renderer is None:
        return None

    if isinstance(renderer, QgsPalettedRasterRenderer):
        for cls in renderer.classes():
            if abs(float(cls.value) - float(value)) < 1e-9:
                return QColor(cls.color)
        return None

    if isinstance(renderer, QgsSingleBandPseudoColorRenderer):
        try:
            shader = renderer.shader()
            fn = shader.rasterShaderFunction() if shader else None
            if fn is None:
                return None
            res = fn.shade(float(value))
            # shade() returns (ok, r, g, b, a) on this API generation.
            if res and res[0]:
                return QColor(int(res[1]), int(res[2]), int(res[3]))
        except Exception:
            return None
        return None

    if isinstance(renderer, QgsSingleBandGrayRenderer):
        try:
            enh = renderer.contrastEnhancement()
            if enh is None:
                return None
            lo, hi = float(enh.minimumValue()), float(enh.maximumValue())
            if hi == lo:
                return None
            t = (float(value) - lo) / (hi - lo)
            t = max(0.0, min(1.0, t))
            # Honour a black-hot/white-hot inversion expressed as a flipped range.
            g = int(round(t * 255))
            return QColor(g, g, g)
        except Exception:
            return None

    if isinstance(renderer, QgsMultiBandColorRenderer):
        return None
    return None


def class_swatches(layer: QgsRasterLayer, values) -> Dict[float, QColor]:
    """Best-known colour for each value: renderer first, then the file."""
    out: Dict[float, QColor] = {}
    table = None
    for v in values:
        c = renderer_color(layer, v) if layer is not None else None
        if c is None:
            if table is None:
                src = layer.source().split("|")[0] if layer is not None else ""
                table = file_color_table(src) if src else {}
            rgb = table.get(int(v)) if float(v).is_integer() else None
            if rgb:
                c = QColor(*rgb)
        if c is not None:
            out[float(v)] = c
    return out


def class_labels(layer: QgsRasterLayer) -> Dict[float, str]:
    """Class labels the layer's legend is using, as ``{value: label}``.

    Category names are not a native GeoTIFF tag, so a classified raster often
    carries its labels only in the renderer. Reading them from there means the
    remap table can name a class even when the file itself cannot.
    """
    out: Dict[float, str] = {}
    try:
        renderer = layer.renderer()
    except Exception:
        return out
    if isinstance(renderer, QgsPalettedRasterRenderer):
        for cls in renderer.classes():
            label = (cls.label or "").strip()
            if label:
                out[float(cls.value)] = label
    return out


def readable_text_color(bg: QColor) -> QColor:
    """Black or white, whichever stays legible on this background.

    Uses relative luminance rather than plain brightness, so a saturated colour
    such as pure green is correctly treated as light.
    """
    r, g, b = bg.redF(), bg.greenF(), bg.blueF()
    def _lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    lum = 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)
    return QColor(20, 20, 24) if lum > 0.45 else QColor(245, 245, 250)
