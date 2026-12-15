"""
TIPS Multi-Frame Composite
==========================

Combines every frame of a HotSat Primary acquisition into one calibrated,
orthorectified image -- the "single stacked frame" the mission's own SBT
product is built from, reproduced from the Primary delivery, with the frame
burst's two kinds of noise measured and reduced.

What a burst offers, measured on real HotSat-2 data
---------------------------------------------------
* **Random noise** differs frame to frame (about 40 mK per frame there).
  Averaging N good frames divides it by about the square root of N -- the
  mission's stated purpose for the frame rate.
* **A fixed pattern** -- a small constant offset per detector pixel -- was
  about four times larger (about 170 mK). Averaging cannot touch it, because
  it is identical in every frame. But the scene drifts across the detector
  during the burst (1.3 px along one axis on that acquisition), so scene and
  pattern move relative to each other and can be separated: the pattern is
  measured from the frames themselves and subtracted. Its magnitude and
  structure are recorded in the output metadata.
* **Resolution** is not improved beyond the native sampling. That would need
  the frames to sample the ground at many different sub-pixel positions in
  both directions; a burst drifts along one direction only, so a finer grid
  would interpolate rather than resolve. The measured drift is recorded, so
  this is checkable rather than asserted.

Processing chain
----------------
1.  **Calibration, per frame.** ``L = scale * DN + offset`` with each frame's
    own coefficients from the frame index; frames are never combined in DN.
2.  **Usable-data mask, per frame.** Pixels the delivered UDM flags, DN 0 and
    the outermost detector ring are excluded from that frame only.
3.  **Registration by image content**: affine Lucas-Kanade least squares on
    low-passed images, from a phase-correlation start. Low-passing matters:
    at full resolution the fixed pattern anchors the answer at zero motion.
    The frames' own sensor models are not used for relative alignment -- they
    disagree with the image content by up to a pixel.
4.  **Screening**, on statistics the pattern cannot influence: random noise
    from consecutive-frame differences, and fine-detail energy measured in
    each frame's own geometry with the noise floor removed. A frame smeared
    during its exposure, or unusually noisy, is left out with the reason
    recorded.
5.  **The fixed pattern**, estimated from the accepted frames with exact
    Fourier shifts (an interpolating round trip would mistake the scene's own
    fine detail for pattern) and subtracted.
6.  **Consensus geolocation.** Each frame's sensor model independently places
    every pixel on the ground; the image is placed at their mean.
7.  **Stacking straight onto the map grid.** Each output pixel is traced
    through the geometry into every frame and sampled there once (Keys
    bicubic), so sharp features -- small hot targets -- are interpolated a
    single time. Samples are combined by a robust mean whose rejection scale
    is the larger of the frame noise and the actual spread of samples at that
    pixel, so single-frame transients go and genuine sharp targets stay.
8.  **Bad-pixel correction** for the few map pixels no frame measured,
    flagged in the quality layer.

Outputs, in one folder named like the product:

* ``<name>.tif``            TOA spectral radiance, W m-2 sr-1 um-1, float32,
                            north-up UTM at the native sampling.
* ``<name>_quality.tif``    band 1: frames contributing to each pixel (0 where
                            the pixel was corrected); band 2: standard error.
* ``metadata.json``         the mission's field names plus the full stacking
                            record, so later conversions read their parameters
                            automatically.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import time
import warnings
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

try:
    from osgeo import gdal, osr
    gdal.UseExceptions()
except ImportError:  # pragma: no cover - GDAL is always present inside QGIS
    gdal = osr = None

try:
    from . import raster_io as rio
    from . import radiometry_engine as rad
    from . import radiometry_metadata as radmeta
    from .rpc_model import RPCModel, utm_epsg_for
except (ImportError, ValueError):  # pragma: no cover - direct-script fallback
    from core import raster_io as rio
    from core import radiometry_engine as rad
    from core import radiometry_metadata as radmeta
    from core.rpc_model import RPCModel, utm_epsg_for


ProgressCb = Optional[Callable[[float, str], None]]

#: A frame whose residual noise exceeds this multiple of the burst's median is
#: treated as degraded and left out.
REJECT_NOISE_FACTOR = 2.0

#: Samples further than this many of their frame's own standard deviations
#: from the per-pixel median are treated as transients and dropped.
DEFAULT_CLIP_SIGMA = 3.5

#: Rows processed at a time, to keep memory bounded on any laptop.
BLOCK_ROWS = 128

_RASTER_EXTS = (".tif", ".tiff")


# ─────────────────────────────────────────────────────────────────────────────
# Discovery
# ─────────────────────────────────────────────────────────────────────────────

def _find_product_dir(source: str) -> str:
    """The acquisition folder: the one holding the frame index."""
    p = rio.local_source_path(str(source))
    start = p if os.path.isdir(p) else os.path.dirname(os.path.abspath(p))
    folder = start
    for _ in range(4):
        try:
            names = os.listdir(folder)
        except OSError:
            names = []
        if any(n.lower().endswith(".csv") and "frame_index" in n.lower() for n in names):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    raise ValueError(
        "No frame index was found at or above '{}'. Point at a Primary "
        "acquisition folder, its frames folder or archive, or any one of its "
        "frames.".format(source))


def _locate(product_dir: str, member: str) -> Optional[str]:
    """Where one frame file lives: unpacked beside the product, or in its archive."""
    for root in [product_dir] + sorted(
            os.path.join(product_dir, d) for d in os.listdir(product_dir)
            if os.path.isdir(os.path.join(product_dir, d))):
        cand = os.path.join(root, member)
        if os.path.isfile(cand):
            return cand
    for z in sorted(n for n in os.listdir(product_dir) if n.lower().endswith(".zip")):
        zp = os.path.join(product_dir, z)
        try:
            with zipfile.ZipFile(zp) as archive:
                names = archive.namelist()
        except (OSError, zipfile.BadZipFile):
            continue
        for n in names:
            if os.path.basename(n) == member:
                return "/vsizip/" + os.path.abspath(zp).replace("\\", "/") + "/" + n
    return None


def discover(source: str) -> Dict[str, Any]:
    """Everything needed to composite one acquisition.

    The frame index is the authority on which files are frames: products
    derived from a frame and saved beside it (a converted brightness
    temperature, say) are never mistaken for one.
    """
    product_dir = _find_product_dir(source)
    index = sorted(n for n in os.listdir(product_dir)
                   if n.lower().endswith(".csv") and "frame_index" in n.lower())[0]
    index_path = os.path.join(product_dir, index)
    with io.open(index_path, "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise ValueError("The frame index '{}' lists no frames.".format(index))

    def _f(row, key):
        try:
            return float(row.get(key))
        except (TypeError, ValueError):
            return None

    frames, missing = [], []
    for row in rows:
        name = os.path.basename(str(row.get("filename") or ""))
        if not name:
            continue
        path = _locate(product_dir, name)
        if not path:
            missing.append(name)
            continue
        stem, ext = os.path.splitext(name)
        udm = _locate(product_dir, stem + "_UDM" + ext)
        frames.append({
            "name": name, "path": path, "udm": udm,
            "scale": _f(row, "scale"), "offset": _f(row, "offset"),
            "datetime": row.get("datetime"),
            "integration_time_ms": _f(row, "integration_time_ms"),
            "off_nadir": _f(row, "view_off_nadir"),
            "view_zenith": _f(row, "view_zenith"),
        })
    if not frames:
        raise ValueError("None of the {} frames listed in '{}' could be found.".format(
            len(rows), index))
    bad_cal = [f["name"] for f in frames if f["scale"] is None or f["offset"] is None]
    if bad_cal:
        raise ValueError("The frame index has no calibration for: {}.".format(
            ", ".join(bad_cal[:5])))

    params = radmeta.read_radiometric_params(frames[0]["path"])
    return {
        "product_dir": product_dir,
        "product_name": os.path.basename(product_dir.rstrip("\\/")),
        "frame_index": index_path,
        "frames": frames,
        "missing": missing,
        "params": params,
    }


def summarise(info: Dict[str, Any]) -> str:
    """One line describing an acquisition, for the panel."""
    fr = info["frames"]
    p = info.get("params") or {}
    t0 = str(fr[0].get("datetime") or "")[:22]
    t1 = str(fr[-1].get("datetime") or "")[11:22]
    its = sorted({f["integration_time_ms"] for f in fr if f["integration_time_ms"]})
    text = "{} frames, {} filter, {} to {} UTC, {} ms".format(
        len(fr), p.get("filter") or "unknown", t0, t1,
        "/".join("{:g}".format(v) for v in its) or "?")
    if info.get("missing"):
        text += "; {} listed frame(s) not found".format(len(info["missing"]))
    return text + "."


# ─────────────────────────────────────────────────────────────────────────────
# Reading
# ─────────────────────────────────────────────────────────────────────────────

def _read_window(path: str, xoff: int, yoff: int, xs: int, ys: int) -> np.ndarray:
    ds = gdal.Open(path)
    try:
        return ds.GetRasterBand(1).ReadAsArray(xoff, yoff, xs, ys)
    finally:
        ds = None


def _frame_size(path: str) -> Tuple[int, int]:
    ds = gdal.Open(path)
    try:
        return ds.RasterXSize, ds.RasterYSize
    finally:
        ds = None


#: Detector rows and columns trimmed at each frame edge. The outermost ring of
#: this detector behaves unlike the rest -- on real data its temporal noise runs
#: up to hundreds of times the typical level -- and it is 0.3% of the frame.
BORDER_PX = 1


def read_radiance(frame: Dict[str, Any], xoff: int = 0, yoff: int = 0,
                  xs: int = None, ys: int = None) -> np.ndarray:
    """TOA radiance for (a window of) one frame, NaN where unusable."""
    w, h = _frame_size(frame["path"])
    if xs is None or ys is None:
        xs, ys = w - xoff, h - yoff
    dn = _read_window(frame["path"], xoff, yoff, xs, ys).astype(np.float64)
    bad = dn <= 0
    if frame.get("udm"):
        udm = _read_window(frame["udm"], xoff, yoff, xs, ys)
        bad |= udm > 0
    if BORDER_PX:
        rows = np.arange(yoff, yoff + ys)[:, None]
        cols = np.arange(xoff, xoff + xs)[None, :]
        bad |= ((rows < BORDER_PX) | (rows >= h - BORDER_PX)
                | (cols < BORDER_PX) | (cols >= w - BORDER_PX))
    rad_ = frame["scale"] * dn + frame["offset"]
    rad_[bad] = np.nan
    return rad_


# ─────────────────────────────────────────────────────────────────────────────
# Registration
# ─────────────────────────────────────────────────────────────────────────────

def _dft_upsample(data, rows, cols, usfac, roff, coff):
    """Matrix-multiply DFT of a small upsampled region (Guizar-Sicairos 2008)."""
    nr, nc = data.shape
    kc = np.exp((-1j * 2 * np.pi / (nc * usfac)) *
                (np.fft.ifftshift(np.arange(nc))[:, None] - np.floor(nc / 2)) *
                (np.arange(cols)[None, :] - coff))
    kr = np.exp((-1j * 2 * np.pi / (nr * usfac)) *
                (np.arange(rows)[:, None] - roff) *
                (np.fft.ifftshift(np.arange(nr))[None, :] - np.floor(nr / 2)))
    return kr @ data @ kc


def _central_gradient(a: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    gy = np.full(a.shape, np.nan); gx = np.full(a.shape, np.nan)
    gy[1:-1] = 0.5 * (a[2:] - a[:-2])
    gx[:, 1:-1] = 0.5 * (a[:, 2:] - a[:, :-2])
    return gx, gy


#: Gaussian low-pass applied before registration, in pixels. The detector's
#: residual fixed-pattern noise is fixed in sensor coordinates and mostly
#: pixel-scale; registered at full resolution it pulls the estimate towards
#: zero motion. On real HotSat data full-resolution matching recovered only
#: half the true drift, and whitened phase correlation none of it; after this
#: low-pass the measured drift agrees with the sensor models' own prediction
#: (correlation 0.99).
REGISTRATION_LOWPASS_PX = 2.0


def _gauss_transfer(shape, sigma):
    ky = np.fft.fftfreq(shape[0])[:, None]
    kx = np.fft.fftfreq(shape[1])[None, :]
    return np.exp(-(ky ** 2 + kx ** 2) * (2 * np.pi * sigma) ** 2 / 2.0)


def _lowpass_masked(a: np.ndarray, G: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Normalised convolution: low-passes and fills masked pixels in one step.

    Returns the filtered image and its support (the fraction of the kernel that
    fell on valid data). Pixels with little support are unreliable and are
    left out of the fit.
    """
    m = np.isfinite(a)
    v = np.where(m, a, 0.0)
    num = np.real(np.fft.ifft2(np.fft.fft2(v) * G))
    den = np.real(np.fft.ifft2(np.fft.fft2(m.astype(np.float64)) * G))
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(den > 1e-3, num / den, np.nan)
    return out, den


class Registrar(object):
    """Registers frames to one reference, with the reference prepared once.

    Least-squares (Lucas-Kanade) affine registration on low-passed images, from
    a phase-correlation start. See :func:`register_frame`.
    """

    def __init__(self, ref: np.ndarray, step: int = 4,
                 lowpass_px: float = REGISTRATION_LOWPASS_PX, max_iter: int = 20):
        self.H, self.W = ref.shape
        self.step = step
        self.max_iter = max_iter
        self.G = _gauss_transfer(ref.shape, lowpass_px) if lowpass_px else None
        self.ref_lp, support = self._filter(ref)
        # Coarse stage: correlate on a stronger low-pass, window, cache the FFT.
        self.Gc = _gauss_transfer(ref.shape, max(3.0, 1.5 * (lowpass_px or 0)))
        self.win = np.hanning(self.H)[:, None] * np.hanning(self.W)[None, :]
        self.ref_fft = np.fft.fft2(self._window(self.ref_lp))
        # Fine stage: lattice, gradients and Jacobian of the reference.
        cx, cy = (self.W - 1) / 2.0, (self.H - 1) / 2.0
        self.cx, self.cy = cx, cy
        ys = np.arange(3, self.H - 3, step, dtype=np.float64)
        xs = np.arange(3, self.W - 3, step, dtype=np.float64)
        Y, X = np.meshgrid(ys, xs, indexing="ij")
        gxr, gyr = _central_gradient(self.ref_lp)
        iy = Y.astype(np.int64); ix = X.astype(np.int64)
        r = self.ref_lp[iy, ix]; gx = gxr[iy, ix]; gy = gyr[iy, ix]
        ok = (np.isfinite(r) & np.isfinite(gx) & np.isfinite(gy)
              & (support[iy, ix] > 0.5 if support is not None else True))
        self.x = (X - cx)[ok]; self.y = (Y - cy)[ok]
        self.r = r[ok]; self.X = X[ok]; self.Y = Y[ok]
        J = np.stack([gx[ok] * self.x, gx[ok] * self.y, gx[ok],
                      gy[ok] * self.x, gy[ok] * self.y, gy[ok]], axis=1)
        self.scale = np.array([self.W / 2.0, self.H / 2.0, 1.0,
                               self.W / 2.0, self.H / 2.0, 1.0])
        self.Jn = J * self.scale[None, :]

    def _filter(self, a):
        if self.G is None:
            return a.astype(np.float64), None
        return _lowpass_masked(a, self.G)

    def _window(self, a):
        f = np.where(np.isfinite(a), a, np.nanmean(a))
        return (f - f.mean()) * self.win

    def coarse(self, img_lp: np.ndarray) -> Tuple[float, float, float]:
        B = np.fft.fft2(self._window(img_lp))
        R = B * np.conj(self.ref_fft)
        R /= np.abs(R) + 1e-15
        R = R * self.Gc
        return _peak_from_cross_spectrum(R)

    def register(self, img: np.ndarray) -> Dict[str, Any]:
        img_lp, _ = self._filter(img)
        gdy, gdx, gpeak = self.coarse(img_lp)
        trans = self._solve(img_lp, np.array([0.0, 0.0, gdx, 0.0, 0.0, gdy]), [2, 5])
        if trans is None:
            return {"A": np.zeros((2, 2)), "b": np.array([gdx, gdy]), "peak": gpeak,
                    "residual_px": None, "se_px": None, "model": "translation (coarse)",
                    "converged": False}
        aff = self._solve(img_lp, trans[0], [0, 1, 2, 3, 4, 5])
        use_aff = False
        if aff is not None:
            a11, a12, _, a21, a22, _ = aff[0]
            spread = max(abs(a11) * self.W / 2 + abs(a12) * self.H / 2,
                         abs(a21) * self.W / 2 + abs(a22) * self.H / 2)
            use_aff = spread >= 0.01 and aff[1] <= trans[1] * 1.001
        prm, sig, se, conv = aff if use_aff else trans
        cx, cy = self.cx, self.cy
        A = np.array([[prm[0], prm[1]], [prm[3], prm[4]]])
        b = np.array([prm[2] - prm[0] * cx - prm[1] * cy,
                      prm[5] - prm[3] * cx - prm[4] * cy])
        return {"A": A, "b": b, "peak": gpeak, "residual_px": None, "se_px": se,
                "model": "affine" if use_aff else "translation", "converged": bool(conv),
                "residual_sigma": float(sig)}

    def _solve(self, img, params, cols):
        prm = params.copy()
        converged = False
        last = None
        tcols = [k for k, c in enumerate(cols) if c in (2, 5)]
        for _ in range(self.max_iter):
            dxp = prm[0] * self.x + prm[1] * self.y + prm[2]
            dyp = prm[3] * self.x + prm[4] * self.y + prm[5]
            warped = sample(img, self.X + dxp, self.Y + dyp, "cubic")
            e = self.r - warped
            ok = np.isfinite(e)
            if ok.sum() < 50:
                return None
            ee = e[ok]
            sig = 1.4826 * np.median(np.abs(ee - np.median(ee))) + 1e-15
            k = 1.345 * sig
            w = np.ones(ee.size)
            big = np.abs(ee) > k
            w[big] = k / np.abs(ee[big])
            Jk = self.Jn[ok][:, cols]
            JtW = Jk.T * w
            Hm = JtW @ Jk
            try:
                delta = np.linalg.solve(Hm, JtW @ ee)
            except np.linalg.LinAlgError:
                return None
            upd = np.zeros(6); upd[cols] = delta * self.scale[cols]
            prm = prm + upd
            last = (sig, Hm)
            if np.abs(delta[tcols]).max() < 1e-4:
                converged = True
                break
            if abs(prm[2]) > 50 or abs(prm[5]) > 50:
                return None
        sig, Hm = last
        try:
            cov = sig ** 2 * np.linalg.inv(Hm)
            se = float(np.sqrt(sum(cov[k, k] for k in tcols)))
        except np.linalg.LinAlgError:
            se = float("nan")
        return prm, sig, se, converged


def _peak_from_cross_spectrum(R: np.ndarray, upsample: int = 50) -> Tuple[float, float, float]:
    """Correlation peak, refined by an upsampled DFT, from a cross spectrum."""
    cc = np.fft.ifft2(R)
    mag = np.abs(cc)
    py, px = np.unravel_index(int(np.argmax(mag)), mag.shape)
    peak = float(mag[py, px] / (np.abs(R).mean() + 1e-15))
    nr, nc = R.shape
    dy = py - nr if py > nr // 2 else py
    dx = px - nc if px > nc // 2 else px
    dy = round(dy * upsample) / upsample
    dx = round(dx * upsample) / upsample
    region = int(math.ceil(upsample * 1.5))
    centre = np.fix(region / 2.0)
    up = _dft_upsample(np.conj(R), region, region, upsample,
                       centre - dy * upsample, centre - dx * upsample)
    up = np.abs(np.conj(up))
    uy, ux = np.unravel_index(int(np.argmax(up)), up.shape)
    return (float(dy + (uy - centre) / upsample), float(dx + (ux - centre) / upsample),
            min(1.0, peak))


#: A frame whose fine-detail energy falls below this fraction of the burst's
#: median has lost detail -- smear during the exposure -- and is left out.
#: Good frames of a burst agree to within a few percent.
MIN_SHARPNESS = 0.85


def sharpness(img: np.ndarray, window: np.ndarray, band=(0.15, 0.40),
              floor_band=(0.42, 0.5)) -> Tuple[float, float]:
    """Scene detail in a mid-frequency band, in the frame's own geometry.

    Returns ``(scene, noise)``: the band's energy with the noise floor removed,
    and that floor. The floor is read from the frame's own highest
    frequencies, where the scene has almost no energy left and what remains is
    random noise and detector pattern -- both white, so the same per frequency
    in the band being measured.

    Measured without resampling, so it does not depend on where the frame sits
    relative to the others. Smear during the exposure removes mid-band detail
    and lowers ``scene``; noise does not raise it.
    """
    m = np.isfinite(img)
    if not m.any():
        return float("nan"), float("nan")
    # Masked pixels are excluded with a smooth taper, never filled: a fill is
    # seeded from the values around a hole, so a bright feature drifting past
    # the edge of a masked area would change the filled energy from frame to
    # frame and pass for a change in sharpness.
    taper = np.real(np.fft.ifft2(np.fft.fft2(m.astype(np.float64))
                                 * _gauss_transfer(img.shape, 1.5))) ** 4
    taper[~m] = 0.0
    w = window * np.clip(taper, 0.0, 1.0)
    vals = np.where(m, img, 0.0)
    mean = float((vals * w).sum() / max(w.sum(), 1e-12))
    a = np.where(m, img - mean, 0.0) * w
    P = np.abs(np.fft.fft2(a)) ** 2
    fy = np.fft.fftfreq(a.shape[0])[:, None]
    fx = np.fft.fftfreq(a.shape[1])[None, :]
    f = np.sqrt(fy ** 2 + fx ** 2)
    sel = (f >= band[0]) & (f <= band[1])
    hi = (f >= floor_band[0]) & (f <= floor_band[1])
    per_bin = float(np.median(P[hi])) if hi.any() else 0.0
    noise = per_bin * int(sel.sum())
    return float(P[sel].sum() - noise), noise


def register_frame(ref: np.ndarray, img: np.ndarray, step: int = 4,
                   lowpass_px: float = REGISTRATION_LOWPASS_PX) -> Dict[str, Any]:
    """Affine motion of ``img`` relative to ``ref`` by robust least squares.

    Lucas-Kanade on an affine warp: the six parameters minimising the
    difference between ``ref`` and ``img`` resampled through the warp, solved by
    Gauss-Newton from a phase-correlation start, on images low-passed by
    ``lowpass_px`` so the detector's fixed pattern does not anchor the answer.
    Every valid pixel on a ``step``-pixel lattice takes part, masked pixels do
    not, and Huber weights keep a changing target -- a flickering flare -- from
    pulling the solution. The covariance gives a standard error for the
    registration itself.

    The affine terms are kept only when they move some pixel by at least a
    hundredth of a pixel; otherwise the pure translation is used.

    Returns ``{"A", "b", "peak", "se_px", "model", "converged"}`` with
    displacement ``d(p) = A p + b`` in pixels such that ``img(p + d(p)) ~ ref(p)``.
    """
    return Registrar(ref, step=step, lowpass_px=lowpass_px).register(img)


def _displacement(reg: Dict[str, Any], x: np.ndarray, y: np.ndarray):
    A, b = reg["A"], reg["b"]
    return A[0, 0] * x + A[0, 1] * y + b[0], A[1, 0] * x + A[1, 1] * y + b[1]


# ─────────────────────────────────────────────────────────────────────────────
# Resampling
# ─────────────────────────────────────────────────────────────────────────────

def _keys(t: np.ndarray) -> np.ndarray:
    """Keys cubic convolution kernel, a = -0.5."""
    t = np.abs(t)
    out = np.zeros_like(t)
    m1 = t <= 1
    m2 = (t > 1) & (t < 2)
    out[m1] = 1.5 * t[m1] ** 3 - 2.5 * t[m1] ** 2 + 1
    out[m2] = -0.5 * t[m2] ** 3 + 2.5 * t[m2] ** 2 - 4 * t[m2] + 2
    return out


def sample(arr: np.ndarray, col: np.ndarray, row: np.ndarray,
           method: str = "cubic") -> np.ndarray:
    """Values of ``arr`` at fractional array positions (pixel centres at integers).

    Bicubic (Keys) where the whole 4x4 neighbourhood is valid; bilinear,
    renormalised over valid neighbours, where it is not -- but only where at
    least half of the interpolation weight falls on valid pixels, so missing
    data neither spreads nor is quietly replaced by a neighbour. NaN outside
    the array.
    """
    H, W = arr.shape
    col = np.asarray(col, dtype=np.float64)
    row = np.asarray(row, dtype=np.float64)
    out = np.full(col.shape, np.nan)
    inside = ((col >= -0.5) & (col <= W - 0.5) & (row >= -0.5) & (row <= H - 0.5)
              & np.isfinite(col) & np.isfinite(row))
    if not inside.any():
        return out
    c = col[inside]; r = row[inside]
    padded = np.pad(arr, 2, mode="constant", constant_values=np.nan)
    c0 = np.floor(c).astype(np.int64); r0 = np.floor(r).astype(np.int64)
    fc = c - c0; fr = r - r0

    def bilinear(sel):
        num = np.zeros(sel.sum()); den = np.zeros(sel.sum())
        rr_, cc_, fr_, fc_ = r0[sel], c0[sel], fr[sel], fc[sel]
        for dr, wr in ((0, 1 - fr_), (1, fr_)):
            for dc, wc in ((0, 1 - fc_), (1, fc_)):
                v = padded[rr_ + dr + 2, cc_ + dc + 2]
                w = wr * wc
                ok = np.isfinite(v)
                num += np.where(ok, v * w, 0.0)
                den += np.where(ok, w, 0.0)
        # Interpolate only where most of the weight falls on real data. With a
        # looser rule a flagged pixel sampled near its own centre -- 98% of the
        # weight on itself, 2% on a neighbour -- would silently take the
        # neighbour's value and be reported as measured.
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(den >= 0.5, num / den, np.nan)

    if method != "cubic":
        out[inside] = bilinear(np.ones(c.shape, dtype=bool))
        return out

    cub = np.zeros(c.shape)
    wr_ = [_keys(fr - k) for k in (-1, 0, 1, 2)]
    wc_ = [_keys(fc - k) for k in (-1, 0, 1, 2)]
    for i, dr in enumerate((-1, 0, 1, 2)):
        for j, dc in enumerate((-1, 0, 1, 2)):
            # NaN anywhere in the 4x4 neighbourhood propagates, and is caught below.
            cub += padded[r0 + dr + 2, c0 + dc + 2] * (wr_[i] * wc_[j])
    bad = ~np.isfinite(cub)
    if bad.any():
        cub[bad] = bilinear(bad)
    out[inside] = cub
    return out


def _fill_missing(arr: np.ndarray, max_iter: int = 50,
                  target: Optional[np.ndarray] = None) -> Tuple[np.ndarray, np.ndarray]:
    """Fills NaN cells from their valid neighbours (normalised convolution).

    Grows inward one ring at a time, so a filled value always comes from the
    nearest real measurements. Returns the filled array and a mask of what was
    filled.
    """
    out = arr.copy()
    filled = ~np.isfinite(out)
    # Only the requested holes are filled; missing data elsewhere (outside a
    # footprint, say) is left alone and never grown into.
    todo = filled & target if target is not None else filled.copy()
    k = np.array([[0.5, 1.0, 0.5], [1.0, 0.0, 1.0], [0.5, 1.0, 0.5]])
    for _ in range(max_iter):
        if not todo.any():
            break
        v = np.where(np.isfinite(out), out, 0.0)
        m = np.isfinite(out).astype(np.float64)
        pv = np.pad(v, 1); pm = np.pad(m, 1)
        num = np.zeros_like(v); den = np.zeros_like(v)
        for dy in range(3):
            for dx in range(3):
                if k[dy, dx] == 0:
                    continue
                num += k[dy, dx] * pv[dy:dy + v.shape[0], dx:dx + v.shape[1]]
                den += k[dy, dx] * pm[dy:dy + v.shape[0], dx:dx + v.shape[1]]
        can = todo & (den > 0)
        out[can] = num[can] / den[can]
        todo &= ~can
    done = filled & np.isfinite(out)
    if target is not None:
        done &= target
    return out, done


# ─────────────────────────────────────────────────────────────────────────────
# Terrain
# ─────────────────────────────────────────────────────────────────────────────

#: EGM96 geoid grid shipped with the plugin, so a terrain model given in heights
#: above sea level can be put on the ellipsoid the sensor model uses -- on any
#: machine, with no network and whatever PROJ data the local QGIS happens to have.
GEOID_GRID = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "data", "geoid", "egm96_15.gtx")


class _Terrain(object):
    """Height above the WGS 84 ellipsoid at a point: a constant, or a terrain model.

    Sensor models are defined in ellipsoidal height. Most terrain models --
    SRTM, Copernicus GLO-30, ASTER GDEM -- give height above the geoid (sea
    level), which differs from the ellipsoid by up to about 100 m. Near nadir
    that alone moves a pixel by several metres, so a geoid-referenced terrain
    model is corrected with the EGM96 undulation before use.
    """

    def __init__(self, constant: float, dem_path: Optional[str] = None,
                 bounds: Optional[Tuple[float, float, float, float]] = None,
                 dem_is_geoid: bool = True):
        self.constant = float(constant)
        self.dem = None
        self.geoid_applied = False
        if not dem_path:
            self.label = "scene reference height {:.1f} m (ellipsoidal)".format(self.constant)
            return
        ds = gdal.Open(rio.clean_path(dem_path))
        if ds is None:
            raise IOError("Could not open the terrain model '{}'.".format(dem_path))
        opts = dict(format="MEM", dstSRS="EPSG:4326", resampleAlg="bilinear",
                    outputType=gdal.GDT_Float32)
        if bounds:
            # Only the part under the scene: a continental terrain model would
            # otherwise be read in full.
            opts["outputBounds"] = bounds
        warped = gdal.Warp("", ds, options=gdal.WarpOptions(**opts))
        ds = None
        if warped is None:
            raise IOError("The terrain model does not cover this scene.")
        band = warped.GetRasterBand(1)
        arr = band.ReadAsArray().astype(np.float64)
        nd = band.GetNoDataValue()
        if nd is not None:
            arr[arr == nd] = np.nan
        self.gt = warped.GetGeoTransform()
        warped = None
        if not np.isfinite(arr).any():
            raise ValueError("The terrain model has no heights over this scene.")
        if dem_is_geoid:
            if not os.path.isfile(GEOID_GRID):
                raise IOError(
                    "The geoid grid needed to convert sea-level heights to "
                    "ellipsoidal ones is missing ({}).".format(GEOID_GRID))
            rows, cols = np.mgrid[0:arr.shape[0], 0:arr.shape[1]]
            lon = self.gt[0] + (cols + 0.5) * self.gt[1]
            lat = self.gt[3] + (rows + 0.5) * self.gt[5]
            arr = arr + geoid_undulation(lon, lat)
            self.geoid_applied = True
        self.dem = arr
        self.label = "terrain model {}{}".format(
            os.path.basename(str(dem_path)),
            " (sea-level heights put on the ellipsoid with EGM96)" if dem_is_geoid
            else " (ellipsoidal heights)")

    def height(self, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
        if self.dem is None:
            return np.full(np.shape(lon), self.constant)
        gt = self.gt
        col = (np.asarray(lon) - gt[0]) / gt[1] - 0.5
        row = (np.asarray(lat) - gt[3]) / gt[5] - 0.5
        h = sample(self.dem, col, row, "linear")
        return np.where(np.isfinite(h), h, self.constant)


_GEOID_CACHE = {}


def geoid_undulation(lon, lat) -> np.ndarray:
    """EGM96 geoid height above the WGS 84 ellipsoid, in metres."""
    if "grid" not in _GEOID_CACHE:
        ds = gdal.Open(GEOID_GRID)
        if ds is None:
            raise IOError("Could not read the geoid grid '{}'.".format(GEOID_GRID))
        _GEOID_CACHE["grid"] = ds.GetRasterBand(1).ReadAsArray().astype(np.float64)
        _GEOID_CACHE["gt"] = ds.GetGeoTransform()
        ds = None
    g, gt = _GEOID_CACHE["grid"], _GEOID_CACHE["gt"]
    lon = np.asarray(lon, dtype=np.float64)
    lat = np.asarray(lat, dtype=np.float64)
    # Bring longitude into the grid's own 360-degree span, whichever
    # convention (0..360 or -180..180) it and the caller use.
    lon = np.mod(lon - gt[0], 360.0) + gt[0]
    col = (lon - gt[0]) / gt[1] - 0.5
    row = (lat - gt[3]) / gt[5] - 0.5
    return sample(g, col, row, "linear")


# ─────────────────────────────────────────────────────────────────────────────
# The composite
# ─────────────────────────────────────────────────────────────────────────────

def _robust_sigma(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    if x.size < 10:
        return float("nan")
    return float(1.4826 * np.median(np.abs(x - np.median(x))))


def _transformers(epsg: int):
    wgs = osr.SpatialReference(); wgs.ImportFromEPSG(4326)
    utm = osr.SpatialReference(); utm.ImportFromEPSG(int(epsg))
    for s in (wgs, utm):
        try:
            s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        except AttributeError:  # GDAL 2: already lon/lat order
            pass
    return (osr.CoordinateTransformation(wgs, utm),
            osr.CoordinateTransformation(utm, wgs), utm)


def _apply(ct, xs: np.ndarray, ys: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    pts = ct.TransformPoints(np.column_stack([xs.ravel(), ys.ravel()]).tolist())
    a = np.asarray(pts, dtype=np.float64)
    return a[:, 0].reshape(xs.shape), a[:, 1].reshape(xs.shape)


#: The scene must drift at least this far across the detector during the
#: burst for the detector's fixed pattern to be told apart from the scene.
MIN_DRIFT_FOR_PATTERN_PX = 0.25



class _FrameCache(object):
    """Calibrated frames, held in memory when they fit, pattern-corrected on read."""

    def __init__(self, frames, W, H, budget_bytes=1.5e9):
        self.frames = frames
        self.W, self.H = W, H
        self.keep = len(frames) * W * H * 4 <= budget_bytes
        self.store = {}
        self.pattern = None

    def _raw(self, i):
        if i in self.store:
            return self.store[i].astype(np.float64)
        a = read_radiance(self.frames[i])
        if self.keep:
            self.store[i] = a.astype(np.float32)
        return a

    def get(self, i):
        a = self._raw(i)
        return a - self.pattern if self.pattern is not None else a

    def window(self, i, lo, hi):
        if self.keep:
            a = self._raw(i)[lo:hi]
        else:
            a = read_radiance(self.frames[i], 0, lo, self.W, hi - lo)
        if self.pattern is not None:
            a = a - self.pattern[lo:hi]
        return a


def _centre_shift(reg, W, H):
    dx, dy = _displacement(reg, np.array([W / 2.0]), np.array([H / 2.0]))
    return float(dx[0]), float(dy[0])


_PAD = 16


def _fast_size(n: int) -> int:
    """Smallest size >= n whose only prime factors are 2, 3 and 5.

    A transform length with a large prime factor (1312 = 32 x 41, say) is
    several times slower than a nearby 5-smooth one.
    """
    m = n
    while True:
        k = m
        for f in (2, 3, 5):
            while k % f == 0:
                k //= f
        if k == 1:
            return m
        m += 1


IMPUTATION_PASSES = 3


def estimate_fixed_pattern_wiener(cache: "_FrameCache", regs, indices, W, H,
                                  noise_sigma: float, regularisation: Optional[float] = None,
                                  passes: int = IMPUTATION_PASSES,
                                  check=None, progress=None) -> Tuple[np.ndarray, Dict[str, Any]]:
    """The detector's fixed pattern, solved directly frequency by frequency.

    Each frame is the scene shifted by that frame's motion, plus the pattern,
    plus noise. In the Fourier domain the shift is a phase, so at every spatial
    frequency the frames give a small least-squares problem in two unknowns,
    scene and pattern:

        P = (A - a B) / (1 - |a|^2),    S = B - P conj(a)

    with ``A`` the mean frame spectrum, ``B`` the mean phase-corrected
    spectrum and ``a`` the mean phase. ``g = 1 - |a|^2`` is how well that
    frequency is observed: near one where the frames' motion scrambles the
    phase, near zero where it does not -- for a burst drifting along one axis,
    frequencies that barely vary along it. Dividing by ``g`` there amplifies
    noise without limit, so the minimum-error (Wiener) form ``Y / (g + eps)``
    is used, ``eps`` being the noise-to-pattern power ratio: each frequency
    receives the correction the data support and no more.

    Masked pixels (the usable-data mask, the image border) do not fit a
    shift-and-add model. They are first given a smooth stand-in, then replaced
    by the model's own prediction -- the shifted scene plus the pattern -- and
    the problem solved again; after a few passes data and model agree, so a
    mask over a bright target cannot bleed into the pattern.

    Returns the pattern and a record: the pattern's full level, the fraction
    recoverable from this burst's motion, and the residual pattern the
    composite retains with and without the correction.
    """
    Hp, Wp = _fast_size(H + 2 * _PAD), _fast_size(W + 2 * _PAD)
    padding = ((_PAD, Hp - H - _PAD), (_PAD, Wp - W - _PAD))
    sl = (slice(_PAD, _PAD + H), slice(_PAD, _PAD + W))
    ky = np.fft.fftfreq(Hp)[:, None]
    kx = np.fft.rfftfreq(Wp)[None, :]
    n = float(len(indices))
    phis = {}
    a = np.zeros((Hp, Wp // 2 + 1), dtype=np.complex128)
    for i in indices:
        dx, dy = _centre_shift(regs[i], W, H)
        # Scene seen by frame i is s(q - d): its spectrum carries phase phi.
        phis[i] = (dx, dy)
        a += np.exp(-2j * np.pi * (ky * dy + kx * dx))
    a /= n
    g = np.clip(1.0 - np.abs(a) ** 2, 0.0, 1.0)

    def phi(i):
        dx, dy = phis[i]
        return np.exp(-2j * np.pi * (ky * dy + kx * dx))

    # Pixels that do not belong to the shift-and-add model: masked, or padding.
    invalid = {}
    G_fill = None
    current = {}
    for i in indices:
        if check:
            check()
        f = cache.get(i)
        m = np.isfinite(f)
        if not m.all():
            if G_fill is None:
                G_fill = _gauss_transfer(f.shape, 4.0)
            sm, _ = _lowpass_masked(f, G_fill)
            f = np.where(m, f, np.where(np.isfinite(sm), sm, np.nanmean(f)))
        fp = np.pad(f, padding, mode="reflect")
        bad = np.ones((Hp, Wp), dtype=bool)
        bad[sl] = ~m
        invalid[i] = bad
        current[i] = fp.astype(np.float32)

    w = np.ones_like(g); w[:, 1:-1] = 2.0          # rfft half-spectrum weights

    def solve_once(eps):
        A = np.zeros_like(a); B = np.zeros_like(a)
        for i in indices:
            if check:
                check()
            F = np.fft.rfft2(current[i])
            A += F
            B += np.conj(phi(i)) * F
        A /= n; B /= n
        Y = A - a * B
        with np.errstate(invalid="ignore", divide="ignore"):
            P = np.where(g + eps > 0, Y / (g + eps), 0.0)
        P[0, 0] = 0.0                       # the mean level is not a pattern
        S = B - P * np.conj(a)
        return P, S

    if regularisation is None:
        P0, _ = solve_once(0.05)
        rough = np.fft.irfft2(P0, s=(Hp, Wp))[sl]
        # Level of the whole pattern from this first, heavily damped estimate.
        m1 = float((w * (g / (g + 0.05)) ** 2).sum() / w.sum())
        sigma_p = max(float(np.sqrt(max(_robust_sigma(rough) ** 2, 1e-24) / max(m1, 1e-9))), 1e-12)
        eps = (noise_sigma ** 2) / (n * sigma_p ** 2)
    else:
        eps = float(regularisation)

    for k in range(max(1, passes) + 1):
        if progress:
            progress(k, passes + 1)
        P, S = solve_once(eps)
        if k == passes:
            break
        # Replace every model-foreign pixel by what the model predicts there.
        p_sp = np.fft.irfft2(P, s=(Hp, Wp))
        for i in indices:
            pred = np.fft.irfft2(S * phi(i), s=(Hp, Wp)) + p_sp
            cur = current[i]
            cur[invalid[i]] = pred[invalid[i]]

    pattern = np.fft.irfft2(P, s=(Hp, Wp))[sl]
    pattern -= np.nanmedian(pattern)

    # The pattern's whole level, from the part recovered: for a white pattern
    # the estimate's variance is sigma_p^2 <(g/(g+eps))^2> plus its noise.
    m1 = float((w * (g / (g + eps)) ** 2).sum() / w.sum())
    m2 = float((w * g / (g + eps) ** 2).sum() / w.sum())
    var_est = _robust_sigma(pattern) ** 2
    level = float(np.sqrt(max(var_est - (noise_sigma ** 2 / n) * m2, 0.0) / max(m1, 1e-9)))
    # What the composite keeps. Stacking the aligned frames averages the pattern
    # with weight |a|^2; the correction's error at each frequency is the part of
    # the pattern not recovered plus the estimate's own noise.
    aa = np.abs(a) ** 2
    keep_uncorrected = float((w * aa).sum() / w.sum())
    err = (level ** 2 * eps ** 2 + g * noise_sigma ** 2 / n) / (g + eps) ** 2
    residual_corrected = float(np.sqrt((w * aa * err).sum() / w.sum()))
    return pattern, {
        "method": "per-frequency least squares (Wiener) with exact Fourier shifts; "
                  "masked pixels imputed from the model over {} passes".format(passes),
        "regularisation": eps,
        "recoverable_fraction": float((w * g / (g + eps)).sum() / w.sum()),
        "spread_radiance": level,
        "estimated_part_radiance": _robust_sigma(pattern),
        "residual_uncorrected_radiance": level * keep_uncorrected ** 0.5,
        "residual_corrected_radiance": residual_corrected,
    }


def build_composite(source: str, output_path: str, method: str = "robust_mean",
                    clip_sigma: float = DEFAULT_CLIP_SIGMA,
                    pixel_size: Optional[float] = None,
                    dem_path: Optional[str] = None,
                    fill_bad_pixels: bool = True,
                    dem_is_geoid: bool = True,
                    remove_fixed_pattern: bool = True,
                    exclude: Optional[List[str]] = None,
                    progress_callback: ProgressCb = None,
                    is_cancelled: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
    """Composites one Primary acquisition into a single orthorectified image.

    Args:
        source: the acquisition folder, its frames folder or archive, or any
            one of its frames.
        output_path: where to write; a folder named like it is created to hold
            the image, its quality layer and its metadata.
        method: ``"robust_mean"`` (default) or ``"median"``.
        pixel_size: output ground sampling distance in metres; default is the
            native sampling measured from the sensor model.
        dem_path: optional terrain model; without it, the scene reference
            height is used.
        exclude: frame file names to leave out regardless of screening.
    """
    t_start = time.time()

    def emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    def check():
        if is_cancelled and is_cancelled():
            raise RuntimeError("Composite cancelled.")

    if method not in ("robust_mean", "median"):
        raise ValueError("Unknown combination method '{}'.".format(method))
    info = discover(source)
    frames = [f for f in info["frames"] if f["name"] not in set(exclude or [])]
    if len(frames) < 2:
        raise ValueError("At least two frames are needed to form a composite.")
    params = info["params"]
    W, H = _frame_size(frames[0]["path"])
    for f in frames:
        if _frame_size(f["path"]) != (W, H):
            raise ValueError("Frame {} is a different size from the others.".format(f["name"]))

    # ── 1-3. Calibrate, mask, register ──────────────────────────────────────
    emit(2, "Reading {} frames...".format(len(frames)))
    cache = _FrameCache(frames, W, H)
    ref_i = len(frames) // 2
    reference = {"A": np.zeros((2, 2)), "b": np.zeros(2), "peak": 1.0, "residual_px": 0.0,
                 "se_px": 0.0, "model": "reference", "converged": True}

    def register_all(stage, p0, p1):
        registrar_ = Registrar(cache.get(ref_i))
        out = []
        for i in range(len(frames)):
            check()
            out.append(reference if i == ref_i else registrar_.register(cache.get(i)))
            emit(p0 + (p1 - p0) * (i + 1) / len(frames),
                 "{} {} of {}.".format(stage, i + 1, len(frames)))
        return out, registrar_

    regs, registrar = register_all("Registered", 2, 30)

    # ── 4. Screening, on statistics the detector pattern cannot touch ───────
    emit(31, "Screening frames...")
    # Random noise, from consecutive frames in sensor geometry: the pattern
    # cancels in the difference and nothing is resampled.
    pair = []
    for i in range(len(frames) - 1):
        check()
        d = cache.get(i + 1) - cache.get(i)
        pair.append(_robust_sigma(d[::2, ::2]) / math.sqrt(2.0))
    pair = np.asarray(pair)
    frame_noise = np.array([
        float(np.nanmedian(pair[max(0, i - 1):min(len(pair), i + 1)])) for i in range(len(frames))])
    temporal = float(np.nanmedian(pair))

    common = np.ones((H, W), dtype=bool)
    for i in range(len(frames)):
        common &= np.isfinite(cache.get(i))
    sharp, floor = [], []
    for i in range(len(frames)):
        check()
        # Blur is judged in the frame's own geometry, on the pixels every frame
        # shares and with the noise floor removed: the pattern is common to all
        # frames and white, so it neither favours nor penalises any of them.
        sc, fl = sharpness(np.where(common, cache.get(i), np.nan), registrar.win)
        sharp.append(sc); floor.append(fl)
    sharp = np.asarray(sharp)
    scene_med = float(np.nanmedian(sharp))
    testable = scene_med > 0.05 * float(np.nanmedian(floor))
    rel_sharp = sharp / scene_med if testable else np.full(sharp.shape, np.nan)
    accepted, rejected = [], []
    for i, f in enumerate(frames):
        nz_, sh = frame_noise[i], rel_sharp[i]
        if regs[i]["model"] == "translation (coarse)":
            rejected.append((f["name"], "could not be registered to the burst"))
        elif np.isfinite(sh) and sh < MIN_SHARPNESS:
            rejected.append((f["name"], "sharpness {:.2f} of the burst's typical "
                             "(blurred during the exposure)".format(sh)))
        elif np.isfinite(nz_) and nz_ > REJECT_NOISE_FACTOR * temporal:
            rejected.append((f["name"], "noise {:.3g} is {:.1f}x the burst's typical {:.3g}"
                             .format(nz_, nz_ / temporal, temporal)))
        else:
            accepted.append(i)
    if len(accepted) < 2:
        raise ValueError("Fewer than two frames passed screening; nothing reliable to combine.")

    # ── The detector's fixed pattern ────────────────────────────────────────
    shifts = [_centre_shift(regs[i], W, H) for i in accepted]
    drift = float(max(np.ptp([s_[0] for s_ in shifts]), np.ptp([s_[1] for s_ in shifts])))
    pattern_info = {"removed": False, "drift_px": drift}
    pattern = None
    if drift >= MIN_DRIFT_FOR_PATTERN_PX and len(accepted) >= 4:
        emit(33, "Measuring the detector's fixed pattern...")
        pattern, winfo = estimate_fixed_pattern_wiener(
            cache, regs, accepted, W, H, temporal, check=check,
            progress=lambda k, n: emit(33 + 7.0 * k / n,
                                       "Measuring the detector's fixed pattern ({} of {})...".format(k + 1, n)))
        pattern_info.update(winfo)
        pattern_info.update({
            "column_stripes_radiance": _robust_sigma(np.nanmedian(pattern, axis=0)),
            "row_stripes_radiance": _robust_sigma(np.nanmedian(pattern, axis=1)),
        })
        if remove_fixed_pattern:
            cache.pattern = pattern
            pattern_info["removed"] = True
    else:
        pattern_info["reason"] = ("the scene moved only {:.2f} px across the detector, too "
                                  "little to tell the pattern from the scene".format(drift))

    # Spread of each frame about the burst, after any pattern correction:
    # the scale for rejecting transient samples during the combination.
    ys_s = np.arange(0, H, 4); xs_s = np.arange(0, W, 4)
    gy, gx = np.meshgrid(ys_s.astype(float), xs_s.astype(float), indexing="ij")
    aligned_s = []
    for i in accepted:
        ddx, ddy = _displacement(regs[i], gx, gy)
        aligned_s.append(sample(cache.get(i), gx + ddx, gy + ddy, "linear"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med_s = np.nanmedian(np.stack(aligned_s), axis=0)
    n = len(accepted)
    sig_acc = np.array([_robust_sigma(a - med_s) for a in aligned_s]) * math.sqrt(n / max(n - 1.0, 1.0))
    sigmas = np.full(len(frames), np.nan)
    for k, i in enumerate(accepted):
        sigmas[i] = sig_acc[k]
    del aligned_s, med_s

    # Frames from one detector at one integration time carry the same noise,
    # so they are weighted equally: a per-frame estimate would only add the
    # sub-pixel-phase bias of resampled residuals. Measured weights are used
    # only when the burst mixes integration times, where noise truly differs.
    its = {frames[i].get("integration_time_ms") for i in accepted}
    burst_sigma = float(np.nanmedian([sigmas[i] for i in accepted]))
    if len(its) <= 1:
        weights = {i: 1.0 / burst_sigma ** 2 for i in accepted}
        sig_used = {i: burst_sigma for i in accepted}
    else:
        weights = {i: 1.0 / max(sigmas[i], 1e-12) ** 2 for i in accepted}
        sig_used = {i: sigmas[i] for i in accepted}

    # ── 5. Consensus geolocation ────────────────────────────────────────────
    check()
    emit(40, "Locating the scene from all frames' sensor models...")
    models = {}
    for i in accepted:
        ds = gdal.Open(frames[i]["path"])
        models[i] = RPCModel.from_dataset(ds)
        ds = None
    ref_idx = ref_i if ref_i in models else accepted[len(accepted) // 2]
    ref_m = models[ref_idx]
    bounds = (ref_m.long_off - 1.2 * abs(ref_m.long_scale),
              ref_m.lat_off - 1.2 * abs(ref_m.lat_scale),
              ref_m.long_off + 1.2 * abs(ref_m.long_scale),
              ref_m.lat_off + 1.2 * abs(ref_m.lat_scale))
    terrain = _Terrain(ref_m.reference_height, dem_path, bounds, dem_is_geoid)

    # GDAL pixel coordinates on the burst grid: 0 and W are the frame's edges.
    cxs = np.linspace(0.0, float(W), 21)
    cys = np.linspace(0.0, float(H), 17)
    CX, CY = np.meshgrid(cxs, cys)
    lon0, lat0 = ref_m.image_to_ground(np.array([W / 2.0]), np.array([H / 2.0]),
                                       ref_m.reference_height)
    epsg = utm_epsg_for(float(lon0[0]), float(lat0[0]))
    to_utm, to_geo, utm_srs = _transformers(epsg)

    per_frame_E, per_frame_N = [], []
    for i in accepted:
        m = models[i]
        # Burst-grid pixel p is frame i's pixel p + d_i(p).
        ddx, ddy = _displacement(regs[i], CX - 0.5, CY - 0.5)
        fx, fy = CX + ddx, CY + ddy
        h = np.full(CX.shape, terrain.constant)
        for _ in range(3 if terrain.dem is not None else 1):
            lon, lat = m.image_to_ground(fx, fy, h)
            h = terrain.height(lon, lat)
        E, N = _apply(to_utm, lon, lat)
        per_frame_E.append(E); per_frame_N.append(N)
    PE = np.stack(per_frame_E); PN = np.stack(per_frame_N)
    cE = PE.mean(axis=0); cN = PN.mean(axis=0)
    spread = np.sqrt(PE.var(axis=0) + PN.var(axis=0))
    geo_consistency = float(np.median(spread))
    # Where each frame's model alone would have put the scene centre, relative
    # to the consensus -- the pointing noise that averaging removes.
    centre_dev = np.hypot(PE[:, 8, 10] - cE[8, 10], PN[:, 8, 10] - cN[8, 10])

    dx_m = np.hypot(np.diff(cE, axis=1), np.diff(cN, axis=1)) / np.diff(cxs)[None, :]
    dy_m = np.hypot(np.diff(cE, axis=0), np.diff(cN, axis=0)) / np.diff(cys)[:, None]
    native = float(np.median(np.concatenate([dx_m.ravel(), dy_m.ravel()])))
    ps = float(pixel_size) if pixel_size else round(native, 2)
    if ps <= 0:
        raise ValueError("The pixel size must be positive.")

    # Ground -> burst-grid pixel: the reference model, corrected to the
    # consensus by a fitted affine term.
    lon_c, lat_c = _apply(to_geo, cE, cN)
    h_c = terrain.height(lon_c, lat_c)
    bx_, by_ = ref_m.ground_to_image(lon_c, lat_c, h_c)
    rdx, rdy = _displacement(regs[ref_idx], bx_ - 0.5, by_ - 0.5)
    base_x, base_y = bx_ - rdx, by_ - rdy
    G = np.column_stack([base_x.ravel(), base_y.ravel(), np.ones(base_x.size)])
    corr_x, *_ = np.linalg.lstsq(G, (CX - base_x).ravel(), rcond=None)
    corr_y, *_ = np.linalg.lstsq(G, (CY - base_y).ravel(), rcond=None)
    fit_res = np.hypot(G @ corr_x - (CX - base_x).ravel(), G @ corr_y - (CY - base_y).ravel())
    mapping_rms = float(np.sqrt(np.mean(fit_res ** 2)))

    def ground_to_grid(lon, lat):
        """Burst-grid GDAL pixel coordinates of ground points."""
        h = terrain.height(lon, lat)
        fx, fy = ref_m.ground_to_image(lon, lat, h)
        ddx, ddy = _displacement(regs[ref_idx], fx - 0.5, fy - 0.5)
        bx, by = fx - ddx, fy - ddy
        return (bx + corr_x[0] * bx + corr_x[1] * by + corr_x[2],
                by + corr_y[0] * bx + corr_y[1] * by + corr_y[2])

    # ── 6. Stacking directly onto the map grid ──────────────────────────────
    # Every output pixel is traced through the geometry into each frame and
    # sampled there once. Resampling the frames onto a common grid first and
    # then orthorectifying that would interpolate twice, and each pass softens
    # sharp features such as small hot targets.
    edge = np.concatenate([
        np.column_stack([cE[0], cN[0]]), np.column_stack([cE[-1], cN[-1]]),
        np.column_stack([cE[:, 0], cN[:, 0]]), np.column_stack([cE[:, -1], cN[:, -1]])])
    minE = math.floor(edge[:, 0].min() / ps) * ps
    maxE = math.ceil(edge[:, 0].max() / ps) * ps
    minN = math.floor(edge[:, 1].min() / ps) * ps
    maxN = math.ceil(edge[:, 1].max() / ps) * ps
    OW = int(round((maxE - minE) / ps)); OH = int(round((maxN - minN) / ps))
    gt = (minE, ps, 0.0, maxN, 0.0, -ps)
    emit(44, "Stacking onto EPSG:{} at {:.2f} m...".format(epsg, ps))

    ortho = np.full((OH, OW), np.nan, dtype=np.float32)
    q_count = np.full((OH, OW), np.nan, dtype=np.float32)
    q_se = np.full((OH, OW), np.nan, dtype=np.float32)
    inside_all = np.zeros((OH, OW), dtype=bool)
    # Split-half check: the accepted frames are divided alternately into two
    # sets and each is combined on its own. Their difference holds noise only
    # -- alternating the split cancels any slow drift across the burst -- so it
    # measures the composite's noise from the data rather than from the model.
    half_diffs = []
    half_of = {i: k % 2 for k, i in enumerate(accepted)}
    halves = np.asarray([half_of[i] for i in accepted])[:, None, None]
    wv = np.asarray([weights[i] for i in accepted])[:, None, None]
    sv = np.asarray([sig_used[i] for i in accepted])[:, None, None]
    step = 16
    b = BORDER_PX
    for r0 in range(0, OH, BLOCK_ROWS):
        check()
        r1 = min(OH, r0 + BLOCK_ROWS)
        # Geographic coordinates on a coarse lattice, interpolated: the UTM to
        # geographic transform is smooth, so this is exact to well under a
        # millimetre and far faster than transforming every pixel.
        lr = np.arange(r0, r1 + step, step, dtype=float); lr[-1] = min(lr[-1], r1)
        lc = np.arange(0, OW + step, step, dtype=float); lc[-1] = min(lc[-1], OW)
        LC, LR = np.meshgrid(lc, lr)
        glon, glat = _apply(to_geo, minE + (LC + 0.5) * ps, maxN - (LR + 0.5) * ps)
        rr, cc = np.meshgrid(np.arange(r0, r1, dtype=float), np.arange(OW, dtype=float),
                             indexing="ij")
        fi = np.interp(rr.ravel(), lr, np.arange(lr.size)).reshape(rr.shape)
        fj = np.interp(cc.ravel(), lc, np.arange(lc.size)).reshape(cc.shape)
        lon = sample(glon, fj, fi, "linear")
        lat = sample(glat, fj, fi, "linear")
        px, py = ground_to_grid(lon, lat)
        # The footprint: inside the frame, less the trimmed detector edge.
        inside = (px >= b) & (px <= W - b) & (py >= b) & (py <= H - b)
        inside_all[r0:r1] = inside
        gx_, gy_ = px - 0.5, py - 0.5
        samples = []
        for i in accepted:
            ddx, ddy = _displacement(regs[i], gx_, gy_)
            qx, qy = gx_ + ddx, gy_ + ddy
            ok_rows = qy[np.isfinite(qy)]
            if not ok_rows.size:
                samples.append(np.full(qx.shape, np.nan)); continue
            lo = int(max(0, math.floor(ok_rows.min()) - 3))
            hi = int(min(H, math.ceil(ok_rows.max()) + 4))
            if hi <= lo:
                samples.append(np.full(qx.shape, np.nan)); continue
            win = cache.window(i, lo, hi)
            samples.append(sample(win, qx, qy - lo, "cubic"))
        S = np.stack(samples)
        S[:, ~inside] = np.nan
        valid = np.isfinite(S)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            med = np.nanmedian(S, axis=0)
            if method == "median":
                keep = valid
                val = med
            else:
                # The clip scale is the larger of the frames' noise and the
                # actual spread of samples at this pixel. At a sharp target
                # the frames legitimately disagree by more than the noise --
                # each sees it at a different sub-pixel phase -- and clipping
                # on noise alone would discard the most accurate samples.
                mad = 1.4826 * np.nanmedian(np.abs(S - med[None]), axis=0)
                scale = np.maximum(sv, mad[None])
                keep = valid & (np.abs(S - med[None]) <= clip_sigma * scale)
                wk = np.where(keep, wv, 0.0)
                sw = wk.sum(axis=0)
                with np.errstate(invalid="ignore", divide="ignore"):
                    val = np.where(sw > 0, (np.where(keep, S, 0.0) * wk).sum(axis=0) / sw,
                                   np.nan)
        hv = []
        for hk in (0, 1):
            kk = keep & (halves == hk)
            wk2 = np.where(kk, wv, 0.0)
            s2 = wk2.sum(axis=0)
            with np.errstate(invalid="ignore", divide="ignore"):
                hv.append(np.where(s2 > 0, (np.where(kk, S, 0.0) * wk2).sum(axis=0) / s2, np.nan))
        d = (hv[0] - hv[1])[::2, ::2]
        half_diffs.append(d[np.isfinite(d)].astype(np.float32))
        k = keep.sum(axis=0).astype(np.float32)
        sw_all = np.where(keep, wv, 0.0).sum(axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            se = np.where(sw_all > 0, 1.0 / np.sqrt(sw_all), np.nan)
        if method == "median":
            se = se * math.sqrt(math.pi / 2.0)   # efficiency of the median
        ortho[r0:r1] = val
        q_count[r0:r1] = np.where(inside, k, np.nan)
        q_se[r0:r1] = se
        emit(44 + 48.0 * r1 / OH, "Stacked {} of {} rows.".format(r1, OH))

    # ── 7. Bad-pixel correction ─────────────────────────────────────────────
    filled_n = 0
    if fill_bad_pixels:
        emit(93, "Correcting pixels no frame could measure...")
        hole = inside_all & ~np.isfinite(ortho)
        if hole.any():
            fixed, filled = _fill_missing(ortho.astype(np.float64), target=hole)
            ortho[filled] = fixed[filled]
            q_count[filled] = 0
            filled_n = int(filled.sum())

    # ── 9. Write ────────────────────────────────────────────────────────────
    emit(95, "Writing the composite...")
    out_dir = os.path.dirname(os.path.abspath(output_path)) or "."
    stem, ext = os.path.splitext(os.path.basename(output_path))
    folder, out_tif = rad._reserve_output_slot(out_dir, stem, ext or ".tif")
    os.makedirs(folder, exist_ok=True)
    out_q = os.path.join(folder, os.path.splitext(os.path.basename(out_tif))[0] + "_quality.tif")
    wkt = utm_srs.ExportToWkt()
    _write(out_tif, [ortho], gt, wkt,
           ["TOA radiance [W m-2 sr-1 um-1], {}-frame composite".format(len(accepted))])
    _write(out_q, [q_count, q_se], gt, wkt,
           ["frames contributing (0 = bad-pixel corrected)",
            "standard error of radiance [W m-2 sr-1 um-1]"])

    # Noise, as radiance and as temperature at the scene's typical level.
    comp_se = float(np.nanmedian(q_se[np.isfinite(q_se)]))
    response = rad.box_response(params.get("filter") or "night")
    lut = rad.RadianceTemperatureLUT(response)
    typical_L = float(np.nanmedian(ortho[np.isfinite(ortho)]))
    t_mid = float(lut.radiance_to_temperature(np.array([typical_L]))[0])
    dLdT = float(lut.temperature_to_radiance(np.array([t_mid + 0.5]))[0]
                 - lut.temperature_to_radiance(np.array([t_mid - 0.5]))[0])

    # Measured composite noise from the split-half difference. For two sets
    # with weight sums a and b, var(full) = var(diff) * a*b / (a+b)^2.
    wa = sum(weights[i] for i in accepted if half_of[i] == 0)
    wb = sum(weights[i] for i in accepted if half_of[i] == 1)
    diffs = np.concatenate(half_diffs) if half_diffs else np.array([])
    if diffs.size > 100 and wa > 0 and wb > 0:
        sd = _robust_sigma(diffs)
        measured = float(sd * math.sqrt(wa * wb) / (wa + wb))
    else:
        measured = float("nan")
    nedt_measured = measured / dLdT if dLdT > 0 else float("nan")

    # The detector pattern is common to every frame, so neither half of the
    # split can see it: it is accounted for separately. Removed, what remains
    # is the estimate's own noise; left in, it survives stacking except for
    # the smoothing the scene's drift gives it.
    if pattern is not None and pattern_info.get("removed"):
        residual_pattern = pattern_info["residual_corrected_radiance"]
    elif pattern is not None:
        residual_pattern = pattern_info["residual_uncorrected_radiance"]
    else:
        residual_pattern = float("nan")
    total = math.sqrt(measured ** 2 + residual_pattern ** 2) \
        if np.isfinite(residual_pattern) and np.isfinite(measured) else measured
    if pattern is not None:
        pattern_info["nedt_k"] = pattern_info["spread_radiance"] / dLdT
        pattern_info["residual_in_composite_radiance"] = residual_pattern

    # How varied were the frames' sub-pixel positions? This is what decides
    # whether a finer grid could hold real information.
    # Displacement of each frame at the frame centre (for an affine model the
    # constant term alone is the displacement at pixel 0,0, not the frame's).
    centre = [_displacement(regs[i], np.array([W / 2.0]), np.array([H / 2.0]))
              for i in accepted]
    phases_x = np.array([float(c[0][0]) for c in centre])
    phases_y = np.array([float(c[1][0]) for c in centre])
    subpix_spread = float(max(np.ptp(phases_x), np.ptp(phases_y)))
    reg_se = [regs[i].get("se_px") for i in accepted
              if regs[i].get("se_px") is not None and regs[i]["model"] != "reference"]

    ortho_valid = ortho[np.isfinite(ortho)]
    record = {
        "frames_total": len(info["frames"]),
        "frames_used": [frames[i]["name"] for i in accepted],
        "frames_rejected": [{"frame": n, "reason": r} for n, r in rejected]
                           + [{"frame": n, "reason": "excluded by the analyst"}
                              for n in (exclude or []) if n in {f["name"] for f in info["frames"]}],
        "method": method,
        "clip_sigma": clip_sigma if method == "robust_mean" else None,
        "registration": {
            "reference_frame": frames[ref_i]["name"],
            "models": sorted({regs[i]["model"] for i in accepted}),
            "method": "affine Lucas-Kanade least squares with Huber weights on "
                      "images low-passed by {:g} px (suppresses the detector's fixed "
                      "pattern), from a phase-correlation start".format(REGISTRATION_LOWPASS_PX),
            "subpixel_spread_px": subpix_spread,
            "max_shift_px": float(max(np.hypot(phases_x, phases_y))),
            "median_standard_error_px": float(np.median(reg_se)) if reg_se else None,
        },
        "noise": {
            "single_frame_radiance": temporal,
            "single_frame_nedt_k": temporal / dLdT,
            "composite_random_radiance": measured,
            "composite_random_nedt_k": nedt_measured,
            "composite_random_predicted_radiance": comp_se,
            "detector_pattern_radiance": pattern_info.get("spread_radiance"),
            "residual_pattern_radiance": residual_pattern,
            "composite_total_radiance": total,
            "composite_total_nedt_k": total / dLdT,
            "reduction_factor_random": temporal / measured if measured > 0 else None,
            "method": "random noise per frame from consecutive-frame differences in "
                      "sensor geometry (the detector pattern cancels); composite random "
                      "noise measured by the split-half difference of alternate frames; "
                      "detector pattern measured from the burst and reported separately, "
                      "since it is common to all frames and invisible to the split-half",
            "at_temperature_k": t_mid,
        },
        "fixed_pattern": pattern_info,
        "geolocation": {
            "method": "mean of {} frame sensor models".format(len(accepted)),
            "height": terrain.label,
            "frame_consistency_m": geo_consistency,
            "frame_pointing_spread_m": float(np.std(centre_dev)),
            "mapping_fit_rms_px": mapping_rms,
        },
        "per_frame": [{
            "frame": frames[i]["name"],
            "datetime": frames[i].get("datetime"),
            "scale": frames[i]["scale"],
            "offset": frames[i]["offset"],
            "integration_time_ms": frames[i].get("integration_time_ms"),
            "shift_x_px": float(_displacement(regs[i], np.array([W / 2.0]),
                                              np.array([H / 2.0]))[0][0]),
            "shift_y_px": float(_displacement(regs[i], np.array([W / 2.0]),
                                              np.array([H / 2.0]))[1][0]),
            "motion_model": regs[i]["model"],
            "registration_se_px": regs[i].get("se_px"),
            "correlation_peak": float(regs[i]["peak"]),
            "noise_radiance": float(frame_noise[i]) if np.isfinite(frame_noise[i]) else None,
            "sharpness": float(rel_sharp[i]) if np.isfinite(rel_sharp[i]) else None,
            "weight": float(weights[i]) if i in weights else 0.0,
            "used": i in weights,
        } for i in range(len(frames))],
        "bad_pixels_corrected": filled_n,
        "pixel_size_m": ps,
        "native_sampling_m": native,
        "epsg": epsg,
    }
    geo_lon, geo_lat = _apply(to_geo, edge[:, 0], edge[:, 1])
    meta_path = _write_metadata(folder, out_tif, out_q, info, params, record,
                                epsg, ps, (float(geo_lon.min()), float(geo_lat.min()),
                                           float(geo_lon.max()), float(geo_lat.max())),
                                frames, accepted)
    emit(100, "Composite complete.")
    return {
        "status": "SUCCESS",
        "output_path": out_tif,
        "quality_path": out_q,
        "metadata_path": meta_path,
        "frames_used": len(accepted),
        "frames_total": len(info["frames"]),
        "frames_rejected": rejected,
        "noise": record["noise"],
        "fixed_pattern": pattern_info if pattern is not None else None,
        "geolocation": record["geolocation"],
        "registration": record["registration"],
        "pixel_size_m": ps,
        "native_sampling_m": native,
        "epsg": epsg,
        "bad_pixels_corrected": filled_n,
        "valid_pixels": int(ortho_valid.size),
        "min": float(ortho_valid.min()) if ortho_valid.size else None,
        "max": float(ortho_valid.max()) if ortho_valid.size else None,
        "mean": float(ortho_valid.mean()) if ortho_valid.size else None,
        "seconds": time.time() - t_start,
    }


def _write(path: str, bands: List[np.ndarray], gt, wkt: str, descriptions: List[str]):
    drv = gdal.GetDriverByName("GTiff")
    h, w = bands[0].shape
    ds = drv.Create(path, w, h, len(bands), gdal.GDT_Float32,
                    options=["COMPRESS=DEFLATE", "PREDICTOR=3", "TILED=YES",
                             "BLOCKXSIZE=256", "BLOCKYSIZE=256", "BIGTIFF=IF_SAFER"])
    if ds is None:
        raise IOError("Could not create '{}'.".format(path))
    ds.SetGeoTransform(gt)
    ds.SetProjection(wkt)
    for k, (arr, desc) in enumerate(zip(bands, descriptions), start=1):
        b = ds.GetRasterBand(k)
        b.WriteArray(np.asarray(arr, dtype=np.float32))
        if k == 1:
            # GeoTIFF holds a single NoData value for the whole file.
            b.SetNoDataValue(float("nan"))
        b.SetDescription(desc)
        try:
            b.ComputeStatistics(False)
        except Exception:
            pass
    ds.FlushCache()
    ds = None


def _write_metadata(folder, out_tif, out_q, info, params, record, epsg, ps, bbox,
                    frames, accepted) -> str:
    """The composite's sidecar, in the mission's own field names.

    Written so that the Radiometric Conversion panel -- or any tool reading a
    vendor product -- finds the filter, the atmospheric terms and the
    illumination here automatically, exactly as it would for a delivery.
    """
    p = params or {}
    v = p.get("values") or {}
    times = [f.get("datetime") for f in frames if f.get("datetime")]
    props: Dict[str, Any] = {}
    if p.get("platform"):
        props["platform"] = p["platform"]
    if p.get("datetime"):
        props["datetime"] = p["datetime"]
    if p.get("filter"):
        props["satvu:filter"] = p["filter"]
    for key, field in (("tau", "satvu:atmospheric_model_transmission"),
                       ("l_up", "satvu:atmospheric_model_upwelling"),
                       ("l_down_tau", "satvu:atmospheric_model_downwelling")):
        if v.get(key) is not None:
            props[field] = v[key]
    if p.get("sun_elevation") is not None:
        props["view:sun_elevation"] = p["sun_elevation"]
    nadirs = [frames[i]["off_nadir"] for i in accepted if frames[i]["off_nadir"] is not None]
    if nadirs:
        props["view:off_nadir"] = float(np.mean(nadirs))
    props["proj:epsg"] = int(epsg)
    props["gsd"] = float(ps)
    props["satvu:radiometric_calibration"] = True
    props["satvu:geometric_calibration"] = True
    props["tips:target_level"] = "TOA radiance"
    props["tips:source_level"] = "Primary (DN)"
    props["tips:unit"] = "W m-2 sr-1 um-1"
    props["tips:conversion"] = "Multi-frame composite"
    props["tips:source_product"] = info["product_name"]
    props["tips:burst_start"] = times[0] if times else None
    props["tips:burst_end"] = times[-1] if times else None
    props["tips:stacking"] = record
    props["tips:generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    props["tips:generator"] = "TIPS frame_stack"

    stem = os.path.splitext(os.path.basename(out_tif))[0]
    doc = {
        "id": stem,
        "collection": "tips-composite",
        "bbox": list(bbox),
        "properties": props,
        "assets": {
            "data": {"href": os.path.basename(out_tif), "roles": ["data"]},
            "quality": {"href": os.path.basename(out_q), "roles": ["quality"]},
        },
    }
    path = os.path.join(folder, "metadata.json")
    with io.open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, default=_json_default)
    return path


def _json_default(o):
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)
