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


class SelectMoveTool(QgsMapTool):
    """Click a drawing to select it; drag it to move it; Delete removes it.

    The tool knows nothing about layers. A ``host`` supplies the three things it
    needs, all in canvas CRS: ``hit(point, tolerance) -> key | None``,
    ``preview_geometry(key, dx, dy) -> QgsGeometry`` for the live ghost while
    dragging, and ``move(key, dx, dy)`` which commits the move.

    Signals:
        selected(object)   key of the clicked drawing, or None for empty map
        delete_requested() the Delete / Backspace key was pressed
    """

    selected = pyqtSignal(object)
    delete_requested = pyqtSignal()

    CLICK_PIXELS = 9
    DRAG_PIXELS = 4

    def __init__(self, canvas, host):
        super().__init__(canvas)
        self.canvas = canvas
        self.host = host
        self.setCursor(QCursor(Qt.ArrowCursor))
        self._key = None
        self._press = None        # canvas point where the drag started
        self._press_px = None
        self._dragging = False
        self._ghost = None

    def _clear_ghost(self):
        if self._ghost is not None:
            self.canvas.scene().removeItem(self._ghost)
            self._ghost = None

    def _tolerance(self):
        return self.CLICK_PIXELS * self.canvas.mapUnitsPerPixel()

    def canvasPressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pt = self.toMapCoordinates(e.pos())
        key = self.host.hit(pt, self._tolerance())
        self.selected.emit(key)
        self._key = key
        self._press, self._press_px, self._dragging = pt, e.pos(), False
        if key is not None:
            self.setCursor(QCursor(Qt.ClosedHandCursor))

    def canvasMoveEvent(self, e):
        if self._key is None or self._press is None:
            hover = self.host.hit(self.toMapCoordinates(e.pos()), self._tolerance())
            self.setCursor(QCursor(Qt.OpenHandCursor if hover is not None else Qt.ArrowCursor))
            return
        if not self._dragging and (e.pos() - self._press_px).manhattanLength() >= self.DRAG_PIXELS:
            self._dragging = True
        if self._dragging:
            pt = self.toMapCoordinates(e.pos())
            geom = self.host.preview_geometry(self._key, pt.x() - self._press.x(), pt.y() - self._press.y())
            if geom is not None:
                if self._ghost is None:
                    self._ghost = QgsRubberBand(self.canvas, geom.type())
                    self._ghost.setColor(QColor(233, 176, 78, 200))
                    self._ghost.setFillColor(QColor(233, 176, 78, 60))
                    self._ghost.setWidth(2)
                self._ghost.setToGeometry(geom, QgsCoordinateReferenceSystem())

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self._key is not None and self._dragging and self._press is not None:
            pt = self.toMapCoordinates(e.pos())
            self.host.move(self._key, pt.x() - self._press.x(), pt.y() - self._press.y())
        self._clear_ghost()
        self._key, self._press, self._dragging = None, None, False
        self.setCursor(QCursor(Qt.ArrowCursor))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_requested.emit()
            e.accept()
        elif e.key() == Qt.Key_Escape:
            self._clear_ghost()
            self._key, self._press, self._dragging = None, None, False
            self.selected.emit(None)
            e.accept()

    def deactivate(self):
        self._clear_ghost()
        super().deactivate()

    def remove_graphics(self):
        self._clear_ghost()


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
        self.on_external_stop = None      # called when the user picks another tool (Pan, Zoom, ...)
        self._connected = False

    def _tool_changed(self, new, old=None):
        """The user chose another map tool: drop ours without taking the canvas back."""
        tool = self.tool
        if tool is None or new is tool:
            return
        self.tool = None
        self._previous = None
        if hasattr(tool, "remove_graphics"):
            tool.remove_graphics()
        if self.on_external_stop:
            self.on_external_stop()

    def start(self, tool):
        self.stop()
        if not self._connected:
            try:
                self.canvas.mapToolSet.connect(self._tool_changed)
                self._connected = True
            except Exception:
                pass
        current = self.canvas.mapTool()
        if current is not None and not isinstance(current, (GeometryDrawTool, ClickTool, SelectMoveTool)):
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
