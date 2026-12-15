"""
TIPS Raster Processing Tools
============================

Tool pages for Aggregation, Extract by Mask and Raster to Point.
"""

from __future__ import annotations

import os

from qgis.PyQt.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QRadioButton, QSpinBox, QToolButton, QWidget,
)
from qgis.core import QgsGeometry, QgsMapLayerProxyModel, QgsProject, QgsWkbTypes
from qgis.gui import QgsMapLayerComboBox, QgsRubberBand

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, VECTOR_FORMATS, layer_path
    from .canvas_tools import CanvasToolSession, GeometryDrawTool, to_crs, ACCENT
    from . import theme
    from ..core import aggregate_engine as agg
    from ..core import extraction_engine as ex
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, VECTOR_FORMATS, layer_path
    from gui.canvas_tools import CanvasToolSession, GeometryDrawTool, to_crs, ACCENT
    from gui import theme
    from core import aggregate_engine as agg
    from core import extraction_engine as ex
    from core.path_manager import PathManager


def _hrow(parent, *widgets, stretch_index=0):
    w = QWidget(parent)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for i, x in enumerate(widgets):
        lay.addWidget(x, 1 if i == stretch_index else 0)
    return w


# ─────────────────────────────────────────────────────────────────────────────
# Aggregation
# ─────────────────────────────────────────────────────────────────────────────

class AggregateWidget(ToolPage):
    TITLE = "Aggregate"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.combo = self.add_row("Raster", RasterCombo(self))

        self.spin_factor = QSpinBox(self)
        self.spin_factor.setRange(2, 512)
        self.spin_factor.setValue(3)
        self.spin_factor.valueChanged.connect(self._update_hint)
        self.add_row("Cell factor", self.spin_factor)

        self.combo_stat = QComboBox(self)
        for key, (label, _fn) in agg.STATISTICS.items():
            self.combo_stat.addItem(label, key)
        self.add_row("Statistic", self.combo_stat)

        self.combo_grid = QComboBox(self)
        self.combo_grid.addItem("Keep image size (block-filled)", "original")
        self.combo_grid.addItem("Coarse cells (factor x cell size)", "coarse")
        self.combo_grid.currentIndexChanged.connect(self._update_hint)
        self.advanced_row("Output grid", self.combo_grid)

        self.combo_extent = QComboBox(self)
        self.combo_extent.addItem("Expand (include partial blocks)", "expand")
        self.combo_extent.addItem("Truncate (complete blocks only)", "truncate")
        self.advanced_row("Edges", self.combo_extent)

        self.chk_nodata = QCheckBox("Ignore NoData within blocks", self)
        self.chk_nodata.setChecked(True)
        self.advanced_row("", self.chk_nodata)

        self.out = OutputRow("aggregate", parent=self)
        self.add_row("File", self.out)
        self.add_run_button("Aggregate", self._run)
        self.combo.layerChanged.connect(lambda _l: self._update_hint())
        self._update_hint()

    def _update_hint(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return
        f = self.spin_factor.value()
        rx = layer.rasterUnitsPerPixelX()
        unit = "deg" if layer.crs().isGeographic() else "m"
        size = "{} x {}".format(layer.width(), layer.height()) if self.combo_grid.currentData() == "original" \
            else "{} x {}".format(-(-layer.width() // f), -(-layer.height() // f))
        self.set_status("Effective cell size {:.6g} {} -> {:.6g} {}; output {} px.".format(rx, unit, rx * f, unit, size))

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a raster.")
        stat = self.combo_stat.currentData()
        name = PathManager.sanitize_filename("AGG_{}_{}_{}x".format(layer.name(), stat.upper(), self.spin_factor.value()))
        out = self.out.resolve(name)
        keep_style = stat in ("mean", "median", "min", "max", "majority", "minority", "centre")

        def done(res):
            self.loader.add_raster(res["output_path"], same_style_as=layer if keep_style else None)
            self.set_status("Aggregated {} x {} blocks; effective resolution {:.6g}.".format(
                res["blocks"][0], res["blocks"][1], res["effective_resolution"][0]))

        self.submit("Aggregate", agg.aggregate, {
            "input_path": layer_path(layer), "output_path": out, "factor": self.spin_factor.value(),
            "statistic": stat, "grid": self.combo_grid.currentData(),
            "extent": self.combo_extent.currentData(), "ignore_nodata": self.chk_nodata.isChecked(),
        }, done)


# ─────────────────────────────────────────────────────────────────────────────
# Extract by Mask
# ─────────────────────────────────────────────────────────────────────────────

class ExtractByMaskWidget(ToolPage):
    TITLE = "Extract by Mask"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.session = CanvasToolSession(iface)
        self._geom = None
        self._geom_crs = None
        self._preview = None

        self.combo = self.add_row("Raster", RasterCombo(self))

        self.src_group = QButtonGroup(self)
        src_w = QWidget(self)
        sl = QHBoxLayout(src_w)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(10)
        self.rb_draw = QRadioButton("Draw", self)
        self.rb_file = QRadioButton("File", self)
        self.rb_layer = QRadioButton("Layer", self)
        for i, rb in enumerate((self.rb_draw, self.rb_file, self.rb_layer)):
            self.src_group.addButton(rb, i)
            sl.addWidget(rb)
        sl.addStretch(1)
        self.rb_draw.setChecked(True)
        self.add_row("Mask from", src_w)

        self.draw_row = QWidget(self)
        dl = QHBoxLayout(self.draw_row)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(4)
        self.btn_poly = self.secondary_button("Polygon", lambda: self._draw("polygon"), "edit")
        self.btn_rect = self.secondary_button("Rectangle", lambda: self._draw("rectangle"), "target")
        self.btn_clear = self.secondary_button("Clear", self._clear_geom, "trash")
        dl.addWidget(self.btn_poly)
        dl.addWidget(self.btn_rect)
        dl.addWidget(self.btn_clear)
        dl.addStretch(1)
        self.form.addRow(self.caption(""), self.draw_row)

        self.edit_file = QLineEdit(self)
        self.edit_file.setPlaceholderText(".gpkg  .shp  .geojson  .kml  .kmz  .dxf ...")
        btn_browse = QToolButton(self)
        btn_browse.setText("...")
        btn_browse.clicked.connect(self._browse)
        btn_aoi = QToolButton(self)
        btn_aoi.setText("AOI")
        btn_aoi.setToolTip("Use the area of interest nominated in Vector Import & Export.")
        btn_aoi.clicked.connect(self._use_aoi)
        self.file_row = _hrow(self, self.edit_file, btn_browse, btn_aoi)
        self.form.addRow(self.caption(""), self.file_row)

        self.combo_vec = QgsMapLayerComboBox(self)
        self.combo_vec.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        self.form.addRow(self.caption(""), self.combo_vec)

        self.chk_crop = QCheckBox("Crop extent to mask", self)
        self.chk_crop.setChecked(True)
        self.add_widget(self.chk_crop)
        self.chk_touch = QCheckBox("Include cells touched by the boundary", self)
        self.add_widget(self.chk_touch)

        self.out = OutputRow("extract", parent=self)
        self.add_row("File", self.out)
        self.add_run_button("Extract", self._run)
        self.src_group.buttonClicked.connect(lambda _b: self._sync_source())
        self._sync_source()

    def _sync_source(self):
        mode = self.src_group.checkedId()
        self.draw_row.setVisible(mode == 0)
        self.file_row.setVisible(mode == 1)
        self.combo_vec.setVisible(mode == 2)

    def _draw(self, mode):
        tool = GeometryDrawTool(self.iface.mapCanvas(), mode)
        tool.geometry_finished.connect(self._on_geometry)
        self.session.start(tool)
        self.set_status("Draw on the map. Right click or double click finishes a polygon.")

    def _on_geometry(self, geom, crs):
        self._geom, self._geom_crs = geom, crs
        self.session.stop()
        self._show_preview()
        area = geom.area()
        self.set_status("Mask ready ({} vertices).".format(len(list(geom.vertices())) if hasattr(geom, "vertices") else "?"))

    def _show_preview(self):
        canvas = self.iface.mapCanvas()
        if self._preview is None:
            self._preview = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
            self._preview.setStrokeColor(ACCENT)
            fill = ACCENT.__class__(ACCENT)
            fill.setAlpha(35)
            self._preview.setFillColor(fill)
            self._preview.setWidth(2)
        g = to_crs(self._geom, self._geom_crs, canvas.mapSettings().destinationCrs())
        self._preview.setToGeometry(g, None)

    def _clear_geom(self):
        self._geom = None
        if self._preview is not None:
            self._preview.reset(QgsWkbTypes.PolygonGeometry)
        self.set_status("")

    def _browse(self):
        try:
            from .vector_tools import vio as _vio
        except (ImportError, ValueError):
            from gui.vector_tools import vio as _vio
        path, _ = QFileDialog.getOpenFileName(self, "Mask polygons", "", _vio.read_filter())
        if path:
            self.edit_file.setText(path)

    def _use_aoi(self):
        """Fills the mask path from the nominated area of interest."""
        try:
            from .vector_tools import current_aoi
        except (ImportError, ValueError):
            from gui.vector_tools import current_aoi
        aoi = current_aoi()
        if not aoi:
            return self.warn(
                "No area of interest is set. Nominate one in Vector Import & Export, "
                "or choose a file here.")
        self.rb_file.setChecked(True)
        self._sync_source()
        self.edit_file.setText(aoi["path"])
        self.set_status("Using the area of interest: {}.".format(aoi["label"]))

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a raster.")
        kwargs = {"input_path": layer_path(layer), "crop": self.chk_crop.isChecked(),
                  "all_touched": self.chk_touch.isChecked()}
        mode = self.src_group.checkedId()
        if mode == 0:
            if self._geom is None:
                return self.warn("Draw a polygon or rectangle first.")
            kwargs["mask_wkt"] = self._geom.asWkt(12)
            kwargs["mask_crs_wkt"] = self._geom_crs.toWkt()
        elif mode == 1:
            p = self.edit_file.text().strip()
            if not os.path.isfile(p):
                return self.warn("Choose a mask file.")
            kwargs["mask_vector_path"] = p
        else:
            vl = self.combo_vec.currentLayer()
            if vl is None:
                return self.warn("Select a polygon layer.")
            if vl.featureCount() == 0:
                return self.warn("The polygon layer is empty.")
            geoms = [f.geometry() for f in vl.getFeatures() if not f.geometry().isEmpty()]
            union = QgsGeometry.unaryUnion(geoms)
            kwargs["mask_wkt"] = union.asWkt(12)
            kwargs["mask_crs_wkt"] = vl.crs().toWkt()
        kwargs["output_path"] = self.out.resolve(PathManager.sanitize_filename("MASKED_" + layer.name()))

        def done(res):
            self.loader.add_raster(res["output_path"], same_style_as=layer, zoom=True)
            if self._preview is not None:
                self._preview.reset(QgsWkbTypes.PolygonGeometry)
            self.set_status("{:,} pixels extracted ({} x {}).".format(res["valid_pixels"], *res["size"]))

        self.submit("Extract by Mask", ex.extract_by_mask, kwargs, done)

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        for b in (self.btn_poly, self.btn_rect, self.btn_clear):
            b.setEnabled(enabled)


# ─────────────────────────────────────────────────────────────────────────────
# Raster to Point
# ─────────────────────────────────────────────────────────────────────────────

class RasterToPointWidget(ToolPage):
    TITLE = "Raster to Point"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.combo = self.add_row("Raster", RasterCombo(self))
        self.combo.layerChanged.connect(lambda _l: self._estimate())

        self.chk_min = QCheckBox("Min", self)
        self.spin_min = QDoubleSpinBox(self)
        self.chk_max = QCheckBox("Max", self)
        self.spin_max = QDoubleSpinBox(self)
        for sp in (self.spin_min, self.spin_max):
            sp.setRange(-1e9, 1e9)
            sp.setDecimals(3)
            sp.valueChanged.connect(lambda _v: self._estimate())
        for c in (self.chk_min, self.chk_max):
            c.toggled.connect(lambda _v: self._estimate())
        self.add_row("Value range", _hrow(self, self.chk_min, self.spin_min, self.chk_max, self.spin_max, stretch_index=1))

        self.spin_step = QSpinBox(self)
        self.spin_step.setRange(1, 100)
        self.spin_step.setValue(1)
        self.spin_step.setToolTip("Keep every Nth row and column")
        self.spin_step.valueChanged.connect(lambda _v: self._estimate())
        self.advanced_row("Every Nth cell", self.spin_step)

        self.chk_ll = QCheckBox("Add WGS 84 latitude / longitude fields", self)
        self.chk_ll.setChecked(True)
        self.add_widget(self.chk_ll)
        self.chk_load = QCheckBox("Add to map", self)
        self.chk_load.setChecked(True)
        self.add_widget(self.chk_load)

        self.out = OutputRow("raster_to_point", VECTOR_FORMATS[:2] + [VECTOR_FORMATS[4]], self)
        self.add_row("File", self.out)
        self.add_run_button("Convert", self._run)
        self._estimate()

    def _estimate(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return
        n = layer.width() * layer.height() // (self.spin_step.value() ** 2)
        self.set_status("Up to {:,} points (NoData cells are skipped).".format(n))

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a raster.")
        out = self.out.resolve(PathManager.sanitize_filename("POINTS_" + layer.name()))

        def done(res):
            if self.chk_load.isChecked() and not out.lower().endswith(".csv"):
                vl = self.loader.add_vector(res["output_path"], color="233,176,78,255")
            self.set_status("{:,} points written to {}.".format(res["points"], os.path.basename(res["output_path"])))

        self.submit("Raster to Point", ex.raster_to_point, {
            "input_path": layer_path(layer), "output_path": out,
            "value_min": self.spin_min.value() if self.chk_min.isChecked() else None,
            "value_max": self.spin_max.value() if self.chk_max.isChecked() else None,
            "step": self.spin_step.value(), "add_latlon": self.chk_ll.isChecked(),
        }, done)
