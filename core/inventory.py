"""Data inventory: a searchable index of thermal scenes that stay where they are.

Ingesting a folder never copies anything. For each GeoTIFF found, one record
is written to a single JSON index file: where the image is, where its preview
PNG and metadata JSON are, its footprint (centre and four corners in WGS 84),
capture time, day/night and the other facts the metadata offers.

Searching is spatial (a centre point and a radius in kilometres; 20 km when no
radius is given), by attributes (date range, time of day, day/night, name), or
both together. Every filter narrows the same result set.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import tempfile
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_BUFFER_KM = 20.0
RASTER_EXTENSIONS = (".tif", ".tiff", ".img", ".jp2")
PREVIEW_HINTS = ("thumb", "preview", "quicklook", "browse", "overview")
INDEX_NAME = "inventory_index.json"
INDEX_VERSION = 1


# ─────────────────────────────────────────────────────────────────────────────
# Geometry helpers
# ─────────────────────────────────────────────────────────────────────────────

def _local_xy(lat: float, lon: float, lat0: float, lon0: float) -> Tuple[float, float]:
    """Kilometres east/north of (lat0, lon0); accurate for scenes tens of km across."""
    dlon = (lon - lon0 + 180.0) % 360.0 - 180.0
    return (dlon * math.cos(math.radians(lat0)) * 111.32, (lat - lat0) * 110.57)


def _point_segment_km(p, a, b) -> float:
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def distance_to_footprint_km(lat: float, lon: float, corners: List[List[float]]) -> float:
    """Distance from a point to a scene footprint; 0 when the point is inside it.

    ``corners`` is ``[[lat, lon], ...]`` in order around the footprint.
    """
    pts = [_local_xy(c[0], c[1], lat, lon) for c in corners]
    inside = False
    n = len(pts)
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        if (y1 > 0) != (y2 > 0) and 0 < x1 + (0 - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    if inside:
        return 0.0
    return min(_point_segment_km((0.0, 0.0), pts[i], pts[(i + 1) % n]) for i in range(n))


# ─────────────────────────────────────────────────────────────────────────────
# Reading a scene
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# Mask files (UDM)
# ─────────────────────────────────────────────────────────────────────────────
# Some deliveries ship a "usable data mask" beside each image (Planet: <id>_udm.tif, <id>_udm2.tif).
# They are not scenes. They are never listed on their own; each is attached to its image instead,
# and loaded with it only when the user asks.

_MASK_TOKEN = re.compile(r"(?:^|[_\-.])udm\d*(?:$|[_\-.])", re.IGNORECASE)


def is_mask_file(path: str) -> bool:
    """True for a usable-data-mask raster (a whole ``udm`` / ``udm2`` token in the file name)."""
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    return bool(_MASK_TOKEN.search(stem))


def associate_masks(images: Iterable[str], masks: Iterable[str]) -> Dict[str, List[str]]:
    """Maps each image path to the mask files that belong to it.

    A mask belongs to an image in the same folder when the part of the mask's name before the ``udm``
    token is a prefix of the image's name (``X_3B_udm2.tif`` and ``X_udm.tif`` both belong to
    ``X_3B_AnalyticMS_SR.tif``). A mask with no such prefix belongs to the folder's only image, if
    there is exactly one. Anything else is left unattached, never guessed.
    """
    by_folder: Dict[str, List[str]] = {}
    for img in images:
        by_folder.setdefault(os.path.dirname(os.path.abspath(img)), []).append(os.path.abspath(img))
    out: Dict[str, List[str]] = {}
    for mask in masks:
        mask = os.path.abspath(mask)
        imgs = by_folder.get(os.path.dirname(mask), [])
        stem = os.path.splitext(os.path.basename(mask))[0]
        m = _MASK_TOKEN.search(stem)
        key = stem[:m.start()].rstrip("_-.").lower() if m else ""
        owners = [i for i in imgs if key and os.path.splitext(os.path.basename(i))[0].lower().startswith(key)]
        if not owners and len(imgs) == 1:
            owners = imgs
        for img in owners:
            out.setdefault(img, []).append(mask)
    return {k: sorted(set(v)) for k, v in out.items()}


def _record_id(path: str) -> str:
    return hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()[:16]


def _footprint(path: str) -> Dict[str, Any]:
    """Corners, centre and size of a GeoTIFF in WGS 84. Raises if it has no CRS.

    Uses GDAL, which every QGIS ships. (rasterio is not part of the standard
    Windows QGIS installs, so it must not be required inside QGIS.)
    """
    from osgeo import gdal, osr

    ds = gdal.Open(path)
    if ds is None:
        raise ValueError("cannot open the image")
    try:
        wkt = ds.GetProjection()
        if not wkt:
            raise ValueError("no coordinate system")
        src = osr.SpatialReference()
        src.ImportFromWkt(wkt)
        dst = osr.SpatialReference()
        dst.ImportFromEPSG(4326)
        if hasattr(osr, "OAMS_TRADITIONAL_GIS_ORDER"):            # GDAL 3: keep x = lon, y = lat
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        gt = ds.GetGeoTransform()
        w, h = ds.RasterXSize, ds.RasterYSize

        def at(col, row):
            return gt[0] + col * gt[1] + row * gt[2], gt[3] + col * gt[4] + row * gt[5]

        pts = [at(0, 0), at(w, 0), at(w, h), at(0, h), at(w / 2.0, h / 2.0)]   # UL, UR, LR, LL, centre
        tr = osr.CoordinateTransformation(src, dst)
        ll = [tr.TransformPoint(x, y)[:2] for x, y in pts]                      # (lon, lat)
        code = src.GetAuthorityCode(None)
        crs = "{}:{}".format(src.GetAuthorityName(None), code) if code else wkt
        return {
            "corners": [[round(ll[i][1], 6), round(ll[i][0], 6)] for i in range(4)],
            "centre": [round(ll[4][1], 6), round(ll[4][0], 6)],
            "width": w, "height": h, "bands": ds.RasterCount,
            "crs": crs, "pixel_size": round(float(math.hypot(gt[1], gt[4])), 4),
        }
    finally:
        ds = None


def _pick_preview(folder: str, stem: str) -> Optional[str]:
    """The PNG in the scene folder that best represents this image, if any."""
    try:
        pngs = [f for f in os.listdir(folder) if f.lower().endswith((".png", ".jpg", ".jpeg"))]
    except OSError:
        return None
    best, best_score = None, 0
    for name in pngs:
        low = name.lower()
        score = 1
        if low.startswith(stem.lower()):
            score += 4
        if any(h in low for h in PREVIEW_HINTS):
            score += 2
        if score > best_score:
            best, best_score = name, score
    return os.path.join(folder, best) if best else None


#: Thumbnail files carry this suffix; older (grey) ones lack it and are rebuilt on load.
THUMB_SUFFIX = "_s.png"      # SatVu colour scheme (older "_r.png" rainbow thumbnails are rebuilt)
def _rainbow(t):
    """Maps values in 0..1 to the SatVu default colour scheme (uint8 RGB)."""
    import numpy as np
    try:
        from .satvu_style import STOPS
    except (ImportError, ValueError):
        from core.satvu_style import STOPS
    xs = [a for a, _ in STOPS]
    return np.stack([np.interp(t, xs, [c[i] for _, c in STOPS]) for i in range(3)], axis=-1).astype("uint8")


def _make_thumbnail(path: str, out_png: str, size: int = 256) -> bool:
    """Writes an 8-bit preview of a raster. Returns False if it cannot.

    Single-band rasters (thermal) are shown in a the SatVu colour scheme so differences are
    easy to see in the list. This is only the picture in the list: the raster
    itself is always loaded with its original values and styling.
    """
    try:
        import numpy as np
        from osgeo import gdal
        from PIL import Image

        ds = gdal.Open(path)
        if ds is None:
            return False
        w, h = ds.RasterXSize, ds.RasterYSize
        scale = max(w, h) / float(size)
        ow, oh = max(1, int(w / max(scale, 1))), max(1, int(h / max(scale, 1)))
        rgb = ds.RasterCount >= 3 and ds.GetRasterBand(1).DataType == gdal.GDT_Byte
        arr = []
        for b in ([1, 2, 3] if rgb else [1]):
            band = ds.GetRasterBand(b)
            a = band.ReadAsArray(0, 0, w, h, buf_xsize=ow, buf_ysize=oh).astype("float64")
            nodata = band.GetNoDataValue()
            bad = ~np.isfinite(a)
            if nodata is not None and np.isfinite(nodata):
                bad |= (a == nodata)
            a[bad] = np.nan
            arr.append(a)
        ds = None
        chans = []
        for data in arr:
            good = data[np.isfinite(data)]
            if good.size == 0:
                return False
            lo, hi = np.percentile(good, (2, 98))
            if hi <= lo:
                hi = lo + 1
            chans.append(np.nan_to_num((data - lo) / (hi - lo), nan=0.0).clip(0, 1) * 255)
        if len(chans) == 1:
            t = chans[0] / 255.0
            img = _rainbow(t)
            img[~np.isfinite(arr[0])] = (24, 26, 32)      # no-data stays dark
        else:
            img = np.stack(chans, axis=-1).astype("uint8")
        os.makedirs(os.path.dirname(out_png), exist_ok=True)
        Image.fromarray(img).save(out_png)
        return True
    except Exception as exc:
        logger.warning("Thumbnail failed for %s: %s", path, exc)
        return False


def classify_file(path: str) -> str:
    """"eo" (multiband optical image, used as a base layer), "thermal" (single temperature band) or "other".

    Decided from the file itself: the band count, and for a single band its data type, band label and
    value range (a small decimated read). The file name is never used.
    """
    try:
        from osgeo import gdal
        import numpy as np
        ds = gdal.Open(path)
        if ds is None:
            return "other"
        try:
            if ds.RasterCount >= 2:
                return "eo"
            band = ds.GetRasterBand(1)
            label = ((band.GetDescription() or "") + " " + str((band.GetMetadata() or {}).get("STATISTICS_UNITS", ""))
                     + " " + str(band.GetUnitType() or "")).lower()
            if "temperature" in label or label.strip() in ("k", "kelvin", "celsius"):
                return "thermal"
            if band.DataType not in (gdal.GDT_Float32, gdal.GDT_Float64):
                return "other"
            w, h = ds.RasterXSize, ds.RasterYSize
            f = max(1.0, max(w, h) / 256.0)
            a = band.ReadAsArray(0, 0, w, h, buf_xsize=max(1, int(w / f)), buf_ysize=max(1, int(h / f))).astype("float64")
            nd = band.GetNoDataValue()
            ok = np.isfinite(a)
            if nd is not None and np.isfinite(nd):
                ok &= (a != nd)
            if not ok.any():
                return "other"
            lo, hi = float(a[ok].min()), float(a[ok].max())
            if (150.0 <= lo and hi <= 450.0) or (-120.0 <= lo and hi <= 150.0 and hi - lo > 1.0):
                return "thermal"
            return "other"
        finally:
            ds = None
    except Exception:
        return "other"


def _acquisition(path: str) -> Dict[str, Any]:
    """Capture details from the metadata sidecar beside the image."""
    try:
        try:
            from .metadata_reader import read_acquisition_info
        except (ImportError, ValueError):
            from core.metadata_reader import read_acquisition_info
        info = read_acquisition_info(path)
    except Exception as exc:  # metadata is optional; the image is still indexable
        logger.warning("Metadata read failed for %s: %s", path, exc)
        return {"found": False}
    if not info.get("found"):
        return {"found": False}
    out = {"found": True, "metadata_path": info.get("metadata_file")}
    obj = info.get("_datetime_utc_obj")
    if obj is not None:
        out["utc"] = obj.strftime("%Y-%m-%dT%H:%M:%S")
        ist = obj.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))
        out["ist"] = ist.strftime("%Y-%m-%dT%H:%M:%S")
    local = info.get("datetime_local") or ""
    if local and local != "Not available":
        out["local"] = local[:10] + "T" + local[11:19]
        out["local_label"] = local[20:].strip()
    out["day_night"] = info.get("day_night") or "Unknown"
    for key, name in (("sun_elevation_deg", "sun_elevation"), ("platform", "platform"),
                      ("gsd_m", "gsd_m"), ("cloud_cover_pct", "cloud_pct"),
                      ("view_off_nadir_deg", "off_nadir"), ("collection", "collection"),
                      ("product_id", "product_id"), ("country", "country"),
                      ("province", "province")):
        if info.get(key) is not None:
            out[name] = info[key]
    return out


def _add_local_time(rec: Dict[str, Any]) -> None:
    """Scene-local civil time from the image's own centre, when the metadata had no location."""
    try:
        try:
            from .timezone_resolver import resolve_local_time
        except (ImportError, ValueError):
            from core.timezone_resolver import resolve_local_time
        utc = dt.datetime.strptime(rec["utc"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
        info = resolve_local_time(utc, rec["centre"][0], rec["centre"][1])
        local = info.get("local_datetime")
        if local is not None:
            rec["local"] = local.strftime("%Y-%m-%dT%H:%M:%S")
            abbr = info.get("abbreviation") or ""
            rec["local_label"] = abbr if abbr and not abbr.lstrip("+-").isdigit() else "UTC" + str(info.get("utc_offset", ""))
    except Exception as exc:
        logger.debug("Local time unavailable: %s", exc)


def describe_scene(path: str, thumb_dir: str) -> Dict[str, Any]:
    """Builds the index record for one GeoTIFF. Raises ValueError when unusable."""
    path = os.path.abspath(path)
    folder = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    try:
        fp = _footprint(path)
    except Exception as exc:
        raise ValueError("{}: {}".format(os.path.basename(path), exc))
    rec: Dict[str, Any] = {
        "id": _record_id(path), "name": os.path.basename(path), "path": path, "folder": folder,
        "size_mb": round(os.path.getsize(path) / 1048576.0, 1),
        "added": dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    rec.update(fp)
    rec["kind"] = classify_file(path)
    acq = _acquisition(path)
    rec["metadata_path"] = acq.pop("metadata_path", None)
    rec["has_metadata"] = bool(acq.pop("found", False))
    rec.update(acq)
    rec.setdefault("day_night", "Unknown")
    if rec.get("utc") and not rec.get("local"):
        _add_local_time(rec)
    out = os.path.join(thumb_dir, rec["id"] + THUMB_SUFFIX)
    preview = out if (os.path.exists(out) or _make_thumbnail(path, out)) else _pick_preview(folder, stem)
    rec["thumbnail"] = preview
    return rec


# ─────────────────────────────────────────────────────────────────────────────
# Index
# ─────────────────────────────────────────────────────────────────────────────

class Inventory:
    """The index file plus ingest and search."""

    def __init__(self, index_path: Optional[str] = None):
        if index_path is None:
            try:
                from .path_manager import PathManager
            except (ImportError, ValueError):
                from core.path_manager import PathManager
            index_path = os.path.join(PathManager.get_default_output_dir(), "Inventory", INDEX_NAME)
        self.index_path = index_path
        self.thumb_dir = os.path.join(os.path.dirname(index_path), "thumbnails")
        self.records: Dict[str, Dict[str, Any]] = {}
        self.load()

    # -- persistence ---------------------------------------------------------
    def load(self) -> None:
        self.records = {}
        if not os.path.exists(self.index_path):
            return
        try:
            with open(self.index_path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            for rec in doc.get("scenes", []):
                self.records[rec["id"]] = rec
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Inventory index unreadable (%s); starting empty.", exc)
            try:        # keep the damaged file for recovery instead of overwriting it on the next save
                os.replace(self.index_path, self.index_path + ".corrupt-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
            except OSError:
                pass
            self.records = {}
            return
        self._migrate_masks()
        self._migrate_kinds()
        self._refresh_thumbnails()

    def _migrate_kinds(self) -> None:
        """Index files made before images were classified: read each file once and record its kind."""
        changed = False
        for rec in self.records.values():
            if "kind" in rec or not os.path.exists(rec.get("path", "")):
                continue
            rec["kind"] = classify_file(rec["path"])
            changed = True
        if changed:
            try:
                self.save()
            except OSError:
                pass

    def _migrate_masks(self) -> None:
        """Index files made before masks were handled: drop mask files that were listed as scenes
        and attach each mask to its image. Runs once per record (records gain a ``udm`` list)."""
        changed = False
        for rid, rec in list(self.records.items()):
            if is_mask_file(rec.get("name", "")):
                del self.records[rid]
                changed = True
        # Match masks the way ingest does: against every image in the folder, not one record alone
        # (a lone record would wrongly receive another image's mask through the single-image rule).
        matched: Dict[str, Optional[Dict[str, List[str]]]] = {}
        for rec in self.records.values():
            if "udm" in rec:
                continue
            folder = rec.get("folder") or os.path.dirname(rec.get("path", ""))
            if folder not in matched:
                try:
                    files = [os.path.join(folder, f) for f in os.listdir(folder)
                             if f.lower().endswith(RASTER_EXTENSIONS) and not f.startswith("._")]
                    matched[folder] = associate_masks([f for f in files if not is_mask_file(f)],
                                                      [f for f in files if is_mask_file(f)])
                except OSError:                       # drive not connected: try again next time
                    matched[folder] = None
            if matched[folder] is None:
                continue
            rec["udm"] = matched[folder].get(os.path.abspath(rec["path"]), [])
            changed = True
        if changed:
            try:
                self.save()
            except OSError:
                pass

    def _refresh_thumbnails(self) -> None:
        """Rebuild thumbnails made by older versions (grey) in the current style."""
        changed = False
        for rec in self.records.values():
            if str(rec.get("thumbnail") or "").endswith(THUMB_SUFFIX) and os.path.exists(rec["thumbnail"]):
                continue
            if not os.path.exists(rec.get("path", "")):
                continue
            out = os.path.join(self.thumb_dir, rec["id"] + THUMB_SUFFIX)
            if os.path.exists(out) or _make_thumbnail(rec["path"], out):
                rec["thumbnail"] = out
                changed = True
        if changed:
            try:
                self.save()
            except OSError:
                pass

    def save(self) -> None:
        folder = os.path.dirname(self.index_path)
        os.makedirs(folder, exist_ok=True)
        doc = {"version": INDEX_VERSION, "scenes": sorted(self.records.values(), key=lambda r: r["name"])}
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, indent=1)
            os.replace(tmp, self.index_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # -- ingest ----------------------------------------------------------------
    @staticmethod
    def find_rasters(folders: Iterable[str], recursive: bool = True) -> List[str]:
        found: List[str] = []
        for folder in folders:
            if recursive:
                for root, _dirs, files in os.walk(folder):
                    found += [os.path.join(root, f) for f in files
                              if f.lower().endswith(RASTER_EXTENSIONS) and not f.startswith("._")]
            elif os.path.isdir(folder):
                found += [os.path.join(folder, f) for f in os.listdir(folder)
                          if f.lower().endswith(RASTER_EXTENSIONS) and not f.startswith("._")]
        return sorted(set(found))

    def ingest(self, folders: Iterable[str], recursive: bool = True,
               progress: Optional[Callable[[int, int, str], bool]] = None) -> Dict[str, Any]:
        """Indexes every GeoTIFF under ``folders``.

        ``progress(done, total, name)`` may return False to stop early.
        """
        everything = self.find_rasters(folders, recursive)
        rasters = [p for p in everything if not is_mask_file(p)]
        masks = [p for p in everything if is_mask_file(p)]
        attached = associate_masks(rasters, masks)
        summary = {"found": len(rasters), "added": 0, "updated": 0, "skipped": [], "stopped": False,
                   "masks": sum(len(v) for v in attached.values())}
        if progress and not rasters:
            progress(0, 0, "")
        # Reading a big scene is I/O and GDAL bound and GDAL releases the GIL, so a few scenes
        # are described at once. Results are applied in file order, so the index is deterministic.
        from concurrent.futures import ThreadPoolExecutor

        def work(path):
            try:
                rec = describe_scene(path, self.thumb_dir)
                rec["udm"] = attached.get(os.path.abspath(path), [])
                return rec, None
            except Exception as exc:        # one bad file must never stop the whole index
                return None, "{}: {}".format(os.path.basename(path), exc)

        workers = max(1, min(4, os.cpu_count() or 2, len(rasters)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = []
            for path in rasters:
                futures.append(pool.submit(work, path))
            from concurrent.futures import TimeoutError as _Wait
            for i, fut in enumerate(futures):
                stop = False
                while True:
                    # Wait in short slices so the caller keeps getting control (the dialog stays
                    # responsive and Stop works) even while a very large scene is being read.
                    if progress and progress(i, len(rasters), os.path.basename(rasters[i])) is False:
                        stop = True
                        break
                    try:
                        rec, err = fut.result(timeout=0.2)
                        break
                    except _Wait:
                        continue
                if stop:
                    summary["stopped"] = True
                    for f in futures[i:]:
                        f.cancel()
                    break
                if err:
                    summary["skipped"].append(err)
                    continue
                summary["updated" if rec["id"] in self.records else "added"] += 1
                self.records[rec["id"]] = rec
        if progress:
            progress(len(rasters), len(rasters), "")
        self.save()
        return summary

    def remove(self, ids: Iterable[str]) -> int:
        """Drops scenes from the index. The files themselves are never touched."""
        n = 0
        for i in list(ids):
            if self.records.pop(i, None) is not None:
                n += 1
        if n:
            self.save()
        return n

    # -- search ----------------------------------------------------------------
    @staticmethod
    def _when(rec: Dict[str, Any], basis: str) -> Optional[dt.datetime]:
        raw = rec.get("local") if basis == "local" and rec.get("local") else rec.get("utc")
        try:
            return dt.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S") if raw else None
        except ValueError:
            return None

    def search(self, lat: Optional[float] = None, lon: Optional[float] = None,
               buffer_km: Optional[float] = None,
               date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
               time_from: Optional[dt.time] = None, time_to: Optional[dt.time] = None,
               day_night: Optional[str] = None, text: str = "",
               time_basis: str = "local", kind: Optional[str] = None) -> List[Tuple[Dict[str, Any], Optional[float]]]:
        """Scenes that satisfy every filter given, as ``(record, distance_km)``.

        ``distance_km`` is None when no location was given. Results are ordered
        newest first, or nearest first when a location was given.
        """
        spatial = lat is not None and lon is not None
        radius = buffer_km if (buffer_km and buffer_km > 0) else DEFAULT_BUFFER_KM
        needle = text.strip().lower()
        out: List[Tuple[Dict[str, Any], Optional[float]]] = []
        for rec in self.records.values():
            distance = None
            if spatial:
                distance = distance_to_footprint_km(lat, lon, rec["corners"])
                if distance > radius:
                    continue
            is_eo = rec.get("kind") == "eo"
            if kind and rec.get("kind", "other") != kind:
                continue
            if day_night and not is_eo and rec.get("day_night", "Unknown").lower() != day_night.lower():
                continue
            if needle and needle not in (rec["name"] + " " + str(rec.get("platform", ""))).lower():
                continue
            if (date_from or date_to or time_from or time_to) and not is_eo:   # EO base layers carry no capture time
                when = self._when(rec, time_basis)
                if when is None:
                    continue
                if date_from and when.date() < date_from:
                    continue
                if date_to and when.date() > date_to:
                    continue
                if time_from or time_to:
                    t = when.time()
                    lo, hi = time_from or dt.time(0, 0), time_to or dt.time(23, 59, 59)
                    ok = (lo <= t <= hi) if lo <= hi else (t >= lo or t <= hi)   # wraps midnight
                    if not ok:
                        continue
            out.append((rec, distance))
        if spatial:
            out.sort(key=lambda x: (x[1], x[0].get("utc") or ""))
        else:
            out.sort(key=lambda x: x[0].get("utc") or "", reverse=True)
        return out


# ─────────────────────────────────────────────────────────────────────────────
# Display formatting
# ─────────────────────────────────────────────────────────────────────────────

def fmt_latlon(lat: float, lon: float, places: int = 4) -> str:
    return "{:.{p}f}°{}, {:.{p}f}°{}".format(abs(lat), "N" if lat >= 0 else "S",
                                             abs(lon), "E" if lon >= 0 else "W", p=places)


def fmt_when(rec: Dict[str, Any]) -> Tuple[str, str]:
    """(date line, time line) for a scene, human readable."""
    def parse(s):
        try:
            return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
        except (TypeError, ValueError):
            return None
    utc = parse(rec.get("utc"))
    if utc is None:
        return "Capture time unknown", ""
    local = parse(rec.get("local"))
    shown = local or utc
    date_line = shown.strftime("%d %b %Y")
    parts = ["{} {}".format(shown.strftime("%H:%M"), (rec.get("local_label") or "local") if local else "UTC")]
    if local:
        parts.append("{} UTC".format(utc.strftime("%H:%M")))
    else:
        ist = parse(rec.get("ist"))
        if ist:
            parts.append("{} IST".format(ist.strftime("%H:%M")))
    return date_line, "  ·  ".join(parts)
