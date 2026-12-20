"""Noise reduction and Adaptive Contrast: measured on a real Landsat scene.

Noise is added to the real scene, so the clean image is the ground truth.
Skipped when the Landsat data is absent (tests/fetch_landsat.py).
"""
import glob, os
import numpy as np
import pytest
import rasterio

D = os.environ.get("TIPS_LANDSAT_DIR", os.path.expanduser("~/Developer/landsat_test"))
SRC = sorted(glob.glob(os.path.join(D, "Landsat_ST_B10_Kelvin_*.tif")))
pytest.importorskip("torch")
pytestmark = pytest.mark.skipif(not SRC, reason="run tests/fetch_landsat.py first")
from core import thermal_worker as tw


def run(o, tmp_path, name):
    o = dict(o, output=str(tmp_path / (name + ".tif")), device="cpu")
    tw.run(o)
    with rasterio.open(o["output"]) as r:
        return r.read(1)


@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    d = tmp_path_factory.mktemp("q")
    with rasterio.open(SRC[-1]) as s:
        a = s.read(1)[:700, :800].astype("float32")          # spans a 512-px window boundary
        prof = s.profile
    prof.update(height=a.shape[0], width=a.shape[1], transform=s.transform)
    rng = np.random.default_rng(7)
    noisy = a + rng.normal(0, 0.5, a.shape).astype("float32")
    paths = {}
    for k, arr in (("clean", a), ("noisy", noisy)):
        p = str(d / (k + ".tif"))
        with rasterio.open(p, "w", **prof) as t: t.write(arr, 1)
        paths[k] = p
    return a, noisy, paths, d


def rmse(x, y):
    m = np.isfinite(x) & np.isfinite(y)
    return float(np.sqrt(np.mean((x[m] - y[m]) ** 2)))


def edge_corr(x, ref):
    gx = lambda z: np.hypot(*np.gradient(np.nan_to_num(z, nan=np.nanmean(z))))
    a, b = gx(x).ravel(), gx(ref).ravel()
    return float(np.corrcoef(a, b)[0, 1])


def test_guided_filter_removes_noise_and_keeps_edges(scene, tmp_path):
    clean, noisy, paths, _ = scene
    out = run(dict(input=paths["noisy"], method="guided", strength=0.5, unit="K"), tmp_path, "g")
    assert rmse(out, clean) < 0.75 * rmse(noisy, clean)                # removes a clear share of the noise
    assert edge_corr(out, clean) > edge_corr(noisy, clean)             # edges closer to the truth than the noisy input
    out2 = run(dict(input=paths["clean"], method="guided", strength=0.5, unit="K"), tmp_path, "g2")
    assert rmse(out2, clean) < 0.4                                     # a clean image is only lightly changed


def test_median_removes_spikes(scene, tmp_path):
    clean, _, paths, d = scene
    spiky = clean.copy(); idx = np.random.default_rng(3).integers(0, clean.size, 400)
    spiky.flat[idx] += 25.0
    p = str(d / "spiky.tif")
    with rasterio.open(paths["clean"]) as s, rasterio.open(p, "w", **s.profile) as t: t.write(spiky, 1)
    out = run(dict(input=p, method="median", unit="K"), tmp_path, "m")
    assert rmse(out, clean) < 0.3 * rmse(spiky, clean)


def test_contrast_improves_detail_keeps_values_and_has_no_tile_seams(scene, tmp_path):
    clean, _, paths, _ = scene
    lo, hi = float(np.nanmin(clean)), float(np.nanmax(clean))
    out = run(dict(input=paths["clean"], method="clahe", strength=2.0, range=[lo, hi], unit="K"), tmp_path, "c")
    ok = np.isfinite(out) & np.isfinite(clean)
    assert out[ok].min() >= lo - 1e-3 and out[ok].max() <= hi + 1e-3     # stays inside the original range
    assert abs(float(out[ok].mean() - clean[ok].mean())) < 1.0           # stays near the original values
    loc = lambda z: float(np.nanmean(np.hypot(*np.gradient(z))))
    assert loc(out) > loc(clean)                                         # more local contrast
    d = np.abs(np.diff(out, axis=1))                                     # seam check across the 512-px window edge
    assert d[:, 511].mean() < 2.0 * np.nanmean(d)
    d = np.abs(np.diff(out, axis=0))
    assert d[511, :].mean() < 2.0 * np.nanmean(d)


def test_guided_beats_median_at_higher_noise(scene, tmp_path):
    """At sigma 1 K the guided filter must be better than the 3x3 median on error and on edges."""
    clean, _, paths, d = scene
    n = clean + np.random.default_rng(11).normal(0, 1.0, clean.shape).astype("float32")
    p = str(d / "n1.tif")
    with rasterio.open(paths["clean"]) as s, rasterio.open(p, "w", **s.profile) as t: t.write(n, 1)
    g = run(dict(input=p, method="guided", strength=1.0, unit="K"), tmp_path, "g1")
    m = run(dict(input=p, method="median", unit="K"), tmp_path, "m1")
    assert rmse(g, clean) < rmse(m, clean) and edge_corr(g, clean) > edge_corr(m, clean)
