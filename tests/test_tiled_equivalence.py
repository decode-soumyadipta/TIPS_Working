"""Tile-based hot spot / gradient must agree with the in-memory implementation."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import numpy as np
from osgeo import gdal, osr
gdal.UseExceptions()
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ad = __import__(pkg + ".core.advanced_engine", fromlist=["x"])
res = __import__(pkg + ".core.resources", fromlist=["x"])
fails = []
def check(c, m):
    if not c: fails.append(m); print("FAIL", m)
d = tempfile.mkdtemp()
rng = np.random.default_rng(3)
H, W = 900, 1100
yy, xx = np.mgrid[0:H, 0:W]
a = (285 + 6 * np.sin(xx / 90.0) * np.cos(yy / 70.0) + rng.normal(0, .4, (H, W))).astype("float32")
a[300:330, 400:460] += 6            # a hot patch
a[100:140, 700:760] = np.nan        # NoData hole
a[:, :5] = np.nan
src = os.path.join(d, "s.tif")
ds = gdal.GetDriverByName("GTiff").Create(src, W, H, 1, gdal.GDT_Float32)
ds.SetGeoTransform((500000, 4.6, 0, 3500000, 0, -4.6))
s = osr.SpatialReference(); s.ImportFromEPSG(32643); ds.SetProjection(s.ExportToWkt())
b = ds.GetRasterBand(1); b.SetNoDataValue(float("nan")); b.WriteArray(a); ds = None
def rd(p):
    g = gdal.Open(p); return g.GetRasterBand(1).ReadAsArray().astype("float64")
for bg in (0, 25):
    r1 = ad.hotspot_gi_star(src, os.path.join(d, "mem%d" % bg), 5, True, bg, True)
    r2 = ad.hotspot_gi_star(src, os.path.join(d, "til%d" % bg), 5, True, bg, True, _force_tiles=256)
    check(r2.get("tiled") is True, "tiled path used")
    z1, z2 = rd(r1["outputs"]["z"]), rd(r2["outputs"]["z"])
    both = np.isfinite(z1) & np.isfinite(z2)
    check(np.array_equal(np.isfinite(z1), np.isfinite(z2)), "bg=%d same valid footprint" % bg)
    check(np.nanmax(np.abs(z1[both] - z2[both])) < 1e-3, "bg=%d z agrees (%.2e)" % (bg, np.nanmax(np.abs(z1[both] - z2[both]))))
    c1, c2 = rd(r1["outputs"]["bins"]), rd(r2["outputs"]["bins"])
    check((c1 != c2).mean() < 0.002, "bg=%d classes agree (%.4f%% differ)" % (bg, 100 * (c1 != c2).mean()))
    check(abs(r1["null_centre"] - r2["null_centre"]) < 0.01 and abs(r1["null_scale"] - r2["null_scale"]) < 0.01, "bg=%d null agrees" % bg)
    check(abs(r1["mean"] - r2["mean"]) < 1e-6 and abs(r1["std"] - r2["std"]) < 1e-6, "bg=%d mean/std agree" % bg)
    p1, p2 = rd(r1["outputs"]["p"]), rd(r2["outputs"]["p"])
    bp = np.isfinite(p1) & np.isfinite(p2)
    check(np.nanmax(np.abs(p1[bp] - p2[bp])) < 5e-3, "bg=%d p agrees" % bg)
g1 = ad.thermal_gradient(src, os.path.join(d, "gm"), 7)
g2 = ad.thermal_gradient(src, os.path.join(d, "gt"), 7, _force_tiles=300)
for k in ("magnitude", "direction", "contrast"):
    x1, x2 = rd(g1["outputs"][k]), rd(g2["outputs"][k])
    check(np.array_equal(np.isfinite(x1), np.isfinite(x2)), k + " same footprint")
    m = np.isfinite(x1) & np.isfinite(x2)
    tol = 2e-3 if k == "direction" else 1e-4
    check(np.nanmax(np.abs(x1[m] - x2[m])) < tol, "%s agrees (%.2e)" % (k, np.nanmax(np.abs(x1[m] - x2[m]))))
check(abs(g1["max_gradient"] - g2["max_gradient"]) < 1e-4, "max gradient agrees")
check(abs(g1["p99_gradient"] - g2["p99_gradient"]) / g1["p99_gradient"] < 0.05, "p99 gradient agrees (sampled)")
# memory guard message
try:
    res.BYTES_PER_PIXEL["hotspot"] = 10 ** 9
    res.require_memory(src, "hotspot", "Hot Spot Analysis")
    check(False, "guard should refuse")
except res.LargeScene as e:
    check("not started" in str(e), "guard message")
print("FAILURES:", len(fails))
