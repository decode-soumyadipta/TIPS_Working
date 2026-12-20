"""
TIPS Thermal Anomaly Detection Widget
=====================================

Detects pixels that are statistically hot relative to their local surroundings
(mean + k sigma over a moving window) and returns exactly two artefacts:

    1. a hotspot mask raster (GeoTIFF)
    2. the matching hotspot mask vector (ESRI Shapefile)

Detection runs as a background task, so QGIS stays responsive on large scenes.
Once complete, the mask pair is bound to the embedded editor: the analyst
corrects the polygons and the raster is regenerated from them on save.
"""

from __future__ import annotations

import os
from pathlib import Path

from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import QComboBox, QGridLayout, QLabel, QMessageBox, QPushButton
from qgis.core import QgsMapLayerProxyModel, QgsRasterLayer
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE
    from .mask_editor import MaskEditorPanel
    from . import theme
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE
    from gui.mask_editor import MaskEditorPanel
    from gui import theme
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


class ThermalAnomalyWidget(CollapsibleCard):
    """Card UI for automated thermal anomaly detection with mask editing."""

    run_requested = pyqtSignal(dict)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Thermal Anomaly Detection",
            parent=parent,
            initially_expanded=False,
        )
        self.iface = iface

        layout = self.contentLayout()
        layout.setSpacing(6)

        lbl_input = QLabel("Thermal raster:", self)
        lbl_input.setStyleSheet(theme.field_label_style())
        layout.addWidget(lbl_input)

        self.combo_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_layer, "RasterLayer")
        layout.addWidget(self.combo_layer)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        lbl_sens = QLabel("Sensitivity:", self)
        lbl_sens.setStyleSheet(theme.field_label_style())
        self.combo_sens = QComboBox(self)
        self.combo_sens.addItem("Balanced (2.5 sigma)", "balanced")
        self.combo_sens.addItem("High confidence (3.0 sigma)", "high_confidence")
        self.combo_sens.addItem("Sensitive (2.0 sigma)", "sensitive")
        self.combo_sens.setToolTip(
            "A pixel is flagged when it exceeds the local mean by this many "
            "standard deviations. Higher = fewer, more certain detections."
        )
        grid.addWidget(lbl_sens, 0, 0)
        grid.addWidget(self.combo_sens, 0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        hint = QLabel("Output: mask raster + mask vector (.shp).", self)
        hint.setStyleSheet(theme.hint_style())
        layout.addWidget(hint)

        self.btn_detect = QPushButton("Detect Anomalies", self)
        self.btn_detect.setObjectName("PrimaryButton")
        self.btn_detect.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_detect.clicked.connect(self._on_detect_clicked)
        layout.addWidget(self.btn_detect)

        self.editor = MaskEditorPanel(iface, self)
        layout.addWidget(self.editor)

    def _on_detect_clicked(self):
        layer = self.combo_layer.currentLayer()
        if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            QMessageBox.warning(self, "No Layer", "Select a valid thermal raster layer.")
            return

        in_path = layer.source().split("|")[0]
        stem = PathManager.sanitize_filename(layer.name() or Path(in_path).stem)
        name = PathManager.stem("Anomaly", stem, {"balanced": "k2.5", "high_confidence": "k3", "sensitive": "k2"}.get(
            self.combo_sens.currentData(), ""))
        subfolder = name

        out_mask = PathManager.resolve_output_path(
            "anomaly", name, ext=".tif", subfolder_name=subfolder
        )
        out_shp = os.path.splitext(out_mask)[0] + ".shp"

        self.run_requested.emit({
            "task_type": "anomaly_detection",
            "input_path": in_path,
            "layer_name": layer.name(),
            "output_mask_path": out_mask,
            "output_vector_path": out_shp,
            "sensitivity": self.combo_sens.currentData(),
        })

    def set_enabled(self, enabled: bool):
        self.btn_detect.setEnabled(enabled)
        self.combo_layer.setEnabled(enabled)
        self.combo_sens.setEnabled(enabled)
        self.editor.set_enabled(enabled)
