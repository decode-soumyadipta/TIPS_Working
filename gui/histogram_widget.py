"""
TIPS Pixel Frequency Distribution Widget
========================================

Shows how many pixels fall in each temperature interval for a thermal raster,
as both a plotted distribution and an exact numeric table.

The histogram is accumulated over *every* valid pixel by streaming the raster in
blocks, not from a subsample, so the counts are exact and the table can be used
directly as a quantitative result rather than as an indication.
"""

from __future__ import annotations

import csv
import math

import numpy as np
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QSplitter,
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


class HistogramPlot(QWidget):
    """Bar plot of pixel count against value, with mean and sigma markers."""

    bin_hovered = pyqtSignal(int)

    MARGIN_L = 74
    MARGIN_R = 18
    MARGIN_T = 26
    MARGIN_B = 46

    def __init__(self, parent=None):
        super().__init__(parent)
        self.counts = np.zeros(0, dtype=np.int64)
        self.edges = np.zeros(0, dtype=np.float64)
        self.mean = 0.0
        self.std = 0.0
        self.unit = ""
        self.log_scale = False
        self.hover_bin = -1
        self.setMouseTracking(True)
        self.setMinimumHeight(240)

    def set_data(self, counts, edges, mean, std, unit=""):
        self.counts = np.asarray(counts, dtype=np.int64)
        self.edges = np.asarray(edges, dtype=np.float64)
        self.mean = float(mean)
        self.std = float(std)
        self.unit = unit
        self.hover_bin = -1
        self.update()

    def set_log_scale(self, enabled: bool):
        self.log_scale = bool(enabled)
        self.update()

    def _plot_rect(self):
        w = max(1, self.width() - self.MARGIN_L - self.MARGIN_R)
        h = max(1, self.height() - self.MARGIN_T - self.MARGIN_B)
        return self.MARGIN_L, self.MARGIN_T, w, h

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(theme.BG_SURFACE))

        if self.counts.size == 0 or self.edges.size < 2:
            p.setPen(QPen(QColor(theme.TEXT_DIM)))
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(self.rect(), Qt.AlignCenter, "Select a raster and click Compute")
            return

        mx, my, pw, ph = self._plot_rect()
        p.fillRect(QRectF(mx, my, pw, ph), QColor(theme.BG_INPUT))

        v_min, v_max = float(self.edges[0]), float(self.edges[-1])
        v_span = (v_max - v_min) or 1e-9

        # A thermal histogram is usually dominated by one enormous background
        # mode, which on a linear axis flattens every hotspot bin to invisibility.
        # The log option is what makes the tail -- the part an analyst cares
        # about -- actually readable.
        if self.log_scale:
            disp = np.log10(self.counts.astype(np.float64) + 1.0)
        else:
            disp = self.counts.astype(np.float64)
        c_max = float(disp.max()) if disp.size else 1.0
        c_max = c_max if c_max > 0 else 1.0

        def to_x(v):
            return mx + (v - v_min) / v_span * pw

        # ── Grid + axes ─────────────────────────────────────────────────────
        f8 = QFont("Segoe UI")
        f8.setPixelSize(9)
        p.setFont(f8)
        grid = QPen(QColor(theme.BORDER), 1)
        grid.setCosmetic(True)
        # Nice 1-2-5 ticks: on a log axis the ticks are placed on the true
        # count scale (10^k), not on evenly spaced log positions.
        if self.log_scale:
            y_ticks = [(math.log10(10 ** k + 1.0), 10 ** k) for k in range(0, int(c_max) + 1)]
        else:
            yt, ystep = nice_ticks(0.0, c_max, 5)
            y_ticks = [(v, v) for v in yt]
        for pos, val in y_ticks:
            y = my + ph - (pos / c_max) * ph
            if y < my - 0.5:
                continue
            p.setPen(grid)
            p.drawLine(QPointF(mx, y), QPointF(mx + pw, y))
            p.setPen(QPen(QColor(theme.TEXT_DIM)))
            p.drawText(QRectF(0, y - 8, self.MARGIN_L - 6, 16),
                       Qt.AlignRight | Qt.AlignVCenter, _compact(val))

        xt, xstep = nice_ticks(v_min, v_max, max(3, int(pw / 70)))
        for val in xt:
            x = mx + (val - v_min) / v_span * pw
            p.setPen(grid)
            p.drawLine(QPointF(x, my), QPointF(x, my + ph))
            p.setPen(QPen(QColor(theme.TEXT_DIM)))
            p.drawText(QRectF(x - 40, my + ph + 4, 80, 16),
                       Qt.AlignHCenter, tick_label(val, xstep))

        # ── Bars ────────────────────────────────────────────────────────────
        n_bins = len(self.counts)
        bar_w = pw / max(1, n_bins)
        p.setPen(Qt.NoPen)
        base_col = QColor(theme.BLUE)
        hot_col = QColor(theme.RED)
        for i in range(n_bins):
            if disp[i] <= 0:
                continue
            bh = (disp[i] / c_max) * ph
            x = mx + i * bar_w
            # Colour by position in the value range so the hot tail reads as hot.
            t = i / max(1, n_bins - 1)
            col = QColor(
                int(base_col.red() + (hot_col.red() - base_col.red()) * t),
                int(base_col.green() + (hot_col.green() - base_col.green()) * t),
                int(base_col.blue() + (hot_col.blue() - base_col.blue()) * t),
                235 if i != self.hover_bin else 255,
            )
            p.setBrush(QBrush(col))
            p.drawRect(QRectF(x, my + ph - bh, max(1.0, bar_w - 0.5), bh))

        # ── Mean / sigma markers ────────────────────────────────────────────
        markers = [
            (self.mean, "mean", QColor(theme.TEXT)),
            (self.mean + self.std, "+1s", QColor(theme.GREEN)),
            (self.mean + 2 * self.std, "+2s", QColor(theme.AMBER)),
            (self.mean + 3 * self.std, "+3s", QColor(theme.RED)),
        ]
        p.setFont(QFont("Segoe UI", 8, QFont.Normal))
        for val, lab, col in markers:
            if not (v_min <= val <= v_max):
                continue
            x = to_x(val)
            p.setPen(QPen(col, 1.3, Qt.DashLine))
            p.drawLine(QPointF(x, my), QPointF(x, my + ph))
            p.setPen(QPen(col))
            p.drawText(QPointF(x + 3, my + 11), lab)

        # ── Hover readout ───────────────────────────────────────────────────
        if 0 <= self.hover_bin < n_bins:
            lo = self.edges[self.hover_bin]
            hi = self.edges[self.hover_bin + 1]
            x = mx + (self.hover_bin + 0.5) * bar_w
            p.setPen(QPen(QColor(theme.TEXT), 1, Qt.DotLine))
            p.drawLine(QPointF(x, my), QPointF(x, my + ph))
            p.setPen(QPen(QColor(theme.TEXT_HEADING)))
            p.setFont(QFont("Segoe UI", 8, QFont.Normal))
            p.drawText(
                QPointF(mx + 6, my + ph - 6),
                f"[{lo:.3f} .. {hi:.3f}] {self.unit}   {self.counts[self.hover_bin]:,} px",
            )

        # ── Frame + axis titles ─────────────────────────────────────────────
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(theme.BORDER_STRONG), 1.4))
        p.drawRect(QRectF(mx, my, pw, ph))

        p.setPen(QPen(QColor(theme.TEXT_DIM)))
        p.setFont(QFont("Segoe UI", 8, QFont.Normal))
        p.drawText(QRectF(mx, my - 20, pw, 16), Qt.AlignLeft,
                   f"Pixel count{' (log10)' if self.log_scale else ''}")
        p.drawText(QRectF(mx, my + ph + 22, pw, 16), Qt.AlignHCenter,
                   f"Value ({self.unit})" if self.unit else "Value")

    def mouseMoveEvent(self, event):
        if self.counts.size == 0:
            return
        mx, my, pw, ph = self._plot_rect()
        x = event.pos().x()
        if mx <= x <= mx + pw:
            idx = int((x - mx) / pw * len(self.counts))
            idx = max(0, min(len(self.counts) - 1, idx))
            if idx != self.hover_bin:
                self.hover_bin = idx
                self.bin_hovered.emit(idx)
                self.update()
        elif self.hover_bin != -1:
            self.hover_bin = -1
            self.bin_hovered.emit(-1)
            self.update()

    def leaveEvent(self, event):
        if self.hover_bin != -1:
            self.hover_bin = -1
            self.bin_hovered.emit(-1)
            self.update()
        super().leaveEvent(event)


def _compact(v: float) -> str:
    """Short human-readable count label for the y axis."""
    v = float(v)
    if v >= 1e9:
        return f"{v / 1e9:.1f}B"
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{v:.0f}"


class HistogramDialog(QDialog):
    """Full-size distribution view: plot above, exact bin table below."""

    def __init__(self, hist: dict, layer_name: str, unit: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"TIPS - Pixel Frequency Distribution: {layer_name}")
        self.resize(940, 700)
        self.setStyleSheet(theme.GLOBAL_QSS)
        self.hist = hist
        self.unit = unit

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        stats = QLabel(
            f"<b>{hist['valid_pixels']:,}</b> valid pixels &nbsp;|&nbsp; "
            f"NoData <b>{hist['nodata_pixels']:,}</b> &nbsp;|&nbsp; "
            f"Range <b>{hist['min']:.4f}</b> to <b>{hist['max']:.4f}</b> {unit} &nbsp;|&nbsp; "
            f"Mean <b>{hist['mean']:.4f}</b> &nbsp;|&nbsp; "
            f"Std Dev <b>{hist['std']:.4f}</b> &nbsp;|&nbsp; "
            f"Median <b>{hist['median']:.4f}</b>",
            self,
        )
        stats.setStyleSheet(theme.label_style(theme.FONT_SIZE, color=theme.TEXT))
        stats.setWordWrap(True)
        root.addWidget(stats)

        splitter = QSplitter(Qt.Vertical, self)

        self.plot = HistogramPlot(splitter)
        self.plot.set_data(hist["counts"], hist["bin_edges"], hist["mean"], hist["std"], unit)
        splitter.addWidget(self.plot)

        self.table = QTableWidget(0, 5, splitter)
        self.table.setHorizontalHeaderLabels(
            [f"From ({unit})", f"To ({unit})", "Pixel Count", "% of Valid", "Cumulative %"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        splitter.addWidget(self.table)
        splitter.setSizes([340, 300])
        root.addWidget(splitter, 1)

        self._fill_table()

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.btn_log = QPushButton("Log Scale", self)
        self.btn_log.setCheckable(True)
        self.btn_log.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_log.setToolTip(
            "Thermal scenes are dominated by one huge background mode. A log "
            "count axis makes the hotspot tail visible."
        )
        self.btn_log.toggled.connect(self.plot.set_log_scale)
        btn_row.addWidget(self.btn_log)

        btn_copy = QPushButton(get_icon("copy"), "Copy Table", self)
        btn_copy.setStyleSheet(SECONDARY_BUTTON_STYLE)
        btn_copy.clicked.connect(self._copy)
        btn_row.addWidget(btn_copy)

        btn_csv = QPushButton(get_icon("export"), "Export CSV", self)
        btn_csv.setStyleSheet(SECONDARY_BUTTON_STYLE)
        btn_csv.clicked.connect(self._export_csv)
        btn_row.addWidget(btn_csv)

        btn_row.addStretch()

        btn_close = QPushButton("Close", self)
        btn_close.setStyleSheet(SECONDARY_BUTTON_STYLE)
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _rows(self) -> list[list[str]]:
        counts = self.hist["counts"]
        edges = self.hist["bin_edges"]
        total = max(1, self.hist["valid_pixels"])
        out = []
        cum = 0
        for i, c in enumerate(counts):
            cum += int(c)
            out.append([
                f"{edges[i]:.4f}",
                f"{edges[i + 1]:.4f}",
                f"{int(c)}",
                f"{100.0 * int(c) / total:.4f}",
                f"{100.0 * cum / total:.4f}",
            ])
        return out

    def _fill_table(self):
        rows = self._rows()
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                item = QTableWidgetItem(f"{int(val):,}" if c == 2 else val)
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)

    def _copy(self):
        header = [self.table.horizontalHeaderItem(c).text()
                  for c in range(self.table.columnCount())]
        lines = ["\t".join(header)]
        lines += ["\t".join(r) for r in self._rows()]
        QApplication.clipboard().setText("\n".join(lines))

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Distribution", "pixel_frequency.csv", "CSV files (*.csv)"
        )
        if not path:
            return
        header = [self.table.horizontalHeaderItem(c).text()
                  for c in range(self.table.columnCount())]
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(self._rows())


class HistogramWidget(CollapsibleCard):
    """Card UI that computes and displays a pixel frequency distribution."""

    run_requested = pyqtSignal(dict)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Pixel Frequency Distribution",
            parent=parent,
            initially_expanded=False,
        )
        self.iface = iface
        self._last_hist = None

        layout = self.contentLayout()
        layout.setSpacing(6)

        hint = QLabel(
            "Counts how many pixels fall in each value interval, over every "
            "valid pixel in the raster.",
            self,
        )
        hint.setStyleSheet(theme.hint_style())
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.combo_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_layer, "RasterLayer")
        layout.addWidget(self.combo_layer)

        row = QHBoxLayout()
        row.setSpacing(6)

        lbl_band = QLabel("Band:", self)
        lbl_band.setStyleSheet(theme.field_label_style())
        row.addWidget(lbl_band)

        self.spin_band = QSpinBox(self)
        self.spin_band.setRange(1, 512)
        self.spin_band.setValue(1)
        row.addWidget(self.spin_band)

        lbl_bins = QLabel("Intervals:", self)
        lbl_bins.setStyleSheet(theme.field_label_style())
        row.addWidget(lbl_bins)

        self.combo_bins = QComboBox(self)
        for n in (32, 64, 128, 256, 512, 1024):
            self.combo_bins.addItem(str(n), n)
        self.combo_bins.setCurrentIndex(3)
        row.addWidget(self.combo_bins, 1)
        layout.addLayout(row)

        self.plot = HistogramPlot(self)
        self.plot.setMinimumHeight(170)
        layout.addWidget(self.plot)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)

        self.btn_run = QPushButton(get_icon("chart", color="#FFFFFF"), "Compute", self)
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(self._on_run_clicked)
        btn_row.addWidget(self.btn_run, 1)

        self.btn_detail = QPushButton("Table & Full View", self)
        self.btn_detail.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_detail.setEnabled(False)
        self.btn_detail.clicked.connect(self._open_detail)
        btn_row.addWidget(self.btn_detail)
        layout.addLayout(btn_row)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

    def _current_source(self):
        layer = self.combo_layer.currentLayer()
        if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            return None, None
        return layer, layer.source().split("|")[0]

    def _on_run_clicked(self):
        layer, path = self._current_source()
        if not path:
            self.lbl_status.setText("Select a valid raster layer first.")
            return
        self.lbl_status.setText("Computing distribution over all valid pixels...")
        self.run_requested.emit({
            "task_type": "histogram",
            "input_path": path,
            "layer_name": layer.name(),
            "band": self.spin_band.value(),
            "bins": self.combo_bins.currentData(),
        })

    def set_result(self, hist: dict, layer_name: str = ""):
        """Displays a computed histogram returned by the background task."""
        self._last_hist = (hist, layer_name or "raster")
        self.plot.set_data(
            hist["counts"], hist["bin_edges"], hist["mean"], hist["std"], self._unit()
        )
        self.btn_detail.setEnabled(True)
        self.lbl_status.setText(
            f"{hist['valid_pixels']:,} valid pixels in {hist['bins']} intervals "
            f"(range {hist['min']:.3f} to {hist['max']:.3f}, "
            f"mean {hist['mean']:.3f}, sd {hist['std']:.3f})."
        )

    def _unit(self) -> str:
        # The raster carries no unit metadata, so infer the temperature scale
        # from the value range: Kelvin surface temperatures never sit near zero.
        if not self._last_hist:
            return ""
        hist = self._last_hist[0]
        return "K" if float(hist["mean"]) > 120.0 else "°C"

    def _open_detail(self):
        if not self._last_hist:
            return
        hist, name = self._last_hist
        dlg = HistogramDialog(
            hist, name, self._unit(),
            parent=self.iface.mainWindow() if self.iface else self,
        )
        dlg.exec_()

    def set_enabled(self, enabled: bool):
        self.btn_run.setEnabled(enabled)
        self.combo_layer.setEnabled(enabled)
        self.spin_band.setEnabled(enabled)
        self.combo_bins.setEnabled(enabled)
