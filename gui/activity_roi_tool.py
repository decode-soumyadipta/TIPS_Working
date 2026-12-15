"""
TIPS Interactive ROI Bounding Box Map Tool
Allows users to drag a rectangular Region of Interest (ROI) bounding box
directly on the QGIS canvas to focus activity mask extraction exclusively
on targeted industrial plants, facilities, or chimneys.
Supports automatic clearing on new draws, coordinate transforms, and visibility toggling.
"""

import math
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QCursor, QColor
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.core import (
    QgsWkbTypes,
    QgsPointXY,
    QgsRectangle,
    QgsGeometry,
    QgsCoordinateTransform,
    QgsProject,
    QgsRasterLayer
)


class ActivityRoiMapTool(QgsMapTool):
    """
    QGIS Canvas Map tool to interactively draw a rectangular bounding box (ROI).
    Reprojects canvas coordinates to layer CRS and emits (bbox_list, rect_canvas, area_sqm).
    """
    roi_selected = pyqtSignal(list, object, float)  # ([min_x, min_y, max_x, max_y], rect_canvas, area_sqm)
    error_occurred = pyqtSignal(str)

    def __init__(self, canvas, get_active_raster_func):
        super().__init__(canvas)
        self.canvas = canvas
        self.get_raster = get_active_raster_func
        self.setCursor(QCursor(Qt.CrossCursor))

        # Semi-transparent cyan rectangle with high-contrast border
        self.rubber_band = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self.rubber_band.setColor(QColor(6, 182, 212, 45))        # Cyan fill
        self.rubber_band.setStrokeColor(QColor(6, 182, 212, 235))  # Vivid Cyan border
        self.rubber_band.setWidth(2)

        self.is_drawing = False
        self.start_point = None
        self._current_geom = None
        self._is_visible = True

    def canvasPressEvent(self, event):
        if event.button() == Qt.LeftButton:
            # Erase any previous ROI as soon as a new one is started
            self.rubber_band.reset(QgsWkbTypes.PolygonGeometry)
            self._current_geom = None
            self.start_point = self.toMapCoordinates(event.pos())
            self.is_drawing = True

    def canvasMoveEvent(self, event):
        if self.is_drawing and self.start_point:
            curr_pt = self.toMapCoordinates(event.pos())
            rect = QgsRectangle(self.start_point, curr_pt)
            geom = QgsGeometry.fromRect(rect)
            self.rubber_band.setToGeometry(geom, None)
            self.rubber_band.show()

    def canvasReleaseEvent(self, event):
        if self.is_drawing and event.button() == Qt.LeftButton:
            end_point = self.toMapCoordinates(event.pos())
            self.is_drawing = False

            if not self.start_point:
                return

            rect_canvas = QgsRectangle(self.start_point, end_point)
            if rect_canvas.width() < 1e-6 or rect_canvas.height() < 1e-6:
                self.rubber_band.reset(QgsWkbTypes.PolygonGeometry)
                self._current_geom = None
                return

            # Keep geometry stored for visibility toggling
            self._current_geom = QgsGeometry.fromRect(rect_canvas)
            self.rubber_band.setToGeometry(self._current_geom, None)
            if self._is_visible:
                self.rubber_band.show()
            else:
                self.rubber_band.hide()

            # Reproject canvas rectangle to the target thermal layer CRS
            layer = self.get_raster()
            if not layer or not isinstance(layer, QgsRasterLayer) or not layer.isValid():
                self.error_occurred.emit("Please select a valid thermal raster layer first.")
                self.rubber_band.reset(QgsWkbTypes.PolygonGeometry)
                self._current_geom = None
                return

            canvas_crs = self.canvas.mapSettings().destinationCrs()
            layer_crs = layer.crs()

            if canvas_crs.isValid() and layer_crs.isValid() and canvas_crs != layer_crs:
                try:
                    tr = QgsCoordinateTransform(canvas_crs, layer_crs, QgsProject.instance())
                    rect_layer = tr.transformBoundingBox(rect_canvas)
                except Exception:
                    rect_layer = rect_canvas
            else:
                rect_layer = rect_canvas

            min_x = min(rect_layer.xMinimum(), rect_layer.xMaximum())
            max_x = max(rect_layer.xMinimum(), rect_layer.xMaximum())
            min_y = min(rect_layer.yMinimum(), rect_layer.yMaximum())
            max_y = max(rect_layer.yMinimum(), rect_layer.yMaximum())

            area_sqm = abs((max_x - min_x) * (max_y - min_y))
            bbox = [round(min_x, 4), round(min_y, 4), round(max_x, 4), round(max_y, 4)]

            self.roi_selected.emit(bbox, rect_canvas, float(area_sqm))

    def set_roi_visible(self, visible: bool):
        """Toggles the visibility of the ROI bounding box rectangle on the map canvas."""
        self._is_visible = bool(visible)
        if self._current_geom:
            if self._is_visible:
                self.rubber_band.setToGeometry(self._current_geom, None)
                self.rubber_band.show()
            else:
                self.rubber_band.hide()

    def clear_rubberband(self):
        self._current_geom = None
        if self.rubber_band:
            self.rubber_band.reset(QgsWkbTypes.PolygonGeometry)

    def deactivate(self):
        self.is_drawing = False
        self.start_point = None
        super().deactivate()
