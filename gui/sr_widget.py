"""
TIPS Super-Resolution Control Panel
===================================
Simplified GIS panel for thermal super-resolution.
Uses active layer selector and centralized datewise output organization.
"""

import os
import sys
from pathlib import Path

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QComboBox,
    QDoubleSpinBox,
    QPushButton,
    QMessageBox
)
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
from qgis.core import QgsMapLayerProxyModel, QgsRasterLayer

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


class SuperResolutionWidget(CollapsibleCard):
    """
    Simplified GUI panel for configuring and running Thermal Super-Resolution.
    Tile size is fixed at 64px, model weights auto-resolved, radiometric preservation always on.
    """
    run_requested = pyqtSignal(dict)

    # Fixed defaults not exposed in UI
    _DEFAULT_PATCH_SIZE = 64
    _DEFAULT_OVERLAP = 16

    def __init__(self, parent=None):
        super().__init__(
            title="Super-Resolution",
            parent=parent,
            initially_expanded=False
        )

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── 1. Input Active Layer Selector ──
        src_label = QLabel("Thermal Raster Layer:", self)
        src_label.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(src_label)

        self.combo_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_layer, "RasterLayer")
        layout.addWidget(self.combo_layer)

        # ── 2. Scale Multiplier ──
        scale_label = QLabel("Scale Multiplier:", self)
        scale_label.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(scale_label)

        self.combo_scale = QComboBox(self)
        self.combo_scale.addItem("4.0x (High Clarity)", "4.0")
        self.combo_scale.addItem("2.0x (Fast Preview)", "2.0")
        self.combo_scale.addItem("Custom Scale", "custom")
        self.combo_scale.currentIndexChanged.connect(self._on_scale_preset_changed)
        layout.addWidget(self.combo_scale)

        # Custom scale inputs (hidden by default)
        self.custom_scale_container = QWidget(self)
        custom_layout = QHBoxLayout(self.custom_scale_container)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        custom_layout.setSpacing(4)

        custom_layout.addWidget(QLabel("Height:"))
        self.spin_scale_h = QDoubleSpinBox(self.custom_scale_container)
        self.spin_scale_h.setRange(1.0, 16.0)
        self.spin_scale_h.setSingleStep(0.5)
        self.spin_scale_h.setValue(4.0)
        custom_layout.addWidget(self.spin_scale_h)

        custom_layout.addWidget(QLabel("Width:"))
        self.spin_scale_w = QDoubleSpinBox(self.custom_scale_container)
        self.spin_scale_w.setRange(1.0, 16.0)
        self.spin_scale_w.setSingleStep(0.5)
        self.spin_scale_w.setValue(4.0)
        custom_layout.addWidget(self.spin_scale_w)

        self.custom_scale_container.setVisible(False)
        layout.addWidget(self.custom_scale_container)

        # ── 3. Action Button ──
        layout.addSpacing(4)
        self.btn_run = QPushButton("Run Super-Resolution", self)
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(self._on_run_clicked)
        layout.addWidget(self.btn_run)

    def _on_scale_preset_changed(self):
        data = self.combo_scale.currentData()
        self.custom_scale_container.setVisible(data == "custom")

    def get_scale_factor(self):
        data = self.combo_scale.currentData()
        if data == "custom":
            return (self.spin_scale_h.value(), self.spin_scale_w.value())
        else:
            val = float(data)
            return (val, val)

    def get_checkpoint_path(self):
        """Auto-resolve best available checkpoint — fine-tuned first, then pretrained."""
        plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sr_dir = os.path.join(plugin_root, "AnyTSRpp-superresolution", "checkpoints")
        for name in ["satvu_finetuned.pth", "satvu_last.pth", "satvu_best.pth", "best.pth"]:
            path = os.path.join(sr_dir, name)
            if os.path.exists(path):
                return path
        return None

    def _on_run_clicked(self):
        layer = self.combo_layer.currentLayer()
        if not layer or not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            QMessageBox.warning(self, "Input Error", "Please select a valid raster layer.")
            return

        input_path = layer.source()
        stem = PathManager.sanitize_filename(layer.name() or Path(input_path).stem)
        scale = self.get_scale_factor()

        if scale[0] == scale[1]:
            scale_tag = f"{int(scale[0]) if float(scale[0]).is_integer() else scale[0]}x"
        else:
            scale_tag = f"{scale[0]}x{scale[1]}x"

        base_name = PathManager.stem("Superres", stem, scale_tag)
        output_path = PathManager.resolve_output_path("super_resolution", base_name, ext=".tif")

        params = {
            "task_type": "super_resolution",
            "input_path": input_path,
            "input_layer": layer,
            "output_path": output_path,
            "checkpoint_path": self.get_checkpoint_path(),
            "scale": scale,
            "patch_size": self._DEFAULT_PATCH_SIZE,
            "overlap": self._DEFAULT_OVERLAP,
            "restore_range": True,
            "auto_load": True
        }
        self.run_requested.emit(params)

    def set_enabled(self, enabled):
        self.btn_run.setEnabled(enabled)
        self.combo_layer.setEnabled(enabled)
        self.combo_scale.setEnabled(enabled)
