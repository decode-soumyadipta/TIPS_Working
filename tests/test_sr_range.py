"""Super-resolution range restoration: the output keeps the input's extremes (numpy only)."""
import os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "AnyTSRpp-superresolution"))
from range_restore import restore_range


def _case(seed=0):
    rng = np.random.RandomState(seed)
    src = 290 + rng.randn(80, 80) * 3
    src[10, 10], src[60, 40] = 340.0, 250.0                # extreme hot and cold pixels
    sr = np.kron(src, np.ones((4, 4)))
    sr = 0.6 * sr + 0.4 * sr.mean()                         # a "compressed" output: both tails pulled in
    return src, sr


def test_extremes_restored_exactly():
    src, sr = _case()
    out = restore_range(sr, np.ones_like(sr, bool), src.ravel())
    assert abs(out.max() - 340.0) < 1e-3 and abs(out.min() - 250.0) < 1e-3
    assert sr.max() < 320                                    # the input to the fix really was compressed


def test_overshoot_is_pulled_back():
    src, _ = _case()
    sr = np.kron(src, np.ones((4, 4))) * 1.0
    sr[5, 5] = 400.0                                         # sharpening overshoot beyond the input maximum
    out = restore_range(sr, np.ones_like(sr, bool), src.ravel())
    assert out.max() <= 340.0 + 1e-3


def test_order_and_nodata_kept():
    src, sr = _case()
    valid = np.ones_like(sr, bool); valid[:8] = False
    sr = sr.copy(); sr[~valid] = np.nan
    out = restore_range(sr, valid, src[valid[::4, ::4]].ravel() if False else src.ravel())
    assert np.isnan(out[~valid]).all()
    a, b = sr[valid], out[valid]
    idx = np.argsort(a)[::997]
    assert (np.diff(b[idx]) >= -1e-4).all()                  # monotonic: structure unchanged
    assert abs(np.percentile(out[valid], 50) - np.percentile(src, 50)) < 0.5


def test_tiny_or_empty_input_is_left_alone():
    sr = np.random.rand(10, 10)
    out = restore_range(sr, np.zeros_like(sr, bool), np.arange(100.0))
    assert np.allclose(out, sr)
