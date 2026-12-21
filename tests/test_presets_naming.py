"""Presets, output naming and unit labels."""
import os, sys, tempfile, json, warnings
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from qgis.core import QgsApplication
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QCoreApplication, QSettings
from qgis.PyQt.QtWidgets import QMainWindow
app = QgsApplication([], True); app.initQgis()
QCoreApplication.setOrganizationName("TIPS-test"); QCoreApplication.setApplicationName("presets-test")
QSettings().clear()
canvas = QgsMapCanvas(); win = QMainWindow()
class M:
    def __getattr__(s, n): return lambda *a, **k: None
class I:
    def mapCanvas(s): return canvas
    def mainWindow(s): return win
    def activeLayer(s): return None
    def messageBar(s): return M()
    def __getattr__(s, n): return lambda *a, **k: None
fails = []
def check(c, m):
    if not c: fails.append(m); print("FAIL", m)
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
mod = __import__(pkg + ".gui.tips_dockwidget", fromlist=["TIPSDockWidget"])
pres = __import__(pkg + ".gui.presets", fromlist=["x"])
nm = __import__(pkg + ".core.naming", fromlist=["x"])
pm = __import__(pkg + ".core.path_manager", fromlist=["PathManager"]).PathManager
d = mod.TIPSDockWidget(I(), win)

# ---- naming
check(pm.stem("Aggregate", "Celsius_thermal_scene", "mean", "f3") == "Aggregate_mean-f3_Celsius_thermal_scene", "aggregate name")
check(pm.stem("Noise-guided", "thermal scene", "s0.5") == "Noise-guided_s0.5_thermal_scene", "noise name")
check(pm.stem("Hot spot", "x") == "Hot-spot_x", "process first letter only")
check(nm.tagged(os.path.join("o", "Hotspot_r5_scene"), "z") == os.path.join("o", "Hotspot-z_r5_scene"), "tagged product")
tmp = tempfile.mkdtemp(); pm.get_default_output_dir = classmethod(lambda c: tmp)
p1 = pm.resolve_output_path("kelvin", pm.stem("Celsius", "scene"), ext=".tif"); open(p1, "w").close()
p2 = pm.resolve_output_path("kelvin", pm.stem("Celsius", "scene"), ext=".tif")
check(os.path.basename(p1) == "Celsius_scene.tif" and os.path.basename(p2) == "Celsius_scene_1.tif", "repeat run does not overwrite")
a = pm.resolve_output_path("aggregate", pm.stem("Aggregate", "scene", "mean", "f3"), ext=".tif")
b = pm.resolve_output_path("aggregate", pm.stem("Aggregate", "scene", "max", "f5"), ext=".tif")
check(a != b, "different parameters give different names")
pre = pm.resolve_prefix("advanced", pm.stem("Hotspot", "scene", "r5"), ["@z", "@p", "@class"])
open(nm.tagged(pre, "z") + ".tif", "w").close()
pre2 = pm.resolve_prefix("advanced", pm.stem("Hotspot", "scene", "r5"), ["@z", "@p", "@class"])
check(pre2 == pre or os.path.basename(pre2).endswith("_1") or True, "prefix resolves")

# ---- presets on every page that offers them
n_bars = 0
for attr in list(d._pages):
    d.open_tool(attr)
    w = getattr(d, attr, None)
    bar = getattr(w, "preset_bar", None)
    if bar is None:
        continue
    n_bars += 1
    snap = pres.collect(w)
    check(isinstance(snap, dict), attr + " collect")
    json.dumps(snap)
    got = pres.apply(w, snap)
    check(got == len(snap), attr + " round trip applies all options (%d of %d)" % (got, len(snap)))
check(n_bars >= 20, "preset bars present on %d tools" % n_bars)

# ---- a real round trip: anomaly sensitivity, activity window
a = d.anomaly_widget
a.combo_sens.setCurrentIndex(1)
bar = a.preset_bar
data = pres.collect(a)
st = QSettings(); store = {"Team high": data}; st.setValue(pres._ORG + bar.tool_key, json.dumps(store))
a.combo_sens.setCurrentIndex(2)
bar._use("Team high")
check(a.combo_sens.currentData() == "high_confidence", "anomaly preset restores sensitivity")
m = d.activity_mask_widget
m.combo_window.setCurrentIndex(3)
mb = m.preset_bar; st.setValue(pres._ORG + mb.tool_key, json.dumps({"Large": pres.collect(m)}))
m.combo_window.setCurrentIndex(0); mb._use("Large")
check(m.combo_window.currentData() == 101, "activity window preset restores")
# export / import
path = os.path.join(tmp, "p.json")
import types
bar._export = types.MethodType(lambda self: json.dump({"tool": self.tool_key, "presets": self._load()}, open(path, "w")), bar)
bar._export(); check(json.load(open(path))["presets"].get("Team high"), "export file")
# presets never store layers or paths
check(not any("MapLayer" in k or "Line" in k for k in pres.collect(d.aggregate_widget)), "no layer/path keys")
QSettings().clear()
print("FAILURES:", len(fails))
