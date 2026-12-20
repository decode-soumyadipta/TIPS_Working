"""Load Open-Source Thermal Data: the Product follows the raster, and a mismatch is explained."""
import os, sys, importlib, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from osgeo import gdal
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QMainWindow
app = QgsApplication([], False); app.initQgis()
canvas = QgsMapCanvas(); win = QMainWindow()
class Iface:
    def mapCanvas(s): return canvas
    def mainWindow(s): return win
    def activeLayer(s): return None
    def messageBar(s):
        class M:
            def __getattr__(s, n): return lambda *a, **k: None
        return M()
    def __getattr__(s, n): return lambda *a, **k: None
FAIL = []
def check(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: FAIL.append(m)
def mk(name, dtype, arr):
    p = os.path.join(tempfile.mkdtemp(), name + ".tif")
    d = gdal.GetDriverByName("GTiff").Create(p, 40, 30, 1, dtype)
    d.SetGeoTransform((500000, 30, 0, 3000000, 0, -30)); d.SetProjection("EPSG:32644")
    d.GetRasterBand(1).WriteArray(arr); d = None
    l = QgsRasterLayer(p, name); assert l.isValid(); QgsProject.instance().addMapLayer(l); return l
fl = mk("decoded_K", gdal.GDT_Float32, np.full((30, 40), 305.0, "float32"))
it = mk("packed_DN", gdal.GDT_UInt16, np.full((30, 40), 15000, "uint16"))
tt = importlib.import_module(pkg + ".gui.thermal_tools")
page = tt.ThermalPage(Iface(), "open")
page.combo.setLayer(fl)
check(page.method.currentData() == "kelvin", "decoded Kelvin raster -> product 'Decoded LST · Kelvin' chosen automatically")
page.combo.setLayer(it)
check(page.method.currentData() == "landsat", "packed integer raster -> a packed product chosen")
page.method.setCurrentIndex(page.method.findData("modis"))
page.combo.setLayer(it)
check(page.method.currentData() == "modis", "a deliberate packed choice (MODIS) is kept for integer rasters")
page.combo.setLayer(fl); page.method.setCurrentIndex(page.method.findData("landsat"))
msgs = []
page.warn = lambda t: msgs.append(t)
page.run()
check(msgs and "already decoded" in msgs[0] and "Decoded LST" in msgs[0], "forcing a packed product on a decoded raster gives a clear message, not a stack error")
page.unit.setCurrentIndex(page.unit.findData("C"))
check(page._out_name(fl, "kelvin") == "Celsius_decoded_K", "decoded-Kelvin output name has no duplicated 'kelvin' word")
check(page._out_name(it, "landsat") == "Celsius_landsat_packed_DN", "packed product name keeps the product: " + page._out_name(it, "landsat"))
lk = mk("Landsat_ST_B10_Kelvin_20240207", gdal.GDT_Float32, np.full((30, 40), 305.0, "float32"))
check(page._out_name(lk, "kelvin") == "Celsius_Landsat_ST_B10_20240207", "source unit word dropped: " + page._out_name(lk, "kelvin"))
print("FAILURES:", len(FAIL)); sys.stdout.flush(); os._exit(1 if FAIL else 0)
