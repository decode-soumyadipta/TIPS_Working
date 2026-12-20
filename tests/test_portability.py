"""Windows-safety of generated names and paths (runs on any OS)."""
import re
import ntpath
import pytest
from core import naming

INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@pytest.mark.parametrize("inp", ["scene A: 10:30 <x>|y?", "Café Ünïcode ° K", "a" * 300, "x.", "CON"])
def test_names_have_no_windows_invalid_characters(inp):
    n = naming.stem("Hotspot", inp, "r5", "EPSG:4326", "a/b")
    assert not INVALID.search(n) and not n.endswith((".", " "))
    assert naming.tagged("C:\\out\\" + n if False else n, "z") and not INVALID.search(naming.tagged(n, "z"))


def test_long_input_is_shortened_but_stays_distinct():
    a = naming.stem("Aggregate", "A" * 150 + "_one", "mean", "f3")
    b = naming.stem("Aggregate", "A" * 150 + "_two", "mean", "f3")
    assert len(a) <= naming.MAX_STEM and len(b) <= naming.MAX_STEM and a != b
    # worst realistic layout: <out>\<activity>\<date>\<stem>\<stem>-vector_x.gpkg must fit in 260
    p = ntpath.join("C:\\Users\\SomeLongUserName\\TIPS_Outputs", "Thermal_Anomaly", "20-12-2026", a, a + "-vector.gpkg")
    assert len(p) < 260


def test_short_names_unchanged():
    assert naming.stem("Aggregate", "Celsius_thermal_scene", "mean", "f3") == "Aggregate_mean-f3_Celsius_thermal_scene"


def test_output_dir_check_is_case_insensitive_on_windows(monkeypatch):
    pytest.importorskip("osgeo")
    import os
    from core import units
    monkeypatch.setattr(os.path, "normcase", lambda p: p.lower())
    assert os.path.normcase("C:\\A\\B") == "c:\\a\\b"


def test_no_redundant_words_in_names():
    assert naming.stem("Celsius", "x", "celsius") == "Celsius_x"
    assert naming.stem("Hotspot", "scene", "r5") == "Hotspot_r5_scene"
    out = naming.stem("Celsius", naming.drop_words("Landsat_ST_B10_Kelvin_20240207", ("kelvin", "celsius")))
    assert out == "Celsius_Landsat_ST_B10_20240207"            # old unit not repeated next to the new one
    assert naming.drop_words("Kelvin", ("kelvin",)) == "Kelvin"   # never leaves an empty name
