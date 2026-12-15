"""
TIPS Reclassification Engine
============================

ArcGIS-style Reclassify for single-band rasters.

A remap table lists *old* values -- either unique values (for classified or
integer rasters) or value ranges (for continuous thermal rasters) -- and the
*new* class each is assigned to. Several old entries may map to the same new
class, and the new class may be written as a number or as a name:

    old            new
    1              1
    2              1          <- many-to-one
    3              Hot        <- a named class
    4              Hot
    5              NoData     <- removed from the output

Output encoding
---------------
The output is an integer raster. Numeric new values are used as the pixel code
directly. Each distinct *name* is given the next free integer code, and the
name is stored as the band's category label, so the classification carries its
own legend into any GIS that opens it. ``NoData`` (case-insensitive) sets the
pixel to NoData. Values not covered by any row become NoData, or keep their
original value when ``missing="keep"`` (ArcGIS "change missing values to
NoData" unchecked).

Ranges follow ArcGIS: ``from <= value < to``, except the last range, which also
includes its upper bound so the scene maximum is never left unclassified.
"""

from __future__ import annotations

import csv
import io
import math
from typing import Any, Dict, List, Optional

import numpy as np

try:
    from . import raster_io as rio
    from .classification_engine import sample_ramp
except (ImportError, ValueError):
    from core import raster_io as rio
    from core.classification_engine import sample_ramp


NODATA_WORDS = ("nodata", "no data", "null", "none")


def _parse_number(text) -> Optional[float]:
    try:
        v = float(str(text).strip())
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def unique_values(path: str, max_values: int = 1024) -> Dict[str, Any]:
    """Unique pixel values with counts and category labels, for remap tables.

    Returns ``{"values": [...], "counts": [...], "labels": [...], "is_integer": bool}``.
    Raises ValueError when the raster has too many distinct values to be
    meaningfully reclassified value-by-value -- use ranges instead.
    """
    ri = rio.info(path)
    ds = rio.gdal.Open(ri.path)
    # GDAL loads the .aux.xml sidecar (where GeoTIFF category names live)
    # lazily; touching the geotransform first guarantees the labels are read.
    ds.GetGeoTransform()
    band = ds.GetRasterBand(1)
    cats = band.GetRasterCategoryNames() or []
    counts: Dict[float, int] = {}
    for xo, yo, xs, ys in rio.iter_windows(ri.width, ri.height, 2048):
        a = rio.to_float(band.ReadAsArray(xo, yo, xs, ys), ri.nodata)
        v = a[~np.isnan(a)]
        if not v.size:
            continue
        u, c = np.unique(v, return_counts=True)
        for val, n in zip(u.tolist(), c.tolist()):
            counts[val] = counts.get(val, 0) + n
        if len(counts) > max_values:
            ds = None
            raise ValueError(
                "The raster has more than {} distinct values; reclassify it by ranges instead.".format(max_values))
    ds = None
    vals = sorted(counts)
    labels = []
    for v in vals:
        idx = int(v) if float(v).is_integer() else -1
        labels.append(cats[idx] if 0 <= idx < len(cats) and cats[idx] else "")
    return {
        "values": vals,
        "counts": [counts[v] for v in vals],
        "labels": labels,
        "is_integer": all(float(v).is_integer() for v in vals),
    }


def build_rows_from_breaks(edges: List[float]) -> List[Dict[str, Any]]:
    """Range rows from class edges ``[min, b1, ..., max]`` (new = 1..n)."""
    rows = []
    for i in range(len(edges) - 1):
        rows.append({"from": float(edges[i]), "to": float(edges[i + 1]), "new": str(i + 1)})
    return rows


def resolve_codes(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Maps each row's 'new' text to an integer code (or NoData).

    Returns ``{"row_codes": [...], "legend": {code: name}}`` where a row code
    of None means NoData.
    """
    numeric_codes = set()
    names: List[str] = []
    for r in rows:
        t = str(r.get("new", "")).strip()
        if not t or t.lower() in NODATA_WORDS:
            continue
        n = _parse_number(t)
        if n is not None:
            if not float(n).is_integer():
                raise ValueError("New value '{}' must be an integer or a class name.".format(t))
            numeric_codes.add(int(n))
        elif t not in names:
            names.append(t)

    next_code = (max(numeric_codes) + 1) if numeric_codes else 1
    name_codes = {}
    for nm in names:
        while next_code in numeric_codes:
            next_code += 1
        name_codes[nm] = next_code
        next_code += 1

    row_codes = []
    legend: Dict[int, str] = {}
    for r in rows:
        t = str(r.get("new", "")).strip()
        if not t or t.lower() in NODATA_WORDS:
            row_codes.append(None)
            continue
        n = _parse_number(t)
        code = int(n) if n is not None else name_codes[t]
        row_codes.append(code)
        label = str(r.get("label") or (t if n is None else "")).strip()
        if code not in legend or (label and not legend[code]):
            legend[code] = label or str(code)
    return {"row_codes": row_codes, "legend": legend}


def reclassify(
    input_path: str,
    output_path: str,
    rows: List[Dict[str, Any]],
    mode: str = "unique",
    missing: str = "nodata",
    ramp: str = "thermal",
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Applies a remap table and writes an integer class raster.

    Args:
        rows: For ``mode="unique"`` each row has ``old`` and ``new``; for
            ``mode="range"`` each row has ``from``, ``to`` and ``new``.
        missing: ``"nodata"`` or ``"keep"`` for values matched by no row.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    if not rows:
        raise ValueError("The remap table is empty.")
    ri = rio.info(input_path)
    resolved = resolve_codes(rows)
    codes = resolved["row_codes"]
    legend = resolved["legend"]

    all_codes = [c for c in codes if c is not None]
    lo = min(all_codes) if all_codes else 0
    hi = max(all_codes) if all_codes else 0
    if missing == "keep":
        # Kept originals share the output, so the type must hold them too.
        dtype, nodata = "Float32", float("nan")
    elif lo >= 1 and hi <= 254:
        dtype, nodata = "Byte", 0
    elif lo >= -32767 and hi <= 32767:
        dtype, nodata = "Int16", -32768
    else:
        dtype, nodata = "Int32", -2147483648

    if mode == "range":
        ranges = []
        for r, c in zip(rows, codes):
            f, t = _parse_number(r.get("from")), _parse_number(r.get("to"))
            if f is None or t is None:
                raise ValueError("Every range row needs numeric From and To values.")
            ranges.append((min(f, t), max(f, t), c))
        top = max(t for _, t, _ in ranges)
    else:
        mapping = []
        for r, c in zip(rows, codes):
            o = _parse_number(r.get("old"))
            if o is None:
                raise ValueError("Old value '{}' is not numeric.".format(r.get("old")))
            mapping.append((o, c))

    src = rio.gdal.Open(ri.path)
    band = src.GetRasterBand(1)
    out = rio.create_like(ri, output_path, dtype, nodata)
    ob = out.GetRasterBand(1)
    windows = list(rio.iter_windows(ri.width, ri.height, 1024))
    class_counts: Dict[Any, int] = {}

    try:
        for i, (xo, yo, xs, ys) in enumerate(windows):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Reclassification cancelled.")
            a = rio.to_float(band.ReadAsArray(xo, yo, xs, ys), ri.nodata)
            valid = ~np.isnan(a)
            res = np.full(a.shape, np.nan)
            matched = np.zeros(a.shape, dtype=bool)
            if mode == "range":
                for f, t, c in ranges:
                    sel = valid & ~matched & (a >= f) & ((a < t) | ((a <= t) if t == top else False))
                    if c is not None:
                        res[sel] = c
                    matched |= sel
            else:
                for o, c in mapping:
                    sel = valid & ~matched & np.isclose(a, o, rtol=0.0, atol=1e-9 * max(1.0, abs(o)))
                    if c is not None:
                        res[sel] = c
                    matched |= sel
            if missing == "keep":
                keep = valid & ~matched
                res[keep] = a[keep]
            vals = res[~np.isnan(res)]
            if vals.size:
                u, cnt = np.unique(vals, return_counts=True)
                for v, n in zip(u.tolist(), cnt.tolist()):
                    class_counts[v] = class_counts.get(v, 0) + n
            write = np.where(np.isnan(res), nodata, res) if not dtype.startswith("Float") else res
            ob.WriteArray(write.astype(rio._np_dtype(dtype)), xo, yo)
            _emit(5 + 90.0 * (i + 1) / len(windows), "Reclassifying block {}/{}".format(i + 1, len(windows)))
        ob.FlushCache()
    finally:
        ob = None
        out = None
        src = None

    colors = {}
    if legend and dtype != "Float32" and min(legend) >= 0 and max(legend) < 65536:
        ordered = sorted(legend)
        ramp_cols = sample_ramp(ramp, len(ordered))
        colors = {c: ramp_cols[i] for i, c in enumerate(ordered)}
        names = [""] * (max(ordered) + 1)
        for c, nm in legend.items():
            names[c] = nm
        if dtype == "Byte":
            rio.set_categories(str(output_path), names, colors)
        else:
            rio.set_categories(str(output_path), names, None)

    total = sum(class_counts.values())
    _emit(100, "Reclassification complete.")
    return {
        "status": "SUCCESS",
        "output_path": str(output_path),
        "legend": {int(k): v for k, v in legend.items()},
        "colors": {int(k): list(v) for k, v in colors.items()},
        "class_counts": {(int(k) if float(k).is_integer() else k): v for k, v in class_counts.items()},
        "classified_pixels": total,
        "dtype": dtype,
    }


# ─────────────────────────────────────────────────────────────────────────────
# CSV remap tables
# ─────────────────────────────────────────────────────────────────────────────

def rows_to_csv(rows: List[Dict[str, Any]], mode: str, path: str):
    with io.open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if mode == "range":
            w.writerow(["From", "To", "New", "Label"])
            for r in rows:
                w.writerow([r.get("from"), r.get("to"), r.get("new", ""), r.get("label", "")])
        else:
            w.writerow(["Old", "New", "Label"])
            for r in rows:
                w.writerow([r.get("old"), r.get("new", ""), r.get("label", "")])


def rows_from_csv(path: str) -> Dict[str, Any]:
    with io.open(path, "r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = [h.strip().lower() for h in next(reader, [])]
        data = [row for row in reader if any(cell.strip() for cell in row)]
    if "from" in header and "to" in header:
        fi, ti = header.index("from"), header.index("to")
        ni = header.index("new") if "new" in header else 2
        li = header.index("label") if "label" in header else None
        rows = [{"from": r[fi], "to": r[ti], "new": r[ni] if ni < len(r) else "",
                 "label": r[li] if li is not None and li < len(r) else ""} for r in data]
        return {"mode": "range", "rows": rows}
    oi = header.index("old") if "old" in header else 0
    ni = header.index("new") if "new" in header else 1
    li = header.index("label") if "label" in header else None
    rows = [{"old": r[oi], "new": r[ni] if ni < len(r) else "",
             "label": r[li] if li is not None and li < len(r) else ""} for r in data]
    return {"mode": "unique", "rows": rows}
