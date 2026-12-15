"""
TIPS Canvas Tools
=================

Self-contained map tools for everything TIPS draws or picks on the map canvas.

These deliberately do not use QGIS's digitising actions (Add Feature, Vertex
Tool, Select, ...). Those depend on the active layer, its edit state and the
user's snapping and toolbar configuration, so a TIPS workflow built on them
behaves differently on every installation and breaks as soon as another layer
is selected. TIPS tools depend only on the map canvas itself.

Interaction (consistent across all geometry tools)
--------------------------------------------------
* Left click          add a vertex (point tool: place the point)
* Mouse move          live preview
* Right click / double click   finish the line or polygon
* Backspace           remove the last vertex
* Esc                 cancel the current geometry
* Rectangle           press, drag, release
* Arrow               drawn like a line; the head is at the last vertex
* Text                click once to place the label
"""

from __future__ import annotations

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsWkbTypes,
)
from qgis.gui import QgsMapTool, QgsRubberBand, QgsVertexMarker

ACCENT = QColor(179, 157, 255)
ACCENT_FILL = QColor(179, 157, 255, 50)


def to_crs(geom: QgsGeometry, src_crs, dst_crs) -> QgsGeometry:
    """Returns a copy of ``geom`` transformed from ``src_crs`` to ``dst_crs``."""
    g = QgsGeometry(geom)
    if src_crs is not None and dst_crs is not None and src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
        g.transform(QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()))
    return g


class GeometryDrawTool(QgsMapTool):
    """Draws a point, line, polygon or rectangle and emits it in canvas CRS.

    Signals:
        geometry_finished(QgsGeometry, QgsCoordinateReferenceSystem)
        cancelled()
    """

    geometry_finished = pyqtSignal(object, object)
    cancelled = pyqtSignal()

    POINT, LINE, POLYGON, RECTANGLE = "point", "line", "polygon", "rectangle"
    #: Arrow draws like a line (head at the last vertex); text places a point.
    ARROW, TEXT = "arrow", "text"

    def __init__(self, canvas, mode: str = "polygon", color: QColor = ACCENT):
        super().__init__(canvas)
        self.canvas = canvas
        self.mode = mode
        self.color = QColor(color)
        self.setCursor(QCursor(Qt.CrossCursor))
        self._points = []
        self._rect_start = None
        self._band = None
        self._markers = []
        self._reset_band()

    # ── Rubber band handling ────────────────────────────────────────────────

    def _is_line(self):
        return self.mode in (self.LINE, self.ARROW)

    def _is_point(self):
        return self.mode in (self.POINT, self.TEXT)

    def _geom_type(self):
        if self._is_line():
            return QgsWkbTypes.LineGeometry
        if self._is_point():
            return QgsWkbTypes.PointGeometry
        return QgsWkbTypes.PolygonGeometry

    def _reset_band(self):
        if self._band is None:
            self._band = QgsRubberBand(self.canvas, self._geom_type())
        else:
            self._band.reset(self._geom_type())
        fill = QColor(self.color)
        fill.setAlpha(45)
        self._band.setColor(fill if self.mode in (self.POLYGON, self.RECTANGLE) else self.color)
        self._band.setStrokeColor(self.color)
        self._band.setWidth(2)
        for m in self._markers:
            self.canvas.scene().removeItem(m)
        self._markers = []

    def _add_marker(self, pt):
        m = QgsVertexMarker(self.canvas)
        m.setCenter(pt)
        m.setIconType(QgsVertexMarker.ICON_BOX)
        m.setIconSize(6)
        m.setPenWidth(1)
        m.setColor(self.color)
        self._markers.append(m)

    def _preview(self, cursor_pt=None):
        self._band.reset(self._geom_type())
        pts = list(self._points)
        if cursor_pt is not None:
            pts.append(cursor_pt)
        for i, p in enumerate(pts):
            self._band.addPoint(p, i == len(pts) - 1)

    # ── Events ──────────────────────────────────────────────────────────────

    def canvasPressEvent(self, e):
        if self.mode == self.RECTANGLE and e.button() == Qt.LeftButton:
            self._rect_start = self.toMapCoordinates(e.pos())

    def canvasMoveEvent(self, e):
        pt = self.toMapCoordinates(e.pos())
        if self.mode == self.RECTANGLE:
            if self._rect_start is not None:
                self._band.setToGeometry(QgsGeometry.fromRect(QgsRectangle(self._rect_start, pt)), None)
            return
        if self._points and (self._is_line() or self.mode == self.POLYGON):
            self._preview(pt)

    def canvasReleaseEvent(self, e):
        pt = self.toMapCoordinates(e.pos())
        if self.mode == self.RECTANGLE:
            if e.button() == Qt.LeftButton and self._rect_start is not None:
                rect = QgsRectangle(self._rect_start, pt)
                self._rect_start = None
                if rect.width() > 0 and rect.height() > 0:
                    self._emit(QgsGeometry.fromRect(rect))
                else:
                    self._reset_band()
            return

        if self._is_point():
            if e.button() == Qt.LeftButton:
                self._emit(QgsGeometry.fromPointXY(pt))
            return

        if e.button() == Qt.LeftButton:
            self._points.append(pt)
            self._add_marker(pt)
            self._preview()
        elif e.button() == Qt.RightButton:
            self._finish()

    def canvasDoubleClickEvent(self, e):
        # The second click of the double click already added a vertex.
        self._finish()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self._points = []
            self._rect_start = None
            self._reset_band()
            self.cancelled.emit()
        elif e.key() in (Qt.Key_Backspace, Qt.Key_Delete) and self._points:
            self._points.pop()
            if self._markers:
                self.canvas.scene().removeItem(self._markers.pop())
            self._preview()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._finish()

    # ── Completion ──────────────────────────────────────────────────────────

    def _dedupe(self):
        out = []
        for p in self._points:
            if not out or out[-1] != p:
                out.append(p)
        return out

    def _finish(self):
        pts = self._dedupe()
        if self._is_line() and len(pts) >= 2:
            self._emit(QgsGeometry.fromPolylineXY(pts))
        elif self.mode == self.POLYGON and len(pts) >= 3:
            geom = QgsGeometry.fromPolygonXY([pts + [pts[0]]])
            if not geom.isGeosValid():
                geom = geom.makeValid()
            self._emit(geom)
        # Too few vertices: keep drawing rather than silently discarding.

    def _emit(self, geom):
        crs = self.canvas.mapSettings().destinationCrs()
        self._points = []
        self._reset_band()
        self.geometry_finished.emit(geom, crs)

    def clear(self):
        self._points = []
        self._rect_start = None
        self._reset_band()

    def deactivate(self):
        self.clear()
        super().deactivate()

    def remove_graphics(self):
        self.clear()
        if self._band is not None:
            self.canvas.scene().removeItem(self._band)
            self._band = None


class ClickTool(QgsMapTool):
    """Emits single left clicks in canvas CRS (feature picking, sampling)."""

    clicked = pyqtSignal(object, object)   # QgsPointXY, QgsCoordinateReferenceSystem

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.setCursor(QCursor(Qt.CrossCursor))

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self.toMapCoordinates(e.pos()), self.canvas.mapSettings().destinationCrs())


class CanvasToolSession:
    """Activates a TIPS map tool and restores whatever tool was active before.

    Restoring the previous tool -- rather than leaving TIPS's tool installed --
    is what keeps the canvas navigable after a TIPS interaction finishes.
    """

    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self._previous = None
        self.tool = None

    def start(self, tool):
        self.stop()
        current = self.canvas.mapTool()
        if current is not None and not isinstance(current, (GeometryDrawTool, ClickTool)):
            self._previous = current
        self.tool = tool
        self.canvas.setMapTool(tool)

    def stop(self):
        tool = self.tool
        self.tool = None
        if tool is not None:
            if self.canvas.mapTool() is tool:
                self.canvas.unsetMapTool(tool)
            if hasattr(tool, "remove_graphics"):
                tool.remove_graphics()
        if self._previous is not None:
            try:
                self.canvas.setMapTool(self._previous)
            except RuntimeError:
                pass
            self._previous = None
        elif tool is not None:
            try:
                self.iface.actionPan().trigger()
            except Exception:
                pass

    @property
    def active(self):
        return self.tool is not None and self.canvas.mapTool() is self.tool
