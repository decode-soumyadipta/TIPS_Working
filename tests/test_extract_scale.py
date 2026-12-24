"""Extract Values to Points scales: correct values, flat memory, fast for a million points."""
import os, sys, time
import numpy as np
import pytest
gdal = pytest.importorskip("osgeo.gdal")
from osgeo import osr
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import extraction_engine as ex

W, H = 2000, 1500


@pytest.fixture(scope="module")
def raster(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("ex") / "r.tif")
    rng = np.random.RandomState(0)
    a = (rng.rand(H, W) * 50 + 270).astype("float32")
    a[100:200, 100:200] = -9999
    ds = gdal.GetDriverByName("GTiff").Create(p, W, H, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((10.0, 0.001, 0, 50.0, 0, -0.001))
    s = osr.SpatialReference(); s.ImportFromEPSG(4326); ds.SetProjection(s.ExportToWkt())
    b = ds.GetRasterBand(1); b.WriteArray(a); b.SetNoDataValue(-9999)
    ds = None
    return p, a


def _points(n, seed=1, margin=0.1):
    rng = np.random.RandomState(seed)
    x = 10.0 + rng.rand(n) * (W * 0.001 + 2 * margin) - margin       # some points fall outside
    y = 50.0 - rng.rand(n) * (H * 0.001 + 2 * margin) + margin
    return np.column_stack([x, y])


def _reference(a, pts, method):
    out = []
    for x, y in pts:
        cf, rf = (x - 10.0) / 0.001, (50.0 - y) / 0.001
        if method == "nearest":
            c, r = int(np.floor(cf)), int(np.floor(rf))
            v = a[r, c] if 0 <= r < H and 0 <= c < W else np.nan
            out.append(None if (np.isnan(v) or v == -9999) else float(v))
        else:
            c0, r0 = int(np.floor(cf - .5)), int(np.floor(rf - .5))
            fx, fy = cf - .5 - c0, rf - .5 - r0
            if not (0 <= r0 and r0 + 1 < H and 0 <= c0 and c0 + 1 < W):
                out.append(None); continue
            q = [a[r0, c0], a[r0, c0 + 1], a[r0 + 1, c0], a[r0 + 1, c0 + 1]]
            if any(v == -9999 for v in q):
                out.append(None); continue
            out.append(float(q[0] * (1 - fx) * (1 - fy) + q[1] * fx * (1 - fy) + q[2] * (1 - fx) * fy + q[3] * fx * fy))
    return out


@pytest.mark.parametrize("method", ["nearest", "bilinear"])
@pytest.mark.parametrize("n", [50, 6000])          # sparse path and strip path
def test_values_match_reference(raster, method, n):
    p, a = raster
    pts = _points(n)
    res = ex.sample_rasters(pts.tolist(), osr_wkt(), [p], method)["values"]
    ref = _reference(a, pts, method)
    assert len(res) == n
    for got, want in zip(res, ref):
        if want is None:
            assert got[0] is None
        else:
            assert got[0] is not None and abs(got[0] - want) < 1e-3


def osr_wkt():
    s = osr.SpatialReference(); s.ImportFromEPSG(4326); return s.ExportToWkt()


def test_million_points_fast_and_two_rasters(raster):
    p, a = raster
    pts = _points(1_000_000, seed=3)
    t = time.time()
    res = ex.sample_rasters(pts, osr_wkt(), [p, p], "nearest")["values"]
    dt = time.time() - t
    assert len(res) == 1_000_000 and len(res[0]) == 2
    assert dt < 30, "took %.1fs" % dt
    print("1M points x 2 rasters: %.1fs" % dt)


def test_strip_reading_bounded(raster, monkeypatch):
    p, a = raster
    monkeypatch.setattr(ex, "_MAX_WINDOW_CELLS", 100_000)             # force many strips
    pts = _points(20000, seed=5)
    res = ex.sample_rasters(pts, osr_wkt(), [p], "nearest")["values"]
    ref = _reference(a, pts, "nearest")
    assert all((g[0] is None) == (w is None) and (w is None or abs(g[0] - w) < 1e-3) for g, w in zip(res, ref))
