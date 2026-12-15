"""
TIPS Geographic Reprojection Widget
===================================

Converts raster layers to geographic decimal degrees (EPSG:4326) and replaces
the source files in place, so no duplicate copies accumulate on disk.

Because the reprojection overwrites the file a layer is reading from, each
target layer is removed from the project before its file is rewritten and then
re-added afterwards. On Windows a GDAL dataset holds an exclusive lock on an
open raster, so skipping that step would make the replacement fail outright --
this is not cosmetic bookkeeping, it is what makes in-place conversion possible
at all. Layer name, renderer and opacity are captured beforehand and restored,
so the map looks unchanged apart from the new projection.
"""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
)
from qgis.core import QgsProject, QgsRasterLayer

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from .icons import get_icon
    from . import theme
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from gui.icons import get_icon
    from gui import theme


class ReprojectWidget(CollapsibleCard):
    """Card UI for converting rasters to decimal-degree projection in place."""

    run_requested = pyqtSignal(dict)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Convert to Decimal Degrees",
            parent=parent,
            initially_expanded=False,
        )
        self.iface = iface

        layout = self.contentLayout()
        layout.setSpacing(6)

        hint = QLabel(
            "Reprojects rasters to EPSG:4326 (decimal degrees) and overwrites "
            "each source file. No new output files are created.",
            self,
        )
        hint.setStyleSheet(theme.hint_style())
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # ── Layer selection ─────────────────────────────────────────────────
        lbl = QLabel("Raster layers to convert:", self)
        lbl.setStyleSheet(theme.field_label_style())
        layout.addWidget(lbl)

        self.list_layers = QListWidget(self)
        self.list_layers.setSelectionMode(QListWidget.NoSelection)
        self.list_layers.setMaximumHeight(130)
        layout.addWidget(self.list_layers)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(4)

        self.btn_select_all = QPushButton("Select All", self)
        self.btn_select_all.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        sel_row.addWidget(self.btn_select_all)

        self.btn_select_none = QPushButton("Clear", self)
        self.btn_select_none.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_select_none.clicked.connect(lambda: self._set_all_checked(False))
        sel_row.addWidget(self.btn_select_none)

        self.btn_use_active = QPushButton(get_icon("target"), "Active Layer", self)
        self.btn_use_active.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_use_active.setToolTip("Check only the layer currently active in the Layers panel.")
        self.btn_use_active.clicked.connect(self._check_active_only)
        sel_row.addWidget(self.btn_use_active)

        self.btn_refresh = QPushButton(get_icon("refresh"), "", self)
        self.btn_refresh.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_refresh.setToolTip("Reload the list from the current project.")
        self.btn_refresh.setFixedWidth(30)
        self.btn_refresh.clicked.connect(self.refresh_layers)
        sel_row.addWidget(self.btn_refresh)

        sel_row.addStretch()
        layout.addLayout(sel_row)

        # ── Options ─────────────────────────────────────────────────────────
        opt_row = QHBoxLayout()
        opt_row.setSpacing(6)

        lbl_rs = QLabel("Resampling:", self)
        lbl_rs.setStyleSheet(theme.field_label_style())
        opt_row.addWidget(lbl_rs)

        self.combo_resampling = QComboBox(self)
        self.combo_resampling.addItem("Auto (by data type)", "auto")
        self.combo_resampling.addItem("Bilinear", "bilinear")
        self.combo_resampling.addItem("Cubic", "cubic")
        self.combo_resampling.addItem("Nearest", "nearest")
        self.combo_resampling.addItem("Lanczos", "lanczos")
        self.combo_resampling.setToolTip(
            "Auto uses bilinear for continuous data (temperature, radiance) and "
            "nearest for integer/categorical rasters, where interpolating class "
            "codes would invent categories that were never measured."
        )
        opt_row.addWidget(self.combo_resampling, 1)
        layout.addLayout(opt_row)

        self.chk_reload = QCheckBox("Reload converted layers into the project", self)
        self.chk_reload.setChecked(True)
        layout.addWidget(self.chk_reload)

        # ── Run ─────────────────────────────────────────────────────────────
        self.btn_run = QPushButton(get_icon("globe", color="#FFFFFF"), "Convert to Degrees", self)
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(self._on_run_clicked)
        layout.addWidget(self.btn_run)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.refresh_layers()
        QgsProject.instance().layersAdded.connect(lambda _: self.refresh_layers())
        QgsProject.instance().layersRemoved.connect(lambda _: self.refresh_layers())

    # ── Layer list ──────────────────────────────────────────────────────────

    def refresh_layers(self):
        checked = {
            self.list_layers.item(i).data(Qt.UserRole)
            for i in range(self.list_layers.count())
            if self.list_layers.item(i).checkState() == Qt.Checked
        }
        self.list_layers.clear()

        for layer in QgsProject.instance().mapLayers().values():
            if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
                continue
            crs = layer.crs()
            already = crs.isValid() and crs.authid() == "EPSG:4326"
            suffix = "  [already EPSG:4326]" if already else f"  [{crs.authid() or 'no CRS'}]"

            item = QListWidgetItem(f"{layer.name()}{suffix}")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setData(Qt.UserRole, layer.id())
            item.setCheckState(Qt.Checked if layer.id() in checked else Qt.Unchecked)
            if already:
                item.setForeground(theme_color(theme.TEXT_FAINT))
            self.list_layers.addItem(item)

        if self.list_layers.count() == 0:
            placeholder = QListWidgetItem("No raster layers loaded")
            placeholder.setFlags(Qt.NoItemFlags)
            self.list_layers.addItem(placeholder)

    def _set_all_checked(self, checked: bool):
        state = Qt.Checked if checked else Qt.Unchecked
        for i in range(self.list_layers.count()):
            item = self.list_layers.item(i)
            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(state)

    def _check_active_only(self):
        active = self.iface.activeLayer() if self.iface else None
        active_id = active.id() if active else None
        for i in range(self.list_layers.count()):
            item = self.list_layers.item(i)
            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(
                    Qt.Checked if item.data(Qt.UserRole) == active_id else Qt.Unchecked
                )

    def checked_layer_ids(self) -> list[str]:
        return [
            self.list_layers.item(i).data(Qt.UserRole)
            for i in range(self.list_layers.count())
            if (self.list_layers.item(i).flags() & Qt.ItemIsUserCheckable)
            and self.list_layers.item(i).checkState() == Qt.Checked
        ]

    # ── Run ─────────────────────────────────────────────────────────────────

    def _on_run_clicked(self):
        layer_ids = self.checked_layer_ids()
        if not layer_ids:
            QMessageBox.warning(
                self, "No Layers Selected",
                "Tick at least one raster layer to convert.",
            )
            return

        project = QgsProject.instance()
        targets = []
        for lid in layer_ids:
            layer = project.mapLayer(lid)
            if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
                continue
            src = layer.source().split("|")[0]
            if not os.path.isfile(src):
                continue
            targets.append({"layer_id": lid, "name": layer.name(), "path": src})

        if not targets:
            QMessageBox.warning(
                self, "No Convertible Files",
                "None of the selected layers is backed by a file on disk that "
                "can be rewritten in place.",
            )
            return

        confirm = QMessageBox.question(
            self,
            "Overwrite Source Files",
            f"{len(targets)} raster file(s) will be reprojected to EPSG:4326 and "
            f"overwritten in place. The original projected files will not be kept.\n\n"
            f"Continue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return

        self.lbl_status.setText(f"Converting {len(targets)} raster(s)...")
        self.run_requested.emit({
            "task_type": "reproject_degrees",
            "targets": targets,
            "target_epsg": 4326,
            "resampling": self.combo_resampling.currentData(),
            "reload_layers": self.chk_reload.isChecked(),
        })

    def set_status(self, text: str):
        self.lbl_status.setText(text)

    def set_enabled(self, enabled: bool):
        self.btn_run.setEnabled(enabled)
        self.list_layers.setEnabled(enabled)
        self.combo_resampling.setEnabled(enabled)
        self.btn_select_all.setEnabled(enabled)
        self.btn_select_none.setEnabled(enabled)
        self.btn_use_active.setEnabled(enabled)
        self.btn_refresh.setEnabled(enabled)


def theme_color(hex_str: str):
    """QBrush-compatible colour from a theme token (kept local to avoid an
    extra QtGui import at module scope in every widget)."""
    from qgis.PyQt.QtGui import QBrush, QColor
    return QBrush(QColor(hex_str))
