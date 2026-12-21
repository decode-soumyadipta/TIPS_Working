"""Colour Ramp > Reset: takes the ramp off and brings back the greyscale the layer had before.

* the layer's own previous look is restored exactly (its stretch limits and opacity included),
* applying a ramp twice still resets to the look from before the first ramp,
* with no memory of the old look (ramp applied in an earlier session) it falls back to plain
  black-to-white greyscale over the data range, keeping the opacity,
* a layer that has no ramp is left alone, and pixel values are never touched.

Run with QGIS's Python:  python tests/test_color_ramp_reset.py
"""
import importlib
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from osgeo import gdal, osr
from qgis.core import (QgsApplication, QgsContrastEnhancement, QgsProject, QgsRasterLayer,
                       QgsSingleBandGrayRenderer, QgsSingleBandPseudoColorRenderer)
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QMainWindow

app = QgsApplication([], True)
app.initQgis()
mod = importlib.import_module(PKG + ".gui.color_ramp_widget")

failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


class Iface:
    def __init__(self):
        self._canvas, self._win = QgsMapCanvas(), QMainWindow()
    def mapCanvas(self): return self._canvas
    def mainWindow(self): return self._win
    def messageBar(self):
        class M:
            def pushSuccess(self, *a): pass
            def pushWarning(self, *a): pass
        return M()
    def __getattr__(self, n): return lambda *a, **k: None


def make_layer(tmp, name, lo=290.0, hi=330.0):
    y, x = np.mgrid[0:60, 0:80]
    data = (lo + (hi - lo) * (x / 79.0)).astype("float32")
    path = os.path.join(tmp, name + ".tif")
    ds = gdal.GetDriverByName("GTiff").Create(path, 80, 60, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((500000, 30, 0, 3000000, 0, -30))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32644)
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(data)
    ds = None
    layer = QgsRasterLayer(path, name)
    assert layer.isValid()
    QgsProject.instance().addMapLayer(layer)
    return layer


def grey_state(layer):
    r = layer.renderer()
    ce = r.contrastEnhancement() if isinstance(r, QgsSingleBandGrayRenderer) else None
    return (r.type(), round(r.opacity(), 3),
            round(ce.minimumValue(), 3) if ce else None, round(ce.maximumValue(), 3) if ce else None)


tmp = tempfile.mkdtemp()
try:
    widget = mod.ColorRampWidget(Iface())

    print("1. the layer's own greyscale comes back")
    a = make_layer(tmp, "scene_a")
    widget.combo_layer.setLayer(a)
    before = grey_state(a)
    check(before[0] == "singlebandgray", "a new thermal layer starts as greyscale (%s)" % (before,))
    stats_before = a.dataProvider().bandStatistics(1)
    widget._on_apply_clicked()
    check(isinstance(a.renderer(), QgsSingleBandPseudoColorRenderer), "Apply colours the layer")
    widget.btn_reset.click()
    check(grey_state(a) == before, "Reset restores the same greyscale: %s" % (grey_state(a),))
    stats_after = a.dataProvider().bandStatistics(1)
    check((stats_before.minimumValue, stats_before.maximumValue) == (stats_after.minimumValue, stats_after.maximumValue),
          "pixel values are untouched")

    print("2. a greyscale the user had tuned")
    b = make_layer(tmp, "scene_b")
    widget.combo_layer.setLayer(b)
    r = b.renderer()
    ce = QgsContrastEnhancement(b.dataProvider().dataType(1))
    ce.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum, True)
    ce.setMinimumValue(300.0)
    ce.setMaximumValue(320.0)
    r.setContrastEnhancement(ce)
    r.setOpacity(0.6)
    tuned = grey_state(b)
    widget._on_apply_clicked()
    widget.btn_reset.click()
    check(grey_state(b) == tuned and tuned[2:] == (300.0, 320.0) and tuned[1] == 0.6,
          "the user's stretch 300-320 and 60 %% opacity come back: %s" % (grey_state(b),))

    print("3. applying twice")
    c = make_layer(tmp, "scene_c")
    widget.combo_layer.setLayer(c)
    original_c = grey_state(c)
    widget.combo_palette.setCurrentIndex(1)
    widget._on_apply_clicked()
    widget.combo_palette.setCurrentIndex(2)
    widget._on_apply_clicked()
    widget.btn_reset.click()
    check(grey_state(c) == original_c, "after two ramps, Reset goes back to before the first one")
    widget._on_apply_clicked()
    widget.btn_reset.click()
    check(grey_state(c) == original_c, "apply and reset can be repeated")

    print("4. no memory of the old look (ramp applied in an earlier session)")
    d = make_layer(tmp, "scene_d", 280.0, 340.0)
    widget.combo_layer.setLayer(d)
    widget._on_apply_clicked()
    d_ramp_opacity = 0.7
    d.renderer().setOpacity(d_ramp_opacity)
    fresh = mod.ColorRampWidget(Iface())            # a new session knows nothing about the old look
    fresh.combo_layer.setLayer(d)
    fresh.btn_reset.click()
    st = grey_state(d)
    check(st[0] == "singlebandgray", "falls back to a greyscale renderer")
    check(st[2:] == (280.0, 340.0), "over the data range: %s" % (st[2:],))
    check(st[1] == d_ramp_opacity, "keeping the opacity")
    check(d.renderer().gradient() == QgsSingleBandGrayRenderer.BlackToWhite, "black to white")

    print("5. nothing to reset")
    e = make_layer(tmp, "scene_e")
    fresh.combo_layer.setLayer(e)
    untouched = grey_state(e)
    fresh.btn_reset.click()
    check(grey_state(e) == untouched, "a layer without a ramp is left as it is")

    print("6. housekeeping")
    check("greyscale" in widget.btn_reset.toolTip().lower(), "the button explains itself")
    widget.set_enabled(False)
    check(not widget.btn_reset.isEnabled(), "disabled with the other buttons")
    widget.set_enabled(True)
    a_id = a.id()                                    # the layer object is gone once removed
    check(a_id in widget._originals, "the old look is remembered while the layer exists")
    QgsProject.instance().removeMapLayer(a_id)
    check(a_id not in widget._originals, "and forgotten when the layer is removed")
except Exception:                                   # an error is a failure, never a silent pass
    import traceback
    traceback.print_exc()
    failures.append("test crashed")
finally:
    print("FAILURES: %d" % len(failures))
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if failures else 0)
