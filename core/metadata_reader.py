"""
TIPS Raster Sidecar Metadata Reader
===================================

Locates and parses the acquisition metadata file that satellite vendors ship
alongside each scene, and derives the acquisition time in UTC, Indian Standard
Time and scene-local time, plus a day/night classification.

Everything here is computed locally. No network service, timezone web API or
online ephemeris is contacted; the solar position falls back to a closed-form
NOAA algorithm evaluated in pure Python so the tool works fully offline.

Discovery strategy
------------------
Vendors are inconsistent about naming, so the reader looks in the raster's own
directory for JSON sidecars and scores them:

  1. ``<stem>.json`` / ``<stem>_metadata.json``   -- exact stem match, best
  2. ``metadata.json`` / ``<productid>.json``     -- product-level sidecar
  3. any ``*.json`` whose STAC ``id`` is a prefix of the raster stem

That last rule is what links a derived product such as
``20231203_202513_HS1_SBT_Celsius_sr_x4.tif`` back to the original
``metadata.json`` whose ``id`` is ``20231203_202513_HS1_SBT``.
"""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

try:
    from . import raster_io as rio
except (ImportError, ValueError):  # pragma: no cover - direct-script fallback
    from core import raster_io as rio

logger = logging.getLogger(__name__)

# Indian Standard Time is a fixed UTC+05:30 offset with no daylight saving,
# so it can be represented exactly without a timezone database.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")

# Keys under which vendors commonly store the acquisition instant.
_DATETIME_KEYS = (
    "datetime",
    "acquisition_datetime",
    "acquisitionDate",
    "acquisition_date",
    "start_datetime",
    "sensing_time",
    "SENSING_TIME",
    "imaging_time",
    "date_time",
    "DATE_ACQUIRED",
)

_SUN_ELEV_KEYS = (
    "view:sun_elevation",
    "sun_elevation",
    "SUN_ELEVATION",
    "solar_elevation",
)


# ─────────────────────────────────────────────────────────────────────────────
# Sidecar discovery
# ─────────────────────────────────────────────────────────────────────────────

def find_metadata_file(raster_path: str | os.PathLike) -> Path | None:
    """Returns the metadata JSON that belongs to ``raster_path``, or None.

    The raster's own directory is searched first, with the usual tiers. Parent
    directories are consulted only by identity: a vendor delivery unpacks its
    frames into ``<scene>/<scene>_frames/`` while ``metadata.json`` stays in
    ``<scene>/``, so a frame's metadata legitimately lives one level up. A
    parent sidecar is accepted only when its own identifier names this frame
    -- never merely because it is nearby, which would attach a neighbouring
    scene's acquisition time to the wrong image.
    """
    raster = Path(raster_path)
    folder = raster.parent
    stem = raster.stem

    found = _find_in_folder(folder, stem)
    if found is not None:
        return found

    # Tier 4 -- by identity only, in the folders above.
    parent = folder.parent
    for _ in range(2):
        if parent == parent.parent or not parent.is_dir():
            break
        for candidate in sorted(parent.glob("*.json")):
            if _names_this_frame(candidate, stem):
                return candidate
        parent = parent.parent
    return None


def _names_this_frame(candidate: Path, stem: str) -> bool:
    """Whether a metadata document's own identifier names this image."""
    try:
        with open(candidate, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    doc_id = str(doc.get("id", "") or "")
    return bool(doc_id) and stem.lower().startswith(doc_id.lower())


def _find_in_folder(folder: Path, stem: str) -> Path | None:
    """The same-folder search tiers."""
    if not folder.is_dir():
        return None

    # Tier 1 -- exact stem matches.
    for candidate in (
        folder / f"{stem}.json",
        folder / f"{stem}_metadata.json",
        folder / f"{stem}.meta.json",
    ):
        if candidate.is_file():
            return candidate

    json_files = sorted(folder.glob("*.json"))
    if not json_files:
        return None

    # Tier 2 -- a generic product-level sidecar.
    for name in ("metadata.json", "stac.json", "item.json"):
        candidate = folder / name
        if candidate.is_file():
            return candidate

    # Tier 3 -- a sidecar whose STAC id prefixes this raster's stem, which is
    # how derived products (Celsius, super-resolved, coregistered) stay linked
    # to the original acquisition metadata.
    for candidate in json_files:
        try:
            with open(candidate, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        doc_id = str(doc.get("id", "") or "")
        if doc_id and stem.startswith(doc_id):
            return candidate
        if candidate.stem and stem.startswith(candidate.stem):
            return candidate

    return None


# ─────────────────────────────────────────────────────────────────────────────
# Parsing helpers
# ─────────────────────────────────────────────────────────────────────────────

def _deep_find(doc: Any, keys: tuple[str, ...], _depth: int = 0) -> Any:
    """Depth-first search for the first value stored under any of ``keys``."""
    if _depth > 6:
        return None
    if isinstance(doc, dict):
        for key in keys:
            if key in doc and doc[key] not in (None, ""):
                return doc[key]
        for value in doc.values():
            found = _deep_find(value, keys, _depth + 1)
            if found is not None:
                return found
    elif isinstance(doc, list):
        for value in doc:
            found = _deep_find(value, keys, _depth + 1)
            if found is not None:
                return found
    return None


def parse_datetime(raw: Any) -> datetime | None:
    """Parses a vendor timestamp into a timezone-aware UTC datetime.

    Timestamps with no explicit offset are treated as UTC, which is the
    near-universal convention for satellite acquisition metadata.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw
    else:
        text = str(raw).strip()
        if not text:
            return None
        # Python's fromisoformat historically rejects a trailing "Z".
        normalized = text.replace("Z", "+00:00").replace("z", "+00:00")
        dt = None
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            for fmt in (
                "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y%m%d_%H%M%S", "%Y%m%dT%H%M%S",
            ):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _scene_longitude(doc: dict) -> float | None:
    """Best-effort scene centre longitude, used for local-time derivation."""
    bbox = doc.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        try:
            return (float(bbox[0]) + float(bbox[2])) / 2.0
        except (TypeError, ValueError):
            pass
    geom = doc.get("geometry")
    if isinstance(geom, dict):
        coords = geom.get("coordinates")
        lons: list[float] = []

        def _walk(node: Any, depth: int = 0) -> None:
            if depth > 5:
                return
            if (isinstance(node, (list, tuple)) and len(node) == 2
                    and all(isinstance(v, (int, float)) for v in node)):
                lons.append(float(node[0]))
            elif isinstance(node, (list, tuple)):
                for item in node:
                    _walk(item, depth + 1)

        _walk(coords)
        if lons:
            return sum(lons) / len(lons)
    return None


def _scene_latitude(doc: dict) -> float | None:
    bbox = doc.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        try:
            return (float(bbox[1]) + float(bbox[3])) / 2.0
        except (TypeError, ValueError):
            pass
    geom = doc.get("geometry")
    if isinstance(geom, dict):
        lats: list[float] = []

        def _walk(node: Any, depth: int = 0) -> None:
            if depth > 5:
                return
            if (isinstance(node, (list, tuple)) and len(node) == 2
                    and all(isinstance(v, (int, float)) for v in node)):
                lats.append(float(node[1]))
            elif isinstance(node, (list, tuple)):
                for item in node:
                    _walk(item, depth + 1)

        _walk(geom.get("coordinates"))
        if lats:
            return sum(lats) / len(lats)
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Solar geometry (offline, closed form)
# ─────────────────────────────────────────────────────────────────────────────

def solar_elevation_deg(dt_utc: datetime, lat_deg: float, lon_deg: float) -> float:
    """Solar elevation angle in degrees for an instant and ground position.

    Implements the standard NOAA low-precision solar position equations
    (accurate to roughly 0.1 deg over 1950-2050), which is far more than enough
    to decide day vs. night and needs no ephemeris file or network access.
    """
    # Julian day / Julian century.
    jd = dt_utc.timestamp() / 86400.0 + 2440587.5
    jc = (jd - 2451545.0) / 36525.0

    geom_mean_long = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360.0
    geom_mean_anom = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
    eccent = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)

    m_rad = math.radians(geom_mean_anom)
    sun_eq_ctr = (
        math.sin(m_rad) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
        + math.sin(2 * m_rad) * (0.019993 - 0.000101 * jc)
        + math.sin(3 * m_rad) * 0.000289
    )
    sun_true_long = geom_mean_long + sun_eq_ctr
    sun_app_long = sun_true_long - 0.00569 - 0.00478 * math.sin(
        math.radians(125.04 - 1934.136 * jc)
    )

    mean_obliq = 23.0 + (26.0 + ((21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813)))) / 60.0) / 60.0
    obliq_corr = mean_obliq + 0.00256 * math.cos(math.radians(125.04 - 1934.136 * jc))

    decl = math.degrees(math.asin(
        math.sin(math.radians(obliq_corr)) * math.sin(math.radians(sun_app_long))
    ))

    var_y = math.tan(math.radians(obliq_corr / 2.0)) ** 2
    eq_of_time = 4.0 * math.degrees(
        var_y * math.sin(2 * math.radians(geom_mean_long))
        - 2 * eccent * math.sin(m_rad)
        + 4 * eccent * var_y * math.sin(m_rad) * math.cos(2 * math.radians(geom_mean_long))
        - 0.5 * var_y * var_y * math.sin(4 * math.radians(geom_mean_long))
        - 1.25 * eccent * eccent * math.sin(2 * m_rad)
    )

    minutes_utc = dt_utc.hour * 60.0 + dt_utc.minute + dt_utc.second / 60.0
    true_solar_time = (minutes_utc + eq_of_time + 4.0 * lon_deg) % 1440.0
    hour_angle = true_solar_time / 4.0 - 180.0
    if hour_angle < -180.0:
        hour_angle += 360.0

    lat_rad = math.radians(lat_deg)
    decl_rad = math.radians(decl)
    cos_zenith = (
        math.sin(lat_rad) * math.sin(decl_rad)
        + math.cos(lat_rad) * math.cos(decl_rad) * math.cos(math.radians(hour_angle))
    )
    cos_zenith = max(-1.0, min(1.0, cos_zenith))
    return 90.0 - math.degrees(math.acos(cos_zenith))


def classify_day_night(sun_elev_deg: float | None) -> str:
    """Maps a solar elevation angle onto a standard illumination class."""
    if sun_elev_deg is None:
        return "Unknown"
    if sun_elev_deg > 0.0:
        return "Day"
    if sun_elev_deg > -6.0:
        return "Twilight (Civil)"
    if sun_elev_deg > -12.0:
        return "Twilight (Nautical)"
    if sun_elev_deg > -18.0:
        return "Twilight (Astronomical)"
    return "Night"


# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

def read_acquisition_info(raster_path: str | os.PathLike) -> dict[str, Any]:
    """Reads acquisition metadata for a raster and formats its times.

    Returns a dictionary that is always safe to display. When no sidecar is
    found, ``found`` is False and ``message`` carries a short explanation --
    callers should show that instead of inventing values.

    Keys when ``found`` is True:
        metadata_file, datetime_utc, datetime_ist, datetime_local,
        local_utc_offset, day_night, sun_elevation_deg, platform, gsd_m,
        cloud_cover_pct, scene_lat, scene_lon, epsg, extra
    """
    # An image inside a frames archive is addressed through GDAL's virtual
    # filesystem. Path() would rewrite those separators and destroy the prefix,
    # so the reference is reduced to the archive on disk first -- the sidecar
    # sits beside that, not beside the member.
    raster = Path(rio.local_source_path(str(raster_path)))
    meta_file = find_metadata_file(raster)

    if meta_file is None:
        return {
            "found": False,
            "message": "No metadata file found at the image folder.",
            "metadata_file": None,
        }

    try:
        with open(meta_file, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        logger.warning("Could not parse metadata sidecar %s: %s", meta_file, exc)
        return {
            "found": False,
            "message": f"Metadata file found but could not be parsed: {meta_file.name}",
            "metadata_file": str(meta_file),
        }

    if not isinstance(doc, dict):
        return {
            "found": False,
            "message": f"Metadata file has an unexpected structure: {meta_file.name}",
            "metadata_file": str(meta_file),
        }

    props = doc.get("properties") if isinstance(doc.get("properties"), dict) else {}

    dt_utc = parse_datetime(_deep_find(props, _DATETIME_KEYS) or _deep_find(doc, _DATETIME_KEYS))

    lat = _scene_latitude(doc)
    lon = _scene_longitude(doc)

    # Sun elevation: prefer the vendor's own value (it reflects the true
    # per-pixel viewing geometry), and compute it only as a fallback.
    sun_elev = _deep_find(props, _SUN_ELEV_KEYS)
    sun_elev_source = "metadata"
    try:
        sun_elev = float(sun_elev) if sun_elev is not None else None
    except (TypeError, ValueError):
        sun_elev = None
    if sun_elev is None and dt_utc is not None and lat is not None and lon is not None:
        sun_elev = solar_elevation_deg(dt_utc, lat, lon)
        sun_elev_source = "computed"

    day_night = classify_day_night(sun_elev)
    # An explicit vendor day/night flag overrides the geometric classification.
    vendor_flag = props.get("satvu:filter") or props.get("day_night") or props.get("DAY_NIGHT_FLAG")
    if isinstance(vendor_flag, str) and vendor_flag.strip():
        flag = vendor_flag.strip().lower()
        if flag in ("day", "night"):
            day_night = flag.capitalize()

    # Scene-local civil time.
    #
    # Resolved offline from QGIS's bundled country/province boundaries and the
    # IANA tz database, so it reflects the clock actually in use at the scene on
    # that date -- including single-zone countries spanning many degrees of
    # longitude (China), half-hour offsets (Iran, Afghanistan, India) and
    # historical daylight-saving rules. Only if that data is unavailable does it
    # fall back to a longitude-based solar approximation, labelled as such.
    local_dt = None
    local_offset_str = None
    local_label = None
    tz_info: Dict[str, Any] = {}
    if dt_utc is not None and lat is not None and lon is not None:
        try:
            try:
                from .timezone_resolver import resolve_local_time
            except (ImportError, ValueError):
                from core.timezone_resolver import resolve_local_time
            tz_info = resolve_local_time(dt_utc, lat, lon)
        except Exception as exc:
            logger.warning("Civil time-zone resolution failed: %s", exc)
            offset_hours = int(round(lon / 15.0))
            tz_info = {
                "local_datetime": dt_utc.astimezone(timezone(timedelta(hours=offset_hours))),
                "utc_offset": "{:+03d}:00".format(offset_hours),
                "method": "solar_approximation",
            }

        local_dt = tz_info.get("local_datetime")
        local_offset_str = "UTC" + str(tz_info.get("utc_offset", "+00:00"))
        if tz_info.get("method") == "civil":
            abbr = tz_info.get("abbreviation") or ""
            # Numeric-only abbreviations (e.g. "+0430") add nothing beyond the offset.
            abbr_txt = "{} ".format(abbr) if abbr and not abbr.lstrip("+-").isdigit() else ""
            local_label = "{}({})".format(abbr_txt, local_offset_str)
        else:
            local_label = "{} (solar approx.)".format(local_offset_str)

    def _fmt(dt: datetime | None, label: str) -> str:
        if dt is None:
            return "Not available"
        return f"{dt.strftime('%Y-%m-%d %H:%M:%S')} {label}"

    result: dict[str, Any] = {
        "found": True,
        "message": "",
        "metadata_file": str(meta_file),
        "datetime_utc": _fmt(dt_utc, "UTC"),
        "datetime_ist": _fmt(dt_utc.astimezone(IST) if dt_utc else None, "IST"),
        "datetime_local": (
            "{} {}".format(local_dt.strftime("%Y-%m-%d %H:%M:%S"), local_label)
            if local_dt else "Not available"
        ),
        "local_utc_offset": local_offset_str,
        "local_timezone": tz_info.get("zone"),
        "local_is_dst": tz_info.get("is_dst"),
        "local_time_method": tz_info.get("method"),
        "tz_database_version": tz_info.get("tz_version"),
        "country": tz_info.get("country"),
        "province": tz_info.get("province"),
        "acquisition_date": dt_utc.strftime("%Y-%m-%d") if dt_utc else "Not available",
        "day_night": day_night,
        "sun_elevation_deg": round(sun_elev, 3) if sun_elev is not None else None,
        "sun_elevation_source": sun_elev_source if sun_elev is not None else None,
        "platform": props.get("platform") or props.get("mission") or doc.get("platform"),
        "product_id": doc.get("id"),
        "collection": doc.get("collection"),
        "gsd_m": props.get("gsd"),
        "cloud_cover_pct": props.get("eo:cloud_cover"),
        "scene_lat": lat,
        "scene_lon": lon,
        "epsg": props.get("proj:epsg"),
        "sun_azimuth_deg": props.get("view:sun_azimuth"),
        "view_off_nadir_deg": props.get("view:off_nadir"),
        "_datetime_utc_obj": dt_utc,
    }
    return result
