"""Extract Values to Points with a very large point layer: the window must never freeze.
Run inside QGIS Python:  python-qgis-ltr.bat tests/test_extract_points_gui.py [N]"""
import importlib, os, sys, tempfile, time
import numpy as np
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from osgeo import gdal, osr
from qgis.core import (QgsApplication, QgsProject, QgsVectorLayer, QgsFeature, QgsGeometry, QgsPointXY,
                       QgsRasterLayer, QgsField)
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QTimer, QVariant
from qgis.PyQt.QtWidgets import QApplication, QMainWindow

N = int(sys.argv[1]) if len(sys.argv) > 1 else 200000
app = QgsApplication([], True); app.initQgis()
S = importlib.import_module(PKG + ".gui.sampling_tools")
Loader = importlib.import_module(PKG + ".gui.layer_loader").LayerLoader
fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (" " + str(extra) if extra else "")); sys.stdout.flush()
    if not ok: fails.append(name)

tmp = tempfile.mkdtemp()
def make_raster(name, seed):
    p = os.path.join(tmp, name)
    ds = gdal.GetDriverByName("GTiff").Create(p, 1200, 900, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((78.0, 0.001, 0, 17.0, 0, -0.001))
    s = osr.SpatialReference(); s.ImportFromEPSG(4326); ds.SetProjection(s.ExportToWkt())
    ds.GetRasterBand(1).WriteArray((270 + np.random.RandomState(seed).rand(900, 1200) * 40).astype("float32"))
    ds = None
    return p
r1, r2 = make_raster("a.tif", 1), make_raster("b.tif", 2)
for p in (r1, r2):
    QgsProject.instance().addMapLayer(QgsRasterLayer(p, os.path.basename(p)[:-4]))

# a large point layer with attributes, saved to a file (a "very big points file" being loaded)
pts_path = os.path.join(tmp, "pts.gpkg")
mem = QgsVectorLayer("Point?crs=EPSG:4326&field=name:string&field=val:double", "mem", "memory")
rng = np.random.RandomState(7)
xs, ys = 78.0 + rng.rand(N) * 1.2, 17.0 - rng.rand(N) * 0.9
feats = []
for i in range(N):
    f = QgsFeature(mem.fields()); f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(xs[i], ys[i])))
    f.setAttributes(["p%d" % i, float(i)]); feats.append(f)
mem.dataProvider().addFeatures(feats); del feats
from qgis.core import QgsVectorFileWriter
o = QgsVectorFileWriter.SaveVectorOptions(); o.driverName = "GPKG"
QgsVectorFileWriter.writeAsVectorFormatV2(mem, pts_path, QgsProject.instance().transformContext(), o)
t0 = time.time()
pts = QgsVectorLayer(pts_path, "big_points", "ogr"); QgsProject.instance().addMapLayer(pts)
check("loading the big points file is instant", time.time() - t0 < 3 and pts.featureCount() == N, "%.2fs" % (time.time() - t0))

canvas = QgsMapCanvas(); win = QMainWindow()
class Iface:
    def mapCanvas(s): return canvas
    def mainWindow(s): return win
    def messageBar(s):
        class M:
            def __getattr__(s, n): return lambda *a, **k: None
        return M()
    def __getattr__(s, n): return lambda *a, **k: None
w = S.ExtractValuesWidget(Iface()); w.loader = Loader(Iface())
w.out.resolve = lambda stem: os.path.join(tmp, "out.gpkg")        # fixed output file
w.show(); app.processEvents()
w.combo_pts.setLayer(pts)
for i in range(w.list_rasters.count()):
    w.list_rasters.item(i).setCheckState(2)

# the dock would run the sampler on a worker; run it in a thread here and keep pumping the event loop
import threading
def submit(label, func, kwargs, on_done):
    box = {}
    th = threading.Thread(target=lambda: box.update(res=func(**kwargs)), daemon=True); th.start()
    def poll():
        if th.is_alive(): QTimer.singleShot(20, poll)
        else: on_done(box["res"])
    poll()
w.submit = submit

# measure the longest time the event loop is blocked
gaps = []; last = [time.time()]
tick = QTimer(); tick.setInterval(10)
def beat():
    now = time.time(); gaps.append(now - last[0]); last[0] = now
tick.timeout.connect(beat); tick.start()

t0 = time.time()
w._run()
deadline = time.time() + 600
while w._busy and time.time() < deadline:
    app.processEvents(); time.sleep(0.005)
total = time.time() - t0
tick.stop()
check("run finished", not w._busy, "%.1fs total" % total)
longest = max(gaps) if gaps else 0
check("window never frozen (longest stall < 1.5 s)", longest < 1.5, "longest stall %.2fs" % longest)
out = [l for l in QgsProject.instance().mapLayers().values() if l.name().startswith("Values")]
check("result layer added with every point", len(out) == 1 and out[0].featureCount() == N,
      out[0].featureCount() if out else "none")
if out:
    names = [f.name() for f in out[0].fields()]
    check("fields: site + source + 2 rasters", "site" in names and "val" in names and len(names) in (5, 6), names)
    f = next(out[0].getFeatures())
    check("values sampled", all(isinstance(f[n], float) for n in names[-2:]), [f[n] for n in names[-2:]])
check("table bounded", w.table.rowCount() == min(N, w.TABLE_ROWS), w.table.rowCount())
check("file saved", os.path.exists(os.path.join(tmp, "out.gpkg")))
print("TOTAL %.1fs for %d points" % (total, N))
print("FAILURES: %d" % len(fails)); sys.stdout.flush(); os._exit(1 if fails else 0)
