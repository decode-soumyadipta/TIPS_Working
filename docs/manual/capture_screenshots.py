"""Takes the manual's screenshots from the running plugin (the real pages, in the real theme).

Run with QGIS's Python from the plugin folder, for example:
    "C:/Program Files/QGIS 3.16/bin/python-qgis-ltr.bat" docs/manual/capture_screenshots.py

Writes docs/manual/img/*.png and docs/manual/ui_dump.json. A small synthetic thermal scene is
created in the temp folder so the layer pickers show a real layer. Collapsed "Advanced settings"
sections are opened first, so each picture shows every option the manual describes.
"""
import os, sys, json
HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(os.path.dirname(HERE))
PKG = os.path.basename(PLUGIN_ROOT)
sys.path.insert(0, os.path.dirname(PLUGIN_ROOT))
OUT = os.path.join(HERE, "img")
os.makedirs(OUT, exist_ok=True)

from qgis.core import QgsApplication, QgsProject, QgsRasterLayer, QgsCoordinateReferenceSystem
app = QgsApplication([], True); app.initQgis()
from qgis.PyQt.QtCore import Qt, QSettings
from qgis.PyQt.QtWidgets import (QScrollArea, QPushButton, QFormLayout, QLabel, QAbstractButton, QComboBox, QAbstractSpinBox,
                                 QLineEdit, QWidget, QGroupBox, QPlainTextEdit)
from qgis.testing.mocked import get_iface
import numpy as np
from osgeo import gdal, osr

tif = os.path.join(os.environ["TEMP"], "Thermal_Scene_2026-10-14.tif")
if not os.path.exists(tif):
    y, x = np.mgrid[0:256, 0:256]
    data = (295 + 8 * np.sin(x / 30.0) + 25 * np.exp(-((x - 160) ** 2 + (y - 90) ** 2) / 300.0)).astype("float32")
    ds = gdal.GetDriverByName("GTiff").Create(tif, 256, 256, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((77.50, 0.0002, 0, 23.20, 0, -0.0002))
    s = osr.SpatialReference(); s.ImportFromEPSG(4326); ds.SetProjection(s.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(data); ds = None
lyr = QgsRasterLayer(tif, "Thermal_Scene_2026-10-14")
QgsProject.instance().addMapLayer(lyr)
QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))

iface = get_iface()
PathManager = __import__(PKG + ".core.path_manager", fromlist=["PathManager"]).PathManager
PathManager.set_default_output_dir(r"C:\TIPS_Output")
td = __import__(PKG + ".gui.tips_dockwidget", fromlist=["x"])
dock = td.TIPSDockWidget(iface)
dock.setAttribute(Qt.WA_DontShowOnScreen, True)
dock.resize(440, 900)
dock.show()
app.processEvents()


def grab(w, name, width=440):
    w.setAttribute(Qt.WA_DontShowOnScreen, True)
    w.show(); w.resize(width, 400); app.processEvents()
    h = max(w.sizeHint().height(), w.minimumSizeHint().height(), 200)
    w.resize(width, h); app.processEvents()
    # A tool page scrolls inside the panel: grow the page until its whole content is visible.
    for _ in range(3):
        grow = 0
        for sa in w.findChildren(QScrollArea):
            inner = sa.widget()
            if inner is not None:
                grow = max(grow, inner.sizeHint().height() - sa.viewport().height())
        if grow <= 0:
            break
        w.resize(width, w.height() + grow + 4); app.processEvents()
    w.grab().save(os.path.join(OUT, name + ".png"))


def text_of(w):
    for a in ("text", "currentText", "placeholderText", "toPlainText"):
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
        if isinstance(c, (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QGroupBox, QLabel)) or c.toolTip():
            if isinstance(c, QLabel) and not c.text().strip():
                continue
            d = {"type": type(c).__name__, "text": c.title() if isinstance(c, QGroupBox) else text_of(c),
                 "tip": c.toolTip()}
            if isinstance(c, QComboBox):
                d["items"] = [c.itemText(i) for i in range(min(c.count(), 30))]
            if isinstance(c, QAbstractSpinBox):
                try:
                    d["range"] = [c.minimum(), c.maximum(), c.value()]
                    d["suffix"] = c.suffix()
                except Exception:
                    pass
            if d["text"] or d["tip"] or d.get("items"):
                out.append(d)
    return out


# Overview shots: header + each main tab.
dock.main_tabs.setCurrentIndex(0); app.processEvents()
dock.grab().save(os.path.join(OUT, "tab_inventory.png"))
dock.main_tabs.setCurrentIndex(1); dock.stack.setCurrentIndex(0); app.processEvents()
dock.grab().save(os.path.join(OUT, "home.png"))
# A taller view of the whole navigator for the contents section.
dock.resize(440, 1500); app.processEvents()
dock.grab().save(os.path.join(OUT, "home_full.png"))
dock.resize(440, 900); app.processEvents()

# Insert data dialog.
try:
    dlg = td.InsertDataDialog(dock.inventory, dock)
    grab(dlg, "insert_data", 520)
    dlg.describe = describe(dlg)
    insert_info = describe(dlg)
    dlg.close()
except Exception as e:
    print("insert dialog fail", e); insert_info = []

# Inventory panel description.
inv_info = describe(dock.inventory_panel)

info = []
for group, tools in td.CATALOG:
    for title, attr in tools:
        w = getattr(dock, attr)
        rows = []
        form = getattr(w, "form", None)
        if isinstance(form, QFormLayout):
            for r in range(form.rowCount()):
                li = form.itemAt(r, QFormLayout.LabelRole)
                fi = form.itemAt(r, QFormLayout.FieldRole) or form.itemAt(r, QFormLayout.SpanningRole)
                lab = li.widget() if li else None
                fw = fi.widget() if fi else None
                lt = lab.text() if isinstance(lab, QLabel) else (text_of(lab) if lab else "")
                rows.append({"label": lt, "text": text_of(fw) if fw else "",
                             "tip": fw.toolTip() if fw else "",
                             "children": describe(fw) if fw else []})
        info.append({"group": group, "title": title, "attr": attr, "cls": type(w).__name__,
                     "doc": (type(w).__doc__ or "").strip(), "rows": rows, "all": describe(w)})
        try:
            dock.open_tool(attr); app.processEvents()
            for b in w.findChildren(QPushButton):          # open collapsed "Advanced settings"
                if b.text().strip().lower().startswith("advanced"):
                    b.click()
            app.processEvents()
            grab(dock._pages[attr], attr)
        except Exception as e:
            print("grab fail", attr, e)

with open(os.path.join(HERE, "ui_dump.json"), "w", encoding="utf-8") as fh:
    json.dump({"tools": info, "inventory": inv_info, "insert": insert_info}, fh, indent=1)
print("done", len(info))
os._exit(0)
