"""
TIPS Thermal Color Ramp Widget
==============================
Applies high-dynamic-range thermal colormaps (Rainbow/Turbo, FLIR Ironbow, Inferno, Magma)
directly and accurately to thermal infrared rasters in QGIS.

Features:
  - 4 Popular Thermal Colormaps + Monochrome:
      1. Rainbow / Turbo (Spectral Dynamic Range)
      2. Ironbow (FLIR Hot Metal: Black-Purple-Crimson-Orange-Yellow-White)
      3. Inferno (Perceptually Uniform Fiery Black-Crimson-Yellow)
      4. Magma (Deep Violet-Coral-Radiant White)
      5. White Hot & Black Hot (Standard Military / Industrial Monochrome)
  - Calibrated Contrast Stretching:
      - 2% - 98% Cumulative Cut (Recommended: eliminates noise/outliers)
      - Min - Max (100% Data Range)
      - Standard Deviation (Mean ± 2σ)
      - Custom Numeric Min / Max
  - Non-destructive Instant Layer Styling (QgsSingleBandPseudoColorRenderer)
"""
from __future__ import annotations
import math
try:
    from .ranges import stats_for, fit_legend
except ImportError:
    from gui.ranges import stats_for, fit_legend


import os
import sys
from pathlib import Path
from typing import Optional, Tuple, List, Dict, Any

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QLineEdit, QFileDialog, QComboBox, QCheckBox, QRadioButton, QButtonGroup,
    QSizePolicy, QMessageBox, QDoubleSpinBox, QSlider
)
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
try:
    from .qgis_compat import renderer_band
except ImportError:
    from gui.qgis_compat import renderer_band
from qgis.core import (
    QgsProject,
    QgsRasterLayer,
    QgsRasterBandStats,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleBandGrayRenderer,
    QgsContrastEnhancement,
    QgsRasterShader,
    QgsColorRampShader,
    QgsColorRamp,
    QgsGradientColorRamp,
    QgsGradientStop,
    QgsMapLayerProxyModel,
    QgsRasterPipe,
    QgsRasterFileWriter,
)

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from core.path_manager import PathManager


# Color stops defined as list of (normalized_position [0.0..1.0], QColor(r, g, b))
try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


COLOR_RAMP_DEFINITIONS = {
    "vibgyor": [
        (0.00, QColor(148, 0, 211)),   # Violet
        (0.16, QColor(75, 0, 130)),    # Indigo
        (0.33, QColor(0, 50, 255)),    # Pure Blue
        (0.50, QColor(0, 215, 40)),    # Vibrant Green
        (0.67, QColor(255, 235, 0)),   # Bright Pure Yellow
        (0.83, QColor(255, 120, 0)),   # Radiant Orange
        (1.00, QColor(255, 0, 0)),     # Pure Vivid Red (#FF0000)
    ],
    "turbo": [
        (0.00, QColor(148, 0, 211)),   # Violet
        (0.16, QColor(75, 0, 130)),    # Indigo
        (0.33, QColor(0, 50, 255)),    # Pure Blue
        (0.50, QColor(0, 215, 40)),    # Vibrant Green
        (0.67, QColor(255, 235, 0)),   # Bright Pure Yellow
        (0.83, QColor(255, 120, 0)),   # Radiant Orange
        (1.00, QColor(255, 0, 0)),     # Pure Vivid Red (#FF0000)
    ],
    "ironbow": [
        (0.00, QColor(0, 0, 0)),       # Cold Black
        (0.12, QColor(32, 10, 85)),    # Deep Indigo
        (0.30, QColor(80, 0, 130)),    # Purple
        (0.50, QColor(185, 15, 55)),   # Crimson Red
        (0.70, QColor(245, 110, 0)),   # Hot Orange
        (0.88, QColor(255, 220, 25)),  # Golden Yellow
        (1.00, QColor(255, 255, 255)), # White Hot
    ],
    "inferno": [
        (0.00, QColor(0, 0, 4)),       # Black
        (0.20, QColor(66, 10, 104)),   # Deep Violet
        (0.40, QColor(147, 38, 103)),  # Crimson
        (0.65, QColor(221, 81, 58)),   # Fiery Orange
        (0.85, QColor(252, 165, 10)),  # Golden Yellow
        (1.00, QColor(252, 255, 164)), # Pale White Yellow
    ],
    "magma": [
        (0.00, QColor(0, 0, 4)),       # Black
        (0.20, QColor(49, 17, 85)),    # Deep Purple
        (0.45, QColor(114, 31, 129)),  # Violet
        (0.70, QColor(222, 73, 104)),  # Coral Pink
        (0.90, QColor(251, 180, 140)), # Light Peach
        (1.00, QColor(252, 253, 191)), # Radiant White
    ],
    "white_hot": [
        (0.00, QColor(0, 0, 0)),       # Black (Cold)
        (1.00, QColor(255, 255, 255)), # White (Hot)
    ],
    "black_hot": [
        (0.00, QColor(255, 255, 255)), # White (Cold)
        (1.00, QColor(0, 0, 0)),       # Black (Hot)
    ],
}


class ColorRampWidget(CollapsibleCard):
    """
    Collapsible Card UI for applying and exporting accurate thermal color ramps.
    """
    def __init__(self, iface, parent=None):
        super().__init__(
            title="Thermal Color Ramp",
            parent=parent,
            initially_expanded=False
        )
        self.iface = iface
        #: layer id -> the renderer the layer had before the first TIPS colour ramp was applied to it,
        #: so Reset can bring back exactly what was there (its own greyscale stretch included).
        self._originals: Dict[str, Any] = {}
        try:
            QgsProject.instance().layerWillBeRemoved.connect(self._forget_layer)
        except Exception:
            pass

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── 1. Layer Selection ─────────────────────────────────────────────
        self._header(layout, "Thermal Input Layer")
        self.combo_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_layer, "RasterLayer")
        self.combo_layer.layerChanged.connect(self._on_layer_selection_changed)
        layout.addWidget(self.combo_layer)
        self.lbl_data_note = QLabel("", self)
        self.lbl_data_note.setWordWrap(True)
        self.lbl_data_note.setStyleSheet("font-size: 11px; color: #C9B8FF; background: transparent;")
        layout.addWidget(self.lbl_data_note)

        # ── 2. Color Ramp & Stretch Parameters ─────────────────────────────
        self._header(layout, "Ramp & Contrast Settings")
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        # Palette
        lbl_palette = QLabel("Thermal Palette:", self)
        lbl_palette.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_palette = QComboBox(self)
        self.combo_palette.addItem("VIBGYOR Rainbow", "vibgyor")
        self.combo_palette.addItem("Ironbow", "ironbow")
        self.combo_palette.addItem("Inferno", "inferno")
        self.combo_palette.addItem("Magma", "magma")
        self.combo_palette.addItem("White Hot", "white_hot")
        self.combo_palette.addItem("Black Hot", "black_hot")
        self.combo_palette.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        grid.addWidget(lbl_palette, 0, 0)
        grid.addWidget(self.combo_palette, 0, 1)

        # Contrast Stretch
        lbl_stretch = QLabel("Contrast Stretch:", self)
        lbl_stretch.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_stretch = QComboBox(self)
        self.combo_stretch.addItem("Auto Stretch (2%–98%)", "percentile")
        self.combo_stretch.addItem("Full Range (Min–Max)", "minmax")
        self.combo_stretch.addItem("Standard Dev (2σ)", "stddev")
        self.combo_stretch.addItem("Custom Range", "custom")
        self.combo_stretch.setCurrentIndex(1)
        self.combo_stretch.currentIndexChanged.connect(self._on_stretch_changed)
        self.combo_stretch.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        grid.addWidget(lbl_stretch, 1, 0)
        grid.addWidget(self.combo_stretch, 1, 1)

        # Band selection
        lbl_band = QLabel("Raster Band:", self)
        lbl_band.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_band = QComboBox(self)
        self.combo_band.addItem("Band 1 (Thermal)", 1)
        grid.addWidget(lbl_band, 2, 0)
        grid.addWidget(self.combo_band, 2, 1)

        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        # Custom Min/Max Row (Hidden by default)
        self.custom_range_container = QWidget(self)
        custom_row = QHBoxLayout(self.custom_range_container)
        custom_row.setContentsMargins(0, 2, 0, 2)
        custom_row.setSpacing(6)

        lbl_cmin = QLabel("Min Value:", self.custom_range_container)
        lbl_cmin.setStyleSheet("font-size: 13px; color: #FFFFFF; background: transparent;")
        self.spin_cmin = QDoubleSpinBox(self.custom_range_container)
        self.spin_cmin.setRange(-99999.0, 99999.0)
        self.spin_cmin.setValue(0.0)

        lbl_cmax = QLabel("Max Value:", self.custom_range_container)
        lbl_cmax.setStyleSheet("font-size: 13px; color: #FFFFFF; background: transparent;")
        self.spin_cmax = QDoubleSpinBox(self.custom_range_container)
        self.spin_cmax.setRange(-99999.0, 99999.0)
        self.spin_cmax.setValue(255.0)

        custom_row.addWidget(lbl_cmin)
        custom_row.addWidget(self.spin_cmin, 1)
        custom_row.addWidget(lbl_cmax)
        custom_row.addWidget(self.spin_cmax, 1)
        layout.addWidget(self.custom_range_container)
        self.custom_range_container.setVisible(False)

        # Invert ramp checkbox
        self.chk_invert = QCheckBox("Invert Palette (Reverse Cold and Hot)", self)
        self.chk_invert.setStyleSheet("font-size: 13px; color: #FFFFFF; background: transparent;")
        layout.addWidget(self.chk_invert)

        # ── 3. Transparency / Opacity Slider ───────────────────────────────
        self._header(layout, "Layer Opacity")
        op_row = QHBoxLayout()
        op_row.setContentsMargins(0, 0, 0, 0)
        op_row.setSpacing(8)

        lbl_op = QLabel("Opacity:", self)
        lbl_op.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.slider_opacity = QSlider(Qt.Horizontal, self)
        self.slider_opacity.setRange(0, 100)
        self.slider_opacity.setValue(100)
        self.slider_opacity.valueChanged.connect(self._on_opacity_changed)

        self.lbl_opacity_val = QLabel("100%", self)
        self.lbl_opacity_val.setFixedWidth(38)
        self.lbl_opacity_val.setStyleSheet("font-size: 13px; font-weight: normal; color: #B39DFF; background: transparent;")

        op_row.addWidget(lbl_op)
        op_row.addWidget(self.slider_opacity, 1)
        op_row.addWidget(self.lbl_opacity_val)
        layout.addLayout(op_row)

        # ── 4. Actions ─────────────────────────────────────────────────────
        layout.addSpacing(4)
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)

        self.btn_apply = QPushButton("Apply Color Ramp to Layer", self)
        self.btn_apply.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_apply.clicked.connect(self._on_apply_clicked)

        self.btn_reset = QPushButton("Reset", self)
        self.btn_reset.setToolTip("Take the colour ramp off and return the layer to the greyscale it had before. "
                                  "Only the display changes; pixel values are never touched.")
        self.btn_reset.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_reset.clicked.connect(self._on_reset_clicked)

        self.btn_export = QPushButton("Export RGB view…", self)
        self.btn_export.setToolTip("Saves display colours only. Calculate temperatures on the original band.")
        self.btn_export.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_export.clicked.connect(self._on_export_clicked)

        btn_row.addWidget(self.btn_apply, 1)
        btn_row.addWidget(self.btn_reset)
        btn_row.addWidget(self.btn_export)
        layout.addLayout(btn_row)

        self._refresh_bands()

    # ── Internal Helpers ───────────────────────────────────────────────────

    def _header(self, parent_layout: QVBoxLayout, text: str):
        lbl = QLabel(text, self)
        lbl.setStyleSheet(
            "font-size: 11px; font-weight: normal; color: #FFFFFF; "
            "text-transform: uppercase;  margin-top: 4px; background: transparent;"
        )
        parent_layout.addWidget(lbl)

    def _get_target_layer_silent(self) -> Optional[QgsRasterLayer]:
        layer = self.combo_layer.currentLayer()
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid():
            return layer
        return None

    def _update_data_note(self, layer):
        try:
            st = layer.dataProvider().bandStatistics(1)
            self.lbl_data_note.setText(
                "Display only. Pixel values are never changed: every tool and picker reads the original "
                "file values (data range {:.2f} to {:.2f}). The legend shows the colour-stretch range.".format(
                    st.minimumValue, st.maximumValue))
        except Exception:
            self.lbl_data_note.setText("Display only. Pixel values are never changed.")

    def _on_layer_selection_changed(self, layer):
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid():
            self._update_data_note(layer)
        self._refresh_bands()
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid() and layer.renderer():
            curr_op = int(round(layer.renderer().opacity() * 100.0))
            self.slider_opacity.blockSignals(True)
            self.slider_opacity.setValue(curr_op)
            self.lbl_opacity_val.setText(f"{curr_op}%")
            self.slider_opacity.blockSignals(False)

    def _on_opacity_changed(self, val: int):
        self.lbl_opacity_val.setText(f"{val}%")
        layer = self._get_target_layer_silent()
        if layer and layer.isValid():
            opacity = float(val) / 100.0
            if layer.renderer():
                layer.renderer().setOpacity(opacity)
            layer.triggerRepaint()

    def _on_stretch_changed(self, idx: int):
        mode = self.combo_stretch.currentData()
        self.custom_range_container.setVisible(mode == "custom")

    def _get_target_layer(self) -> Optional[QgsRasterLayer]:
        """Resolves target QgsRasterLayer from active selection."""
        layer = self.combo_layer.currentLayer()
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid():
            return layer
        QMessageBox.warning(self, "No Layer Selected", "Please select a valid raster layer from the dropdown.")
        return None

    def _refresh_bands(self):
        """Updates band combo based on selected layer."""
        self.combo_band.clear()
        layer = self.combo_layer.currentLayer()
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid():
            count = layer.bandCount()
            for b in range(1, count + 1):
                name = layer.bandName(b) or f"Band {b}"
                self.combo_band.addItem(f"{b}: {name}", b)
        else:
            self.combo_band.addItem("Band 1", 1)

    def _calculate_stretch_range(self, layer: QgsRasterLayer, band: int) -> Tuple[float, float]:
        """Calculates calibrated min/max dynamic range according to user stretch selection."""
        provider = layer.dataProvider()
        stretch_mode = self.combo_stretch.currentData()

        if stretch_mode == "custom":
            if self.spin_cmin.value() >= self.spin_cmax.value():
                raise ValueError("Display minimum must be below maximum.")
            return float(self.spin_cmin.value()), float(self.spin_cmax.value())

        # Full stats
        stats = stats_for(layer, band)
        min_val = stats.minimumValue
        max_val = stats.maximumValue

        if not math.isfinite(min_val) or not math.isfinite(max_val):
            raise ValueError("No valid pixels in this band.")
        if stretch_mode == "minmax":
            return min_val, max_val

        if stretch_mode == "stddev":
            # 2 standard deviations
            s_min = max(min_val, stats.mean - 2.0 * stats.stdDev)
            s_max = min(max_val, stats.mean + 2.0 * stats.stdDev)
            if s_max > s_min:
                return s_min, s_max
            return min_val, max_val

        # Default: 2% - 98% Percentile / Cumulative Cut
        try:
            cut = provider.cumulativeCut(band, 0.02, 0.98, layer.extent(), 250000)
            if isinstance(cut, (list, tuple)) and len(cut) == 2:
                c_min, c_max = float(cut[0]), float(cut[1])
                if c_max > c_min:
                    return c_min, c_max
        except Exception:
            pass

        # Fallback to mean ± 2 sigma
        s_min = stats.mean - 2.0 * stats.stdDev
        s_max = stats.mean + 2.0 * stats.stdDev
        if s_max > s_min and s_min >= min_val and s_max <= max_val:
            return s_min, s_max

        return min_val, max_val

    def _build_pseudo_renderer(
        self,
        layer: QgsRasterLayer,
        band: int,
        palette_key: str,
        min_val: float,
        max_val: float,
        invert: bool
    ) -> QgsSingleBandPseudoColorRenderer:
        """Constructs a calibrated QgsSingleBandPseudoColorRenderer with persistent QgsGradientColorRamp."""
        stops = COLOR_RAMP_DEFINITIONS.get(palette_key, COLOR_RAMP_DEFINITIONS["turbo"])
        if max_val <= min_val:
            max_val = min_val

        val_range = max_val - min_val

        # Sort stops by normalized position
        sorted_stops = sorted(stops, key=lambda x: x[0])
        if invert:
            sorted_stops = [(1.0 - pos, col) for pos, col in reversed(sorted_stops)]

        # Build QgsGradientColorRamp for persistent QGIS symbology & transparency support
        color1 = sorted_stops[0][1]
        color2 = sorted_stops[-1][1]
        intermediate_stops = []
        for pos, col in sorted_stops[1:-1]:
            intermediate_stops.append(QgsGradientStop(pos, col))

        gradient_ramp = QgsGradientColorRamp(color1, color2, False, intermediate_stops)

        items = []
        for frac, color in sorted_stops:
            item_val = min_val + frac * val_range
            lbl = f"{item_val:.9g}"
            items.append(QgsColorRampShader.ColorRampItem(item_val, color, lbl))

        items.sort(key=lambda x: x.value)

        shader_fn = QgsColorRampShader(min_val, max_val)
        shader_fn.setColorRampType(QgsColorRampShader.Interpolated)
        shader_fn.setClassificationMode(QgsColorRampShader.Continuous)
        shader_fn.setColorRampItemList(items if val_range else items[:1])
        shader_fn.setSourceColorRamp(gradient_ramp)

        raster_shader = QgsRasterShader()
        raster_shader.setRasterShaderFunction(shader_fn)

        renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), band, raster_shader)
        renderer.setClassificationMin(min_val)
        renderer.setClassificationMax(max_val)

        # Preserve existing opacity
        if layer.renderer() is not None:
            renderer.setOpacity(layer.renderer().opacity())
        else:
            renderer.setOpacity(float(self.slider_opacity.value()) / 100.0)

        return renderer

    # ── Action Handlers ────────────────────────────────────────────────────

    def _on_apply_clicked(self):
        """Applies color ramp styling directly to active raster layer in QGIS."""
        layer = self._get_target_layer()
        if not layer:
            return

        band = self.combo_band.currentData() or 1
        palette_key = self.combo_palette.currentData()
        invert = self.chk_invert.isChecked()

        try:
            min_val, max_val = self._calculate_stretch_range(layer, band)
            renderer = self._build_pseudo_renderer(layer, band, palette_key, min_val, max_val, invert)
            st = stats_for(layer, band)
            if self.combo_stretch.currentData() != "minmax":
                fn = renderer.shader().rasterShaderFunction()
                items = fn.colorRampItemList()
                for index, bound in ((0, st.minimumValue), (-1, st.maximumValue)):
                    items[index].label = "Display {:.9g} | Data {:.9g}".format(items[index].value, bound)
                fn.setColorRampItemList(items)
            self._remember_original(layer)
            layer.setRenderer(renderer)
            self._refresh_layer(layer)

            if self.iface and hasattr(self.iface, "messageBar"):
                self.iface.messageBar().pushSuccess(
                    "Thermal Color Ramp",
                    f"Applied '{self.combo_palette.currentText()}' [{min_val:.1f} to {max_val:.1f}] to {layer.name()}"
                )
        except Exception as e:
            QMessageBox.critical(self, "Error Applying Color Ramp", f"Failed to apply thermal color ramp:\n{str(e)}")

    def _forget_layer(self, layer_or_id) -> None:
        """Drops the remembered look of a layer that is leaving the project (the signal may carry
        either the layer or its id, depending on the QGIS build)."""
        lid = layer_or_id if isinstance(layer_or_id, str) else getattr(layer_or_id, "id", lambda: None)()
        self._originals.pop(lid, None)

    def _remember_original(self, layer: QgsRasterLayer) -> None:
        """Keeps the look the layer has right now, unless that look is itself a colour ramp.

        Applying a ramp a second time must not overwrite the memory with the first ramp: Reset has to
        return to what the layer looked like before any ramp, not to the previous ramp.
        """
        current = layer.renderer()
        if current is None or isinstance(current, QgsSingleBandPseudoColorRenderer):
            return
        self._originals[layer.id()] = current.clone()

    def _refresh_layer(self, layer: QgsRasterLayer) -> None:
        layer.triggerRepaint()
        if hasattr(layer, "emitStyleChanged"):
            layer.emitStyleChanged()
        if self.iface and hasattr(self.iface, "layerTreeView"):
            try:
                self.iface.layerTreeView().refreshLayerSymbology(layer.id())
            except Exception:
                pass

    def _greyscale_renderer(self, layer: QgsRasterLayer, band: int) -> QgsSingleBandGrayRenderer:
        """Plain black-to-white greyscale over the band's full data range (the fall-back look)."""
        provider = layer.dataProvider()
        renderer = QgsSingleBandGrayRenderer(provider, band)
        renderer.setGradient(QgsSingleBandGrayRenderer.BlackToWhite)
        st = stats_for(layer, band)
        ce = QgsContrastEnhancement(provider.dataType(band))
        ce.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum, True)
        ce.setMinimumValue(float(st.minimumValue))
        ce.setMaximumValue(float(st.maximumValue))
        renderer.setContrastEnhancement(ce)
        return renderer

    def _on_reset_clicked(self):
        """Removes the colour ramp: back to the layer's previous greyscale, else plain greyscale."""
        layer = self._get_target_layer()
        if not layer:
            return
        current = layer.renderer()
        saved = self._originals.get(layer.id())
        try:
            if saved is not None:
                renderer = saved.clone()
                how = "its previous greyscale"
            elif isinstance(current, QgsSingleBandPseudoColorRenderer):
                band = renderer_band(current) or self.combo_band.currentData() or 1
                renderer = self._greyscale_renderer(layer, band)
                renderer.setOpacity(current.opacity())
                how = "plain greyscale"
            else:
                self._note("Thermal Color Ramp", "{} has no colour ramp to remove.".format(layer.name()))
                return
            layer.setRenderer(renderer)
            self._refresh_layer(layer)
            self._on_layer_selection_changed(layer)          # keeps the opacity slider in step
            self._note("Thermal Color Ramp", "{} is back to {}.".format(layer.name(), how))
        except Exception as e:
            QMessageBox.critical(self, "Reset Failed", "Could not restore the greyscale: {}".format(e))

    def _note(self, title: str, text: str) -> None:
        if self.iface and hasattr(self.iface, "messageBar"):
            try:
                self.iface.messageBar().pushSuccess(title, text)
            except Exception:
                pass

    def _on_export_clicked(self):
        """Exports the styled thermal raster as a 3-band RGB GeoTIFF into centralized output folder."""
        layer = self._get_target_layer()
        if not layer:
            return

        band = self.combo_band.currentData() or 1
        palette_key = self.combo_palette.currentData()
        invert = self.chk_invert.isChecked()

        stem = PathManager.sanitize_filename(layer.name() or "thermal")
        out_path = PathManager.resolve_output_path(
            activity_key="color_ramp",
            base_name=PathManager.stem("Ramp", stem, palette_key),
            ext=".tif"
        )

        try:
            min_val, max_val = self._calculate_stretch_range(layer, band)
            renderer = self._build_pseudo_renderer(layer, band, palette_key, min_val, max_val, invert)

            pipe = QgsRasterPipe()
            pipe.set(layer.dataProvider().clone())
            pipe.set(renderer.clone())

            writer = QgsRasterFileWriter(out_path)
            writer.setOutputFormat("GTiff")
            writer.setCreateOptions(["COMPRESS=DEFLATE", "PREDICTOR=2", "TILED=YES"])

            err = writer.writeRaster(
                pipe,
                layer.width(),
                layer.height(),
                layer.extent(),
                layer.crs()
            )

            if err == QgsRasterFileWriter.NoError and os.path.exists(out_path):
                # Load the newly exported colorized raster into QGIS
                export_layer = QgsRasterLayer(out_path, Path(out_path).stem)
                if export_layer.isValid():
                    QgsProject.instance().addMapLayer(export_layer)
                if self.iface and hasattr(self.iface, "messageBar"):
                    self.iface.messageBar().pushSuccess(
                        "Export Successful",
                        f"Colorized thermal GeoTIFF saved and added to map: {Path(out_path).name}"
                    )
                else:
                    QMessageBox.information(
                        self,
                        "Export Successful",
                        f"Colorized thermal GeoTIFF successfully saved and loaded:\n{out_path}"
                    )
            else:
                QMessageBox.warning(self, "Export Failed", f"Raster file writer returned code: {err}")

        except Exception as e:
            QMessageBox.critical(self, "Export Failed", f"Could not export colorized GeoTIFF:\n{str(e)}")

    def set_enabled(self, enabled: bool):
        self.btn_apply.setEnabled(enabled)
        self.btn_reset.setEnabled(enabled)
        self.btn_export.setEnabled(enabled)
