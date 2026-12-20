"""Headless test: select, move, resize, recolour, edit and delete drawings.

Run with the QGIS Python:  python test_draw_select.py
"""
import importlib
import os
import sys
import warnings

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsGeometry, QgsPointXY,
                       QgsRectangle)
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QMainWindow

app = QgsApplication([], True)
app.initQgis()
warnings.simplefilter("error", DeprecationWarning)

st = importlib.import_module(PKG + ".gui.sampling_tools")
ct = importlib.import_module(PKG + ".gui.canvas_tools")

crs = QgsCoordinateReferenceSystem("EPSG:32644")
canvas = QgsMapCanvas()
canvas.resize(600, 400)
canvas.setDestinationCrs(crs)
canvas.setExtent(QgsRectangle(500000, 2999000, 500600, 2999400))
win = QMainWindow()


class Iface:
    def mapCanvas(self): return canvas
    def mainWindow(self): return win
    def activeLayer(self): return None
    def actionPan(self):
        class A:
            def trigger(self): pass
        return A()
    def __getattr__(self, n): return lambda *a, **k: None


failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


w = st.DrawFeaturesWidget(Iface())
P = QgsPointXY
shapes = {
    "point": QgsGeometry.fromPointXY(P(500100, 2999100)),
    "line": QgsGeometry.fromPolylineXY([P(500200, 2999100), P(500300, 2999200)]),
    "polygon": QgsGeometry.fromPolygonXY([[P(500350, 2999050), P(500550, 2999050), P(500550, 2999250), P(500350, 2999050)]]),
    "arrow": QgsGeometry.fromPolylineXY([P(500100, 2999300), P(500250, 2999300)]),
}
for k, g in shapes.items():
    w._on_geometry(k, g, crs)
# text without the dialog
w._ask_text = lambda: "Hot spot"
w._on_geometry("text", QgsGeometry.fromPointXY(P(500450, 2999330)), crs)
check(all(len(list(l.getFeatures())) == 1 for l in w._layers.values()), "one drawing of each kind")

tol = 9 * canvas.mapUnitsPerPixel()
check(w.hit(P(500101, 2999101), tol) == ("point", 1), "click near the point selects it")
check(w.hit(P(500250, 2999150), tol) == ("line", 1), "click on the line selects it")
check(w.hit(P(500175, 2999300), tol) == ("arrow", 1), "click on the arrow selects it")
check(w.hit(P(500500, 2999100), tol) == ("polygon", 1), "click inside the polygon selects it")
check(w.hit(P(500450, 2999330), tol) == ("text", 1), "click on the text selects it")
check(w.hit(P(500020, 2999020), tol) is None, "click on empty map selects nothing")

# select -> panel fills
w.select_feature(("line", 1))
check(w.sel_color.isEnabled() and "Line" in w.sel_title.text(), "panel enabled for the line")
check(w.table.selectionModel().selectedRows(), "table row highlighted")
# colour through the panel
w.sel_color.setColor(QColor(10, 200, 30))
line = w._layers["line"]
check(line.getFeature(1)["color"] == "10,200,30,255", "panel colour stored on the feature: %s" % line.getFeature(1)["color"])
# size through the panel
w.sel_size.setValue(6.0)
check(line.getFeature(1)["size"] == 6.0, "panel width stored on the feature")
check(w._layers["point"].getFeature(1)["size"] in (None, "") or str(w._layers["point"].getFeature(1)["size"]) == "NULL",
      "other drawings keep the default size")
# the renderer really reads it
sym = line.renderer().symbol().symbolLayer(0)
prop = sym.dataDefinedProperties().property(st.QgsSymbolLayer.PropertyStrokeWidth)
check('"size"' in prop.expressionString(), "line width is data-defined by size")

# move: preview then commit
canvas_line = lambda: w._geom_canvas(("line", 1)).asPolyline()[0]
before = canvas_line()
ghost = w.preview_geometry(("line", 1), 50, 20)
check(abs(ghost.asPolyline()[0].x() - (before.x() + 50)) < 1e-6, "ghost follows the drag")
w.move(("line", 1), 50, 20)
after = canvas_line()
check(abs(after.x() - before.x() - 50) < 1e-3 and abs(after.y() - before.y() - 20) < 1e-3, "move commits the shift")
w._undo()
back = canvas_line()
check(abs(back.x() - before.x()) < 1e-3, "undo puts the line back")

# move a point and a text, check table position updates
w.move(("point", 1), 30, 0)
check(abs(w._geom_canvas(("point", 1)).asPoint().x() - 500130) < 1e-3, "point moved")
w.select_feature(("text", 1))
check(w.sel_text.isVisible() or w.sel_text.isEnabled(), "text box shown for text")
w.sel_text.setText("Renamed")
w.sel_text.textEdited.emit("Renamed")
check(w._layers["text"].getFeature(1)["text"] == "Renamed", "text edited from the panel")
w.sel_size.setValue(30)
check(w._layers["text"].getFeature(1)["size"] == 30, "font size set per label")
settings = w._layers["text"].labeling().settings()
check('"size"' in settings.dataDefinedProperties().property(st.QgsPalLayerSettings.Size).expressionString(),
      "label size is data-defined")

# arrow and polygon sizes
for kind in ("arrow", "polygon", "point"):
    w.select_feature((kind, 1))
    w.sel_size.setValue(4.0)
    check(w._layers[kind].getFeature(1)["size"] == 4.0, "%s size stored" % kind)

# tool: simulate click / drag through the real map tool
tool = ct.SelectMoveTool(canvas, w)
picked = []
tool.selected.connect(picked.append)
from qgis.PyQt.QtCore import QPoint, Qt, QEvent
from qgis.PyQt.QtGui import QMouseEvent
from qgis.gui import QgsMapMouseEvent
tr = canvas.getCoordinateTransform()
px = tr.transform(P(500100 + 30, 2999100))
ev = lambda t, pt, b=Qt.LeftButton: QgsMapMouseEvent(canvas, QMouseEvent(t, QPoint(int(pt.x()), int(pt.y())), b, b, Qt.NoModifier))
tool.canvasPressEvent(ev(QEvent.MouseButtonPress, px))
check(picked and picked[-1] == ("point", 1), "tool press selects the point")
tool.canvasMoveEvent(ev(QEvent.MouseMove, QPoint(int(px.x()) + 40, int(px.y()))))
tool.canvasReleaseEvent(ev(QEvent.MouseButtonRelease, QPoint(int(px.x()) + 40, int(px.y()))))
moved = w._geom_canvas(("point", 1)).asPoint().x()
check(moved > 500130 + 10, "dragging with the tool moves it (x=%.1f)" % moved)
tool.canvasPressEvent(ev(QEvent.MouseButtonPress, QPoint(5, 5)))
check(picked[-1] is None, "click on empty map deselects")

# delete
w.select_feature(("arrow", 1))
w._delete_selected()
check(len(list(w._layers["arrow"].getFeatures())) == 0 and w._sel is None, "delete removes the drawing")
check(w._row_of("arrow", 1) == -1, "table row removed")

print("FAILURES: %d" % len(failures))
sys.exit(1 if failures else 0)
