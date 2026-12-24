"""Radiometric range restoration for super-resolved thermal images (numpy only).

Tile blending and the network's smoothing pull the hottest and coldest pixels of the result toward the
mean, so the output's upper range ended up well below the input's while the lower range looked fine.
Quantile matching puts the result's value distribution back onto the input's, with a dense grid in
both tails, so the extremes are restored exactly and the ordering of every pixel (the image structure)
is kept.
"""
import numpy as np

# Percentiles to match: coarse in the middle, dense in both tails where extreme data live.
_QUANTILES = np.unique(np.concatenate([
    [0.0, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0],
    np.linspace(7.5, 92.5, 69),
    [95.0, 97.0, 98.0, 99.0, 99.5, 99.75, 99.9, 99.95, 99.975, 99.99, 99.995, 99.999, 100.0],
]))


def _sample(values, limit=4_000_000):
    """The values, or an evenly spaced subset (tails are kept by adding the exact min and max)."""
    if values.size <= limit:
        return values
    step = int(np.ceil(values.size / float(limit)))
    s = values[::step]
    return np.concatenate([s, [values.min(), values.max()]])


def restore_range(sr, sr_valid, src_values):
    """Return ``sr`` with its valid pixels mapped so their distribution equals ``src_values``'s.

    ``sr``        2-D float array (the super-resolved image)
    ``sr_valid``  bool mask of its valid pixels
    ``src_values`` 1-D array of the input image's valid pixel values
    NoData pixels are untouched. Does nothing when either side has too little data.
    """
    out = np.array(sr, dtype=np.float32, copy=True)
    if src_values is None or src_values.size < 16 or not np.any(sr_valid):
        return out
    vals = sr[sr_valid].astype(np.float64)
    if vals.size < 16:
        return out
    src_q = np.percentile(_sample(vals), _QUANTILES)
    dst_q = np.percentile(_sample(np.asarray(src_values, dtype=np.float64)), _QUANTILES)
    # exact extremes (percentile sampling may miss them on huge arrays)
    src_q[0], src_q[-1] = float(vals.min()), float(vals.max())
    dst_q[0], dst_q[-1] = float(np.min(src_values)), float(np.max(src_values))
    # np.interp needs a strictly increasing x grid. Where several quantiles share one value (flat areas,
    # blocky data) keep the first of the run in the lower half and the last in the upper half, so the
    # coldest value maps to the input minimum and the hottest to the input maximum.
    first = np.concatenate([[True], np.diff(src_q) > 1e-9])
    last = np.concatenate([np.diff(src_q) > 1e-9, [True]])
    keep = np.where(_QUANTILES >= 50.0, last, first)
    keep[0] = keep[-1] = True
    src_q, dst_q = src_q[keep], np.maximum.accumulate(dst_q[keep])
    keep2 = np.concatenate([[True], np.diff(src_q) > 1e-9])
    src_q, dst_q = src_q[keep2], dst_q[keep2]
    if src_q.size < 2:
        return out
    out[sr_valid] = np.interp(vals, src_q, dst_q).astype(np.float32)
    return out
