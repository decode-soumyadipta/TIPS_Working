"""Every tool row in the Toolkit tree has the same height and spacing; every banner too."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import QgsApplication
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QMainWindow, QApplication
app = QgsApplication([], False); app.initQgis()
canvas = QgsMapCanvas(); win = QMainWindow()
class I:
    def mapCanvas(s): return canvas
    def mainWindow(s): return win
    def activeLayer(s): return None
    def messageBar(s):
        class M:
            def __getattr__(s, n): return lambda *a, **k: None
        return M()
    def __getattr__(s, n): return lambda *a, **k: None
import importlib
d = importlib.import_module(pkg + ".gui.tips_dockwidget").TIPSDockWidget(I(), win)
d.resize(460, 1400); d.show(); d.main_tabs.setCurrentIndex(1)
for _ in range(10): QApplication.processEvents()
t = d.tree
tool_h, tool_gap, grp_h, first_gap, grp_gap = set(), set(), set(), set(), set()
prev_end = None
for i in range(t.topLevelItemCount()):
    g = t.topLevelItem(i); gr = t.visualItemRect(g); grp_h.add(gr.height())
    if prev_end is not None: grp_gap.add(gr.top() - prev_end)
    last = gr.bottom()
    for j in range(g.childCount()):
        r = t.visualItemRect(g.child(j)); tool_h.add(r.height())
        (first_gap if j == 0 else tool_gap).add(r.top() - last); last = r.bottom()
    prev_end = last
FAIL = 0
for name, v in (("tool row height", tool_h), ("section row height", grp_h), ("gap banner->first tool", first_gap),
                ("gap between tools", tool_gap), ("gap last tool->next banner", grp_gap)):
    ok = len(v) == 1
    FAIL += not ok; print(("ok   " if ok else "FAIL ") + name, sorted(v))
print("FAILURES:", FAIL); sys.stdout.flush(); os._exit(1 if FAIL else 0)
