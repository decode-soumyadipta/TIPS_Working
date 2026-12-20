"""
TIPS Zonal Statistics & Diurnal Contrast
=========================================

Zonal Statistics
    Follows one or more sites (zones) across a raster time series: mean, std,
    min, max, median and valid-cell count per zone per date, as a table, CSV
    and time-series chart.

Diurnal Contrast
    Day-mean minus night-mean across two or more thermal rasters of the same
    site, bucketed automatically from acquisition metadata.
"""

from __future__ import annotations

import csv
import io
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QCheckBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget,
    QListWidgetItem, QTableWidget, QTableWidgetItem, QWidget,
)
from qgis.core import QgsMapLayerProxyModel, QgsProject, QgsRasterLayer, QgsVectorLayer
from qgis.gui import QgsMapLayerComboBox

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from .aoi_overlay import AoiBar, AoiOverlay
    from .canvas_tools import CanvasToolSession, GeometryDrawTool, to_crs
    from .plot_widget import PlotWidget
    from . import theme
    from ..core import zonal_engine as ze
    from ..core import diurnal_engine as de
    from ..core.metadata_reader import read_acquisition_info
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from gui.aoi_overlay import AoiBar, AoiOverlay
    from gui.canvas_tools import CanvasToolSession, GeometryDrawTool, to_crs
    from gui.plot_widget import PlotWidget
    from gui import theme
    from core import zonal_engine as ze
    from core import diurnal_engine as de
    from core.metadata_reader import read_acquisition_info
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


UNIQUE_COLORS = [
    (31, 119, 180), (255, 127, 14), (44, 160, 44), (214, 39, 40), (148, 103, 189), (140, 86, 75),
    (227, 119, 194), (127, 127, 127), (188, 189, 34), (23, 190, 207),
]


def _ro(text):
    it = QTableWidgetItem(str(text))
    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    return it


def _table(parent, headers, height=160):
    t = QTableWidget(0, len(headers), parent)
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    t.setMinimumHeight(height)
    return t


def _acq_time(path):
    try:
        info = read_acquisition_info(path)
        if info.get("found"):
            return info.get("_datetime_utc_obj"), info.get("datetime_utc", "-"), info.get("day_night", "Unknown")
    except Exception:
        pass
    return None, "-", "Unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Zonal Statistics
# ─────────────────────────────────────────────────────────────────────────────

try:
    from .layer_combo import add_unusable_rasters, checked_ids
except ImportError:
    from gui.layer_combo import add_unusable_rasters, checked_ids

class ZonalStatsWidget(ToolPage):
    TITLE = "Zonal Statistics"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.session = CanvasToolSession(iface)
        self._zones = []   # dicts: id, name, wkt, crs_wkt
        self.overlay = AoiOverlay(iface.mapCanvas())
        self.session.on_external_stop = lambda: self.btn_draw_zone.setChecked(False)

        self.combo_zone_layer = QgsMapLayerComboBox(self)
        set_layer_filters(self.combo_zone_layer, "PolygonLayer")
        self.combo_zone_layer.setAllowEmptyLayer(True)
        self.combo_zone_layer.setLayer(None)
        self.add_row("Zones from layer", self.combo_zone_layer)
        self.btn_load_zones = self.secondary_button("Load from layer", self._load_from_layer, "layers")
        self.btn_draw_zone = self.secondary_button("Draw zone", self._draw_zone, "target")
        self.btn_draw_zone.setCheckable(True)
        row = QWidget(self)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        rl.addWidget(self.btn_load_zones)
        rl.addWidget(self.btn_draw_zone)
        rl.addStretch(1)
        self.form.addRow(self.caption(""), row)

        self.list_zones = QListWidget(self)
        self.list_zones.setMinimumHeight(70)
        self.add_row("Zones", self.list_zones)
        self.aoi_bar = AoiBar(self.overlay, self._clear_zones, "Show zones on map", self)
        self.add_widget(self.aoi_bar)
        self.add_widget(self.secondary_button("Clear zones", self._clear_zones, "trash"))

        self.list_rasters = QListWidget(self)
        self.list_rasters.setMinimumHeight(90)
        self.add_row("Rasters", self.list_rasters)
        rr = QWidget(self)
        rrl = QHBoxLayout(rr)
        rrl.setContentsMargins(0, 0, 0, 0)
        rrl.setSpacing(4)
        rrl.addWidget(self.secondary_button("Refresh", self._refresh_rasters, "refresh"))
        rrl.addWidget(self.secondary_button("All", lambda: self._check_all(True)))
        rrl.addWidget(self.secondary_button("None", lambda: self._check_all(False)))
        rrl.addStretch(1)
        self.form.addRow(self.caption(""), rr)

        self.chk_touched = QCheckBox("Include boundary-touched cells", self)
        self.add_widget(self.chk_touched)

        self.out = OutputRow("zonal", [("CSV (.csv)", ".csv")], self)
        self.add_row("File", self.out)
        self.add_run_button("Compute zonal statistics", self._run, "chart")

        self.plot = PlotWidget(self)
        self.plot.setMinimumHeight(200)
        self.contentLayout().addWidget(self.plot)
        self.table = _table(self, ["Zone", "Raster", "Mean", "Std", "Min", "Max", "Median", "Valid / Total"], 160)
        self.contentLayout().addWidget(self.table)

        self._refresh_rasters()
        QgsProject.instance().layersAdded.connect(self._refresh_rasters)
        QgsProject.instance().layersRemoved.connect(self._refresh_rasters)

    # ── Zones ───────────────────────────────────────────────────────────────

    def _next_id(self):
        return (max([z["id"] for z in self._zones]) + 1) if self._zones else 1

    def _add_zone(self, name, wkt, crs_wkt):
        z = {"id": self._next_id(), "name": name, "wkt": wkt, "crs_wkt": crs_wkt}
        self._zones.append(z)
        it = QListWidgetItem("{}  ({})".format(name, z["id"]))
        it.setData(Qt.UserRole, z["id"])
        self.list_zones.addItem(it)
        self._sync_overlay()

    def _sync_overlay(self):
        from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry
        items = []
        for z in self._zones:
            crs = QgsCoordinateReferenceSystem()
            crs.createFromWkt(z["crs_wkt"])
            items.append((QgsGeometry.fromWkt(z["wkt"]), crs))
        self.overlay.set_areas(items)
        if hasattr(self, "aoi_bar"):
            self.aoi_bar.refresh()

    def _load_from_layer(self):
        layer = self.combo_zone_layer.currentLayer()
        if layer is None:
            return self.warn("Select a polygon layer.")
        name_field = None
        for cand in ("name", "Name", "NAME", "id", "site"):
            if layer.fields().indexOf(cand) >= 0:
                name_field = cand
                break
        n = 0
        for f in layer.getFeatures():
            geom = f.geometry()
            if geom is None or geom.isEmpty():
                continue
            name = str(f[name_field]) if name_field else "Zone {}".format(self._next_id())
            self._add_zone(name, geom.asWkt(12), layer.crs().toWkt())
            n += 1
        self.set_status("Loaded {} zone(s) from {}.".format(n, layer.name()))

    def _draw_zone(self, on):
        if not on:
            return self.session.stop()
        raster = None
        for i in range(self.list_rasters.count()):
            it = self.list_rasters.item(i)
            lyr = QgsProject.instance().mapLayer(it.data(Qt.UserRole))
            if lyr is not None:
                raster = lyr
                break
        tool = GeometryDrawTool(self.iface.mapCanvas(), "polygon")
        tool.geometry_finished.connect(self._on_zone_drawn)
        self.session.start(tool)
        self.set_status("Draw the zone polygon. Right click or double click finishes.")

    def _on_zone_drawn(self, geom, crs):
        self._add_zone("Zone {}".format(self._next_id()), geom.asWkt(12), crs.toWkt())
        self.btn_draw_zone.setChecked(False)
        self.session.stop()
        self.set_status("Zone added.")

    def _clear_zones(self):
        self._zones = []
        self.list_zones.clear()
        self._sync_overlay()

    # ── Rasters ─────────────────────────────────────────────────────────────

    def _refresh_rasters(self, *_):
        checked = set(checked_ids(self.list_rasters))
        self.list_rasters.clear()
        items = []
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and lyr.bandCount() == 1:
                dt, label, _dn = _acq_time(layer_path(lyr))
                items.append(((dt.isoformat() if dt else "9999") + lyr.name(),
                             "{}  ({})".format(lyr.name(), label[:16]), lyr.id()))
        for _k, label, lid in sorted(items):
            it = QListWidgetItem(label)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setData(Qt.UserRole, lid)
            it.setCheckState(Qt.Checked if lid in checked else Qt.Unchecked)
            self.list_rasters.addItem(it)
        add_unusable_rasters(self.list_rasters)

    def _check_all(self, on):
        for i in range(self.list_rasters.count()):
            it = self.list_rasters.item(i)
            if it.flags() & Qt.ItemIsEnabled:
                it.setCheckState(Qt.Checked if on else Qt.Unchecked)

    # ── Run ─────────────────────────────────────────────────────────────────

    def _run(self):
        if not self._zones:
            return self.warn("Add at least one zone (draw or load from a layer).")
        ids = [self.list_rasters.item(i).data(Qt.UserRole) for i in range(self.list_rasters.count())
               if self.list_rasters.item(i).checkState() == Qt.Checked]
        rasters = [QgsProject.instance().mapLayer(i) for i in ids]
        rasters = [r for r in rasters if r is not None]
        if not rasters:
            return self.warn("Tick at least one raster.")

        entries = []
        for r in rasters:
            dt, label, _dn = _acq_time(layer_path(r))
            entries.append({"path": layer_path(r), "label": r.name(), "time": dt.isoformat() if dt else None})
        entries.sort(key=lambda e: e["time"] or "9999")

        out_path = self.out.resolve(PathManager.stem("Zonal", "-".join(z["name"] for z in self._zones[:2]), "n{}".format(len(entries))))

        def done(res):
            self._build_output(res, out_path)

        self.submit("Zonal Statistics", ze.zonal_time_series, {
            "zones": self._zones, "raster_entries": entries, "all_touched": self.chk_touched.isChecked()}, done)

    def _build_output(self, res, out_path):
        rows = res["rows"]
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            self.table.setItem(i, 0, _ro(r["zone_name"]))
            self.table.setItem(i, 1, _ro(r["raster_label"]))
            for c, key in ((2, "mean"), (3, "std"), (4, "min"), (5, "max"), (6, "median")):
                v = r[key]
                self.table.setItem(i, c, _ro("-" if v is None else "{:.4f}".format(v)))
            self.table.setItem(i, 7, _ro("{} / {}".format(r["count"], r["total_cells"])))

        with io.open(out_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["zone", "raster", "time", "mean", "std", "min", "max", "median", "valid_cells", "total_cells"])
            for r in rows:
                w.writerow([r["zone_name"], r["raster_label"], r.get("time") or "", r["mean"], r["std"],
                           r["min"], r["max"], r["median"], r["count"], r["total_cells"]])

        self.plot.clear()
        by_zone = {}
        for r in rows:
            by_zone.setdefault(r["zone_id"], []).append(r)
        raster_labels = [rr["label"] for rr in res["rasters"]]
        for i, (zid, zrows) in enumerate(sorted(by_zone.items())):
            zrows.sort(key=lambda r: raster_labels.index(r["raster_label"]) if r["raster_label"] in raster_labels else 0)
            ys = [r["mean"] if r["mean"] is not None else float("nan") for r in zrows]
            xs = list(range(1, len(ys) + 1))
            name = zrows[0]["zone_name"] if zrows else "Zone {}".format(zid)
            self.plot.add_line(xs, ys, QColor(*UNIQUE_COLORS[i % len(UNIQUE_COLORS)]), name)
        self.plot.set_x_categories([r["label"][:16] for r in res["rasters"]])
        self.plot.set_labels("Raster", "Mean temperature", "Zonal mean over time")

        self.set_status("{} zone(s) x {} raster(s). Saved {}.".format(
            len(res["zones"]), len(res["rasters"]), os.path.basename(out_path)))

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        self.btn_load_zones.setEnabled(enabled)
        self.btn_draw_zone.setEnabled(enabled)


# ─────────────────────────────────────────────────────────────────────────────
# Diurnal Contrast
# ─────────────────────────────────────────────────────────────────────────────

class DiurnalContrastWidget(ToolPage):
    TITLE = "Diurnal Contrast"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        hint = QLabel(
            "Automatically groups the ticked rasters into Day and Night using each "
            "scene's own acquisition metadata, then computes Day mean minus Night mean.",
            self)
        hint.setWordWrap(True)
        hint.setStyleSheet(theme.hint_style())
        self.form.addRow(hint)

        self.list_rasters = QListWidget(self)
        self.list_rasters.setMinimumHeight(110)
        self.add_row("Rasters", self.list_rasters)
        rr = QWidget(self)
        rrl = QHBoxLayout(rr)
        rrl.setContentsMargins(0, 0, 0, 0)
        rrl.setSpacing(4)
        rrl.addWidget(self.secondary_button("Refresh", self._refresh, "refresh"))
        rrl.addWidget(self.secondary_button("All", lambda: self._check_all(True)))
        rrl.addWidget(self.secondary_button("None", lambda: self._check_all(False)))
        rrl.addStretch(1)
        self.form.addRow(self.caption(""), rr)

        self.out = OutputRow("advanced", parent=self)
        self.add_row("Output prefix", self.out)
        self.add_run_button("Compute diurnal contrast", self._run, "sync")

        self._refresh()
        QgsProject.instance().layersAdded.connect(self._refresh)
        QgsProject.instance().layersRemoved.connect(self._refresh)

    def _refresh(self, *_):
        checked = set(checked_ids(self.list_rasters))
        self.list_rasters.clear()
        items = []
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and lyr.bandCount() == 1:
                dt, label, dn = _acq_time(layer_path(lyr))
                items.append(((dt.isoformat() if dt else "9999") + lyr.name(),
                             "{}  ({}, {})".format(lyr.name(), label[:16], dn), lyr.id()))
        for _k, label, lid in sorted(items):
            it = QListWidgetItem(label)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setData(Qt.UserRole, lid)
            it.setCheckState(Qt.Checked if lid in checked else Qt.Unchecked)
            self.list_rasters.addItem(it)
        add_unusable_rasters(self.list_rasters)

    def _check_all(self, on):
        for i in range(self.list_rasters.count()):
            it = self.list_rasters.item(i)
            if it.flags() & Qt.ItemIsEnabled:
                it.setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _run(self):
        ids = [self.list_rasters.item(i).data(Qt.UserRole) for i in range(self.list_rasters.count())
               if self.list_rasters.item(i).checkState() == Qt.Checked]
        rasters = [QgsProject.instance().mapLayer(i) for i in ids]
        rasters = [r for r in rasters if r is not None]
        if len(rasters) < 2:
            return self.warn("Tick at least two rasters (at least one Day and one Night).")
        paths = [layer_path(r) for r in rasters]
        groups = de.classify_rasters(paths)
        if not groups["day"] or not groups["night"]:
            msg = "Need at least one Day and one Night raster. Day: {}, Night: {}.".format(
                len(groups["day"]), len(groups["night"]))
            if groups["excluded"]:
                msg += " Excluded: " + "; ".join("{}: {}".format(os.path.basename(p), r) for p, r in groups["excluded"][:3])
            return self.warn(msg)

        prefix = self.out.resolve_prefix(PathManager.stem("Diurnal", rasters[0].name()), ["@day", "@night", "@contrast"])

        def done(res):
            o = res["outputs"]
            self.loader.add_raster(o["day_mean"], ramp_stops=None)
            self.loader.add_raster(o["night_mean"], ramp_stops=None)
            self.loader.add_raster(o["contrast"], ramp_stops=[(res["min_contrast"] or -1, (69, 117, 181), "cooler at night"),
                                                              (0, (235, 235, 235), "0"),
                                                              (res["max_contrast"] or 1, (214, 47, 39), "warmer at night")])
            self.set_status("{} day, {} night scene(s). Mean contrast {:.3f} (range {:.3f} to {:.3f}).".format(
                res["n_day"], res["n_night"], res["mean_contrast"] or 0, res["min_contrast"] or 0, res["max_contrast"] or 0))

        self.submit("Diurnal Contrast", de.diurnal_contrast, {
            "day_paths": groups["day"], "night_paths": groups["night"], "out_prefix": prefix}, done)
