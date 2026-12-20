"""
TIPS Radiometric Conversion Engine
==================================

Conversions between thermal processing levels, implemented exactly as specified
in the mission's Advanced Processing Guide (document GSV-SUG-001 v0.42.0).

Processing levels
-----------------
=========================  =======================================  ===========
Level                      Quantity                                 Produced by
=========================  =======================================  ===========
Primary (L1B)              Digital numbers                          delivered
L1C-TOA                    Top-of-atmosphere spectral radiance      here
L2A-BOA                    Bottom-of-atmosphere surface radiance    here
L2B-SBT                    Surface brightness temperature (K)       delivered
L2B-LST                    Land surface temperature (K)             here
=========================  =======================================  ===========

Equations (numbered as in the guide)
------------------------------------
**(1)  Radiometric calibration**  ``L_aperture = G_R * DN + O_R``

**(3)  Surface-leaving radiance**
``L_surface = (L_aperture - (1 - e) * L_down_tau - L_up) / (e * tau)``

    ``L_down_tau`` already contains the transmission term, so ``tau`` is *not*
    applied to the downwelling contribution a second time. This is the single
    easiest mistake to make against this guide, and it biases every result.

**(4)  Surface brightness temperature case** (emissivity 1)
``L_surface = (L_aperture - L_up) / tau``

**(5)  Band integration**  ``L = integral( B_lambda * R_lambda ) d lambda``

**(6)  Planck function**
``B_lambda(T) = c1 / (lambda^5 * (exp(c2 / (lambda * T)) - 1))``

**(7)  Surface radiance back to top of atmosphere**
``L_aperture = L_surface * tau + L_up``

**(8)  Emissivity correction from a brightness-temperature product**
``L_LST = L_surface / e - (1 - e) * L_down_tau / (e * tau)``

Radiance and temperature
------------------------
The detector measures band-integrated radiance, so the Planck function alone
does not convert between radiance and temperature: it must be integrated across
the instrument's spectral response first. Equation (6) also has no closed-form
inverse, so the guide recommends a look-up table. Both are done here: a table of
band-integrated radiance against temperature is built once and interpolated in
either direction.

The exact spectral response functions are supplied by the mission on request. In
their absence the guide's stated passbands are used as a uniform response, and
every result records which response was used, so a number produced with the
approximation is never mistaken for one produced with the real curve.
"""

from __future__ import annotations

import csv
import json
import math
import os
import time
from typing import Any, Dict, Optional, Tuple

import numpy as np

try:
    from . import raster_io as rio
except (ImportError, ValueError):
    from core import raster_io as rio


# ─────────────────────────────────────────────────────────────────────────────
# Physical constants (CODATA 2018; the first three are exact by definition)
# ─────────────────────────────────────────────────────────────────────────────

PLANCK_H = 6.62607015e-34        # J s
LIGHT_C = 2.99792458e8           # m / s
BOLTZMANN_K = 1.380649e-23       # J / K

#: First radiation constant c1 = 2 h c^2, in W m^2 sr^-1.
C1 = 2.0 * PLANCK_H * LIGHT_C ** 2
#: Second radiation constant c2 = h c / k_B, expressed in micrometre kelvin.
C2_UM_K = PLANCK_H * LIGHT_C / BOLTZMANN_K * 1.0e6

#: Passbands given in the guide, in micrometres.
FILTER_BANDS = {
    "night": (3.7, 5.0),
    "day": (4.2, 5.0),
}

#: Effective central wavelength of the mid-wave band, in micrometres. Used by
#: the single-wavelength retrieval; the band-integrated route uses the whole
#: response curve instead and does not need it.
CENTRAL_WAVELENGTH_UM = 4.35

#: rho = c2 / lambda, the scale temperature of the single-wavelength inversion.
RHO_K = C2_UM_K / CENTRAL_WAVELENGTH_UM

#: Brightness temperatures outside this range are not physical for a surface
#: scene and are rejected rather than propagated into a result.
VALID_T_MIN = 200.0
VALID_T_MAX = 450.0

#: Extraterrestrial solar spectral irradiance at the mid-wave central
#: wavelength, W m^-2 um^-1. Used only for the daytime reflected-solar term.
SOLAR_IRRADIANCE_MWIR = 12.0

#: Mid-wave endpoints for the vegetation-cover fallback. These differ from the
#: long-wave values usually quoted, because emissivity is not the same in the
#: two regions.
EMIS_VEG_MWIR = 0.982
EMIS_SOIL_MWIR = 0.925

#: Defaults for the vegetation-cover emissivity approximation.
NDVI_SOIL = 0.05
NDVI_VEG = 0.70
EMIS_VEG = 0.985
EMIS_SOIL = 0.940
EMIS_DELTA = 0.005
EMIS_MIN = 0.85
EMIS_MAX = 0.99

#: Temperature range the look-up table spans, in kelvin. Wide enough for cold
#: night scenes at one end and active fires at the other.
LUT_T_MIN = 150.0
LUT_T_MAX = 1500.0
LUT_STEPS = 4096


# ─────────────────────────────────────────────────────────────────────────────
# Planck function and spectral response
# ─────────────────────────────────────────────────────────────────────────────

def planck_spectral_radiance(wavelength_um, temperature_k):
    """Equation (6): spectral radiance of a blackbody.

    Args:
        wavelength_um: Wavelength(s) in micrometres.
        temperature_k: Temperature(s) in kelvin.

    Returns:
        Spectral radiance in W m^-2 sr^-1 um^-1, broadcast over the inputs.
    """
    lam = np.asarray(wavelength_um, dtype=np.float64)
    t = np.asarray(temperature_k, dtype=np.float64)
    lam_m = lam * 1.0e-6
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        x = C2_UM_K / (lam * t)
        # expm1 keeps precision where the exponent is small (long wavelengths,
        # hot scenes); the naive exp(x) - 1 loses most of its digits there.
        radiance_per_m = C1 / (lam_m ** 5 * np.expm1(x))
    # W m^-2 sr^-1 m^-1 -> W m^-2 sr^-1 um^-1
    out = radiance_per_m * 1.0e-6
    return np.where(np.isfinite(out), out, 0.0)


class SpectralResponse(object):
    """A normalised spectral response function.

    ``weights`` integrate to one over ``wavelengths_um``, so the band-integrated
    radiance of equation (5) is a weighted mean and carries the same units as
    the monochromatic radiance -- the units the gain and offset are given in.
    """

    __slots__ = ("wavelengths_um", "response", "label", "source", "band")

    def __init__(self, wavelengths_um, response, label, source, band=None):
        lam = np.asarray(wavelengths_um, dtype=np.float64)
        resp = np.asarray(response, dtype=np.float64)
        order = np.argsort(lam)
        self.wavelengths_um = lam[order]
        resp = np.clip(resp[order], 0.0, None)
        area = np.trapz(resp, self.wavelengths_um)
        if area <= 0:
            raise ValueError("The spectral response function integrates to zero.")
        self.response = resp / area
        self.label = label
        self.source = source
        self.band = band or (float(self.wavelengths_um[0]), float(self.wavelengths_um[-1]))

    def describe(self):
        return "{} ({:.2f} to {:.2f} um, {})".format(
            self.label, self.band[0], self.band[1], self.source)


def box_response(filter_name: str, samples: int = 512) -> SpectralResponse:
    """Uniform response across the guide's stated passband for a filter."""
    key = (filter_name or "night").strip().lower()
    if key not in FILTER_BANDS:
        raise ValueError(
            "Unknown filter '{}'. Expected one of: {}.".format(
                filter_name, ", ".join(sorted(FILTER_BANDS))))
    lo, hi = FILTER_BANDS[key]
    lam = np.linspace(lo, hi, int(samples))
    return SpectralResponse(lam, np.ones_like(lam), "{} filter".format(key),
                            "guide passband, uniform response", (lo, hi))


def load_response_csv(path: str) -> SpectralResponse:
    """Reads a two-column spectral response file: wavelength (um), response.

    Accepts a header row and either comma or whitespace separation. Wavelengths
    given in nanometres (any value above 100) are converted.
    """
    lam, resp = [], []
    with open(path, "r") as fh:
        for row in csv.reader(fh):
            if not row:
                continue
            cells = row if len(row) >= 2 else str(row[0]).split()
            if len(cells) < 2:
                continue
            try:
                a, b = float(cells[0]), float(cells[1])
            except ValueError:
                continue          # header or comment
            lam.append(a)
            resp.append(b)
    if len(lam) < 2:
        raise ValueError(
            "'{}' does not contain two columns of numbers (wavelength, response).".format(
                os.path.basename(path)))
    lam = np.asarray(lam, dtype=np.float64)
    if np.nanmedian(lam) > 100.0:      # given in nanometres
        lam = lam / 1000.0
    return SpectralResponse(lam, resp, "custom response",
                            os.path.basename(path))


# ─────────────────────────────────────────────────────────────────────────────
# Radiance / temperature look-up table
# ─────────────────────────────────────────────────────────────────────────────

class RadianceTemperatureLUT(object):
    """Band-integrated radiance against temperature, invertible both ways.

    Equation (6) cannot be inverted analytically, and the detector sees
    band-integrated rather than monochromatic radiance, so the guide recommends
    tabulating the relationship. Radiance rises strictly with temperature, so
    the table is monotonic and interpolation is exact in both directions.
    """

    def __init__(self, response: SpectralResponse,
                 t_min: float = LUT_T_MIN, t_max: float = LUT_T_MAX,
                 steps: int = LUT_STEPS):
        self.response = response
        self.temperatures = np.linspace(float(t_min), float(t_max), int(steps))
        lam = response.wavelengths_um[None, :]
        t = self.temperatures[:, None]
        b = planck_spectral_radiance(lam, t)
        # Equation (5), with a response normalised to unit area.
        self.radiances = np.trapz(b * response.response[None, :],
                                  response.wavelengths_um, axis=1)
        if not np.all(np.diff(self.radiances) > 0):
            raise ValueError("The radiance table is not monotonic; check the response function.")

    def temperature_to_radiance(self, temperature_k):
        t = np.asarray(temperature_k, dtype=np.float64)
        out = np.interp(t, self.temperatures, self.radiances,
                        left=np.nan, right=np.nan)
        return np.where(np.isfinite(t), out, np.nan)

    def radiance_to_temperature(self, radiance):
        l = np.asarray(radiance, dtype=np.float64)
        out = np.interp(l, self.radiances, self.temperatures,
                        left=np.nan, right=np.nan)
        return np.where(np.isfinite(l), out, np.nan)

    def range_kelvin(self):
        return float(self.temperatures[0]), float(self.temperatures[-1])

    def range_radiance(self):
        return float(self.radiances[0]), float(self.radiances[-1])


# ─────────────────────────────────────────────────────────────────────────────
# The equations
# ─────────────────────────────────────────────────────────────────────────────

def dn_to_toa_radiance(dn, gain: float, offset: float):
    """Equation (1): digital numbers to at-aperture spectral radiance."""
    return np.asarray(dn, dtype=np.float64) * float(gain) + float(offset)


def toa_radiance_to_dn(radiance, gain: float, offset: float):
    """Inverse of equation (1)."""
    if gain == 0:
        raise ValueError("The radiometric gain is zero, so equation (1) cannot be inverted.")
    return (np.asarray(radiance, dtype=np.float64) - float(offset)) / float(gain)


def toa_to_surface_radiance(l_aperture, tau: float, l_up: float,
                            l_down_tau: float = 0.0, emissivity=1.0):
    """Equation (3), reducing to equation (4) when emissivity is 1.

    ``l_down_tau`` is the band-integrated downwelling radiance *already
    multiplied by transmission*, exactly as the metadata supplies it, so it is
    not scaled by ``tau`` again here.
    """
    tau = float(tau)
    if tau <= 0:
        raise ValueError("Atmospheric transmission must be greater than zero.")
    eps = np.asarray(emissivity, dtype=np.float64)
    if np.any(eps <= 0):
        raise ValueError("Emissivity must be greater than zero.")
    l_ap = np.asarray(l_aperture, dtype=np.float64)
    return (l_ap - (1.0 - eps) * float(l_down_tau) - float(l_up)) / (eps * tau)


def surface_to_toa_radiance(l_surface, tau: float, l_up: float):
    """Equation (7): surface-leaving radiance back to top of atmosphere."""
    return np.asarray(l_surface, dtype=np.float64) * float(tau) + float(l_up)


def emissivity_correct(l_surface, emissivity, l_down_tau: float, tau: float):
    """Equation (8): removes the reflected-downwelling term for a known emissivity.

    Takes the surface radiance implied by a brightness-temperature product
    (which assumes emissivity 1) and returns the thermally emitted radiance of a
    surface whose emissivity is known.
    """
    tau = float(tau)
    if tau <= 0:
        raise ValueError("Atmospheric transmission must be greater than zero.")
    eps = np.asarray(emissivity, dtype=np.float64)
    if np.any(eps <= 0):
        raise ValueError("Emissivity must be greater than zero.")
    l_s = np.asarray(l_surface, dtype=np.float64)
    return l_s / eps - (1.0 - eps) * float(l_down_tau) / (eps * tau)



# ─────────────────────────────────────────────────────────────────────────────
# Land surface temperature
# ─────────────────────────────────────────────────────────────────────────────

def emissivity_from_ndvi(ndvi, ndvi_soil: float = NDVI_SOIL, ndvi_veg: float = NDVI_VEG,
                         emis_veg: float = EMIS_VEG, emis_soil: float = EMIS_SOIL,
                         d_emis: float = EMIS_DELTA):
    """Emissivity from vegetation cover, the NBEM approximation.

    ``Pv = ((NDVI - NDVI_soil) / (NDVI_veg - NDVI_soil))^2`` and
    ``e = e_veg * Pv + e_soil * (1 - Pv) + d_e``, clamped to a physical range.

    This is a stand-in for a measured emissivity product, not a substitute for
    one. It is derived from a vegetation index in the visible and near infrared,
    while the retrieval needs emissivity in the mid-wave infrared, where values
    for the same material differ. Use it to get a first answer; use a measured
    mid-wave emissivity raster for a defensible one.
    """
    nd = np.asarray(ndvi, dtype=np.float64)
    span = float(ndvi_veg) - float(ndvi_soil)
    if abs(span) < 1e-12:
        raise ValueError("The soil and vegetation NDVI endpoints must differ.")
    pv = np.clip((nd - float(ndvi_soil)) / span, 0.0, 1.0) ** 2
    eps = float(emis_veg) * pv + float(emis_soil) * (1.0 - pv) + float(d_emis)
    eps = np.clip(eps, EMIS_MIN, EMIS_MAX)
    return np.where(np.isfinite(nd), eps, np.nan)


def lst_from_brightness_temperature(brightness_k, emissivity, rho_k: float = RHO_K):
    """Land surface temperature from brightness temperature and emissivity.

    ``Ts = Tb / (1 + (Tb / rho) * ln(e))`` with ``rho = c2 / lambda``.

    A single-wavelength inversion. It is exact only for a monochromatic
    measurement, so it is an approximation for a real passband -- but it is
    closed-form, needs no atmospheric terms, and is the form most widely quoted,
    which makes results directly comparable with other studies. The
    band-integrated route in :func:`convert_array` is the more accurate one.
    """
    tb = np.asarray(brightness_k, dtype=np.float64)
    eps = np.asarray(emissivity, dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        valid = (np.isfinite(tb) & np.isfinite(eps)
                 & (tb >= VALID_T_MIN) & (tb <= VALID_T_MAX)
                 & (eps > 0.0) & (eps <= 1.0))
        denom = 1.0 + (tb / float(rho_k)) * np.log(np.where(eps > 0, eps, np.nan))
        ts = np.where(np.abs(denom) > 1e-12, tb / denom, np.nan)
    return np.where(valid, ts, np.nan)


def planck_inverse_single_wavelength(radiance, wavelength_um: float = CENTRAL_WAVELENGTH_UM):
    """Temperature from spectral radiance at one wavelength.

    ``T = c2 / (lambda * ln(c1 / (lambda^5 * B) + 1))`` with ``B`` in
    W m^-2 sr^-1 um^-1, the units the products use.
    """
    b = np.asarray(radiance, dtype=np.float64)
    lam_m = float(wavelength_um) * 1.0e-6
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        # C1 / (lambda^5 * B) with B converted back to per-metre.
        ratio = C1 / (lam_m ** 5 * (b * 1.0e6)) + 1.0
        t = C2_UM_K / (float(wavelength_um) * np.log(ratio))
    return np.where(np.isfinite(t) & (b > 0), t, np.nan)



def solar_zenith_deg(sun_elevation_deg: float) -> float:
    """Solar zenith angle from solar elevation."""
    return 90.0 - float(sun_elevation_deg)


def is_daylight(sun_elevation_deg=None, filter_name=None) -> bool:
    """Whether reflected sunlight has to be accounted for.

    Both signals must agree that it is day. The night filter is only used at
    night, and a negative solar elevation means the sun is below the horizon;
    either one being night-like is taken as night, because adding a solar term
    that should not be there removes real signal.
    """
    if filter_name and str(filter_name).strip().lower().startswith("night"):
        return False
    if sun_elevation_deg is None:
        return False
    return float(sun_elevation_deg) > 0.0


def reflected_solar_radiance(emissivity, sun_elevation_deg: float, tau: float,
                             solar_irradiance: float = SOLAR_IRRADIANCE_MWIR):
    """Sunlight reflected by the surface into the sensor, in the mid-wave band.

    ``L = (1 - e) * (E_sun / pi) * cos(theta_z) * tau``

    Reflectance is taken as ``1 - e`` by Kirchhoff's law for an opaque surface,
    and the surface is assumed Lambertian, which is where the ``1 / pi`` comes
    from.

    This term does not exist in the long-wave infrared, where solar emission is
    negligible. Near 4 micrometres it is not: ignoring it in a daytime scene
    inflates the retrieved temperature, badly over bright, low-emissivity
    ground. Returns zeros when the sun is below the horizon.
    """
    theta_z = math.radians(solar_zenith_deg(sun_elevation_deg))
    mu = math.cos(theta_z)
    if mu <= 0.0:
        return np.zeros_like(np.asarray(emissivity, dtype=np.float64))
    eps = np.asarray(emissivity, dtype=np.float64)
    return (1.0 - eps) * (float(solar_irradiance) / math.pi) * mu * float(tau)


def surface_radiance_to_emitted(l_surface, emissivity, l_down: float,
                                sun_elevation_deg=None, filter_name=None,
                                tau: float = 1.0,
                                solar_irradiance: float = SOLAR_IRRADIANCE_MWIR):
    """Thermally emitted radiance B(Ts), with the reflected terms removed.

    Night::  B = (L_surf - (1 - e) L_down) / e
    Day::    B = (L_surf - (1 - e) L_down - L_solar) / e
    """
    eps = np.asarray(emissivity, dtype=np.float64)
    l_s = np.asarray(l_surface, dtype=np.float64)
    reflected = (1.0 - eps) * float(l_down)
    solar = 0.0
    if is_daylight(sun_elevation_deg, filter_name):
        solar = reflected_solar_radiance(eps, sun_elevation_deg, tau, solar_irradiance)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(eps > 0, (l_s - reflected - solar) / eps, np.nan)


def lst_from_sensor_radiance(l_sensor, emissivity, tau: float, l_up: float,
                             l_down: float, wavelength_um: float = CENTRAL_WAVELENGTH_UM,
                             sun_elevation_deg=None, filter_name=None,
                             solar_irradiance: float = SOLAR_IRRADIANCE_MWIR):
    """Land surface temperature from at-sensor radiance, by inverting the
    radiative transfer equation and then the Planck function.

    ``L_surf = (L_sensor - L_up) / tau``
    ``B(Ts)  = (L_surf - (1 - e) * L_down) / e``
    then Planck inversion at ``wavelength_um``.
    """
    tau = float(tau)
    if tau <= 0:
        raise ValueError("Atmospheric transmission must be greater than zero.")
    eps = np.asarray(emissivity, dtype=np.float64)
    if np.all(~np.isfinite(eps)):
        raise ValueError("The emissivity is not usable: every value is missing.")
    l = np.asarray(l_sensor, dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        l_surf = (l - float(l_up)) / tau
    b_ts = surface_radiance_to_emitted(l_surf, eps, l_down, sun_elevation_deg,
                                       filter_name, tau, solar_irradiance)
    ts = planck_inverse_single_wavelength(b_ts, wavelength_um)
    return np.where((ts >= VALID_T_MIN) & (ts <= VALID_T_MAX), ts, np.nan)


# ─────────────────────────────────────────────────────────────────────────────
# Conversion pathways
# ─────────────────────────────────────────────────────────────────────────────

#: ``key -> (label, source level, target level, required parameters)``.
PATHWAYS = {
    "dn_to_toa": ("Digital numbers to top-of-atmosphere radiance (L1C)",
                  "Primary (DN)", "TOA radiance", ("gain", "offset")),
    "dn_to_boa": ("Digital numbers to bottom-of-atmosphere radiance (L2A)",
                  "Primary (DN)", "BOA radiance", ("gain", "offset", "tau", "l_up")),
    "dn_to_sbt": ("Digital numbers to surface brightness temperature (K)",
                  "Primary (DN)", "Brightness temperature", ("gain", "offset", "tau", "l_up")),
    "dn_to_lst": ("Digital numbers to land surface temperature (L2B)",
                  "Primary (DN)", "LST", ("gain", "offset", "tau", "l_up", "l_down_tau", "emissivity")),
    "sbt_to_boa": ("Brightness temperature to bottom-of-atmosphere radiance (L2A)",
                   "Brightness temperature (K)", "BOA radiance", ()),
    "sbt_to_toa": ("Brightness temperature to top-of-atmosphere radiance (L1C)",
                   "Brightness temperature (K)", "TOA radiance", ("tau", "l_up")),
    "sbt_to_lst": ("Brightness temperature to land surface temperature (L2B)",
                   "Brightness temperature (K)", "LST", ("tau", "l_down_tau", "emissivity")),
    "sbt_to_lst_mwir": ("Brightness temperature to land surface temperature (mid-wave)",
                        "Brightness temperature (K)", "LST", ("emissivity",)),
    "dn_to_lst_mwir": ("Digital numbers to land surface temperature (mid-wave)",
                       "Primary (DN)", "LST",
                       ("gain", "offset", "tau", "l_up", "l_down_tau", "emissivity")),
    "toa_to_boa": ("TOA radiance to bottom-of-atmosphere radiance (L2A)",
                   "TOA radiance (L1C)", "BOA radiance", ("tau", "l_up")),
    "toa_to_sbt": ("TOA radiance to surface brightness temperature (K)",
                   "TOA radiance (L1C)", "Brightness temperature", ("tau", "l_up")),
    "toa_to_lst": ("TOA radiance to land surface temperature (L2B)",
                   "TOA radiance (L1C)", "LST", ("tau", "l_up", "l_down_tau", "emissivity")),
    "toa_to_lst_mwir": ("TOA radiance to land surface temperature (mid-wave)",
                        "TOA radiance (L1C)", "LST",
                        ("tau", "l_up", "l_down_tau", "emissivity")),
    "radiance_to_bt": ("Radiance to brightness temperature (K)",
                       "Radiance", "Brightness temperature", ()),
    "bt_to_radiance": ("Brightness temperature to radiance",
                       "Brightness temperature (K)", "Radiance", ()),
}

#: Units of each produced quantity, for the band description and the report.
TARGET_UNITS = {
    "TOA radiance": "W m-2 sr-1 um-1",
    "BOA radiance": "W m-2 sr-1 um-1",
    "Radiance": "W m-2 sr-1 um-1",
    "Brightness temperature": "K",
    "LST": "K",
}


def required_parameters(pathway: str) -> Tuple[str, ...]:
    if pathway not in PATHWAYS:
        raise ValueError("Unknown conversion '{}'.".format(pathway))
    return PATHWAYS[pathway][3]


def convert_array(values, pathway: str, lut: RadianceTemperatureLUT,
                  gain: float = None, offset: float = None, tau: float = None,
                  l_up: float = None, l_down_tau: float = None,
                  emissivity=None, sun_elevation_deg=None, filter_name=None):
    """Applies one conversion pathway to an array of pixel values."""
    v = np.asarray(values, dtype=np.float64)

    # Mid-wave retrievals: single-wavelength inversion, with the reflected
    # sunlight removed when the scene was acquired in daylight.
    if pathway == "sbt_to_lst_mwir":
        return lst_from_brightness_temperature(v, emissivity)
    if pathway == "dn_to_lst_mwir":
        l_ap = dn_to_toa_radiance(v, gain, offset)
        return lst_from_sensor_radiance(
            l_ap, emissivity, tau, l_up, l_down_tau,
            sun_elevation_deg=sun_elevation_deg, filter_name=filter_name)

    # A TOA radiance product -- such as a multi-frame composite, which is
    # calibrated frame by frame before combining -- enters the same chain as
    # digital numbers do, one step later.
    if pathway == "toa_to_lst_mwir":
        return lst_from_sensor_radiance(
            v, emissivity, tau, l_up, l_down_tau,
            sun_elevation_deg=sun_elevation_deg, filter_name=filter_name)
    if pathway.startswith("toa_"):
        l_surface = toa_to_surface_radiance(v, tau, l_up, 0.0, 1.0)
        if pathway == "toa_to_boa":
            return l_surface
        if pathway == "toa_to_sbt":
            return lut.radiance_to_temperature(l_surface)
        if pathway == "toa_to_lst":
            l_lst = emissivity_correct(l_surface, emissivity, l_down_tau, tau)
            return lut.radiance_to_temperature(l_lst)

    if pathway == "radiance_to_bt":
        return lut.radiance_to_temperature(v)
    if pathway == "bt_to_radiance":
        return lut.temperature_to_radiance(v)

    if pathway.startswith("dn_"):
        l_ap = dn_to_toa_radiance(v, gain, offset)
        if pathway == "dn_to_toa":
            return l_ap
        # Emissivity 1 here: the brightness-temperature definition.
        l_surface = toa_to_surface_radiance(l_ap, tau, l_up, 0.0, 1.0)
        if pathway == "dn_to_boa":
            return l_surface
        if pathway == "dn_to_sbt":
            return lut.radiance_to_temperature(l_surface)
        if pathway == "dn_to_lst":
            l_lst = emissivity_correct(l_surface, emissivity, l_down_tau, tau)
            return lut.radiance_to_temperature(l_lst)

    if pathway.startswith("sbt_"):
        l_surface = lut.temperature_to_radiance(v)
        if pathway == "sbt_to_boa":
            return l_surface
        if pathway == "sbt_to_toa":
            return surface_to_toa_radiance(l_surface, tau, l_up)
        if pathway == "sbt_to_lst":
            l_lst = emissivity_correct(l_surface, emissivity, l_down_tau, tau)
            return lut.radiance_to_temperature(l_lst)

    raise ValueError("Unknown conversion '{}'.".format(pathway))


def _response_filter_name(response: SpectralResponse) -> Optional[str]:
    """The night/day filter key a response was built from, if it was one of
    the guide's standard passbands rather than a loaded custom curve."""
    label = str(getattr(response, "label", "") or "").strip().lower()
    for key in FILTER_BANDS:
        if label == "{} filter".format(key):
            return key
    return None


def _epsg_of_wkt(wkt: Optional[str]) -> Optional[int]:
    """EPSG code of a projection, or None when it has none or is not registered."""
    if not wkt or rio.osr is None:
        return None
    try:
        srs = rio.osr.SpatialReference()
        srs.ImportFromWkt(wkt)
        code = srs.GetAuthorityCode(None)
        return int(code) if code else None
    except Exception:
        return None


def _reserve_output_slot(out_dir: str, stem: str, ext: str) -> Tuple[str, str]:
    """A ``<out_dir>/<name>/<name><ext>`` folder-and-file pair for one output.

    Every conversion is written into its own folder together with the
    metadata sidecar that describes it, so the two travel as a unit and a
    later conversion of this output can find its own parameters automatically.
    When a name is taken and locked (open in QGIS), the folder and the file
    increment together, so the folder a sidecar sits in is never named
    differently from the product it describes.
    """
    idx = 0
    while True:
        name = stem if idx == 0 else "{}_{}".format(stem, idx)
        folder = os.path.join(out_dir, name)
        candidate = os.path.join(folder, name + ext)
        if not os.path.exists(candidate) or not rio.is_file_locked(candidate):
            return folder, candidate
        idx += 1
        if idx > 9999:
            name = "{}_{}".format(stem, int(time.time()))
            folder = os.path.join(out_dir, name)
            return folder, os.path.join(folder, name + ext)


def _write_output_metadata(folder: str, output_path: str, input_path: str,
                           pathway: str, label: str, src_level: str, dst_level: str,
                           unit: str, response: SpectralResponse, eps_note: str,
                           geo: Dict[str, Any], ri_out: "rio.RasterInfo",
                           gain, offset, tau, l_up, l_down_tau,
                           sun_elevation_deg, filter_used: Optional[str],
                           source_params: Optional[Dict[str, Any]]) -> str:
    """Writes a metadata.json beside the output, in the mission's own field
    names, so a later conversion of this file reads its parameters
    automatically instead of asking for them again.

    This is what lets a chain of conversions -- digital numbers to brightness
    temperature, then that output to radiance -- carry the filter and the
    atmospheric terms forward without the analyst re-entering them, exactly as
    if the output were a vendor-delivered product.
    """
    sp = source_params or {}
    props: Dict[str, Any] = {}
    if sp.get("platform"):
        props["platform"] = sp["platform"]
    if sp.get("datetime"):
        props["datetime"] = sp["datetime"]
    if filter_used:
        props["satvu:filter"] = filter_used
    if tau is not None:
        props["satvu:atmospheric_model_transmission"] = tau
    if l_up is not None:
        props["satvu:atmospheric_model_upwelling"] = l_up
    if l_down_tau is not None:
        props["satvu:atmospheric_model_downwelling"] = l_down_tau
    if sun_elevation_deg is not None:
        props["view:sun_elevation"] = sun_elevation_deg
    epsg = _epsg_of_wkt(ri_out.wkt)
    if epsg:
        props["proj:epsg"] = epsg
    # A raw sensor grid has no ground units -- its "pixel size" is one pixel --
    # so the ground sample distance is carried over from the source instead.
    if ri_out.has_geotransform():
        try:
            gx, gy = rio.cell_size_metres(ri_out)
            props["gsd"] = (abs(gx) + abs(gy)) / 2.0
        except Exception:
            pass
    elif sp.get("gsd"):
        props["gsd"] = sp["gsd"]
    if sp.get("off_nadir") is not None:
        props["view:off_nadir"] = sp["off_nadir"]
    if sp.get("collection"):
        props["tips:source_collection"] = sp["collection"]

    # TIPS's own provenance, so the sidecar is also a complete record of how
    # the product was made, not only what a later conversion needs.
    props["tips:pathway"] = pathway
    props["tips:conversion"] = label
    props["tips:source_level"] = src_level
    props["tips:target_level"] = dst_level
    props["tips:unit"] = unit
    props["tips:response"] = response.describe()
    props["tips:emissivity_source"] = eps_note
    props["tips:georeferenced"] = bool(geo.get("applied"))
    if geo.get("reason"):
        props["tips:georeference_note"] = geo["reason"]
    props["tips:source_image"] = os.path.basename(str(input_path))
    if gain is not None:
        props["tips:gain"] = gain
    if offset is not None:
        props["tips:offset"] = offset
    props["tips:generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    props["tips:generator"] = "TIPS radiometry_engine"

    stem = os.path.splitext(os.path.basename(output_path))[0]
    doc: Dict[str, Any] = {
        "id": stem,
        "collection": "tips-" + dst_level.lower().replace(" ", "-"),
        "properties": props,
        "assets": {"data": {"href": os.path.basename(output_path)}},
    }
    if epsg == 4326:
        doc["bbox"] = list(ri_out.bounds)

    meta_path = os.path.join(folder, "metadata.json")
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
    return meta_path


def run_conversion(input_path: str, output_path: str, pathway: str,
                   response: SpectralResponse, band: int = 1,
                   gain: float = None, offset: float = None, tau: float = None,
                   l_up: float = None, l_down_tau: float = None,
                   emissivity=None, emissivity_raster: Optional[str] = None,
                   emissivity_source: str = "constant",
                   camel_library: Optional[str] = None,
                   camel_year: Optional[int] = None,
                   camel_month: Optional[int] = None,
                   sun_elevation_deg=None, filter_name=None,
                   georeference: str = "auto", dst_epsg: int = 4326,
                   dem_path: Optional[str] = None,
                   source_params: Optional[Dict[str, Any]] = None,
                   write_metadata: bool = True,
                   progress_callback=None, is_cancelled=None) -> Dict[str, Any]:
    """Converts a raster between processing levels and writes the result.

    The output keeps the input's grid, geotransform and coordinate system
    exactly, so a converted product stays pixel-coincident with what it came
    from. Values are computed in double precision and written as float32 with
    NoData preserved as NaN.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(input_path, "radiometry", "Radiometric Conversion")
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    if pathway not in PATHWAYS:
        raise ValueError("Unknown conversion '{}'.".format(pathway))
    label, src_level, dst_level, needed = PATHWAYS[pathway]

    # Built explicitly: inside a comprehension, locals() is the comprehension's
    # own scope, so looking parameters up there finds nothing and every
    # conversion would report all of them missing.
    supplied = {"gain": gain, "offset": offset, "tau": tau,
                "l_up": l_up, "l_down_tau": l_down_tau}
    missing = [n for n in needed if n != "emissivity" and supplied.get(n) is None]
    if missing:
        raise ValueError(
            "This conversion needs {} which {} not been provided.".format(
                ", ".join(missing), "have" if len(missing) > 1 else "has"))

    _emit(5, "Building the radiance-temperature table...")
    lut = RadianceTemperatureLUT(response)

    _emit(15, "Reading {}...".format(os.path.basename(input_path)))
    arr, ri = rio.read_float(input_path, band)
    if not np.isfinite(arr).any():
        raise ValueError("'{}' has no valid pixels.".format(os.path.basename(input_path)))

    eps = emissivity
    eps_note = "constant {}".format(emissivity) if emissivity is not None else "unset"
    if "emissivity" in needed:
        if emissivity_source == "camel":
            # Emissivity at the wavelength this instrument observes. A
            # long-wave figure describes a different part of the spectrum and
            # would bias the retrieval by around a degree, so the library is
            # required rather than approximated.
            from . import emissivity_camel as camel
            _emit(30, "Reading the CAMEL 4.3 um library...")
            built = camel.build_emissivity(
                ri, camel_year, camel_month, library=camel_library,
                progress_callback=lambda p, m: _emit(30 + p * 0.15, m))
            eps = built["array"]
            eps_note = built["label"]
            if built["coverage"] < 1.0 and emissivity is not None:
                # Where the library has no value -- water, permanent cloud in
                # the climatology -- fall back to the typed figure rather than
                # punching holes in the temperature product.
                eps = np.where(np.isfinite(eps), eps, float(emissivity))
                eps_note += ", {:.0%} covered; the rest used the typed value".format(
                    built["coverage"])
        elif emissivity_raster:
            _emit(30, "Reading the emissivity raster...")
            ds = rio.aligned_dataset(ri, emissivity_raster, "bilinear")
            eps = rio.read_block(ds, 0, 0, ri.width, ri.height)
            ds = None
            if not np.isfinite(eps).any():
                raise ValueError("The emissivity raster has no valid pixels over this scene.")
            eps_note = "raster {}".format(os.path.basename(emissivity_raster))
        elif eps is None:
            raise ValueError("This conversion needs an emissivity value or raster.")

    if is_cancelled and is_cancelled():
        raise RuntimeError("Conversion cancelled.")

    _emit(50, "Applying {}...".format(label))
    out = convert_array(arr, pathway, lut, gain=gain, offset=offset, tau=tau,
                        l_up=l_up, l_down_tau=l_down_tau, emissivity=eps,
                        sun_elevation_deg=sun_elevation_deg, filter_name=filter_name)
    out = np.where(np.isfinite(arr), out, np.nan)

    unit = TARGET_UNITS.get(dst_level, "")
    if pathway.endswith("_mwir"):
        day = is_daylight(sun_elevation_deg, filter_name)
        illum = ("daylight: reflected sunlight removed (sun {:.2f} deg)".format(
            sun_elevation_deg) if day else "night: no solar term")
        desc = "{} [{}] mid-wave single-wavelength at {:.2f} um, {}, emissivity {}".format(
            dst_level, unit, CENTRAL_WAVELENGTH_UM, illum, eps_note)
    else:
        desc = "{} [{}] via {}".format(dst_level, unit, response.describe())

    # Counted here, on the native grid: after placement the output has a
    # different pixel count, and comparing it with the input would be
    # meaningless.
    below = int(np.sum(~np.isfinite(out) & np.isfinite(arr)))

    # Decide about placement before writing, not after: warping a file onto
    # itself destroys it, so when the sensor model has to be applied the values
    # go to a temporary file and the warp produces the real output.
    geo = {"applied": False, "reason": ""}
    want = str(georeference or "auto").lower()
    if want not in ("auto", "rpc", "none"):
        raise ValueError("Unknown georeferencing choice '{}'.".format(georeference))
    place = False
    if want != "none":
        if ri.has_geotransform():
            geo["reason"] = ""
        elif not ri.rpc:
            if want == "rpc":
                raise ValueError(
                    "'{}' has no sensor model, so it cannot be georeferenced.".format(
                        os.path.basename(input_path)))
            geo["reason"] = ("the source carries neither a geotransform nor a sensor "
                             "model, so the result cannot be placed on the ground")
        else:
            place = True

    # Each product gets its own folder, named like the product, holding the
    # raster and the metadata sidecar that describes it.
    if write_metadata:
        out_dir = os.path.dirname(os.path.abspath(output_path)) or "."
        stem, ext = os.path.splitext(os.path.basename(output_path))
        folder, output_path = _reserve_output_slot(out_dir, stem, ext or ".tif")
        os.makedirs(folder, exist_ok=True)

    _emit(85, "Writing the result...")
    if place:
        stage = "{}__sensor_grid_{}.tif".format(
            os.path.splitext(output_path)[0], os.getpid())
        rio.write_array(ri, stage, out, "Float32", float("nan"), desc)
        _emit(92, "Placing the result on the ground with the sensor model...")
        try:
            placed = rio.georeference_with_rpc(
                stage, output_path, ref=ri, dst_epsg=dst_epsg,
                nodata=float("nan"), dem_path=dem_path)
        finally:
            try:
                gdal_unlink = rio.gdal.GetDriverByName("GTiff").Delete
                gdal_unlink(stage)
            except Exception:
                pass
        written = placed["output_path"]
        geo = {"applied": True, "epsg": placed["epsg"], "method": placed["method"],
               "reason": "EPSG:{} via the {}, reference height {:.1f} m".format(
                   placed["epsg"], placed["method"], placed["height_m"])}
        # Report on what was actually produced, not on the intermediate.
        out, ri_out = rio.read_float(written, 1)
        # The band description does not survive a warp; restore it.
        try:
            dsw = rio.gdal.Open(written, rio.gdal.GA_Update)
            dsw.GetRasterBand(1).SetDescription(desc)
            dsw = None
        except Exception:
            pass
    else:
        written = rio.write_array(ri, output_path, out, "Float32", float("nan"), desc)
        ri_out = ri

    meta_path = None
    if write_metadata:
        meta_path = _write_output_metadata(
            os.path.dirname(written), written, input_path, pathway, label,
            src_level, dst_level, unit, response, eps_note, geo, ri_out,
            gain, offset, tau, l_up, l_down_tau, sun_elevation_deg,
            filter_name or _response_filter_name(response), source_params)

    valid = out[np.isfinite(out)]
    _emit(100, "{} complete.".format(label))
    return {
        "status": "SUCCESS",
        "output_path": written,
        "pathway": pathway,
        "label": label,
        "source_level": src_level,
        "target_level": dst_level,
        "unit": unit,
        "response": response.describe(),
        "valid_pixels": int(valid.size),
        "outside_table": below,
        "min": float(valid.min()) if valid.size else None,
        "max": float(valid.max()) if valid.size else None,
        "mean": float(valid.mean()) if valid.size else None,
        "lut_kelvin": lut.range_kelvin(),
        "emissivity_source": eps_note,
        "metadata_path": meta_path,
        "georeferenced": geo["applied"],
        "georeference_note": geo["reason"],
        "lut_radiance": lut.range_radiance(),
    }
