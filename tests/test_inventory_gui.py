"""Headless test of the Inventory tab: filtering, cards, loading into QGIS.

Run with the QGIS Python:  python test_inventory_gui.py [screenshot.png]
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
PKG = os.path.basename(HERE)

from qgis.core import QgsApplication, QgsProject
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QDate, QTime
from qgis.PyQt.QtWidgets import QMainWindow

app = QgsApplication([], True)
app.initQgis()

import importlib
from test_inventory import build  # scene factory
Inventory = importlib.import_module(PKG + ".core.inventory").Inventory
widgets = importlib.import_module(PKG + ".gui.inventory_widget")
LayerLoader = importlib.import_module(PKG + ".gui.layer_loader").LayerLoader

failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


tmp = tempfile.mkdtemp()
try:
    data = build(tmp)
    canvas = QgsMapCanvas()
    win = QMainWindow()

    class Iface:
        def mapCanvas(self): return canvas
        def mainWindow(self): return win
        def messageBar(self):
            class M:
                def pushSuccess(self, *a): pass
            return M()
        def __getattr__(self, n): return lambda *a, **k: None

    inventory = Inventory(os.path.join(tmp, "idx", "inventory_index.json"))
    panel = widgets.InventoryPanel(Iface(), LayerLoader(Iface()), inventory)
    panel.resize(520, 900)
    panel.show()
    check(len(panel._cards) == 0 and "empty" in panel.count.text().lower(), "empty inventory says so")

    dlg = widgets.InsertDataDialog(inventory)
    dlg.ingested.connect(panel.refresh)
    dlg.folders.addItem(data)
    dlg.run()
    check(inventory.records and "4 new" in dlg.status.text(), "insert dialog indexed 4 scenes: " + dlg.status.text())
    check(len(panel._cards) == 4, "4 cards shown after insert")
    check(all(c.rec["thumbnail"] for c in panel._cards), "every card has a thumbnail")

    panel.daynight.setCurrentIndex(2)  # night
    panel.refresh()
    check(len(panel._cards) == 2, "night filter -> 2 (got %d)" % len(panel._cards))

    a = next(r for r in inventory.records.values() if r["name"].startswith("20231203"))
    panel.lat.setText("%.4f, %.4f" % tuple(a["centre"]))   # pasted pair fills both boxes
    panel.refresh()
    check(panel.lon.text() != "" and len(panel._cards) == 1, "spatial + night -> 1 (got %d)" % len(panel._cards))
    check("within 20 km" in panel.count.text(), "default 20 km buffer announced")

    panel.daynight.setCurrentIndex(0)
    panel.buffer.setText("60")
    panel.refresh()
    check(len(panel._cards) == 3, "60 km, any time -> 3 (got %d)" % len(panel._cards))
    panel.use_date.setChecked(True)
    panel.d_from.setDate(QDate(2024, 1, 1)); panel.d_to.setDate(QDate(2024, 12, 31))
    panel.basis.setCurrentIndex(1)
    panel.refresh()
    check(len(panel._cards) == 1, "+ date 2024 -> 1 (got %d)" % len(panel._cards))
    panel.use_time.setChecked(True)
    panel.t_from.setTime(QTime(22, 0)); panel.t_to.setTime(QTime(23, 0))
    panel.refresh()
    check(len(panel._cards) == 0, "+ time 22-23 UTC -> 0")
    panel.clear_filters()
    check(len(panel._cards) == 4, "clear -> all 4")

    panel.select_all.setChecked(True)
    check(len(panel.selected_ids()) == 4 and "(4)" in panel.load_btn.text(), "select all -> 4 selected")
    panel.load_selected()
    names = {l.name() for l in QgsProject.instance().mapLayers().values()}
    check(len(names) == 4, "load selected added 4 layers: %s" % sorted(names))
    check("Loaded 4 scenes" in panel.status.text(), "feedback shown: " + panel.status.text())
    from qgis.PyQt.QtWidgets import QLabel
    check(all("in project" in " ".join(l.text() for l in c.findChildren(QLabel)) for c in panel._cards),
          "loaded scenes are marked 'in project'")
    
    if len(sys.argv) > 1:
        for _ in range(40):
            app.processEvents()
            import time; time.sleep(0.02)
        panel.grab().save(sys.argv[1])
    # removing from index keeps files
    panel._cards[0].check.setChecked(True)
    victim = panel._cards[0].rec
    inventory.remove([victim["id"]])
    check(os.path.exists(victim["path"]) and len(Inventory(inventory.index_path).records) == 3, "remove keeps file, updates index")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("FAILURES: %d" % len(failures))
sys.exit(1 if failures else 0)
