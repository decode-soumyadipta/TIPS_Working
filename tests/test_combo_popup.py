"""Drop-downs use the plain Qt popup and survive rapid open/close."""
import os, sys, importlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import QgsApplication
app = QgsApplication([], False); app.initQgis()
from qgis.PyQt.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox, QWidget, QVBoxLayout
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtTest import QTest
theme = importlib.import_module(pkg + ".gui.theme")
FAIL = []
def check(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: FAIL.append(m)
w = QWidget(); w.setStyleSheet(theme.GLOBAL_QSS); lay = QVBoxLayout(w)
c = QComboBox(); c.addItems(["Landsat C2 L2 · ST_B10 / B6", "MODIS MOD11A1", "ECOSTRESS", "Decoded LST", "Other LST"]); lay.addWidget(c)
w.show(); app.processEvents()
opt = QStyleOptionComboBox(); c.initStyleOption(opt)
if sys.platform == "darwin":                 # only macOS has a native menu popup to avoid
    check(c.style().styleHint(QStyle.SH_ComboBox_Popup, opt, c) == 0, "popup is the plain styled list (no native macOS menu)")
for i in range(40):                         # hammer open/close
    c.showPopup(); app.processEvents()
    c.hidePopup(); app.processEvents()
check(not c.view().isVisible(), "popup closed after rapid open/close")
c.showPopup(); app.processEvents(); c.setCurrentIndex(3); c.hidePopup(); app.processEvents()
check(c.currentIndex() == 3 and not c.view().isVisible(), "choosing an item closes the popup")
print("FAILURES:", len(FAIL)); sys.stdout.flush(); os._exit(1 if FAIL else 0)
