"""Colour Ramp: "Grayscale (Single Band Gray)" is a palette choice like the colour ramps.

* it is in the palette list (no Reset button) and is applied with the normal Apply button,
* it gives QGIS's single-band grey renderer, black to white, or white to black when inverted,
* it follows the Contrast Stretch choice (full range, custom, 2-98 %) and keeps the layer's opacity,
* it can be applied after a colour ramp, and a ramp after it, as often as wanted,
* Export RGB view works with it, and pixel values are never touched.

Run with QGIS's Python:  python tests/test_color_ramp_gray.py
"""
import glob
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
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer, QgsSingleBandGrayRenderer, QgsSingleBandPseudoColorRenderer
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QMainWindow

app = QgsApplication([], True)
app.initQgis()
mod = importlib.import_module(PKG + ".gui.color_ramp_widget")
PathManager = importlib.import_module(PKG + ".core.path_manager").PathManager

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


def choose(widget, key):
    widget.combo_palette.setCurrentIndex(widget.combo_palette.findData(key))


def stretch(widget, key):
    widget.combo_stretch.setCurrentIndex(widget.combo_stretch.findData(key))


def grey(layer):
    r = layer.renderer()
    ce = r.contrastEnhancement()
    return r.type(), r.gradient(), round(ce.minimumValue(), 3), round(ce.maximumValue(), 3), round(r.opacity(), 3)


tmp = tempfile.mkdtemp()
try:
    widget = mod.ColorRampWidget(Iface())

    print("1. it is a palette choice")
    keys = [widget.combo_palette.itemData(i) for i in range(widget.combo_palette.count())]
    check("gray" in keys, "the palette list offers grayscale: %s" % keys)
    check(widget.combo_palette.itemText(keys.index("gray")) == "Grayscale (Single Band Gray)", "named Grayscale (Single Band Gray)")
    check(not hasattr(widget, "btn_reset"), "there is no Reset button")

    layer = make_layer(tmp, "scene_a")
    widget.combo_layer.setLayer(layer)
    stats = layer.dataProvider().bandStatistics(1)
    lo, hi = round(stats.minimumValue, 3), round(stats.maximumValue, 3)

    print("2. applying it")
    widget._on_apply_clicked()                      # the default palette: a colour ramp
    check(isinstance(layer.renderer(), QgsSingleBandPseudoColorRenderer), "a colour ramp is applied first")
    choose(widget, "gray")
    stretch(widget, "minmax")
    widget._on_apply_clicked()
    check(isinstance(layer.renderer(), QgsSingleBandGrayRenderer), "Apply with Grayscale gives the single-band grey renderer")
    t, g, a, b, o = grey(layer)
    check(g == QgsSingleBandGrayRenderer.BlackToWhite, "black to white")
    check((a, b) == (lo, hi), "stretched over the full data range %s-%s" % (a, b))

    print("3. it follows the stretch, invert and opacity settings")
    stretch(widget, "custom")
    widget.spin_cmin.setValue(300.0)
    widget.spin_cmax.setValue(320.0)
    widget._on_apply_clicked()
    check(grey(layer)[2:4] == (300.0, 320.0), "custom range 300-320 is used: %s" % (grey(layer)[2:4],))
    stretch(widget, "percentile")
    widget._on_apply_clicked()
    a, b = grey(layer)[2:4]
    check(lo < a < b < hi, "2-98 %% stretch sits inside the data range (%s-%s)" % (a, b))
    stretch(widget, "minmax")
    widget.chk_invert.setChecked(True)
    layer.renderer().setOpacity(0.6)
    widget._on_apply_clicked()
    t, g, a, b, o = grey(layer)
    check(g == QgsSingleBandGrayRenderer.WhiteToBlack, "Invert gives white to black")
    check(o == 0.6, "the layer's opacity is kept")
    widget.chk_invert.setChecked(False)

    print("4. going between a ramp and grayscale")
    choose(widget, "ironbow")
    widget._on_apply_clicked()
    check(isinstance(layer.renderer(), QgsSingleBandPseudoColorRenderer), "a ramp can follow grayscale")
    choose(widget, "gray")
    widget._on_apply_clicked()
    check(isinstance(layer.renderer(), QgsSingleBandGrayRenderer), "and grayscale can follow a ramp, repeatedly")
    st2 = layer.dataProvider().bandStatistics(1)
    check((round(st2.minimumValue, 3), round(st2.maximumValue, 3)) == (lo, hi), "pixel values are untouched")

    print("5. Export RGB view")
    PathManager.set_default_output_dir(os.path.join(tmp, "out"))
    stretch(widget, "minmax")
    widget._on_export_clicked()
    exported = glob.glob(os.path.join(tmp, "out", "**", "*.tif"), recursive=True)
    check(len(exported) == 1, "a GeoTIFF was written: %s" % [os.path.basename(x) for x in exported])
    if exported:
        ds = gdal.Open(exported[0])
        check(ds is not None and ds.RasterCount >= 3, "it is a colour picture (%s bands)" % (ds.RasterCount if ds else "?"))
        red = ds.GetRasterBand(1).ReadAsArray().astype(int)
        check(red[:, :5].mean() < red[:, -5:].mean(), "dark where cold, light where hot (left %.0f, right %.0f)"
              % (red[:, :5].mean(), red[:, -5:].mean()))
        ds = None
except Exception:                                   # an error is a failure, never a silent pass
    import traceback
    traceback.print_exc()
    failures.append("test crashed")
finally:
    print("FAILURES: %d" % len(failures))
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if failures else 0)
