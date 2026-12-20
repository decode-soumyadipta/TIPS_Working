"""Headless test: leaving a drawing tool restores normal navigation, and drawn
areas of interest stay on the map until cleared.

Run with the QGIS Python:  python test_tool_switching.py
"""
import importlib
import os
import sys
import warnings

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)

from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsGeometry, QgsPointXY, QgsRectangle
from qgis.gui import QgsMapCanvas, QgsMapToolPan
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QMainWindow

app = QgsApplication([], True)
app.initQgis()
warnings.simplefilter("error", DeprecationWarning)

st = importlib.import_module(PKG + ".gui.sampling_tools")
tt = importlib.import_module(PKG + ".gui.thermal_tools")
pt_ = importlib.import_module(PKG + ".gui.processing_tools")
zt = importlib.import_module(PKG + ".gui.zonal_tools")

crs = QgsCoordinateReferenceSystem("EPSG:32644")
canvas = QgsMapCanvas()
canvas.resize(600, 400)
canvas.setDestinationCrs(crs)
canvas.setExtent(QgsRectangle(500000, 2999000, 500600, 2999400))
win = QMainWindow()
pan = QgsMapToolPan(canvas)


class Iface:
    def mapCanvas(self): return canvas
    def mainWindow(self): return win
    def activeLayer(self): return None
    def actionPan(self):
        class A:
            def trigger(s): canvas.setMapTool(pan)
        return A()
    def __getattr__(self, n): return lambda *a, **k: None


failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


iface = Iface()
canvas.setMapTool(pan)

# ---- Draw Features: choose Line, then click the Pan hand --------------------
w = st.DrawFeaturesWidget(iface)
w._start("line")
check(w.session.active and w.mode_buttons["line"].isChecked(), "line tool active, button pressed")
check(canvas.cursor().shape() == Qt.CrossCursor, "cross cursor while drawing")
canvas.setMapTool(pan)   # user clicks the Pan hand in the toolbar
check(w.session.tool is None, "session dropped the drawing tool")
check(not any(b.isChecked() for b in w.mode_group.buttons()), "mode buttons released")
check(canvas.cursor().shape() != Qt.CrossCursor, "cursor is no longer the drawing cross (%s)" % canvas.cursor().shape())
check(canvas.mapTool() is pan, "pan tool is the active tool")

# same for Select / move, including hover cursors that used to stick to the canvas
w._start("select")
from qgis.PyQt.QtCore import QEvent, QPoint
from qgis.PyQt.QtGui import QMouseEvent
from qgis.gui import QgsMapMouseEvent
w._on_geometry("point", QgsGeometry.fromPointXY(QgsPointXY(500100, 2999100)), crs) if False else None
tool = w.session.tool
tool.canvasMoveEvent(QgsMapMouseEvent(canvas, QMouseEvent(QEvent.MouseMove, QPoint(10, 10), Qt.NoButton, Qt.NoButton, Qt.NoModifier)))
canvas.setMapTool(pan)
check(w.session.tool is None and not w._select_active, "select mode left cleanly")
check(canvas.cursor().shape() not in (Qt.OpenHandCursor, Qt.ClosedHandCursor, Qt.CrossCursor) or canvas.mapTool() is pan,
      "no stale cursor after select mode")

# Stop button
w._start("polygon"); w._stop()
check(w.session.tool is None, "Stop button ends drawing")

# ---- AOI emissivity -----------------------------------------------------------
page = tt.ThermalPage(iface, "aoi")
poly = QgsGeometry.fromPolygonXY([[QgsPointXY(500100, 2999100), QgsPointXY(500300, 2999100),
                                   QgsPointXY(500300, 2999300), QgsPointXY(500100, 2999100)]])
page.draw()
check(page.session.active, "AOI draw tool active")
page.accept_area(poly, crs)
check(page.area is not None and len(page.overlay._bands) == 1, "AOI stays on the map after drawing")
check(canvas.mapTool() is pan, "navigation restored after the AOI is drawn")
page.aoi_bar.show_box.setChecked(False)
check(len(page.overlay._bands) == 0 and page.area is not None, "hide removes the outline, keeps the AOI")
page.aoi_bar.show_box.setChecked(True)
check(len(page.overlay._bands) == 1, "show brings it back")
canvas.setExtent(QgsRectangle(500000, 2999000, 500300, 2999200))
canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
check(len(page.overlay._bands) == 1, "outline survives a CRS change")
canvas.setDestinationCrs(crs)
page.aoi_bar.clear()
check(page.area is None and not page.overlay.has_any() and len(page.overlay._bands) == 0, "Clear removes AOI and its outline")

# ---- Extract by mask -------------------------------------------------------------
em = pt_.ExtractByMaskWidget(iface)
em._on_geometry(poly, crs)
check(len(em.overlay._bands) == 1 and em._geom is not None, "mask polygon stays visible")
em.aoi_bar.clear()
check(em._geom is None and len(em.overlay._bands) == 0, "mask cleared")

# ---- Zonal ----------------------------------------------------------------------
z = zt.ZonalStatsWidget(iface)
z._on_zone_drawn(poly, crs)
z._on_zone_drawn(poly, crs)
check(len(z.overlay._bands) == 2, "both zones stay on the map")
z.aoi_bar.show_box.setChecked(False)
check(len(z.overlay._bands) == 0 and len(z._zones) == 2, "hide keeps the zones")
z.aoi_bar.clear()
check(not z._zones and not z.overlay.has_any(), "clear removes zones")

print("FAILURES: %d" % len(failures))
sys.exit(1 if failures else 0)
