"""
TIPS Activity Mask Widget (Simplified & All-in-One)
Integrates interactive canvas ROI box drawing, 1D thermal profile curve transect
with synchronized map tracking, statistical anomaly extraction, and native vector editing.
"""

import os
import sys
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QComboBox,
    QSpinBox,
    QDoubleSpinBox,
    QLineEdit,
    QFileDialog,
    QMessageBox,
    QRadioButton,
    QButtonGroup,
    QCheckBox,
    QFrame
)
from qgis.gui import QgsMapLayerComboBox
from qgis.core import (
    QgsMapLayerProxyModel,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsCoordinateTransform,
    QgsProject,
    QgsRectangle
)

try:
    from .tool_base import ToolPage, RasterCombo
    from .thermal_profile_tool import ThermalProfileMapTool, ThermalProfileDialog
    from .activity_roi_tool import ActivityRoiMapTool
    from .mask_editor import MaskEditorPanel
    from . import theme
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo
    from gui.thermal_profile_tool import ThermalProfileMapTool, ThermalProfileDialog
    from gui.activity_roi_tool import ActivityRoiMapTool
    from gui.mask_editor import MaskEditorPanel
    from gui import theme
    from core.path_manager import PathManager


class ActivityMaskWidget(ToolPage):
    """Extracts thermally active regions against their own local background.

    Laid out with the same label/field rows every other tool page uses, so the
    controls read in one column and nothing competes for attention.
    """

    TITLE = "Activity Mask"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.active_roi_bbox = None  # [min_x, min_y, max_x, max_y] in Layer CRS
        self.profile_tool = None
        self.roi_tool = None

        self.combo_layer = self.add_row("Thermal raster", RasterCombo(self))

        # ── Search area ─────────────────────────────────────────────────────
        self.btn_draw_roi = self.secondary_button("Draw box", self._on_draw_roi_clicked, "target")
        self.btn_draw_roi.setToolTip(
            "Drag a box on the map to search only inside it. Leave unset to search the whole scene.")
        self.btn_clear_roi = self.secondary_button("Whole scene", self._clear_roi, "trash")
        self.btn_clear_roi.setToolTip("Clears the box and searches the entire image.")
        self.btn_clear_roi.setEnabled(False)
        area_row = QWidget(self)
        al = QHBoxLayout(area_row)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(4)
        al.addWidget(self.btn_draw_roi, 1)
        al.addWidget(self.btn_clear_roi, 1)
        self.add_row("Search area", area_row)

        self.chk_show_roi = QCheckBox("Show the box on the map", self)
        # Unchecked and disabled until a box exists, so it never reads as an
        # active setting while it has nothing to act on.
        self.chk_show_roi.setChecked(False)
        self.chk_show_roi.toggled.connect(self._on_toggle_roi_visibility)
        self.chk_show_roi.setEnabled(False)
        self.add_widget(self.chk_show_roi)

        self.lbl_roi_status = QLabel("Searching the whole scene.", self)
        self.lbl_roi_status.setWordWrap(True)
        self.lbl_roi_status.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_roi_status)

        # ── Threshold ───────────────────────────────────────────────────────
        self.spin_k = QDoubleSpinBox(self)
        self.spin_k.setRange(0.5, 15.0)
        self.spin_k.setSingleStep(0.1)
        self.spin_k.setDecimals(2)
        self.spin_k.setValue(2.8)
        self.spin_k.setToolTip(
            "A pixel is kept when it exceeds its local background by this many standard "
            "deviations. Lower finds more and risks false alarms; higher finds only the "
            "strongest sources.")
        self.add_row("Std dev multiplier (k)", self.spin_k)

        self.combo_window = QComboBox(self)
        self.combo_window.addItem("31 px - fine, small sources", 31)
        self.combo_window.addItem("51 px - standard", 51)
        self.combo_window.addItem("71 px - large structures", 71)
        self.combo_window.addItem("101 px - extended facilities", 101)
        self.combo_window.setCurrentIndex(1)
        self.combo_window.setToolTip(
            "Size of the neighbourhood that defines 'background'. It should be comfortably "
            "larger than the features you are looking for.")
        self.advanced_row("Local window", self.combo_window)

        self.spin_min_delta = QDoubleSpinBox(self)
        self.spin_min_delta.setRange(0.0, 200.0)
        self.spin_min_delta.setSingleStep(0.5)
        self.spin_min_delta.setDecimals(2)
        self.spin_min_delta.setValue(3.0)
        self.spin_min_delta.setToolTip(
            "A region must also be at least this much warmer than its background, in the "
            "raster's own units. This is what suppresses false alarms over flat, uniform "
            "ground, where the local spread is tiny. Set 0 to disable.")
        self.advanced_row("Minimum rise", self.spin_min_delta)

        self.spin_min_area = QSpinBox(self)
        self.spin_min_area.setRange(1, 500)
        self.spin_min_area.setValue(4)
        self.spin_min_area.setSuffix(" px")
        self.spin_min_area.setToolTip("Discards regions smaller than this as isolated noise.")
        self.advanced_row("Minimum region", self.spin_min_area)

        # ── Inspection ──────────────────────────────────────────────────────
        self.btn_draw_profile = self.secondary_button(
            "Thermal profile along a line", self._on_draw_profile_clicked, "chart")
        self.btn_draw_profile.setToolTip(
            "Drag a line on the map to read its temperature profile, and set the multiplier "
            "from the curve.")
        self.add_widget(self.btn_draw_profile)

        self.add_run_button("Extract activity mask", self._on_run_clicked)
        self.set_status("Produces a mask raster and a matching mask vector.")

        # Synchronised raster/vector mask editor
        self.editor = MaskEditorPanel(iface, self)
        self.contentLayout().addWidget(self.editor)

    def get_active_raster_layer(self):
        layer = self.combo_layer.currentLayer()
        if layer and isinstance(layer, QgsRasterLayer) and layer.isValid():
            return layer
        active_layer = self.iface.activeLayer()
        if active_layer and isinstance(active_layer, QgsRasterLayer) and active_layer.isValid():
            return active_layer
        return None

    def get_input_file_path(self):
        layer = self.get_active_raster_layer()
        return layer.source() if layer else None

    # ── Interactive Canvas ROI Bounding Box Selection ───────────────────────

    def _on_draw_roi_clicked(self):
        layer = self.get_active_raster_layer()
        if not layer or not layer.isValid():
            self.warn("Select a thermal raster first.")
            return

        canvas = self.iface.mapCanvas()
        self.roi_tool = ActivityRoiMapTool(canvas, self.get_active_raster_layer)
        self.roi_tool.roi_selected.connect(self._on_roi_selected)
        self.roi_tool.error_occurred.connect(
            lambda msg: self.iface.messageBar().pushWarning("TIPS ROI", msg)
        )
        canvas.setMapTool(self.roi_tool)

        self.iface.messageBar().pushInfo("TIPS ROI Selection", "Drag a box on the map canvas.")

    def _on_roi_selected(self, bbox, rect_canvas, area_sqm):
        self.active_roi_bbox = bbox
        self.btn_clear_roi.setEnabled(True)
        self.chk_show_roi.setEnabled(True)
        self.chk_show_roi.setChecked(True)

        w_m = abs(bbox[2] - bbox[0])
        h_m = abs(bbox[3] - bbox[1])

        if w_m > 10.0:
            dim_str = f"{w_m:.0f}m × {h_m:.0f}m"
        else:
            dim_str = f"{w_m:.4f}° × {h_m:.4f}°"

        self.lbl_roi_status.setText("Searching a {} box.".format(dim_str))

        # Hand the canvas back to normal navigation immediately. Leaving the ROI
        # map tool active makes the canvas appear frozen (no pan/zoom) because the
        # tool swallows every mouse event.
        self._restore_pan_tool()

        self.iface.messageBar().pushSuccess(
            "TIPS ROI",
            f"ROI Box Selected ({dim_str}). Extraction will execute strictly inside this area."
        )

    def _restore_pan_tool(self):
        """Returns the canvas to the standard Pan tool.

        QgsMapCanvas.unsetMapTool() only clears the tool if it is the *current*
        one and leaves the canvas with no tool at all, which reads to the user as
        a frozen canvas. Explicitly re-activating Pan always restores navigation.
        """
        canvas = self.iface.mapCanvas()
        if self.roi_tool is not None and canvas.mapTool() is self.roi_tool:
            canvas.unsetMapTool(self.roi_tool)
        if self.profile_tool is not None and canvas.mapTool() is self.profile_tool:
            canvas.unsetMapTool(self.profile_tool)
        try:
            self.iface.actionPan().trigger()
        except Exception:
            pass

    def _on_toggle_roi_visibility(self, checked):
        if self.roi_tool:
            self.roi_tool.set_roi_visible(checked)

    def _clear_roi(self):
        self.active_roi_bbox = None
        if self.roi_tool:
            self.roi_tool.clear_rubberband()
        self.btn_clear_roi.setEnabled(False)
        self.chk_show_roi.setEnabled(False)
        self.lbl_roi_status.setText("Searching the whole scene.")
        self._restore_pan_tool()

    # ── Interactive Line Profile Tool ───────────────────────────────────────

    def _on_draw_profile_clicked(self):
        layer = self.get_active_raster_layer()
        if not layer or not layer.isValid():
            self.warn("Select a thermal raster first.")
            return

        canvas = self.iface.mapCanvas()
        self.profile_tool = ThermalProfileMapTool(canvas, self.get_active_raster_layer)
        self.profile_tool.profile_extracted.connect(self._on_profile_extracted)
        self.profile_tool.error_occurred.connect(
            lambda msg: self.iface.messageBar().pushWarning("TIPS Profile", msg)
        )
        canvas.setMapTool(self.profile_tool)

        self.iface.messageBar().pushInfo(
            "TIPS Profile Transect",
            "Click & drag across a thermal structure/chimney to inspect its temperature profile curve."
        )

    def _on_profile_extracted(self, distances, temperatures, mu, sigma, unit, map_points):
        self._restore_pan_tool()
        dialog = ThermalProfileDialog(
            distances=distances,
            temperatures=temperatures,
            mu=mu,
            sigma=sigma,
            unit=unit,
            canvas=self.iface.mapCanvas(),
            map_points=map_points,
            parent=self.iface.mainWindow()
        )
        dialog.threshold_applied.connect(self._on_threshold_applied_from_curve)
        dialog.exec_()

    def _on_threshold_applied_from_curve(self, k_sigma, abs_temp):
        self.spin_k.setValue(k_sigma)
        self.iface.messageBar().pushSuccess(
            "TIPS",
            f"Applied threshold multiplier k = {k_sigma:.2f} (Cutoff: {abs_temp:.2f}) from profile curve!"
        )

    # ── Run Action ──────────────────────────────────────────────────────────

    def _on_run_clicked(self):
        layer = self.get_active_raster_layer()
        if not layer or not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            self.warn("Select a thermal raster first.")
            return

        input_path = layer.source()
        stem = PathManager.sanitize_filename(layer.name() or os.path.splitext(os.path.basename(input_path))[0])
        name = PathManager.stem("Activity", stem, "k" + PathManager.num(self.spin_k.value(), 1),
                                "w{}".format(self.combo_window.currentData()),
                                "box" if self.active_roi_bbox else "")
        subfolder = name

        raster_out = PathManager.resolve_output_path(
            "activity_mask", name, ext=".tif", subfolder_name=subfolder
        )
        # The vector shares the raster's stem so the pair is unambiguous on disk.
        shp_out = os.path.splitext(raster_out)[0] + ".shp"

        self.run_requested.emit({
            "task_type": "activity_mask",
            "input_path": input_path,
            "layer_name": layer.name(),
            "output_raster_path": raster_out,
            "output_vector_path": shp_out,
            "k_sigma": self.spin_k.value(),
            "window_size": self.combo_window.currentData(),
            "min_delta_t": self.spin_min_delta.value(),
            "min_area_pixels": self.spin_min_area.value(),
            "roi_bbox": self.active_roi_bbox,
        })

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        self.btn_draw_roi.setEnabled(enabled)
        self.btn_draw_profile.setEnabled(enabled)
        # These two stay meaningful only while a box exists.
        self.btn_clear_roi.setEnabled(enabled and (self.active_roi_bbox is not None))
        self.chk_show_roi.setEnabled(enabled and (self.active_roi_bbox is not None))
        self.editor.set_enabled(enabled)
