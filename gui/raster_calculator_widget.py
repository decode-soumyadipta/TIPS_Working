"""
TIPS Raster Calculator
======================

Map algebra across up to eight single-band thermal rasters, with ArcGIS-style
conditional functions and a condition builder.

Outputs that pass pixels through unchanged -- e.g. ``Con(A > 35, A)`` -- keep
the source values to Float32 precision. The continuous palette is fitted to the result.
"""

from __future__ import annotations
try:
    from .ranges import stats_for, fit_legend
except ImportError:
    from gui.ranges import stats_for, fit_legend


import ast
import os

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QPushButton,
    QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import QgsProject

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from .styles import SECONDARY_BUTTON_STYLE
    from .icons import get_icon
    from . import theme
    from ..core import calculator_engine as ce
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from gui.styles import SECONDARY_BUTTON_STYLE
    from gui.icons import get_icon
    from gui import theme
    from core import calculator_engine as ce
    from core.path_manager import PathManager


FUNCTION_GROUPS = [
    ("Conditional", [("Con(condition, true, false)", "Con(, )"), ("SetNull(condition, value)", "SetNull(, )"),
                     ("IsNull(raster)", "IsNull()")]),
    ("Cell statistics", [("Mean(...)", "Mean(, )"), ("Max(...)", "Max(, )"), ("Min(...)", "Min(, )"),
                         ("Sum(...)", "Sum(, )"), ("Median(...)", "Median(, )"), ("Std(...)", "Std(, )"),
                         ("Range(...)", "Range(, )"), ("Count(...)", "Count(, )")]),
    ("Math", [("Abs(x)", "Abs()"), ("Sqrt(x)", "Sqrt()"), ("Exp(x)", "Exp()"), ("Log(x)", "Log()"),
              ("Log10(x)", "Log10()"), ("Power(x, p)", "Power(, )"), ("Round(x, digits)", "Round(, 2)"),
              ("Floor(x)", "Floor()"), ("Ceil(x)", "Ceil()"), ("Clip(x, low, high)", "Clip(, , )")]),
    ("Scene statistics", [("A.mean", "A.mean"), ("A.std", "A.std"), ("A.min", "A.min"),
                          ("A.max", "A.max"), ("A.median", "A.median")]),
]

OPERATORS = ["+", "-", "*", "/", "**", "(", ")", ">", ">=", "<", "<=", "==", "!=", "and", "or", "not"]
COND_OPS = [(">", ">"), (">=", ">="), ("<", "<"), ("<=", "<="), ("==", "=="), ("!=", "!=")]


class ConditionRow(QWidget):
    def __init__(self, letters, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        self.join = QComboBox(self)
        self.join.addItems(["and", "or"])
        self.join.setFixedWidth(46)
        self.lhs = QComboBox(self)
        self.lhs.setFixedWidth(40)
        self.op = QComboBox(self)
        for label, v in COND_OPS:
            self.op.addItem(label, v)
        self.op.setFixedWidth(44)
        self.rhs = QComboBox(self)
        self.rhs.setEditable(True)
        self.rhs.setToolTip("A number, or another raster letter")
        self.btn_del = QToolButton(self)
        self.btn_del.setIcon(get_icon("trash", size=13))
        for w in (self.join, self.lhs, self.op, self.rhs):
            lay.addWidget(w)
        lay.setStretch(3, 1)
        lay.addWidget(self.btn_del)
        self.set_letters(letters)
        self.rhs.setCurrentText("30")

    def set_letters(self, letters):
        cur_l, cur_r = self.lhs.currentText(), self.rhs.currentText()
        self.lhs.clear()
        self.lhs.addItems(letters)
        if cur_l in letters:
            self.lhs.setCurrentText(cur_l)
        self.rhs.clear()
        self.rhs.addItems(letters)
        self.rhs.setCurrentText(cur_r or "30")

    def expression(self):
        rhs = self.rhs.currentText().strip()
        return "({} {} {})".format(self.lhs.currentText(), self.op.currentData(), rhs)


class RasterCalculatorWidget(ToolPage):
    TITLE = "Raster Calculator"
    MAX_RASTERS = 8

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)

        # ── Rasters ─────────────────────────────────────────────────────────
        self.add_section("Rasters")
        self.slot_widget = QWidget(self)
        self.slot_grid = QGridLayout(self.slot_widget)
        self.slot_grid.setContentsMargins(0, 0, 0, 0)
        self.slot_grid.setHorizontalSpacing(6)
        self.slot_grid.setVerticalSpacing(4)
        self.slots = []
        self.add_widget(self.slot_widget)
        self.btn_add_slot = self.secondary_button("Add raster", self._add_slot, "add")
        self.add_widget(self.btn_add_slot)
        self._add_slot()
        self._add_slot()

        # ── Expression ──────────────────────────────────────────────────────
        self.add_section("Expression")
        bar = QWidget(self)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(3)
        self.combo_preset = QComboBox(self)
        self.combo_preset.addItem("Presets", "")
        for label, expr in ce.PRESETS:
            self.combo_preset.addItem(label, expr)
        self.combo_preset.activated.connect(self._apply_preset)
        bl.addWidget(self.combo_preset, 1)
        self.btn_funcs = QToolButton(self)
        self.btn_funcs.setText("Functions")
        self.btn_funcs.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.btn_funcs)
        for group, items in FUNCTION_GROUPS:
            sub = menu.addMenu(group)
            for label, text in items:
                act = sub.addAction(label)
                act.triggered.connect(lambda _c=False, t=text: self._insert(t))
        self.btn_funcs.setMenu(menu)
        bl.addWidget(self.btn_funcs)
        self.add_widget(bar)

        ops = QWidget(self)
        ol = QGridLayout(ops)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(2)
        for i, op in enumerate(OPERATORS):
            b = QToolButton(ops)
            b.setText(op)
            b.setMinimumWidth(26)
            b.setStyleSheet("QToolButton {{ border: 1px solid {}; padding: 2px 4px; font-family: Consolas; }}"
                            "QToolButton:hover {{ border-color: {}; }}".format(theme.BORDER_STRONG, theme.ACCENT))
            b.clicked.connect(lambda _c=False, t=op: self._insert(" {} ".format(t) if t not in "()" else t))
            ol.addWidget(b, i // 8, i % 8)
        self.add_widget(ops)

        self.editor = QPlainTextEdit(self)
        f = QFont("Consolas")
        f.setPixelSize(11)
        self.editor.setFont(f)
        self.editor.setPlaceholderText("Con(A > 35, A)")
        self.editor.setFixedHeight(58)
        self.editor.textChanged.connect(self._schedule_validate)
        self.add_widget(self.editor)
        self.lbl_valid = QLabel("", self)
        self.lbl_valid.setWordWrap(True)
        self.lbl_valid.setStyleSheet(theme.hint_style())
        self.form.addRow(self.lbl_valid)
        self._vtimer = QTimer(self)
        self._vtimer.setSingleShot(True)
        self._vtimer.setInterval(250)
        self._vtimer.timeout.connect(self._validate)

        # ── Condition builder ───────────────────────────────────────────────
        self.add_section("Condition builder")
        self.cond_box = QWidget(self)
        self.cond_lay = QVBoxLayout(self.cond_box)
        self.cond_lay.setContentsMargins(0, 0, 0, 0)
        self.cond_lay.setSpacing(3)
        self.cond_rows = []
        self.add_widget(self.cond_box)
        self._add_condition()

        crow = QWidget(self)
        cl = QHBoxLayout(crow)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        cl.addWidget(self.secondary_button("Add condition", self._add_condition, "add"))
        cl.addStretch(1)
        self.add_widget(crow)

        self.combo_true = QComboBox(self)
        self.combo_false = QComboBox(self)
        self.spin_true = QDoubleSpinBox(self)
        self.spin_false = QDoubleSpinBox(self)
        for sp in (self.spin_true, self.spin_false):
            sp.setRange(-1e9, 1e9)
            sp.setDecimals(4)
        self.spin_true.setValue(1)
        tr = QWidget(self)
        tl = QHBoxLayout(tr)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(4)
        tl.addWidget(self.combo_true, 1)
        tl.addWidget(self.spin_true)
        self.add_row("Where true", tr)
        fr = QWidget(self)
        fl = QHBoxLayout(fr)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(4)
        fl.addWidget(self.combo_false, 1)
        fl.addWidget(self.spin_false)
        self.add_row("Otherwise", fr)
        self.combo_true.currentIndexChanged.connect(self._sync_value_spins)
        self.combo_false.currentIndexChanged.connect(self._sync_value_spins)
        self.add_widget(self.secondary_button("Write expression", self._build_expression, "edit"))

        # ── Output ──────────────────────────────────────────────────────────
        self.add_section("Output")
        self.combo_ref = QComboBox(self)
        self.combo_ref.setToolTip("Raster whose extent, cell size and CRS define the output grid")
        self.add_row("Grid of", self.combo_ref)
        self.combo_resample = QComboBox(self)
        for label, key in (("Bilinear", "bilinear"), ("Nearest", "nearest"), ("Cubic", "cubic")):
            self.combo_resample.addItem(label, key)
        self.combo_resample.setToolTip("Used only for rasters on a different grid than the output")
        self.advanced_row("Resampling", self.combo_resample)
        self.combo_style = QComboBox(self)
        self.combo_style.setToolTip("Display the result with the palette of this input fitted to the output range")
        self.advanced_row("Palette from", self.combo_style)
        self.out = OutputRow("calculator", parent=self)
        self.add_row("File", self.out)
        self.add_run_button("Calculate", self._run)

        self._refresh_letters()

    # ── Raster slots ────────────────────────────────────────────────────────

    def _add_slot(self):
        n = len(self.slots)
        if n >= self.MAX_RASTERS:
            return
        letter = ce.RASTER_NAMES[n]
        lbl = QLabel(letter, self.slot_widget)
        lbl.setStyleSheet(theme.label_style(theme.FONT_SIZE, color=theme.ACCENT))
        lbl.setFixedWidth(12)
        combo = RasterCombo(self.slot_widget, allow_empty=n > 0)
        if n > 0:
            combo.setLayer(None)
        combo.layerChanged.connect(lambda _l: self._refresh_letters())
        self.slot_grid.addWidget(lbl, 2*n, 0)
        hint = QLabel(self.slot_widget)
        hint.setWordWrap(True)
        def update_range(*args):
            layer = combo.currentLayer()
            hint.clear()
            if layer and self.isVisible():
                try:
                    st = stats_for(layer)
                    hint.setText("Data   {:.9g}  to  {:.9g}".format(st.minimumValue, st.maximumValue))
                except Exception:
                    hint.setText("Range unavailable")
        combo.layerChanged.connect(update_range)
        combo.update_range = update_range
        self.slot_grid.addWidget(hint, 2*n+1, 1)
        self.slot_grid.addWidget(combo, 2*n, 1)
        self.slots.append((letter, combo))
        self._inputs.append(combo)
        self.btn_add_slot.setEnabled(len(self.slots) < self.MAX_RASTERS)
        self._refresh_letters()

    def showEvent(self, event):
        super().showEvent(event)
        for _, combo in self.slots:
            combo.update_range()

    def assigned(self):
        out = {}
        for letter, combo in self.slots:
            path = layer_path(combo.currentLayer())
            if path:
                out[letter] = path
        return out

    def _refresh_letters(self):
        letters = [l for l, _ in self.slots]
        for row in getattr(self, "cond_rows", []):
            row.set_letters(letters)
        if not hasattr(self, "combo_true"):
            return
        for combo, extra in ((self.combo_true, ["Value"]), (self.combo_false, ["NoData", "Value"])):
            cur = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for e in extra:
                combo.addItem(e, e)
            for l in letters:
                combo.addItem("Original values of {}".format(l), l)
            idx = combo.findData(cur)
            combo.setCurrentIndex(idx if idx >= 0 else (1 if combo is self.combo_true and letters else 0))
            combo.blockSignals(False)
        self._sync_value_spins()
        for combo, auto in ((self.combo_ref, None), (self.combo_style, "auto")):
            cur = combo.currentData()
            combo.clear()
            if auto:
                combo.addItem("Automatic", "auto")
                combo.addItem("None", "none")
            for l in letters:
                combo.addItem(l, l)
            idx = combo.findData(cur)
            combo.setCurrentIndex(max(0, idx))
        self._schedule_validate()

    # ── Editing helpers ─────────────────────────────────────────────────────

    def _insert(self, text):
        cur = self.editor.textCursor()
        cur.insertText(text)
        if "(" in text and text.endswith(")") and "," in text:
            cur.movePosition(cur.Left, cur.MoveAnchor, len(text) - text.index("(") - 1)
        elif text.endswith("()"):
            cur.movePosition(cur.Left, cur.MoveAnchor, 1)
        self.editor.setTextCursor(cur)
        self.editor.setFocus()

    def _apply_preset(self, idx):
        expr = self.combo_preset.itemData(idx)
        if expr:
            self.editor.setPlainText(expr)
        self.combo_preset.setCurrentIndex(0)

    def _add_condition(self):
        row = ConditionRow([l for l, _ in self.slots], self.cond_box)
        row.join.setVisible(bool(self.cond_rows))
        row.btn_del.clicked.connect(lambda _c=False, r=row: self._remove_condition(r))
        self.cond_rows.append(row)
        self.cond_lay.addWidget(row)
        self._inputs.append(row)

    def _remove_condition(self, row):
        if len(self.cond_rows) <= 1:
            return
        self.cond_rows.remove(row)
        row.setParent(None)
        row.deleteLater()
        if self.cond_rows:
            self.cond_rows[0].join.setVisible(False)

    def _sync_value_spins(self):
        self.spin_true.setVisible(self.combo_true.currentData() == "Value")
        self.spin_false.setVisible(self.combo_false.currentData() == "Value")

    def _build_expression(self):
        cond = ""
        for i, row in enumerate(self.cond_rows):
            part = row.expression()
            cond = part if i == 0 else "{} {} {}".format(cond, row.join.currentText(), part)
        t = self.combo_true.currentData()
        f = self.combo_false.currentData()
        tv = t if t != "Value" else _num(self.spin_true.value())
        if f == "NoData":
            expr = "Con({}, {})".format(cond, tv)
        else:
            fv = f if f != "Value" else _num(self.spin_false.value())
            expr = "Con({}, {}, {})".format(cond, tv, fv)
        self.editor.setPlainText(expr)

    def _schedule_validate(self):
        if hasattr(self, "_vtimer"):
            self._vtimer.start()

    def _validate(self):
        text = self.editor.toPlainText().strip()
        if not text:
            self.lbl_valid.setText("")
            return None
        res = ce.validate(text, list(self.assigned().keys()))
        color = theme.GREEN if res["ok"] else theme.RED
        self.lbl_valid.setStyleSheet(theme.label_style(theme.FONT_SIZE_SMALL, color=color))
        self.lbl_valid.setText(res["message"])
        return res

    # ── Run ─────────────────────────────────────────────────────────────────

    def _style_source(self, expr, refs):
        choice = self.combo_style.currentData()
        if choice == "none":
            return None
        if choice and choice != "auto":
            return choice
        # Automatic: the raster passed through by an outer Con(), else the only raster used.
        try:
            node = ast.parse(expr.strip(), mode="eval").body
            if isinstance(node, ast.Call) and getattr(node.func, "id", "").lower() in ("con", "setnull"):
                arg = node.args[1] if len(node.args) > 1 else None
                if isinstance(arg, ast.Name) and len(arg.id) == 1:
                    return arg.id.upper()
        except SyntaxError:
            pass
        return refs[0] if len(refs) == 1 else None

    def _run(self):
        res = self._validate()
        if not res or not res["ok"]:
            self.warn(res["message"] if res else "Enter an expression.")
            return
        rasters = self.assigned()
        refs = res["rasters"]
        expr = self.editor.toPlainText().strip()
        ref = self.combo_ref.currentData() or refs[0]
        if ref not in rasters:
            ref = refs[0]
        name = PathManager.stem("Calc", dict(self.slots)[ref].currentLayer().name(), "".join(refs))
        out_path = self.out.resolve(name)
        style_letter = self._style_source(expr, refs)
        style_layer = None
        if style_letter:
            for l, combo in self.slots:
                if l == style_letter:
                    style_layer = combo.currentLayer()

        def done(result):
            layer = self.loader.add_raster(result["output_path"], same_style_as=style_layer)
            self.set_status("{:,} valid pixels ({:.2f}% of the grid). Range {} to {}.".format(
                result["valid_pixels"], result["qualified_percent"],
                _num(result["min"]) if result["min"] is not None else "-",
                _num(result["max"]) if result["max"] is not None else "-"))

        self.submit("Raster Calculator", ce.run_calculation,
                    {"expression": expr, "rasters": rasters, "output_path": out_path,
                     "reference": ref, "resampling": self.combo_resample.currentData()}, done)


def _num(v):
    v = float(v)
    return str(int(v)) if v.is_integer() else "{:.9g}".format(v)
