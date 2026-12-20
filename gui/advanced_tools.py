"""
TIPS Advanced Analysis Tools
============================

Hot Spot Analysis (Getis-Ord Gi*), Temporal Trend (Theil-Sen / Mann-Kendall),
Change Detection (robust standardised difference) and Thermal Gradient.
"""

from __future__ import annotations

import datetime
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QListWidget, QListWidgetItem, QSpinBox, QWidget,
)
from qgis.core import QgsProject, QgsRasterLayer

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from . import theme
    from ..core import advanced_engine as ad
    from ..core.metadata_reader import read_acquisition_info
    from ..core.timeseries_engine import extract_acquisition_date
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from gui import theme
    from core import advanced_engine as ad
    from core.metadata_reader import read_acquisition_info
    from core.timeseries_engine import extract_acquisition_date
    from core.path_manager import PathManager


def _paletted(legend_names, colors):
    return {i: (legend_names[i], colors[i]) for i in colors}


def acquisition_datetime(path):
    try:
        info = read_acquisition_info(path)
        if info.get("found") and info.get("_datetime_utc_obj") is not None:
            return info["_datetime_utc_obj"]
    except Exception:
        pass
    label = extract_acquisition_date(path)
    try:
        return datetime.datetime.strptime(label, "%d-%m-%Y").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


try:
    from .layer_combo import add_unusable_rasters, checked_ids
except ImportError:
    from gui.layer_combo import add_unusable_rasters, checked_ids

class HotspotWidget(ToolPage):
    TITLE = "Hot Spot Analysis (Gi*)"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.combo = self.add_row("Thermal raster", RasterCombo(self))
        self.spin_r = QSpinBox(self)
        self.spin_r.setRange(1, 100)
        self.spin_r.setValue(5)
        self.spin_r.setSuffix(" px")
        self.spin_r.setToolTip("Neighbourhood radius. Choose roughly the size of the structures of interest.")
        self.add_row("Neighbourhood", self.spin_r)
        self.chk_bg = QCheckBox("Remove regional background", self)
        self.chk_bg.setChecked(True)
        self.spin_bg = QSpinBox(self)
        self.spin_bg.setRange(5, 1000)
        self.spin_bg.setValue(40)
        self.spin_bg.setSuffix(" px")
        w = QWidget(self)
        l = QHBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(4)
        l.addWidget(self.chk_bg, 1)
        l.addWidget(self.spin_bg)
        self.add_row("Background", w)
        self.chk_null = QCheckBox("Empirical null (corrects for spatial autocorrelation)", self)
        self.chk_null.setChecked(True)
        self.add_widget(self.chk_null)
        self.chk_fdr = QCheckBox("False discovery rate correction", self)
        self.chk_fdr.setChecked(True)
        self.add_widget(self.chk_fdr)
        self.out = OutputRow("advanced", parent=self)
        self.add_row("Output prefix", self.out)
        self.add_run_button("Run hot spot analysis", self._run, "target")

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a thermal raster.")
        prefix = self.out.resolve_prefix(
            PathManager.stem("Hotspot", layer.name(), "r{}".format(self.spin_r.value()),
                             "" if self.chk_null.isChecked() else "plain"),
            ["@z", "@p", "@class"])

        def done(res):
            o = res["outputs"]
            self.loader.add_raster(o["z"], ramp_stops=[(-6, (69, 117, 181), "-6"), (0, (235, 235, 235), "0"),
                                                       (6, (214, 47, 39), "6")])
            self.loader.add_raster(o["bins"], paletted={i + 1: (res["legend"][i + 1], res["colors"][i + 1])
                                                        for i in range(7)}, zoom=False)
            c = res["counts"]
            self.set_status("Hot spots 99/95/90%: {:,} / {:,} / {:,} px. Cold spots: {:,} / {:,} / {:,} px.".format(
                c["Hot spot 99%"], c["Hot spot 95%"], c["Hot spot 90%"],
                c["Cold spot 99%"], c["Cold spot 95%"], c["Cold spot 90%"]))

        self.submit("Hot Spot Analysis", ad.hotspot_gi_star, {
            "input_path": layer_path(layer), "out_prefix": prefix, "radius_px": self.spin_r.value(),
            "fdr": self.chk_fdr.isChecked(), "empirical_null": self.chk_null.isChecked(),
            "background_radius_px": self.spin_bg.value() if self.chk_bg.isChecked() else 0,
        }, done)


class TrendWidget(ToolPage):
    TITLE = "Temporal Trend"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.list = QListWidget(self)
        self.list.setMinimumHeight(120)
        self.add_row("Rasters", self.list)
        self.add_widget(self.secondary_button("Refresh list", self._refresh, "refresh"))
        self.combo_unit = QComboBox(self)
        self.combo_unit.addItem("Degrees per year", "year")
        self.combo_unit.addItem("Degrees per day", "day")
        self.add_row("Rate unit", self.combo_unit)
        self.spin_alpha = QDoubleSpinBox(self)
        self.spin_alpha.setRange(0.001, 0.2)
        self.spin_alpha.setDecimals(3)
        self.spin_alpha.setSingleStep(0.01)
        self.spin_alpha.setValue(0.05)
        self.advanced_row("Significance", self.spin_alpha)
        self.out = OutputRow("advanced", parent=self)
        self.add_row("Output prefix", self.out)
        self.add_run_button("Compute trend", self._run, "chart")
        self._refresh()

    def _refresh(self):
        self.list.clear()
        items = []
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.bandCount() == 1:
                dt = acquisition_datetime(layer_path(lyr))
                items.append((dt.isoformat() if dt else "9999", lyr, dt))
        for _k, lyr, dt in sorted(items, key=lambda t: t[0]):
            it = QListWidgetItem("{}   {}".format(dt.strftime("%Y-%m-%d %H:%M") if dt else "no date", lyr.name()))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if dt else Qt.Unchecked)
            it.setData(Qt.UserRole, lyr.id())
            self.list.addItem(it)
        add_unusable_rasters(self.list)

    def _run(self):
        paths, days = [], []
        first_name = ""
        for i in range(self.list.count()):
            it = self.list.item(i)
            if not (it.flags() & Qt.ItemIsEnabled) or it.checkState() != Qt.Checked:
                continue
            lyr = QgsProject.instance().mapLayer(it.data(Qt.UserRole))
            if lyr is None:
                continue
            dt = acquisition_datetime(layer_path(lyr))
            if dt is None:
                return self.warn("{} has no acquisition date.".format(lyr.name()))
            paths.append(layer_path(lyr))
            first_name = first_name or lyr.name()
            days.append(dt.timestamp() / 86400.0)
        if len(paths) < 4:
            return self.warn("Tick at least 4 dated rasters of the same area.")
        prefix = self.out.resolve_prefix(
            PathManager.stem("Trend", first_name, self.combo_unit.currentData()),
            ["@slope", "@p", "@class"])

        def done(res):
            o = res["outputs"]
            self.loader.add_raster(o["slope"], ramp_stops=[(-2, (69, 117, 181), "-2"), (0, (235, 235, 235), "0"),
                                                           (2, (214, 47, 39), "2")])
            self.loader.add_raster(o["class"], paletted={1: ("Significant cooling", (69, 117, 181)),
                                                         2: ("No significant trend", (190, 190, 190)),
                                                         3: ("Significant warming", (214, 47, 39))})
            self.set_status("{} dates. Significant warming {:,} px, cooling {:,} px ({}).".format(
                res["dates"], res["warming_px"], res["cooling_px"], res["unit"]))

        self.submit("Temporal Trend", ad.temporal_trend, {
            "raster_paths": paths, "times_days": days, "out_prefix": prefix,
            "per": self.combo_unit.currentData(), "alpha": self.spin_alpha.value()}, done)


class ChangeDetectionWidget(ToolPage):
    TITLE = "Change Detection"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.combo_a = self.add_row("Before", RasterCombo(self))
        self.combo_b = self.add_row("After", RasterCombo(self))
        self.spin_z = QDoubleSpinBox(self)
        self.spin_z.setRange(1.0, 10.0)
        self.spin_z.setSingleStep(0.5)
        self.spin_z.setValue(3.0)
        self.spin_z.setSuffix(" sigma")
        self.add_row("Threshold", self.spin_z)
        self.spin_area = QSpinBox(self)
        self.spin_area.setRange(1, 10000)
        self.spin_area.setValue(6)
        self.spin_area.setSuffix(" px")
        self.advanced_row("Minimum area", self.spin_area)
        self.out = OutputRow("advanced", parent=self)
        self.add_row("Output prefix", self.out)
        self.add_run_button("Detect change", self._run, "sync")

    def _run(self):
        a, b = self.combo_a.currentLayer(), self.combo_b.currentLayer()
        if a is None or b is None or a.id() == b.id():
            return self.warn("Select two different rasters.")
        prefix = self.out.resolve_prefix(
            PathManager.stem("Change", b.name(), "z" + PathManager.num(self.spin_z.value(), 1)),
            ["@diff", "@z", "@class"])

        def done(res):
            o = res["outputs"]
            self.loader.add_raster(o["z"], ramp_stops=[(-6, (69, 117, 181), "-6"), (0, (235, 235, 235), "0"),
                                                       (6, (214, 47, 39), "6")])
            self.loader.add_raster(o["class"], paletted={1: ("Significant cooling", (69, 117, 181)),
                                                         2: ("No significant change", (190, 190, 190)),
                                                         3: ("Significant warming", (214, 47, 39))})
            self.set_status("Scene shift {:+.3f}, robust sigma {:.3f}. Warming {:,} px, cooling {:,} px.".format(
                res["scene_shift"], res["robust_sigma"], res["warming_px"], res["cooling_px"]))

        self.submit("Change Detection", ad.change_detection, {
            "before_path": layer_path(a), "after_path": layer_path(b), "out_prefix": prefix,
            "z_threshold": self.spin_z.value(), "min_area_px": self.spin_area.value()}, done)


class GradientWidget(ToolPage):
    TITLE = "Thermal Gradient"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.combo = self.add_row("Thermal raster", RasterCombo(self))
        self.spin_r = QSpinBox(self)
        self.spin_r.setRange(1, 200)
        self.spin_r.setValue(7)
        self.spin_r.setSuffix(" px")
        self.spin_r.setToolTip("Radius of the surroundings used for local thermal contrast")
        self.advanced_row("Contrast radius", self.spin_r)
        self.out = OutputRow("advanced", parent=self)
        self.add_row("Output prefix", self.out)
        self.add_run_button("Compute gradient", self._run, "chart")

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a thermal raster.")
        prefix = self.out.resolve_prefix(
            PathManager.stem("Gradient", layer.name(), "r{}".format(self.spin_r.value())),
            ["@mag", "@dir", "@contrast"])

        def done(res):
            o = res["outputs"]
            p99 = res["p99_gradient"]
            self.loader.add_raster(o["magnitude"], ramp_stops=[(0, (20, 20, 30), "0"), (p99 / 2, (140, 12, 150), ""),
                                                               (p99, (255, 206, 52), "{:.3g}".format(p99))])
            self.loader.add_raster(o["direction"])
            self.loader.add_raster(o["contrast"], ramp_stops=[(-3, (69, 117, 181), "-3"), (0, (235, 235, 235), "0"),
                                                              (3, (214, 47, 39), "+3")])
            self.set_status("Cell {:.3f} m. 99th percentile gradient {:.4f} per m.".format(res["cell_size_m"][0], p99))

        self.submit("Thermal Gradient", ad.thermal_gradient, {
            "input_path": layer_path(layer), "out_prefix": prefix, "contrast_radius_px": self.spin_r.value()}, done)
