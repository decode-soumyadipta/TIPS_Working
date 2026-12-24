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
from qgis.PyQt.QtXml import QDomDocument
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
from qgis.core import (
    QgsMapLayer,
    QgsProject,
    QgsRasterLayer,
    QgsRasterBandStats,
    QgsSingleBandPseudoColorRenderer,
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


try:
    from ..core import satvu_style as satvu
except (ImportError, ValueError):
    from core import satvu_style as satvu

COLOR_RAMP_DEFINITIONS = {
    satvu.KEY: [(pos, QColor(*rgb)) for pos, rgb in satvu.STOPS],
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


#: Palette key of the "Grayscale" choice: not a ramp, it restores the layer's own look.
ORIGINAL_KEY = "original"
#: Layer custom property holding the layer's symbology as it was before the first ramp was applied
#: (QGIS style XML). It lives on the layer, so it is saved with the project.
ORIGINAL_PROP = "tips/original_symbology"


def build_pseudo_renderer(layer, band, palette_key, min_val, max_val, invert, fallback_opacity=1.0):
    """A QgsSingleBandPseudoColorRenderer for ``palette_key`` stretched to ``min_val``..``max_val``,
    with a persistent QgsGradientColorRamp so the QGIS symbology dialog shows the same ramp."""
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
        renderer.setOpacity(fallback_opacity)

    return renderer


def percentile_range(layer, band=1):
    """2 % - 98 % cumulative-cut range of a band (the SatVu default stretch), or None."""
    try:
        cut = layer.dataProvider().cumulativeCut(band, satvu.CUT_LOW, satvu.CUT_HIGH, layer.extent(), 250000)
        if isinstance(cut, (list, tuple)) and len(cut) == 2 and cut[1] > cut[0]:
            return float(cut[0]), float(cut[1])
    except Exception:
        pass
    return None


def apply_default_style(layer):
    """Colour a freshly loaded thermal layer in the SatVu default scheme and remember how it looked
    before (so "Grayscale" still works). Leaves a layer alone that already has a ramp.
    Returns True when the style was applied."""
    try:
        if not isinstance(layer, QgsRasterLayer) or not layer.isValid() or layer.bandCount() != 1:
            return False
        if layer.renderer() is not None and layer.renderer().type() not in ("singlebandgray", "multibandcolor"):
            return False                # already has a ramp or classes of its own: never override
        rng = percentile_range(layer, 1)
        if rng is None:
            st = stats_for(layer, 1)
            rng = (float(st.minimumValue), float(st.maximumValue))
        if not all(math.isfinite(v) for v in rng):
            return False
        renderer = build_pseudo_renderer(layer, 1, satvu.KEY, rng[0], rng[1], False,
                                         fallback_opacity=1.0)
        layer.setCustomProperty(ORIGINAL_PROP, ColorRampWidget._symbology_xml(layer))
        layer.setRenderer(renderer)
        set_ramp_properties(layer, satvu.KEY, satvu.STRETCH, False)
        layer.triggerRepaint()
        return True
    except Exception:
        return False


def style_like_with_full_range(target, source):
    """Give ``target`` (e.g. a super-resolved layer) the palette of ``source`` stretched over the *whole*
    data range, so the hottest and coldest pixels are not clipped off by a 2 %-98 % cut.
    Returns True when it did; otherwise the caller keeps a plain copy of the source's style."""
    try:
        if not isinstance(source.renderer(), QgsSingleBandPseudoColorRenderer):
            return False
        palette = source.customProperty(RAMP_PROPS[0]) or satvu.KEY
        if palette not in COLOR_RAMP_DEFINITIONS:
            return False
        invert = source.customProperty(RAMP_PROPS[2]) == "1"
        lo = hi = None
        for lyr in (source, target):
            st = stats_for(lyr, 1)
            if math.isfinite(st.minimumValue) and math.isfinite(st.maximumValue):
                lo = st.minimumValue if lo is None else min(lo, st.minimumValue)
                hi = st.maximumValue if hi is None else max(hi, st.maximumValue)
        if lo is None or hi is None or not hi > lo:
            return False
        renderer = build_pseudo_renderer(target, 1, palette, lo, hi, invert,
                                         fallback_opacity=source.renderer().opacity())
        target.setRenderer(renderer)
        set_ramp_properties(target, palette, "minmax", invert)
        return True
    except Exception:
        return False


#: What the Colour Ramp page last applied to a layer (palette, stretch, invert), saved with the project,
#: so the page can show the layer's current settings when it is selected.
RAMP_PROPS = ("tips/ramp_palette", "tips/ramp_stretch", "tips/ramp_invert")


def set_ramp_properties(layer, palette, stretch, invert):
    layer.setCustomProperty(RAMP_PROPS[0], palette)
    layer.setCustomProperty(RAMP_PROPS[1], stretch)
    layer.setCustomProperty(RAMP_PROPS[2], "1" if invert else "0")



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
        self.combo_palette.addItem(satvu.LABEL, satvu.KEY)
        self.combo_palette.addItem("VIBGYOR Rainbow", "vibgyor")
        self.combo_palette.addItem("Ironbow", "ironbow")
        self.combo_palette.addItem("Inferno", "inferno")
        self.combo_palette.addItem("Magma", "magma")
        self.combo_palette.addItem("White Hot", "white_hot")
        self.combo_palette.addItem("Black Hot", "black_hot")
        # Not a ramp: puts the layer back to the look it had before any ramp was applied.
        self.combo_palette.addItem("Grayscale", ORIGINAL_KEY)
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
        self.combo_stretch.setCurrentIndex(0)          # Auto Stretch (2%-98%), like the SatVu default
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

        self.btn_export = QPushButton("Export RGB view…", self)
        self.btn_export.setToolTip("Saves display colours only. Calculate temperatures on the original band.")
        self.btn_export.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_export.clicked.connect(self._on_export_clicked)

        btn_row.addWidget(self.btn_apply, 1)
        btn_row.addWidget(self.btn_export)
        layout.addLayout(btn_row)

        self.combo_palette.currentIndexChanged.connect(self._on_palette_changed)
        self._on_palette_changed()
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
            st = stats_for(layer, 1)          # sampled for a large image: never a full read on the GUI thread
            self.lbl_data_note.setText(
                "Display only. Pixel values are never changed: every tool and picker reads the original "
                "file values (data range {}{:.2f} to {:.2f}). The legend shows the colour-stretch range.".format(
                    "about " if st.approximate else "", st.minimumValue, st.maximumValue))
        except Exception:
            self.lbl_data_note.setText("Display only. Pixel values are never changed.")

    def _on_layer_selection_changed(self, layer):
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid():
            self._update_data_note(layer)
        self._refresh_bands()
        self._reflect_layer_settings(layer)
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid() and layer.renderer():
            curr_op = int(round(layer.renderer().opacity() * 100.0))
            self.slider_opacity.blockSignals(True)
            self.slider_opacity.setValue(curr_op)
            self.lbl_opacity_val.setText(f"{curr_op}%")
            self.slider_opacity.blockSignals(False)

    def _reflect_layer_settings(self, layer) -> None:
        """Show the palette, stretch and invert setting the layer currently has (SatVu default when it
        was loaded by TIPS, or whatever was last applied), so the page never contradicts the map."""
        try:
            if not isinstance(layer, QgsRasterLayer):
                return
            palette = layer.customProperty(RAMP_PROPS[0])
            if not palette:
                return
            for combo, value in ((self.combo_palette, palette),
                                 (self.combo_stretch, layer.customProperty(RAMP_PROPS[1]))):
                i = combo.findData(value)
                if i >= 0:
                    combo.setCurrentIndex(i)
            self.chk_invert.setChecked(layer.customProperty(RAMP_PROPS[2]) == "1")
        except Exception:
            pass

    def _on_opacity_changed(self, val: int):
        self.lbl_opacity_val.setText(f"{val}%")
        layer = self._get_target_layer_silent()
        if layer and layer.isValid():
            opacity = float(val) / 100.0
            if layer.renderer():
                layer.renderer().setOpacity(opacity)
            layer.triggerRepaint()

    def _on_palette_changed(self, *_):
        """Stretch, invert and Export only mean something for a colour ramp, not for "Original"."""
        ramp = self.combo_palette.currentData() != ORIGINAL_KEY
        for w in (self.combo_stretch, self.chk_invert, self.custom_range_container, self.btn_export):
            w.setEnabled(ramp)
        self.btn_export.setToolTip("Saves display colours only. Calculate temperatures on the original band."
                                   if ramp else "Choose a colour ramp to export its picture.")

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

    def _build_pseudo_renderer(self, layer, band, palette_key, min_val, max_val, invert):
        """Constructs a calibrated QgsSingleBandPseudoColorRenderer with persistent QgsGradientColorRamp."""
        return build_pseudo_renderer(layer, band, palette_key, min_val, max_val, invert,
                                     fallback_opacity=float(self.slider_opacity.value()) / 100.0)

    # ── Action Handlers ────────────────────────────────────────────────────

    def _on_apply_clicked(self):
        """Applies color ramp styling directly to active raster layer in QGIS."""
        layer = self._get_target_layer()
        if not layer:
            return

        band = self.combo_band.currentData() or 1
        palette_key = self.combo_palette.currentData()
        invert = self.chk_invert.isChecked()

        if palette_key == ORIGINAL_KEY:
            self._restore_original(layer)
            return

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
            set_ramp_properties(layer, palette_key, self.combo_stretch.currentData(), invert)
            self._refresh_layer(layer)

            if self.iface and hasattr(self.iface, "messageBar"):
                self.iface.messageBar().pushSuccess(
                    "Thermal Color Ramp",
                    f"Applied '{self.combo_palette.currentText()}' [{min_val:.1f} to {max_val:.1f}] to {layer.name()}"
                )
        except Exception as e:
            QMessageBox.critical(self, "Error Applying Color Ramp", f"Failed to apply thermal color ramp:\n{str(e)}")

    # ── "Original": remember and restore the layer's own look ──────────────

    @staticmethod
    def _symbology_xml(layer: QgsMapLayer) -> str:
        doc = QDomDocument("qgis")
        layer.exportNamedStyle(doc, categories=QgsMapLayer.Symbology)
        return doc.toString()

    @staticmethod
    def _apply_symbology_xml(layer: QgsMapLayer, xml: str) -> bool:
        doc = QDomDocument()
        if not doc.setContent(xml):
            return False
        result = layer.importNamedStyle(doc, categories=QgsMapLayer.Symbology)
        return bool(result[0] if isinstance(result, tuple) else result)

    def _remember_original(self, layer: QgsRasterLayer) -> None:
        """Keeps the layer's look from before the first ramp, once. Applying more ramps later never
        overwrites it, so "Original" always means before TIPS coloured the layer."""
        if layer.customProperty(ORIGINAL_PROP):
            return
        layer.setCustomProperty(ORIGINAL_PROP, self._symbology_xml(layer))

    def _refresh_layer(self, layer: QgsRasterLayer) -> None:
        layer.triggerRepaint()
        if hasattr(layer, "emitStyleChanged"):
            layer.emitStyleChanged()
        if self.iface and hasattr(self.iface, "layerTreeView"):
            try:                    # the legend refresh is cosmetic: it must never undo "applied"
                self.iface.layerTreeView().refreshLayerSymbology(layer.id())
            except Exception:
                pass

    def _restore_original(self, layer: QgsRasterLayer) -> None:
        """Puts the layer back to the look it had before a colour ramp was applied.

        1. The remembered look (kept on the layer, so it also survives saving the project).
        2. Otherwise, if a ramp is on the layer but nothing was remembered (it was applied by an
           older version), QGIS's default look for that file, as if it had just been loaded.
        3. Otherwise there is nothing to undo and the layer is left exactly as it is.
        """
        saved = layer.customProperty(ORIGINAL_PROP)
        try:
            if saved:
                ok = self._apply_symbology_xml(layer, saved)
                how = "its original look"
            elif isinstance(layer.renderer(), QgsSingleBandPseudoColorRenderer):
                fresh = QgsRasterLayer(layer.source(), layer.name(), layer.providerType())
                ok = fresh.isValid() and self._apply_symbology_xml(layer, self._symbology_xml(fresh))
                how = "QGIS's default look"
            else:
                self._note("{} is already in its original look.".format(layer.name()))
                return
            if not ok:
                raise RuntimeError("the saved look could not be applied")
            set_ramp_properties(layer, ORIGINAL_KEY, self.combo_stretch.currentData(), False)
            self._refresh_layer(layer)
            self._on_layer_selection_changed(layer)            # keeps the opacity slider in step
            self._note("{} is back to {}.".format(layer.name(), how))
        except Exception as e:
            QMessageBox.critical(self, "Original Not Restored", "Could not restore the original look: {}".format(e))

    def _note(self, text: str) -> None:
        if self.iface and hasattr(self.iface, "messageBar"):
            try:
                self.iface.messageBar().pushSuccess("Thermal Color Ramp", text)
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
        self.btn_export.setEnabled(enabled)
