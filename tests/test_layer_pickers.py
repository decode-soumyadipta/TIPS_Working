"""Raster pickers list every raster and only fade out the wrong kind; nothing useful is refused."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import numpy as np
from osgeo import gdal
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer
app = QgsApplication([], True); app.initQgis()
from qgis.PyQt.QtWidgets import QApplication
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
lc = __import__(pkg + ".gui.layer_combo", fromlist=["x"])
tb = __import__(pkg + ".gui.tool_base", fromlist=["x"])
fails = []
def check(c, m):
    if not c: fails.append(m); print("FAIL", m)
d = tempfile.mkdtemp()
def mk(name, arr, dt):
    arr = np.atleast_3d(arr) if arr.ndim == 2 else arr
    bands = arr.shape[0] if arr.ndim == 3 and arr.shape[0] <= 8 else 1
    p = os.path.join(d, name); drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(p, arr.shape[-1], arr.shape[-2], arr.shape[0], dt)
    ds.SetGeoTransform((500000, 5, 0, 3000000, 0, -5))
    from osgeo import osr
    srs = osr.SpatialReference(); srs.ImportFromEPSG(32643); ds.SetProjection(srs.ExportToWkt())
    for i in range(arr.shape[0]): ds.GetRasterBand(i + 1).WriteArray(arr[i])
    ds = None; return p
rng = np.random.default_rng(1)
files = {
 "kelvin": mk("scene_A.tif", (280 + rng.random((1, 40, 40)) * 10).astype("float32"), gdal.GDT_Float32),
 "odd name": mk("IMG_0001_whatever.tif", (20 + rng.random((1, 40, 40)) * 10).astype("float32"), gdal.GDT_Float32),   # deg C, no 'SBT' anywhere
 "rgb": mk("optical_rgb.tif", (rng.random((3, 40, 40)) * 255).astype("uint8"), gdal.GDT_Byte),
 "pan": mk("pan_band.tif", (rng.random((1, 40, 40)) * 255).astype("uint8"), gdal.GDT_Byte),
 "two band thermal": mk("thermal_2band.tif", (280 + rng.random((2, 40, 40)) * 10).astype("float32"), gdal.GDT_Float32),
 "dn16": mk("dn16.tif", (rng.random((1, 40, 40)) * 60000).astype("uint16"), gdal.GDT_UInt16),
}
L = {}
for k, p in files.items():
    l = QgsRasterLayer(p, os.path.splitext(os.path.basename(p))[0]); assert l.isValid(), k
    QgsProject.instance().addMapLayer(l); L[k] = l
for _ in range(5): QApplication.processEvents()
th = tb.RasterCombo(); eo = lc.LayerCombo(role="eo"); anyc = lc.LayerCombo(role="any")
for _ in range(5): QApplication.processEvents()
def listed(c): return {c.layer_at(i).name() for i in range(c.count()) if c.layer_at(i)}
every = {l.name() for l in L.values()}
check(listed(th) == every and listed(eo) == every and listed(anyc) == every, "all pickers list every raster")
# thermal picker
for k in ("kelvin", "odd name", "pan", "dn16"):
    check(th.reason(L[k]) is None, "thermal field accepts " + k)
for k in ("rgb", "two band thermal"):
    check(th.reason(L[k]) is not None, "thermal field fades " + k)
th.setLayer(L["rgb"]); QApplication.processEvents()
check(th.currentLayer() is not None and th.currentLayer().bandCount() == 1, "thermal field never rests on a multi-band layer")
# EO picker
check(eo.reason(L["kelvin"]) is not None, "EO field fades a Kelvin raster")
check(eo.reason(L["odd name"]) is not None, "EO field fades a deg C raster whatever its file name")
for k in ("rgb", "pan", "dn16", "two band thermal"):
    check(eo.reason(L[k]) is None, "EO field accepts " + k)
check(eo.currentLayer() is None or eo.reason(eo.currentLayer()) is None, "EO field not left on a thermal raster")
# any picker
check(all(anyc.reason(l) is None for l in L.values()), "unrestricted picker refuses nothing")
# no file-name logic anywhere
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gui", "layer_combo.py")).read().lower()
check("sbt" not in src and "hs1" not in src, "no sensor / file-name rules")
print("FAILURES:", len(fails))
