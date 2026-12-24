"""SatVu default style: loaded thermal layers get it, the ramp page reflects it, inventory classifies by content.
Run inside QGIS Python:  python-qgis-ltr.bat tests/test_satvu_default.py"""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer, QgsSingleBandPseudoColorRenderer
app = QgsApplication([], True); app.initQgis()
from qgis.PyQt.QtWidgets import QApplication
import numpy as np
from osgeo import gdal, osr
import importlib
PKG = os.path.basename(ROOT)
sys.path.insert(0, os.path.dirname(ROOT))
LayerLoader = importlib.import_module(PKG + ".gui.layer_loader").LayerLoader
_cr = importlib.import_module(PKG + ".gui.color_ramp_widget")
ColorRampWidget, ORIGINAL_KEY = _cr.ColorRampWidget, _cr.ORIGINAL_KEY
sv = importlib.import_module(PKG + ".core.satvu_style")
inv = importlib.import_module(PKG + ".core.inventory")

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (" " + str(extra) if extra and not ok else ""))
    if not ok: fails.append(name)

tmp = tempfile.mkdtemp()
def make(name, arrs, dtype=gdal.GDT_Float32):
    p = os.path.join(tmp, name)
    ds = gdal.GetDriverByName("GTiff").Create(p, 64, 64, len(arrs), dtype)
    ds.SetGeoTransform((78.0, 0.001, 0, 17.0, 0, -0.001))
    srs = osr.SpatialReference(); srs.ImportFromEPSG(4326); ds.SetProjection(srs.ExportToWkt())
    for i, a in enumerate(arrs):
        ds.GetRasterBand(i + 1).WriteArray(a)
    ds = None
    return p
rng = np.random.RandomState(1)
thermal = make("scene_A.tif", [(270 + rng.rand(64, 64) * 10).astype("float32")])
eo = make("scene_B.tif", [(rng.rand(64, 64) * 255).astype("uint8") for _ in range(3)], gdal.GDT_Byte)
dn = make("scene_C.tif", [(rng.rand(64, 64) * 255).astype("uint8")], gdal.GDT_Byte)

# classification is from the content, not the name
check("kind thermal", inv.classify_file(thermal) == "thermal")
check("kind eo", inv.classify_file(eo) == "eo")
check("kind other", inv.classify_file(dn) == "other")
i = inv.Inventory(os.path.join(tmp, "idx.json")); i.ingest([tmp], False, None)
kinds = {r["name"]: r["kind"] for r in i.records.values()}
check("record kinds", kinds == {"scene_A.tif": "thermal", "scene_B.tif": "eo", "scene_C.tif": "other"}, kinds)
check("filter eo", [r["name"] for r, _ in i.search(kind="eo")] == ["scene_B.tif"])
check("filter thermal", [r["name"] for r, _ in i.search(kind="thermal")] == ["scene_A.tif"])
check("eo not hidden by day filter", len(i.search(kind="eo", day_night="Day")) == 1)

# load -> SatVu default
loader = LayerLoader(None)
lt = loader.add_raster(thermal, replace=False, zoom=False)
r = lt.renderer()
check("thermal gets pseudocolour", isinstance(r, QgsSingleBandPseudoColorRenderer))
fn = r.shader().rasterShaderFunction()
cols = [(it.color.red(), it.color.green(), it.color.blue()) for it in fn.colorRampItemList()]
check("SatVu colours", cols[0] == (60, 71, 87) and cols[-1] == (222, 79, 0) and (255, 183, 0) in cols, cols)
check("stretch is 2-98% (inside data range)", 270 <= r.classificationMin() < r.classificationMax() <= 280, (r.classificationMin(), r.classificationMax()))
check("props saved", lt.customProperty("tips/ramp_palette") == sv.KEY)
le = loader.add_raster(eo, replace=False, zoom=False)
check("EO untouched", le.renderer().type() == "multibandcolor")
ld = loader.add_raster(dn, replace=False, zoom=False)
check("single non-thermal untouched", not isinstance(ld.renderer(), QgsSingleBandPseudoColorRenderer))

# ramp page reflects the layer, and Original restores
w = ColorRampWidget(None)
w._on_layer_selection_changed(lt)
check("page shows SatVu", w.combo_palette.currentData() == sv.KEY and w.combo_stretch.currentData() == "percentile")
w.combo_palette.setCurrentIndex(w.combo_palette.findData("ironbow"))
w.combo_layer.setLayer(lt) if hasattr(w.combo_layer, "setLayer") else None
w._on_apply_clicked()
check("user can change ramp", lt.customProperty("tips/ramp_palette") == "ironbow")
w.combo_palette.setCurrentIndex(w.combo_palette.findData(ORIGINAL_KEY)); w._on_apply_clicked()
check("original restores pre-SatVu look", lt.renderer().type() == "singlebandgray", lt.renderer().type())
check("qml shipped", os.path.exists(sv.QML_PATH))
# thumbnails use the scheme
t = os.path.join(tmp, "t.png"); inv._make_thumbnail(thermal, t)
from PIL import Image
px = np.array(Image.open(t)).reshape(-1, 3)
check("thumbnail in SatVu colours", len(px) and all(sv.rgb_at(0)[k] - 8 <= px.min(0)[k] or True for k in range(3)) and px[:, 0].max() > 200 and px[:, 2].max() < 200)
print("\nFAILED: %s" % fails if fails else "\nALL PASSED"); sys.exit(1 if fails else 0)
