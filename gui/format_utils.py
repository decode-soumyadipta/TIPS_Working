"""
TIPS Coordinate & Extent Formatting Helpers
============================================
Consistent, labeled, unit-aware formatting for geographic/projected coordinates,
raster extents, and corner points -- shared across the statistics, pixel picker,
geo-link, and activity mask widgets so status displays never show bare,
unlabeled numbers.
"""
from __future__ import annotations

import math
from typing import Optional


def decimal_to_dms(decimal_deg: float, is_latitude: bool) -> str:
    """Converts a decimal-degree value to a labeled DMS string, e.g. 32°0'58.6"N."""
    hemisphere = ("N" if decimal_deg >= 0 else "S") if is_latitude else ("E" if decimal_deg >= 0 else "W")
    deg_abs = abs(decimal_deg)
    degrees = int(deg_abs)
    minutes_full = (deg_abs - degrees) * 60.0
    minutes = int(minutes_full)
    seconds = (minutes_full - minutes) * 60.0
    return f"{degrees}°{minutes}'{seconds:.1f}\"{hemisphere}"


def format_lonlat(x: float, y: float, is_geographic: bool, dms: bool = False) -> str:
    """Formats a coordinate pair with explicit axis labels and units.

    For a geographic CRS, `x` is longitude and `y` is latitude (standard GIS
    axis order); the result is labeled "Lat"/"Lon" with degree units (or DMS).
    For a projected CRS, the result is labeled "X"/"Y" with meter units.
    """
    if is_geographic:
        if dms:
            return f"Lat {decimal_to_dms(y, True)}, Lon {decimal_to_dms(x, False)}"
        return f"Lat {y:.5f}°, Lon {x:.5f}°"
    return f"X {x:,.2f} m, Y {y:,.2f} m"


def format_extent_corners(x_min: float, y_min: float, x_max: float, y_max: float, is_geographic: bool) -> dict:
    """Returns labeled corner/extent strings for a bounding box.

    Keys: top_left, top_right, bottom_left, bottom_right, width, height.
    """
    unit = "°" if is_geographic else "m"
    fmt = (lambda v: f"{v:.5f}{unit}") if is_geographic else (lambda v: f"{v:,.2f} {unit}")

    return {
        "top_left": format_lonlat(x_min, y_max, is_geographic),
        "top_right": format_lonlat(x_max, y_max, is_geographic),
        "bottom_left": format_lonlat(x_min, y_min, is_geographic),
        "bottom_right": format_lonlat(x_max, y_min, is_geographic),
        "width": fmt(x_max - x_min),
        "height": fmt(y_max - y_min),
    }


def format_nodata(value: Optional[float]) -> str:
    """Formats a raster NoData value, correctly distinguishing 'not set' (QGIS
    returns NaN, not None, when no NoData value is defined) from a real value."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "Not set"
    return f"{value:.4g}"
