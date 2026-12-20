"""Tests for the mid-wave land surface temperature pipeline.

Everything is synthetic or derived from metadata written by the tests, so the
suite needs no network and no external dataset. Where a real product happens to
be on disk it is used as an extra check, never as a requirement.
"""

from __future__ import annotations

import json
import math
import os

import numpy as np
import pytest

rasterio = pytest.importorskip("rasterio")
from rasterio.crs import CRS                                     # noqa: E402
from rasterio.transform import from_origin, Affine               # noqa: E402

from hotsat_mwir_pipeline import (                               # noqa: E402
    MetadataParser, CAMELOfflineManager, HotSatLSTProcessor, PipelineError,
    planck_radiance, planck_inverse, lst_from_brightness_temperature,
    lst_from_sensor_radiance, reflected_solar_radiance, emissivity_from_ndvi,
    is_daylight, solar_zenith_deg,
    C1, C2_M_K, RHO_K, LAMBDA_UM, SOLAR_IRRADIANCE_MWIR,
    EMIS_VEG_MWIR, EMIS_SOIL_MWIR,
)

UTM40N = CRS.from_epsg(32640)


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

def write_raster(path, array, crs=UTM40N, origin=(232706.17, 3604040.23),
                 pixel=5.3556, nodata=np.nan):
    with rasterio.open(
        path, "w", driver="GTiff", height=array.shape[0], width=array.shape[1],
        count=1, dtype="float32", crs=crs,
        transform=from_origin(origin[0], origin[1], pixel, pixel), nodata=nodata,
    ) as dst:
        dst.write(array.astype(np.float32), 1)
    return path


def write_metadata(path, **overrides):
    """A STAC item shaped like the delivered ones."""
    props = {
        "datetime": "2023-12-03T20:25:13Z",
        "platform": "hotsat-1",
        "gsd": 4.633645534515381,
        "proj:epsg": 32640,
        "proj:shape": [1002, 1654],
        "proj:transform": [5.3556, 0.0, 232706.17, 0.0, -5.3556, 3604040.23, 0.0, 0.0, 1.0],
        "view:azimuth": 81.25,
        "view:off_nadir": 30.52,
        "view:sun_azimuth": 67.33,
        "view:sun_elevation": -53.72,
        "satvu:filter": "night",
    }
    props.update(overrides.pop("properties", {}))
    doc = {"type": "Feature", "id": overrides.pop("id", "20231203_202513_HS1_SBT"),
           "collection": overrides.pop("collection", "surface-brightness-temperature"),
           "stac_version": "1.0.0", "properties": props}
    doc.update(overrides)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    return path


@pytest.fixture
def night_meta(tmp_path):
    return write_metadata(str(tmp_path / "metdata_of_directsbt.json"))


@pytest.fixture
def day_meta(tmp_path):
    return write_metadata(
        str(tmp_path / "metadata.json"),
        id="20260718_092200_HS2_PRM", collection="primary",
        properties={
            "datetime": "2026-07-18T09:22:00Z", "platform": "hotsat-2",
            "proj:epsg": 4326, "proj:shape": [1024, 1280],
            "satvu:filter": "day", "view:sun_elevation": 38.86,
            "satvu:atmospheric_model_transmission": 0.371409143622138,
            "satvu:atmospheric_model_upwelling": 0.18881726371862184,
            "satvu:atmospheric_model_downwelling": 0.12805896367371764,
        })


@pytest.fixture
def night_prm_meta(tmp_path):
    return write_metadata(
        str(tmp_path / "metadata_night_prm.json"),
        id="20260718_000000_HS2_PRM", collection="primary",
        properties={
            "datetime": "2026-07-18T00:00:00Z", "satvu:filter": "night",
            "view:sun_elevation": -53.72, "proj:epsg": 32640,
            "satvu:atmospheric_model_transmission": 0.371409143622138,
            "satvu:atmospheric_model_upwelling": 0.18881726371862184,
            "satvu:atmospheric_model_downwelling": 0.12805896367371764,
        })


# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

def test_physical_constants():
    assert math.isclose(C2_M_K, 1.43877688e-2, rel_tol=1e-8)
    assert math.isclose(C1, 1.19104297e-16, rel_tol=1e-8)
    assert math.isclose(RHO_K, 3307.533, rel_tol=1e-6)
    assert math.isclose(LAMBDA_UM, 4.35)


# ─────────────────────────────────────────────────────────────────────────────
# Metadata parsing, both delivered schemas
# ─────────────────────────────────────────────────────────────────────────────

def test_parses_brightness_temperature_item(night_meta):
    m = MetadataParser(night_meta)
    assert m.collection == "surface-brightness-temperature"
    assert m.platform == "hotsat-1"
    assert m.epsg == 32640
    assert m.shape == (1002, 1654)
    assert m.filter_name == "night"
    assert m.sun_elevation == pytest.approx(-53.72)
    assert (m.year(), m.month()) == (2023, 12)
    t = m.transform
    assert isinstance(t, Affine)
    assert t.a == pytest.approx(5.3556)
    assert t.c == pytest.approx(232706.17)
    assert t.e == pytest.approx(-5.3556)


def test_parses_primary_item(day_meta):
    m = MetadataParser(day_meta)
    assert m.collection == "primary"
    assert m.platform == "hotsat-2"
    assert m.epsg == 4326
    assert m.shape == (1024, 1280)
    atm = m.atmospheric()
    assert atm["tau"] == pytest.approx(0.371409143622138)
    assert atm["l_up"] == pytest.approx(0.18881726371862184)
    assert atm["l_down"] == pytest.approx(0.12805896367371764)


def test_brightness_item_reports_missing_atmospheric_terms(night_meta):
    with pytest.raises(PipelineError) as err:
        MetadataParser(night_meta).atmospheric()
    assert "atmospheric" in str(err.value).lower()


def test_bare_and_prefixed_keys_both_accepted(tmp_path):
    p = write_metadata(str(tmp_path / "bare.json"), properties={
        "atmospheric_model_transmission": 0.4,
        "atmospheric_model_upwelling": 0.2,
        "atmospheric_model_downwelling": 0.1,
    })
    assert MetadataParser(p).atmospheric()["tau"] == pytest.approx(0.4)


# ─────────────────────────────────────────────────────────────────────────────
# Day / night decision
# ─────────────────────────────────────────────────────────────────────────────

def test_night_triggers_on_negative_sun_elevation(night_meta):
    m = MetadataParser(night_meta)
    assert m.sun_elevation == pytest.approx(-53.72)
    assert m.is_daylight() is False
    zero = reflected_solar_radiance(np.array([0.95]), m.sun_elevation, 0.37)
    assert np.all(zero == 0.0)


def test_day_triggers_on_positive_sun_elevation(day_meta):
    m = MetadataParser(day_meta)
    assert m.sun_elevation == pytest.approx(38.86)
    assert m.is_daylight() is True
    assert solar_zenith_deg(38.86) == pytest.approx(51.14)
    l = reflected_solar_radiance(np.array([0.95]), 38.86, 0.371409143622138)
    expected = 0.05 * (SOLAR_IRRADIANCE_MWIR / math.pi) * math.cos(math.radians(51.14)) * 0.371409143622138
    assert l[0] == pytest.approx(expected, rel=1e-9)
    assert l[0] > 0


def test_night_filter_overrides_a_positive_elevation():
    """If either signal says night, no solar term is added."""
    assert is_daylight(10.0, "night") is False
    assert is_daylight(-1.0, "day") is False
    assert is_daylight(10.0, "day") is True


def test_solar_term_scales_with_emissivity_and_geometry():
    high = reflected_solar_radiance(np.array([0.88]), 60.0, 0.5)[0]
    low = reflected_solar_radiance(np.array([0.98]), 60.0, 0.5)[0]
    assert high > low                      # darker surface reflects more
    steep = reflected_solar_radiance(np.array([0.95]), 80.0, 0.5)[0]
    shallow = reflected_solar_radiance(np.array([0.95]), 10.0, 0.5)[0]
    assert steep > shallow                 # sun higher -> more reflected


# ─────────────────────────────────────────────────────────────────────────────
# Analytical checks
# ─────────────────────────────────────────────────────────────────────────────

def test_blackbody_leaves_temperature_unchanged():
    assert np.isclose(lst_from_brightness_temperature(np.array([318.876]),
                                                      np.array([1.0]))[0],
                      318.876, rtol=1e-12)


@pytest.mark.parametrize("eps", [0.88, 0.90, 0.92, 0.95, 0.98])
def test_lst_matches_the_closed_form(eps):
    tb = 318.876
    expected = tb / (1.0 + (tb / RHO_K) * math.log(eps))
    got = lst_from_brightness_temperature(np.array([tb]), np.array([eps]))[0]
    assert np.isclose(got, expected, rtol=1e-5)
    assert got > tb


def test_lst_rises_as_emissivity_falls():
    tb = np.array([320.0])
    values = [lst_from_brightness_temperature(tb, np.array([e]))[0]
              for e in (0.98, 0.95, 0.92, 0.88)]
    assert values == sorted(values)


def test_planck_round_trip():
    for t in (250.0, 300.0, 350.0, 420.0):
        assert np.isclose(planck_inverse(planck_radiance(np.array([t])))[0], t, rtol=1e-9)


def test_night_radiance_pathway_recovers_the_truth():
    tau, l_up, l_down, eps, t_true = 0.75, 0.30, 0.20, 0.95, 322.5
    b = float(planck_radiance(np.array([t_true]))[0])
    l_sensor = (eps * b + (1 - eps) * l_down) * tau + l_up
    ts = lst_from_sensor_radiance(np.array([l_sensor]), np.array([eps]),
                                  tau, l_up, l_down,
                                  sun_elevation_deg=-53.72, filter_name="night")
    assert np.isclose(ts[0], t_true, rtol=1e-6)


def test_day_radiance_pathway_recovers_the_truth():
    """A daytime scene synthesised with the solar term must invert back exactly
    when the solar term is removed."""
    tau, l_up, l_down, eps, t_true, sun = 0.75, 0.30, 0.20, 0.93, 310.0, 38.86
    b = float(planck_radiance(np.array([t_true]))[0])
    l_sol = float(reflected_solar_radiance(np.array([eps]), sun, tau)[0])
    l_sensor = (eps * b + (1 - eps) * l_down + l_sol) * tau + l_up
    ts = lst_from_sensor_radiance(np.array([l_sensor]), np.array([eps]),
                                  tau, l_up, l_down,
                                  sun_elevation_deg=sun, filter_name="day")
    assert np.isclose(ts[0], t_true, rtol=1e-5)


def test_ignoring_the_solar_term_overstates_daytime_temperature():
    """The whole reason the day branch exists."""
    tau, l_up, l_down, eps, t_true, sun = 0.75, 0.30, 0.20, 0.90, 300.0, 60.0
    b = float(planck_radiance(np.array([t_true]))[0])
    l_sol = float(reflected_solar_radiance(np.array([eps]), sun, tau)[0])
    l_sensor = (eps * b + (1 - eps) * l_down + l_sol) * tau + l_up

    correct = lst_from_sensor_radiance(np.array([l_sensor]), np.array([eps]),
                                       tau, l_up, l_down,
                                       sun_elevation_deg=sun, filter_name="day")[0]
    as_if_night = lst_from_sensor_radiance(np.array([l_sensor]), np.array([eps]),
                                           tau, l_up, l_down,
                                           sun_elevation_deg=None, filter_name=None)[0]
    assert np.isclose(correct, t_true, rtol=1e-5)
    assert as_if_night > correct
    assert as_if_night - correct > 1.0     # a real, not a rounding, difference


def test_mid_wave_vegetation_endpoints():
    eps = emissivity_from_ndvi(np.array([-1.0, 0.05, 0.70, 2.0]))
    assert np.isclose(eps[0], EMIS_SOIL_MWIR)
    assert np.isclose(eps[2], EMIS_VEG_MWIR)
    assert np.all((eps >= 0.85) & (eps <= 0.99))
    # These must differ from the long-wave values usually quoted.
    assert EMIS_VEG_MWIR != 0.985 and EMIS_SOIL_MWIR != 0.940


# ─────────────────────────────────────────────────────────────────────────────
# CAMEL library
# ─────────────────────────────────────────────────────────────────────────────

def make_camel(folder, year, month, value=0.962):
    """A stand-in CAMEL month: ten hinge bands on a coarse global grid."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "CAM5K30EM_emis_{}_{:02d}_V003.tif".format(year, month))
    n = 180
    with rasterio.open(path, "w", driver="GTiff", height=n, width=2 * n, count=10,
                       dtype="float32", crs=CRS.from_epsg(4326),
                       transform=from_origin(-180.0, 90.0, 1.0, 1.0),
                       nodata=np.nan) as dst:
        for b in range(1, 11):
            # Band 2 is the 4.3 um hinge; give it a value that stands out.
            v = value if b == 2 else value - 0.03
            dst.write(np.full((n, 2 * n), v, dtype=np.float32), b)
    return path


def test_camel_picks_the_43_micrometre_hinge(tmp_path):
    lib = str(tmp_path / "camel")
    make_camel(lib, 2023, 12)
    mgr = CAMELOfflineManager(lib)
    assert mgr.hinge_index() == 2                  # 4.3 um is the second hinge
    assert os.path.basename(mgr.find_month(2023, 12)).endswith("2023_12_V003.tif")


def test_camel_falls_back_to_another_year_as_climatology(tmp_path):
    lib = str(tmp_path / "camel")
    make_camel(lib, 2021, 7)
    mgr = CAMELOfflineManager(lib)
    found = mgr.find_month(2026, 7)
    assert found is not None and "2021_07" in os.path.basename(found)
    assert mgr.find_month(2026, 3) is None          # no March at all


def test_camel_resamples_onto_the_scene(tmp_path):
    lib = str(tmp_path / "camel")
    make_camel(lib, 2023, 12, value=0.962)
    scene = write_raster(str(tmp_path / "scene.tif"),
                         np.full((60, 60), 300.0), crs=CRS.from_epsg(4326),
                         origin=(54.0, 33.0), pixel=0.01)
    with rasterio.open(scene) as src:
        profile = src.profile.copy()
    res = CAMELOfflineManager(lib).emissivity_for(profile, 2023, 12)
    assert res["array"].shape == (60, 60)
    assert np.isclose(np.nanmedian(res["array"]), 0.962, atol=1e-4)
    assert res["coverage"] > 0.99
    assert "4.3 um" in res["source"]
    assert res["substituted"] is False


def test_camel_reports_a_substituted_year(tmp_path):
    lib = str(tmp_path / "camel")
    make_camel(lib, 2021, 12)
    scene = write_raster(str(tmp_path / "s.tif"), np.full((20, 20), 300.0),
                         crs=CRS.from_epsg(4326), origin=(54.0, 33.0), pixel=0.01)
    with rasterio.open(scene) as src:
        profile = src.profile.copy()
    res = CAMELOfflineManager(lib).emissivity_for(profile, 2026, 12)
    assert res["substituted"] is True
    assert "climatology" in res["source"]


def test_missing_camel_month_is_reported(tmp_path):
    mgr = CAMELOfflineManager(str(tmp_path / "empty"))
    with pytest.raises(PipelineError) as err:
        mgr.emissivity_for({"height": 10, "width": 10,
                            "transform": from_origin(0, 0, 1, 1),
                            "crs": CRS.from_epsg(4326)}, 2023, 6)
    assert "camel" in str(err.value).lower()


# ─────────────────────────────────────────────────────────────────────────────
# End to end
# ─────────────────────────────────────────────────────────────────────────────

def test_sbt_pathway_end_to_end(tmp_path, night_meta):
    rng = np.random.RandomState(7)
    # Large enough that overviews are warranted, so the cloud-optimised layout
    # is actually exercised.
    n = 600
    tb = np.linspace(300.0, 385.0, n * n).reshape(n, n) + rng.normal(0, 0.2, (n, n))
    sbt = write_raster(str(tmp_path / "sbt.tif"), tb)
    lib = str(tmp_path / "camel")
    make_camel(lib, 2023, 12, value=0.955)

    proc = HotSatLSTProcessor(camel_library=lib)
    out = str(tmp_path / "lst.tif")
    report = proc.lst_from_sbt(sbt, night_meta, out, constant_emissivity=0.96)

    assert report["status"] == "SUCCESS"
    assert report["metadata"]["daylight"] is False
    assert os.path.isfile(out)
    assert os.path.isfile(report["celsius_path"])

    with rasterio.open(out) as src, rasterio.open(sbt) as ref:
        assert src.crs == ref.crs and src.transform == ref.transform
        assert (src.height, src.width) == (ref.height, ref.width)
        assert src.profile["tiled"] is True
        assert src.profile["blockxsize"] == 512
        assert src.overviews(1)                      # cloud optimised
        lst = src.read(1)
        assert "LST (K)" in (src.descriptions[0] or "")
    good = np.isfinite(lst)
    assert np.all(lst[good] > tb[good])

    with rasterio.open(report["celsius_path"]) as c:
        assert np.allclose(c.read(1)[good], lst[good] - 273.15, atol=1e-3)


def test_prm_day_pathway_removes_the_solar_term(tmp_path, day_meta):
    """The daytime product must be cooler than the same scene inverted as night."""
    tau, l_up, l_down, eps, sun = 0.371409143622138, 0.18881726371862184, 0.128058963, 0.93, 38.86
    t_true = np.linspace(300.0, 330.0, 50 * 50).reshape(50, 50)
    b = planck_radiance(t_true)
    l_sol = reflected_solar_radiance(np.full_like(b, eps), sun, tau)
    l_sensor = (eps * b + (1 - eps) * l_down + l_sol) * tau + l_up
    rad = write_raster(str(tmp_path / "rad.tif"), l_sensor,
                       crs=CRS.from_epsg(4326), origin=(54.0, 33.0), pixel=0.001)

    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    out = str(tmp_path / "lst_day.tif")
    report = proc.lst_from_prm_radiance(rad, day_meta, out, constant_emissivity=eps)

    assert report["daylight"] is True
    assert "solar term removed" in report["solar_correction"]
    with rasterio.open(out) as src:
        got = src.read(1)
    assert np.allclose(got[np.isfinite(got)], t_true[np.isfinite(got)], rtol=1e-4)


def test_prm_night_pathway_adds_no_solar_term(tmp_path, night_prm_meta):
    tau, l_up, l_down, eps = 0.371409143622138, 0.18881726371862184, 0.128058963, 0.95
    t_true = np.full((30, 30), 305.0)
    b = planck_radiance(t_true)
    l_sensor = (eps * b + (1 - eps) * l_down) * tau + l_up
    rad = write_raster(str(tmp_path / "rad_n.tif"), l_sensor)

    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    out = str(tmp_path / "lst_night.tif")
    report = proc.lst_from_prm_radiance(rad, night_prm_meta, out, constant_emissivity=eps)
    assert report["daylight"] is False
    assert report["solar_correction"] == "no solar term (night)"
    with rasterio.open(out) as src:
        got = src.read(1)
    assert np.allclose(got[np.isfinite(got)], 305.0, rtol=1e-5)


def test_emissivity_comes_from_camel_when_available(tmp_path, night_meta):
    lib = str(tmp_path / "camel")
    make_camel(lib, 2023, 12, value=0.951)
    sbt = write_raster(str(tmp_path / "sbt2.tif"), np.full((40, 40), 320.0),
                       crs=CRS.from_epsg(4326), origin=(54.0, 33.0), pixel=0.01)
    proc = HotSatLSTProcessor(camel_library=lib)
    out = str(tmp_path / "lst2.tif")
    report = proc.lst_from_sbt(sbt, night_meta, out)
    assert "CAMEL" in report["emissivity_source"]
    assert "4.3 um" in report["emissivity_source"]


def test_falls_back_to_vegetation_model_without_camel(tmp_path, night_meta):
    ndvi = write_raster(str(tmp_path / "ndvi.tif"),
                        np.linspace(0.0, 0.8, 40 * 40).reshape(40, 40).astype(np.float32))
    sbt = write_raster(str(tmp_path / "sbt3.tif"), np.full((40, 40), 320.0))
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "absent"))
    out = str(tmp_path / "lst3.tif")
    report = proc.lst_from_sbt(sbt, night_meta, out, ndvi_path=ndvi)
    assert "vegetation-cover model" in report["emissivity_source"]
    assert "approximation" in report["emissivity_source"]


# ─────────────────────────────────────────────────────────────────────────────
# Masking, geometry, refusals
# ─────────────────────────────────────────────────────────────────────────────

def test_out_of_range_and_nodata_become_nan(tmp_path, night_meta):
    tb = np.full((50, 50), 320.0)
    tb[0, :] = 150.0
    tb[1, :] = 500.0
    tb[2, :] = np.nan
    path = write_raster(str(tmp_path / "odd.tif"), tb)
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    out = str(tmp_path / "odd_lst.tif")
    report = proc.lst_from_sbt(path, night_meta, out, constant_emissivity=0.95)
    with rasterio.open(out) as src:
        lst = src.read(1)
        assert np.isnan(src.nodata)
    assert np.all(np.isnan(lst[:3, :]))
    assert np.all(np.isfinite(lst[3:, :]))
    assert report["rejected_pixels"] == 100


def test_small_images_get_no_overviews(tmp_path, night_meta):
    """Overviews on a thumbnail-sized raster would cost space and save nothing."""
    sbt = write_raster(str(tmp_path / "small.tif"), np.full((80, 80), 310.0))
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    out = str(tmp_path / "small_lst.tif")
    proc.lst_from_sbt(sbt, night_meta, out, constant_emissivity=0.95)
    with rasterio.open(out) as src:
        assert src.overviews(1) == []
        assert src.profile["tiled"] is True


def test_geometry_is_preserved_exactly(tmp_path, night_meta):
    arr = np.full((37, 53), 310.0)
    sbt = write_raster(str(tmp_path / "geom.tif"), arr)
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    out = str(tmp_path / "geom_lst.tif")
    proc.lst_from_sbt(sbt, night_meta, out, constant_emissivity=0.95)
    with rasterio.open(out) as a, rasterio.open(sbt) as b:
        assert a.crs == b.crs
        assert a.transform == b.transform
        assert a.bounds == b.bounds
        assert (a.height, a.width) == (37, 53)


def test_zero_transmission_is_refused():
    with pytest.raises(PipelineError):
        lst_from_sensor_radiance(np.array([1.0]), np.array([0.95]), 0.0, 0.1, 0.1)


def test_absent_emissivity_is_refused(tmp_path, night_meta):
    sbt = write_raster(str(tmp_path / "s.tif"), np.full((10, 10), 310.0))
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    with pytest.raises(PipelineError) as err:
        proc.lst_from_sbt(sbt, night_meta, str(tmp_path / "o.tif"))
    assert "emissivity" in str(err.value).lower()


def test_missing_files_are_reported(tmp_path, night_meta):
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    with pytest.raises(PipelineError):
        proc.lst_from_sbt(str(tmp_path / "nope.tif"), night_meta,
                          str(tmp_path / "o.tif"), constant_emissivity=0.95)
    with pytest.raises(PipelineError):
        MetadataParser(str(tmp_path / "nope.json"))


# ─────────────────────────────────────────────────────────────────────────────
# Agreement with the plugin engine
# ─────────────────────────────────────────────────────────────────────────────

def test_plugin_engine_agrees():
    """The QGIS plugin applies the same physics through GDAL."""
    plugin = pytest.importorskip("core.radiometry_engine")
    tb, eps = np.array([300.0, 318.876, 350.0]), np.array([0.92, 0.95, 0.98])
    assert np.allclose(lst_from_brightness_temperature(tb, eps),
                       plugin.lst_from_brightness_temperature(tb, eps), rtol=1e-12)
    assert np.allclose(reflected_solar_radiance(eps, 38.86, 0.37),
                       plugin.reflected_solar_radiance(eps, 38.86, 0.37), rtol=1e-12)
    assert plugin.is_daylight(38.86, "day") is True
    assert plugin.is_daylight(-53.72, "night") is False
    ts_here = lst_from_sensor_radiance(np.array([1.0]), np.array([0.95]),
                                       0.5, 0.1, 0.1, sun_elevation_deg=40.0,
                                       filter_name="day")
    ts_there = plugin.lst_from_sensor_radiance(np.array([1.0]), np.array([0.95]),
                                               0.5, 0.1, 0.1,
                                               sun_elevation_deg=40.0, filter_name="day")
    assert np.allclose(ts_here, ts_there, rtol=1e-12, equal_nan=True)


# ─────────────────────────────────────────────────────────────────────────────
# Real products, when present
# ─────────────────────────────────────────────────────────────────────────────

REAL_SBT = (r"C:\SatVu\Pakistan\Sahiwal\20231203_202513_HS1_SBT"
            r"\20231203_202513_HS1_SBT.tiff")
REAL_SBT_META = (r"C:\SatVu\Pakistan\Sahiwal\20231203_202513_HS1_SBT\metadata.json")


@pytest.mark.skipif(not (os.path.isfile(REAL_SBT) and os.path.isfile(REAL_SBT_META)),
                    reason="no delivered product available")
def test_real_product(tmp_path):
    m = MetadataParser(REAL_SBT_META)
    assert m.filter_name == "night"
    assert m.is_daylight() is False
    proc = HotSatLSTProcessor(camel_library=str(tmp_path / "none"))
    out = str(tmp_path / "real_lst.tif")
    report = proc.lst_from_sbt(REAL_SBT, REAL_SBT_META, out, constant_emissivity=0.96)
    assert report["output_valid_pixels"] > 0
    assert 200.0 < report["mean_k"] < 450.0
    with rasterio.open(out) as a, rasterio.open(REAL_SBT) as b:
        assert a.crs == b.crs and a.transform == b.transform
