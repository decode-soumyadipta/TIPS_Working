"""
TIPS Time Series & Timelapse Engine
===================================
Batch co-registration, acquisition date extraction, temporal frame sequencing,
and multi-quality video / animated GIF rendering and export.
"""

from __future__ import annotations

import os
import re
import sys
import datetime
import logging
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

try:
    from osgeo import gdal
    HAS_GDAL = True
except ImportError:
    HAS_GDAL = False

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

try:
    from . import raster_io as rio
except (ImportError, ValueError):  # pragma: no cover - direct-script fallback
    from core import raster_io as rio

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Ironbow thermal colour map (pure NumPy)
# ─────────────────────────────────────────────────────────────────────────────
# Two constraints drive this choice.
#
# 1. Luminance must rise monotonically with temperature. Rainbow maps such as
#    Turbo peak in brightness at mid-range yellow-green and darken again towards
#    their hot end, so the hottest pixels -- plant stacks, flares, warm night-
#    time water bodies -- render *darker* than lukewarm ground and read as cold.
#    For quantitative thermal data that is a genuine misreading, not a styling
#    preference. Ironbow's luminance increases strictly from cold to hot, which
#    is why it is the de facto standard in radiometric thermal imaging.
#
# 2. It must not depend on OpenCV. QGIS's bundled Python has no cv2, so the
#    colour map is evaluated once into a 256-entry LUT here, and the in-panel
#    preview and the exported video render identically in every environment.
#
# The cold end starts at a dark navy rather than pure black so the coldest
# valid pixels remain distinguishable from the black NoData background.
_IRONBOW_ANCHORS = (
    (0.00, (4, 6, 38)),
    (0.14, (46, 8, 110)),
    (0.32, (140, 12, 150)),
    (0.50, (214, 48, 68)),
    (0.68, (246, 124, 18)),
    (0.85, (255, 206, 52)),
    (1.00, (255, 252, 224)),
)


def _build_ironbow_lut() -> np.ndarray:
    x = np.linspace(0.0, 1.0, 256)
    pos = np.array([a[0] for a in _IRONBOW_ANCHORS])
    cols = np.array([a[1] for a in _IRONBOW_ANCHORS], dtype=np.float64)
    lut = np.stack([np.interp(x, pos, cols[:, c]) for c in range(3)], axis=1)
    return (lut + 0.5).astype(np.uint8)


_THERMAL_LUT = _build_ironbow_lut()


def apply_thermal_colormap(gray_u8: np.ndarray) -> np.ndarray:
    """Maps a uint8 grayscale image to RGB with the monotonic ironbow ramp."""
    return _THERMAL_LUT[gray_u8]


def extract_acquisition_date(filename: str) -> str:
    """Returns the acquisition date for a raster as ``DD-MM-YYYY``.

    The vendor metadata sidecar next to the image is authoritative and is used
    whenever one can be matched. Only when none exists does this fall back to
    parsing a date out of the filename (YYYYMMDD, YYYY-MM-DD, DD-MM-YYYY,
    YYYY_MM_DD) -- a filename date can be a processing date rather than an
    acquisition date, so it is the weaker source.
    """
    try:
        try:
            from .metadata_reader import read_acquisition_info
        except (ImportError, ValueError):
            from core.metadata_reader import read_acquisition_info
        info = read_acquisition_info(filename)
        dt = info.get("_datetime_utc_obj") if info.get("found") else None
        if dt is not None:
            return dt.strftime("%d-%m-%Y")
    except Exception as exc:
        logger.debug("Metadata date lookup failed for %s: %s", filename, exc)

    stem = Path(filename).stem

    # Pattern 1: YYYYMMDD or YYYY-MM-DD or YYYY_MM_DD (e.g. 20231203, 2023-12-03)
    m = re.search(r'(?<!\d)(19\d{2}|20\d{2})[-_]?([01]\d)[-_]?([0-3]\d)(?!\d)', stem)
    if m:
        year, month, day = m.group(1), m.group(2), m.group(3)
        return f"{day}-{month}-{year}"

    # Pattern 2: DD-MM-YYYY or DD_MM_YYYY
    m = re.search(r'(?<!\d)([0-3]\d)[-_]([01]\d)[-_](19\d{2}|20\d{2})(?!\d)', stem)
    if m:
        day, month, year = m.group(1), m.group(2), m.group(3)
        return f"{day}-{month}-{year}"

    # Fallback to file creation / mod date
    try:
        if os.path.isfile(filename):
            mtime = os.path.getmtime(filename)
            dt = datetime.datetime.fromtimestamp(mtime)
            return dt.strftime("%d-%m-%Y")
    except Exception:
        pass

    return "Unknown Date"


def acquisition_sort_key(path: str):
    """Chronological sort key: exact acquisition instant when the sidecar
    provides one, else the filename date, else the filename itself.

    Two scenes from the same day are ordered by their actual acquisition time,
    which a date-only key cannot do.
    """
    try:
        try:
            from .metadata_reader import read_acquisition_info
        except (ImportError, ValueError):
            from core.metadata_reader import read_acquisition_info
        info = read_acquisition_info(path)
        dt = info.get("_datetime_utc_obj") if info.get("found") else None
        if dt is not None:
            return (0, dt.timestamp(), os.path.basename(path))
    except Exception:
        pass

    label = extract_acquisition_date(path)
    try:
        d = datetime.datetime.strptime(label, "%d-%m-%Y")
        return (1, d.timestamp(), os.path.basename(path))
    except ValueError:
        return (2, 0.0, os.path.basename(path))


# ─────────────────────────────────────────────────────────────────────────────
# Scene discovery
# ─────────────────────────────────────────────────────────────────────────────

# Filename fragments that mark a raster as an auxiliary or derived product
# rather than an acquisition frame. ``_udm`` is the vendor's usable-data mask:
# it sits beside every scene and must never be animated as if it were imagery.
_AUX_MARKERS = (
    "_udm", "_mask", "_preview", "_overview", "_thumbnail", "_quicklook",
    "_coreg_native", "_anomaly", "_classified",
    "activity_mask_", "anomaly_mask_", "classified_", "timelapse_",
)
_RASTER_EXTS = (".tif", ".tiff")
# Products TIPS itself writes that are masks, classes or statistics, not acquisitions
# (see core/naming.py). Temperature-valued results such as Celsius_ or Aggregate_ stay
# usable as frames.
_TIPS_PRODUCT_PREFIXES = (
    "anomaly_", "anomaly-", "activity_", "activity-", "classes_", "reclass_", "hotspot-",
    "gradient-", "change-", "trend-", "diurnal-", "surface-", "ramp_", "timelapse_",
)


def _is_aux(stem):
    return any(m in stem for m in _AUX_MARKERS) or stem.startswith(_TIPS_PRODUCT_PREFIXES)

#: Archives a vendor delivery uses to hold an acquisition's frames.
_FRAME_ARCHIVE_SUFFIXES = ("_frames.zip", ".zip")


def frames_in_archive(zip_path: str) -> List[str]:
    """Acquisition frames inside a frames archive, as GDAL virtual paths.

    A Primary delivery ships no loose imagery at all: every frame of the
    acquisition lives inside ``<scene>_frames.zip``. Walking the folder finds
    only the index, the metadata and two preview images, which is why such a
    folder appears to contain nothing. GDAL can read straight out of the
    archive, so the frames are returned addressed that way rather than being
    unpacked -- a 50-frame acquisition is around 60 MB, and unpacking it would
    duplicate the delivery on disk for no gain.

    Usable-data masks stored alongside the frames are excluded: they are not
    imagery and must never be animated as if they were.
    """
    out: List[str] = []
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
    except (OSError, zipfile.BadZipFile) as exc:
        logger.debug("Could not read frame archive %s: %s", zip_path, exc)
        return out
    prefix = "/vsizip/" + os.path.abspath(zip_path).replace("\\", "/")
    for name in sorted(names):
        low = name.lower()
        if not low.endswith(_RASTER_EXTS):
            continue
        stem = os.path.splitext(os.path.basename(low))[0]
        if _is_aux(stem):
            continue
        out.append(prefix + "/" + name)
    return out


def discover_timeseries_rasters(folder: str, max_depth: int = 3) -> List[str]:
    """Finds acquisition rasters under ``folder``, ordered chronologically.

    Vendor deliveries place each acquisition in its own sub-folder together with
    its metadata sidecar (``Site/<scene_id>/<scene_id>.tiff``), so a top-level
    listing of the site folder finds nothing. The walk descends up to
    ``max_depth`` levels and skips auxiliary products such as usable-data masks.

    Ordering uses :func:`acquisition_sort_key`, i.e. the exact acquisition
    instant from each scene's metadata where available, so two scenes captured
    on the same day still appear in true temporal order.
    """
    root = os.path.abspath(folder)
    base_depth = root.rstrip(os.sep).count(os.sep)
    found: List[str] = []

    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
        if depth >= max_depth:
            dirnames[:] = []
        # Deterministic traversal and no descent into TIPS's own output tree.
        dirnames[:] = sorted(d for d in dirnames if not d.lower().endswith("_output"))
        here: List[str] = []
        archives: List[str] = []
        for name in sorted(filenames):
            low = name.lower()
            if low.endswith(_FRAME_ARCHIVE_SUFFIXES):
                archives.append(os.path.join(dirpath, name))
                continue
            if not low.endswith(_RASTER_EXTS):
                continue
            stem = os.path.splitext(low)[0]
            if _is_aux(stem):
                continue
            here.append(os.path.join(dirpath, name))
        # Archived frames are used only where the folder holds no loose imagery
        # of its own. A Primary folder has nothing but the archive, so its
        # frames are what the analyst means; a folder that already delivers
        # scenes is left as it is, rather than being swamped by the hundreds of
        # burst frames a single acquisition contains.
        if not here:
            for archive in archives:
                here.extend(frames_in_archive(archive))
        found.extend(here)

    found.sort(key=acquisition_sort_key)
    return found


def find_mask_vector_for_image(image_path: str, search_roots: List[str]) -> Optional[str]:
    """Locates the activity-mask vector produced for a given image, if any.

    TIPS names mask outputs ``ACTIVITY_MASK_<stem>[ _roi][ _N].shp`` after the
    source raster, so the association is made on the sanitised image stem.
    When several runs exist, the most recently written one is returned, since
    that reflects the analyst's latest thresholds and edits. Anomaly masks are
    used only when no activity mask exists for the image.
    """
    try:
        from .path_manager import PathManager
    except (ImportError, ValueError):
        from core.path_manager import PathManager

    stem = PathManager.sanitize_filename(Path(image_path).stem).lower()
    prefixes = ("activity_mask_" + stem, "anomaly_mask_" + stem)

    best: Dict[str, tuple] = {}
    for root in search_roots:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _dirs, filenames in os.walk(root):
            for name in filenames:
                low = name.lower()
                if not low.endswith(".shp"):
                    continue
                core = low[:-4]
                for prefix in prefixes:
                    # Exact stem, or the stem followed by a TIPS suffix such as
                    # "_roi" or a collision counter "_2". A bare startswith()
                    # would wrongly match scene "..._SBT" to "..._SBT_Celsius".
                    if core == prefix or (core.startswith(prefix + "_")
                                          and _is_tips_suffix(core[len(prefix) + 1:])):
                        full = os.path.join(dirpath, name)
                        try:
                            mtime = os.path.getmtime(full)
                        except OSError:
                            continue
                        if prefix not in best or mtime > best[prefix][0]:
                            best[prefix] = (mtime, full)

    for prefix in prefixes:
        if prefix in best:
            return best[prefix][1]
    return None


def _is_tips_suffix(rest: str) -> bool:
    """True for the suffixes TIPS appends to mask names: roi, a counter, or both."""
    parts = [p for p in rest.split("_") if p]
    return bool(parts) and all(p == "roi" or p.isdigit() for p in parts)


def load_raster_preview_frame(
    raster_path: str | Path,
    target_width: int = 1280,
    target_height: int = 720,
    apply_colormap: bool = True
) -> np.ndarray:
    """
    Reads a raster dataset, normalizes its contrast into uint8 RGB,
    and scales it smoothly for video-player rendering.
    """
    p = str(raster_path)
    # A frame inside an archive is addressed virtually, so it is not a file on
    # disk and os.path.isfile is False for it. The archive holding it is the
    # thing to check for; testing the virtual path itself would reject every
    # frame of a Primary acquisition and draw a blank canvas instead.
    if not os.path.isfile(rio.local_source_path(p)):
        return np.zeros((target_height, target_width, 3), dtype=np.uint8)

    ds = gdal.Open(p, gdal.GA_ReadOnly) if HAS_GDAL else None
    if ds is None:
        return np.zeros((target_height, target_width, 3), dtype=np.uint8)

    band_count = ds.RasterCount
    if band_count >= 3:
        # Multi-band RGB
        bands = [ds.GetRasterBand(b).ReadAsArray() for b in range(1, 4)]
        rgb_raw = np.dstack(bands).astype(np.float32)
        # Normalize each band
        rgb_norm = np.zeros_like(rgb_raw, dtype=np.uint8)
        for c in range(3):
            b_arr = rgb_raw[:, :, c]
            valid = np.isfinite(b_arr) & (b_arr > -9000)
            if np.any(valid):
                p2, p98 = np.percentile(b_arr[valid], [2, 98])
                if p98 > p2:
                    clipped = np.clip((b_arr - p2) / (p98 - p2), 0.0, 1.0)
                    rgb_norm[:, :, c] = (clipped * 255.0).astype(np.uint8)
                else:
                    rgb_norm[:, :, c] = 128
        frame_rgb = rgb_norm
    else:
        # Single band thermal / grayscale
        band = ds.GetRasterBand(1)
        raw = band.ReadAsArray().astype(np.float32)
        nd = band.GetNoDataValue()
        valid = np.isfinite(raw) & (raw > -9000)
        if nd is not None and np.isfinite(nd):
            valid &= raw != np.float32(nd)

        if np.any(valid):
            p2, p98 = np.percentile(raw[valid], [2, 98])
            if p98 > p2:
                norm = np.clip((raw - p2) / (p98 - p2), 0.0, 1.0)
                gray_u8 = (norm * 255.0).astype(np.uint8)
            else:
                gray_u8 = np.full_like(raw, 128, dtype=np.uint8)
        else:
            gray_u8 = np.zeros_like(raw, dtype=np.uint8)

        if apply_colormap:
            frame_rgb = apply_thermal_colormap(gray_u8)
        else:
            frame_rgb = np.dstack([gray_u8, gray_u8, gray_u8])
        # Keep NoData as black background rather than the coldest ramp colour.
        frame_rgb = frame_rgb.copy()
        frame_rgb[~valid] = 0

    ds = None

    # Resize to target display dimensions preserving aspect ratio
    h, w, _ = frame_rgb.shape
    scale = min(target_width / float(w), target_height / float(h))
    new_w, new_h = max(1, int(w * scale)), max(1, int(h * scale))

    if HAS_CV2:
        resized = cv2.resize(frame_rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
    elif HAS_PIL:
        img = Image.fromarray(frame_rgb)
        img = img.resize((new_w, new_h), Image.BILINEAR)
        resized = np.array(img)
    else:
        resized = frame_rgb

    # Letterbox / center on target canvas
    canvas = np.zeros((target_height, target_width, 3), dtype=np.uint8)
    y_off = (target_height - new_h) // 2
    x_off = (target_width - new_w) // 2
    canvas[y_off:y_off + new_h, x_off:x_off + new_w] = resized

    return canvas


def _load_banner_font(px_size: int):
    """TrueType font for frame annotation, falling back to PIL's bitmap font.

    Only fonts already installed on the machine are used -- nothing is fetched.
    """
    try:
        from PIL import ImageFont
    except ImportError:
        return None
    for name in ("segoeui.ttf", "arial.ttf", "calibri.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, px_size)
        except (OSError, IOError):
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def _draw_polylines(frame: np.ndarray, rings: List[np.ndarray], color_rgb: tuple, thickness: int) -> np.ndarray:
    """Strokes closed rings onto an RGB frame with OpenCV or, failing that, PIL.

    Returns the frame (a new array when PIL is used, since PIL draws on its own
    image buffer rather than in place on the NumPy array).
    """
    if not rings:
        return frame
    if HAS_CV2:
        # Frames are RGB and cv2 writes the tuple straight into the channels,
        # so the colour is passed in RGB order (not OpenCV's usual BGR).
        rgb = (int(color_rgb[0]), int(color_rgb[1]), int(color_rgb[2]))
        cv2.polylines(frame, rings, True, rgb, int(thickness), cv2.LINE_AA)
        return frame
    if HAS_PIL:
        from PIL import ImageDraw
        img = Image.fromarray(frame)
        draw = ImageDraw.Draw(img)
        col = (int(color_rgb[0]), int(color_rgb[1]), int(color_rgb[2]))
        for ring in rings:
            pts = [tuple(int(v) for v in pt) for pt in ring.reshape(-1, 2)]
            if len(pts) < 3:
                continue
            # line() with the first point appended closes the ring as an
            # outline; polygon() is avoided because it would fill it.
            draw.line(pts + [pts[0]], fill=col, width=int(thickness))
        return np.asarray(img, dtype=np.uint8).copy()
    return frame


def _draw_banner(frame: np.ndarray, lines: List[str], W: int, H: int) -> np.ndarray:
    """Draws the semi-transparent acquisition banner with OpenCV or PIL."""
    scale_f = H / 720.0
    pad = int(12 * scale_f)
    line_h = int(26 * scale_f)
    banner_h = pad * 2 + line_h * len(lines)

    # Translucent dark band, blended numerically so both backends match.
    band = frame[:banner_h].astype(np.float32)
    band = band * 0.28 + np.array([15, 23, 42], dtype=np.float32) * 0.72
    frame = frame.copy()
    frame[:banner_h] = np.clip(band, 0, 255).astype(np.uint8)

    if HAS_CV2:
        y = pad + int(line_h * 0.75)
        for li, text in enumerate(lines):
            head = li == 0
            cv2.putText(
                frame, text, (pad, y), cv2.FONT_HERSHEY_SIMPLEX,
                (0.68 if head else 0.52) * scale_f,
                (255, 255, 255) if head else (200, 214, 232),
                max(1, int(round((2 if head else 1) * scale_f))), cv2.LINE_AA,
            )
            y += line_h
        return frame

    if HAS_PIL:
        from PIL import ImageDraw
        img = Image.fromarray(frame)
        draw = ImageDraw.Draw(img)
        f_head = _load_banner_font(max(10, int(20 * scale_f)))
        f_body = _load_banner_font(max(9, int(16 * scale_f)))
        y = pad
        for li, text in enumerate(lines):
            head = li == 0
            draw.text(
                (pad, y), text,
                fill=(255, 255, 255) if head else (200, 214, 232),
                font=f_head if head else f_body,
            )
            y += line_h
        return np.asarray(img, dtype=np.uint8).copy()

    return frame


def compute_frame_placement(
    raster_path: str | Path,
    target_width: int,
    target_height: int,
) -> Optional[Dict[str, Any]]:
    """Returns the mapping from raster world coordinates to video frame pixels.

    ``load_raster_preview_frame`` scales each scene to fit the video canvas and
    letterboxes it, so the frame pixel of a given ground coordinate depends on
    that scale and offset. Recomputing the same placement here lets vector
    overlays (activity masks, hotspot outlines) be drawn in exactly the right
    place on the rendered frame instead of guessing at the geometry.

    Returns None when the raster cannot be opened or is not georeferenced.
    """
    if not HAS_GDAL:
        return None
    ds = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if ds is None:
        return None

    gt = ds.GetGeoTransform()
    proj = ds.GetProjection()
    w, h = ds.RasterXSize, ds.RasterYSize
    ds = None

    if not gt or w <= 0 or h <= 0:
        return None

    scale = min(target_width / float(w), target_height / float(h))
    new_w, new_h = max(1, int(w * scale)), max(1, int(h * scale))
    return {
        "gt": gt,
        "proj": proj,
        "raster_width": w,
        "raster_height": h,
        "scale": scale,
        "x_off": (target_width - new_w) // 2,
        "y_off": (target_height - new_h) // 2,
    }


def draw_mask_vector_overlay(
    frame: np.ndarray,
    vector_path: str | Path,
    placement: Dict[str, Any],
    color_rgb: tuple = (0, 229, 255),
    thickness: int = 2,
) -> int:
    """Draws a mask vector's polygon **boundaries** onto a rendered video frame.

    Outlines only -- the polygons are stroked, never filled -- so the underlying
    thermal imagery stays fully visible beneath them. That is what makes the
    overlay useful for reading change over time: the analyst sees both where the
    detected activity boundary sits and what the scene looks like inside it.

    Args:
        frame: RGB uint8 frame, modified in place.
        vector_path: Polygon vector file (typically the extracted activity mask).
        placement: Mapping returned by :func:`compute_frame_placement`.
        color_rgb: Outline colour.
        thickness: Outline width in pixels.

    Returns:
        Number of polygon rings drawn.
    """
    if not HAS_GDAL or not placement or not (HAS_CV2 or HAS_PIL):
        return 0

    try:
        from osgeo import ogr, osr
    except ImportError:
        return 0

    ds = ogr.Open(str(vector_path), 0)
    if ds is None:
        return 0
    layer = ds.GetLayer(0)
    if layer is None:
        return 0

    gt = placement["gt"]
    scale = placement["scale"]
    x_off = placement["x_off"]
    y_off = placement["y_off"]

    # World -> raster pixel requires inverting the affine geotransform. The
    # rotation terms gt[2]/gt[4] are zero for north-up rasters, but the general
    # inverse is used so rotated grids are handled correctly too.
    det = gt[1] * gt[5] - gt[2] * gt[4]
    if abs(det) < 1e-15:
        ds = None
        return 0

    # Reproject the vector into the raster CRS when they differ, otherwise the
    # overlay would land somewhere else entirely on the frame.
    transform = None
    if placement.get("proj"):
        try:
            ras_srs = osr.SpatialReference()
            ras_srs.ImportFromWkt(placement["proj"])
            vec_srs = layer.GetSpatialRef()
            if vec_srs is not None and not vec_srs.IsSame(ras_srs):
                transform = osr.CoordinateTransformation(vec_srs, ras_srs)
        except Exception as exc:
            logger.debug("Overlay CRS transform unavailable: %s", exc)

    def _world_to_frame(wx, wy):
        dx = wx - gt[0]
        dy = wy - gt[3]
        px = (dx * gt[5] - dy * gt[2]) / det
        py = (dy * gt[1] - dx * gt[4]) / det
        return int(round(px * scale + x_off)), int(round(py * scale + y_off))

    rings: List[np.ndarray] = []
    layer.ResetReading()
    for feat in layer:
        geom = feat.GetGeometryRef()
        if geom is None or geom.IsEmpty():
            continue
        g = geom.Clone()
        if transform is not None:
            try:
                g.Transform(transform)
            except Exception:
                continue

        # Walk polygons and multipolygons down to their linear rings.
        polys = []
        if g.GetGeometryName() == "MULTIPOLYGON":
            for i in range(g.GetGeometryCount()):
                polys.append(g.GetGeometryRef(i))
        else:
            polys.append(g)

        for poly in polys:
            if poly is None:
                continue
            for r in range(poly.GetGeometryCount()):
                ring = poly.GetGeometryRef(r)
                if ring is None or ring.GetPointCount() < 3:
                    continue
                pts = np.array(
                    [_world_to_frame(*ring.GetPoint_2D(i)) for i in range(ring.GetPointCount())],
                    dtype=np.int32,
                )
                rings.append(pts)

    ds = None
    if rings:
        # Outlines only: rings are stroked, never filled, so the thermal
        # signal inside each detected boundary stays visible.
        result = _draw_polylines(frame, rings, color_rgb, thickness)
        if result is not frame:
            frame[...] = result
    return len(rings)


def _open_video_writer(out_path: Path, fmt: str, fps: float, size: tuple):
    """Opens a cv2.VideoWriter, trying codecs in order until one works.

    OpenCV builds vary enormously in which encoders they ship -- the QGIS
    bundled build in particular often has no FFmpeg backend, so ``mp4v`` fails
    to open and the export produces a zero-byte file with no error. Rather than
    failing outright, walk a ladder of codecs (and, if necessary, fall back to
    an AVI container, which the bundled builds can almost always write).

    Returns ``(writer, actual_path, codec_name)``; writer is None if every
    candidate failed.
    """
    ladders = {
        "mp4": [("avc1", ".mp4"), ("mp4v", ".mp4"), ("XVID", ".avi"), ("MJPG", ".avi")],
        "avi": [("XVID", ".avi"), ("MJPG", ".avi"), ("mp4v", ".mp4")],
    }
    for codec, suffix in ladders.get(fmt, ladders["mp4"]):
        candidate = out_path if out_path.suffix.lower() == suffix else out_path.with_suffix(suffix)
        try:
            fourcc = cv2.VideoWriter_fourcc(*codec)
            writer = cv2.VideoWriter(str(candidate), fourcc, float(fps), size)
        except Exception as exc:
            logger.debug("Codec %s unavailable: %s", codec, exc)
            continue
        if writer is not None and writer.isOpened():
            logger.info("Video writer opened with codec %s -> %s", codec, candidate.name)
            return writer, candidate, codec
        if writer is not None:
            writer.release()
    return None, out_path, ""


def export_timelapse_video(
    image_paths: List[str],
    acquisition_dates: Optional[List[str]] = None,
    output_video_path: Optional[str] = None,
    fps: int = 2,
    quality: str = "1080p",  # "720p", "1080p", "original"
    format_type: Optional[str] = None,  # "mp4", "avi", "gif"
    progress_callback: Optional[Callable[[float, str], None]] = None,
    output_path: Optional[str] = None,
    quality_preset: Optional[str] = None,
    overlay_vectors: Optional[List[Optional[str]]] = None,
    overlay_color: tuple = (0, 229, 255),
    show_acquisition_times: bool = True,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Renders a time-series sequence to MP4, AVI or animated GIF.

    Each frame is annotated with its acquisition date and, when the scene's
    sidecar metadata is available, the acquisition time in UTC, IST and scene
    local time plus a day/night flag -- so a reviewer can tell at a glance
    whether an apparent thermal change is real or just a day-versus-night
    acquisition difference.

    Args:
        image_paths: Ordered raster paths, one per frame.
        acquisition_dates: Optional pre-extracted date labels.
        output_video_path: Destination (alias: ``output_path``).
        fps: Frames per second.
        quality: ``720p``, ``1080p`` or ``original``.
        format_type: ``mp4``, ``avi`` or ``gif``; inferred from the suffix when omitted.
        progress_callback: Optional ``(percent, message)`` reporter.
        overlay_vectors: Per-frame mask vector paths to stroke onto each frame.
        overlay_color: RGB outline colour for those vectors. Defaults to cyan,
            the one hue absent from the ironbow thermal ramp, so outlines stay
            legible over every temperature from coldest to hottest.
        show_acquisition_times: Annotate UTC/IST/local times and day/night.
        is_cancelled: Optional cancellation check.

    Returns:
        Result dict including the *actual* output path, which may differ from
        the requested one if a codec fallback changed the container.
    """
    if not image_paths:
        raise ValueError("No images provided for timelapse export.")

    final_out = output_path or output_video_path
    if not final_out:
        raise ValueError("No output path specified for timelapse export.")

    final_quality = quality_preset or quality or "1080p"

    if format_type is None:
        low = str(final_out).lower()
        format_type = "gif" if low.endswith(".gif") else ("avi" if low.endswith(".avi") else "mp4")

    if not acquisition_dates or len(acquisition_dates) != len(image_paths):
        acquisition_dates = [extract_acquisition_date(p) for p in image_paths]

    def _emit(p, m):
        if progress_callback:
            progress_callback(p, m)
        logger.info("[%.1f%%] %s", p, m)

    dim_map = {"720p": (1280, 720), "1080p": (1920, 1080)}
    if final_quality.lower() == "original":
        W, H = 1280, 720
        if HAS_GDAL:
            ds = gdal.Open(str(image_paths[0]), gdal.GA_ReadOnly)
            if ds is not None:
                W, H = ds.RasterXSize, ds.RasterYSize
                ds = None
    else:
        W, H = dim_map.get(final_quality.lower(), (1280, 720))

    # Most video codecs (notably H.264 and mp4v) reject odd frame dimensions
    # and will either refuse to open or emit an unplayable stream. Rounding
    # down to even is the standard remedy and costs at most one pixel row.
    W = max(2, W - (W % 2))
    H = max(2, H - (H % 2))

    fmt = format_type.lower()
    out_p = Path(final_out)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    # Per-frame acquisition metadata (UTC / IST / local / day-night).
    time_info: List[Optional[Dict[str, Any]]] = [None] * len(image_paths)
    if show_acquisition_times:
        try:
            try:
                from .metadata_reader import read_acquisition_info
            except (ImportError, ValueError):
                from core.metadata_reader import read_acquisition_info
            for i, img_p in enumerate(image_paths):
                try:
                    info = read_acquisition_info(img_p)
                    time_info[i] = info if info.get("found") else None
                except Exception as exc:
                    logger.debug("No acquisition metadata for %s: %s", img_p, exc)
        except ImportError as exc:
            logger.debug("metadata_reader unavailable: %s", exc)

    total_imgs = len(image_paths)
    # Mutable counter so the nested renderer can report rings actually drawn;
    # the result must reflect what reached the frames, not what was requested.
    overlay_rings_drawn = [0]

    def _render_frame(idx: int) -> np.ndarray:
        img_p = image_paths[idx]
        date_str = acquisition_dates[idx]
        frame = load_raster_preview_frame(img_p, target_width=W, target_height=H)

        # Guarantee the exact declared size. cv2.VideoWriter silently discards
        # any frame whose dimensions differ from the ones it was opened with,
        # which produces a header-only file that looks like "export did nothing".
        if frame.shape[0] != H or frame.shape[1] != W:
            if HAS_CV2:
                frame = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
            else:
                fitted = np.zeros((H, W, 3), dtype=np.uint8)
                hh = min(H, frame.shape[0])
                ww = min(W, frame.shape[1])
                fitted[:hh, :ww] = frame[:hh, :ww]
                frame = fitted
        frame = np.ascontiguousarray(frame, dtype=np.uint8)

        # Mask vector outlines, drawn before the text banner so the banner
        # always stays legible on top.
        if overlay_vectors and idx < len(overlay_vectors) and overlay_vectors[idx]:
            placement = compute_frame_placement(img_p, W, H)
            if placement:
                try:
                    n_rings = draw_mask_vector_overlay(
                        frame, overlay_vectors[idx], placement,
                        color_rgb=overlay_color,
                        thickness=max(1, int(round(H / 540.0))),
                    )
                    overlay_rings_drawn[0] += int(n_rings)
                except Exception as exc:
                    logger.warning("Overlay failed on frame %d: %s", idx, exc)

        info = time_info[idx]
        lines = [f"{date_str}    Frame {idx + 1}/{total_imgs}"]
        if info:
            lines.append(f"UTC    {info.get('datetime_utc', '-')}")
            lines.append(f"IST    {info.get('datetime_ist', '-')}")
            lines.append(f"Local  {info.get('datetime_local', '-')}")
            lines.append(f"{info.get('day_night', 'Unknown')}")
        return _draw_banner(frame, lines, W, H)

    # ── GIF path (all frames must be held to build the animation) ───────────
    if fmt == "gif":
        if not HAS_PIL:
            raise ImportError(
                "Pillow (PIL) is required to export an animated GIF"
                + ("" if HAS_CV2 else " (OpenCV is also unavailable, so MP4/AVI export is not possible either)")
                + "."
            )
        _emit(10.0, f"Rendering {total_imgs} frames at {W}x{H} for GIF export...")
        pil_images = []
        for idx in range(total_imgs):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Timelapse export cancelled by operator.")
            _emit(10.0 + 70.0 * idx / total_imgs, f"Rendering frame {idx + 1}/{total_imgs}...")
            pil_images.append(Image.fromarray(_render_frame(idx)))

        _emit(85.0, "Writing animated GIF...")
        duration_ms = max(50, int(1000 / max(1, fps)))
        pil_images[0].save(
            str(out_p), save_all=True, append_images=pil_images[1:],
            duration=duration_ms, loop=0, optimize=False,
        )
        actual_path = out_p
        codec_used = "GIF"
    elif not HAS_CV2:
        # This interpreter has no video encoder (the QGIS-bundled Python ships
        # without OpenCV). Previously this path silently wrote a GIF under an
        # .mp4 name. Instead, hand the whole job to TIPS_env, which does.
        return _delegate_video_export_to_env(
            image_paths=image_paths,
            acquisition_dates=acquisition_dates,
            output_path=str(out_p),
            fps=fps,
            quality=final_quality,
            format_type=fmt,
            overlay_vectors=overlay_vectors,
            overlay_color=overlay_color,
            show_acquisition_times=show_acquisition_times,
            progress_callback=progress_callback,
            is_cancelled=is_cancelled,
        )
    else:
        # ── Video path: stream frames straight into the encoder ─────────────
        _emit(8.0, f"Opening video encoder at {W}x{H} @ {fps} fps...")
        writer, actual_path, codec_used = _open_video_writer(out_p, fmt, fps, (W, H))
        if writer is None:
            raise IOError(
                f"OpenCV could not open any video encoder for '{out_p.name}' at {W}x{H}. "
                "This OpenCV build appears to ship no usable video codec "
                "(avc1, mp4v, XVID and MJPG were all tried). Export as an "
                "animated GIF instead, which needs only Pillow."
            )

        try:
            for idx in range(total_imgs):
                if is_cancelled and is_cancelled():
                    raise RuntimeError("Timelapse export cancelled by operator.")
                _emit(10.0 + 80.0 * idx / total_imgs,
                      f"Encoding frame {idx + 1}/{total_imgs}: {Path(image_paths[idx]).name}")
                writer.write(cv2.cvtColor(_render_frame(idx), cv2.COLOR_RGB2BGR))
        finally:
            writer.release()

        # An encoder that opened but wrote nothing usable leaves a tiny file.
        # Catch that here rather than handing the user a broken video.
        size_bytes = actual_path.stat().st_size if actual_path.exists() else 0
        if size_bytes < 1024:
            raise IOError(
                f"The video encoder produced an unusable file ({size_bytes} bytes) using "
                f"codec '{codec_used}'. Try the AVI format, or export as an animated GIF."
            )

    _emit(100.0, f"Timelapse export completed: {actual_path.name} ({codec_used})")

    return {
        "status": "SUCCESS",
        "output_path": str(actual_path),
        "requested_path": str(out_p),
        "container_changed": str(actual_path) != str(out_p),
        "frame_count": total_imgs,
        "resolution": f"{W}x{H}",
        "format": actual_path.suffix.lstrip("."),
        "codec": codec_used,
        "fps": fps,
        "frames_with_metadata": sum(1 for t in time_info if t),
        "overlay_applied": overlay_rings_drawn[0] > 0,
        "overlay_rings_drawn": overlay_rings_drawn[0],
    }


def _delegate_video_export_to_env(
    image_paths: List[str],
    acquisition_dates: List[str],
    output_path: str,
    fps: int,
    quality: str,
    format_type: str,
    overlay_vectors: Optional[List[Optional[str]]],
    overlay_color: tuple,
    show_acquisition_times: bool,
    progress_callback: Optional[Callable[[float, str], None]],
    is_cancelled: Optional[Callable[[], bool]],
) -> Dict[str, Any]:
    """Runs a timelapse video export in the TIPS_env interpreter.

    The job is passed as a JSON file rather than on the command line so long
    scene lists cannot overflow the Windows command-length limit. Progress lines
    are streamed back, and the child is terminated promptly on cancellation.
    """
    import json
    import subprocess
    import tempfile

    try:
        from .device_utils import get_conda_python_path, close_process
    except (ImportError, ValueError):
        from core.device_utils import get_conda_python_path, close_process

    py_exe = get_conda_python_path()
    if not py_exe or not os.path.isfile(py_exe) or os.path.abspath(py_exe) == os.path.abspath(sys.executable):
        raise IOError(
            "MP4/AVI export needs OpenCV, which this Python environment does not "
            "provide, and the TIPS_env interpreter was not found. Export as an "
            "animated GIF instead, or install the TIPS_env environment."
        )

    job = {
        "image_paths": list(image_paths),
        "acquisition_dates": list(acquisition_dates),
        "output_path": output_path,
        "fps": int(fps),
        "quality": quality,
        "format_type": format_type,
        "overlay_vectors": list(overlay_vectors) if overlay_vectors else None,
        "overlay_color": list(overlay_color),
        "show_acquisition_times": bool(show_acquisition_times),
    }
    fd, job_path = tempfile.mkstemp(suffix=".json", prefix="tips_timelapse_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(job, fh)

    repo_root = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    for k in ("PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE"):
        env.pop(k, None)
    env["PYTHONPATH"] = repo_root
    env["PYTHONIOENCODING"] = "utf-8"
    py_dir = str(Path(py_exe).parent)
    env["PATH"] = "{0};{0}\\Scripts;{0}\\Library\\bin;".format(py_dir) + env.get("PATH", "")

    creationflags = 0
    startupinfo = None
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

    proc = subprocess.Popen(
        [py_exe, "-u", "-m", "core.timeseries_engine", "--job", job_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=repo_root, env=env,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=creationflags, startupinfo=startupinfo,
    )

    result_json = None
    tail: List[str] = []
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if is_cancelled and is_cancelled():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise RuntimeError("Timelapse export cancelled by operator.")
            if line.startswith("PROGRESS:"):
                parts = line.split(":", 2)
                if len(parts) == 3 and progress_callback:
                    try:
                        progress_callback(float(parts[1]), parts[2])
                    except ValueError:
                        pass
            elif line.startswith("RESULT_JSON:"):
                result_json = line[len("RESULT_JSON:"):]
            else:
                tail.append(line)
                tail = tail[-12:]
        rc = proc.wait()
        # Release the pipe rather than leaving it for the collector.
        close_process(proc)
    finally:
        try:
            os.remove(job_path)
        except OSError:
            pass

    if rc == 0 and result_json:
        return json.loads(result_json)
    raise IOError(
        "Timelapse video export failed in TIPS_env (exit code {}):\n{}".format(rc, "\n".join(tail))
    )


class TimeSeriesEngine:
    """Namespace wrapper for Time Series operations."""
    extract_date_from_string = staticmethod(extract_acquisition_date)
    load_frame = staticmethod(load_raster_preview_frame)
    export_video_or_gif = staticmethod(export_timelapse_video)


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="TIPS timelapse export worker")
    parser.add_argument("--job", required=True, help="Path to a JSON export job file.")
    args = parser.parse_args()

    with open(args.job, "r", encoding="utf-8") as fh:
        job = json.load(fh)

    def _cli_progress(pct, msg):
        print("PROGRESS:{:.1f}:{}".format(float(pct), msg), flush=True)

    try:
        res = export_timelapse_video(
            image_paths=job["image_paths"],
            acquisition_dates=job.get("acquisition_dates"),
            output_path=job["output_path"],
            fps=job.get("fps", 2),
            quality=job.get("quality", "1080p"),
            format_type=job.get("format_type"),
            overlay_vectors=job.get("overlay_vectors"),
            overlay_color=tuple(job.get("overlay_color") or (0, 229, 255)),
            show_acquisition_times=job.get("show_acquisition_times", True),
            progress_callback=_cli_progress,
        )
    except Exception as exc:
        print("ERROR: {}".format(exc), flush=True)
        sys.exit(1)

    print("RESULT_JSON:" + json.dumps(res), flush=True)
