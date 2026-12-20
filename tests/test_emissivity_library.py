"""Tests for the emissivity library (data integrity, search, wavelength choice)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import emissivity_library as lib


def test_library():
    assert lib.validate() == [], lib.validate()
    assert len(lib.LIBRARY) >= 45
    assert {"Water & ice", "Vegetation", "Soil & sediment", "Rock", "Built surface", "Metal"} <= set(lib.CATEGORIES)
    names = lambda r: [m.name for m in r]
    assert "Concrete" in names(lib.search("concrete"))
    assert "Basalt" in names(lib.search("", "Rock")) and "Concrete" not in names(lib.search("", "Rock"))
    assert names(lib.search("zzzz")) == []
    assert "Aluminium, polished" in names(lib.search("alum polished"))
    conc = lib.search("concrete")[0]
    assert conc.for_wavelength(10.9)[0] == conc.lwir and conc.for_wavelength(10.9)[2] == "8-14 um"
    assert conc.for_wavelength(3.9)[0] == conc.mwir and conc.for_wavelength(3.9)[2] == "3-5 um"
    glass = lib.search("glass")[0]
    v, _r, band, fell_back = glass.for_wavelength(3.9)
    assert fell_back and band == "8-14 um" and v == glass.lwir     # honest fallback, flagged
    # water and vegetation are near-blackbody; polished metals are not
    assert lib.search("sea water")[0].lwir >= 0.98 and all(m.lwir < 0.2 for m in lib.search("polished", "Metal"))
    print("emissivity library OK:", len(lib.LIBRARY), "materials")


if __name__ == "__main__":
    test_library()
