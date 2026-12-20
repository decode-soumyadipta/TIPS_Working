"""Headless test of Draw Features: every geometry kind, arrows, text labels and
per-feature / per-type colours, verified by rendering the layers to an image.

Run with the QGIS Python, from the plugin folder:
    "C:\\Program Files\\QGIS 3.16\\bin\\python-qgis-ltr.bat" test_drawing_features.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsGeometry,
                       QgsMapRendererParallelJob, QgsMapSettings, QgsPointXY, QgsProject,
                       QgsRectangle)
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor

app = QgsApplication([], True)
app.initQgis()

import importlib
from qgis.testing.mocked import get_iface

st = importlib.import_module(PKG + ".gui.sampling_tools")
ct = importlib.import_module(PKG + ".gui.canvas_tools")
icons = importlib.import_module(PKG + ".gui.icons")

failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def render(layers, extent, size=400):
    ms = QgsMapSettings()
    ms.setLayers(layers)
    ms.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    ms.setExtent(extent)
    ms.setOutputSize(QSize(size, size))
    ms.setBackgroundColor(QColor(0, 0, 0))
    job = QgsMapRendererParallelJob(ms)
    job.start()
    job.waitForFinished()
    return job.renderedImage()


def count_near(img, rgb, tol=40):
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = QColor(img.pixel(x, y))
            if abs(c.red() - rgb[0]) < tol and abs(c.green() - rgb[1]) < tol and abs(c.blue() - rgb[2]) < tol:
                n += 1
    return n


try:
    print("1. icons and tool modes")
    check(not icons.get_icon("arrow").isNull(), "arrow icon")
    check(not icons.get_icon("text").isNull(), "text icon")
    T = ct.GeometryDrawTool
    check((T.ARROW, T.TEXT) == ("arrow", "text"), "GeometryDrawTool.ARROW / TEXT")
    iface = get_iface()
    tool = T(iface.mapCanvas(), T.ARROW)
    check(tool._is_line() and tool._geom_type() == 1, "arrow draws as a line")
    tool = T(iface.mapCanvas(), T.TEXT)
    check(tool._is_point() and tool._geom_type() == 0, "text places a point")

    print("2. widget")
    QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    w = st.DrawFeaturesWidget(iface)
    for k in ("point", "line", "polygon", "rectangle", "arrow", "text"):
        check(k in w.mode_buttons, "mode button: " + k)
    for k in ("point", "line", "polygon", "arrow", "text"):
        check(k in w.color_buttons, "colour button: " + k)

    crs = QgsCoordinateReferenceSystem("EPSG:4326")
    P = QgsPointXY
    w._ask_text = lambda: "Hotspot A"
    w._on_geometry("point", QgsGeometry.fromPointXY(P(1, 1)), crs)
    w._on_geometry("line", QgsGeometry.fromPolylineXY([P(0, 9), P(9, 9)]), crs)
    w._on_geometry("polygon", QgsGeometry.fromPolygonXY([[P(6, 1), P(9, 1), P(9, 4), P(6, 1)]]), crs)
    w._on_geometry("rectangle", QgsGeometry.fromRect(QgsRectangle(1, 6, 3, 8)), crs)
    w._on_geometry("arrow", QgsGeometry.fromPolylineXY([P(2, 2), P(7, 6)]), crs)
    w._on_geometry("text", QgsGeometry.fromPointXY(P(5, 2.5)), crs)
    w._ask_text = lambda: ""
    w._on_geometry("text", QgsGeometry.fromPointXY(P(5, 5)), crs)   # cancelled
    check(w.table.rowCount() == 6, "6 rows in table (cancelled text skipped)")
    check(w._layers["polygon"].featureCount() == 2, "polygon + rectangle in TIPS Polygons")
    check(w._layers["arrow"].name() == "TIPS Arrows", "TIPS Arrows layer")
    tl = w._layers["text"]
    check(tl.labelsEnabled() and tl.labeling() is not None, "text layer is labelled")
    f = next(tl.getFeatures())
    check(f["text"] == "Hotspot A" and f["name"] == "Hotspot A", "text stored")
    check(w._layers["arrow"].renderer().symbol().symbolLayer(0).layerType() == "ArrowLine",
          "arrow uses an arrow symbol")

    ext = QgsRectangle(0, 0, 10, 10)
    print("3. arrow and text render in their colours")
    img = render([w._layers["arrow"]], ext)
    check(count_near(img, (255, 92, 92)) > 50, "arrow visible in red")
    img = render([tl], ext)
    check(count_near(img, (255, 255, 255)) > 10, "text visible in white")

    print("4. per-feature colour")
    afid = next(w._layers["arrow"].getFeatures()).id()
    r = w._row_of("arrow", afid)
    w.table.cellWidget(r, 3).setColor(QColor(0, 255, 0))
    check(next(w._layers["arrow"].getFeatures())["color"] == "0,255,0,255", "arrow colour stored")
    img = render([w._layers["arrow"]], ext)
    check(count_near(img, (0, 255, 0)) > 50 and count_near(img, (255, 92, 92)) < 5,
          "arrow re-rendered green")

    print("5. type colour keeps individual colours")
    w._on_geometry("line", QgsGeometry.fromPolylineXY([P(0, 0.5), P(9, 0.5)]), crs)
    lines = w._layers["line"]
    first = sorted(lines.getFeatures(), key=lambda f: f["id"])[0]
    w._set_feature_color("line", first.id(), QColor(0, 0, 255))
    w.color_buttons["line"].setColor(QColor(255, 255, 0))
    cols = sorted((f["id"], f["color"]) for f in lines.getFeatures())
    check(cols == [(1, "0,0,255,255"), (2, "255,255,0,255")], "type colour only hits non-custom: %s" % cols)
    w.color_buttons["text"].setColor(QColor(255, 0, 255))
    img = render([tl], ext)
    check(count_near(img, (255, 0, 255)) > 10, "text recoloured magenta")

    print("6. edit, undo, text options")
    tr = w._row_of("text", f.id())
    w.table.item(tr, 2).setText("Plume")
    check(next(tl.getFeatures())["text"] == "Plume", "editing name updates label text")
    w.chk_box.setChecked(True)
    w.spin_text.setValue(20)
    check(tl.labeling().settings().format().size() == 20, "text size applied")
    check(tl.labeling().settings().format().background().enabled(), "text box applied")
    n = w.table.rowCount()
    w._undo()
    check(w.table.rowCount() == n - 1 and lines.featureCount() == 1, "undo removes last feature")
    w._clear()
    check(w.table.rowCount() == 0 and lines.featureCount() == 0, "clear all")
finally:
    print("\nFAILURES: %d" % len(failures))
    for m in failures:
        print("  - " + m)
    QgsApplication.exitQgis()
    sys.exit(1 if failures else 0)
