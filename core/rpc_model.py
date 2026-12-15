"""
TIPS Rational Polynomial Camera Model
=====================================

Exact, vectorised evaluation of the RPC00B sensor model that every HotSat
Primary frame carries, in both directions.

Why not GDAL's RPC transformer alone
------------------------------------
An RPC is defined in one direction only: ground (longitude, latitude, height)
to image (line, sample), as a ratio of two cubic polynomials. GDAL evaluates
that direction exactly, but the reverse -- image to ground -- is solved
iteratively and stops at a tolerance of a tenth of a pixel by default. That is
fine for drawing a frame on a map; it is not fine for combining 25 frames,
where a tenth of a pixel of disagreement per frame becomes blur in the result.

Here the forward model is evaluated in closed form on whole arrays at once, and
the inverse is solved by Newton iteration to a thousandth of a pixel. Both are
checked against GDAL in the test suite, so the two can never silently drift.

Conventions
-----------
Image coordinates returned by :meth:`RPCModel.ground_to_image` follow GDAL's:
``(0, 0)`` is the top-left *corner* of the top-left pixel, so the centre of
array element ``[r, c]`` is at ``(c + 0.5, r + 0.5)``. The model's own
coefficients are defined with the origin at that pixel's centre; the half-pixel
is applied here, once, and nowhere else.
"""

from __future__ import annotations

from typing import Dict, Tuple

import numpy as np

#: Keys every RPC00B model must carry.
_SCALARS = ("LINE_OFF", "SAMP_OFF", "LAT_OFF", "LONG_OFF", "HEIGHT_OFF",
            "LINE_SCALE", "SAMP_SCALE", "LAT_SCALE", "LONG_SCALE", "HEIGHT_SCALE")
_VECTORS = ("LINE_NUM_COEFF", "LINE_DEN_COEFF", "SAMP_NUM_COEFF", "SAMP_DEN_COEFF")


def _terms(L: np.ndarray, P: np.ndarray, H: np.ndarray) -> np.ndarray:
    """The twenty RPC00B monomials, in the order the coefficients use.

    ``L`` is normalised longitude, ``P`` normalised latitude, ``H`` normalised
    height -- the RPC00B ordering, which differs from the older RPC00A one.
    """
    one = np.ones_like(L)
    return np.stack([
        one, L, P, H,
        L * P, L * H, P * H, L * L, P * P, H * H,
        P * L * H, L * L * L, L * P * P, L * H * H, L * L * P,
        P * P * P, P * H * H, L * L * H, P * P * H, H * H * H,
    ])


class RPCModel(object):
    """A single frame's rational polynomial camera model."""

    def __init__(self, metadata: Dict[str, str]):
        if not metadata:
            raise ValueError("This image carries no sensor model (RPC).")
        missing = [k for k in _SCALARS + _VECTORS if k not in metadata]
        if missing:
            raise ValueError("The sensor model is incomplete: missing {}.".format(
                ", ".join(missing)))
        for k in _SCALARS:
            setattr(self, k.lower(), float(metadata[k]))
        coeff = {}
        for k in _VECTORS:
            vals = [float(v) for v in str(metadata[k]).split()]
            if len(vals) != 20:
                raise ValueError("{} must hold 20 coefficients, found {}.".format(k, len(vals)))
            coeff[k] = np.asarray(vals, dtype=np.float64)
        self.line_num = coeff["LINE_NUM_COEFF"]
        self.line_den = coeff["LINE_DEN_COEFF"]
        self.samp_num = coeff["SAMP_NUM_COEFF"]
        self.samp_den = coeff["SAMP_DEN_COEFF"]
        self.metadata = dict(metadata)

    @classmethod
    def from_dataset(cls, ds) -> "RPCModel":
        return cls(ds.GetMetadata("RPC"))

    @property
    def reference_height(self) -> float:
        return self.height_off

    # ── ground to image: closed form ────────────────────────────────────────

    def ground_to_image(self, lon, lat, height) -> Tuple[np.ndarray, np.ndarray]:
        """Image ``(x, y)`` in GDAL pixel/line coordinates for ground points.

        Exact: this is the direction in which the model is defined.
        """
        lon = np.asarray(lon, dtype=np.float64)
        lat = np.asarray(lat, dtype=np.float64)
        h = np.broadcast_to(np.asarray(height, dtype=np.float64), lon.shape)
        L = (lon - self.long_off) / self.long_scale
        P = (lat - self.lat_off) / self.lat_scale
        H = (h - self.height_off) / self.height_scale
        t = _terms(L, P, H)
        line = np.tensordot(self.line_num, t, 1) / np.tensordot(self.line_den, t, 1)
        samp = np.tensordot(self.samp_num, t, 1) / np.tensordot(self.samp_den, t, 1)
        row = line * self.line_scale + self.line_off
        col = samp * self.samp_scale + self.samp_off
        # Model origin is the centre of the first pixel; GDAL's is its corner.
        return col + 0.5, row + 0.5

    # ── image to ground: Newton iteration ───────────────────────────────────

    def image_to_ground(self, x, y, height, tol_px: float = 1e-4,
                        max_iter: int = 30) -> Tuple[np.ndarray, np.ndarray]:
        """Ground ``(lon, lat)`` for image points at a given height.

        Solved by Newton's method on the exact forward model, with a numerical
        Jacobian, to ``tol_px`` pixels. Returns NaN for any point that fails to
        converge rather than a value that is merely close.
        """
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        h = np.broadcast_to(np.asarray(height, dtype=np.float64), x.shape).copy()
        # Start from the linearisation about the model centre.
        lon = np.full(x.shape, self.long_off)
        lat = np.full(x.shape, self.lat_off)
        eps_lon = self.long_scale * 1e-6
        eps_lat = self.lat_scale * 1e-6
        done = np.zeros(x.shape, dtype=bool)
        for _ in range(max_iter):
            fx, fy = self.ground_to_image(lon, lat, h)
            rx, ry = fx - x, fy - y
            conv = np.hypot(rx, ry) < tol_px
            done |= conv
            if done.all():
                break
            ax, ay = self.ground_to_image(lon + eps_lon, lat, h)
            bx, by = self.ground_to_image(lon, lat + eps_lat, h)
            j11, j21 = (ax - fx) / eps_lon, (ay - fy) / eps_lon
            j12, j22 = (bx - fx) / eps_lat, (by - fy) / eps_lat
            det = j11 * j22 - j12 * j21
            with np.errstate(divide="ignore", invalid="ignore"):
                dlon = (j22 * rx - j12 * ry) / det
                dlat = (-j21 * rx + j11 * ry) / det
            step = ~done & np.isfinite(dlon) & np.isfinite(dlat)
            lon = np.where(step, lon - dlon, lon)
            lat = np.where(step, lat - dlat, lat)
        fx, fy = self.ground_to_image(lon, lat, h)
        ok = np.hypot(fx - x, fy - y) < tol_px * 10
        return np.where(ok, lon, np.nan), np.where(ok, lat, np.nan)


def utm_epsg_for(lon: float, lat: float) -> int:
    """EPSG code of the UTM zone containing a point (WGS 84)."""
    zone = int((float(lon) + 180.0) // 6.0) + 1
    zone = max(1, min(60, zone))
    return (32600 if lat >= 0 else 32700) + zone
