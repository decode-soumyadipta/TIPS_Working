"""Inventory and usable-data masks (UDM): never listed as scenes, attached to their image, optional on load.

* UDM files (Planet: <id>_udm.tif, <id>_udm2.tif) are not scenes and must not appear in the archive list.
* Each belongs to its image; a card shows a small "With UDM" option (off by default) only when the
  image has a mask on disk. Load adds the mask only when it is ticked, below the image in the layer order.
* An index written before this existed (mask files listed as scenes) is cleaned up when it is opened.

Run with QGIS's Python:  python tests/test_inventory_udm.py
"""
import importlib
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
PKG = os.path.basename(HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from qgis.core import QgsApplication, QgsProject
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QMainWindow

app = QgsApplication([], True)
app.initQgis()

from test_inventory import write_tif  # GDAL GeoTIFF writer shared with the other inventory tests

inv_mod = importlib.import_module(PKG + ".core.inventory")
widgets = importlib.import_module(PKG + ".gui.inventory_widget")
LayerLoader = importlib.import_module(PKG + ".gui.layer_loader").LayerLoader
Inventory = inv_mod.Inventory

failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def tif(folder, name, easting=700000, northing=3180000):
    data = (np.random.default_rng(abs(hash(name)) % 1000).random((60, 80)) * 30 + 280).astype("float32")
    path = os.path.join(folder, name)
    write_tif(path, data, 32643, (easting, northing))
    return path


tmp = tempfile.mkdtemp()
try:
    root = os.path.join(tmp, "orders")
    # A Planet-style delivery: one image with two masks, one with a keyed mask, one with none.
    d1 = os.path.join(root, "order1")
    os.makedirs(d1)
    a_name = "20240101_101010_1234_3B_AnalyticMS_SR.tif"
    tif(d1, a_name)
    tif(d1, "20240101_101010_1234_3B_udm2.tif")
    tif(d1, "20240101_101010_1234_udm.tif")
    tif(d1, "scene_b.tif", 702000, 3182000)
    tif(d1, "scene_b_udm.tif", 702000, 3182000)
    tif(d1, "scene_c.tif", 704000, 3184000)
    # a folder with a single image and a mask whose name has no prefix in common with it
    d2 = os.path.join(root, "order2")
    os.makedirs(d2)
    tif(d2, "only_image.tif", 706000, 3186000)
    tif(d2, "udm.tif", 706000, 3186000)
    # a folder with two images and a mask that matches neither: must stay unattached, not guessed
    d3 = os.path.join(root, "order3")
    os.makedirs(d3)
    tif(d3, "left.tif", 708000, 3188000)
    tif(d3, "right.tif", 709000, 3189000)
    tif(d3, "stray_udm.tif", 708000, 3188000)

    print("1. detection")
    for n in ("a_udm.tif", "UDM.tif", "x_udm2.tiff", "scene-udm2-clip.tif", "p.UDM.tif"):
        check(inv_mod.is_mask_file(n), "mask recognised: " + n)
    for n in ("scene.tif", "dudmouth.tif", "scene_hudm.tif", "udmark.tif", "IMG_medium.tif"):
        check(not inv_mod.is_mask_file(n), "ordinary image not mistaken for a mask: " + n)

    print("2. indexing")
    inv = Inventory(os.path.join(tmp, "idx", "inventory_index.json"))
    summary = inv.ingest([root])
    names = sorted(r["name"] for r in inv.records.values())
    check(len(names) == 6 and summary["found"] == 6, "6 real images indexed: %s" % names)
    check(not any("udm" in n.lower() for n in names), "no UDM file is listed as a scene")
    check(summary["masks"] == 4, "4 mask files attached (summary says %s)" % summary["masks"])
    by = {r["name"]: r for r in inv.records.values()}
    check(len(by[a_name]["udm"]) == 2, "image with udm + udm2 has both attached")
    check([os.path.basename(x) for x in by["scene_b.tif"]["udm"]] == ["scene_b_udm.tif"], "scene_b gets its own mask")
    check(by["scene_c.tif"]["udm"] == [], "image without a mask has none")
    check([os.path.basename(x) for x in by["only_image.tif"]["udm"]] == ["udm.tif"], "a lone image gets the lone un-prefixed mask")
    check(by["left.tif"]["udm"] == [] and by["right.tif"]["udm"] == [], "a stray mask is never guessed onto an image")
    check(inv.search(text="udm") == [], "searching for 'udm' finds no scene")
    again = Inventory(inv.index_path)
    check(all("udm" in r for r in again.records.values()), "the mask list survives saving and reopening")

    print("3. an index made before this change")
    doc = json.load(open(inv.index_path, encoding="utf-8"))
    old = []
    for rec in doc["scenes"]:
        rec = dict(rec)
        rec.pop("udm", None)
        old.append(rec)
    stale = dict(old[0])
    stale.update(id="ffffffffffffffff", name="20240101_101010_1234_3B_udm2.tif",
                 path=os.path.join(d1, "20240101_101010_1234_3B_udm2.tif"))
    old.append(stale)
    json.dump({"version": doc.get("version", 1), "scenes": old}, open(inv.index_path, "w", encoding="utf-8"))
    mig = Inventory(inv.index_path)
    check(len(mig.records) == 6 and not any("udm" in r["name"].lower() for r in mig.records.values()),
          "old UDM entries are removed from the list")
    check(len({r["name"]: r for r in mig.records.values()}[a_name]["udm"]) == 2, "masks are attached to old records")

    print("4. the Inventory tab")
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

    panel = widgets.InventoryPanel(Iface(), LayerLoader(Iface()), Inventory(inv.index_path))
    panel.resize(520, 900)
    panel.show()
    app.processEvents()
    cards = {c.rec["name"]: c for c in panel._cards}
    check(len(cards) == 6, "6 cards, none for a mask file")
    check(cards[a_name].udm_check is not None and cards["scene_b.tif"].udm_check is not None, "cards with a mask show the option")
    check(cards["scene_c.tif"].udm_check is None and cards["left.tif"].udm_check is None, "cards without a mask do not")
    check(not cards[a_name].udm_check.isChecked() and not cards["scene_b.tif"].udm_check.isChecked(), "the option is unchecked by default")
    check("2 files" in cards[a_name].udm_check.text(), "the option says when there are two mask files")
    check(cards[a_name].udm_check.y() > cards[a_name].check.y(), "the option sits below the scene row")
    check(cards[a_name].height() >= widgets.THUMB + 18, "card is tall enough for its row and the option")

    def layer_names():
        return [n.layer().name() for n in QgsProject.instance().layerTreeRoot().findLayers()]

    for c in panel._cards:                          # tick scene_b only, option left off
        c.check.setChecked(c.rec["name"] == "scene_b.tif")
    panel.load_selected()
    check(layer_names() == ["scene_b"], "loading without the option adds the image only: %s" % layer_names())
    QgsProject.instance().removeAllMapLayers()
    app.processEvents()

    cards = {c.rec["name"]: c for c in panel._cards}
    for c in panel._cards:
        c.check.setChecked(c.rec["name"] == "scene_b.tif")
    cards["scene_b.tif"].udm_check.setChecked(True)
    panel.load_selected()
    names_now = layer_names()
    check(sorted(names_now) == ["scene_b", "scene_b_udm"], "with the option ticked the mask is loaded too: %s" % names_now)
    check(names_now[0] == "scene_b", "the image sits above its mask")
    QgsProject.instance().removeAllMapLayers()
    app.processEvents()

    cards = {c.rec["name"]: c for c in panel._cards}
    cards[a_name].udm_check.setChecked(True)          # the per-card Load button path, two mask files
    panel.load_ids([cards[a_name].rec["id"]])
    names_now = layer_names()
    check(len(names_now) == 3 and names_now[0] == os.path.splitext(a_name)[0], "per-card load: image plus both masks: %s" % names_now)
except Exception:                                  # an error is a failure, never a silent pass
    import traceback
    traceback.print_exc()
    failures.append("test crashed")
finally:
    print("FAILURES: %d" % len(failures))
    sys.stdout.flush()
    os._exit(1 if failures else 0)
