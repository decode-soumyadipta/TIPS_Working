"""
TIPS Time Series & Timelapse Widget
===================================
Dockwidget card to select a folder of time series images, optionally co-register
all images against a chosen base layer, and launch the interactive Timelapse Player.
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path
from typing import Optional, List

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QFileDialog, QCheckBox, QMessageBox, QProgressDialog, QApplication
)


from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
from qgis.core import QgsRasterLayer, QgsMapLayerProxyModel

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from .timelapse_dialog import TimelapseDialog
    from .icons import get_icon
    from ..core.timeseries_engine import extract_acquisition_date, discover_timeseries_rasters
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from gui.timelapse_dialog import TimelapseDialog
    from gui.icons import get_icon
    from core.timeseries_engine import extract_acquisition_date, discover_timeseries_rasters
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


class TimeSeriesWidget(CollapsibleCard):
    """Card UI for Time Series Timelapse initiation."""

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Time Series & Timelapse",
            parent=parent,
            initially_expanded=False
        )
        self.iface = iface
        self._timelapse_dialog: Optional[TimelapseDialog] = None

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── 1. Images Folder Selection ──
        lbl_folder = QLabel("Scenes folder (searched recursively):", self)
        lbl_folder.setStyleSheet("font-size: 11px; font-weight: normal; color: #FFFFFF;  background: transparent;")
        layout.addWidget(lbl_folder)

        folder_row = QHBoxLayout()
        folder_row.setSpacing(4)
        self.edit_folder = QLineEdit(self)
        self.edit_folder.setPlaceholderText(r"e.g. C:\SatVu\China\Hangzhou")
        btn_browse_folder = QPushButton("Browse…", self)
        btn_browse_folder.setStyleSheet(SECONDARY_BUTTON_STYLE)
        btn_browse_folder.clicked.connect(self._browse_folder)
        folder_row.addWidget(self.edit_folder, 1)
        folder_row.addWidget(btn_browse_folder)
        layout.addLayout(folder_row)

        # ── 2. Base Layer Selection (for optional co-registration) ──
        lbl_base = QLabel("Base layer (for optional co-registration):", self)
        lbl_base.setStyleSheet("font-size: 11px; font-weight: normal; color: #FFFFFF;  background: transparent;")
        layout.addWidget(lbl_base)

        self.combo_base_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_base_layer, "RasterLayer")
        layout.addWidget(self.combo_base_layer)

        # ── 3. Options Checkbox ──
        self.chk_coregister = QCheckBox("Co-register all scenes to the base layer first", self)
        self.chk_coregister.setChecked(False)
        self.chk_coregister.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(self.chk_coregister)

        # ── 4. Action Button ──
        layout.addSpacing(4)
        self.btn_launch = QPushButton(get_icon("play", "#FFFFFF"), "Open Timelapse Player", self)
        self.btn_launch.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_launch.clicked.connect(self._launch_timelapse)
        layout.addWidget(self.btn_launch)

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Time Series Folder", "")
        if folder:
            self.edit_folder.setText(os.path.normpath(folder))

    def _launch_timelapse(self):
        folder = self.edit_folder.text().strip()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "Invalid Folder", "Please select a valid folder containing raster images.")
            return

        # Scene discovery descends into sub-folders: vendor deliveries keep each
        # acquisition in its own folder beside its metadata sidecar, so a
        # top-level listing of a site folder would find nothing. Auxiliary
        # rasters (usable-data masks, previews, TIPS outputs) are excluded and
        # frames are ordered by exact acquisition instant from the metadata.
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            sorted_paths = discover_timeseries_rasters(folder)
            sorted_dates = [extract_acquisition_date(p) for p in sorted_paths]
        finally:
            QApplication.restoreOverrideCursor()

        if not sorted_paths:
            QMessageBox.warning(self, "No Images", "No acquisition rasters found in:\n{}".format(folder))
            return

        # Check if co-registration requested
        if self.chk_coregister.isChecked():
            base_layer = self.combo_base_layer.currentLayer()
            if not base_layer or not isinstance(base_layer, QgsRasterLayer) or not base_layer.isValid():
                QMessageBox.warning(self, "No Base Layer", "Please select an active base layer for co-registration.")
                return

            base_path = base_layer.source()
            reply = QMessageBox.question(
                self, "Co-register Before Timelapse?",
                f"Co-register all {len(sorted_paths)} images to {base_layer.name()} before opening the "
                "timelapse player? This may take several minutes depending on image count and size.",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes:
                sorted_paths, sorted_dates = self._coregister_all(sorted_paths, sorted_dates, base_path)
                if sorted_paths is None:
                    return

        # Open Timelapse Player Dialog
        self._timelapse_dialog = TimelapseDialog(
            image_paths=sorted_paths,
            dates=sorted_dates,
            iface=self.iface,
            parent=self.window(),
            search_roots=[folder],
        )
        self._timelapse_dialog.show()

    def _coregister_all(self, paths: List[str], dates: List[str], base_path: str):
        """Co-registers each image to base_path, returning (new_paths, new_dates), or
        (None, None) if the user cancels. Images that fail to co-register are kept
        as-is (with a warning) rather than dropped, so the timelapse can still open."""
        try:
            from ..core.coregistration_engine import run_thermal_eo_coregistration
        except (ImportError, ValueError):
            from core.coregistration_engine import run_thermal_eo_coregistration

        out_dir = PathManager.get_activity_dir("timeseries", subfolder_name="coregistered")

        progress = QProgressDialog("Co-registering images…", "Cancel", 0, len(paths), self.window())
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)

        new_paths: List[str] = []
        new_dates: List[str] = []
        failures: List[str] = []

        for i, (p, d) in enumerate(zip(paths, dates)):
            if progress.wasCanceled():
                return None, None
            progress.setLabelText(f"Co-registering {os.path.basename(p)} ({i + 1}/{len(paths)})…")
            progress.setValue(i)
            QApplication.processEvents()

            try:
                result = run_thermal_eo_coregistration(
                    thermal_path=p,
                    eo_base_path=base_path,
                    output_dir=out_dir,
                )
                corrected = result.get("corrected_path")
                if result.get("status") in ("CORRECTED", "LOW_CONFIDENCE") and corrected and os.path.isfile(corrected):
                    new_paths.append(corrected)
                    new_dates.append(d)
                    if result.get("status") == "LOW_CONFIDENCE":
                        failures.append(f"{os.path.basename(p)} (low confidence -- used anyway)")
                else:
                    failures.append(f"{os.path.basename(p)} ({result.get('reason', 'unknown failure')})")
                    new_paths.append(p)
                    new_dates.append(d)
            except Exception as e:
                failures.append(f"{os.path.basename(p)}: {e}")
                new_paths.append(p)
                new_dates.append(d)

        progress.setValue(len(paths))

        if failures:
            QMessageBox.warning(
                self, "Co-registration Issues",
                "Some images could not be reliably co-registered and were kept as their "
                "original (unregistered) raster:\n\n" + "\n".join(failures)
            )

        return new_paths, new_dates

    def set_enabled(self, enabled: bool):
        self.edit_folder.setEnabled(enabled)
        self.combo_base_layer.setEnabled(enabled)
        self.chk_coregister.setEnabled(enabled)
        self.btn_launch.setEnabled(enabled)
