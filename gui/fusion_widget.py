"""
TIPS EO-Thermal Fusion Widget
=============================
Streamlined panel for fusing Optical (EO) and Thermal Infrared (TIR) rasters into
high-clarity fused GeoTIFFs combining optical structural sharpness with thermal contrast.
Automatically resolves non-conflicting scientific output paths into categorized datewise folders.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QComboBox, QSlider, QCheckBox, QSizePolicy, QMessageBox
)
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
from qgis.core import QgsRasterLayer, QgsProject, QgsMapLayerProxyModel

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


class FusionWidget(CollapsibleCard):
    """
    Panel for EO-Thermal Fusion.
    Streamlined active layer dropdowns, scientific naming, and collision-free output management.
    """
    run_requested = pyqtSignal(dict)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="EO-Thermal Fusion",
            parent=parent,
            initially_expanded=False
        )
        self.iface = iface

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── 1. EO Input Layer ───────────────────────────────────────────────
        lbl_eo = QLabel("Optical (EO) Base Layer:", self)
        lbl_eo.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(lbl_eo)

        self.combo_eo_layer = LayerCombo(self, role="eo")
        set_layer_filters(self.combo_eo_layer, "RasterLayer")
        layout.addWidget(self.combo_eo_layer)

        # ── 2. Thermal Input Layer ──────────────────────────────────────────
        lbl_th = QLabel("Thermal (TIR) Layer:", self)
        lbl_th.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(lbl_th)

        self.combo_th_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_th_layer, "RasterLayer")
        layout.addWidget(self.combo_th_layer)

        # ── 3. Fusion Method & Parameters ──────────────────────────────────
        p_grid = QGridLayout()
        p_grid.setContentsMargins(0, 4, 0, 0)
        p_grid.setHorizontalSpacing(8)
        p_grid.setVerticalSpacing(6)

        # Row 0: Fusion Method
        lbl_method = QLabel("Fusion Mode:", self)
        lbl_method.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_method = QComboBox(self)
        self.combo_method.addItem("Thermal Heatmap", "activity_heatmap")
        self.combo_method.addItem("Natural Structural", "natural_structural")
        self.combo_method.currentIndexChanged.connect(self._on_method_changed)
        self.combo_method.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        p_grid.addWidget(lbl_method, 0, 0)
        p_grid.addWidget(self.combo_method, 0, 1)

        # Row 1: Colormap (for Method 2)
        self.lbl_colormap = QLabel("Colormap:", self)
        self.lbl_colormap.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_colormap = QComboBox(self)
        self.combo_colormap.addItem("VIBGYOR Rainbow", "vibgyor")
        self.combo_colormap.addItem("Ironbow", "ironbow")
        self.combo_colormap.addItem("Inferno", "inferno")
        self.combo_colormap.addItem("Magma", "magma")
        self.combo_colormap.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        p_grid.addWidget(self.lbl_colormap, 1, 0)
        p_grid.addWidget(self.combo_colormap, 1, 1)

        # Row 2: Thermal Blend Weight Slider
        lbl_weight = QLabel("Thermal Weight:", self)
        lbl_weight.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")

        slider_row = QHBoxLayout()
        slider_row.setContentsMargins(0, 0, 0, 0)
        slider_row.setSpacing(6)
        self.slider_weight = QSlider(Qt.Horizontal, self)
        self.slider_weight.setRange(10, 100)
        self.slider_weight.setValue(60)
        self.slider_weight.valueChanged.connect(self._on_weight_slider_changed)

        self.lbl_weight_val = QLabel("60%", self)
        self.lbl_weight_val.setStyleSheet("font-size: 13px; font-weight: normal; color: #B39DFF; min-width: 35px; background: transparent;")
        slider_row.addWidget(self.slider_weight, 1)
        slider_row.addWidget(self.lbl_weight_val)

        p_grid.addWidget(lbl_weight, 2, 0)
        p_grid.addLayout(slider_row, 2, 1)

        p_grid.setColumnStretch(0, 0)
        p_grid.setColumnStretch(1, 1)
        layout.addLayout(p_grid)

        # Output-resolution statement. Fusion is always written on the optical
        # base layer's native grid, with the thermal band upsampled and
        # guided-filter sharpened onto it -- stated here so the analyst knows
        # the product keeps the high-resolution geometry.
        self.lbl_res_note = QLabel(
            "Output keeps the EO base layer's native resolution. The thermal band "
            "is upsampled and edge-sharpened against the EO image before fusing.",
            self,
        )
        self.lbl_res_note.setWordWrap(True)
        self.lbl_res_note.setStyleSheet("font-size: 11px; color: #FFFFFF; background: transparent;")
        layout.addWidget(self.lbl_res_note)

        # ── 4. Run Button ──────────────────────────────────────────────────
        layout.addSpacing(4)
        self.btn_run = QPushButton("Run Fusion", self)
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(self._on_run_clicked)
        layout.addWidget(self.btn_run)

    # ── Helpers ────────────────────────────────────────────────────────────

    def _on_method_changed(self, idx: int):
        is_heatmap = (self.combo_method.currentData() == "activity_heatmap")
        self.lbl_colormap.setVisible(is_heatmap)
        self.combo_colormap.setVisible(is_heatmap)

    def _on_weight_slider_changed(self, val: int):
        self.lbl_weight_val.setText(f"{val}%")

    def _on_run_clicked(self):
        # Resolve EO layer
        eo_layer = self.combo_eo_layer.currentLayer()
        if not eo_layer or not isinstance(eo_layer, QgsRasterLayer) or not eo_layer.isValid():
            QMessageBox.warning(self, "EO-Thermal Fusion", "Please select a valid Optical (EO) raster layer.")
            return
        eo_path = eo_layer.source().split("|")[0]

        # Resolve Thermal layer
        th_layer = self.combo_th_layer.currentLayer()
        if not th_layer or not isinstance(th_layer, QgsRasterLayer) or not th_layer.isValid():
            QMessageBox.warning(self, "EO-Thermal Fusion", "Please select a valid Thermal raster layer.")
            return
        th_path = th_layer.source().split("|")[0]

        # Scientific, professional output filename referencing both parents
        eo_stem = PathManager.sanitize_filename(eo_layer.name() or Path(eo_path).stem)
        th_stem = PathManager.sanitize_filename(th_layer.name() or Path(th_path).stem)
        method = self.combo_method.currentData()
        method_alias = "HEATMAP" if method == "activity_heatmap" else "STRUCT"
        cmap = self.combo_colormap.currentData().upper() if method == "activity_heatmap" else "NATURAL"
        
        base_name = PathManager.stem("Fusion", th_stem, method_alias.lower() + "-" + cmap.lower(), "eo-" + eo_stem)
        out_path = PathManager.resolve_output_path("fusion", base_name, ext=".tif")

        params = {
            "task_type": "eo_thermal_fusion",
            "eo_path": eo_path,
            "thermal_path": th_path,
            "output_path": out_path,
            "method": method,
            "blend_weight": float(self.slider_weight.value()) / 100.0,
            "colormap_name": self.combo_colormap.currentData(),
            # Adaptive contrast is always beneficial for fusion visibility, so it
            # is a fixed best-result default rather than a user toggle.
            "enhance_contrast": True,
            "target_grid": "eo",
            "guided_sharpen": True,
        }
        self.run_requested.emit(params)

    def set_enabled(self, enabled: bool):
        self.btn_run.setEnabled(enabled)
        self.combo_eo_layer.setEnabled(enabled)
        self.combo_th_layer.setEnabled(enabled)
        self.combo_method.setEnabled(enabled)
        self.combo_colormap.setEnabled(enabled)
        self.slider_weight.setEnabled(enabled)
