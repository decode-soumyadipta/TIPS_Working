"""
Mid-wave thermal land surface temperature pipeline.

A standalone, fully offline implementation for HotSat-1 / HotSat-2 imagery. It
reads the product's own STAC metadata, takes emissivity from a local CAMEL
library, and applies the mid-wave radiative physics -- including the reflected
sunlight that a long-wave pipeline is entitled to ignore and a mid-wave one is
not.

Why the mid-wave band needs its own treatment
---------------------------------------------
Between 8 and 12 micrometres, sunlight reflected from the ground is negligible
beside the ground's own thermal emission, so a daytime scene and a night-time
scene can be inverted with the same equation. Near 4 micrometres they cannot:
the solar spectral irradiance is still substantial, and what the sensor
receives in daylight is thermal emission *plus* reflected sunlight. Inverting a
daytime mid-wave scene with the night-time equation attributes that reflected
sunlight to heat and overstates the surface temperature, most severely over
bright, low-emissivity ground.

    Night   L_surf = e B(Ts) + (1 - e) L_down
    Day     L_surf = e B(Ts) + (1 - e) L_down + (1 - e) (E_sun / pi) cos(theta_z) tau

Both the spectral filter and the solar elevation are consulted, and the scene
is treated as daylight only when both say so.

Emissivity
----------
CAMEL (CAM5K30EM) is used because it provides a 4.3 micrometre hinge point --
emissivity measured in the band this instrument observes. Long-wave products
such as ASTER GED describe a different part of the spectrum, where the same
material has a different emissivity; using one in place of the other is a
systematic error of several kelvin, not a rounding difference. When no CAMEL
month is available the pipeline falls back to a vegetation-cover model whose
endpoints are mid-wave values, and says so in the output.

Pathways
--------
A. Surface brightness temperature to land surface temperature.
B. At-sensor radiance to land surface temperature, atmosphere and sunlight removed.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    import rasterio
    from rasterio.crs import CRS
    from rasterio.enums import Resampling
    from rasterio.transform import Affine
    from rasterio.warp import reproject
    HAS_RASTERIO = True
except ImportError:  # pragma: no cover
    rasterio = None
    HAS_RASTERIO = False

logger = logging.getLogger(__name__)


# ── Physical constants (CODATA 2018; the first three are exact) ─────────────
PLANCK_H = 6.62607015e-34            # J s
LIGHT_C = 2.99792458e8               # m / s
BOLTZMANN_K = 1.380649e-23           # J / K

C1 = 2.0 * PLANCK_H * LIGHT_C ** 2               # 1.19104297e-16 W m^2 sr^-1
C2_M_K = PLANCK_H * LIGHT_C / BOLTZMANN_K        # 1.43877688e-2 m K

LAMBDA_UM = 4.35
LAMBDA_M = LAMBDA_UM * 1.0e-6
RHO_K = C2_M_K / LAMBDA_M                        # ~3307.533 K

VALID_T_MIN, VALID_T_MAX = 200.0, 450.0

#: Extraterrestrial solar spectral irradiance at 4.35 um, W m^-2 um^-1.
SOLAR_IRRADIANCE_MWIR = 12.0

#: Mid-wave vegetation-cover endpoints, used only when CAMEL is unavailable.
EMIS_VEG_MWIR, EMIS_SOIL_MWIR = 0.982, 0.925
NDVI_SOIL, NDVI_VEG = 0.05, 0.70
EMIS_MIN, EMIS_MAX = 0.85, 0.99

#: Overviews are only worth adding once an image is large enough that a viewer
#: would otherwise read far more pixels than it can show. Below this, they cost
#: space and gain nothing.
COG_OVERVIEW_MIN_SIZE = 512
COG_OVERVIEW_MIN_LEVEL = 128

#: CAMEL hinge points, micrometres. The mid-wave retrieval uses 4.3.
CAMEL_HINGE_UM = [3.6, 4.3, 5.0, 5.8, 7.6, 8.3, 9.3, 10.8, 12.1, 14.3]
CAMEL_TARGET_UM = 4.3
CAMEL_DEFAULT_LIBRARY = os.environ.get(
    "TIPS_CAMEL", os.path.join("data", "emissivity", "camel"))

_PREFIXES = ("", "satvu:", "gsv:")


class PipelineError(Exception):
    """Raised when a retrieval cannot be performed correctly."""


def _require_rasterio():
    if not HAS_RASTERIO:
        raise PipelineError(
            "rasterio is required by this pipeline. Install it, or use the QGIS "
            "plugin, which applies the same physics through GDAL.")


# ─────────────────────────────────────────────────────────────────────────────
# Physics
# ─────────────────────────────────────────────────────────────────────────────

def planck_radiance(temperature_k, wavelength_um: float = LAMBDA_UM):
    """Spectral radiance of a blackbody, W m^-2 sr^-1 um^-1."""
    t = np.asarray(temperature_k, dtype=np.float64)
    lam_m = float(wavelength_um) * 1.0e-6
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        b = C1 / (lam_m ** 5 * np.expm1(C2_M_K / (lam_m * t))) * 1.0e-6
    return np.where(np.isfinite(b), b, np.nan)


def planck_inverse(radiance, wavelength_um: float = LAMBDA_UM):
    """Temperature from spectral radiance in W m^-2 sr^-1 um^-1."""
    b = np.asarray(radiance, dtype=np.float64)
    lam_m = float(wavelength_um) * 1.0e-6
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        t = (C2_M_K / lam_m) / np.log(C1 / (lam_m ** 5 * (b * 1.0e6)) + 1.0)
    return np.where(np.isfinite(t) & (b > 0), t, np.nan)


def solar_zenith_deg(sun_elevation_deg: float) -> float:
    return 90.0 - float(sun_elevation_deg)


def is_daylight(sun_elevation_deg=None, filter_name=None) -> bool:
    """Daylight only when the filter and the solar elevation agree."""
    if filter_name and str(filter_name).strip().lower().startswith("night"):
        return False
    if sun_elevation_deg is None:
        return False
    return float(sun_elevation_deg) > 0.0


def reflected_solar_radiance(emissivity, sun_elevation_deg: float, tau: float,
                             solar_irradiance: float = SOLAR_IRRADIANCE_MWIR):
    """``(1 - e) * (E_sun / pi) * cos(theta_z) * tau``; zero below the horizon."""
    mu = math.cos(math.radians(solar_zenith_deg(sun_elevation_deg)))
    eps = np.asarray(emissivity, dtype=np.float64)
    if mu <= 0.0:
        return np.zeros_like(eps)
    return (1.0 - eps) * (float(solar_irradiance) / math.pi) * mu * float(tau)


def lst_from_brightness_temperature(brightness_k, emissivity,
                                    wavelength_um: float = LAMBDA_UM):
    """``Ts = Tb / (1 + (lambda Tb / c2) ln e)``, invalid pixels set to NaN."""
    tb = np.asarray(brightness_k, dtype=np.float64)
    eps = np.asarray(emissivity, dtype=np.float64)
    rho = C2_M_K / (float(wavelength_um) * 1.0e-6)
    with np.errstate(invalid="ignore", divide="ignore"):
        valid = (np.isfinite(tb) & np.isfinite(eps)
                 & (tb >= VALID_T_MIN) & (tb <= VALID_T_MAX)
                 & (eps > 0.0) & (eps <= 1.0))
        denom = 1.0 + (tb / rho) * np.log(np.where(eps > 0, eps, np.nan))
        ts = np.where(np.abs(denom) > 1e-12, tb / denom, np.nan)
    return np.where(valid, ts, np.nan)


def lst_from_sensor_radiance(l_sensor, emissivity, tau: float, l_up: float,
                             l_down: float, sun_elevation_deg=None,
                             filter_name=None, wavelength_um: float = LAMBDA_UM,
                             solar_irradiance: float = SOLAR_IRRADIANCE_MWIR):
    """Atmosphere out, sunlight out, then Planck inverted."""
    tau = float(tau)
    if tau <= 0:
        raise PipelineError("Atmospheric transmission must be greater than zero.")
    eps = np.asarray(emissivity, dtype=np.float64)
    l = np.asarray(l_sensor, dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        l_surf = (l - float(l_up)) / tau
        reflected = (1.0 - eps) * float(l_down)
        solar = (reflected_solar_radiance(eps, sun_elevation_deg, tau, solar_irradiance)
                 if is_daylight(sun_elevation_deg, filter_name) else 0.0)
        b_ts = np.where(eps > 0, (l_surf - reflected - solar) / eps, np.nan)
    ts = planck_inverse(b_ts, wavelength_um)
    return np.where((ts >= VALID_T_MIN) & (ts <= VALID_T_MAX), ts, np.nan)


def emissivity_from_ndvi(ndvi, emis_veg: float = EMIS_VEG_MWIR,
                         emis_soil: float = EMIS_SOIL_MWIR,
                         ndvi_soil: float = NDVI_SOIL, ndvi_veg: float = NDVI_VEG):
    """Mid-wave emissivity from vegetation cover: ``e = e_veg Pv + e_soil (1 - Pv)``."""
    nd = np.asarray(ndvi, dtype=np.float64)
    span = float(ndvi_veg) - float(ndvi_soil)
    if abs(span) < 1e-12:
        raise PipelineError("The soil and vegetation NDVI endpoints must differ.")
    pv = np.clip((nd - float(ndvi_soil)) / span, 0.0, 1.0) ** 2
    eps = float(emis_veg) * pv + float(emis_soil) * (1.0 - pv)
    return np.where(np.isfinite(nd), np.clip(eps, EMIS_MIN, EMIS_MAX), np.nan)


# ─────────────────────────────────────────────────────────────────────────────
# Module 1a: metadata
# ─────────────────────────────────────────────────────────────────────────────

class MetadataParser(object):
    """Reads what a retrieval needs out of a product's STAC metadata.

    Handles both delivered shapes -- the brightness-temperature item and the
    primary item -- and reports what is absent instead of substituting a
    default, because a silently defaulted transmission is indistinguishable
    from a measured one in the output.
    """

    def __init__(self, metadata_path: str):
        if not os.path.isfile(metadata_path):
            raise PipelineError("Metadata file not found: {}".format(metadata_path))
        try:
            with open(metadata_path, "r", encoding="utf-8") as fh:
                self.doc = json.load(fh)
        except (ValueError, OSError) as exc:
            raise PipelineError("Could not read {}: {}".format(metadata_path, exc))
        if not isinstance(self.doc, dict):
            raise PipelineError("{} is not a STAC item.".format(os.path.basename(metadata_path)))
        self.path = metadata_path
        self.props = self.doc.get("properties") or {}

    # ── field access ────────────────────────────────────────────────────────

    def get(self, name, default=None):
        for pre in _PREFIXES:
            if pre + name in self.props:
                return self.props[pre + name]
        return default

    @property
    def collection(self):
        return self.doc.get("collection")

    @property
    def identifier(self):
        return self.doc.get("id")

    @property
    def datetime_iso(self):
        return self.get("datetime")

    @property
    def platform(self):
        return self.get("platform")

    @property
    def filter_name(self):
        return self.get("filter")

    @property
    def sun_elevation(self):
        v = self.get("view:sun_elevation")
        return float(v) if isinstance(v, (int, float)) else None

    @property
    def sun_azimuth(self):
        v = self.get("view:sun_azimuth")
        return float(v) if isinstance(v, (int, float)) else None

    @property
    def off_nadir(self):
        v = self.get("view:off_nadir")
        return float(v) if isinstance(v, (int, float)) else None

    @property
    def view_azimuth(self):
        v = self.get("view:azimuth")
        return float(v) if isinstance(v, (int, float)) else None

    @property
    def epsg(self):
        v = self.get("proj:epsg")
        return int(v) if isinstance(v, (int, float)) else None

    @property
    def shape(self):
        v = self.get("proj:shape")
        return (int(v[0]), int(v[1])) if isinstance(v, (list, tuple)) and len(v) >= 2 else None

    @property
    def transform(self):
        """Affine transform from ``proj:transform``, or None.

        STAC stores the first six coefficients of the affine, optionally
        followed by the homogeneous row; only the first six are meaningful.
        """
        v = self.get("proj:transform")
        if not isinstance(v, (list, tuple)) or len(v) < 6:
            return None
        a, b, c, d, e, f = [float(x) for x in v[:6]]
        return Affine(a, b, c, d, e, f) if HAS_RASTERIO else (a, b, c, d, e, f)

    # ── derived ─────────────────────────────────────────────────────────────

    def month(self) -> Optional[int]:
        m = re.match(r"(\d{4})-(\d{2})", str(self.datetime_iso or ""))
        return int(m.group(2)) if m else None

    def year(self) -> Optional[int]:
        m = re.match(r"(\d{4})-(\d{2})", str(self.datetime_iso or ""))
        return int(m.group(1)) if m else None

    def is_daylight(self) -> bool:
        return is_daylight(self.sun_elevation, self.filter_name)

    def atmospheric(self) -> Dict[str, float]:
        """Transmission, upwelling and downwelling. Raises if absent."""
        keys = {"tau": "atmospheric_model_transmission",
                "l_up": "atmospheric_model_upwelling",
                "l_down": "atmospheric_model_downwelling"}
        out = {}
        for key, name in keys.items():
            v = self.get(name)
            if isinstance(v, (int, float)):
                out[key] = float(v)
        missing = [k for k in keys if k not in out]
        if missing:
            raise PipelineError(
                "{} carries no {}. A brightness-temperature item usually has no "
                "atmospheric terms; use the primary item's metadata or supply the "
                "values directly.".format(os.path.basename(self.path), ", ".join(missing)))
        if out["tau"] <= 0:
            raise PipelineError("Atmospheric transmission in the metadata is not positive.")
        return out

    def summary(self) -> Dict[str, Any]:
        return {
            "id": self.identifier, "collection": self.collection,
            "platform": self.platform, "datetime": self.datetime_iso,
            "filter": self.filter_name, "sun_elevation": self.sun_elevation,
            "daylight": self.is_daylight(), "epsg": self.epsg,
            "shape": self.shape, "off_nadir": self.off_nadir,
            "month": self.month(),
        }


# ─────────────────────────────────────────────────────────────────────────────
# Module 1b: CAMEL emissivity
# ─────────────────────────────────────────────────────────────────────────────

class CAMELOfflineManager(object):
    """Mid-wave emissivity from a local CAMEL (CAM5K30EM) library.

    CAMEL is monthly and global, on a 0.05 degree grid, with emissivity given at
    ten hinge wavelengths. The 4.3 micrometre hinge is the one a mid-wave
    instrument needs. Files are read from disk; nothing is fetched.

    Expected layout::

        <library>/
            CAM5K30EM_emis_2023_07_V003.nc
            CAM5K30EM_emis_2023_08_V003.nc
            ...

    Any NetCDF or HDF5 file whose name contains the year and a two-digit month
    is accepted, so a library organised slightly differently still works.
    """

    def __init__(self, library: str = None, target_um: float = CAMEL_TARGET_UM):
        self.library = library or CAMEL_DEFAULT_LIBRARY
        self.target_um = float(target_um)

    # ── discovery ───────────────────────────────────────────────────────────

    def available(self) -> List[str]:
        if not os.path.isdir(self.library):
            return []
        return sorted(f for f in os.listdir(self.library)
                      if f.lower().endswith((".nc", ".nc4", ".h5", ".hdf", ".hdf5", ".tif", ".tiff")))

    def find_month(self, year: int, month: int) -> Optional[str]:
        """The file for a month, preferring the same year then any year.

        CAMEL is a climatology as much as a time series: if the exact year is
        absent, the same month from another year is a far better estimate than
        no emissivity at all, and is reported as a substitution.
        """
        if not os.path.isdir(self.library):
            return None
        mm = "{:02d}".format(int(month))
        exact, same_month = [], []
        for f in self.available():
            if not re.search(r"(?<!\d)" + mm + r"(?!\d)", f):
                continue
            same_month.append(f)
            if str(int(year)) in f:
                exact.append(f)
        pick = sorted(exact)[0] if exact else (sorted(same_month)[0] if same_month else None)
        return os.path.join(self.library, pick) if pick else None

    def hinge_index(self) -> int:
        """Band index of the hinge nearest the target wavelength (1-based)."""
        diffs = [abs(w - self.target_um) for w in CAMEL_HINGE_UM]
        return int(np.argmin(diffs)) + 1

    # ── reading ─────────────────────────────────────────────────────────────

    def _open_emissivity(self, path: str):
        """Returns ``(dataset, band_index)`` for the hinge band."""
        _require_rasterio()
        band = self.hinge_index()
        candidates = [path]
        if path.lower().endswith((".nc", ".nc4", ".h5", ".hdf", ".hdf5")):
            for var in ("emis", "emissivity", "camel_emis"):
                candidates.insert(0, 'NETCDF:"{}":{}'.format(path, var))
                candidates.insert(0, 'HDF5:"{}"://{}'.format(path, var))
        last = None
        for cand in candidates:
            try:
                ds = rasterio.open(cand)
                if ds.count >= band:
                    return ds, band
                if ds.count >= 1:
                    return ds, 1
                ds.close()
            except Exception as exc:
                last = exc
        raise PipelineError(
            "Could not read emissivity from '{}'. Last error: {}".format(
                os.path.basename(path), last))

    def emissivity_for(self, reference_profile: Dict[str, Any], year: int, month: int,
                       resampling=None) -> Dict[str, Any]:
        """Emissivity on the reference grid, with its provenance.

        Returns ``{"array", "source", "file", "substituted", "coverage"}``.
        """
        _require_rasterio()
        resampling = resampling or Resampling.bilinear
        path = self.find_month(year, month)
        if not path:
            raise PipelineError(
                "No CAMEL file for month {:02d} in '{}'. Available: {}.".format(
                    int(month), self.library, ", ".join(self.available()) or "none"))

        substituted = str(int(year)) not in os.path.basename(path)
        ds, band = self._open_emissivity(path)
        try:
            height, width = reference_profile["height"], reference_profile["width"]
            dest = np.full((height, width), np.nan, dtype=np.float32)
            reproject(
                source=rasterio.band(ds, band), destination=dest,
                src_transform=ds.transform, src_crs=ds.crs or CRS.from_epsg(4326),
                src_nodata=ds.nodatavals[band - 1],
                dst_transform=reference_profile["transform"],
                dst_crs=reference_profile["crs"], dst_nodata=np.nan,
                resampling=resampling,
            )
        finally:
            ds.close()

        arr = dest.astype(np.float64)
        # CAMEL ships emissivity as a scaled integer in some distributions.
        finite = arr[np.isfinite(arr)]
        if finite.size and np.nanmedian(finite) > 1.5:
            arr = arr * 0.001
        arr = np.where(np.isfinite(arr) & (arr > 0.5) & (arr <= 1.0), arr, np.nan)

        note = "CAMEL {:.1f} um hinge (band {}) from {}".format(
            CAMEL_HINGE_UM[band - 1] if band <= len(CAMEL_HINGE_UM) else self.target_um,
            band, os.path.basename(path))
        if substituted:
            note += " -- a different year's {:02d} month, used as a climatology".format(int(month))
        return {"array": arr, "source": note, "file": path,
                "substituted": substituted,
                "coverage": float(np.isfinite(arr).mean())}


# ─────────────────────────────────────────────────────────────────────────────
# Modules 2 and 3: the processor
# ─────────────────────────────────────────────────────────────────────────────

class HotSatLSTProcessor(object):
    """Derives land surface temperature from either delivered product.

    Output rasters keep the input's grid, transform and coordinate system, are
    written as tiled, compressed, overview-bearing GeoTIFFs (cloud optimised),
    and carry the retrieval's provenance in their band description and tags.
    """

    def __init__(self, camel_library: str = None, wavelength_um: float = LAMBDA_UM,
                 solar_irradiance: float = SOLAR_IRRADIANCE_MWIR):
        _require_rasterio()
        self.camel = CAMELOfflineManager(camel_library)
        self.wavelength_um = float(wavelength_um)
        self.solar_irradiance = float(solar_irradiance)

    # ── raster helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _read(path: str, band: int = 1):
        if not os.path.isfile(str(path).split("|")[0]):
            raise PipelineError("Raster not found: {}".format(path))
        with rasterio.open(path) as src:
            if band > src.count:
                raise PipelineError("Band {} requested; '{}' has {}.".format(
                    band, os.path.basename(path), src.count))
            arr = src.read(band).astype(np.float64)
            nodata = src.nodatavals[band - 1]
            profile = src.profile.copy()
            if nodata is not None and np.isfinite(nodata):
                arr[arr == nodata] = np.nan
            arr[~np.isfinite(arr)] = np.nan
        return arr, profile

    @staticmethod
    def _write_cog(path: str, array, profile, description: str, tags: Dict[str, Any] = None):
        """Writes a cloud-optimised GeoTIFF: tiled, compressed, with overviews."""
        out = dict(profile)
        out.update(driver="GTiff", dtype="float32", count=1, nodata=np.nan,
                   compress="deflate", predictor=3, tiled=True,
                   blockxsize=512, blockysize=512, BIGTIFF="IF_SAFER")
        folder = os.path.dirname(os.path.abspath(path))
        if folder:
            os.makedirs(folder, exist_ok=True)
        with rasterio.open(path, "w", **out) as dst:
            dst.write(array.astype(np.float32), 1)
            dst.set_band_description(1, description)
            dst.update_tags(**{k: str(v) for k, v in (tags or {}).items()})
            dst.update_tags(1, DESCRIPTION=description)
            # Overviews are what stop a viewer reading every pixel just to draw
            # a thumbnail. A small image does not need them, so they are added
            # only once one is big enough for the saving to be real.
            smallest = min(dst.height, dst.width)
            if smallest >= COG_OVERVIEW_MIN_SIZE:
                factors = [f for f in (2, 4, 8, 16, 32)
                           if smallest // f >= COG_OVERVIEW_MIN_LEVEL]
                if factors:
                    dst.build_overviews(factors, Resampling.average)
                    dst.update_tags(ns="rio_overview", resampling="average")
        return path

    # ── emissivity ──────────────────────────────────────────────────────────

    def emissivity_layer(self, profile, meta: MetadataParser,
                         constant: Optional[float] = None,
                         ndvi_path: Optional[str] = None,
                         emissivity_path: Optional[str] = None) -> Tuple[np.ndarray, str]:
        """Emissivity on the scene grid, and a plain statement of its origin."""
        shape = (profile["height"], profile["width"])

        if emissivity_path:
            with rasterio.open(emissivity_path) as src:
                dest = np.full(shape, np.nan, dtype=np.float32)
                reproject(source=rasterio.band(src, 1), destination=dest,
                          src_transform=src.transform, src_crs=src.crs,
                          src_nodata=src.nodatavals[0],
                          dst_transform=profile["transform"], dst_crs=profile["crs"],
                          dst_nodata=np.nan, resampling=Resampling.bilinear)
            return (np.clip(dest.astype(np.float64), EMIS_MIN, EMIS_MAX),
                    "supplied emissivity raster ({})".format(os.path.basename(emissivity_path)))

        year, month = meta.year(), meta.month()
        if year and month:
            try:
                res = self.camel.emissivity_for(profile, year, month)
                if res["coverage"] > 0.0:
                    return res["array"], res["source"]
                logger.warning("CAMEL covered none of this scene; falling back.")
            except PipelineError as exc:
                logger.info("CAMEL unavailable (%s); falling back.", exc)

        if ndvi_path:
            with rasterio.open(ndvi_path) as src:
                dest = np.full(shape, np.nan, dtype=np.float32)
                reproject(source=rasterio.band(src, 1), destination=dest,
                          src_transform=src.transform, src_crs=src.crs,
                          src_nodata=src.nodatavals[0],
                          dst_transform=profile["transform"], dst_crs=profile["crs"],
                          dst_nodata=np.nan, resampling=Resampling.bilinear)
            return (emissivity_from_ndvi(dest.astype(np.float64)),
                    "vegetation-cover model from {} (mid-wave endpoints {:.3f} and "
                    "{:.3f}; an approximation, not a measurement)".format(
                        os.path.basename(ndvi_path), EMIS_VEG_MWIR, EMIS_SOIL_MWIR))

        if constant is None:
            raise PipelineError(
                "No emissivity available: no CAMEL month, no vegetation index and no "
                "constant. Supply one of them.")
        if not (0.0 < float(constant) <= 1.0):
            raise PipelineError("Emissivity must be greater than 0 and at most 1.")
        return (np.full(shape, float(constant), dtype=np.float64),
                "constant {:.4f}".format(float(constant)))

    # ── pathways ────────────────────────────────────────────────────────────

    def lst_from_sbt(self, sbt_path: str, metadata_path: str, output_path: str,
                     constant_emissivity: Optional[float] = None,
                     ndvi_path: Optional[str] = None,
                     emissivity_path: Optional[str] = None,
                     also_celsius: bool = True) -> Dict[str, Any]:
        """Pathway A: brightness temperature to land surface temperature."""
        meta = MetadataParser(metadata_path)
        tb, profile = self._read(sbt_path)
        eps, source = self.emissivity_layer(profile, meta, constant_emissivity,
                                            ndvi_path, emissivity_path)
        ts = lst_from_brightness_temperature(tb, eps, self.wavelength_um)
        desc = "LST (K) from brightness temperature; emissivity: {}".format(source)
        tags = {"UNITS": "K", "PATHWAY": "SBT", "EMISSIVITY": source,
                "WAVELENGTH_UM": self.wavelength_um,
                "FILTER": meta.filter_name, "SUN_ELEVATION": meta.sun_elevation,
                "DAYLIGHT": meta.is_daylight()}
        self._write_cog(output_path, ts, profile, desc, tags)
        report = self._report(output_path, ts, tb, source, "brightness temperature", meta)
        if also_celsius:
            report["celsius_path"] = self._write_celsius(output_path, ts, profile, desc, tags)
        return report

    def lst_from_prm_radiance(self, radiance_path: str, metadata_path: str,
                              output_path: str,
                              constant_emissivity: Optional[float] = None,
                              ndvi_path: Optional[str] = None,
                              emissivity_path: Optional[str] = None,
                              atmospheric: Optional[Dict[str, float]] = None,
                              also_celsius: bool = True) -> Dict[str, Any]:
        """Pathway B: at-sensor radiance to land surface temperature."""
        meta = MetadataParser(metadata_path)
        params = atmospheric or meta.atmospheric()
        l_sensor, profile = self._read(radiance_path)
        eps, source = self.emissivity_layer(profile, meta, constant_emissivity,
                                            ndvi_path, emissivity_path)

        daylight = meta.is_daylight()
        ts = lst_from_sensor_radiance(
            l_sensor, eps, params["tau"], params["l_up"], params["l_down"],
            sun_elevation_deg=meta.sun_elevation, filter_name=meta.filter_name,
            wavelength_um=self.wavelength_um, solar_irradiance=self.solar_irradiance)

        solar_note = "no solar term (night)"
        if daylight:
            mean_eps = float(np.nanmean(eps)) if np.isfinite(eps).any() else 0.95
            l_sol = float(np.nanmean(reflected_solar_radiance(
                np.array([mean_eps]), meta.sun_elevation, params["tau"],
                self.solar_irradiance)))
            solar_note = ("solar term removed: zenith {:.2f} deg, mean "
                          "{:.5g} W m-2 sr-1 um-1".format(
                              solar_zenith_deg(meta.sun_elevation), l_sol))
        desc = ("LST (K) from at-sensor radiance; tau={:.6g} up={:.6g} down={:.6g}; "
                "{}; emissivity: {}".format(params["tau"], params["l_up"],
                                            params["l_down"], solar_note, source))
        tags = {"UNITS": "K", "PATHWAY": "PRM_RADIANCE", "EMISSIVITY": source,
                "TAU": params["tau"], "L_UP": params["l_up"], "L_DOWN": params["l_down"],
                "WAVELENGTH_UM": self.wavelength_um, "FILTER": meta.filter_name,
                "SUN_ELEVATION": meta.sun_elevation, "DAYLIGHT": daylight,
                "SOLAR_CORRECTION": solar_note}
        self._write_cog(output_path, ts, profile, desc, tags)
        report = self._report(output_path, ts, l_sensor, source, "at-sensor radiance", meta)
        report.update(atmospheric=params, daylight=daylight, solar_correction=solar_note)
        if also_celsius:
            report["celsius_path"] = self._write_celsius(output_path, ts, profile, desc, tags)
        return report

    # ── reporting ───────────────────────────────────────────────────────────

    def _write_celsius(self, kelvin_path, ts, profile, desc, tags):
        path = os.path.splitext(kelvin_path)[0] + "_celsius.tif"
        t = dict(tags)
        t["UNITS"] = "degC"
        return self._write_cog(path, ts - 273.15, profile,
                               desc.replace("LST (K)", "LST (degC)"), t)

    @staticmethod
    def _report(path, ts, source_array, emis_source, pathway, meta: MetadataParser):
        valid = ts[np.isfinite(ts)]
        had = int(np.isfinite(source_array).sum())
        return {
            "status": "SUCCESS",
            "output_path": path,
            "pathway": pathway,
            "emissivity_source": emis_source,
            "metadata": meta.summary(),
            "input_valid_pixels": had,
            "output_valid_pixels": int(valid.size),
            "rejected_pixels": int(had - valid.size),
            "min_k": float(valid.min()) if valid.size else None,
            "max_k": float(valid.max()) if valid.size else None,
            "mean_k": float(valid.mean()) if valid.size else None,
        }


__all__ = [
    "MetadataParser", "CAMELOfflineManager", "HotSatLSTProcessor", "PipelineError",
    "planck_radiance", "planck_inverse", "lst_from_brightness_temperature",
    "lst_from_sensor_radiance", "reflected_solar_radiance", "emissivity_from_ndvi",
    "is_daylight", "solar_zenith_deg",
    "C1", "C2_M_K", "RHO_K", "LAMBDA_UM", "SOLAR_IRRADIANCE_MWIR",
]
