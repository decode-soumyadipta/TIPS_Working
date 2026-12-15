"""
TIPS Display Engine
===================

The value ranges behind every raster stretch, computed from the data itself.

Why this is a module and not inline in the panel
------------------------------------------------
A stretch is a *statistical* statement about the data ("show me the middle 98%
of values"), and getting it wrong is the commonest way a thermal image is
misread: an image stretched to its own extremes looks dramatic and says nothing,
while two images stretched to different ranges cannot be compared at all even
though they look comparable. Keeping the computation here means the numbers
shown in the panel, the numbers written into the renderer and the numbers
reported to the user are the same numbers.

All statistics come from the layer's own data provider, so they respect NoData
and the band the caller asks for, and large rasters are sampled rather than read
whole.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

#: Stretch methods offered, as ``(label, key)``.
STRETCH_METHODS = [
    ("None (raw values)", "none"),
    ("Minimum / maximum", "minmax"),
    ("Percent clip (cumulative count cut)", "percent"),
    ("Standard deviation", "stddev"),
    ("Custom range", "custom"),
]

#: Where the statistics are measured.
STAT_EXTENTS = [
    ("Whole raster", "whole"),
    ("Current map view", "canvas"),
]

#: Accuracy of the statistics.
STAT_ACCURACY = [
    ("Estimated (fast)", "estimated"),
    ("Exact (reads every pixel)", "exact"),
]

DEFAULT_PERCENT_LOW = 2.0
DEFAULT_PERCENT_HIGH = 98.0
DEFAULT_STDDEV = 2.0


def band_names(layer) -> List[Tuple[str, int]]:
    """``[(label, band_number), ...]`` for a raster layer."""
    out = []
    for i in range(1, layer.bandCount() + 1):
        name = layer.bandName(i) or "Band {}".format(i)
        out.append((name, i))
    return out


def band_range(layer, band: int, method: str, extent=None, accuracy: str = "estimated",
               percent_low: float = DEFAULT_PERCENT_LOW,
               percent_high: float = DEFAULT_PERCENT_HIGH,
               std_dev: float = DEFAULT_STDDEV,
               custom: Optional[Tuple[float, float]] = None) -> Dict[str, Any]:
    """The display range a stretch method implies for one band.

    Args:
        method: One of the keys in :data:`STRETCH_METHODS`.
        extent: Restrict statistics to this rectangle, or None for the whole raster.
        accuracy: ``"estimated"`` samples the raster; ``"exact"`` reads all of it.
        percent_low/percent_high: Percentile bounds for ``"percent"``.
        std_dev: Multiplier for ``"stddev"``; the range is mean +/- n * sigma.
        custom: Explicit ``(minimum, maximum)`` for ``"custom"``.

    Returns:
        ``{"min", "max", "source", "stats"}``. ``stats`` carries the band's
        minimum, maximum, mean and standard deviation so the panel can show what
        the stretch was derived from rather than only its result.
    """
    from qgis.core import QgsRasterBandStats, QgsRectangle

    provider = layer.dataProvider()
    sample = 0 if accuracy == "exact" else 250000
    # The statistics calls take a rectangle, not an optional one: an empty
    # rectangle is how "the whole raster" is expressed. Passing None raises,
    # and a raised exception here would leave the display silently unchanged.
    if extent is None:
        extent = QgsRectangle()
    flags = (QgsRasterBandStats.Min | QgsRasterBandStats.Max
             | QgsRasterBandStats.Mean | QgsRasterBandStats.StdDev)
    st = provider.bandStatistics(band, flags, extent, sample)
    stats = {"min": st.minimumValue, "max": st.maximumValue,
             "mean": st.mean, "std": st.stdDev}

    if method == "custom" and custom is not None:
        lo, hi = float(custom[0]), float(custom[1])
        source = "the range you typed"
    elif method == "percent":
        lo, hi = provider.cumulativeCut(band, percent_low / 100.0, percent_high / 100.0,
                                        extent, sample)
        source = "the {:g}% to {:g}% cumulative cut".format(percent_low, percent_high)
    elif method == "stddev":
        lo = st.mean - std_dev * st.stdDev
        hi = st.mean + std_dev * st.stdDev
        # Never claim a range wider than the data actually spans.
        lo = max(lo, st.minimumValue)
        hi = min(hi, st.maximumValue)
        source = "mean +/- {:g} standard deviations".format(std_dev)
    elif method == "minmax":
        lo, hi = st.minimumValue, st.maximumValue
        source = "the band minimum and maximum"
    else:
        lo, hi = st.minimumValue, st.maximumValue
        source = "no stretch; values are drawn as stored"

    if not (isinstance(lo, float) and math.isfinite(lo)):
        lo = st.minimumValue
    if not (isinstance(hi, float) and math.isfinite(hi)):
        hi = st.maximumValue
    if hi <= lo:
        # A degenerate range would render the whole band one flat colour; widen
        # it minimally rather than silently producing a blank image.
        hi = lo + (abs(lo) * 1e-6 or 1e-6)

    return {"min": float(lo), "max": float(hi), "source": source, "stats": stats,
            "estimated": accuracy != "exact"}


def describe(result: Dict[str, Any], unit: str = "") -> str:
    """One-line summary of a computed range, for the panel's status line."""
    s = result["stats"]
    u = (" " + unit) if unit else ""
    # Sampled statistics can miss the true extremes by a noticeable margin, so
    # a range derived from them is labelled rather than presented as measured.
    qualifier = "approximately " if result.get("estimated") else ""
    return ("Displaying {:.9g} to {:.9g}{} from {}. Band range {}{:.9g} to {:.9g}{}, "
            "mean {:.9g}, sigma {:.9g}.".format(
                result["min"], result["max"], u, result["source"],
                qualifier, s["min"], s["max"], u, s["mean"], s["std"]))
