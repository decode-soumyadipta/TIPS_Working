"""Heavy rasters and EO/thermal grouping.

* Statistics of a large image (over 8 million pixels per band) are sampled in a fraction of the time of
  a full read, marked approximate, and close to the true values; small images stay exact.
* Raster Info & Statistics hands control back at once for a large multiband image, fills the
  statistics in from a worker thread, and the GUI is never stalled while it does.
* A multiband layer is an "EO" layer and a temperature band is "Thermal": loaded layers are put in
  separate Layers-panel groups, and the pickers tag each layer with a chip.

Run with QGIS's Python:  python tests/test_large_raster.py
"""
import importlib
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from osgeo import gdal, osr
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QApplication, QMainWindow

app = QgsApplication([], True)
app.initQgis()
R = importlib.import_module(PKG + ".gui.ranges")
C = importlib.import_module(PKG + ".gui.layer_combo")
Loader = importlib.import_module(PKG + ".gui.layer_loader").LayerLoader
W = importlib.import_module(PKG + ".gui.raster_statistics_widget")

failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def write(path, w, h, bands, dtype=gdal.GDT_UInt16, fill=None):
    ds = gdal.GetDriverByName("GTiff").Create(path, w, h, bands, dtype, ["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"])
    ds.SetGeoTransform((500000, 10, 0, 3000000, 0, -10))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32644)
    ds.SetProjection(srs.ExportToWkt())
    x = np.linspace(0, 1, w, dtype="float32")
    for b in range(1, bands + 1):
        band = ds.GetRasterBand(b)
        for y0 in range(0, h, 512):
            n = min(512, h - y0)
            row = fill(x, b) if fill else (x * 3000 * b)
            band.WriteArray(np.tile(row.astype(np.uint16 if dtype == gdal.GDT_UInt16 else np.float32), (n, 1)), 0, y0)
    ds = None


class Iface:
    def __init__(self):
        self._c, self._w = QgsMapCanvas(), QMainWindow()
        self.active = None
    def mapCanvas(self): return self._c
    def mainWindow(self): return self._w
    def setActiveLayer(self, l): self.active = l
    def messageBar(self):
        class M:
            def __getattr__(s, n): return lambda *a, **k: None
        return M()
    def __getattr__(self, n): return lambda *a, **k: None


tmp = tempfile.mkdtemp()
try:
    big = os.path.join(tmp, "big_rgb.tif")
    small = os.path.join(tmp, "small_rgb.tif")
    thermal = os.path.join(tmp, "thermal.tif")
    t = time.time()
    write(big, 4000, 3000, 3)                    # 12 Mpx per band: over the 8 Mpx line
    write(small, 400, 300, 3)
    write(thermal, 300, 200, 1, gdal.GDT_Float32, fill=lambda x, b: 290 + 40 * x)
    print("   (test data written in %.1fs)" % (time.time() - t))

    print("1. statistics")
    lb = QgsRasterLayer(big, "big_rgb")
    ls = QgsRasterLayer(small, "small_rgb")
    kb, ks = R.stats_key(lb), R.stats_key(ls)
    check(kb[2] and not ks[2], "a 12 Mpx image is large, a 0.12 Mpx image is not")
    t = time.time(); a = R.stats_path(kb[0], kb[1], 1, False); t_sample = time.time() - t
    t = time.time(); e = R.stats_path(kb[0], kb[1], 1, True); t_exact = time.time() - t
    check(a.approximate and not e.approximate, "large: sampled result is flagged approximate, exact is not")
    check(abs(a.mean - e.mean) / e.mean < 0.02 and abs(a.maximumValue - e.maximumValue) / e.maximumValue < 0.02,
          "sampled mean %.0f / max %.0f are within 2%% of exact %.0f / %.0f" % (a.mean, a.maximumValue, e.mean, e.maximumValue))
    check(t_sample < t_exact, "sampling is faster than reading everything (%.2fs vs %.2fs)" % (t_sample, t_exact))
    s = R.stats_for(ls, 1)
    check(not s.approximate, "small image: exact")
    check(R.stats_for(ls, 1, exact=False).approximate is False, "small image is exact even when sampling is asked for")

    print("2. Raster Info stays responsive")
    QgsProject.instance().addMapLayer(lb)
    QgsProject.instance().addMapLayer(ls)
    w = W.RasterStatisticsWidget(Iface())
    w.show()
    QApplication.processEvents()
    w.combo_layer.setLayer(lb)
    t = time.time(); w._refresh(); back = time.time() - t
    check(back < 1.0, "control comes back at once (%.3fs)" % back)
    check(w.table.rowCount() == 3 and w.table.item(0, W.COLUMNS.index("Min")).text() == "...", "3 band rows, statistics pending")
    t = time.time(); gap = 0.0; last = time.time()
    while w._pending > 0 and time.time() - t < 120:
        QApplication.processEvents()
        now = time.time(); gap = max(gap, now - last); last = now
        time.sleep(0.005)
    check(w._pending == 0, "all bands filled in by the worker (%.1fs)" % (time.time() - t))
    check(gap < 0.5, "the GUI was never stalled while it worked (longest gap %.3fs)" % gap)
    cells = [w.table.item(r, W.COLUMNS.index("Max")).text() for r in range(3)]
    check(all(c.startswith("~") for c in cells), "sampled figures are marked with ~: %s" % cells)
    w.combo_layer.setLayer(ls)
    w._refresh()
    while w._pending > 0:
        QApplication.processEvents(); time.sleep(0.005)
    check(not w.table.item(0, W.COLUMNS.index("Max")).text().startswith("~"), "an ordinary image shows exact figures")
    w._refresh(); w._refresh()                    # superseded refreshes must not corrupt the table
    while w._pending > 0:
        QApplication.processEvents(); time.sleep(0.005)
    check(w.table.rowCount() == 3, "repeated refreshes leave one set of rows")

    print("3. EO / thermal kinds and groups")
    lt = QgsRasterLayer(thermal, "thermal_scene")
    check(C.layer_kind(lb) == C.EO and C.layer_kind(ls) == C.EO, "multiband layers are EO")
    check(C.layer_kind(lt) == C.THERMAL, "a temperature band is thermal")
    check(C.kind_label(lb) == "EO · 3 bands" and C.kind_label(lt) == "Thermal", "chip texts: %s / %s" % (C.kind_label(lb), C.kind_label(lt)))
    QgsProject.instance().removeAllMapLayers()
    iface = Iface()
    loader = Loader(iface)
    e1 = loader.add_raster(big, replace=False)
    e2 = loader.add_raster(small, replace=False)
    t1 = loader.add_raster(thermal, replace=False)
    root = QgsProject.instance().layerTreeRoot()
    eo_g, th_g = root.findGroup(C.KIND_STYLE[C.EO][1]), root.findGroup(C.KIND_STYLE[C.THERMAL][1])
    check(eo_g is not None and th_g is not None, "an EO group and a Thermal group exist in the Layers panel")
    check({n.layer().name() for n in eo_g.findLayers()} == {"big_rgb", "small_rgb"}, "multiband images are in the EO group")
    check({n.layer().name() for n in th_g.findLayers()} == {"thermal"}, "the thermal raster is in the Thermal group")
    check(len(root.findLayers()) == 3, "nothing is duplicated")
    combo = C.LayerCombo(role="any")
    check(combo.count() >= 3, "the picker lists the layers (the chips are drawn by its delegate)")
except Exception:
    import traceback
    traceback.print_exc()
    failures.append("test crashed")
finally:
    print("FAILURES: %d" % len(failures))
    sys.stdout.flush(); sys.stderr.flush()
    os._exit(1 if failures else 0)
