"""
SatVu default colour scheme for thermal images.

Taken from the style file the provider supplies (``assets/styles/SatVu_QGIS_ColourStyle.qml``, a copy of
which ships inside the plugin), so nothing depends on that file being present on the machine:
a four-colour ramp, slate -> pale blue -> amber -> orange, interpolated, stretched to the 2 % - 98 %
cumulative cut of the image.
"""
import os

KEY = "satvu"
LABEL = "SatVu Default"

#: (position 0..1, (r, g, b)) - the stops of the ramp in the style file.
STOPS = [
    (0.000, (60, 71, 87)),
    (0.333, (118, 159, 173)),
    (0.666, (255, 183, 0)),
    (1.000, (222, 79, 0)),
]
CUT_LOW, CUT_HIGH = 0.02, 0.98          # cumulative cut used by the style file
STRETCH = "percentile"                   # the matching "Contrast Stretch" choice

#: The provider's style file, kept inside the plugin.
QML_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "assets", "styles", "SatVu_QGIS_ColourStyle.qml")


def rgb_at(t):
    """Colour of the ramp at position ``t`` (0..1) as an (r, g, b) tuple."""
    t = min(1.0, max(0.0, float(t)))
    for (a, ca), (b, cb) in zip(STOPS, STOPS[1:]):
        if t <= b:
            f = 0.0 if b == a else (t - a) / (b - a)
            return tuple(int(round(ca[i] + (cb[i] - ca[i]) * f)) for i in range(3))
    return STOPS[-1][1]
