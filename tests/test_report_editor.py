"""Report editor: select, move, format, draw on pages (cover included), undo/redo, export to PDF.
Run inside QGIS Python:  python-qgis-ltr.bat tests/test_report_editor.py"""
import importlib, os, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from osgeo import gdal, osr
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QEvent, QPoint, QPointF, Qt
from qgis.PyQt.QtGui import QKeyEvent, QMouseEvent
from qgis.PyQt.QtWidgets import QApplication, QDialog

app = QgsApplication([], True); app.initQgis()
R = importlib.import_module(PKG + ".gui.reporting_widget")
E = importlib.import_module(PKG + ".gui.report_editor")
A = importlib.import_module(PKG + ".gui.report_annotations")
Loader = importlib.import_module(PKG + ".gui.layer_loader").LayerLoader
fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (" " + str(extra) if (extra != "" and not ok) else "")); sys.stdout.flush()
    if not ok: fails.append(name)

tmp = tempfile.mkdtemp()
p = os.path.join(tmp, "t.tif")
ds = gdal.GetDriverByName("GTiff").Create(p, 300, 240, 1, gdal.GDT_Float32)
ds.SetGeoTransform((78.0, 0.001, 0, 17.0, 0, -0.001))
s = osr.SpatialReference(); s.ImportFromEPSG(4326); ds.SetProjection(s.ExportToWkt())
ds.GetRasterBand(1).WriteArray((270 + np.random.RandomState(1).rand(240, 300) * 40).astype("float32")); ds = None
layer = Loader(None).add_raster(p, replace=False, zoom=False)
canvas = QgsMapCanvas(); canvas.resize(900, 700); canvas.setLayers([layer]); canvas.setDestinationCrs(layer.crs())
canvas.setExtent(layer.extent()); canvas.show(); app.processEvents()
class Iface:
    def mapCanvas(s): return canvas
    def __getattr__(s, n): return lambda *a, **k: None
w = R.ReportingWidget(Iface())
w.report_title.setText("Test report"); w.report_site.setText("Hyderabad"); w.report_summary.setPlainText("All good here.")
w.add_view(); w.title_edit.setText("First"); w.footer.setPlainText("Some observations"); w.add_view()
w.pages.setCurrentRow(0); w.title_edit.setText("First"); w.footer.setPlainText("Some observations")
w.pages.setCurrentRow(1); w.title_edit.setText("Second")
check("two pages captured", w.pages.count() == 2)
ed = R.ReportEditorDialog(w, None); ed.resize(1000, 900); ed.show(); app.processEvents()
ed.zoom.setCurrentIndex(ed.zoom.findData(1.0)); ed.refresh(); app.processEvents()
check("editor has cover + 2 pages", len(ed.canvases) == 3)
for c in ed.canvases: c._render()

def ev(kind, c, px, py, button=Qt.LeftButton, mods=Qt.NoModifier):
    pos = QPoint(int(px / c.k), int(py / c.k))
    btn = button if kind != QEvent.MouseMove else Qt.NoButton
    return QMouseEvent(kind, QPointF(pos), btn, button, mods)
def click(c, x, y, **k):
    c._render()
    c.mousePressEvent(ev(QEvent.MouseButtonPress, c, x, y, **k)); c.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, c, x, y, **k))
def drag(c, x0, y0, x1, y1, mods=Qt.NoModifier):
    c._render()
    c.mousePressEvent(ev(QEvent.MouseButtonPress, c, x0, y0, mods=mods))
    for t in (.3, .6, 1.0):
        c.mouseMoveEvent(ev(QEvent.MouseMove, c, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, mods=mods))
    c.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, c, x1, y1, mods=mods))
def dclick(c, x, y):
    c.mouseDoubleClickEvent(ev(QEvent.MouseButtonDblClick, c, x, y))
def redraw(): 
    for c in ed.canvases: c._render()
def region(c, eid):
    c.invalidate(); c._render(); return c.region(eid)

# ---- executive summary --------------------------------------------------------------------
check("summary box says Executive summary", w.report_summary.placeholderText() == "Executive summary")
cover = ed.canvases[0]
check("cover summary element exists", region(cover, "summary") is not None)

# ---- select + move + undo/redo --------------------------------------------------------------
page1 = ed.canvases[1]
r = region(page1, "title"); cx, cy = r["rect"].center().x(), r["rect"].center().y()
click(page1, cx, cy)
check("click selects the title", ed.selection == (1, "el", "title"), ed.selection)
drag(page1, cx, cy, cx + 150, cy + 200)
ov = ed.state(1)["edits"]["title"]
check("drag moved the title", abs(ov["dx"] - 150) < 5 and abs(ov["dy"] - 200) < 5, ov)
check("moved element drawn at new place", abs(region(page1, "title")["rect"].center().x() - (cx + 150)) < 8)
ed.undo(); check("Ctrl+Z puts it back", ed.state(1)["edits"].get("title", {}).get("dx", 0) == 0)
ed.redo(); check("Ctrl+Y moves it again", abs(ed.state(1)["edits"]["title"]["dx"] - 150) < 5)
ed.undo()

# ---- format a text element ---------------------------------------------------------------------
before = w.render_entry(w.entries()[1], 700)[0].copy()
click(page1, cx, cy)
ed.apply(bold=False); ed.apply(underline=True); ed.apply(italic=True); ed.apply(size_pt=40); ed.apply(color_text_color="#C62828"); ed.apply(align="center"); ed.apply(family="Courier New")
ov = ed.state(1)["edits"]["title"]
check("format stored", ov.get("underline") and ov.get("italic") and ov.get("color") == "#C62828" and ov.get("family") == "Courier New" and ov.get("align") == "center" and ov.get("size"), ov)
after = w.render_entry(w.entries()[1], 700)[0]
from qgis.PyQt.QtGui import QFontDatabase
if "Arial" in QFontDatabase().families():
    check("page looks different", before != after)
else:
    print("SKIP page looks different (no fonts on this Qt platform)")
check("size shown in the box", abs(ed.size_spin.value() - 40) <= 1, ed.size_spin.value())
for _ in range(7): ed.undo()
check("seven undos restore the look", w.render_entry(w.entries()[1], 700)[0] == before)

# ---- map: move and size ---------------------------------------------------------------------
m = region(page1, "map"); mx, my = m["rect"].center().x(), m["rect"].center().y()
click(page1, mx, my); check("map selectable", ed.selection == (1, "el", "map"), ed.selection)
ed.apply(scale=60); check("map scale stored", abs(ed.state(1)["edits"]["map"]["scale"] - 0.6) < 1e-6)
check("map region shrinks", region(page1, "map")["rect"].width() < m["rect"].width() * 0.7)
ed.undo()

# ---- delete (hide) and restore ----------------------------------------------------------------
n = region(page1, "notes"); click(page1, n["rect"].center().x(), n["rect"].center().y())
check("notes selectable", ed.selection == (1, "el", "notes"), ed.selection)
ed.on_key(page1, QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
check("delete hides it", region(page1, "notes") is None)
ed.restore_hidden(); check("Show hidden brings it back", region(page1, "notes") is not None)

# ---- drawing tools on a page and on the cover -------------------------------------------------------
E.TextEditDialog.exec_ = lambda self: (self.edit.setPlainText("HELLO_ANNOT") if hasattr(self.edit, "setPlainText") else None) or QDialog.Accepted
def count(i): return len(ed.annots(i))
ed.set_tool(A.TEXT); drag(page1, 300, 1700, 1100, 1900)
check("text box drawn", count(1) == 1 and ed.annots(1)[0]["type"] == "text" and ed.annots(1)[0]["text"] == "HELLO_ANNOT", ed.annots(1))
check("tool returns to select", ed.tool == E.SELECT)
ed.set_tool(A.POINT); click(page1, 1500, 1800); check("point drawn", ed.annots(1)[-1]["type"] == "point")
ed.set_tool(A.LINE); drag(page1, 300, 2100, 1200, 2300); check("line drawn", ed.annots(1)[-1]["type"] == "line" and len(ed.annots(1)[-1]["pts"]) == 2)
ed.apply(arrow=True) if False else None
ed.set_tool(A.POLYGON)
for pt in ((1300, 2100), (1700, 2100), (1700, 2400), (1400, 2500)):
    page1.mousePressEvent(ev(QEvent.MouseButtonPress, page1, *pt)); page1.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, page1, *pt))
dclick(page1, 1400, 2500)
check("polygon drawn", ed.annots(1)[-1]["type"] == "polygon" and len(ed.annots(1)[-1]["pts"]) >= 4, ed.annots(1)[-1])
ed.set_tool(A.RECT); drag(page1, 200, 2600, 600, 2760); check("rectangle drawn", ed.annots(1)[-1]["type"] == "rect")
ed.set_tool(A.ELLIPSE); drag(page1, 800, 2600, 1200, 2760); check("ellipse drawn", ed.annots(1)[-1]["type"] == "ellipse")
ed.set_tool(A.LINE); drag(ed.canvases[0], 300, 300, 900, 400); check("line on the cover", ed.annots(0)[-1]["type"] == "line")
check("six annotations on page 1", count(1) == 6, count(1))

# move, resize, edit an annotation
ed.set_tool(E.SELECT)
a = ed.annots(1)[0]
click(page1, a["x"] + 100, a["y"] + 60); check("click selects the text box", ed.selection == (1, "annot", a["id"]), ed.selection)
x0 = a["x"]; drag(page1, a["x"] + 100, a["y"] + 60, a["x"] + 220, a["y"] + 60); check("text box moved", abs(a["x"] - (x0 + 120)) < 5, a["x"])
w0 = a["w"]; drag(page1, a["x"] + a["w"], a["y"] + a["h"], a["x"] + a["w"] + 100, a["y"] + a["h"] + 20); check("text box resized by its corner", a["w"] > w0 + 80, a["w"])
ed.apply(bold=True); ed.apply(size_pt=30); ed.apply(color_text_color="#00796B"); ed.apply(color_fill="#FFF59D"); ed.apply(fill_on=True)
check("text box formatted", a["bold"] and a["color"] == "#00796B" and a["fill"] == "#FFF59D" and abs(a["size"] - 30 / E.PT) < 1, a)
poly = [q for q in ed.annots(1) if q["type"] == "polygon"][0]
ed.select(1, "annot", poly["id"]); ed.apply(color_stroke="#1565C0"); ed.apply(alpha=40); ed.apply(width_mm=1.2)
check("polygon style", poly["color"] == "#1565C0" and poly["alpha"] == round(40 * 255 / 100) and abs(poly["width"] - 12) < 0.1, poly)
vx = poly["pts"][1][:]; drag(page1, vx[0], vx[1], vx[0] + 60, vx[1] - 40); check("polygon vertex dragged", poly["pts"][1][0] > vx[0] + 40)
ed.duplicate(); check("duplicate", count(1) == 7)
ed.undo(); check("undo duplicate", count(1) == 6)

# ---- nudging, keyboard ---------------------------------------------------------------------
ed.select(1, "annot", ed.annots(1)[0]["id"]); xb = ed.annots(1)[0]["x"]
ed.on_key(page1, QKeyEvent(QEvent.KeyPress, Qt.Key_Right, Qt.NoModifier)); check("arrow key nudges", abs(ed.annots(1)[0]["x"] - xb - 10) < 1e-6)
ed.on_key(page1, QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)); check("Delete removes an annotation", count(1) == 5)
ed.undo(); ed.undo(); check("undo restores it", count(1) == 6)

# ---- edit the words of a built-in text --------------------------------------------------------------
E.TextEditDialog.exec_ = lambda self: (self.edit.setText("Renamed") if hasattr(self.edit, "setText") else None) or QDialog.Accepted
ed.edit_element_text(1, "title"); check("double-click text edits the field", w.title_edit.text() == "Renamed")
ed.undo(); check("undo of the edit", w.title_edit.text() == "First", w.title_edit.text())

# ---- background and transparency, text kept in the same style ---------------------------------------------
tb = [q for q in ed.annots(1) if q["type"] == "text"][0]
ed.select(1, "annot", tb["id"])
def tb_pixel(dx=12, dy=12):
    img = w.render_entry(w.entries()[1], 2100)[0]
    c = img.pixelColor(int(tb["x"] + tb["w"] - 18), int(tb["y"] + tb["h"] - 18)); return c.red(), c.green(), c.blue()
ed.apply(fill_on=True); ed.apply(color_fill="#102030"); ed.apply(alpha=100)
check("text box: opaque background colour", tb_pixel() == (16, 32, 48), tb_pixel())
ed.apply(alpha=0)
check("text box: transparent background shows the map", tb_pixel() != (16, 32, 48))
ed.apply(fill_on=False); check("text box: background can be removed", not tb["fill"])
vis = w.render_entry(w.entries()[1], 1400)[0].copy()
saved_text = tb["text"]; tb["text"] = ""
no_text = w.render_entry(w.entries()[1], 1400)[0].copy(); tb["text"] = saved_text
fonts_here = no_text != vis                                          # the offscreen platform may have no fonts
ed.apply(text_alpha=0)
if fonts_here:
    check("text opacity 0 hides the text", w.render_entry(w.entries()[1], 1400)[0] == no_text)
    ed.apply(text_alpha=100)
    check("text opacity back to 100 restores it", w.render_entry(w.entries()[1], 1400)[0] == vis)
else:
    print("SKIP text opacity rendering (no fonts on this Qt platform)"); ed.apply(text_alpha=100)
ed.apply(text_alpha=50); check("half-transparent text stored", abs(tb["text_alpha"] - 128) <= 1)
# a built-in text gets a background too
page1.invalidate(); page1._render(); r = page1.region("title"); click(page1, r["rect"].center().x(), r["rect"].center().y())
ed.apply(fill_on=True); ed.apply(color_fill="#00AA00"); ed.apply(alpha=100)
img = w.render_entry(w.entries()[1], 2100)[0]; rr = page1.region("title") if page1._render() is None else None
page1.invalidate(); page1._render(); rr = page1.region("title")["rect"]
c = img.pixelColor(int(rr.x() + 3), int(rr.y() + 3)) if False else None
w2 = w.render_entry(w.entries()[1], 2100)[0]
c = w2.pixelColor(int(rr.x() - 6), int(rr.y() + rr.height() / 2))
check("built-in text: background colour drawn", (c.red(), c.green(), c.blue()) == (0, 170, 0), (c.red(), c.green(), c.blue()))
# editing words keeps the same font style and size
ov = ed.state(1)["edits"]["title"]
ed.apply(bold=True); ed.apply(italic=True); ed.apply(size_pt=30)
E.TextEditDialog.exec_ = lambda self: (self.edit.setText("A much longer replacement title that would normally shrink") if hasattr(self.edit, "setText") else None) or QDialog.Accepted
size_before, bold_before = ov["size"], ov["bold"]
ed.edit_element_text(1, "title")
check("retyped built-in text keeps its size and style", ov["size"] == size_before and ov["bold"] == bold_before and ov["italic"], ov)
seen = {}
orig_init = E.TextEditDialog.__init__
def spy(self, text, title="", multiline=True, parent=None, font=None):
    seen["font"] = font; orig_init(self, text, title, multiline, parent, font)
E.TextEditDialog.__init__ = spy
E.TextEditDialog.exec_ = lambda self: (self.edit.setPlainText(tb["text"] + " more") if hasattr(self.edit, "setPlainText") else None) or QDialog.Accepted
ed.edit_annotation_text(1, tb["id"])
check("edit box uses the text's own font", seen["font"] is not None and seen["font"].bold() == bool(tb["bold"]) and seen["font"].family() == tb["family"], seen)
check("retyped text box keeps its style", tb["bold"] and tb["color"] == "#00796B" and abs(tb["size"] - 30 / E.PT) < 1)
E.TextEditDialog.__init__ = orig_init

ed.select(1, "annot", tb["id"]); ed.apply(text_alpha=100); ed.apply(fill_on=True); ed.apply(color_fill="#FFF59D"); ed.apply(alpha=100)

# ---- Update map keeps edits ---------------------------------------------------------------------
w.pages.setCurrentRow(0); k0 = len(ed.annots(1)); w.pages.setCurrentRow(1)
n_before = len(ed.annots(2)); ed.annots(2).append(A.make(A.POINT, x=500, y=500))
w.update_map(); check("Update map keeps annotations", len(ed.annots(2)) == n_before + 1)

# ---- the PDF has it all -------------------------------------------------------------------------------
out = os.path.join(tmp, "out.pdf")
saved = w.export_current_canvas(out)
check("PDF written", saved == out and os.path.getsize(out) > 20000, w.status.text())
def render_pdf_page(path, index, png):
    """Rasterise one PDF page with pypdfium2 from any Python that has it (TIPS_PDFIUM_DIR points at it)."""
    import glob, subprocess
    code = ("import sys;sys.path.insert(0,sys.argv[4]);import pypdfium2 as p;"
            "d=p.PdfDocument(sys.argv[1]);d[int(sys.argv[2])].render(scale=1.0).to_pil().save(sys.argv[3])")
    here = os.environ.get("TIPS_PDFIUM_DIR", "")
    cands = [os.environ.get("TIPS_TEST_PYTHON")] + glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Python\*\python.exe")) \
        + glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\*\python.exe"))
    clean = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE")}
    for py in cands:
        if not py:
            continue
        try:
            subprocess.check_output([py, "-c", code, path, str(index), png, here], stderr=subprocess.DEVNULL, env=clean)
            return os.path.exists(png)
        except Exception:
            continue
    return False

import re
data = open(out, "rb").read()
check("PDF has cover + 2 pages", len(re.findall(rb"/Type\s*/Page\b", data)) == 3)
from qgis.PyQt.QtGui import QImage
png = os.path.join(tmp, "p1.png")
if render_pdf_page(out, 1, png):
    img = QImage(png)
    sc = img.width() / 2100.0
    def px(x, y):
        c = img.pixelColor(int(x * sc), int(y * sc)); return c.red(), c.green(), c.blue()
    tb = [q for q in ed.annots(1) if q["type"] == "text"][0]
    col = px(tb["x"] + tb["w"] - 18, tb["y"] + tb["h"] - 18)                    # inside the filled box, away from text
    check("PDF shows the text box fill", abs(col[0] - 255) < 6 and abs(col[1] - 245) < 6 and abs(col[2] - 157) < 8, col)
    rc = [q for q in ed.annots(1) if q["type"] == "rect"][0]
    edge = [px(rc["x"] + k, rc["y"]) for k in range(-6, 7)]
    check("PDF shows the rectangle outline", any(c[0] > 180 and c[1] < 90 and c[2] < 90 for c in edge), edge[:3])
    title = ed.state(1)["edits"]
    check("PDF page is not blank", sum(px(x, y)[0] < 200 for x in range(150, 2000, 40) for y in range(150, 2700, 40)) > 20)
else:
    print("SKIP rendering the PDF (no Python with pypdfium2 found; set TIPS_TEST_PYTHON and TIPS_PDFIUM_DIR)")
check("overwriting an existing file works", w.export_current_canvas(out) == out)
bad = w.export_current_canvas(os.path.join(tmp, "nodir", "x.pdf")); check("a new folder is created for the PDF", bad is not None and os.path.exists(bad))
shot = os.environ.get("TIPS_SHOT")
if shot:
    ed.set_tool(E.SELECT); ed.select(1, "annot", ed.annots(1)[0]["id"]); ed.resize(1100, 950); app.processEvents()
    ed.grab().save(os.path.join(shot, "editor.png"))
    w.render_entry(w.entries()[1], 900)[0].save(os.path.join(shot, "page.png"))
    w.render_entry(w.entries()[0], 900)[0].save(os.path.join(shot, "cover.png"))
print("FAILURES: %d" % len(fails)); sys.stdout.flush(); os._exit(1 if fails else 0)
