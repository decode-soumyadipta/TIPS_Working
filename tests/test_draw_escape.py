"""Esc cancels any TIPS draw tool; its button looks active; transect line stays visible."""
import os, sys, importlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import QgsApplication, QgsPointXY
app = QgsApplication([], False); app.initQgis()
from qgis.gui import QgsMapCanvas, QgsMapToolPan
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QPushButton, QMainWindow, QWidget, QLineEdit

ds = importlib.import_module(pkg + ".gui.draw_state")
ct = importlib.import_module(pkg + ".gui.canvas_tools")
ti = importlib.import_module(pkg + ".gui.thermal_inspect")
FAIL = []
def check(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: FAIL.append(m)

win = QMainWindow(); canvas = QgsMapCanvas(win); win.setCentralWidget(canvas); win.show()
pan = QgsMapToolPan(canvas); canvas.setMapTool(pan)
class Iface:
    def mapCanvas(self): return canvas
    def mainWindow(self): return win
    def actionPan(self):
        class A:
            def trigger(_s): canvas.setMapTool(pan)
        return A()
mgr = ds.DrawStateManager.install(Iface())

from qgis.PyQt.QtGui import QCursor
btn = QPushButton("Draw"); btn.show(); app.processEvents()
QCursor.setPos(btn.mapToGlobal(btn.rect().center()))
tool = ct.GeometryDrawTool(canvas, "polygon")
btn.clicked.connect(lambda: canvas.setMapTool(tool))
QTest.mouseClick(btn, Qt.LeftButton)
check(canvas.mapTool() is tool, "draw tool active after click")
check(canvas.cursor().shape() == Qt.CrossCursor, "cursor is a cross")
check("tips-draw" in btn.styleSheet() and btn.property("tipsDrawing") is True, "button shows active state")

tool._points = [QgsPointXY(0, 0), QgsPointXY(1, 1)]
QTest.keyClick(canvas, Qt.Key_Escape)
check(tool._points == [], "Esc clears the half-drawn shape")
check(canvas.mapTool() is pan, "Esc returns to Pan")
check("tips-draw" not in btn.styleSheet() and not btn.property("tipsDrawing"), "button state restored")

# profile tool
ptool = ti.ThermalInspectTool(canvas, lambda: None)
btn2 = QPushButton("Profile"); btn2.show(); app.processEvents()
QCursor.setPos(btn2.mapToGlobal(btn2.rect().center()))
btn2.clicked.connect(lambda: canvas.setMapTool(ptool))
QTest.mouseClick(btn2, Qt.LeftButton)
ptool.is_drawing = True; ptool.start_point = QgsPointXY(0, 0)
QTest.keyClick(canvas, Qt.Key_Escape)
check(not ptool.is_drawing and ptool.start_point is None, "profile tool: Esc cancels the drawing")
check(canvas.mapTool() is pan, "profile tool: Esc leaves the tool")

# Esc must not hijack typing in a text box
canvas.setMapTool(tool); le = QLineEdit(); le.show(); le.setFocus(); app.processEvents()
le.activateWindow(); QTest.keyClick(le, Qt.Key_Escape)
check(canvas.mapTool() is tool, "Esc inside a text field is left alone")
canvas.setMapTool(pan)

# transect line bounds include every vertex (so it is never clipped away)
pts = [QgsPointXY(i * 10, i * 4) for i in range(30)]
dlg = ti.ThermalInspectDialog(list(range(30)), [float(i) for i in range(30)], "K", canvas=canvas, map_points=pts)
r = dlg._line.boundingRect()
check(dlg._line.width() <= 1, "transect line is thin")
check(r.width() > 0 and r.height() > 0, "line bounds computed")
check(dlg._line.zValue() > dlg._marker.zValue(), "line drawn above the marker")
dlg._on_hover(5); dlg._on_hover(20)
check(dlg._line.numberOfVertices() == 30, "line intact while the marker moves")
dlg.close()

mgr.uninstall()
print("FAILURES:", len(FAIL)); sys.stdout.flush(); os._exit(1 if FAIL else 0)
