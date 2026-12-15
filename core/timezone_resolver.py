"""
TIPS Offline Civil Time-Zone Resolver
=====================================

Converts a UTC acquisition instant into the *civil* local time in force at a
ground position, fully offline.

Why longitude alone is not good enough
--------------------------------------
Dividing longitude by 15 gives mean solar time, which is frequently not the
time on the clock at the scene:

* China runs one zone (UTC+8) across ~62 degrees of longitude, so a western
  scene such as Jiuquan comes out two hours early.
* Iran (UTC+3:30), Afghanistan (UTC+4:30) and India (UTC+5:30) use half-hour
  offsets that no whole-hour rounding can produce.
* Daylight-saving rules differ by country and change over time -- Iran, Jordan,
  Syria and Mexico abolished DST in 2022 and Egypt reinstated it in 2023 -- so
  the correct offset depends on the acquisition *date*, not just the location.

How it resolves
---------------
1. The scene centre is located in QGIS's bundled Natural Earth admin-1
   boundaries (``world_map.gpkg``), giving the country and province.
2. The country and province select an IANA time-zone: exactly for single-zone
   countries, by province rule where one is defined, and otherwise by the
   nearest zone reference city *within that country* from ``zone.tab``.
3. The instant is converted with the IANA tz database, including the historical
   DST rules in force on that date.

Several copies of the tz database can be installed side by side (QGIS's own
Python and the TIPS_env interpreter each ship one), and an out-of-date copy
gives wrong offsets for any country whose rules changed after it was built. The
resolver reads every copy it can find and uses the **newest** release.

Only when no boundary data is available at all does it fall back to a
longitude-based offset, and the result is then explicitly labelled as a solar
approximation rather than presented as civil time.
"""

from __future__ import annotations

import glob
import io
import logging
import math
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

try:
    from osgeo import ogr
    HAS_OGR = True
except ImportError:  # pragma: no cover
    HAS_OGR = False


# Countries whose zone depends on the province in a way that nearest-city
# matching gets wrong. China is the important case: official time is UTC+8
# nationwide, while IANA assigns Xinjiang its own zone -- and Urumqi is the
# nearest zone city to much of western China (e.g. Gansu), which would otherwise
# pull those scenes onto Xinjiang time.
#
# Ukraine follows the IANA assignment "Europe/Kyiv -- most of Ukraine" with
# Europe/Simferopol reserved for Crimea. Without this rule the nearest-city
# heuristic puts eastern oblasts such as Donetsk on Simferopol (Moscow) time
# simply because Simferopol is geographically closer than Kyiv.
#
# Values are tuples of equivalent names, tried in order, because zones get
# renamed between tz releases (Europe/Kiev became Europe/Kyiv in 2022b) and an
# older database only carries the old name.
_PROVINCE_ZONE = {
    ("CN", "Xinjiang"): ("Asia/Urumqi",),
}
_COUNTRY_DEFAULT_ZONE = {
    "CN": ("Asia/Shanghai",),
    "UA": ("Europe/Kyiv", "Europe/Kiev"),
}

_lock = threading.Lock()
_state: Dict[str, Any] = {}


# ─────────────────────────────────────────────────────────────────────────────
# Data discovery
# ─────────────────────────────────────────────────────────────────────────────

def _find_world_boundaries() -> Optional[str]:
    """Locates QGIS's bundled Natural Earth ``world_map.gpkg``."""
    candidates: List[str] = []

    try:
        from qgis.core import QgsApplication
        pkg = QgsApplication.pkgDataPath()
        if pkg:
            candidates.append(os.path.join(pkg, "resources", "data", "world_map.gpkg"))
    except Exception:
        pass

    prefix = os.environ.get("QGIS_PREFIX_PATH")
    if prefix:
        candidates.append(os.path.join(prefix, "resources", "data", "world_map.gpkg"))

    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramW6432", r"C:\Program Files"),
                 r"C:\OSGeo4W", r"C:\OSGeo4W64"):
        if root:
            candidates.extend(glob.glob(os.path.join(root, "QGIS*", "apps", "qgis*", "resources", "data", "world_map.gpkg")))
            candidates.extend(glob.glob(os.path.join(root, "apps", "qgis*", "resources", "data", "world_map.gpkg")))

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _parse_olson_version(pytz_init: str) -> str:
    try:
        with io.open(pytz_init, "r", encoding="utf-8") as fh:
            m = re.search(r"OLSON_VERSION\s*=\s*['\"]([0-9]{4}[a-z]?)['\"]", fh.read())
        return m.group(1) if m else ""
    except OSError:
        return ""


def _find_tz_databases() -> List[Tuple[str, str]]:
    """Returns ``(olson_version, zoneinfo_dir)`` for every pytz copy found,
    newest first."""
    dirs: List[str] = []

    try:
        import pytz
        dirs.append(os.path.dirname(pytz.__file__))
    except ImportError:
        pass

    # The TIPS_env interpreter usually carries a much newer tz database than
    # QGIS's bundled Python.
    try:
        try:
            from .device_utils import get_conda_python_path
        except (ImportError, ValueError):
            from core.device_utils import get_conda_python_path
        py = get_conda_python_path()
        if py and os.path.isfile(py):
            dirs.append(os.path.join(os.path.dirname(py), "Lib", "site-packages", "pytz"))
    except Exception:
        pass

    for sp in sys.path:
        if sp and os.path.isdir(os.path.join(sp, "pytz")):
            dirs.append(os.path.join(sp, "pytz"))

    seen = set()
    found: List[Tuple[str, str]] = []
    for d in dirs:
        d = os.path.normcase(os.path.abspath(d))
        if d in seen:
            continue
        seen.add(d)
        zdir = os.path.join(d, "zoneinfo")
        if os.path.isfile(os.path.join(zdir, "zone.tab")):
            found.append((_parse_olson_version(os.path.join(d, "__init__.py")), zdir))

    # "2026c" > "2020a" compares correctly as a string (4-digit year + letter).
    found.sort(key=lambda t: t[0], reverse=True)
    return found


def _parse_iso6709(coord: str) -> Tuple[float, float]:
    """Parses zone.tab coordinates such as ``+3114+12128`` or ``+313200+0350542``."""
    m = re.match(r"([+-])(\d+)([+-])(\d+)", coord)
    if not m:
        raise ValueError(coord)
    lat_s, lat_d, lon_s, lon_d = m.groups()

    def _dms(digits: str, deg_len: int) -> float:
        deg = int(digits[:deg_len])
        mins = int(digits[deg_len:deg_len + 2])
        secs = int(digits[deg_len + 2:deg_len + 4] or 0)
        return deg + mins / 60.0 + secs / 3600.0

    lat = _dms(lat_d, 2) * (1 if lat_s == "+" else -1)
    lon = _dms(lon_d, 3) * (1 if lon_s == "+" else -1)
    return lat, lon


def _load_zone_table(zoneinfo_dir: str) -> Dict[str, List[Tuple[str, float, float]]]:
    table: Dict[str, List[Tuple[str, float, float]]] = {}
    with io.open(os.path.join(zoneinfo_dir, "zone.tab"), "r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            try:
                lat, lon = _parse_iso6709(parts[1])
            except ValueError:
                continue
            table.setdefault(parts[0].upper(), []).append((parts[2], lat, lon))
    return table


def _init_state() -> None:
    with _lock:
        if _state.get("ready"):
            return
        _state["ready"] = True

        dbs = _find_tz_databases()
        _state["tz_version"] = dbs[0][0] if dbs else ""
        _state["zoneinfo_dir"] = dbs[0][1] if dbs else None
        _state["zone_table"] = _load_zone_table(dbs[0][1]) if dbs else {}
        _state["tz_cache"] = {}

        _state["boundaries_path"] = _find_world_boundaries() if HAS_OGR else None
        _state["boundaries_ds"] = None
        _state["point_cache"] = {}

        if not dbs:
            logger.warning("No IANA tz database found; local time falls back to a solar approximation.")
        if not _state["boundaries_path"]:
            logger.warning("QGIS world boundaries not found; local time falls back to a solar approximation.")


# ─────────────────────────────────────────────────────────────────────────────
# Lookups
# ─────────────────────────────────────────────────────────────────────────────

def _locate(lat: float, lon: float) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Returns ``(iso_a2, country_name, province)`` for a point, or Nones."""
    path = _state.get("boundaries_path")
    if not path:
        return None, None, None

    key = (round(lat, 3), round(lon, 3))
    cache = _state["point_cache"]
    if key in cache:
        return cache[key]

    with _lock:
        if _state["boundaries_ds"] is None:
            _state["boundaries_ds"] = ogr.Open(path, 0)
        ds = _state["boundaries_ds"]
        result: Tuple[Optional[str], Optional[str], Optional[str]] = (None, None, None)
        if ds is not None:
            layer = ds.GetLayerByName("states_provinces") or ds.GetLayer(0)
            pt = ogr.Geometry(ogr.wkbPoint)
            pt.AddPoint_2D(float(lon), float(lat))
            layer.SetSpatialFilter(pt)
            try:
                for feat in layer:
                    geom = feat.GetGeometryRef()
                    if geom is not None and geom.Intersects(pt):
                        result = (
                            (feat.GetField("iso_a2") or "").upper() or None,
                            feat.GetField("admin"),
                            feat.GetField("name"),
                        )
                        break
            finally:
                layer.SetSpatialFilter(None)
                layer.ResetReading()

    cache[key] = result
    return result


def _haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _first_available(names) -> Optional[str]:
    """First zone name present in the selected tz database."""
    zdir = _state.get("zoneinfo_dir")
    for name in names:
        if zdir and os.path.isfile(os.path.join(zdir, *name.split("/"))):
            return name
    return names[0] if names else None


def _pick_zone(cc: Optional[str], province: Optional[str], lat: float, lon: float) -> Optional[str]:
    table = _state.get("zone_table") or {}
    if cc:
        if (cc, province) in _PROVINCE_ZONE:
            return _first_available(_PROVINCE_ZONE[(cc, province)])
        if cc in _COUNTRY_DEFAULT_ZONE:
            return _first_available(_COUNTRY_DEFAULT_ZONE[cc])
        zones = table.get(cc)
        if zones:
            if len(zones) == 1:
                return zones[0][0]
            return min(zones, key=lambda z: _haversine_km(lat, lon, z[1], z[2]))[0]
    return None


def _tzinfo(zone: str):
    cache = _state["tz_cache"]
    if zone in cache:
        return cache[zone]
    zdir = _state.get("zoneinfo_dir")
    tz = None
    if zdir:
        fpath = os.path.join(zdir, *zone.split("/"))
        if os.path.isfile(fpath):
            try:
                # pytz's TZif reader is version-independent: the rules come from
                # the file, so an old pytz module can load a newer database.
                from pytz.tzfile import build_tzinfo
                with open(fpath, "rb") as fh:
                    tz = build_tzinfo(zone, fh)
            except Exception as exc:
                logger.debug("pytz could not read %s: %s", fpath, exc)
                try:
                    from dateutil.tz import tzfile
                    tz = tzfile(fpath)
                except Exception as exc2:
                    logger.debug("dateutil could not read %s: %s", fpath, exc2)
    cache[zone] = tz
    return tz


def _fmt_offset(td: Optional[timedelta]) -> str:
    if td is None:
        return "+00:00"
    total = int(td.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return "{}{:02d}:{:02d}".format(sign, total // 3600, (total % 3600) // 60)


def resolve_local_time(dt_utc: datetime, lat: float, lon: float) -> Dict[str, Any]:
    """Converts a UTC instant to the civil local time at a ground position.

    Returns a dictionary with ``local_datetime`` (aware datetime), ``zone``
    (IANA name, or ``None`` for the solar fallback), ``abbreviation``,
    ``utc_offset`` (``"+05:30"``), ``is_dst``, ``country``, ``country_code``,
    ``province``, ``method`` and ``tz_version``.
    """
    _init_state()
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    dt_utc = dt_utc.astimezone(timezone.utc)

    cc, country, province = _locate(lat, lon)
    zone = _pick_zone(cc, province, lat, lon)
    tz = _tzinfo(zone) if zone else None

    if tz is not None:
        if hasattr(tz, "normalize"):
            local = tz.normalize(dt_utc.astimezone(tz))
        else:
            local = dt_utc.astimezone(tz)
        dst = local.dst()
        return {
            "local_datetime": local,
            "zone": zone,
            "abbreviation": local.tzname() or "",
            "utc_offset": _fmt_offset(local.utcoffset()),
            "is_dst": bool(dst and dst.total_seconds() != 0),
            "country": country,
            "country_code": cc,
            "province": province,
            "method": "civil",
            "tz_version": _state.get("tz_version", ""),
        }

    # Solar fallback -- labelled as such by the caller.
    offset_h = int(round(lon / 15.0))
    local = dt_utc.astimezone(timezone(timedelta(hours=offset_h)))
    return {
        "local_datetime": local,
        "zone": None,
        "abbreviation": "",
        "utc_offset": _fmt_offset(timedelta(hours=offset_h)),
        "is_dst": False,
        "country": country,
        "country_code": cc,
        "province": province,
        "method": "solar_approximation",
        "tz_version": _state.get("tz_version", ""),
    }
