"""
TIPS Vector Tools
=================

Three pages covering the vector side of the workflow:

``VectorizeRasterWidget``
    Turns any mask, activity-level or classified raster into polygons.

``VectorManagerWidget``
    Brings vector data in from any supported format, writes it back out to any
    supported format, and uses a vector as an area of interest for the tools
    that clip or summarise by shape.

Layer appearance lives in ``gui.display_tools``.
"""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QSlider, QSpinBox, QWidget,
)
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsMapLayer, QgsMapLayerProxyModel, QgsProject,
    QgsRasterLayer, QgsVectorLayer,
)
from qgis.gui import QgsMapLayerComboBox, QgsProjectionSelectionWidget

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, VECTOR_FORMATS, layer_path
    from . import theme
    from ..core import vector_io as vio
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, VECTOR_FORMATS, layer_path
    from gui import theme
    from core import vector_io as vio
    from core.path_manager import PathManager


#: Set by :class:`VectorManagerWidget` when the analyst nominates an area of
#: interest, and read by any tool that can clip or summarise by shape.
try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


AREA_OF_INTEREST = {"path": None, "layer": None, "label": ""}


def current_aoi():
    """The nominated area of interest, or None."""
    return AREA_OF_INTEREST if AREA_OF_INTEREST.get("path") else None


# ─────────────────────────────────────────────────────────────────────────────
# Vectorize
# ─────────────────────────────────────────────────────────────────────────────

class VectorizeRasterWidget(ToolPage):
    TITLE = "Vectorize Raster"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)

        self.combo = self.add_row("Raster", RasterCombo(self))

        self.combo_mode = QComboBox(self)
        for label, key in vio.VECTORIZE_MODES:
            self.combo_mode.addItem(label, key)
        self.combo_mode.currentIndexChanged.connect(self._sync_mode)
        self.combo_mode.setToolTip(
            "How pixels become classes. Use distinct values for a classified or "
            "levelled raster, and a threshold for continuous measurements.")
        self.add_row("Group pixels by", self.combo_mode)

        self.spin_threshold = QDoubleSpinBox(self)
        self.spin_threshold.setDecimals(3)
        self.spin_threshold.setRange(-1e9, 1e9)
        self.spin_threshold.setValue(0.0)
        self.row_threshold = self.add_row("Threshold", self.spin_threshold)

        self.spin_minarea = QSpinBox(self)
        self.spin_minarea.setRange(1, 10 ** 7)
        self.spin_minarea.setValue(4)
        self.spin_minarea.setSuffix(" px")
        self.spin_minarea.setToolTip("Regions smaller than this are discarded as noise.")
        self.add_row("Minimum region", self.spin_minarea)

        self.spin_simplify = QDoubleSpinBox(self)
        self.spin_simplify.setRange(0.0, 10000.0)
        self.spin_simplify.setDecimals(2)
        self.spin_simplify.setValue(0.0)
        self.spin_simplify.setToolTip(
            "Geometry simplification in map units. 0 keeps the exact pixel boundaries, "
            "which is what you want when area or shape will be measured.")
        self.add_row("Simplify", self.spin_simplify)

        self.chk_separate = QCheckBox("One feature per connected region", self)
        self.chk_separate.setChecked(True)
        self.chk_separate.setToolTip(
            "On: every separate patch becomes its own polygon with its own statistics. "
            "Off: all patches of a class become one multi-part feature.")
        self.add_widget(self.chk_separate)

        self.combo_values = QgsMapLayerComboBox(self)
        set_layer_filters(self.combo_values, "RasterLayer")
        self.combo_values.setAllowEmptyLayer(True)
        self.combo_values.setLayer(None)
        self.combo_values.setToolTip(
            "Optional. A raster on the same grid whose values are summarised inside "
            "each polygon -- normally the thermal image the mask came from.")
        self.add_row("Summarise values from", self.combo_values)

        self.out = OutputRow("vector", VECTOR_FORMATS, parent=self)
        self.add_row("Output", self.out)
        self.add_run_button("Vectorize", self._run, "export")
        self._sync_mode()

    def _sync_mode(self):
        is_threshold = self.combo_mode.currentData() == "threshold"
        self.spin_threshold.setEnabled(is_threshold)

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a raster to vectorize.")
        mode = self.combo_mode.currentData()
        if mode == "ranges":
            return self.warn(
                "Value ranges are defined in the Reclassify tool. Reclassify the raster "
                "into classes first, then vectorize it with 'distinct values'.")

        vals = self.combo_values.currentLayer()
        out_path = self.out.resolve(PathManager.stem("Vector", layer.name(), self.combo_mode.currentData()))

        def done(res):
            added = self.loader.add_vector(res["path"], outline_only=True)
            counts = ", ".join("{}: {}".format(k, v) for k, v in sorted(res["per_class"].items()))
            note = ""
            if res.get("renamed_fields"):
                note = " Field names shortened for this format: {}.".format(
                    ", ".join("{} -> {}".format(a, b) for a, b in res["renamed_fields"].items()))
            self.set_status("{} polygon(s) in {} class(es) [{}] written to {}.{}".format(
                res["features"], res["classes"], counts, os.path.basename(res["path"]), note))
            if added is None:
                self.warn("The layer was written but could not be added to the map.")

        self.submit("Vectorize raster", vio.vectorize_raster, {
            "raster_path": layer_path(layer), "out_path": out_path, "mode": mode,
            "threshold": self.spin_threshold.value() if mode == "threshold" else None,
            "min_area_pixels": self.spin_minarea.value(),
            "simplify_tolerance": self.spin_simplify.value(),
            "separate_parts": self.chk_separate.isChecked(),
            "value_raster_path": layer_path(vals) if vals else None,
            "layer_name": PathManager.sanitize_filename(layer.name())[:40] or "vectorized",
        }, done)


# ─────────────────────────────────────────────────────────────────────────────
# Import / export / area of interest
# ─────────────────────────────────────────────────────────────────────────────

class VectorManagerWidget(ToolPage):
    PRESETS = False
    TITLE = "Vector Import & Export"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self._layers_info = []

        self.add_section("Import")
        row = QWidget(self)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        self.edit_src = QLineEdit(self)
        self.edit_src.setPlaceholderText("Vector file (GeoPackage, Shapefile, KML/KMZ, GeoJSON, DXF...)")
        btn = self.secondary_button("Browse", self._browse)
        rl.addWidget(self.edit_src, 1)
        rl.addWidget(btn)
        self.add_row("Source", row)

        self.list_layers = QListWidget(self)
        self.list_layers.setMaximumHeight(110)
        self.list_layers.setToolTip(
            "Layers found in the file. Formats such as GeoPackage and KML often hold "
            "several, so the one to use is chosen explicitly.")
        self.add_row("Layers", self.list_layers)

        self.crs_target = QgsProjectionSelectionWidget(self)
        self.crs_target.setOptionVisible(QgsProjectionSelectionWidget.CrsNotSet, True)
        self.crs_target.setCrs(QgsCoordinateReferenceSystem())
        self.crs_target.setToolTip(
            "Leave unset to keep the source coordinate system. Set one to reproject "
            "on import; the original file is never modified.")
        self.add_row("Reproject to", self.crs_target)

        self.btn_add = self.secondary_button("Add to map", self._add_to_map, "layers")
        self.btn_aoi = self.secondary_button("Use as area of interest", self._set_aoi)
        r2 = QWidget(self)
        r2l = QHBoxLayout(r2)
        r2l.setContentsMargins(0, 0, 0, 0)
        r2l.setSpacing(4)
        r2l.addWidget(self.btn_add)
        r2l.addWidget(self.btn_aoi)
        self.add_widget(r2)

        self.lbl_aoi = QLabel("No area of interest set.", self)
        self.lbl_aoi.setWordWrap(True)
        self.lbl_aoi.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_aoi)

        self.add_section("Export")
        self.combo_export = QgsMapLayerComboBox(self)
        set_layer_filters(self.combo_export, "VectorLayer")
        self.add_row("Layer", self.combo_export)

        self.crs_export = QgsProjectionSelectionWidget(self)
        self.crs_export.setOptionVisible(QgsProjectionSelectionWidget.CrsNotSet, True)
        self.crs_export.setCrs(QgsCoordinateReferenceSystem())
        self.add_row("Reproject to", self.crs_export)

        self.out = OutputRow("vector", VECTOR_FORMATS, parent=self)
        self.add_row("Output", self.out)
        self.add_run_button("Export layer", self._export, "export")

    # ── Import ──────────────────────────────────────────────────────────────

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open vector layer", "", vio.read_filter())
        if path:
            self.edit_src.setText(path)
            self._scan()

    def _scan(self):
        self.list_layers.clear()
        self._layers_info = []
        path = self.edit_src.text().strip()
        if not path or not os.path.exists(path):
            return self.warn("Choose a vector file that exists.")
        try:
            self._layers_info = vio.list_layers(path)
        except Exception as exc:
            return self.warn("Could not read '{}': {}".format(os.path.basename(path), exc))
        for info in self._layers_info:
            item = QListWidgetItem("{}  -  {}, {} feature(s), {}".format(
                info["name"], info["geometry"], info["features"], info["crs"]))
            item.setData(Qt.UserRole, info["name"])
            self.list_layers.addItem(item)
        self.list_layers.setCurrentRow(0)
        no_crs = [i["name"] for i in self._layers_info if not i["crs_wkt"]]
        self.set_status("Found {} layer(s).{}".format(
            len(self._layers_info),
            " No coordinate system is declared for: {}. Set one before reprojecting.".format(
                ", ".join(no_crs)) if no_crs else ""))

    def _selected(self):
        if not self._layers_info:
            self._scan()
        row = self.list_layers.currentRow()
        if row < 0 or row >= len(self._layers_info):
            return None
        return self._layers_info[row]

    def _add_to_map(self):
        info = self._selected()
        if info is None:
            return self.warn("Choose a file and a layer to add.")
        path = self.edit_src.text().strip()
        crs = self.crs_target.crs()

        if crs.isValid() and info["crs_wkt"]:
            out = PathManager.resolve_output_path(
                "vector", PathManager.stem("Reproject", info["name"], crs.authid().replace(":", "")),
                ext=".gpkg")

            def done(res):
                self.loader.add_vector(res["path"], name=info["name"], outline_only=True)
                self.set_status("Imported {} feature(s), reprojected to {}.".format(
                    res["features"], crs.authid() or "the chosen CRS"))

            self.submit("Import vector", vio.convert, {
                "src_path": path, "out_path": out, "layer": info["name"],
                "target_crs_wkt": crs.toWkt(),
            }, done)
            return

        if crs.isValid() and not info["crs_wkt"]:
            return self.warn(
                "'{}' does not declare a coordinate system, so it cannot be reprojected. "
                "Add it to the map, set its CRS, then export it.".format(info["name"]))

        uri = vio.resolve_source(path)
        if len(self._layers_info) > 1:
            uri = "{}|layername={}".format(uri, info["name"])
        layer = QgsVectorLayer(uri, info["name"], "ogr")
        if not layer.isValid():
            return self.warn("QGIS could not load '{}'.".format(info["name"]))
        self.loader.add_vector(layer, outline_only=True)
        self.set_status("Added '{}': {} feature(s), {}, {}.".format(
            info["name"], info["features"], info["geometry"], info["crs"]))

    def _set_aoi(self):
        info = self._selected()
        if info is None:
            return self.warn("Choose a file and a layer first.")
        path = self.edit_src.text().strip()
        if not info["crs_wkt"]:
            return self.warn(
                "'{}' has no coordinate system, so it cannot define an area on the "
                "ground.".format(info["name"]))
        AREA_OF_INTEREST.update({"path": path, "layer": info["name"],
                                 "label": "{} ({})".format(info["name"], info["crs"])})
        self.lbl_aoi.setText(
            "Area of interest: {}. Tools that clip or summarise by shape will offer it.".format(
                AREA_OF_INTEREST["label"]))
        self.set_status("Area of interest set from '{}'.".format(info["name"]))

    # ── Export ──────────────────────────────────────────────────────────────

    def _export(self):
        layer = self.combo_export.currentLayer()
        if layer is None:
            return self.warn("Select a vector layer to export.")
        src = layer_path(layer)
        if not src or not os.path.exists(src):
            return self.warn(
                "'{}' is not backed by a file on disk (it is a temporary layer). "
                "Save it from the Layers panel first.".format(layer.name()))
        crs = self.crs_export.crs()
        out_path = self.out.resolve(PathManager.stem("Export", layer.name(), crs.authid().replace(":", "")))

        # A layer loaded from a multi-layer file carries its layer name in the URI.
        sub = None
        if "|layername=" in (layer.source() or ""):
            sub = layer.source().split("|layername=")[1].split("|")[0]

        def done(res):
            note = ""
            if res.get("renamed_fields"):
                note = " Field names shortened for this format: {}.".format(
                    ", ".join("{} -> {}".format(a, b) for a, b in res["renamed_fields"].items()))
            self.set_status("Exported {} feature(s) to {}.{}".format(
                res["features"], os.path.basename(res["path"]), note))

        self.submit("Export vector", vio.convert, {
            "src_path": src, "out_path": out_path, "layer": sub,
            "target_crs_wkt": crs.toWkt() if crs.isValid() else None,
        }, done)
