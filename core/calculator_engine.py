"""
TIPS Raster Calculator Engine
=============================

Map algebra for single-band thermal rasters, with ArcGIS-style conditional
functions.

Language
--------
Rasters are referenced by letter: ``A``, ``B``, ``C`` ... (one single-band
raster each). Scalars, arithmetic (``+ - * / **``), comparisons (``< <= > >=
== !=``, including chained ``20 < A < 40``) and logic (``and or not`` or
``& | ~``) are supported.

Conditional functions (ArcGIS semantics)
    ``Con(condition, true_value[, false_value])``
        Where the condition holds, the result is ``true_value``; elsewhere
        ``false_value``, or NoData when it is omitted. ``Con(A > 35, A)`` keeps
        the *original* temperatures of qualifying pixels and nothing else.
    ``SetNull(condition, value)``   NoData where the condition holds.
    ``IsNull(X)``                   1 where X is NoData, else 0.

Cell statistics (per pixel, ignoring NoData)
    ``Mean Max Min Sum Median Std Range Count`` over any number of arguments.

Maths
    ``Abs Sqrt Exp Log Log10 Power Round Floor Ceil Clip``

Scene statistics (scalars over all valid pixels of a raster)
    ``A.mean  A.std  A.min  A.max  A.median``
    so a standardised anomaly is simply ``(A - A.mean) / A.std``.

Evaluation
----------
The expression is parsed to an abstract syntax tree and every node is checked
against a whitelist before anything runs, so an expression can only compute
raster values -- it cannot import, call arbitrary functions or touch files.
Secondary rasters are warped onto raster A's grid, and evaluation proceeds
block by block, so scene size is bounded by disk rather than memory.
"""

from __future__ import annotations

import ast
import sys
import os
import math
import operator
from typing import Any, Callable, Dict, List, Optional

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio


RASTER_NAMES = tuple("ABCDEFGH")
STAT_ATTRS = ("mean", "std", "min", "max", "median")


class ExpressionError(ValueError):
    """Raised for syntax errors or disallowed constructs, with a position."""


# ─────────────────────────────────────────────────────────────────────────────
# Function library
# ─────────────────────────────────────────────────────────────────────────────

def _f(x):
    return np.asarray(x, dtype=np.float64)


def _con(cond, true_val, false_val=np.nan):
    c = np.asarray(cond)
    if c.dtype != bool:
        c = np.nan_to_num(c.astype(np.float64), nan=0.0) != 0
    return np.where(c, _f(true_val), _f(false_val))


def _setnull(cond, value):
    c = np.asarray(cond)
    if c.dtype != bool:
        c = np.nan_to_num(c.astype(np.float64), nan=0.0) != 0
    return np.where(c, np.nan, _f(value))


def _cellstat(fn):
    def inner(*args):
        if not args:
            raise ExpressionError("Cell statistics need at least one argument.")
        stack = np.stack(np.broadcast_arrays(*[_f(a) for a in args]), axis=0)
        with np.errstate(all="ignore"):
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=RuntimeWarning)
                return fn(stack)
    return inner


FUNCTIONS: Dict[str, Callable] = {
    "Con": _con,
    "SetNull": _setnull,
    "IsNull": lambda x: np.isnan(_f(x)).astype(np.float64),
    "Mean": _cellstat(lambda s: np.nanmean(s, axis=0)),
    "Max": _cellstat(lambda s: np.nanmax(s, axis=0)),
    "Min": _cellstat(lambda s: np.nanmin(s, axis=0)),
    "Sum": _cellstat(lambda s: np.where(np.all(np.isnan(s), axis=0), np.nan, np.nansum(s, axis=0))),
    "Median": _cellstat(lambda s: np.nanmedian(s, axis=0)),
    "Std": _cellstat(lambda s: np.nanstd(s, axis=0)),
    "Range": _cellstat(lambda s: np.nanmax(s, axis=0) - np.nanmin(s, axis=0)),
    "Count": _cellstat(lambda s: np.sum(~np.isnan(s), axis=0).astype(np.float64)),
    "Abs": lambda x: np.abs(_f(x)),
    "Sqrt": lambda x: np.sqrt(_f(x)),
    "Exp": lambda x: np.exp(_f(x)),
    "Log": lambda x: np.log(_f(x)),
    "Log10": lambda x: np.log10(_f(x)),
    "Power": lambda x, p: np.power(_f(x), _f(p)),
    "Round": lambda x, d=0: np.round(_f(x), int(d)),
    "Floor": lambda x: np.floor(_f(x)),
    "Ceil": lambda x: np.ceil(_f(x)),
    "Clip": lambda x, lo, hi: np.clip(_f(x), _f(lo), _f(hi)),
}

# Case-insensitive aliases so "con(", "CON(" and "Con(" all work.
_FUNC_LOOKUP = {k.lower(): k for k in FUNCTIONS}

_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
    ast.BitAnd: None, ast.BitOr: None,
}
_CMPOPS = {
    ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
    ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne,
}


# ─────────────────────────────────────────────────────────────────────────────
# Parsing & validation
# ─────────────────────────────────────────────────────────────────────────────

def _normalise(expr: str) -> str:
    # Allow the common "AND"/"OR"/"NOT" upper-case spellings from GIS tools.
    import re
    s = expr.strip()
    s = re.sub(r"\bAND\b", "and", s)
    s = re.sub(r"\bOR\b", "or", s)
    s = re.sub(r"\bNOT\b", "not", s)
    return s


def parse(expr: str) -> ast.Expression:
    """Parses and validates an expression; raises ExpressionError on problems."""
    if not expr or not expr.strip():
        raise ExpressionError("The expression is empty.")
    src = _normalise(expr)
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError("Syntax error at column {}: {}".format((exc.offset or 0), exc.msg))

    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, ast.operator, ast.cmpop, ast.boolop, ast.unaryop)):
            continue
        if isinstance(node, (ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare)):
            continue
        if sys.version_info < (3, 8) and isinstance(node, ast.Num):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            continue
        if isinstance(node, ast.Name):
            if node.id.upper() in RASTER_NAMES and len(node.id) == 1:
                continue
            if node.id.lower() in _FUNC_LOOKUP:
                continue
            if node.id.lower() in ("nodata", "null", "nan", "pi"):
                continue
            raise ExpressionError("Unknown name '{}'. Use raster letters A-H or a listed function.".format(node.id))
        if isinstance(node, ast.Attribute):
            if (isinstance(node.value, ast.Name) and node.value.id.upper() in RASTER_NAMES
                    and node.attr.lower() in STAT_ATTRS):
                continue
            raise ExpressionError("Unsupported attribute '.{}'. Use .mean .std .min .max .median.".format(node.attr))
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id.lower() in _FUNC_LOOKUP and not node.keywords:
                continue
            raise ExpressionError("Unsupported function call.")
        raise ExpressionError("Unsupported element: {}".format(type(node).__name__))
    return tree


def referenced_rasters(tree: ast.Expression) -> List[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and len(node.id) == 1 and node.id.upper() in RASTER_NAMES:
            names.add(node.id.upper())
    return sorted(names)


def referenced_stats(tree: ast.Expression) -> List[tuple]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            out.add((node.value.id.upper(), node.attr.lower()))
    return sorted(out)


# ─────────────────────────────────────────────────────────────────────────────
# Evaluation
# ─────────────────────────────────────────────────────────────────────────────

def _eval(node, env):
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.Constant):
        return float(node.value)
    if sys.version_info < (3, 8) and isinstance(node, ast.Num):
        return float(node.n)
    if isinstance(node, ast.Name):
        key = node.id
        if len(key) == 1 and key.upper() in RASTER_NAMES:
            return env["rasters"][key.upper()]
        low = key.lower()
        if low in ("nodata", "null", "nan"):
            return np.nan
        if low == "pi":
            return math.pi
        raise ExpressionError("'{}' is a function; call it with parentheses.".format(key))
    if isinstance(node, ast.Attribute):
        return env["stats"][(node.value.id.upper(), node.attr.lower())]
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env)
        if isinstance(node.op, ast.USub):
            return -_f(v)
        if isinstance(node.op, ast.UAdd):
            return _f(v)
        if isinstance(node.op, (ast.Not, ast.Invert)):
            return ~_bool(v)
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left, env), _eval(node.right, env)
        if isinstance(node.op, ast.BitAnd):
            return _bool(left) & _bool(right)
        if isinstance(node.op, ast.BitOr):
            return _bool(left) | _bool(right)
        op = _BINOPS.get(type(node.op))
        if op is None:
            raise ExpressionError("Unsupported operator.")
        return op(_f(left), _f(right))
    if isinstance(node, ast.BoolOp):
        vals = [_bool(_eval(v, env)) for v in node.values]
        out = vals[0]
        for v in vals[1:]:
            out = (out & v) if isinstance(node.op, ast.And) else (out | v)
        return out
    if isinstance(node, ast.Compare):
        left = _f(_eval(node.left, env))
        result = None
        for op, comp in zip(node.ops, node.comparators):
            right = _f(_eval(comp, env))
            part = _CMPOPS[type(op)](left, right)
            result = part if result is None else (result & part)
            left = right
        return result
    if isinstance(node, ast.Call):
        fn = FUNCTIONS[_FUNC_LOOKUP[node.func.id.lower()]]
        args = [_eval(a, env) for a in node.args]
        try:
            return fn(*args)
        except TypeError:
            raise ExpressionError("Wrong number of arguments for {}().".format(node.func.id))
    raise ExpressionError("Unsupported element: {}".format(type(node).__name__))


def _bool(v):
    a = np.asarray(v)
    if a.dtype == bool:
        return a
    return np.nan_to_num(a.astype(np.float64), nan=0.0) != 0


def validate(expr: str, available: List[str]) -> Dict[str, Any]:
    """Checks an expression without touching any raster.

    Returns ``{"ok": bool, "message": str, "rasters": [...]}``. A dry run on a
    tiny synthetic block catches argument-count and type errors too.
    """
    try:
        tree = parse(expr)
        refs = referenced_rasters(tree)
        missing = [r for r in refs if r not in available]
        if missing:
            return {"ok": False, "message": "Raster {} is not assigned.".format(", ".join(missing)), "rasters": refs}
        env = {
            "rasters": {r: np.array([[1.0, 2.0], [np.nan, 4.0]]) for r in RASTER_NAMES},
            "stats": {(r, s): 1.0 for r in RASTER_NAMES for s in STAT_ATTRS},
        }
        with np.errstate(all="ignore"):
            out = _eval(tree, env)
        np.asarray(out)
        return {"ok": True, "message": "Valid expression using {}.".format(", ".join(refs) or "constants"),
                "rasters": refs}
    except ExpressionError as exc:
        return {"ok": False, "message": str(exc), "rasters": []}
    except Exception as exc:
        return {"ok": False, "message": "Invalid expression: {}".format(exc), "rasters": []}


def _scene_stats(ds, width, height, which: List[str]) -> Dict[str, float]:
    """Exact scene statistics (streamed; median via histogram refinement)."""
    n = 0
    s1 = 0.0
    s2 = 0.0
    vmin, vmax = math.inf, -math.inf
    for xo, yo, xs, ys in rio.iter_windows(width, height, 2048):
        a = rio.read_block(ds, xo, yo, xs, ys)
        v = a[~np.isnan(a)]
        if v.size:
            n += v.size
            s1 += float(v.sum())
            s2 += float(np.square(v).sum())
            vmin = min(vmin, float(v.min()))
            vmax = max(vmax, float(v.max()))
    if n == 0:
        return {k: float("nan") for k in STAT_ATTRS}
    mean = s1 / n
    out = {"mean": mean, "std": math.sqrt(max(0.0, s2 / n - mean * mean)), "min": vmin, "max": vmax}
    if "median" in which:
        vals = []
        for xo, yo, xs, ys in rio.iter_windows(width, height, 2048):
            a = rio.read_block(ds, xo, yo, xs, ys)
            vals.append(a[~np.isnan(a)].astype(np.float32))
        out["median"] = float(np.median(np.concatenate(vals))) if vals else float("nan")
    return out


def run_calculation(
    expression: str,
    rasters: Dict[str, str],
    output_path: str,
    reference: str = "A",
    resampling: str = "bilinear",
    progress_callback=None,
    is_cancelled=None,
) -> Dict[str, Any]:
    """Evaluates an expression over single-band rasters and writes the result.

    Args:
        expression: Map algebra expression.
        rasters: Letter -> raster path (single band; band 1 is used).
        output_path: Destination GeoTIFF (Float32, NoData = NaN).
        reference: Letter whose grid (extent, resolution, CRS) defines the output.
        resampling: Resampling used to bring other rasters onto that grid.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    tree = parse(expression)
    refs = referenced_rasters(tree)
    if not refs:
        raise ExpressionError("The expression does not reference any raster.")
    missing = [r for r in refs if r not in rasters]
    if missing:
        raise ExpressionError("Raster {} is not assigned.".format(", ".join(missing)))
    ref_letter = reference if reference in rasters else refs[0]
    ref = rio.info(rasters[ref_letter])

    _emit(2, "Aligning {} raster(s) to the grid of {}...".format(len(refs), ref_letter))
    datasets = {}
    for r in refs:
        datasets[r] = rio.aligned_dataset(ref, rasters[r], resampling, exact=True)

    stats = {}
    needed = referenced_stats(tree)
    for i, letter in enumerate(sorted({s[0] for s in needed})):
        which = [s[1] for s in needed if s[0] == letter]
        _emit(5 + 10.0 * i / max(1, len(needed)), "Computing scene statistics of {}...".format(letter))
        st = _scene_stats(datasets[letter], ref.width, ref.height, which)
        for k, v in st.items():
            stats[(letter, k)] = v

    if any(os.path.normcase(os.path.abspath(rio.clean_path(p))) == os.path.normcase(os.path.abspath(output_path))
           for p in rasters.values()):
        raise ValueError("Choose a separate output file.")
    out_ds = rio.create_like(ref, output_path, "Float32", float("nan"))
    output_path = out_ds.GetDescription()
    band = out_ds.GetRasterBand(1)
    windows = list(rio.iter_windows(ref.width, ref.height, 1024))
    n_valid = 0
    vmin, vmax = math.inf, -math.inf

    try:
        for i, (xo, yo, xs, ys) in enumerate(windows):
            if is_cancelled and is_cancelled():
                raise RuntimeError("Calculation cancelled.")
            env = {"rasters": {r: rio.read_block(datasets[r], xo, yo, xs, ys) for r in refs}, "stats": stats}
            with np.errstate(all="ignore"):
                res = _eval(tree, env)
            res = np.asarray(res)
            if res.dtype == bool:
                # A bare condition yields 1/0; pixels NoData in every input stay NoData.
                res = res.astype(np.float64)
                allnan = np.all([np.isnan(env["rasters"][r]) for r in refs], axis=0)
                res[allnan] = np.nan
            res = np.broadcast_to(_f(res), (ys, xs)).astype(np.float64)
            res[~np.isfinite(res)] = np.nan
            if len(refs) == 1 and not any(isinstance(node, ast.Call) and node.func.id.lower() in
                                           ("isnull", "count") for node in ast.walk(tree)):
                res[np.isnan(env["rasters"][refs[0]])] = np.nan
            res = res.astype(np.float32)
            res[~np.isfinite(res)] = np.nan
            band.WriteArray(res, xo, yo)
            v = res[~np.isnan(res)]
            if v.size:
                n_valid += int(v.size)
                vmin = min(vmin, float(v.min()))
                vmax = max(vmax, float(v.max()))
            _emit(15 + 83.0 * (i + 1) / len(windows), "Evaluating block {}/{}".format(i + 1, len(windows)))
        band.FlushCache()
        try:
            band.ComputeStatistics(False)
        except Exception:
            pass
    finally:
        band = None
        out_ds = None
        datasets = None

    _emit(100, "Calculation complete.")
    total = ref.width * ref.height
    return {
        "status": "SUCCESS",
        "output_path": str(output_path),
        "reference": ref_letter,
        "rasters_used": refs,
        "valid_pixels": n_valid,
        "total_pixels": total,
        "qualified_percent": round(100.0 * n_valid / total, 4) if total else 0.0,
        "min": None if n_valid == 0 else vmin,
        "max": None if n_valid == 0 else vmax,
    }


PRESETS = [
    ("Hot pixels above a threshold (keep original values)", "Con(A > 35, A)"),
    ("Temperature window (keep original values)", "Con((A >= 20) and (A <= 40), A)"),
    ("Pixels warmer than reference raster B", "Con(A > B, A)"),
    ("Temperature change (A minus B)", "A - B"),
    ("Absolute change", "Abs(A - B)"),
    ("Significant warming above 2 degrees", "Con((A - B) > 2, A - B)"),
    ("Persistent hotspot in all three dates", "Con((A > 35) and (B > 35) and (C > 35), A)"),
    ("Mean of three dates", "Mean(A, B, C)"),
    ("Maximum of three dates", "Max(A, B, C)"),
    ("Temporal variability (std of three dates)", "Std(A, B, C)"),
    ("Standardised anomaly (z-score)", "(A - A.mean) / A.std"),
    ("Anomalous pixels above 2 sigma (keep values)", "Con((A - A.mean) / A.std > 2, A)"),
    ("Rescale to 0 - 1", "(A - A.min) / (A.max - A.min)"),
    ("Kelvin to Celsius", "A - 273.15"),
    ("Celsius to Kelvin", "A + 273.15"),
    ("Remove values below zero", "SetNull(A < 0, A)"),
    ("Qualifying mask (1 = condition true)", "Con(A > 35, 1, 0)"),
]
