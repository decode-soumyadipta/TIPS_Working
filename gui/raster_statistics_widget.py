"""
TIPS Raster Info & Statistics Widget
====================================

Tabular scene report for one or all loaded raster layers.

Each raster contributes one row carrying its acquisition context (date, and the
same instant expressed in UTC, IST and scene-local time, plus a day/night
classification), its spatial definition (CRS, size, pixel resolution, extent
corners) and its radiometric statistics (min, max, mean, standard deviation,
NoData).

Acquisition fields are read from the vendor metadata sidecar sitting next to the
image on disk. When no sidecar can be matched to a raster the acquisition
columns simply read "No metadata file found at the image folder" rather than
being filled with guesses -- an unknown acquisition time is reported as unknown.
"""

from __future__ import annotations
try:
    from .ranges import stats_for, fit_legend, stats_key, stats_path
except ImportError:
    from gui.ranges import stats_for, fit_legend, stats_key, stats_path


import csv
import math
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
)
import threading
from qgis.PyQt.QtCore import pyqtSignal
from qgis.core import QgsMapLayerProxyModel, QgsProject, QgsRasterBandStats, QgsRasterLayer
from qgis.gui import QgsMapLayerComboBox

try:
    from .collapsible_card import CollapsibleCard
    from .styles import SECONDARY_BUTTON_STYLE
    from .icons import get_icon
    from .format_utils import format_lonlat, format_nodata
    from . import theme
    from ..core.metadata_reader import read_acquisition_info
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import SECONDARY_BUTTON_STYLE
    from gui.icons import get_icon
    from gui.format_utils import format_lonlat, format_nodata
    from gui import theme
    from core.metadata_reader import read_acquisition_info


# Column order. Acquisition context first, because it is what determines whether
# two scenes are even comparable, then geometry, then radiometry.
try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


COLUMNS = [
    "Layer",
    "Acquisition Date",
    "Time (UTC)",
    "Time (IST)",
    "Time (Local)",
    "Day / Night",
    "CRS",
    "Size (W x H)",
    "Pixel Size",
    "Extent (corners)",
    "Band",
    "Min",
    "Max",
    "Mean",
    "Std Dev",
    "NoData",
    "Metadata File",
]

_NO_META = "No metadata file found at the image folder"


try:
    from .layer_combo import tag_raster_combo
except ImportError:
    from gui.layer_combo import tag_raster_combo

class RasterStatisticsWidget(CollapsibleCard):
    """Card UI listing acquisition, spatial and radiometric facts per raster.

    Everything except the pixel statistics is filled in at once. The statistics (which mean reading the
    image) are computed one band at a time in a worker thread and appear in the table as they finish,
    so a big multi-band image never freezes QGIS. Images over 8 million pixels per band are sampled;
    their figures are marked with a leading "~".
    """

    _stat_ready = pyqtSignal(int, int, dict)     # generation, table row, formatted values
    _stats_done = pyqtSignal(int)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Raster Info & Statistics",
            parent=parent,
            initially_expanded=False,
        )
        self.iface = iface
        self._generation = 0
        self._pending = 0
        self._stat_ready.connect(self._on_stat_ready)
        self._stats_done.connect(self._on_stats_done)

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── Scope ───────────────────────────────────────────────────────────
        scope_row = QHBoxLayout()
        scope_row.setContentsMargins(0, 0, 0, 0)
        scope_row.setSpacing(6)

        lbl_scope = QLabel("Scope:", self)
        lbl_scope.setStyleSheet(theme.field_label_style())
        scope_row.addWidget(lbl_scope)

        self.combo_scope = QComboBox(self)
        self.combo_scope.addItem("Selected layer", "one")
        self.combo_scope.addItem("All raster layers", "all")
        self.combo_scope.currentIndexChanged.connect(self._refresh)
        scope_row.addWidget(self.combo_scope, 1)
        layout.addLayout(scope_row)

        self.combo_layer = QgsMapLayerComboBox(self)
        tag_raster_combo(self.combo_layer)
        set_layer_filters(self.combo_layer, "RasterLayer")
        self.combo_layer.layerChanged.connect(self._refresh)
        layout.addWidget(self.combo_layer)

        # ── Table ───────────────────────────────────────────────────────────
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setMinimumHeight(180)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setStretchLastSection(True)
        layout.addWidget(self.table)

        self.lbl_summary = QLabel("", self)
        self.lbl_summary.setStyleSheet(theme.hint_style())
        self.lbl_summary.setWordWrap(True)
        layout.addWidget(self.lbl_summary)

        # ── Actions ─────────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)

        self.btn_refresh = QPushButton(get_icon("refresh"), "Refresh", self)
        self.btn_refresh.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_refresh.clicked.connect(self._refresh)
        btn_row.addWidget(self.btn_refresh)

        self.btn_copy = QPushButton(get_icon("copy"), "Copy", self)
        self.btn_copy.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_copy.setToolTip("Copy the table to the clipboard as tab-separated text.")
        self.btn_copy.clicked.connect(self._copy_table)
        btn_row.addWidget(self.btn_copy)

        self.btn_csv = QPushButton(get_icon("export"), "Export CSV", self)
        self.btn_csv.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_csv.clicked.connect(self._export_csv)
        btn_row.addWidget(self.btn_csv)

        btn_row.addStretch()
        layout.addLayout(btn_row)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh()

    # ── Data collection ─────────────────────────────────────────────────────

    def _target_layers(self) -> list:
        if self.combo_scope.currentData() == "all":
            return [
                lyr for lyr in QgsProject.instance().mapLayers().values()
                if isinstance(lyr, QgsRasterLayer) and lyr.isValid()
            ]
        layer = self.combo_layer.currentLayer()
        return [layer] if isinstance(layer, QgsRasterLayer) and layer.isValid() else []

    def _refresh(self):
        if not self.isVisible():
            return
        self.combo_layer.setEnabled(self.combo_scope.currentData() != "all")
        self.table.setRowCount(0)

        layers = self._target_layers()
        if not layers:
            self.lbl_summary.setText("No valid raster layer available.")
            return

        self._generation += 1
        gen = self._generation
        n_with_meta = 0
        jobs = []                                   # (table row, path, stamp, band) read in the worker
        for layer in layers:
            rows = self._rows_for_layer(layer)
            if rows and rows[0].get("_has_meta"):
                n_with_meta += 1
            for row in rows:
                key = row.pop("_stat_key", None)
                if key is not None:
                    jobs.append((self.table.rowCount(),) + key)
                self._append_row(row)

        self.table.resizeColumnsToContents()
        self._summary = (f"{len(layers)} raster layer(s) reported; "
                         f"{n_with_meta} with acquisition metadata, "
                         f"{len(layers) - n_with_meta} without.")
        self._pending = len(jobs)
        if jobs:
            self.lbl_summary.setText(self._summary + f"  Reading statistics (0 of {len(jobs)} bands)...")
            threading.Thread(target=self._compute_stats, args=(gen, jobs), daemon=True).start()
        else:
            self.lbl_summary.setText(self._summary)

    def _compute_stats(self, gen, jobs):
        """Worker thread: one band at a time. Touches only GDAL, never a QGIS layer or a widget."""
        for row, path, stamp, band in jobs:
            if gen != self._generation:
                return                              # a newer refresh superseded this one
            try:
                st = stats_path(path, stamp, band)
                values = {k: self._fmt(getattr(st, a), st.approximate)
                          for k, a in (("Min", "minimumValue"), ("Max", "maximumValue"),
                                       ("Mean", "mean"), ("Std Dev", "stdDev"))}
            except Exception:
                values = {k: "N/A" for k in ("Min", "Max", "Mean", "Std Dev")}
            self._stat_ready.emit(gen, row, values)
        self._stats_done.emit(gen)

    @staticmethod
    def _fmt(v, approximate=False) -> str:
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return "N/A"
        if not math.isfinite(fv):
            return "N/A"
        return ("~" if approximate else "") + f"{fv:.9g}"

    def _on_stat_ready(self, gen, row, values):
        if gen != self._generation or row >= self.table.rowCount():
            return
        for key, text in values.items():
            item = self.table.item(row, COLUMNS.index(key))
            if item is not None:
                item.setText(text)
        self._pending -= 1
        if self._pending > 0:
            self.lbl_summary.setText(self._summary + f"  Reading statistics ({self._pending} bands left)...")

    def _on_stats_done(self, gen):
        if gen == self._generation:
            self.lbl_summary.setText(self._summary)

    def _rows_for_layer(self, layer: QgsRasterLayer) -> list[dict]:
        provider = layer.dataProvider()
        extent = layer.extent()
        crs = layer.crs()
        source = layer.source()

        # Acquisition metadata from the sidecar beside the image on disk.
        info = {"found": False, "message": _NO_META}
        if source and os.path.isfile(source.split("|")[0]):
            try:
                info = read_acquisition_info(source.split("|")[0])
            except Exception as exc:
                info = {"found": False, "message": f"Metadata unreadable: {exc}"}

        has_meta = bool(info.get("found"))
        if has_meta:
            acq_date = info.get("acquisition_date", "-")
            t_utc = info.get("datetime_utc", "-")
            t_ist = info.get("datetime_ist", "-")
            t_loc = info.get("datetime_local", "-")
            day_night = info.get("day_night", "Unknown")
            meta_file = os.path.basename(info.get("metadata_file") or "")
        else:
            acq_date = t_utc = t_ist = t_loc = day_night = "-"
            meta_file = info.get("message", _NO_META)

        is_geo = bool(crs.isGeographic()) if crs.isValid() else False
        crs_desc = crs.authid() if crs.isValid() else "Undefined"

        if not crs.isValid():
            unit = "unknown"
        elif is_geo:
            # isGeographic() is authoritative; mapUnitsText() can report
            # "unknown" for angular CRS definitions QGIS cannot map to a
            # standard distance-unit enum.
            unit = "deg"
        else:
            raw = crs.mapUnitsText() if hasattr(crs, "mapUnitsText") else ""
            unit = raw if raw and raw.lower() != "unknown" else "m"

        w, h = layer.width(), layer.height()
        res_x = extent.width() / float(w) if w > 0 else 0.0
        res_y = extent.height() / float(h) if h > 0 else 0.0

        def _fmt_res(v: float) -> str:
            # Geographic pixel sizes are often a small fraction of a degree,
            # which 4 decimals would round to a meaningless "0.0000".
            return f"{v:.8f}" if (v != 0.0 and abs(v) < 1e-3) else f"{v:.4f}"

        corners = (
            f"TL {format_lonlat(extent.xMinimum(), extent.yMaximum(), is_geo)}  |  "
            f"BR {format_lonlat(extent.xMaximum(), extent.yMinimum(), is_geo)}"
        )

        rows: list[dict] = []
        band_count = max(1, layer.bandCount())
        for b in range(1, band_count + 1):
            key = stats_key(layer)
            stats = None if key is not None else stats_for(layer, b)    # file-backed: read in the worker

            def _num(v) -> str:
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    return "N/A"
                if not math.isfinite(fv):
                    return "N/A"
                # Very small or very large magnitudes need scientific notation
                # to stay informative instead of collapsing to 0.000.
                if fv != 0.0 and (abs(fv) < 1e-3 or abs(fv) >= 1e7):
                    return f"{fv:.9g}"
                return f"{fv:.9g}"

            rows.append({
                "_has_meta": has_meta,
                "Layer": layer.name(),
                "Acquisition Date": acq_date,
                "Time (UTC)": t_utc,
                "Time (IST)": t_ist,
                "Time (Local)": t_loc,
                "Day / Night": day_night,
                "CRS": crs_desc,
                "Size (W x H)": f"{w:,} x {h:,}",
                "Pixel Size": f"{_fmt_res(res_x)} x {_fmt_res(res_y)} {unit}",
                "Extent (corners)": corners,
                "Band": layer.bandName(b) or f"Band {b}",
                "Min": "..." if stats is None else _num(stats.minimumValue),
                "Max": "..." if stats is None else _num(stats.maximumValue),
                "Mean": "..." if stats is None else _num(stats.mean),
                "Std Dev": "..." if stats is None else _num(stats.stdDev),
                "_stat_key": None if key is None else (key[0], key[1], b),
                "NoData": format_nodata(provider.sourceNoDataValue(b)),
                "Metadata File": meta_file,
            })
        return rows

    # ── Table rendering ─────────────────────────────────────────────────────

    def _append_row(self, data: dict):
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, key in enumerate(COLUMNS):
            item = QTableWidgetItem(str(data.get(key, "")))
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)

            if key == "Day / Night":
                # Colour-code illumination: it is the single field most likely
                # to explain an unexpected thermal difference between scenes.
                val = str(data.get(key, ""))
                if val.startswith("Day"):
                    item.setForeground(QColor(theme.AMBER))
                elif val.startswith("Night"):
                    item.setForeground(QColor(theme.BLUE))
                elif val.startswith("Twilight"):
                    item.setForeground(QColor(theme.VIOLET))
            elif key == "Metadata File" and not data.get("_has_meta"):
                item.setForeground(QColor(theme.TEXT_FAINT))
            elif key == "Layer":
                item.setForeground(QColor(theme.TEXT_HEADING))

            self.table.setItem(r, c, item)

    # ── Export ──────────────────────────────────────────────────────────────

    def _table_rows(self) -> list[list[str]]:
        out = [list(COLUMNS)]
        for r in range(self.table.rowCount()):
            out.append([
                self.table.item(r, c).text() if self.table.item(r, c) else ""
                for c in range(self.table.columnCount())
            ])
        return out

    def _copy_table(self):
        text = "\n".join("\t".join(row) for row in self._table_rows())
        QApplication.clipboard().setText(text)
        if self.iface and hasattr(self.iface, "messageBar"):
            self.iface.messageBar().pushSuccess("Raster Info", "Table copied to clipboard.")

    def _export_csv(self):
        if self.table.rowCount() == 0:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Raster Info", "raster_info.csv", "CSV files (*.csv)"
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerows(self._table_rows())
        except OSError as exc:
            if self.iface and hasattr(self.iface, "messageBar"):
                self.iface.messageBar().pushCritical("Raster Info", f"Could not write CSV: {exc}")
            return
        if self.iface and hasattr(self.iface, "messageBar"):
            self.iface.messageBar().pushSuccess("Raster Info", f"Exported to {os.path.basename(path)}")

    def set_enabled(self, enabled: bool):
        self.combo_layer.setEnabled(enabled and self.combo_scope.currentData() != "all")
        self.combo_scope.setEnabled(enabled)
        self.btn_refresh.setEnabled(enabled)
        self.btn_copy.setEnabled(enabled)
        self.btn_csv.setEnabled(enabled)
