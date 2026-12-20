"""Searchable library of typical surface emissivities.

Values are band-averaged, for dry, clean, near-nadir surfaces at ordinary
ambient temperature, and are meant for choosing a sensible starting value, not
as a substitute for a measurement. Emissivity changes with moisture, roughness,
age, temperature and viewing angle, and the real spread is given by ``*_range``.

Two windows are given because they behave differently: 8-14 um (long-wave, e.g.
Landsat TIRS, ECOSTRESS) and 3-5 um (mid-wave, e.g. HotSat). A mid-wave value is
left out (``None``) where the material is semi-transparent or poorly documented
in that window, so the library never invents a number.

Sources (``SRC``) are the compilations the values are consistent with.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

SRC = {
    "ASTER": "ASTER Spectral Library v2.0 (Baldridge et al., 2009, Remote Sens. Environ. 113)",
    "SD92": "Salisbury & D'Aria (1992), Remote Sens. Environ. 42; (1994) 47",
    "IH": "The Infrared Handbook (Wolfe & Zissis, 1985)",
    "HT": "Incropera & DeWitt, Fundamentals of Heat and Mass Transfer (emissivity tables)",
    "IGBP": "Snyder et al. (1998), Int. J. Remote Sens. 19 (IGBP land-cover emissivities)",
    "JL06": "Jin & Liang (2006), J. Climate 19 (snow, ice, water, soil)",
}

MWIR_LOW, MWIR_HIGH = 3.0, 5.5     # um, band edges used to choose a column
LWIR_LOW = 7.0

# name, category, (lwir, lo, hi), (mwir, lo, hi) or None, confidence, sources, note
_RAW: List[Tuple] = [
    # ---- Water, snow, ice ----------------------------------------------------
    ("Water, fresh", "Water & ice", (0.99, 0.98, 0.99), (0.98, 0.96, 0.99), "High", "JL06,SD92",
     "Smooth open water; falls a little at large view angles."),
    ("Sea water", "Water & ice", (0.99, 0.98, 0.99), (0.98, 0.96, 0.99), "High", "JL06,SD92",
     "Salinity has a very small effect."),
    ("Snow, fresh", "Water & ice", (0.99, 0.98, 0.99), (0.98, 0.95, 0.99), "High", "JL06,SD92",
     "Old, coarse-grained or melting snow is slightly lower."),
    ("Ice", "Water & ice", (0.97, 0.96, 0.98), (0.97, 0.95, 0.99), "Medium", "JL06",
     "Clear lake or sea ice."),
    # ---- Vegetation ------------------------------------------------------------
    ("Green leaves, dense canopy", "Vegetation", (0.98, 0.96, 0.99), (0.97, 0.95, 0.99), "High", "SD92,IGBP",
     "Closed canopy behaves close to a blackbody."),
    ("Forest (broadleaf or conifer)", "Vegetation", (0.98, 0.97, 0.99), (0.97, 0.95, 0.99), "High", "IGBP",
     "Cavity effect of the canopy raises the effective value."),
    ("Grass, green", "Vegetation", (0.97, 0.95, 0.98), (0.96, 0.94, 0.98), "High", "SD92,IGBP", ""),
    ("Grass, dry or senescent", "Vegetation", (0.96, 0.93, 0.97), (0.94, 0.90, 0.97), "Medium", "SD92,ASTER",
     "Rises towards the green value as ground cover thickens."),
    ("Crops, mature", "Vegetation", (0.97, 0.95, 0.98), (0.96, 0.93, 0.98), "Medium", "IGBP",
     "Bare soil between rows pulls the pixel value toward the soil value."),
    # ---- Soil and sediment -------------------------------------------------------
    ("Soil, dry sandy", "Soil & sediment", (0.92, 0.88, 0.95), (0.92, 0.85, 0.96), "Medium", "SD92,ASTER",
     "Quartz-rich soils have a dip near 8-9.5 um, so the long-wave value is lower."),
    ("Sand, quartz dune", "Soil & sediment", (0.91, 0.87, 0.94), (0.95, 0.90, 0.98), "Medium", "SD92,ASTER",
     "Quartz is lowest at 8-9.5 um and high in the mid-wave: the two windows differ a lot."),
    ("Soil, loam or clay, dry", "Soil & sediment", (0.95, 0.92, 0.97), (0.95, 0.90, 0.98), "Medium", "SD92,ASTER", ""),
    ("Soil, wet", "Soil & sediment", (0.97, 0.95, 0.98), (0.97, 0.94, 0.99), "Medium", "SD92,JL06",
     "Moisture raises emissivity and also changes the surface temperature."),
    ("Mud or silt", "Soil & sediment", (0.96, 0.94, 0.98), (0.96, 0.93, 0.98), "Low", "ASTER", ""),
    ("Gravel, crushed stone", "Soil & sediment", (0.93, 0.90, 0.95), (0.93, 0.88, 0.96), "Low", "ASTER",
     "Depends on the rock type."),
    # ---- Rock -------------------------------------------------------------------
    ("Granite", "Rock", (0.89, 0.84, 0.93), (0.91, 0.85, 0.95), "Medium", "ASTER,SD92", "Polished granite is lower."),
    ("Basalt", "Rock", (0.95, 0.92, 0.97), (0.94, 0.90, 0.97), "Medium", "ASTER,SD92", ""),
    ("Limestone", "Rock", (0.94, 0.91, 0.96), (0.92, 0.85, 0.96), "Medium", "ASTER", "Carbonate absorption near 3.5 and 11.3 um."),
    ("Sandstone", "Rock", (0.93, 0.90, 0.96), (0.93, 0.88, 0.96), "Medium", "ASTER", "Quartz content lowers the long-wave value."),
    ("Marble", "Rock", (0.94, 0.92, 0.96), (0.92, 0.86, 0.96), "Medium", "ASTER,HT", "Polished surfaces are slightly lower."),
    ("Quartzite", "Rock", (0.90, 0.88, 0.93), (0.95, 0.90, 0.98), "Low", "ASTER", ""),
    # ---- Built surfaces -----------------------------------------------------------
    ("Concrete", "Built surface", (0.94, 0.92, 0.96), (0.92, 0.88, 0.96), "High", "ASTER,HT,IH",
     "Weathered concrete is higher than fresh, smooth concrete."),
    ("Asphalt, road", "Built surface", (0.95, 0.93, 0.97), (0.93, 0.90, 0.96), "High", "ASTER,HT",
     "Ageing and aggregate exposure raise the value."),
    ("Asphalt shingle", "Built surface", (0.91, 0.88, 0.93), None, "Medium", "ASTER,HT", ""),
    ("Bitumen roofing felt", "Built surface", (0.92, 0.90, 0.95), None, "Medium", "HT,IH", ""),
    ("Brick, red", "Built surface", (0.92, 0.90, 0.95), (0.90, 0.85, 0.94), "High", "ASTER,HT,IH", ""),
    ("Clay roof tile", "Built surface", (0.92, 0.90, 0.95), (0.91, 0.86, 0.95), "Medium", "ASTER,HT", ""),
    ("Cement plaster or stucco", "Built surface", (0.92, 0.90, 0.95), None, "Medium", "HT,IH", ""),
    ("Glass, window", "Built surface", (0.92, 0.89, 0.95), None, "Medium", "HT,IH",
     "Semi-transparent and reflective in the mid-wave: no single value applies there."),
    ("Ceramic tile, glazed", "Built surface", (0.93, 0.90, 0.95), None, "Medium", "HT", ""),
    ("Paint, non-metallic (any colour)", "Built surface", (0.93, 0.90, 0.96), None, "Medium", "HT,IH",
     "Colour matters little in the long-wave; metallic and aluminium paints are much lower."),
    ("Wood, planed", "Built surface", (0.90, 0.88, 0.95), None, "Medium", "HT,IH", ""),
    ("Plastic, opaque (PVC, PE)", "Built surface", (0.92, 0.90, 0.95), None, "Low", "HT,IH", ""),
    ("Rubber, black", "Built surface", (0.94, 0.92, 0.96), None, "Low", "HT,IH", ""),
    ("Fabric or cloth", "Built surface", (0.95, 0.90, 0.97), None, "Low", "HT,IH", ""),
    ("Paper", "Built surface", (0.93, 0.92, 0.97), None, "Medium", "HT,IH", ""),
    # ---- Metals (strongly condition dependent) --------------------------------------
    ("Aluminium, polished", "Metal", (0.05, 0.03, 0.10), (0.05, 0.03, 0.10), "Medium", "HT,IH",
     "Very low: the sensor mostly sees reflected surroundings, not the metal."),
    ("Aluminium, oxidised or weathered", "Metal", (0.15, 0.10, 0.30), (0.15, 0.08, 0.30), "Low", "HT,IH", ""),
    ("Galvanised steel, roofing", "Metal", (0.25, 0.15, 0.50), None, "Low", "HT,IH",
     "Rises quickly as the coating weathers."),
    ("Steel, rusted or oxidised", "Metal", (0.70, 0.55, 0.85), None, "Low", "HT,IH", ""),
    ("Stainless steel, polished", "Metal", (0.10, 0.07, 0.20), None, "Medium", "HT,IH", ""),
    ("Copper, polished", "Metal", (0.04, 0.02, 0.07), None, "Medium", "HT,IH", ""),
    ("Copper, oxidised", "Metal", (0.70, 0.55, 0.85), None, "Low", "HT,IH", ""),
    ("Brass, polished", "Metal", (0.05, 0.03, 0.10), None, "Medium", "HT,IH", ""),
    ("Cast iron, oxidised", "Metal", (0.75, 0.64, 0.85), None, "Low", "HT,IH", ""),
    ("Painted metal (non-metallic paint)", "Metal", (0.90, 0.85, 0.96), None, "Medium", "HT,IH",
     "The paint, not the metal, sets the emissivity."),
    # ---- Other ------------------------------------------------------------------------
    ("Human skin", "Other", (0.98, 0.97, 0.99), (0.97, 0.96, 0.99), "High", "IH,HT", ""),
    ("Ash or burned ground", "Other", (0.95, 0.92, 0.98), (0.94, 0.90, 0.98), "Low", "ASTER",
     "Highly variable with fuel and burn severity."),
]


class Material:
    """One library entry."""

    __slots__ = ("name", "category", "lwir", "lwir_range", "mwir", "mwir_range",
                 "confidence", "sources", "note")

    def __init__(self, raw):
        name, category, lw, mw, confidence, sources, note = raw
        self.name, self.category = name, category
        self.lwir, self.lwir_range = lw[0], (lw[1], lw[2])
        self.mwir, self.mwir_range = (mw[0], (mw[1], mw[2])) if mw else (None, None)
        self.confidence = confidence
        self.sources = [SRC[k] for k in sources.split(",")]
        self.note = note

    def for_wavelength(self, wavelength_um: float) -> Tuple[float, Tuple[float, float], str, bool]:
        """(value, (low, high), band label, fell_back) for a sensor wavelength.

        ``fell_back`` is True when the mid-wave was wanted but only a long-wave
        value exists, so the caller can say so.
        """
        if wavelength_um and MWIR_LOW <= wavelength_um < MWIR_HIGH:
            if self.mwir is not None:
                return self.mwir, self.mwir_range, "3-5 um", False
            return self.lwir, self.lwir_range, "8-14 um", True
        return self.lwir, self.lwir_range, "8-14 um", False


LIBRARY: List[Material] = [Material(r) for r in _RAW]
CATEGORIES: List[str] = sorted({m.category for m in LIBRARY})


def search(text: str = "", category: Optional[str] = None) -> List[Material]:
    """Materials whose name, category or note contains every word typed."""
    words = text.lower().split()
    out = []
    for m in LIBRARY:
        if category and m.category != category:
            continue
        hay = " ".join((m.name, m.category, m.note)).lower()
        if all(w in hay for w in words):
            out.append(m)
    return out


def validate() -> List[str]:
    """Self-check used by the tests; returns a list of problems."""
    problems = []
    for m in LIBRARY:
        for label, v, rng in (("lwir", m.lwir, m.lwir_range), ("mwir", m.mwir, m.mwir_range)):
            if v is None:
                continue
            if not (0.0 < v <= 1.0):
                problems.append("{} {} outside (0, 1]".format(m.name, label))
            if not (rng[0] <= v <= rng[1]) or rng[1] > 1.0:
                problems.append("{} {} value outside its own range".format(m.name, label))
    names = [m.name for m in LIBRARY]
    if len(names) != len(set(names)):
        problems.append("duplicate names")
    return problems
