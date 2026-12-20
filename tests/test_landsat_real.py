"""Run the engines on real Landsat 8 Collection 2 Level-2 crops (Hyderabad, 2024).

Data is fetched by tests/fetch_landsat.py into $TIPS_LANDSAT_DIR (default
~/Developer/landsat_test). Skipped with a message if it is not there.
"""
import os, sys, glob, importlib, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
D = os.environ.get("TIPS_LANDSAT_DIR", os.path.expanduser("~/Developer/landsat_test"))
ST = sorted(glob.glob(os.path.join(D, "Landsat_ST_B10_Kelvin_*.tif")))
if len(ST) < 3:
    print("SKIP: Landsat data not found in", D); sys.exit(0)
import numpy as np
from osgeo import gdal
from qgis.core import QgsApplication, QgsRasterLayer
app = QgsApplication([], False); app.initQgis()
imp = lambda m: importlib.import_module(pkg + "." + m)
ad, aa, am = imp("core.advanced_engine"), imp("core.thermal_anomaly_engine"), imp("core.activity_mask_engine")
inv, lc, res = imp("core.inventory"), imp("gui.layer_combo"), imp("core.resources")
FAIL = []
def check(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: FAIL.append(m)
def rd(p):
    ds = gdal.Open(p); a = ds.GetRasterBand(1).ReadAsArray().astype("float64"); return a
out = tempfile.mkdtemp()
src = ST[-1]
a = rd(src); v = a[np.isfinite(a)]
check(280 < v.mean() < 340, "real surface temperature is plausible (%.1f K mean)" % v.mean())

r1 = ad.hotspot_gi_star(src, os.path.join(out, "mem"), 5, True, 0, True)
r2 = ad.hotspot_gi_star(src, os.path.join(out, "til"), 5, True, 0, True, _force_tiles=256)
zm, zt = rd(os.path.join(out, "mem_z.tif")) if os.path.exists(os.path.join(out, "mem_z.tif")) else None, None
fz = sorted(glob.glob(os.path.join(out, "*z*.tif")))
print("   hotspot outputs:", [os.path.basename(f) for f in fz])
zm = rd([f for f in fz if "mem" in f][0]); zt = rd([f for f in fz if "til" in f][0])
m = np.isfinite(zm) & np.isfinite(zt)
check(np.nanmax(np.abs(zm[m] - zt[m])) < 1e-3, "tiled hotspot == in-memory on real data")
check(np.isfinite(zm).sum() > 0.5 * zm.size, "hotspot z has valid coverage")

g1 = ad.thermal_gradient(src, os.path.join(out, "gm"), 7)
g2 = ad.thermal_gradient(src, os.path.join(out, "gt"), 7, _force_tiles=256)
gm = rd(sorted(glob.glob(os.path.join(out, "gm*mag*.tif")))[0]); gt = rd(sorted(glob.glob(os.path.join(out, "gt*mag*.tif")))[0])
m = np.isfinite(gm) & np.isfinite(gt)
check(np.nanmax(np.abs(gm[m] - gt[m])) < 1e-3, "tiled gradient == in-memory on real data")

c = ad.change_detection(ST[0], ST[-1], os.path.join(out, "chg"), 2.5, 4)
check(c is not None, "change detection between two real dates")
try:
    ad.temporal_trend(ST[:3], [0.0, 16.0, 48.0], os.path.join(out, "t3"), "year"); ok3 = False
except ValueError:
    ok3 = True
check(ok3, "trend refuses fewer than 4 dates with a clear message")
t = ad.temporal_trend(ST, [float(i) * 16 for i in range(len(ST))], os.path.join(out, "trend"), "year")
check(t is not None and glob.glob(os.path.join(out, "trend*")), "temporal trend over %d real dates" % len(ST))

an = aa.run_thermal_anomaly_detection(src, os.path.join(out, "an.tif"), os.path.join(out, "an.gpkg"), "balanced", 51, 3)
check(os.path.exists(os.path.join(out, "an.tif")), "anomaly mask produced")
ac = am.run_activity_mask_extraction(src, os.path.join(out, "ac.tif"), os.path.join(out, "ac.gpkg"), "both", "local_stat", 2.8, 51)
check(os.path.exists(os.path.join(out, "ac.tif")), "activity mask produced")

# pickers: thermal vs EO
th = QgsRasterLayer(src, "t"); eo = QgsRasterLayer(glob.glob(os.path.join(D, "Landsat_red_*"))[0], "e")
check(lc.looks_thermal(th) is True, "Kelvin ST layer recognised as thermal")
check(lc.looks_thermal(eo) is False, "raw red-band DN not offered as thermal")

# inventory
I = inv.Inventory(os.path.join(out, "inv.json"))
rep = I.ingest([D])
print("   inventory:", {k: rep[k] for k in ("found", "added", "skipped")})
check(rep["added"] >= 10 and not rep["skipped"], "inventory indexed all real files (%d)" % rep["added"])
hits = I.search(lat=17.4, lon=78.45)
check(len(hits) >= 6, "spatial search at the scene centre finds the dates (%d)" % len(hits))

# real transect through the profile inspector's own sampling
from qgis.gui import QgsMapCanvas
ti = imp("gui.thermal_inspect")
cv = QgsMapCanvas(); cv.setDestinationCrs(th.crs()); cv.setLayers([th]); cv.setExtent(th.extent())
tool = ti.ThermalInspectTool(cv, lambda: th)
got = []
tool.profile_extracted.connect(lambda d, v, mu, sd, u, pts: got.append((d, v, u)))
e = th.extent()
from qgis.core import QgsPointXY
tool._extract_line_profile(QgsPointXY(e.xMinimum() + e.width() * .1, e.center().y()),
                           QgsPointXY(e.xMaximum() - e.width() * .1, e.center().y()))
check(bool(got), "profile extracted along a real transect")
if got:
    d, v, u = got[0]; st = ti.profile_stats(d, v)
    print("   transect: %.0f m, %.1f..%.1f %s" % (st["length"], st["min"], st["max"], u))
    check(st["length"] > 10000 and st["n_valid"] > 50 and 280 < st["mean"] < 340 or u == "°C", "transect stats plausible")
print("FAILURES:", len(FAIL)); sys.stdout.flush(); os._exit(1 if FAIL else 0)
