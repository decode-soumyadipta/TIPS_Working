"""Temperature Conversion 'Product' drop-down, on real packed data.

Landsat C2 L2 ST_B10 + QA_PIXEL and MODIS Aqua LST + QC (fetch_sensors.py).
ECOSTRESS needs an Earthdata login, so that path is checked on a synthetic raster
(0.02 K per DN) clearly labelled as such. Run: vendor/env/bin/python -m pytest tests
"""
import os, glob
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

D = os.environ.get("TIPS_LANDSAT_DIR", os.path.expanduser("~/Developer/landsat_test"))
P = lambda n: os.path.join(D, n)
need_real = pytest.mark.skipif(not os.path.exists(P("RAW_Landsat_ST_B10_20240427.tif")),
                               reason="run tests/fetch_sensors.py first")
worker = pytest.importorskip("core.thermal_worker")


def convert(tmp_path, src, method, unit="K", qa=None, **extra):
    out = str(tmp_path / (method + unit + ".tif"))
    o = dict(input=src, method=method, output=out, device="cpu", unit=unit)
    if qa: o["qa"] = qa
    o.update(extra)
    worker.run(o)
    with rasterio.open(out) as r:
        return r.read(1), r.units[0]


@need_real
def test_landsat_product_matches_scale_and_masks_with_qa(tmp_path):
    src = P("RAW_Landsat_ST_B10_20240427.tif")
    with rasterio.open(src) as r: dn = r.read(1).astype("float64")
    k, unit = convert(tmp_path, src, "landsat", "K", qa=P("RAW_Landsat_QA_PIXEL_20240427.tif"))
    kn, _ = convert(tmp_path, src, "landsat", "K")
    ok = np.isfinite(kn)
    assert np.allclose(kn[ok], dn[ok] * 0.00341802 + 149.0, atol=1e-3)          # official C2 L2 scaling
    assert 285 < np.nanmean(kn) < 335
    assert np.isfinite(k).sum() <= ok.sum()                                       # QA only removes pixels
    c, _ = convert(tmp_path, src, "landsat", "C")
    assert np.allclose(c[ok], kn[ok] - 273.15, atol=1e-3)


@need_real
def test_modis_product_scale_and_qc(tmp_path):
    src = P("RAW_MODIS_LST_Day_1km_20240430.tif")
    with rasterio.open(src) as r: dn = r.read(1).astype("float64")
    kn, _ = convert(tmp_path, src, "modis", "K")
    ok = np.isfinite(kn)
    assert ok.sum() > 100
    assert np.allclose(kn[ok], dn[ok] * 0.02, atol=1e-3)
    assert ((dn[ok] >= 7500)).all()                                               # MODIS valid range
    k, _ = convert(tmp_path, src, "modis", "K", qa=P("RAW_MODIS_QC_Day_20240430.tif"))
    assert np.isfinite(k).sum() <= ok.sum()


@need_real
def test_decoded_kelvin_and_other_packed_agree_with_landsat(tmp_path):
    ref, _ = convert(tmp_path, P("RAW_Landsat_ST_B10_20240427.tif"), "landsat", "K")
    packed, _ = convert(tmp_path, P("RAW_Landsat_ST_B10_20240427.tif"), "packed", "K",
                        scale=0.00341802, offset=149.0, low=1, high=65535)
    m = np.isfinite(ref)
    assert np.allclose(packed[m], ref[m], atol=1e-3)                              # "Other LST" with metadata values
    decoded = glob.glob(P("Landsat_ST_B10_Kelvin_20240427.tif"))
    if decoded:
        dk, _ = convert(tmp_path, decoded[0], "kelvin", "C")
        assert 10 < np.nanmean(dk) < 60                                           # Celsius of a real scene


def test_ecostress_synthetic_packed(tmp_path):
    """SYNTHETIC: ECOSTRESS LST is 0.02 K per DN, 0 = fill. No public download exists without login."""
    dn = np.zeros((40, 50), "uint16"); dn[5:35, 5:45] = np.random.default_rng(1).integers(14000, 16500, (30, 40))
    src = str(tmp_path / "eco_dn.tif")
    with rasterio.open(src, "w", driver="GTiff", height=40, width=50, count=1, dtype="uint16",
                       crs="EPSG:32644", transform=from_origin(500000, 1900000, 70, 70)) as d:
        d.write(dn, 1)
    k, _ = convert(tmp_path, src, "eco", "K")
    v = dn > 0
    assert np.allclose(k[v], dn[v] * 0.02, atol=1e-3) and np.isnan(k[~v]).all()


def test_packed_product_refuses_float_input(tmp_path):
    src = str(tmp_path / "f.tif")
    with rasterio.open(src, "w", driver="GTiff", height=8, width=8, count=1, dtype="float32",
                       crs="EPSG:32644", transform=from_origin(0, 80, 10, 10)) as d:
        d.write(np.full((8, 8), 300, "float32"), 1)
    with pytest.raises(ValueError, match="integer"):
        convert(tmp_path, src, "landsat", "K")
