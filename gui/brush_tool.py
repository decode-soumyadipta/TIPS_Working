"""
TIPS Brush Map Tool
===================

A round brush for painting directly into a mask raster.

Like every other TIPS canvas tool this depends only on the map canvas, not on
QGIS's digitising toolbar, the active layer or the user's snapping settings, so
it behaves the same on every installation.

Interaction
-----------
* Press and drag    paint a stroke
* Release           apply the stroke
* Wheel             grow or shrink the brush
* Esc               abandon the stroke in progress
"""

from __future__ import annotations

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.core import QgsGeometry, QgsPointXY, QgsWkbTypes
from qgis.gui import QgsMapTool, QgsRubberBand

PAINT_COLOUR = QColor(179, 157, 255)
ERASE_COLOUR = QColor(241, 97, 93)


class BrushMapTool(QgsMapTool):
    """Paints a round-capped stroke and emits it in canvas CRS.

    Signals:
        stroke_finished(list_of_QgsPointXY, QgsCoordinateReferenceSystem)
        radius_changed(float)  -- emitted when the wheel resizes the brush
    """

    stroke_finished = pyqtSignal(object, object)
    radius_changed = pyqtSignal(float)

    def __init__(self, canvas, radius_map_units: float, erase: bool = False):
        super().__init__(canvas)
        self.canvas = canvas
        self.erase = bool(erase)
        self._radius = max(1e-9, float(radius_map_units))
        self._points = []
        self._painting = False
        colour = ERASE_COLOUR if self.erase else PAINT_COLOUR

        # Outline of the brush, following the cursor.
        self._cursor_band = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self._cursor_band.setStrokeColor(colour)
        self._cursor_band.setFillColor(QColor(colour.red(), colour.green(), colour.blue(), 28))
        self._cursor_band.setWidth(1)

        # The stroke laid down so far, drawn at its true width so what you see
        # is what will be painted.
        self._stroke_band = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self._stroke_band.setStrokeColor(colour)
        self._stroke_band.setFillColor(QColor(colour.red(), colour.green(), colour.blue(), 70))
        self._stroke_band.setWidth(1)

        self.setCursor(QCursor(Qt.CrossCursor))

    # ── Brush size ──────────────────────────────────────────────────────────

    def set_radius(self, radius_map_units: float):
        self._radius = max(1e-9, float(radius_map_units))

    def radius(self) -> float:
        return self._radius

    # ── Canvas events ───────────────────────────────────────────────────────

    def _map_point(self, event) -> QgsPointXY:
        return self.toMapCoordinates(event.pos())

    def _show_cursor(self, pt: QgsPointXY):
        circle = QgsGeometry.fromPointXY(pt).buffer(self._radius, 24)
        self._cursor_band.setToGeometry(circle, None)

    def _show_stroke(self):
        if not self._points:
            return
        if len(self._points) == 1:
            g = QgsGeometry.fromPointXY(self._points[0]).buffer(self._radius, 16)
        else:
            g = QgsGeometry.fromPolylineXY(self._points).buffer(self._radius, 16)
        self._stroke_band.setToGeometry(g, None)

    def canvasPressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self._painting = True
        self._points = [self._map_point(event)]
        self._show_stroke()

    def canvasMoveEvent(self, event):
        pt = self._map_point(event)
        self._show_cursor(pt)
        if not self._painting:
            return
        # Skip points the brush already covers: they add nothing to the shape
        # and would make the preview geometry needlessly heavy on a slow drag.
        last = self._points[-1]
        if last.distance(pt) < self._radius * 0.25:
            return
        self._points.append(pt)
        self._show_stroke()

    def canvasReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self._painting:
            return
        self._painting = False
        pt = self._map_point(event)
        if not self._points or self._points[-1].distance(pt) > 0:
            self._points.append(pt)
        points = list(self._points)
        self._points = []
        self._stroke_band.reset(QgsWkbTypes.PolygonGeometry)
        if points:
            self.stroke_finished.emit(points, self.canvas.mapSettings().destinationCrs())

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            return
        self._radius = max(1e-9, self._radius * (1.15 ** (delta / 120.0)))
        self.radius_changed.emit(self._radius)
        self._show_cursor(self.toMapCoordinates(event.pos()))
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self._painting:
            self._painting = False
            self._points = []
            self._stroke_band.reset(QgsWkbTypes.PolygonGeometry)
            event.accept()

    def deactivate(self):
        self._painting = False
        self._points = []
        for band in (self._cursor_band, self._stroke_band):
            try:
                band.reset(QgsWkbTypes.PolygonGeometry)
            except RuntimeError:
                pass
        super().deactivate()
