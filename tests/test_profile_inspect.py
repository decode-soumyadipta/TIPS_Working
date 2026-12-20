"""Front 'Draw Thermal Profile' tool: read-only inspector, no threshold controls."""
import os, sys, importlib, math, tempfile, csv
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pkg = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import QgsApplication, QgsPointXY
app = QgsApplication([], False); app.initQgis()
from qgis.PyQt.QtWidgets import QPushButton, QDoubleSpinBox, QLabel

ti = importlib.import_module(pkg + ".gui.thermal_inspect")
tp = importlib.import_module(pkg + ".gui.thermal_profile_tool")
FAIL = []
def check(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: FAIL.append(m)

nan = float("nan")
d = [0, 10, 20, 30, 40, 50]
v = [20.0, 22.0, nan, 30.0, 26.0, 24.0]
s = ti.profile_stats(d, v)
check(s["n_valid"] == 5 and s["n_gap"] == 1, "gaps counted")
check(s["min"] == 20.0 and s["max"] == 30.0 and s["d_max"] == 30, "min/max and where")
check(abs(s["mean"] - 24.4) < 1e-9, "mean ignores gaps")
check(abs(s["std"] - (sum((x - 24.4) ** 2 for x in (20, 22, 30, 26, 24)) / 5) ** .5) < 1e-9, "std")
check(abs(s["max_gradient"] - 0.4) < 1e-9, "steepest change never bridges a gap (30->26 over 10 m)")
check(s["length"] == 50, "length")
e = ti.profile_stats([0, 1], [nan, nan])
check(e["n_valid"] == 0 and math.isnan(e["mean"]), "all-gap profile does not crash")

pts = [QgsPointXY(i, 0) for i in range(6)]
dlg = ti.ThermalInspectDialog(d, v, "°C", canvas=None, map_points=pts, layer_name="x")
texts = " ".join(l.text() for l in dlg.findChildren(QLabel)).lower()
check(not dlg.findChildren(QDoubleSpinBox), "no k / threshold spin box")
btn = [b.text().lower() for b in dlg.findChildren(QPushButton)]
check(not any("apply" in t or "mask" in t for t in btn), "no 'Apply to Activity Mask' button")
check("sigma" not in texts and "multiplier" not in texts and "cutoff" not in texts, "no threshold wording")
check(not hasattr(dlg.plot, "_threshold_y"), "canvas has no threshold line")
dlg.plot.on_hover(3)
check("30.00 °C" in dlg.readout.text() and "30.0 m" in dlg.readout.text(), "hover read-out")
dlg.plot.on_hover(2)
check("no data" in dlg.readout.text(), "hover on a gap says no data")
out = os.path.join(tempfile.mkdtemp(), "p.csv")
check(dlg.save_csv(out) == out, "csv saved")
rows = list(csv.reader(open(out)))
check(rows[0] == ["distance_m", "value", "x", "y"] and rows[3][1] == "" and len(rows) == 7, "csv has header, empty cell for gap")
check("20.0" in dlg.copy_values(), "copy values")
png = dlg.save_png(os.path.join(os.path.dirname(out), "p.png"))
check(os.path.getsize(png) > 1000, "png saved")
dlg.plot.resize(600, 300); dlg.plot.grab()

# Activity Mask profile keeps its threshold behaviour
am = tp.ThermalProfileDialog([0, 1, 2, 3], [1., 2., 3., 4.], 2.5, 1.1, "K")
check(am.findChildren(QDoubleSpinBox), "activity-mask dialog still has k spin")
check(any("apply" in b.text().lower() for b in am.findChildren(QPushButton)), "activity-mask dialog still has Apply")
check(issubclass(ti.ThermalInspectTool, tp.ThermalProfileMapTool), "same sampling as before")

print("FAILURES:", len(FAIL))
sys.stdout.flush(); os._exit(1 if FAIL else 0)
