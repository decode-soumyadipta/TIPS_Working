"""
TIPS Layer Display
==================

Everything that changes how a layer *looks* without changing what it contains:
stretch, brightness, contrast, gamma, saturation, opacity and transparency.

Two rules shape this panel:

* **Nothing here edits data.** Every control drives the layer's renderer and
  filter pipeline, so the pixel values on disk are untouched and any tool run
  afterwards still sees the original numbers.
* **The numbers are shown, not just applied.** A stretch is a statistical claim
  about the data, and an image stretched to its own extremes looks convincing
  while meaning very little. The panel always states the range in use and what
  it was derived from, so a display can be reproduced and compared.
"""

from __future__ import annotations
try:
    from .ranges import stats_for, fit_legend
except ImportError:
    from gui.ranges import stats_for, fit_legend


from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QSlider, QWidget,
)
from qgis.core import (
    QgsContrastEnhancement, QgsHueSaturationFilter, QgsMapLayerProxyModel, QgsProject,
    QgsRasterLayer, QgsRasterTransparency, QgsSingleBandGrayRenderer, QgsVectorLayer,
)
from qgis.gui import QgsMapLayerComboBox

try:
    from .tool_base import ToolPage
    from . import theme
    from ..core import display_engine as de
except (ImportError, ValueError):
    from gui.tool_base import ToolPage
    from gui import theme
    from core import display_engine as de


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


GRAYSCALE_MODES = [
    ("Off (colour)", QgsHueSaturationFilter.GrayscaleOff),
    ("Grey - luminosity", QgsHueSaturationFilter.GrayscaleLuminosity),
    ("Grey - average", QgsHueSaturationFilter.GrayscaleAverage),
    ("Grey - lightness", QgsHueSaturationFilter.GrayscaleLightness),
]


try:
    from .layer_combo import tag_raster_combo
except ImportError:
    from gui.layer_combo import tag_raster_combo

class _SliderRow(QWidget):
    """A slider with a live numeric readout and a double-click reset."""

    def __init__(self, minimum, maximum, default, scale=1.0, suffix="", decimals=0, parent=None):
        super().__init__(parent)
        self.scale = float(scale)
        self.default = default
        self.suffix = suffix
        self.decimals = decimals
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(int(minimum), int(maximum))
        self.slider.setValue(int(default))
        self.label = QLabel("", self)
        self.label.setMinimumWidth(46)
        self.label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.label.setStyleSheet(theme.hint_style())
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.label)
        self.slider.valueChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        self.label.setText("{:.{d}f}{s}".format(self.value(), d=self.decimals, s=self.suffix))

    def value(self):
        return self.slider.value() * self.scale

    def raw(self):
        return self.slider.value()

    def set_raw(self, v):
        self.slider.setValue(int(v))

    def reset(self):
        self.slider.setValue(int(self.default))

    def mouseDoubleClickEvent(self, e):
        self.reset()


class LayerDisplayWidget(ToolPage):
    """Stretch, enhancement and transparency for the selected layer."""

    TITLE = "Display & Enhancement"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self._loading = False

        self.combo_layer = QgsMapLayerComboBox(self)
        tag_raster_combo(self.combo_layer)
        set_layer_filters(self.combo_layer, "RasterLayer", "VectorLayer")
        self.combo_layer.layerChanged.connect(self._on_layer_changed)
        self.add_row("Layer", self.combo_layer)

        self.combo_band = QComboBox(self)
        self.combo_band.currentIndexChanged.connect(self._on_band_changed)
        self.combo_band.setToolTip("Band whose values drive the grey or colour display.")
        self.add_row("Band", self.combo_band)

        # ── Stretch ─────────────────────────────────────────────────────────
        self.add_section("Stretch")

        self.combo_stretch = QComboBox(self)
        for label, key in de.STRETCH_METHODS:
            self.combo_stretch.addItem(label, key)
        self.combo_stretch.setCurrentIndex(1)
        self.combo_stretch.currentIndexChanged.connect(self._on_stretch_changed)
        self.combo_stretch.setToolTip(
            "How stored values are mapped onto the display range.\n"
            "Percent clip is the usual choice: it ignores a small tail at each end, "
            "so a handful of extreme pixels cannot flatten everything else.")
        self.add_row("Method", self.combo_stretch)

        self.spin_low = QDoubleSpinBox(self)
        self.spin_low.setRange(0.0, 49.9)
        self.spin_low.setDecimals(2)
        self.spin_low.setValue(de.DEFAULT_PERCENT_LOW)
        self.spin_low.setSuffix(" %")
        self.spin_high = QDoubleSpinBox(self)
        self.spin_high.setRange(50.1, 100.0)
        self.spin_high.setDecimals(2)
        self.spin_high.setValue(de.DEFAULT_PERCENT_HIGH)
        self.spin_high.setSuffix(" %")
        self.row_percent = self._pair("Clip at", self.spin_low, self.spin_high)

        self.spin_std = QDoubleSpinBox(self)
        self.spin_std.setRange(0.1, 10.0)
        self.spin_std.setSingleStep(0.25)
        self.spin_std.setDecimals(2)
        self.spin_std.setValue(de.DEFAULT_STDDEV)
        self.spin_std.setToolTip("Display range is the mean plus and minus this many standard deviations.")
        self.row_std = self.add_row("Standard deviations", self.spin_std)

        self.spin_min = QDoubleSpinBox(self)
        self.spin_min.setRange(-1e12, 1e12)
        self.spin_min.setDecimals(4)
        self.spin_max = QDoubleSpinBox(self)
        self.spin_max.setRange(-1e12, 1e12)
        self.spin_max.setDecimals(4)
        self.spin_max.setValue(1.0)
        self.spin_min.setToolTip(
            "Type the same range on several images to make them directly comparable.")
        self.row_custom = self._pair("Range", self.spin_min, self.spin_max)

        self.combo_extent = QComboBox(self)
        for label, key in de.STAT_EXTENTS:
            self.combo_extent.addItem(label, key)
        self.combo_extent.setToolTip(
            "Measure the statistics over the whole raster, or only over what is "
            "currently on screen.")
        self.advanced_row("Statistics from", self.combo_extent)

        self.combo_accuracy = QComboBox(self)
        for label, key in de.STAT_ACCURACY:
            self.combo_accuracy.addItem(label, key)
        self.combo_accuracy.setToolTip(
            "Estimated samples the raster and is near-instant. Exact reads every "
            "pixel -- use it when the displayed range must be exactly reproducible.")
        self.combo_accuracy.setCurrentIndex(1)
        self.combo_accuracy.hide()

        for w in (self.spin_low, self.spin_high, self.spin_std, self.spin_min, self.spin_max):
            w.valueChanged.connect(self._queue_apply)
        for w in (self.combo_extent, self.combo_accuracy):
            w.currentIndexChanged.connect(self._queue_apply)

        # ── Enhancement ─────────────────────────────────────────────────────
        self.add_section("Enhancement")

        self.sl_brightness = _SliderRow(-255, 255, 0, 1.0, "", 0, self)
        self.sl_brightness.setToolTip("Shifts every displayed value up or down.")
        self.add_row("Brightness", self.sl_brightness)

        self.sl_contrast = _SliderRow(-100, 100, 0, 1.0, "", 0, self)
        self.sl_contrast.setToolTip("Expands or compresses the display range about its middle.")
        self.add_row("Contrast", self.sl_contrast)

        self.sl_gamma = _SliderRow(10, 400, 100, 0.01, "", 2, self)
        self.sl_gamma.setToolTip(
            "Bends the mapping between value and brightness. Below 1 lifts the dark end "
            "(useful for cool background detail); above 1 favours the bright end.")
        self.advanced_row("Gamma", self.sl_gamma)

        self.sl_saturation = _SliderRow(-100, 100, 0, 1.0, "", 0, self)
        self.sl_saturation.setToolTip("Colour intensity. Has no effect on a grey display.")
        self.advanced_row("Saturation", self.sl_saturation)

        self.combo_gray = QComboBox(self)
        for label, mode in GRAYSCALE_MODES:
            self.combo_gray.addItem(label, mode)
        self.combo_gray.setToolTip("Draw a colour layer as grey, by the chosen conversion.")
        self.advanced_row("Greyscale", self.combo_gray)

        self.chk_invert = QCheckBox("Invert (white becomes hot)", self)
        self.chk_invert.setToolTip(
            "Swaps the ends of the display range. On a grey thermal image this switches "
            "between white-hot and black-hot.")
        self.add_widget(self.chk_invert)

        for sl in (self.sl_brightness, self.sl_contrast, self.sl_gamma, self.sl_saturation):
            sl.slider.valueChanged.connect(self._queue_apply)
        self.combo_gray.currentIndexChanged.connect(self._queue_apply)
        self.chk_invert.toggled.connect(self._queue_apply)

        # ── Transparency ────────────────────────────────────────────────────
        self.add_section("Transparency")

        self.sl_opacity = _SliderRow(0, 100, 100, 1.0, " %", 0, self)
        self.sl_opacity.slider.valueChanged.connect(self._queue_apply)
        self.add_row("Opacity", self.sl_opacity)

        self.chk_nodata = QCheckBox("Draw NoData as transparent", self)
        self.chk_nodata.setChecked(True)
        self.chk_nodata.setToolTip(
            "Keeps ground outside the scene see-through instead of a solid block.")
        self.chk_nodata.toggled.connect(self._queue_apply)
        self.add_widget(self.chk_nodata)

        self.spin_hide = QDoubleSpinBox(self)
        self.spin_hide.setRange(-1e12, 1e12)
        self.spin_hide.setDecimals(4)
        self.spin_hide.setValue(0.0)
        self.chk_hide = QCheckBox("Also hide this value", self)
        self.chk_hide.setToolTip(
            "Makes one specific pixel value see-through. Set it to 0 to show only the "
            "detected areas of a mask.")
        self.chk_hide.toggled.connect(self._queue_apply)
        self.spin_hide.valueChanged.connect(self._queue_apply)
        hide_row = QWidget(self)
        hl = QHBoxLayout(hide_row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)
        hl.addWidget(self.chk_hide)
        hl.addWidget(self.spin_hide, 1)
        self.add_widget(hide_row)

        # ── Actions ─────────────────────────────────────────────────────────
        btn_row = QWidget(self)
        bl = QHBoxLayout(btn_row)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        self.btn_apply_all = self.secondary_button("Apply to all rasters", self._apply_to_all, "layers")
        self.btn_apply_all.setToolTip(
            "Gives every loaded raster this exact display range and enhancement, which is "
            "what makes a set of images comparable.")
        self.btn_reset = self.secondary_button("Reset", self._reset, "refresh")
        bl.addWidget(self.btn_apply_all, 1)
        bl.addWidget(self.btn_reset)
        self.add_widget(btn_row)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.contentLayout().addWidget(self.lbl_status)

        # Slider drags fire continuously; applying on a short timer keeps the
        # canvas redraw off the critical path so the sliders stay fluid.
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self.apply)

        self._on_layer_changed()

    # ── Small builders ──────────────────────────────────────────────────────

    def _pair(self, label, a, b):
        w = QWidget(self)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(a, 1)
        lay.addWidget(b, 1)
        return self.add_row(label, w)

    # ── State ───────────────────────────────────────────────────────────────

    def _layer(self):
        return self.combo_layer.currentLayer()

    def _is_raster(self):
        return isinstance(self._layer(), QgsRasterLayer)

    def _queue_apply(self, *_a):
        if not self._loading:
            self._timer.start()

    def _on_stretch_changed(self, *_a):
        self._sync_visibility()
        if self._loading:
            return
        # Seed the custom boxes from the data so switching to Custom starts
        # somewhere sensible instead of 0..1.
        if self.combo_stretch.currentData() == "custom" and self._is_raster():
            try:
                r = self._compute_range(method="percent")
                self._loading = True
                self.spin_min.setValue(r["min"])
                self.spin_max.setValue(r["max"])
            except Exception:
                pass
            finally:
                self._loading = False
        self._queue_apply()

    def _on_band_changed(self, *_a):
        self._queue_apply()

    def _set_row_visible(self, field, visible):
        """Shows or hides a form row, label included.

        The intended state is passed in rather than read back from
        ``isVisible()``: a widget whose page is not on screen yet reports itself
        invisible, so deriving the label's state from the field's would hide the
        label permanently the first time this runs during construction.
        """
        field.setVisible(bool(visible))
        lbl = self.form.labelForField(field)
        if lbl is not None:
            lbl.setVisible(bool(visible))

    def _sync_visibility(self):
        raster = self._is_raster()
        method = self.combo_stretch.currentData()
        self._set_row_visible(self.row_percent, raster and method == "percent")
        self._set_row_visible(self.row_std, raster and method == "stddev")
        self._set_row_visible(self.row_custom, raster and method == "custom")
        self._set_row_visible(self.combo_band, raster and self.combo_band.count() > 1)
        for w in (self.combo_band, self.combo_stretch, self.combo_extent, self.combo_accuracy,
                  self.sl_brightness, self.sl_contrast, self.sl_gamma, self.sl_saturation,
                  self.combo_gray, self.chk_invert, self.chk_nodata, self.chk_hide,
                  self.spin_hide, self.btn_apply_all):
            w.setEnabled(raster)

    def _on_layer_changed(self, *_a):
        layer = self._layer()
        self._loading = True
        try:
            self.combo_band.clear()
            if isinstance(layer, QgsRasterLayer):
                for name, idx in de.band_names(layer):
                    self.combo_band.addItem(name, idx)
                self._read_from_layer(layer)
            self._sync_visibility()
        finally:
            self._loading = False
        if layer is None:
            self.set_status("Load a layer to adjust how it is drawn.")
        else:
            self._describe(layer)

    def _read_from_layer(self, layer):
        """Mirrors the layer's current settings into the controls.

        Without this the panel would show its own defaults while the layer
        looked different, and the first touch of any slider would jump the
        display somewhere unexpected.
        """
        bf = layer.brightnessFilter()
        self.sl_brightness.set_raw(bf.brightness())
        self.sl_contrast.set_raw(bf.contrast())
        self.sl_gamma.set_raw(int(round(bf.gamma() * 100)))
        hs = layer.hueSaturationFilter()
        self.sl_saturation.set_raw(hs.saturation())
        idx = self.combo_gray.findData(hs.grayscaleMode())
        self.combo_gray.setCurrentIndex(max(0, idx))
        try:
            self.sl_opacity.set_raw(int(round(layer.renderer().opacity() * 100)))
        except Exception:
            self.sl_opacity.set_raw(100)
        try:
            self.chk_nodata.setChecked(bool(layer.dataProvider().useSourceNoDataValue(1)))
        except Exception:
            pass

    def _describe(self, layer):
        crs = layer.crs().authid() or "no CRS"
        if isinstance(layer, QgsRasterLayer):
            self.set_status("{}: {} x {}, {} band(s), {}.".format(
                layer.name(), layer.width(), layer.height(), layer.bandCount(), crs))
        else:
            self.set_status("{}: vector layer, {}. Only opacity applies.".format(layer.name(), crs))

    # ── Computing and applying ──────────────────────────────────────────────

    def _band(self):
        return self.combo_band.currentData() or 1

    def _extent_for_stats(self, layer):
        """Rectangle to measure statistics over; an empty one means the whole raster."""
        from qgis.core import QgsRectangle
        if self.combo_extent.currentData() != "canvas" or self.iface is None:
            return QgsRectangle()
        try:
            canvas = self.iface.mapCanvas()
            rect = canvas.extent()
            ctx = QgsProject.instance().transformContext()
            if canvas.mapSettings().destinationCrs() != layer.crs():
                from qgis.core import QgsCoordinateTransform
                tr = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(),
                                            layer.crs(), ctx)
                rect = tr.transformBoundingBox(rect)
            return rect
        except Exception:
            from qgis.core import QgsRectangle
            return QgsRectangle()

    def _compute_range(self, method=None):
        layer = self._layer()
        method = method or self.combo_stretch.currentData()
        if method=="minmax" and self.combo_extent.currentData()=="whole":
            st = stats_for(layer,self._band(),exact=self.combo_accuracy.currentData()=="exact")
            stats = dict(min=st.minimumValue,max=st.maximumValue,mean=st.mean,std=st.stdDev)
            return dict(min=stats["min"],max=stats["max"],source="sampled band" if st.approximate else "full band",
                        stats=stats,estimated=bool(st.approximate))
        return de.band_range(
            layer, self._band(), method,
            extent=self._extent_for_stats(layer),
            accuracy=self.combo_accuracy.currentData(),
            percent_low=self.spin_low.value(), percent_high=self.spin_high.value(),
            std_dev=self.spin_std.value(),
            custom=(self.spin_min.value(), self.spin_max.value()),
        )

    def apply(self):
        layer = self._layer()
        if layer is None:
            return
        if isinstance(layer, QgsVectorLayer):
            layer.setOpacity(self.sl_opacity.value() / 100.0)
            layer.triggerRepaint()
            return
        if not isinstance(layer, QgsRasterLayer):
            return
        try:
            result = self._apply_to(layer)
        except Exception as exc:
            self.set_status("Could not apply: {}".format(exc))
            return
        if result:
            self.set_status(de.describe(result))

    def _apply_to(self, layer):
        """Applies the current settings to one layer; returns its range."""
        renderer = layer.renderer()
        method = self.combo_stretch.currentData()
        result = None

        if method != "none":
            result = self._compute_range()
            lo, hi = result["min"], result["max"]
            if self.chk_invert.isChecked():
                lo, hi = hi, lo
            enh = QgsContrastEnhancement(layer.dataProvider().dataType(self._band()))
            enh.setContrastEnhancementAlgorithm(
                QgsContrastEnhancement.StretchToMinimumMaximum, True)
            enh.setMinimumValue(lo)
            enh.setMaximumValue(hi)
            if not hasattr(renderer, "setContrastEnhancement") and hasattr(renderer, "band") and renderer.band() == self._band():
                fit_legend(layer, (result["min"], result["max"]), self.chk_invert.isChecked())
            if hasattr(renderer, "setContrastEnhancement"):
                if isinstance(renderer, QgsSingleBandGrayRenderer):
                    renderer.setGrayBand(self._band())
                renderer.setContrastEnhancement(enh)
        elif hasattr(renderer, "setContrastEnhancement"):
            none_enh = QgsContrastEnhancement(layer.dataProvider().dataType(self._band()))
            none_enh.setContrastEnhancementAlgorithm(QgsContrastEnhancement.NoEnhancement, True)
            renderer.setContrastEnhancement(none_enh)

        bf = layer.brightnessFilter()
        bf.setBrightness(int(self.sl_brightness.raw()))
        bf.setContrast(int(self.sl_contrast.raw()))
        bf.setGamma(float(self.sl_gamma.value()))

        hs = layer.hueSaturationFilter()
        hs.setSaturation(int(self.sl_saturation.raw()))
        hs.setGrayscaleMode(self.combo_gray.currentData())

        renderer.setOpacity(self.sl_opacity.value() / 100.0)

        # Transparency by value is rebuilt from scratch each time, so unticking
        # the box genuinely removes the rule rather than leaving a stale one.
        tr = QgsRasterTransparency()
        if self.chk_hide.isChecked():
            px = QgsRasterTransparency.TransparentSingleValuePixel()
            px.min = px.max = float(self.spin_hide.value())
            px.percentTransparent = 100.0
            tr.setTransparentSingleValuePixelList([px])
        renderer.setRasterTransparency(tr)

        try:
            layer.dataProvider().setUseSourceNoDataValue(self._band(), self.chk_nodata.isChecked())
        except Exception:
            pass

        layer.triggerRepaint()
        return result

    def _apply_to_all(self):
        """Gives every loaded raster the same display settings."""
        rasters = [l for l in QgsProject.instance().mapLayers().values()
                   if isinstance(l, QgsRasterLayer) and l.isValid()]
        if not rasters:
            return self.warn("No raster layers are loaded.")
        current = self._layer()
        done, failed = 0, []

        # A shared range only means anything if it is one range, so the current
        # layer's computed range is reused rather than recomputed per image.
        fixed = None
        if isinstance(current, QgsRasterLayer) and self.combo_stretch.currentData() != "none":
            try:
                fixed = self._compute_range()
            except Exception:
                fixed = None

        prev_method = self.combo_stretch.currentData()
        prev_min, prev_max = self.spin_min.value(), self.spin_max.value()
        try:
            if fixed is not None:
                self._loading = True
                self.spin_min.setValue(fixed["min"])
                self.spin_max.setValue(fixed["max"])
                self.combo_stretch.setCurrentIndex(self.combo_stretch.findData("custom"))
                self._loading = False
            for lyr in rasters:
                try:
                    self._apply_to(lyr)
                    done += 1
                except Exception as exc:
                    failed.append("{}: {}".format(lyr.name(), exc))
        finally:
            self._loading = True
            self.combo_stretch.setCurrentIndex(self.combo_stretch.findData(prev_method))
            if fixed is None:
                self.spin_min.setValue(prev_min)
                self.spin_max.setValue(prev_max)
            self._sync_visibility()
            self._loading = False

        msg = "Applied to {} raster(s)".format(done)
        if fixed is not None:
            msg += " with one shared range {:.4g} to {:.4g}, so they are directly comparable".format(
                fixed["min"], fixed["max"])
        if failed:
            msg += ". Skipped: {}".format("; ".join(failed[:3]))
        self.set_status(msg + ".")

    def _reset(self):
        """Returns the layer to a plain, unenhanced display."""
        self._loading = True
        try:
            self.sl_brightness.reset()
            self.sl_contrast.reset()
            self.sl_gamma.reset()
            self.sl_saturation.reset()
            self.sl_opacity.reset()
            self.combo_gray.setCurrentIndex(0)
            self.chk_invert.setChecked(False)
            self.chk_hide.setChecked(False)
            self.chk_nodata.setChecked(True)
            self.spin_low.setValue(de.DEFAULT_PERCENT_LOW)
            self.spin_high.setValue(de.DEFAULT_PERCENT_HIGH)
            self.spin_std.setValue(de.DEFAULT_STDDEV)
            self.combo_stretch.setCurrentIndex(self.combo_stretch.findData("minmax"))
            self._sync_visibility()
        finally:
            self._loading = False
        self.apply()

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        self.combo_layer.setEnabled(enabled)
        self.btn_apply_all.setEnabled(enabled and self._is_raster())
        self.btn_reset.setEnabled(enabled)
