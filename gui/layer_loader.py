"""
TIPS Layer Loader
=================

Adds tool results to the Layers panel with appropriate styling.

``same_style_as`` copies the *renderer* of an input layer onto the result, so a
calculator or extraction output that keeps original temperatures is displayed
with the input palette fitted to the actual output extrema.
"""

from __future__ import annotations
try:
    from .ranges import stats_for, fit_legend
    from .layer_combo import layer_kind, KIND_STYLE, THERMAL
    from ..core.units import ensure_label
except ImportError:
    from gui.ranges import stats_for, fit_legend
    from gui.layer_combo import layer_kind, KIND_STYLE, THERMAL
    from core.units import ensure_label


import os

from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsCategorizedSymbolRenderer, QgsFillSymbol, QgsLineSymbol, QgsMarkerSymbol,
    QgsPalettedRasterRenderer, QgsProject, QgsRasterLayer, QgsRendererCategory,
    QgsSingleBandPseudoColorRenderer, QgsSingleSymbolRenderer, QgsVectorLayer, QgsWkbTypes,
    QgsColorRampShader, QgsRasterShader, QgsGraduatedSymbolRenderer, QgsRendererRange,
)


def _alive(layer):
    try:
        return layer is not None and layer.isValid()
    except RuntimeError:
        return False


class LayerLoader(object):
    def __init__(self, iface):
        self.iface = iface

    # ── Rasters ─────────────────────────────────────────────────────────────

    def add_raster(self, path, name=None, same_style_as=None, paletted=None, ramp_stops=None,
                   zoom=False, replace=True):
        """Loads a raster.

        Args:
            same_style_as: Layer whose renderer is cloned onto the result.
            paletted: ``{value: (name, (r, g, b))}`` categorical legend.
            ramp_stops: ``[(value, (r, g, b), label), ...]`` continuous ramp.
        """
        if not path or not os.path.exists(path):
            return None
        name = name or os.path.splitext(os.path.basename(path))[0]
        try:
            ensure_label(path)
        except Exception:
            pass
        layer = QgsRasterLayer(path, name)
        if not layer.isValid():
            return None

        if _alive(same_style_as) and same_style_as.renderer() is not None:
            r = same_style_as.renderer().clone()
            layer.setRenderer(r)
        elif paletted:
            classes = [QgsPalettedRasterRenderer.Class(int(v), QColor(*rgb), str(lbl))
                       for v, (lbl, rgb) in sorted(paletted.items())]
            layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, classes))
        elif ramp_stops:
            fn = QgsColorRampShader(ramp_stops[0][0], ramp_stops[-1][0])
            fn.setColorRampType(QgsColorRampShader.Interpolated)
            fn.setColorRampItemList([QgsColorRampShader.ColorRampItem(v, QColor(*rgb), lbl)
                                     for v, rgb, lbl in ramp_stops])
            shader = QgsRasterShader()
            shader.setRasterShaderFunction(fn)
            layer.setRenderer(QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader))

        if isinstance(layer, QgsRasterLayer) and layer.bandCount() == 1 and not paletted and not ramp_stops:
            fit_legend(layer)
        return self._add(layer, replace, zoom)

    # ── Vectors ─────────────────────────────────────────────────────────────

    def add_vector(self, path_or_layer, name=None, color="179,157,255,255", outline_only=True,
                   zoom=False, replace=True):
        if isinstance(path_or_layer, QgsVectorLayer):
            layer = path_or_layer
        else:
            if not path_or_layer or not os.path.exists(str(path_or_layer).split("|")[0]):
                return None
            name = name or os.path.splitext(os.path.basename(str(path_or_layer)))[0]
            layer = QgsVectorLayer(str(path_or_layer), name, "ogr")
        if not layer.isValid():
            return None
        gtype = layer.geometryType()
        if gtype == QgsWkbTypes.PolygonGeometry:
            props = {"outline_color": color, "outline_width": "0.5"}
            props["style"] = "no" if outline_only else "solid"
            if not outline_only:
                props["color"] = color
            layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(props)))
        elif gtype == QgsWkbTypes.LineGeometry:
            layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple(
                {"line_color": color, "line_width": "0.6"})))
        elif gtype == QgsWkbTypes.PointGeometry:
            layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
                {"name": "circle", "color": color, "outline_color": "20,20,24,255", "size": "2.2"})))
        return self._add(layer, replace, zoom)

    def style_points_unique(self, layer, field, palette):
        """Categorised point symbology: one distinct colour per value."""
        cats = []
        values = sorted({f[field] for f in layer.getFeatures()}, key=lambda v: (str(type(v)), v))
        for i, v in enumerate(values):
            rgb = palette[i % len(palette)]
            sym = QgsMarkerSymbol.createSimple({"name": "circle", "color": "{},{},{},255".format(*rgb),
                                                "outline_color": "15,15,18,255", "size": "3.0"})
            cats.append(QgsRendererCategory(v, sym, str(v)))
        layer.setRenderer(QgsCategorizedSymbolRenderer(field, cats))
        layer.triggerRepaint()

    def style_points_graduated(self, layer, field, stops):
        """Graduated point colours by value (e.g. temperature)."""
        vals = [f[field] for f in layer.getFeatures() if f[field] is not None]
        if not vals:
            return
        lo, hi = min(vals), max(vals)
        n = len(stops)
        ranges = []
        for i in range(n):
            a = lo + (hi - lo) * i / n
            b = lo + (hi - lo) * (i + 1) / n
            sym = QgsMarkerSymbol.createSimple({"name": "circle", "color": "{},{},{},255".format(*stops[i]),
                                                "outline_color": "15,15,18,255", "size": "3.0"})
            ranges.append(QgsRendererRange(a, b, sym, "{:.2f} - {:.2f}".format(a, b)))
        layer.setRenderer(QgsGraduatedSymbolRenderer(field, ranges))
        layer.triggerRepaint()

    # ── Common ──────────────────────────────────────────────────────────────

    @staticmethod
    def _group_for(layer):
        """Layers-panel group for an EO (multiband) or thermal raster, created on first use, so the
        two kinds are never mixed up. Anything else stays where QGIS puts it."""
        try:
            kind = layer_kind(layer)
            if kind not in KIND_STYLE:
                return None
            name = KIND_STYLE[kind][1]
            root = QgsProject.instance().layerTreeRoot()
            return root.findGroup(name) or root.insertGroup(0, name)
        except Exception:
            return None

    @staticmethod
    def _default_style(layer):
        """A thermal image is shown in the SatVu default colour scheme the moment it is loaded."""
        try:
            if layer_kind(layer) == THERMAL:
                try:
                    from .color_ramp_widget import apply_default_style
                except ImportError:
                    from gui.color_ramp_widget import apply_default_style
                apply_default_style(layer)
        except Exception:
            pass

    def _add(self, layer, replace, zoom):
        project = QgsProject.instance()
        if replace:
            for old in project.mapLayersByName(layer.name()):
                if old.id() != layer.id():
                    project.removeMapLayer(old.id())
        if project.mapLayer(layer.id()) is None:
            self._default_style(layer)
            group = self._group_for(layer)
            if group is None:
                project.addMapLayer(layer)
            else:
                project.addMapLayer(layer, False)
                group.insertLayer(0, layer)
        if self.iface is not None:
            try:
                self.iface.setActiveLayer(layer)
                if zoom:
                    self.iface.zoomToActiveLayer()
            except Exception:
                pass
        return layer

    def info(self, text):
        if self.iface is not None:
            self.iface.messageBar().pushSuccess("TIPS", text)

    def warning(self, text):
        if self.iface is not None:
            self.iface.messageBar().pushWarning("TIPS", text)
