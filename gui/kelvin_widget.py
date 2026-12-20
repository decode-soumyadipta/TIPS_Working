"""
TIPS Temperature Unit Converter Panel
=====================================

Converts thermal rasters between Kelvin and degrees Celsius in either direction:

    Kelvin  -> Celsius :  C = K - 273.15
    Celsius -> Kelvin  :  K = C + 273.15

Arithmetic is carried out in float64 and the input's unit is sanity-checked
before writing, so a raster already in the target unit is rejected with an
explanation instead of being silently converted a second time.
"""

import os
import sys
from pathlib import Path

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QMessageBox, QPushButton, QRadioButton
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
from qgis.core import QgsMapLayerProxyModel, QgsRasterLayer

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE
    from . import theme
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE
    from gui import theme
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


class KelvinConverterWidget(CollapsibleCard):
    """Card UI for Kelvin <-> Celsius raster conversion."""

    run_requested = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(
            title="Temperature Unit Conversion",
            parent=parent,
            initially_expanded=False,
        )

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── Direction ───────────────────────────────────────────────────────
        dir_row = QHBoxLayout()
        dir_row.setSpacing(12)

        self.rb_k2c = QRadioButton("Kelvin to Celsius", self)
        self.rb_c2k = QRadioButton("Celsius to Kelvin", self)
        self.rb_k2c.setChecked(True)

        self._dir_group = QButtonGroup(self)
        self._dir_group.addButton(self.rb_k2c)
        self._dir_group.addButton(self.rb_c2k)
        self._dir_group.buttonToggled.connect(self._refresh_labels)

        dir_row.addWidget(self.rb_k2c)
        dir_row.addWidget(self.rb_c2k)
        dir_row.addStretch()
        layout.addLayout(dir_row)

        # ── Input ───────────────────────────────────────────────────────────
        self.lbl_input = QLabel(self)
        self.lbl_input.setStyleSheet(theme.field_label_style())
        layout.addWidget(self.lbl_input)

        self.combo_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_layer, "RasterLayer")
        layout.addWidget(self.combo_layer)

        self.lbl_formula = QLabel(self)
        self.lbl_formula.setStyleSheet(theme.hint_style())
        layout.addWidget(self.lbl_formula)

        # ── Run ─────────────────────────────────────────────────────────────
        self.btn_run = QPushButton(self)
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(self._on_run_clicked)
        layout.addWidget(self.btn_run)

        self._refresh_labels()

    def _direction(self) -> str:
        return "k2c" if self.rb_k2c.isChecked() else "c2k"

    def _refresh_labels(self, *_):
        if self._direction() == "k2c":
            self.lbl_input.setText("Input raster (Kelvin):")
            self.lbl_formula.setText("C = K - 273.15")
            self.btn_run.setText("Convert to Celsius")
        else:
            self.lbl_input.setText("Input raster (Celsius):")
            self.lbl_formula.setText("K = C + 273.15")
            self.btn_run.setText("Convert to Kelvin")

    def _on_run_clicked(self):
        layer = self.combo_layer.currentLayer()
        if not layer or not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            QMessageBox.warning(self, "No Layer", "Select a valid thermal raster layer.")
            return

        direction = self._direction()
        in_path = layer.source().split("|")[0]
        stem = PathManager.sanitize_filename(layer.name() or Path(in_path).stem)
        out_path = PathManager.resolve_output_path(
            "kelvin", PathManager.stem("Celsius" if direction == "k2c" else "Kelvin", PathManager.drop_words(stem, ("kelvin", "celsius"))), ext=".tif")

        self.run_requested.emit({
            "task_type": "temperature_conversion",
            "direction": direction,
            "input_path": in_path,
            "output_path": out_path,
            "input_layer": layer,
        })

    def set_enabled(self, enabled: bool):
        self.btn_run.setEnabled(enabled)
        self.combo_layer.setEnabled(enabled)
        self.rb_k2c.setEnabled(enabled)
        self.rb_c2k.setEnabled(enabled)
