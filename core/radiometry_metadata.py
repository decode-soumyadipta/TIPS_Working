"""
TIPS Radiometric Parameter Discovery
====================================

Finds the conversion parameters for a thermal image in the product metadata
that ships beside it, so an analyst does not have to copy numbers by hand.

What is looked for, and where
-----------------------------
=============================  =========================================
Quantity                       Source
=============================  =========================================
Atmospheric transmission       product metadata, ``atmospheric_model_transmission``
Upwelling radiance             product metadata, ``atmospheric_model_upwelling``
Downwelling radiance           product metadata, ``atmospheric_model_downwelling``
Spectral filter (day/night)    product metadata, ``filter``
Radiometric gain               frame index, ``scale``
Radiometric offset             frame index, ``offset``
=============================  =========================================

Two shapes of product exist and they carry different things. A brightness
temperature product has the atmospheric parameters only when its own metadata
records them; the calibration gain and offset belong to the primary product and
live per frame in its index file. Rather than guess, every value is returned
with the file it came from, and anything absent is reported as absent so the
panel can ask for it instead of silently assuming a default.

Matching is by identity, not by position: a folder can hold several products,
so the metadata whose own identifier or asset list names *this* image is the one
used. A metadata file that describes a different scene is never applied.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from typing import Any, Dict, List, Optional

#: Keys are matched with and without the vendor prefix that real files carry.
_PREFIXES = ("", "satvu:", "gsv:")

_PARAM_KEYS = {
    "tau": "atmospheric_model_transmission",
    "l_up": "atmospheric_model_upwelling",
    "l_down_tau": "atmospheric_model_downwelling",
}


def _clean(path: str) -> str:
    """Filesystem path a layer source refers to.

    An image inside an archive is addressed as
    ``/vsizip/C:/.../frames.zip/frame.tiff``. The archive itself is the real
    file on disk, so the member name is dropped -- otherwise the containing
    folder resolves to the archive, which is not a directory, and the search
    for metadata beside the image finds nothing.
    """
    p = str(path or "").split("|")[0]
    for prefix in ("/vsizip/", "/vsigzip/", "/vsitar/", "/vsicurl/"):
        if p.startswith(prefix):
            p = p[len(prefix):]
    m = re.search(r"^(.*\.(?:zip|tar|tar\.gz|tgz))[\\/]", p, re.IGNORECASE)
    if m:
        p = m.group(1)
    return p


def _inner_frame_name(path: str) -> Optional[str]:
    """Frame file name when the image is addressed inside a zip archive."""
    p = str(path or "")
    if "/vsizip/" not in p and ".zip" not in p.lower():
        return None
    m = re.search(r"\.zip[\\/]+(.+)$", p, re.IGNORECASE)
    return os.path.basename(m.group(1)) if m else None


def _get(props: Dict[str, Any], name: str):
    for pre in _PREFIXES:
        if pre + name in props:
            return props[pre + name]
    return None


def _candidate_metadata_files(image_path: str, max_up: int = 3) -> List[str]:
    """metadata.json files beside the image, then in parent folders."""
    start = os.path.dirname(os.path.abspath(_clean(image_path)))
    seen, out = set(), []
    folder = start
    for _ in range(max_up + 1):
        if not folder or folder in seen:
            break
        seen.add(folder)
        try:
            names = os.listdir(folder)
        except OSError:
            # Not a readable directory (an archive, or a permission problem).
            # Keep walking up rather than abandoning the search here.
            names = []
        for n in sorted(names):
            if n.lower().endswith(".json"):
                out.append(os.path.join(folder, n))
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return out


def _describes(doc: Dict[str, Any], stem: str, frame: Optional[str]) -> bool:
    """Whether this metadata document is about this image."""
    ident = str(doc.get("id") or "")
    if ident and (ident.lower() in stem.lower() or stem.lower().startswith(ident.lower())):
        return True
    for asset in (doc.get("assets") or {}).values():
        href = os.path.basename(str((asset or {}).get("href") or ""))
        if not href:
            continue
        base = os.path.splitext(href)[0].lower()
        if base and (base == stem.lower() or stem.lower().startswith(base)):
            return True
        # A frame inside the archive this metadata lists.
        if frame and href.lower().endswith(".zip"):
            return True
    return False


#: Processing level of a product, from what its metadata says it is. Used to
#: offer only the conversions that apply to it.
LEVEL_PRIMARY = "Primary (DN)"
LEVEL_BT = "Brightness temperature (K)"
LEVEL_TOA = "TOA radiance (L1C)"
LEVEL_RADIANCE = "Radiance"

_TIPS_LEVELS = {
    "TOA radiance": LEVEL_TOA,
    "BOA radiance": LEVEL_RADIANCE,
    "Radiance": LEVEL_RADIANCE,
    "Brightness temperature": LEVEL_BT,
}


def _names_exactly(doc: Dict[str, Any], stem: str) -> bool:
    """Whether the metadata describes this very file, not a relative of it.

    A derived file saved beside a product -- ``..._SBT_Celsius.tif`` next to
    the SBT's metadata -- shares its name prefix but not its units, so a
    prefix match is not enough to say what the pixels are.
    """
    if str(doc.get("id") or "").lower() == stem.lower():
        return True
    for asset in (doc.get("assets") or {}).values():
        href = os.path.basename(str((asset or {}).get("href") or ""))
        if href and os.path.splitext(href)[0].lower() == stem.lower():
            return True
    return False


def find_product_metadata(image_path: str) -> Optional[Dict[str, Any]]:
    """The metadata document describing this image, or None.

    Returns ``{"path", "doc", "matched"}``; ``matched`` is False when a single
    metadata file was found in the folder but does not name this image, which
    is reported rather than trusted.
    """
    clean = _clean(image_path)
    stem = os.path.splitext(os.path.basename(clean))[0]
    frame = _inner_frame_name(image_path)
    fallback = None
    for cand in _candidate_metadata_files(image_path):
        try:
            with io.open(cand, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except (IOError, OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        if _describes(doc, stem, frame):
            return {"path": cand, "doc": doc, "matched": True}
        if fallback is None and doc.get("properties"):
            fallback = {"path": cand, "doc": doc, "matched": False}
    return fallback


def _find_frame_index(image_path: str, doc_dir: str) -> Optional[str]:
    for folder in (os.path.dirname(os.path.abspath(_clean(image_path))), doc_dir):
        if not folder or not os.path.isdir(folder):
            continue
        for n in sorted(os.listdir(folder)):
            if n.lower().endswith(".csv") and "frame_index" in n.lower():
                return os.path.join(folder, n)
    return None


def read_frame_calibration(index_path: str, frame_name: Optional[str]) -> Dict[str, Any]:
    """Gain and offset for one frame from the product's frame index.

    The index holds one row per frame with its own calibration. When the
    specific frame is known it is matched by file name; otherwise the values are
    returned only if every frame shares them, because applying one frame's
    calibration to another is a silent radiometric error.
    """
    rows = []
    try:
        with io.open(index_path, "r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                rows.append(row)
    except (IOError, OSError, ValueError) as exc:
        return {"found": False, "reason": "Could not read the frame index: {}".format(exc)}
    if not rows:
        return {"found": False, "reason": "The frame index is empty."}

    def _num(row, key):
        try:
            return float(row.get(key))
        except (TypeError, ValueError):
            return None

    if frame_name:
        for row in rows:
            if os.path.basename(str(row.get("filename") or "")).lower() == frame_name.lower():
                return {"found": True, "gain": _num(row, "scale"), "offset": _num(row, "offset"),
                        "frame": frame_name, "frames": len(rows),
                        "integration_time_ms": _num(row, "integration_time_ms"),
                        "reason": "matched frame {}".format(frame_name)}

    # Compared with a relative tolerance and returned unrounded. Rounding to a
    # fixed number of decimals keeps only ~12 significant figures of a gain of
    # order 1e-4, which is itself a silent calibration error.
    gains = [_num(r, "scale") for r in rows if _num(r, "scale") is not None]
    offsets = [_num(r, "offset") for r in rows if _num(r, "offset") is not None]

    def _shared(vals):
        if not vals:
            return False
        ref = vals[0]
        return all(abs(v - ref) <= 1e-12 * max(1.0, abs(ref)) for v in vals)

    if _shared(gains) and _shared(offsets):
        return {"found": True, "gain": gains[0], "offset": offsets[0],
                "frame": None, "frames": len(rows),
                "integration_time_ms": _num(rows[0], "integration_time_ms"),
                "reason": "all {} frames share one calibration".format(len(rows))}
    return {"found": False, "frames": len(rows),
            "gain": _num(rows[0], "scale"), "offset": _num(rows[0], "offset"),
            "reason": ("the {} frames have different calibrations, so the frame being "
                       "converted must be identified".format(len(rows)))}


def read_radiometric_params(image_path: str) -> Dict[str, Any]:
    """Every conversion parameter discoverable for this image.

    Returns a dict whose ``values`` maps parameter name to value (or None) and
    whose ``sources`` maps the same names to a human-readable origin. Nothing is
    defaulted: a parameter that could not be found is None, so the caller can
    ask for it.
    """
    result = {
        "image": _clean(image_path),
        "metadata_path": None,
        "matched": False,
        "collection": None,
        "platform": None,
        "datetime": None,
        "filter": None,
        "epsg": None,
        "gsd": None,
        "frame_index": None,
        "frame": _inner_frame_name(image_path) or os.path.basename(_clean(image_path)),
        "sun_elevation": None,
        "off_nadir": None,
        "level": None,
        "values": {k: None for k in ("tau", "l_up", "l_down_tau", "gain", "offset")},
        "sources": {},
        "notes": [],
    }

    found = find_product_metadata(image_path)
    if not found:
        result["notes"].append(
            "No product metadata was found beside this image, so every parameter "
            "must be entered by hand.")
        return result

    doc, path = found["doc"], found["path"]
    props = doc.get("properties") or {}
    result["metadata_path"] = path
    result["matched"] = bool(found["matched"])
    result["collection"] = doc.get("collection")
    result["platform"] = _get(props, "platform")
    result["datetime"] = _get(props, "datetime")
    result["filter"] = _get(props, "filter")
    result["epsg"] = _get(props, "proj:epsg") or props.get("proj:epsg")
    result["gsd"] = _get(props, "gsd")
    sun = _get(props, "view:sun_elevation")
    result["sun_elevation"] = float(sun) if isinstance(sun, (int, float)) else None
    result["off_nadir"] = _get(props, "view:off_nadir")
    if not result["matched"]:
        result["notes"].append(
            "The metadata in this folder ({}) does not name this image. Check that it "
            "is the right product before using these values.".format(os.path.basename(path)))

    label = os.path.basename(path)
    for key, meta_key in _PARAM_KEYS.items():
        val = _get(props, meta_key)
        if isinstance(val, (int, float)):
            result["values"][key] = float(val)
            result["sources"][key] = label
    for key in _PARAM_KEYS:
        if result["values"][key] is None:
            result["sources"][key] = "not in the metadata"

    index = _find_frame_index(image_path, os.path.dirname(path))
    if index:
        result["frame_index"] = index
        cal = read_frame_calibration(index, result["frame"])
        if cal.get("found"):
            result["values"]["gain"] = cal.get("gain")
            result["values"]["offset"] = cal.get("offset")
            src = "{} ({})".format(os.path.basename(index), cal.get("reason"))
            result["sources"]["gain"] = src
            result["sources"]["offset"] = src
            result["integration_time_ms"] = cal.get("integration_time_ms")
        else:
            result["sources"]["gain"] = "not resolved"
            result["sources"]["offset"] = "not resolved"
            result["notes"].append(cal.get("reason", "The frame index could not be used."))
    else:
        result["sources"]["gain"] = "no frame index beside this image"
        result["sources"]["offset"] = "no frame index beside this image"

    # What the pixels are, when the metadata can say so with certainty.
    stem = os.path.splitext(os.path.basename(_clean(image_path)))[0]
    tips_level = _get(props, "tips:target_level")
    collection = str(doc.get("collection") or "").lower()
    if tips_level and _names_exactly(doc, stem):
        result["level"] = _TIPS_LEVELS.get(str(tips_level))
    elif collection == "surface-brightness-temperature" and _names_exactly(doc, stem):
        result["level"] = LEVEL_BT
    elif collection == "primary" and str(result["sources"].get("gain", "")).find("matched frame") >= 0:
        result["level"] = LEVEL_PRIMARY

    missing = [k for k, v in result["values"].items() if v is None]
    if missing:
        result["notes"].append(
            "Not available from metadata: {}. Enter these to use a conversion that "
            "needs them.".format(", ".join(missing)))
    return result


def summarise(params: Dict[str, Any]) -> str:
    """One-paragraph description of what was discovered, for the panel."""
    if not params.get("metadata_path"):
        return "No product metadata found. Enter the parameters by hand."
    bits = []
    if params.get("collection"):
        bits.append("product: {}".format(params["collection"]))
    if params.get("platform"):
        bits.append(str(params["platform"]))
    if params.get("filter"):
        bits.append("{} filter".format(params["filter"]))
    if params.get("datetime"):
        bits.append(str(params["datetime"]))
    head = "Read {}{}: {}.".format(
        os.path.basename(params["metadata_path"]),
        "" if params.get("matched") else " (does not name this image)",
        ", ".join(bits) if bits else "no descriptive fields")
    have = [k for k, v in params["values"].items() if v is not None]
    if have:
        head += " Found " + ", ".join(
            "{} = {:.6g}".format(k, params["values"][k]) for k in have) + "."
    return head
