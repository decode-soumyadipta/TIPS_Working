"""Expanded report view that is also an editor.

Every page can be edited directly: click any text, the map, the scale bar or the colour scale to select it,
drag it to move it, double-click text to change the words, and use the format bar for font, size, bold,
italic, underline, alignment and colour. Text boxes, points, lines, arrows, polygons, rectangles and
ellipses can be drawn on any page, the cover included. Everything is undoable (Ctrl+Z / Ctrl+Y) and is
drawn by the same code that writes the PDF, so the PDF matches what is on screen.
"""
from __future__ import annotations

import copy
import math

from qgis.PyQt.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor, QFont, QIcon, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from qgis.PyQt.QtWidgets import (
    QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFontComboBox,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QShortcut, QSpinBox,
    QToolButton, QVBoxLayout, QWidget,
)

try:
    from . import report_annotations as ann
    from .report_annotations import new_state
except ImportError:
    from gui import report_annotations as ann
    from gui.report_annotations import new_state

PAGE_W, PAGE_H = 2100, 2970
PT = 0.1 / 0.352778                     # page units (0.1 mm) -> points
SELECT = "select"
TOOLS = [(SELECT, "Select / move"), (ann.TEXT, "Text box"), (ann.POINT, "Point"), (ann.LINE, "Line"),
         (ann.POLYGON, "Polygon"), (ann.RECT, "Rectangle"), (ann.ELLIPSE, "Ellipse")]
HINTS = {
    SELECT: "Click an item to select it, drag to move it. Double-click text to edit it. Delete removes, arrows nudge.",
    ann.TEXT: "Drag a box on the page, then type. ",
    ann.POINT: "Click where the point goes.",
    ann.LINE: "Drag from start to end (hold Shift for straight angles), or click several points; double-click to finish.",
    ann.POLYGON: "Click each corner; double-click, Enter or right-click to finish; Backspace undoes a corner; Esc cancels.",
    ann.RECT: "Drag a rectangle.",
    ann.ELLIPSE: "Drag the box of the ellipse.",
}
#: elements whose size is a scale, not a font size
IMAGE_KINDS = ("image",)


class TextEditDialog(QDialog):
    """Small box for typing into a text box or a report field."""

    def __init__(self, text, title="Edit text", multiline=True, parent=None, font=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(460, 220 if multiline else 110)
        lay = QVBoxLayout(self)
        self.edit = QPlainTextEdit(text) if multiline else QLineEdit(text)
        if font is not None:                       # type in the text's own font, style and size
            self.edit.setFont(font)
        lay.addWidget(self.edit)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def text(self):
        return self.edit.toPlainText() if isinstance(self.edit, QPlainTextEdit) else self.edit.text()


def preview_font(family, size_units, bold=False, italic=False, underline=False):
    """The font of a piece of text as a QFont for the edit box (size kept, within a readable range)."""
    f = QFont(family or "Arial")
    f.setPointSizeF(max(8.0, min(40.0, size_units * PT)))
    f.setBold(bool(bold))
    f.setItalic(bool(italic))
    f.setUnderline(bool(underline))
    return f


class DetailsDialog(QDialog):
    """Site and author of the cover page."""

    def __init__(self, site, author, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit cover details")
        form = QFormLayout(self)
        self.site, self.author = QLineEdit(site), QLineEdit(author)
        form.addRow("Site or area", self.site)
        form.addRow("Prepared by", self.author)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        form.addRow(box)


# ═════════════════════════════════════════════════════════════════════════════════════════════
class PageCanvas(QWidget):
    """One page. Draws it with the report's own painter and handles the mouse for editing."""

    def __init__(self, editor, index, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.index = index
        self._image = None
        self._key = None
        self.regions = []
        self.draft = []                         # points of a line / polygon being drawn
        self.anchor = None                      # start of a drag-drawn shape
        self.cursor_pt = None
        self.drag = None                        # active move / resize
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet("background:white;")

    # ---- geometry ----------------------------------------------------------------------------
    @property
    def k(self):
        """Page units per screen pixel."""
        return PAGE_W / float(max(1, self.width()))

    def to_page(self, pos):
        return pos.x() * self.k, pos.y() * self.k

    def invalidate(self):
        self._key = None
        self.update()

    def entry(self):
        entries = self.editor.owner.entries()
        return entries[self.index] if self.index < len(entries) else None

    # ---- painting ----------------------------------------------------------------------------
    def _render(self):
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        key = (self.width(), self.height(), dpr)
        if self._image is not None and self._key == key:
            return
        e = self.entry()
        if e is None:
            return
        image, _ = self.editor.owner.render_entry(e, max(100, round(self.width() * dpr)))
        image.setDevicePixelRatio(dpr)
        self._image, self._key = image, key
        self.regions = e.get("_regions", [])

    def paintEvent(self, event):
        self._render()
        p = QPainter(self)
        if self._image is not None:
            p.drawImage(0, 0, self._image)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(1.0 / self.k, 1.0 / self.k)               # draw overlays in page units
        self._paint_selection(p)
        self._paint_draft(p)

    def _paint_selection(self, p):
        sel = self.editor.selection
        if not sel or sel[0] != self.index:
            return
        _, kind, ident = sel
        pen = QPen(QColor("#1E88E5"), 2 * self.k)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if kind == "annot":
            a = self.editor.annot(self.index, ident)
            if a is None:
                return
            x0, y0, x1, y1 = ann.bounds(a)
            m = 10 * self.k
            p.drawRect(QRectF(x0 - m, y0 - m, x1 - x0 + 2 * m, y1 - y0 + 2 * m))
            hs = 6 * self.k
            p.setPen(QPen(QColor("#1E88E5"), 1.5 * self.k))
            p.setBrush(QColor("white"))
            for _name, hx, hy in ann.handles(a):
                p.drawRect(QRectF(hx - hs, hy - hs, 2 * hs, 2 * hs))
        else:
            r = self.region(ident)
            if r is not None:
                m = 8 * self.k
                p.drawRect(r["rect"].adjusted(-m, -m, m, m))

    def _paint_draft(self, p):
        tool = self.editor.tool
        if tool == SELECT:
            return
        pen = QPen(QColor("#1E88E5"), 2 * self.k)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        cur = self.cursor_pt
        if tool in (ann.LINE, ann.POLYGON) and self.draft:
            pts = [QPointF(*q) for q in self.draft] + ([QPointF(*cur)] if cur else [])
            p.drawPolyline(QPolygonF(pts))
            if tool == ann.POLYGON and len(pts) > 2:
                p.drawLine(pts[-1], pts[0])
            for q in self.draft:
                p.drawEllipse(QPointF(*q), 6 * self.k, 6 * self.k)
        elif self.anchor is not None and cur:
            x0, y0 = self.anchor
            r = QRectF(min(x0, cur[0]), min(y0, cur[1]), abs(cur[0] - x0), abs(cur[1] - y0))
            (p.drawEllipse if tool == ann.ELLIPSE else p.drawRect)(r)

    # ---- hit testing -------------------------------------------------------------------------
    def region(self, eid):
        for r in self.regions:
            if r["id"] == eid:
                return r
        return None

    def hit_handle(self, x, y):
        sel = self.editor.selection
        if not sel or sel[0] != self.index or sel[1] != "annot":
            return None
        a = self.editor.annot(self.index, sel[2])
        if a is None:
            return None
        tol = 10 * self.k
        for name, hx, hy in ann.handles(a):
            if abs(hx - x) <= tol and abs(hy - y) <= tol:
                return name
        return None

    def hit_annot(self, x, y):
        tol = 8 * self.k
        for a in reversed(self.editor.annots(self.index)):
            if ann.hit(a, x, y, tol):
                return a
        return None

    def hit_element(self, x, y):
        tol = 6 * self.k
        for r in reversed(self.regions):
            if r["rect"].adjusted(-tol, -tol, tol, tol).contains(QPointF(x, y)):
                return r
        return None

    # ---- mouse -------------------------------------------------------------------------------
    def mousePressEvent(self, event):
        self.setFocus()
        ed = self.editor
        x, y = self.to_page(event.pos())
        if event.button() == Qt.RightButton:
            if ed.tool == ann.POLYGON and len(self.draft) >= 3:
                self.finish_draft()
            elif ed.tool != SELECT:
                self.cancel_draft()
                ed.set_tool(SELECT)
            return
        if event.button() != Qt.LeftButton:
            return
        tool = ed.tool
        if tool == SELECT:
            self.press_select(x, y)
        elif tool == ann.POINT:
            ed.add_annotation(self.index, ann.make(ann.POINT, ed.defaults, x=x, y=y))
        elif tool in (ann.TEXT, ann.RECT, ann.ELLIPSE):
            self.anchor, self.cursor_pt = (x, y), (x, y)
        elif tool == ann.LINE:
            if not self.draft:
                self.draft, self.anchor = [(x, y)], (x, y)
                self.cursor_pt = (x, y)
            else:
                self.draft.append((x, y))
        elif tool == ann.POLYGON:
            if len(self.draft) >= 3 and math.hypot(x - self.draft[0][0], y - self.draft[0][1]) < 14 * self.k:
                self.finish_draft()
            else:
                self.draft.append((x, y))
                self.cursor_pt = (x, y)
        self.update()

    def press_select(self, x, y):
        ed = self.editor
        handle = self.hit_handle(x, y)
        if handle:
            ed.begin_change()
            self.drag = ("handle", handle, x, y)
            return
        a = self.hit_annot(x, y)
        if a is not None:
            ed.select(self.index, "annot", a["id"])
            ed.begin_change()
            self.drag = ("move_annot", a["id"], x, y)
            return
        r = self.hit_element(x, y)
        if r is not None:
            ed.select(self.index, "el", r["id"])
            ed.begin_change()
            self.drag = ("move_el", r["id"], x, y)
            return
        ed.select(None)

    def mouseMoveEvent(self, event):
        ed = self.editor
        x, y = self.to_page(event.pos())
        if self.drag:
            kind, ident, lx, ly = self.drag
            dx, dy = x - lx, y - ly
            if abs(dx) + abs(dy) > 0:
                ed.commit_change()                     # first real movement: the undo step is recorded
                if kind == "move_annot":
                    ann.translate(ed.annot(self.index, ident), dx, dy)
                elif kind == "move_el":
                    ov = ed.element_settings(self.index, ident)
                    ov["dx"], ov["dy"] = ov.get("dx", 0) + dx, ov.get("dy", 0) + dy
                elif kind == "handle":
                    sel = ed.selection
                    a = ed.annot(self.index, sel[2])
                    ann.move_handle(a, ident, x, y)
                    if a["type"] == ann.TEXT:
                        a["h"] = max(a["h"], 40)
                self.drag = (kind, ident, x, y)
                ed.edited(self.index)
            return
        if ed.tool != SELECT:
            if ed.tool == ann.LINE and self.draft and event.modifiers() & Qt.ShiftModifier:
                x, y = self.snap(self.draft[-1], x, y)
            self.cursor_pt = (x, y)
            self.update()
            return
        # hover feedback
        if self.hit_handle(x, y):
            self.setCursor(Qt.SizeFDiagCursor)
        elif self.hit_annot(x, y) is not None or self.hit_element(x, y) is not None:
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.unsetCursor()

    @staticmethod
    def snap(origin, x, y):
        ang = math.atan2(y - origin[1], x - origin[0])
        ang = round(ang / (math.pi / 12)) * (math.pi / 12)
        d = math.hypot(x - origin[0], y - origin[1])
        return origin[0] + d * math.cos(ang), origin[1] + d * math.sin(ang)

    def mouseReleaseEvent(self, event):
        ed = self.editor
        if event.button() != Qt.LeftButton:
            return
        x, y = self.to_page(event.pos())
        if self.drag:
            self.drag = None
            ed.end_change()
            return
        tool = ed.tool
        if tool in (ann.TEXT, ann.RECT, ann.ELLIPSE) and self.anchor is not None:
            x0, y0 = self.anchor
            self.anchor = None
            w, h = abs(x - x0), abs(y - y0)
            left, top = min(x, x0), min(y, y0)
            if tool == ann.TEXT:
                if w < 30 or h < 30:
                    w, h, left, top = 760, 170, x0, y0
                a = ann.make(ann.TEXT, ed.defaults, x=left, y=top, w=w, h=h, text="")
                idx = ed.add_annotation(self.index, a, select=True, tool_back=True)
                ed.edit_annotation_text(self.index, a["id"], new=True)
            elif w >= 30 and h >= 30:
                ed.add_annotation(self.index, ann.make(tool, ed.defaults, x=left, y=top, w=w, h=h), tool_back=True)
            self.update()
        elif tool == ann.LINE and self.draft and self.anchor is not None:
            x0, y0 = self.anchor
            self.anchor = None
            if len(self.draft) == 1 and math.hypot(x - x0, y - y0) > 40 * self.k:
                if event.modifiers() & Qt.ShiftModifier:
                    x, y = self.snap((x0, y0), x, y)
                self.draft.append((x, y))
                self.finish_draft()
            self.update()

    def mouseDoubleClickEvent(self, event):
        ed = self.editor
        x, y = self.to_page(event.pos())
        if ed.tool in (ann.LINE, ann.POLYGON):
            if len(self.draft) > 1 and self.draft[-1] == self.draft[-2]:
                self.draft.pop()
            self.finish_draft()
            return
        if ed.tool != SELECT:
            return
        a = self.hit_annot(x, y)
        if a is not None and a["type"] == ann.TEXT:
            ed.select(self.index, "annot", a["id"])
            ed.edit_annotation_text(self.index, a["id"])
            return
        r = self.hit_element(x, y)
        if r is not None:
            ed.select(self.index, "el", r["id"])
            ed.edit_element_text(self.index, r["id"])

    def finish_draft(self):
        ed = self.editor
        pts = self.draft
        # a double click adds the same point twice: drop repeats
        clean = [pts[0]] + [q for i, q in enumerate(pts[1:], 1) if q != pts[i - 1]] if pts else []
        kind = ed.tool
        need = 2 if kind == ann.LINE else 3
        self.draft, self.anchor, self.cursor_pt = [], None, None
        if len(clean) >= need:
            ed.add_annotation(self.index, ann.make(kind, ed.defaults, pts=clean), tool_back=True)
        self.update()

    def cancel_draft(self):
        self.draft, self.anchor, self.cursor_pt = [], None, None
        self.update()

    def keyPressEvent(self, event):
        if not self.editor.on_key(self, event):
            super().keyPressEvent(event)


# ═════════════════════════════════════════════════════════════════════════════════════════════
class ReportEditorDialog(QDialog):
    """Large, scrollable, editable view of every page. Stays in step with the report."""

    ZOOMS = (("Fit width", 0), ("50%", 0.5), ("75%", 0.75), ("100%", 1.0), ("150%", 1.5), ("200%", 2.0))

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.setWindowTitle("TIPS report editor")
        self.resize(1040, 1000)
        self.tool = SELECT
        self.selection = None                      # (page index, "annot" | "el", id)
        self.undo_stack, self.redo_stack = [], []
        self._pending = None                       # snapshot taken at mouse press, kept if something moved
        self._syncing = False
        self.defaults = dict(ann.DEFAULTS)
        self.canvases = []

        outer = QVBoxLayout(self)
        outer.setSpacing(4)
        outer.addLayout(self._build_tool_bar())
        outer.addLayout(self._build_format_bar())
        self.hint = QLabel(HINTS[SELECT])
        self.hint.setWordWrap(True)
        outer.addWidget(self.hint)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.holder = QWidget()
        self.column = QVBoxLayout(self.holder)
        self.column.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.column.setSpacing(18)
        self.scroll.setWidget(self.holder)
        outer.addWidget(self.scroll, 1)

        for seq, fn in (("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+Shift+Z", self.redo),
                        ("Ctrl+D", self.duplicate)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        self.sync_controls()

    # ---- UI ----------------------------------------------------------------------------------
    def _btn(self, text, tip="", checkable=False, width=None):
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setToolButtonStyle(Qt.ToolButtonTextOnly)
        b.setAutoRaise(False)
        b.setFocusPolicy(Qt.NoFocus)
        if width:
            b.setMinimumWidth(width)
        return b

    def _build_tool_bar(self):
        row = QHBoxLayout()
        self.tool_group = QButtonGroup(self)
        self.tool_buttons = {}
        for key, label in TOOLS:
            b = self._btn(label, HINTS[key], True)
            b.clicked.connect(lambda _=False, k=key: self.set_tool(k))
            self.tool_group.addButton(b)
            self.tool_buttons[key] = b
            row.addWidget(b)
        self.tool_buttons[SELECT].setChecked(True)
        row.addSpacing(10)
        self.undo_btn = self._btn("Undo", "Ctrl+Z")
        self.redo_btn = self._btn("Redo", "Ctrl+Y")
        self.dup_btn = self._btn("Duplicate", "Ctrl+D")
        self.del_btn = self._btn("Delete", "Delete key")
        self.restore_btn = self._btn("Show hidden", "Bring back built-in items you deleted from the pages")
        for b, fn in ((self.undo_btn, self.undo), (self.redo_btn, self.redo), (self.dup_btn, self.duplicate),
                      (self.del_btn, self.delete_selected), (self.restore_btn, self.restore_hidden)):
            b.clicked.connect(lambda _=False, f=fn: f())
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(QLabel("Zoom"))
        self.zoom = QComboBox()
        for label, value in self.ZOOMS:
            self.zoom.addItem(label, value)
        self.zoom.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.zoom)
        self.info = QLabel("")
        row.addWidget(self.info)
        export = QPushButton("Export PDF")
        export.clicked.connect(lambda *_: self.owner.export_pdf_dialog())
        row.addWidget(export)
        return row

    def _color_button(self, tip):
        b = QToolButton()
        b.setToolTip(tip)
        b.setFixedSize(34, 24)
        b.setFocusPolicy(Qt.NoFocus)
        b.color = QColor("#000000")
        return b

    def _paint_swatch(self, b, color):
        b.color = QColor(color)
        pm = QPixmap(26, 14)
        pm.fill(b.color)
        b.setIcon(QIcon(pm))
        b.setIconSize(QSize(26, 14))

    def _build_format_bar(self):
        row = QHBoxLayout()
        self.font_box = QFontComboBox()
        self.font_box.setMaximumWidth(150)
        self.font_box.setFocusPolicy(Qt.ClickFocus)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(4, 200)
        self.size_spin.setSuffix(" pt")
        self.size_spin.setToolTip("Font size")
        self.bold_btn = self._btn("B", "Bold", True, 26)
        self.bold_btn.setStyleSheet("font-weight:bold;")
        self.italic_btn = self._btn("I", "Italic", True, 26)
        self.italic_btn.setStyleSheet("font-style:italic;")
        self.under_btn = self._btn("U", "Underline", True, 26)
        self.under_btn.setStyleSheet("text-decoration:underline;")
        self.align_btns = {}
        for key, label in (("left", "L"), ("center", "C"), ("right", "R")):
            b = self._btn(label, "Align " + key, True, 26)
            self.align_btns[key] = b
        self.text_color = self._color_button("Text colour")
        self.stroke_color = self._color_button("Line / outline colour")
        self.fill_color = self._color_button("Fill colour")
        self.text_alpha_spin = QSpinBox()
        self.text_alpha_spin.setRange(0, 100)
        self.text_alpha_spin.setSuffix(" %")
        self.text_alpha_spin.setToolTip("Text opacity (0 % is invisible text)")
        self.fill_check = QCheckBox("Background")
        self.fill_check.setToolTip("Give the text or shape a background colour; untick for a transparent background")
        self.alpha_spin = QSpinBox()
        self.alpha_spin.setRange(0, 100)
        self.alpha_spin.setSuffix(" %")
        self.alpha_spin.setToolTip("Background / fill opacity (0 % is transparent)")
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0.1, 20.0)
        self.width_spin.setSingleStep(0.1)
        self.width_spin.setDecimals(1)
        self.width_spin.setSuffix(" mm")
        self.width_spin.setToolTip("Line width")
        self.psize_spin = QDoubleSpinBox()
        self.psize_spin.setRange(0.5, 40.0)
        self.psize_spin.setDecimals(1)
        self.psize_spin.setSuffix(" mm")
        self.psize_spin.setToolTip("Point size")
        self.arrow_check = QCheckBox("Arrow")
        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(10, 400)
        self.scale_spin.setSuffix(" %")
        self.scale_spin.setToolTip("Size of the selected map, scale bar, logo or colour scale")

        for w in (self.font_box, self.size_spin, self.bold_btn, self.italic_btn, self.under_btn,
                  *self.align_btns.values(), self.text_color):
            row.addWidget(w)
        row.addWidget(QLabel("Text"))
        row.addWidget(self.text_alpha_spin)
        row.addSpacing(8)
        for tip, w in (("Line", self.stroke_color), ("Fill", self.fill_color)):
            row.addWidget(QLabel(tip))
            row.addWidget(w)
        for w in (self.fill_check, self.alpha_spin, self.width_spin, self.psize_spin, self.arrow_check):
            row.addWidget(w)
        row.addWidget(QLabel("Size"))
        row.addWidget(self.scale_spin)
        row.addStretch(1)

        self.font_box.currentFontChanged.connect(lambda f: self.apply(family=f.family()))
        self.size_spin.valueChanged.connect(lambda v: self.apply(size_pt=v))
        self.bold_btn.toggled.connect(lambda v: self.apply(bold=v))
        self.italic_btn.toggled.connect(lambda v: self.apply(italic=v))
        self.under_btn.toggled.connect(lambda v: self.apply(underline=v))
        for key, b in self.align_btns.items():
            b.clicked.connect(lambda _=False, k=key: self.apply(align=k))
        self.text_color.clicked.connect(lambda: self.pick_color(self.text_color, "text_color"))
        self.stroke_color.clicked.connect(lambda: self.pick_color(self.stroke_color, "stroke"))
        self.fill_color.clicked.connect(lambda: self.pick_color(self.fill_color, "fill"))
        self.fill_check.toggled.connect(lambda v: self.apply(fill_on=v))
        self.alpha_spin.valueChanged.connect(lambda v: self.apply(alpha=v))
        self.text_alpha_spin.valueChanged.connect(lambda v: self.apply(text_alpha=v))
        self.width_spin.valueChanged.connect(lambda v: self.apply(width_mm=v))
        self.psize_spin.valueChanged.connect(lambda v: self.apply(point_mm=v))
        self.arrow_check.toggled.connect(lambda v: self.apply(arrow=v))
        self.scale_spin.valueChanged.connect(lambda v: self.apply(scale=v))
        return row

    # ---- data access -------------------------------------------------------------------------
    def state(self, index):
        entry = self.owner.entries()[index]
        return entry.get("state") or new_state()

    def annots(self, index):
        return self.state(index)["annots"]

    def annot(self, index, ident):
        for a in self.annots(index):
            if a["id"] == ident:
                return a
        return None

    def element_settings(self, index, eid):
        return self.state(index)["edits"].setdefault(eid, {})

    def region(self, index, eid):
        if index is None or index >= len(self.canvases):
            return None
        return self.canvases[index].region(eid)

    # ---- selection and tools -----------------------------------------------------------------
    def set_tool(self, tool):
        self.tool = tool
        self.tool_buttons[tool].setChecked(True)
        self.hint.setText(HINTS[tool])
        for c in self.canvases:
            c.cancel_draft()
            c.setCursor(Qt.CrossCursor if tool != SELECT else Qt.ArrowCursor)
        if tool != SELECT:
            self.select(None)

    def select(self, index, kind=None, ident=None):
        self.selection = None if index is None else (index, kind, ident)
        self.sync_controls()
        for c in self.canvases:
            c.update()

    def selected_target(self):
        """("annot", dict) | ("el", settings dict, region) | None"""
        if not self.selection:
            return None
        index, kind, ident = self.selection
        if kind == "annot":
            a = self.annot(index, ident)
            return ("annot", a) if a is not None else None
        reg = self.region(index, ident)
        return ("el", self.element_settings(index, ident), reg) if reg is not None else None

    # ---- history -----------------------------------------------------------------------------
    def begin_change(self):
        """A mouse press that may turn into an edit: remember the page as it is now."""
        self._pending = self.owner.history_snapshot()

    def commit_change(self):
        """Something really changed: the remembered state becomes an undo step."""
        if self._pending is not None:
            self.undo_stack.append(self._pending)
            del self.undo_stack[:-100]
            self.redo_stack.clear()
            self._pending = None
            self.update_buttons()

    def end_change(self):
        self._pending = None
        self.owner.schedule_preview()
        self.update_buttons()

    def push_undo(self):
        self.undo_stack.append(self.owner.history_snapshot())
        del self.undo_stack[:-100]
        self.redo_stack.clear()
        self.update_buttons()

    def update_buttons(self):
        self.undo_btn.setEnabled(bool(self.undo_stack))
        self.redo_btn.setEnabled(bool(self.redo_stack))

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(self.owner.history_snapshot())
        self.owner.history_restore(self.undo_stack.pop())
        self.after_history()

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(self.owner.history_snapshot())
        self.owner.history_restore(self.redo_stack.pop())
        self.after_history()

    def after_history(self):
        if self.selection and self.selection[1] == "annot" and self.annot(self.selection[0], self.selection[2]) is None:
            self.selection = None
        self.refresh()
        self.sync_controls()
        self.update_buttons()

    # ---- editing operations ------------------------------------------------------------------
    def edited(self, index=None):
        """Redraw after a change (the page being edited at once, the small preview a moment later)."""
        for i, c in enumerate(self.canvases):
            if index is None or i == index:
                c.invalidate()
        self.owner.schedule_preview()

    def add_annotation(self, index, a, select=True, tool_back=False):
        self.push_undo()
        self.annots(index).append(a)
        if tool_back:
            self.set_tool(SELECT)
        if select:
            self.select(index, "annot", a["id"])
        self.edited(index)
        return a

    def delete_selected(self):
        target = self.selected_target()
        if target is None:
            return
        index, kind, ident = self.selection
        self.push_undo()
        if kind == "annot":
            self.annots(index).remove(target[1])
        else:
            target[1]["hidden"] = True
        self.selection = None
        self.sync_controls()
        self.edited(index)

    def duplicate(self):
        target = self.selected_target()
        if target is None or target[0] != "annot":
            return
        index = self.selection[0]
        self.push_undo()
        b = ann.duplicate(target[1])
        self.annots(index).append(b)
        self.select(index, "annot", b["id"])
        self.edited(index)

    def restore_hidden(self):
        """Bring back every item deleted from any page."""
        hidden = [i for i in range(len(self.owner.entries()))
                  if any(v.get("hidden") for v in self.state(i)["edits"].values())]
        if not hidden:
            return
        self.push_undo()
        for i in hidden:
            for v in self.state(i)["edits"].values():
                v.pop("hidden", None)
        self.edited(None)

    def nudge(self, dx, dy):
        target = self.selected_target()
        if target is None:
            return
        index = self.selection[0]
        self.push_undo()
        if target[0] == "annot":
            ann.translate(target[1], dx, dy)
        else:
            target[1]["dx"], target[1]["dy"] = target[1].get("dx", 0) + dx, target[1].get("dy", 0) + dy
        self.edited(index)

    def on_key(self, canvas, event):
        key = event.key()
        if key in (Qt.Key_Delete, Qt.Key_Backspace) and canvas.draft and self.tool == ann.POLYGON and key == Qt.Key_Backspace:
            canvas.draft.pop()
            canvas.update()
            return True
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_selected()
            return True
        if key == Qt.Key_Escape:
            canvas.cancel_draft()
            self.set_tool(SELECT)
            self.select(None)
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter) and self.tool in (ann.LINE, ann.POLYGON):
            canvas.finish_draft()
            return True
        step = 50 if event.modifiers() & Qt.ShiftModifier else 10
        moves = {Qt.Key_Left: (-step, 0), Qt.Key_Right: (step, 0), Qt.Key_Up: (0, -step), Qt.Key_Down: (0, step)}
        if key in moves and self.tool == SELECT:
            self.nudge(*moves[key])
            return True
        return False

    # ---- text editing ------------------------------------------------------------------------
    def edit_annotation_text(self, index, ident, new=False):
        a = self.annot(index, ident)
        if a is None:
            return
        font = preview_font(a.get("family"), a.get("size", 40), a.get("bold"), a.get("italic"), a.get("underline"))
        dlg = TextEditDialog(a.get("text", ""), "Edit text", True, self, font)
        if dlg.exec_() != QDialog.Accepted:
            if new and not a.get("text"):                       # a box that was never typed into
                self.annots(index).remove(a)
                self.selection = None
                self.sync_controls()
                self.edited(index)
            return
        if not new:
            self.push_undo()
        a["text"] = dlg.text()
        a["h"] = max(a["h"], ann.fit_height(a))
        self.edited(index)

    def edit_element_text(self, index, eid):
        """Change the words of a built-in text (title, subtitle, notes, summary, cover details)."""
        owner = self.owner
        entry = owner.entries()[index]
        field = None
        if entry["kind"] == "cover":
            field = {"title": owner.report_title, "summary": owner.report_summary}.get(eid)
            if eid == "details":
                dlg = DetailsDialog(owner.report_site.text(), owner.report_author.text(), self)
                if dlg.exec_() == QDialog.Accepted:
                    self.push_undo()
                    owner.report_site.setText(dlg.site.text())
                    owner.report_author.setText(dlg.author.text())
                    self.edited(index)
                return
        elif entry["kind"] == "map":
            offset = 1 if owner.cover_box.isChecked() else 0
            owner.pages.setCurrentRow(index - offset)
            field = {"title": owner.title_edit, "subtitle": owner.subtitle, "notes": owner.footer}.get(eid)
        if field is None:
            return                                              # nothing to type into (map, scale bar...)
        multi = isinstance(field, QPlainTextEdit)
        current = field.toPlainText() if multi else field.text()
        ov = self.element_settings(index, eid)
        reg = self.region(index, eid)
        shown = ov.get("size") or (reg.get("size") if reg else None) or 40
        font = preview_font(ov.get("family"), shown, ov.get("bold", eid in ("title",)), ov.get("italic"), ov.get("underline"))
        dlg = TextEditDialog(current, "Edit text", multi, self, font)
        if dlg.exec_() != QDialog.Accepted or dlg.text() == current:
            return
        self.push_undo()
        if "size" not in ov and shown:
            ov["size"] = shown                    # the new words keep the size they had (no automatic resizing)
        field.setPlainText(dlg.text()) if multi else field.setText(dlg.text())
        self.edited(index)

    # ---- format bar --------------------------------------------------------------------------
    def pick_color(self, button, key):
        start = button.color
        c = QColorDialog.getColor(start, self, "Choose colour")
        if not c.isValid():
            return
        self.apply(**{"color_" + key: c.name()})

    def sync_controls(self):
        """Show the settings of what is selected (or the defaults for new items when nothing is)."""
        self._syncing = True
        try:
            t = self.selected_target()
            d = self.defaults
            kind = t[0] if t else None
            data, atype = {}, None
            if kind == "annot":
                data, atype = t[1], t[1]["type"]
            elif kind == "el":
                data = t[1]
            text_like = kind is None or atype == ann.TEXT or (kind == "el" and t[2]["kind"] == "text")
            shape_like = kind is None or (kind == "annot" and atype != ann.TEXT) or atype == ann.TEXT
            image_el = kind == "el" and t[2]["kind"] in IMAGE_KINDS
            any_el_scale = kind == "el"

            def px(v):
                return int(round(v * PT))
            family = data.get("family") or d["family"]
            self.font_box.setCurrentFont(QFont(family))
            if kind == "el":
                size = data.get("size") or t[2].get("size") or 40
            else:
                size = data.get("size", d["size"])
            self.size_spin.setValue(max(4, px(size)))
            for btn, key, dk in ((self.bold_btn, "bold", "bold"), (self.italic_btn, "italic", "italic"),
                                 (self.under_btn, "underline", "underline")):
                btn.setChecked(bool(data.get(key, d[dk] if kind is None else False)))
            align = data.get("align", d["align"] if kind is None else "left")
            for k, b in self.align_btns.items():
                b.setChecked(k == align)
            self._paint_swatch(self.text_color, data.get("color") if (kind == "el" or atype == ann.TEXT) and data.get("color") else d["text_color"])
            if kind == "annot" and atype != ann.TEXT:
                stroke, fill = data.get("color", d["stroke"]), data.get("fill")
            elif atype == ann.TEXT:
                stroke, fill = data.get("stroke"), data.get("fill")
            elif kind == "el":
                stroke, fill = None, data.get("bg")                 # a built-in text's background colour
            else:
                stroke, fill = d["stroke"], d["fill"]
            self._paint_swatch(self.stroke_color, stroke or d["stroke"])
            self._paint_swatch(self.fill_color, fill or d["fill"])
            self.fill_check.setChecked(bool(fill))
            alpha = data.get("alpha") if kind == "annot" else data.get("bg_alpha") if kind == "el" else None
            if alpha is None:
                alpha = 255 if (atype == ann.TEXT or kind == "el") else d["alpha"]
            self.alpha_spin.setValue(int(round(alpha * 100 / 255.0)))
            ta = data.get("text_alpha") if kind in ("annot", "el") else d.get("text_alpha")
            self.text_alpha_spin.setValue(int(round((255 if ta is None else ta) * 100 / 255.0)))
            w = data.get("width", d["width"]) if atype != ann.TEXT else data.get("width", 3)
            self.width_spin.setValue(round(w * 0.1, 1))
            self.psize_spin.setValue(round((data.get("size", d["point_size"]) if atype == ann.POINT else d["point_size"]) * 0.1, 1))
            self.arrow_check.setChecked(bool(data.get("arrow", d["arrow"] if kind is None else False)))
            self.scale_spin.setValue(int(round(data.get("scale", 1.0) * 100)) if kind == "el" else 100)

            en = lambda w, on: w.setEnabled(bool(on))
            for w in (self.font_box, self.size_spin, self.bold_btn, self.italic_btn, self.under_btn,
                      *self.align_btns.values(), self.text_color):
                en(w, text_like and not image_el)
            en(self.stroke_color, kind is None or (kind == "annot"))
            el_text = kind == "el" and t[2]["kind"] == "text"
            en(self.text_alpha_spin, text_like and not image_el)
            en(self.fill_color, kind is None or el_text or kind == "annot" and atype not in (ann.LINE,))
            en(self.fill_check, kind is None or el_text or kind == "annot" and atype not in (ann.LINE, ann.POINT))
            en(self.alpha_spin, kind is None or el_text or kind == "annot" and atype in (ann.POLYGON, ann.RECT, ann.ELLIPSE, ann.TEXT))
            en(self.width_spin, kind is None or kind == "annot")
            en(self.psize_spin, kind is None or atype == ann.POINT)
            en(self.arrow_check, kind is None or atype == ann.LINE)
            en(self.scale_spin, kind == "el" and t[2]["kind"] in IMAGE_KINDS)
            en(self.dup_btn, kind == "annot")
            en(self.del_btn, kind is not None)
            self.update_buttons()
        finally:
            self._syncing = False

    def apply(self, **change):
        """Apply a format-bar change to the selection, or to the defaults when nothing is selected."""
        if self._syncing:
            return
        t = self.selected_target()
        d = self.defaults
        if t is None:
            self._apply_defaults(change)
            return
        index = self.selection[0]
        self.push_undo()
        if t[0] == "annot":
            self._apply_annot(t[1], change)
            if t[1]["type"] == ann.TEXT:
                t[1]["h"] = max(t[1]["h"], ann.fit_height(t[1]))
        else:
            self._apply_element(t[1], t[2], change)
        self.sync_controls()
        self.edited(index)

    def _apply_defaults(self, ch):
        d = self.defaults
        mapping = dict(family="family", bold="bold", italic="italic", underline="underline", align="align",
                       color_text_color="text_color", color_stroke="stroke", color_fill="fill", arrow="arrow")
        for k, v in ch.items():
            if k in mapping:
                d[mapping[k]] = v
            elif k == "alpha":
                d["alpha"] = int(round(v * 255 / 100.0))
            elif k == "text_alpha":
                d["text_alpha"] = int(round(v * 255 / 100.0))
            elif k == "fill_on":
                pass
            elif k == "size_pt":
                d["size"] = v / PT
            elif k == "width_mm":
                d["width"] = v / 0.1
            elif k == "point_mm":
                d["point_size"] = v / 0.1
        self.sync_controls()

    @staticmethod
    def _apply_annot(a, ch):
        t = a["type"]
        for k, v in ch.items():
            if k == "family" and t == ann.TEXT:
                a["family"] = v
            elif k in ("bold", "italic", "underline") and t == ann.TEXT:
                a[k] = v
            elif k == "align" and t == ann.TEXT:
                a["align"] = v
            elif k == "size_pt" and t == ann.TEXT:
                a["size"] = max(4, v / PT)
            elif k == "color_text_color" and t == ann.TEXT:
                a["color"] = v
            elif k == "color_stroke":
                if t == ann.TEXT:
                    a["stroke"] = v
                else:
                    a["color"] = v
            elif k == "color_fill":
                a["fill"] = v
            elif k == "fill_on":
                if v:
                    a["fill"] = a.get("fill") or "#FFD54F"
                else:
                    a["fill"] = None
            elif k == "alpha":
                a["alpha"] = int(round(v * 255 / 100.0))
            elif k == "text_alpha" and t == ann.TEXT:
                a["text_alpha"] = int(round(v * 255 / 100.0))
            elif k == "width_mm":
                a["width"] = max(1, v / 0.1)
            elif k == "point_mm" and t == ann.POINT:
                a["size"] = max(4, v / 0.1)
            elif k == "arrow" and t == ann.LINE:
                a["arrow"] = bool(v)

    @staticmethod
    def _apply_element(ov, region, ch):
        for k, v in ch.items():
            if k in ("family", "bold", "italic", "underline", "align"):
                ov[k] = v
            elif k == "size_pt":
                ov["size"] = max(4, int(round(v / PT)))
            elif k == "color_text_color":
                ov["color"] = v
            elif k == "text_alpha":
                ov["text_alpha"] = int(round(v * 255 / 100.0))
            elif k == "color_fill":
                ov["bg"] = v
            elif k == "fill_on":
                if v:
                    ov["bg"] = ov.get("bg") or "#FFF59D"
                else:
                    ov.pop("bg", None)
            elif k == "alpha":
                ov["bg_alpha"] = int(round(v * 255 / 100.0))
            elif k == "scale":
                ov["scale"] = max(0.1, v / 100.0)

    # ---- view --------------------------------------------------------------------------------
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.zoom.currentData() == 0:
            self.refresh()

    def refresh(self, *args):
        entries = self.owner.entries()
        while len(self.canvases) < len(entries):
            c = PageCanvas(self, len(self.canvases))
            self.column.addWidget(c, 0, Qt.AlignHCenter)
            self.canvases.append(c)
        for c in self.canvases[len(entries):]:
            c.hide()
        zoom = self.zoom.currentData()
        view = self.scroll.viewport().width() - 40
        width = max(300, view) if not zoom else round(794 * zoom)
        for c, entry in zip(self.canvases, entries):
            c.setFixedSize(width, round(width * PAGE_H / PAGE_W))
            c.invalidate()
            c.show()
        if self.selection and self.selection[0] >= len(entries):
            self.selection = None
        self.info.setText("{} page{}".format(len(entries), "" if len(entries) == 1 else "s"))
        self.update_buttons()

    def closeEvent(self, event):
        self.set_tool(SELECT)
        super().closeEvent(event)
