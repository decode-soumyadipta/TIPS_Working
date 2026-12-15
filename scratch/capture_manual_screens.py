import os, sys, json
sys.path.insert(0, r"C:\Users\ISLab\Desktop")

OUT = r"C:\Users\ISLab\Desktop\TIPS\docs\manual\img"
os.makedirs(OUT, exist_ok=True)

from qgis.core import QgsApplication, QgsProject, QgsRasterLayer, QgsCoordinateReferenceSystem
app = QgsApplication([], True)
app.initQgis()

from qgis.PyQt.QtCore import Qt, QSize
from qgis.PyQt.QtWidgets import (QFormLayout, QLabel, QAbstractButton, QCheckBox, QComboBox,
                                 QAbstractSpinBox, QLineEdit, QWidget, QGroupBox, QScrollArea)
from qgis.testing.mocked import get_iface
import numpy as np
from osgeo import gdal, osr

# Clean output directory
from TIPS.core.path_manager import PathManager
PathManager.set_default_output_dir(r"C:\Users\ISLab\Documents\TIPS_Outputs")

# Synthetic thermal scene so raster pickers show a real layer
tif = os.path.join(os.environ["TEMP"], "Thermal_Scene_2026-10-14.tif")
if not os.path.exists(tif):
    y, x = np.mgrid[0:256, 0:256]
    data = (295 + 8 * np.sin(x / 30.0) + 25 * np.exp(-((x - 160) ** 2 + (y - 90) ** 2) / 300.0)).astype("float32")
    ds = gdal.GetDriverByName("GTiff").Create(tif, 256, 256, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((77.50, 0.0002, 0, 23.20, 0, -0.0002))
    s = osr.SpatialReference()
    s.ImportFromEPSG(4326)
    ds.SetProjection(s.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(data)
    ds = None

lyr = QgsRasterLayer(tif, "Thermal_Scene_2026-10-14")
QgsProject.instance().addMapLayer(lyr)
QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))

iface = get_iface()
from TIPS.gui import tips_dockwidget as td
dock = td.TIPSDockWidget(iface)
dock.setAttribute(Qt.WA_DontShowOnScreen, True)
dock.resize(440, 960)
dock.show()
app.processEvents()

# Capture Home
dock.stack.setCurrentIndex(0)
app.processEvents()
dock.resize(440, 960)
app.processEvents()
dock.grab().save(os.path.join(OUT, "home.png"))
print("Captured home.png")

def text_of(w):
    for a in ("text", "currentText", "placeholderText"):
        try:
            v = getattr(w, a)()
            if v:
                return str(v)
        except Exception:
            pass
    return ""

def describe(w):
    out = []
    for c in [w] + w.findChildren(QWidget):
        if isinstance(c, (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QGroupBox)) or c.toolTip():
            d = {"type": type(c).__name__, "text": text_of(c) if not isinstance(c, QGroupBox) else c.title(),
                 "tip": c.toolTip()}
            if isinstance(c, QComboBox):
                d["items"] = [c.itemText(i) for i in range(min(c.count(), 25))]
            if isinstance(c, QAbstractSpinBox):
                try:
                    d["range"] = [c.minimum(), c.maximum(), c.value()]
                except Exception:
                    pass
            if d["text"] or d["tip"] or d.get("items"):
                out.append(d)
    return out

info = []
for group, tools in td.CATALOG:
    for title, attr in tools:
        w = getattr(dock, attr)
        page = dock._pages[attr]

        # Calculate full unclipped height
        w_hint = w.sizeHint().height()
        if w.layout():
            w_hint = max(w_hint, w.layout().sizeHint().height())
        # Account for tables or inner scrollable child widgets
        for ch in w.findChildren(QWidget):
            if type(ch).__name__ in ("QTableWidget", "QListWidget", "PlotWidget"):
                w_hint = max(w_hint, ch.y() + ch.height() + 80)

        # Height of page includes navigation bar (~36px) + separator + widget + margins
        total_h = max(w_hint + 55, 420)

        # Specific adjustments for large tools
        if attr == "draw_widget":
            total_h = max(total_h, 720)
        elif attr in ("layer_display_widget", "calculator_widget", "surface_widget"):
            total_h = max(total_h, 680)

        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        page.resize(440, total_h)
        dock.open_tool(attr)
        app.processEvents()

        page.resize(440, total_h)
        app.processEvents()

        # Save screenshot of page
        img_path = os.path.join(OUT, attr + ".png")
        page.grab().save(img_path)

        rows = []
        form = getattr(w, "form", None)
        if isinstance(form, QFormLayout):
            for r in range(form.rowCount()):
                li = form.itemAt(r, QFormLayout.LabelRole)
                fi = form.itemAt(r, QFormLayout.FieldRole) or form.itemAt(r, QFormLayout.SpanningRole)
                lab = li.widget() if li else None
                fw = fi.widget() if fi else None
                lt = lab.text() if isinstance(lab, QLabel) else (text_of(lab) if lab else "")
                rows.append({"label": lt, "type": type(fw).__name__ if fw else "",
                             "text": text_of(fw) if fw else "", "tip": fw.toolTip() if fw else "",
                             "children": describe(fw) if fw else []})

        info.append({
            "group": group, "title": title, "attr": attr, "cls": type(w).__name__,
            "module": type(w).__module__, "doc": (type(w).__doc__ or "").strip(),
            "rows": rows, "all": describe(w)
        })
        print(f"Captured {attr}.png (h={total_h})")

with open(os.path.join(os.path.dirname(OUT), "ui_dump.json"), "w", encoding="utf-8") as fh:
    json.dump(info, fh, indent=2)

print("All screenshots and UI dump finished cleanly!")
QgsApplication.exitQgis()
os._exit(0)

