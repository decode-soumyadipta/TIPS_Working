"""Colour Ramp: "Original (as loaded)" puts the layer back to the look it had before any ramp.

* it is a palette choice, applied with the normal Apply button (no Reset button, no grayscale choice),
* it restores the layer's own look exactly (a tuned grey stretch and opacity, or a ramp it was loaded with),
* after several ramps in a row it still goes back to before the first one,
* the old look is kept on the layer, so it works from a new session and after saving and reopening the project,
* a ramp applied by an older version (nothing remembered) falls back to QGIS's default look for the file,
* a layer that was never coloured is left exactly as it is, and pixel values are never touched.

Run with QGIS's Python:  python tests/test_color_ramp_original.py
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
    def layerTreeView(self):
        class T:
            def refreshLayerSymbology(self, *a): pass
        return T()
    def __getattr__(self, n): return lambda *a, **k: None


def write_tif(tmp, name, lo=290.0, hi=330.0):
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
    return path


def make_layer(tmp, name, **kw):
    layer = QgsRasterLayer(write_tif(tmp, name, **kw), name)
    assert layer.isValid()
    QgsProject.instance().addMapLayer(layer)
    return layer


def choose(widget, key):
    widget.combo_palette.setCurrentIndex(widget.combo_palette.findData(key))


def look(layer):
    """Everything about the display that "original" has to bring back."""
    r = layer.renderer()
    if isinstance(r, QgsSingleBandGrayRenderer):
        ce = r.contrastEnhancement()
        return ("gray", r.gradient(), round(r.opacity(), 3), round(ce.minimumValue(), 3), round(ce.maximumValue(), 3))
    if isinstance(r, QgsSingleBandPseudoColorRenderer):
        fn = r.shader().rasterShaderFunction()
        return ("pseudo", round(r.opacity(), 3), round(r.classificationMin(), 3), round(r.classificationMax(), 3),
                tuple(i.color.name() for i in fn.colorRampItemList()))
    return (r.type(),)


def ramp(widget, key="vibgyor"):
    choose(widget, key)
    widget._on_apply_clicked()


def original(widget):
    choose(widget, "original")
    widget._on_apply_clicked()


tmp = tempfile.mkdtemp()
try:
    widget = mod.ColorRampWidget(Iface())

    print("1. it is a palette choice")
    keys = [widget.combo_palette.itemData(i) for i in range(widget.combo_palette.count())]
    check(keys[-1] == "original" and widget.combo_palette.itemText(len(keys) - 1) == "Original (as loaded)",
          "the palette list ends with 'Original (as loaded)': %s" % keys)
    check("gray" not in keys, "there is no grayscale entry")
    check(not hasattr(widget, "btn_reset"), "there is no Reset button")

    print("2. the layer's own greyscale comes back")
    a = make_layer(tmp, "scene_a")
    widget.combo_layer.setLayer(a)
    before = look(a)
    stats = a.dataProvider().bandStatistics(1)
    ramp(widget)
    check(look(a)[0] == "pseudo", "a ramp is applied")
    original(widget)
    check(look(a) == before and before[0] == "gray", "Original restores the same greyscale: %s" % (look(a),))
    st2 = a.dataProvider().bandStatistics(1)
    check((stats.minimumValue, stats.maximumValue) == (st2.minimumValue, st2.maximumValue), "pixel values are untouched")

    print("3. a look the user had tuned")
    b = make_layer(tmp, "scene_b")
    widget.combo_layer.setLayer(b)
    r = b.renderer()
    ce = QgsContrastEnhancement(b.dataProvider().dataType(1))
    ce.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum, True)
    ce.setMinimumValue(300.0)
    ce.setMaximumValue(320.0)
    r.setContrastEnhancement(ce)
    r.setOpacity(0.6)
    tuned = look(b)
    ramp(widget, "ironbow")
    original(widget)
    check(look(b) == tuned and tuned[2:] == (0.6, 300.0, 320.0), "stretch 300-320 and 60 %% opacity come back: %s" % (look(b),))

    print("4. several ramps in a row")
    c = make_layer(tmp, "scene_c")
    widget.combo_layer.setLayer(c)
    original_c = look(c)
    for key in ("vibgyor", "ironbow", "magma"):
        ramp(widget, key)
    original(widget)
    check(look(c) == original_c, "after three ramps, Original goes back to before the first")
    ramp(widget, "inferno")
    original(widget)
    check(look(c) == original_c, "and it can be repeated")

    print("5. a layer that was loaded with its own ramp")
    d = make_layer(tmp, "scene_d")
    widget.combo_layer.setLayer(d)
    ramp(widget, "magma")                                    # stands in for a TIPS result loaded with a palette
    loaded_with = look(d)
    d.setCustomProperty(mod.ORIGINAL_PROP, "")                # forget, as if this were the first time TIPS saw it
    ramp(widget, "white_hot")
    original(widget)
    check(look(d) == loaded_with and loaded_with[0] == "pseudo", "a pseudocolour look it started with comes back, not plain grey")

    print("6. a new session, and a saved project")
    e = make_layer(tmp, "scene_e")
    widget.combo_layer.setLayer(e)
    original_e = look(e)
    ramp(widget)
    fresh = mod.ColorRampWidget(Iface())                      # a new session has no memory of its own
    fresh.combo_layer.setLayer(e)
    original(fresh)
    check(look(e) == original_e, "a new widget restores it: the old look is stored on the layer")
    ramp(fresh, "ironbow")
    project = os.path.join(tmp, "p.qgz")
    check(QgsProject.instance().write(project), "project saved with the ramp applied")
    QgsProject.instance().clear()
    check(QgsProject.instance().read(project), "project reopened")
    reopened = QgsProject.instance().mapLayersByName("scene_e")[0]
    third = mod.ColorRampWidget(Iface())
    third.combo_layer.setLayer(reopened)
    original(third)
    check(look(reopened) == original_e, "after reopening the project, Original still restores it: %s" % (look(reopened),))

    print("7. ramp from an older version, nothing remembered")
    f = make_layer(tmp, "scene_f")
    widget.combo_layer.setLayer(f)
    ramp(widget)
    f.setCustomProperty(mod.ORIGINAL_PROP, "")
    default_look = look(QgsRasterLayer(f.source(), "x"))
    original(widget)
    check(look(f) == default_look, "falls back to QGIS's default look for the file: %s" % (look(f),))

    print("8. nothing to undo")
    g = make_layer(tmp, "scene_g")
    widget.combo_layer.setLayer(g)
    g.renderer().setOpacity(0.4)
    untouched = look(g)
    original(widget)
    check(look(g) == untouched, "a layer that was never coloured is left exactly as it is")

    print("9. the controls")
    choose(widget, "original")
    check(not widget.combo_stretch.isEnabled() and not widget.chk_invert.isEnabled() and not widget.btn_export.isEnabled(),
          "stretch, invert and export are switched off for Original")
    choose(widget, "vibgyor")
    check(widget.combo_stretch.isEnabled() and widget.chk_invert.isEnabled() and widget.btn_export.isEnabled(),
          "and back on for a colour ramp")
except Exception:                                   # an error is a failure, never a silent pass
    import traceback
    traceback.print_exc()
    failures.append("test crashed")
finally:
    print("FAILURES: %d" % len(failures))
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if failures else 0)
