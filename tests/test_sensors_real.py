"""Other open-data sensors: MODIS Aqua LST (1 km thermal) and Sentinel-2 L2A (10 m EO).
Fetch with tests/fetch_sensors.py. Skipped if the data is absent."""
import os, sys, glob, importlib, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
D = os.environ.get("TIPS_LANDSAT_DIR", os.path.expanduser("~/Developer/landsat_test"))
g = lambda pat: sorted(glob.glob(os.path.join(D, pat)))
MOD, S2, LS = g("MODIS_LST_Day_Kelvin_*.tif"), [g("Sentinel2_%s_*_DN.tif" % b) for b in ("red", "green", "blue")], g("Landsat_ST_B10_Kelvin_20240427.tif")
if not MOD or not all(S2) or not LS:
    print("SKIP: sensor data not found in", D); sys.exit(0)
import numpy as np
from osgeo import gdal
from qgis.core import QgsApplication, QgsRasterLayer
app = QgsApplication([], False); app.initQgis()
imp = lambda m: importlib.import_module(pkg + "." + m)
ad, fu, lc, un = imp("core.advanced_engine"), imp("core.fusion_engine"), imp("gui.layer_combo"), imp("core.units")
FAIL = []
def check(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: FAIL.append(m)
out = tempfile.mkdtemp()

# MODIS: coarse sinusoidal thermal grid
ml = QgsRasterLayer(MOD[0], "modis"); check(ml.isValid(), "MODIS LST opens (sinusoidal grid)")
a = gdal.Open(MOD[0]).ReadAsArray().astype("float64"); v = a[np.isfinite(a)]
check(v.size > 100 and 270 < v.mean() < 340, "MODIS LST plausible (%.1f K, %d px)" % (v.mean(), v.size))
check(lc.looks_thermal(ml) is True, "MODIS LST offered as thermal")
r = ad.hotspot_gi_star(MOD[0], os.path.join(out, "modis"), 2, True, 0, True)
check(bool(glob.glob(os.path.join(out, "modis*z*.tif"))), "hotspot runs on a tiny 1 km grid")
r = ad.thermal_gradient(MOD[0], os.path.join(out, "mg"), 3)
check(bool(glob.glob(os.path.join(out, "mg*"))), "gradient runs on a tiny 1 km grid")

# Sentinel-2: 10 m EO, UTM
for n, p in zip(("red", "green", "blue"), (x[0] for x in S2)):
    l = QgsRasterLayer(p, n); check(l.isValid() and lc.looks_thermal(l) is False, "Sentinel-2 %s is EO, not thermal" % n)

# EO-thermal fusion: Sentinel-2 RGB (10 m, UTM) + Landsat thermal (30 m)
rgb = os.path.join(out, "s2_rgb.tif")
srcs = [gdal.Open(x[0]) for x in S2]
drv = gdal.GetDriverByName("GTiff")
ds = drv.Create(rgb, srcs[0].RasterXSize, srcs[0].RasterYSize, 3, gdal.GDT_UInt16, ["COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"])
ds.SetGeoTransform(srcs[0].GetGeoTransform()); ds.SetProjection(srcs[0].GetProjection())
for i, s in enumerate(srcs):
    ds.GetRasterBand(i + 1).WriteArray(s.ReadAsArray())
ds = None
el = QgsRasterLayer(rgb, "s2rgb")
check(lc.looks_thermal(el) is False, "3-band Sentinel-2 composite is EO")
fo = os.path.join(out, "fused.tif")
res = fu.run_eo_thermal_fusion(rgb, LS[0], fo, "activity_heatmap", 0.6, "turbo", True, "eo", True)
fd = gdal.Open(fo)
check(os.path.exists(fo) and abs(fd.GetGeoTransform()[1] - 10.0) < 1e-6 and fd.RasterXSize > 2500, "fusion output on the 10 m EO grid, clipped to the thermal footprint (%dx%d)" % (fd.RasterXSize, fd.RasterYSize))
res2 = fu.run_eo_thermal_fusion(rgb, LS[0], os.path.join(out, "fused2.tif"), "natural_structural", 0.5, "turbo", True, "eo", True)
check(os.path.exists(os.path.join(out, "fused2.tif")), "natural-structural fusion works too")
print("FAILURES:", len(FAIL)); sys.stdout.flush(); os._exit(1 if FAIL else 0)
