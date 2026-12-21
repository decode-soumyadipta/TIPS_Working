"""Start-up regression: the TIPS dock builds repeatedly under the Fusion style QGIS uses.

On QGIS 3.16 (Qt 5.11) a stylesheet rule (`combobox-popup`) corrupted memory when the dock was
built under Fusion, so QGIS crashed at start-up and disabled the plugin. The corruption is random
(about 3 in 4 builds), so the dock is built several times in one process. Under the older
"windowsvista" style the bug is invisible, which is why this test forces Fusion.

Run with QGIS's Python:  python tests/test_dock_fusion.py
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qgis.core import QgsApplication
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QApplication, QMainWindow

app = QgsApplication([], True)
app.initQgis()
QApplication.setStyle("Fusion")
canvas = QgsMapCanvas()
win = QMainWindow()


class Iface:
    def mapCanvas(self): return canvas
    def mainWindow(self): return win
    def activeLayer(self): return None
    def messageBar(self):
        class M:
            def __getattr__(s, n): return lambda *a, **k: None
        return M()
    def __getattr__(self, n): return lambda *a, **k: None


dock_mod = importlib.import_module(PKG + ".gui.tips_dockwidget")
BUILDS = 6
for i in range(BUILDS):
    dock = dock_mod.TIPSDockWidget(Iface(), win)
    dock.resize(440, 900)
    dock.show()
    for _ in range(5):
        QApplication.processEvents()
    dock.close()
    dock.deleteLater()
    print("ok   build %d of %d under the Fusion style" % (i + 1, BUILDS), flush=True)
print("FAILURES: 0")
