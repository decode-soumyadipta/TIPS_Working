"""
TIPS Classification Tools
=========================

Partitions a continuous thermal raster into discrete, coloured classes using the
interval methods analysts expect from a professional desktop GIS:

* **Natural Breaks (Jenks)** -- minimises within-class variance; the default,
  because it follows the data's own structure instead of imposing a grid on it.
* **Equal Interval** -- constant class width; comparable across scenes.
* **Quantile** -- equal pixel count per class; maximises visual contrast.
* **Standard Deviation** -- classes at mean +/- k sigma; the natural framing for
  thermal anomaly work, where "how unusual" matters more than "how hot".
* **Geometric Interval** -- geometrically growing widths, for the strongly
  skewed distributions typical of hotspot scenes.
* **Manual** -- break values placed by the analyst, by dragging them directly on
  the histogram or typing them in.

The result is a classified GeoTIFF with an embedded colour table, saved to the
project's output folder and added to the Layers panel with a matching paletted
renderer, so the classification reads correctly both in QGIS and in any other
GIS that opens the file later.
"""

from __future__ import annotations

import os

import numpy as np
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor, QCursor, QFont, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.core import QgsMapLayerProxyModel, QgsRasterLayer
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from .icons import get_icon
    from . import theme
    from .plot_widget import nice_ticks, tick_label
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from gui.icons import get_icon
    from gui import theme
    from gui.plot_widget import nice_ticks, tick_label


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


METHOD_LABELS = [
    ("Natural Breaks (Jenks)", "natural_breaks"),
    ("Equal Interval", "equal_interval"),
    ("Quantile (Equal Count)", "quantile"),
    ("Standard Deviation", "std_dev"),
    ("Geometric Interval", "geometric_interval"),
    ("Manual Breaks", "manual"),
]

RAMP_LABELS = [
    ("Thermal", "thermal"),
    ("Turbo", "turbo"),
    ("Viridis", "viridis"),
    ("Magma", "magma"),
    ("Red-Blue", "red_blue"),
    ("Grayscale", "grayscale"),
]


class BreakEditorPlot(QWidget):
    """Histogram with draggable class-break lines.

    Dragging a break directly on the distribution is the whole point of the
    manual mode: the analyst can see the population being split while choosing
    where to split it, instead of typing numbers blind and re-running to find
    out what they did.
    """

    breaks_changed = pyqtSignal(list)

    MARGIN_L = 10
    MARGIN_R = 10
    MARGIN_T = 18
    MARGIN_B = 20
    GRAB_PX = 6

    def __init__(self, parent=None):
        super().__init__(parent)
        self.counts = np.zeros(0, dtype=np.int64)
        self.edges = np.zeros(0, dtype=np.float64)
        self.breaks: list[float] = []
        self.colors: list[tuple] = []
        self.unit = ""
        self.log_scale = True
        self.editable = False
        self._drag_idx = -1
        self.setMouseTracking(True)
        self.setMinimumHeight(250)

    def set_histogram(self, counts, edges, unit=""):
        self.counts = np.asarray(counts, dtype=np.int64)
        self.edges = np.asarray(edges, dtype=np.float64)
        self.unit = unit
        self.update()

    def set_breaks(self, breaks, colors=None):
        self.breaks = sorted(float(b) for b in breaks)
        if colors is not None:
            self.colors = list(colors)
        self.update()

    def set_editable(self, editable: bool):
        self.editable = bool(editable)
        if not editable:
            self._drag_idx = -1
            self.unsetCursor()
        self.update()

    # ── Geometry ────────────────────────────────────────────────────────────

    def _plot_rect(self):
        w = max(1, self.width() - self.MARGIN_L - self.MARGIN_R)
        h = max(1, self.height() - self.MARGIN_T - self.MARGIN_B)
        return self.MARGIN_L, self.MARGIN_T, w, h

    def _v_range(self):
        if self.edges.size < 2:
            return 0.0, 1.0
        return float(self.edges[0]), float(self.edges[-1])

    def _to_x(self, v):
        mx, _, pw, _ = self._plot_rect()
        v_min, v_max = self._v_range()
        return mx + (v - v_min) / ((v_max - v_min) or 1e-9) * pw

    def _to_value(self, x):
        mx, _, pw, _ = self._plot_rect()
        v_min, v_max = self._v_range()
        return v_min + (x - mx) / pw * (v_max - v_min)

    def _hit_break(self, pos):
        for i, b in enumerate(self.breaks):
            if abs(pos.x() - self._to_x(b)) <= self.GRAB_PX:
                return i
        return -1

    # ── Painting ────────────────────────────────────────────────────────────

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG_SURFACE))

        if self.counts.size == 0:
            p.setPen(QPen(QColor(theme.TEXT_DIM)))
            p.drawText(self.rect(), Qt.AlignCenter, "Load a raster to see its distribution")
            return

        mx, my, pw, ph = self._plot_rect()
        p.fillRect(QRectF(mx, my, pw, ph), QColor(theme.BG_INPUT))

        disp = (np.log10(self.counts.astype(np.float64) + 1.0)
                if self.log_scale else self.counts.astype(np.float64))
        c_max = float(disp.max()) or 1.0

        v_min, v_max = self._v_range()
        edges_all = [v_min] + list(self.breaks) + [v_max]

        # Bars, tinted by the class each falls into so the current
        # classification is visible directly on the distribution.
        n_bins = len(self.counts)
        bar_w = pw / max(1, n_bins)
        p.setPen(Qt.NoPen)
        for i in range(n_bins):
            if disp[i] <= 0:
                continue
            centre = (self.edges[i] + self.edges[i + 1]) / 2.0
            cls = int(np.searchsorted(np.asarray(self.breaks, dtype=np.float64), centre))
            cls = max(0, min(cls, max(0, len(edges_all) - 2)))
            if cls < len(self.colors):
                r, g, b = self.colors[cls]
                col = QColor(r, g, b, 235)
            else:
                col = QColor(theme.BLUE)
            bh = (disp[i] / c_max) * ph
            p.setBrush(QBrush(col))
            p.drawRect(QRectF(mx + i * bar_w, my + ph - bh, max(1.0, bar_w - 0.4), bh))

        # Axis labels
        f8 = QFont("Segoe UI")
        f8.setPixelSize(9)
        p.setFont(f8)
        grid = QPen(QColor(theme.BORDER), 1)
        grid.setCosmetic(True)
        xt, xstep = nice_ticks(v_min, v_max, max(3, int(pw / 70)))
        for val in xt:
            x = self._to_x(val)
            p.setPen(grid)
            p.drawLine(QPointF(x, my), QPointF(x, my + ph))
            p.setPen(QPen(QColor(theme.TEXT_DIM)))
            p.drawText(QRectF(x - 40, my + ph + 4, 80, 16), Qt.AlignHCenter, tick_label(val, xstep))

        # Break lines with grab handles. Labels sit in small pills along the
        # top of the plot, staggered over three rows so neighbouring breaks
        # never overprint each other.
        small = QFont("Segoe UI")
        small.setPixelSize(9)
        p.setFont(small)
        fm = p.fontMetrics()
        p.setRenderHint(QPainter.Antialiasing, True)
        for i, b in enumerate(self.breaks):
            x = self._to_x(b)
            active = (i == self._drag_idx)
            pen = QPen(QColor(theme.TEXT_HEADING), 1.6 if active else 1.0, Qt.SolidLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawLine(QPointF(x, my), QPointF(x, my + ph))
            if self.editable:
                p.setBrush(QBrush(QColor(theme.ACCENT)))
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(x - 4, my + ph - 9, 8, 9), 2, 2)
                p.setBrush(Qt.NoBrush)
            text = tick_label(b, abs(self._v_range()[1] - self._v_range()[0]) / 1000.0)
            tw = (fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)) + 6
            ty = my + 2 + 12 * (i % 3)
            tx = min(max(mx, x - tw / 2.0), mx + pw - tw)
            p.fillRect(QRectF(tx, ty, tw, 11), QColor(20, 21, 24, 220))
            p.setPen(QPen(QColor(theme.TEXT_HEADING)))
            p.drawText(QRectF(tx, ty, tw, 11), Qt.AlignCenter, text)
        p.setRenderHint(QPainter.Antialiasing, False)

        frame = QPen(QColor(theme.BORDER_STRONG), 1)
        frame.setCosmetic(True)
        p.setBrush(Qt.NoBrush)
        p.setPen(frame)
        p.drawRect(QRectF(mx, my, pw, ph))

        p.setPen(QPen(QColor(theme.TEXT_DIM)))
        p.setFont(small)
        hint = ("Drag a handle to move a break. Double click adds or removes a break."
                if self.editable else "Log-scaled pixel counts. Manual Breaks enables dragging.")
        p.drawText(QRectF(mx, my - 15, pw, 12), Qt.AlignLeft, hint)

    # ── Interaction ─────────────────────────────────────────────────────────

    def mouseMoveEvent(self, event):
        if not self.editable:
            return
        if self._drag_idx >= 0:
            v_min, v_max = self._v_range()
            val = float(np.clip(self._to_value(event.pos().x()), v_min, v_max))
            self.breaks[self._drag_idx] = val
            # Re-sort while keeping hold of the handle the user is dragging,
            # so dragging one break past another does not swap which line moves.
            ordered = sorted(range(len(self.breaks)), key=lambda i: self.breaks[i])
            self._drag_idx = ordered.index(self._drag_idx)
            self.breaks = [self.breaks[i] for i in ordered]
            self.breaks_changed.emit(list(self.breaks))
            self.update()
        else:
            self.setCursor(
                QCursor(Qt.SizeHorCursor) if self._hit_break(event.pos()) >= 0
                else QCursor(Qt.ArrowCursor)
            )

    def mousePressEvent(self, event):
        if self.editable and event.button() == Qt.LeftButton:
            self._drag_idx = self._hit_break(event.pos())
            if self._drag_idx >= 0:
                self.update()

    def mouseReleaseEvent(self, event):
        if self._drag_idx >= 0:
            self._drag_idx = -1
            self.breaks_changed.emit(list(self.breaks))
            self.update()

    def mouseDoubleClickEvent(self, event):
        if not self.editable:
            return
        hit = self._hit_break(event.pos())
        if hit >= 0:
            if len(self.breaks) > 1:
                self.breaks.pop(hit)
        else:
            mx, my, pw, ph = self._plot_rect()
            if not (mx <= event.pos().x() <= mx + pw and my <= event.pos().y() <= my + ph):
                return
            v_min, v_max = self._v_range()
            val = float(np.clip(self._to_value(event.pos().x()), v_min, v_max))
            self.breaks.append(val)
            self.breaks.sort()
        self.breaks_changed.emit(list(self.breaks))
        self.update()


class ClassificationWidget(CollapsibleCard):
    """Card UI for building and applying a raster classification."""

    run_requested = pyqtSignal(dict)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Classification Tools",
            parent=parent,
            initially_expanded=False,
        )
        self.iface = iface
        self._hist = None
        self._breaks_result = None

        layout = self.contentLayout()
        layout.setSpacing(6)

        self.combo_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_layer, "RasterLayer")
        self.combo_layer.layerChanged.connect(self._on_layer_changed)
        layout.addWidget(self.combo_layer)

        # ── Method / classes / ramp ─────────────────────────────────────────
        row1 = QHBoxLayout()
        row1.setSpacing(6)

        lbl_m = QLabel("Method:", self)
        lbl_m.setStyleSheet(theme.field_label_style())
        row1.addWidget(lbl_m)

        self.combo_method = QComboBox(self)
        for label, key in METHOD_LABELS:
            self.combo_method.addItem(label, key)
        self.combo_method.currentIndexChanged.connect(self._on_method_changed)
        row1.addWidget(self.combo_method, 1)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)

        lbl_n = QLabel("Classes:", self)
        lbl_n.setStyleSheet(theme.field_label_style())
        row2.addWidget(lbl_n)

        self.spin_classes = QSpinBox(self)
        self.spin_classes.setRange(2, 24)
        self.spin_classes.setValue(5)
        self.spin_classes.valueChanged.connect(self._request_breaks)
        row2.addWidget(self.spin_classes)

        lbl_r = QLabel("Colours:", self)
        lbl_r.setStyleSheet(theme.field_label_style())
        row2.addWidget(lbl_r)

        self.combo_ramp = QComboBox(self)
        for label, key in RAMP_LABELS:
            self.combo_ramp.addItem(label, key)
        self.combo_ramp.currentIndexChanged.connect(self._request_breaks)
        row2.addWidget(self.combo_ramp, 1)
        layout.addLayout(row2)

        # ── Manual break entry ──────────────────────────────────────────────
        self.manual_row = QWidget(self)
        mrow = QHBoxLayout(self.manual_row)
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(6)

        lbl_mb = QLabel("Breaks:", self.manual_row)
        lbl_mb.setStyleSheet(theme.field_label_style())
        mrow.addWidget(lbl_mb)

        self.edit_breaks = QLineEdit(self.manual_row)
        self.edit_breaks.setPlaceholderText("e.g. 5, 12.5, 20, 31")
        self.edit_breaks.setToolTip(
            "Comma-separated break values, or drag the handles on the histogram."
        )
        self.edit_breaks.editingFinished.connect(self._on_manual_text_changed)
        mrow.addWidget(self.edit_breaks, 1)

        self.manual_row.setVisible(False)
        layout.addWidget(self.manual_row)

        # ── Distribution + break editor ─────────────────────────────────────
        self.plot = BreakEditorPlot(self)
        self.plot.setMinimumHeight(170)
        self.plot.breaks_changed.connect(self._on_plot_breaks_changed)
        layout.addWidget(self.plot)

        # ── Class table ─────────────────────────────────────────────────────
        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(["Class", "Range", "Pixels", "% of Valid"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setMaximumHeight(150)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        layout.addWidget(self.table)

        # ── Actions ─────────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)

        self.btn_analyse = QPushButton(get_icon("chart"), "Analyse", self)
        self.btn_analyse.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_analyse.setToolTip("Compute the distribution and preview the class breaks.")
        self.btn_analyse.clicked.connect(self._on_analyse_clicked)
        btn_row.addWidget(self.btn_analyse)

        self.btn_run = QPushButton(get_icon("layers", color="#FFFFFF"), "Create Classified Raster", self)
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(self._on_run_clicked)
        self.btn_run.setEnabled(False)
        btn_row.addWidget(self.btn_run, 1)
        layout.addLayout(btn_row)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

    # ── State ───────────────────────────────────────────────────────────────

    def _current_source(self):
        layer = self.combo_layer.currentLayer()
        if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            return None, None
        return layer, layer.source().split("|")[0]

    def _on_layer_changed(self, *_):
        # The previous scene's distribution says nothing about this one, so it
        # is cleared rather than left on screen looking current.
        self._hist = None
        self._breaks_result = None
        self.plot.set_histogram([], [])
        self.table.setRowCount(0)
        self.btn_run.setEnabled(False)
        self.lbl_status.setText("")

    def _on_method_changed(self):
        is_manual = self.combo_method.currentData() == "manual"
        self.manual_row.setVisible(is_manual)
        self.spin_classes.setEnabled(not is_manual)
        self.plot.set_editable(is_manual)
        self._request_breaks()

    def _on_analyse_clicked(self):
        layer, path = self._current_source()
        if not path:
            self.lbl_status.setText("Select a valid raster layer first.")
            return
        self.lbl_status.setText("Computing distribution...")
        self.run_requested.emit({
            "task_type": "classification_analyse",
            "input_path": path,
            "layer_name": layer.name(),
            "band": 1,
            "bins": 1024,
            "method": self.combo_method.currentData(),
            "n_classes": self.spin_classes.value(),
            "ramp": self.combo_ramp.currentData(),
            "manual_breaks": self._parse_manual_breaks(),
        })

    def _request_breaks(self):
        """Recomputes breaks locally when a histogram is already available."""
        if not self._hist:
            return
        self.run_requested.emit({
            "task_type": "classification_breaks",
            "hist": self._hist,
            "method": self.combo_method.currentData(),
            "n_classes": self.spin_classes.value(),
            "ramp": self.combo_ramp.currentData(),
            "manual_breaks": self._parse_manual_breaks(),
        })

    def _parse_manual_breaks(self) -> list[float]:
        text = self.edit_breaks.text().strip()
        if not text:
            return []
        out = []
        for chunk in text.replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                out.append(float(chunk))
            except ValueError:
                continue
        return sorted(out)

    def _on_manual_text_changed(self):
        if self.combo_method.currentData() == "manual":
            self._request_breaks()

    def _on_plot_breaks_changed(self, breaks):
        if self.combo_method.currentData() != "manual":
            return
        self.edit_breaks.blockSignals(True)
        self.edit_breaks.setText(", ".join(f"{b:.3f}" for b in breaks))
        self.edit_breaks.blockSignals(False)
        self._request_breaks()

    # ── Results in ──────────────────────────────────────────────────────────

    def set_histogram(self, hist: dict):
        self._hist = hist
        self.plot.set_histogram(hist["counts"], hist["bin_edges"], self._unit())
        if self.combo_method.currentData() == "manual" and not self.edit_breaks.text().strip():
            # Seed manual mode with an even split so there is something to drag.
            n = self.spin_classes.value()
            lo, hi = float(hist["min"]), float(hist["max"])
            seed = [lo + (hi - lo) * i / n for i in range(1, n)]
            self.edit_breaks.setText(", ".join(f"{b:.3f}" for b in seed))
        self._request_breaks()

    def set_breaks(self, breaks_result: dict, colors: list):
        self._breaks_result = breaks_result
        self._colors = colors
        self.plot.set_breaks(breaks_result["breaks"], colors)

        edges = breaks_result["edges"]
        counts = breaks_result["class_counts"]
        pcts = breaks_result["class_percent"]
        unit = self._unit()

        self.table.setRowCount(len(counts))
        for i in range(len(counts)):
            swatch = QTableWidgetItem(f"  {i + 1}")
            if i < len(colors):
                r, g, b = colors[i]
                swatch.setBackground(QColor(r, g, b))
                # Pick a legible text colour for this swatch from its own
                # luminance rather than assuming a light or dark background.
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                swatch.setForeground(QColor("#000000" if lum > 140 else "#FFFFFF"))
            self.table.setItem(i, 0, swatch)
            self.table.setItem(i, 1, QTableWidgetItem(
                f"{edges[i]:.3f} to {edges[i + 1]:.3f} {unit}"))
            self.table.setItem(i, 2, QTableWidgetItem(f"{counts[i]:,}"))
            self.table.setItem(i, 3, QTableWidgetItem(f"{pcts[i]:.2f} %"))

        self.btn_run.setEnabled(True)
        self.lbl_status.setText(
            f"{breaks_result['n_classes']} classes via "
            f"{self.combo_method.currentText()}."
        )

    def _unit(self) -> str:
        if not self._hist:
            return ""
        return "K" if float(self._hist["mean"]) > 120.0 else "°C"

    # ── Run ─────────────────────────────────────────────────────────────────

    def _on_run_clicked(self):
        layer, path = self._current_source()
        if not path or not self._breaks_result:
            QMessageBox.information(
                self, "Classification",
                "Click Analyse first so the class breaks can be computed.",
            )
            return
        self.lbl_status.setText("Writing classified raster...")
        self.run_requested.emit({
            "task_type": "classification_apply",
            "input_path": path,
            "input_layer": layer,
            "layer_name": layer.name(),
            "band": 1,
            "edges": self._breaks_result["edges"],
            "ramp": self.combo_ramp.currentData(),
            "method": self.combo_method.currentData(),
            "n_classes": self._breaks_result["n_classes"],
        })

    def set_status(self, text: str):
        self.lbl_status.setText(text)

    def set_enabled(self, enabled: bool):
        self.btn_run.setEnabled(enabled and self._breaks_result is not None)
        self.btn_analyse.setEnabled(enabled)
        self.combo_layer.setEnabled(enabled)
        self.combo_method.setEnabled(enabled)
        self.spin_classes.setEnabled(enabled and self.combo_method.currentData() != "manual")
        self.combo_ramp.setEnabled(enabled)
