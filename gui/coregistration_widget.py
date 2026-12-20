"""
TIPS Thermal-to-EO Co-registration Widget
=========================================
Formal, minimal panel for running the automated Thermal → EO co-registration pipeline.
Uses active layer selectors and centralized datewise output organization.
"""

import os
import sys
from pathlib import Path

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QComboBox, QTableWidget, QTableWidgetItem, QSizePolicy, QHeaderView, QMessageBox
)
from qgis.PyQt.QtGui import QColor, QFont
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
from qgis.core import QgsRasterLayer, QgsProject, QgsMapLayerProxyModel

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


class CoregistrationWidget(CollapsibleCard):
    """
    Minimal, formal panel for Thermal-to-EO Co-registration.
    """
    run_requested = pyqtSignal(dict)

    def __init__(self, iface, parent=None):
        super().__init__(
            title="Thermal to EO Co-registration",
            parent=parent,
            initially_expanded=False
        )
        self.iface = iface
        self._last_corrected_path = None

        layout = self.contentLayout()
        layout.setSpacing(6)

        # ── 1. EO Reference Layer ──────────────────────────────────────────
        lbl_eo = QLabel("EO Reference (Base Layer):", self)
        lbl_eo.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(lbl_eo)

        self.combo_eo_layer = LayerCombo(self, role="eo")
        set_layer_filters(self.combo_eo_layer, "RasterLayer")
        layout.addWidget(self.combo_eo_layer)

        # ── 2. Thermal Target Layer ─────────────────────────────────────────
        lbl_th = QLabel("Thermal Target (To Correct):", self)
        lbl_th.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        layout.addWidget(lbl_th)

        self.combo_th_layer = LayerCombo(self, role="thermal")
        set_layer_filters(self.combo_th_layer, "RasterLayer")
        layout.addWidget(self.combo_th_layer)

        # ── 3. Parameters ──────────────────────────────────────────────────
        p_grid = QGridLayout()
        p_grid.setContentsMargins(0, 4, 0, 0)
        p_grid.setHorizontalSpacing(8)
        p_grid.setVerticalSpacing(6)

        # Row 0: Resampling Interpolation
        lbl_resample = QLabel("Resampling:", self)
        lbl_resample.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_resample = QComboBox(self)
        self.combo_resample.addItem("Nearest Neighbour (Preserves Raw Values)", "nearest")
        self.combo_resample.addItem("Bilinear (Smooth Sub-pixel)", "bilinear")
        self.combo_resample.addItem("Cubic (High-Order)", "cubic")
        self.combo_resample.setCurrentIndex(0)
        self.combo_resample.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        p_grid.addWidget(lbl_resample, 0, 0)
        p_grid.addWidget(self.combo_resample, 0, 1)

        # Row 1: Transformation Model
        lbl_order = QLabel("Model:", self)
        lbl_order.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        self.combo_order = QComboBox(self)
        self.combo_order.addItem("1 — Similarity / Affine (Recommended)", 1)
        self.combo_order.addItem("2 — Quadratic Warping", 2)
        self.combo_order.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.combo_order.setToolTip(
            "Similarity corrects translation + rotation + isotropic scale globally without shear artifacts."
        )
        p_grid.addWidget(lbl_order, 1, 0)
        p_grid.addWidget(self.combo_order, 1, 1)

        p_grid.setColumnStretch(0, 0)
        p_grid.setColumnStretch(1, 1)
        from qgis.PyQt.QtWidgets import QWidget as Panel
        panel = Panel(self)
        panel.setLayout(p_grid)
        panel.hide()
        toggle = QPushButton("Advanced settings",self)
        toggle.setCheckable(True)
        toggle.toggled.connect(panel.setVisible)
        layout.addWidget(toggle)
        layout.addWidget(panel)

        # ── 4. Run Button ──────────────────────────────────────────────────
        self.btn_run = QPushButton("Run Co-registration", self)
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.setMinimumHeight(32)
        self.btn_run.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.btn_run.clicked.connect(self._on_run_clicked)
        layout.addWidget(self.btn_run)

        # ── 5. Results Table ───────────────────────────────────────────────
        self.results_table = QTableWidget(self)
        self.results_table.setColumnCount(2)
        self.results_table.setHorizontalHeaderLabels(["Metric", "Value"])
        self.results_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.results_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.results_table.setSelectionMode(QTableWidget.SingleSelection)
        self.results_table.setMinimumHeight(150)
        self.results_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.results_table.setStyleSheet("""
            QTableWidget {
                background: #17181C;
                alternate-background-color: #1A1B1F;
                font-size: 13px;
                color: #FFFFFF;
                gridline-color: #26272E;
                border: 1px solid #26272E;
                border-radius: 3px;
            }
            QTableWidget::item {
                color: #FFFFFF;
                padding: 3px 5px;
            }
            QHeaderView::section {
                background-color: #212228;
                color: #FFFFFF;
                font-weight: normal;
                font-size: 13px;
                padding: 3px 5px;
                border: none;
                border-bottom: 1px solid rgba(141, 116, 232, 0.25);
            }
            QTableWidget::item:alternate { background: rgba(241, 245, 249, 0.6); }
        """)
        self._reset_table()
        layout.addWidget(self.results_table)

        # ── 6. Load Result ─────────────────────────────────────────────────
        self.btn_load = QPushButton("Load Corrected Image in QGIS", self)
        self.btn_load.setStyleSheet("""
            QPushButton {
                background-color: #35C88A; color: #FFF;
                font-weight: normal; font-size: 13px;
                border: none; border-radius: 4px; padding: 6px 12px;
            }
            QPushButton:hover { background-color: #22A56F; }
            QPushButton:disabled {
                background-color: rgba(148,163,184,0.35);
                color: rgba(255,255,255,0.6);
            }
        """)
        self.btn_load.setEnabled(False)
        self.btn_load.clicked.connect(self._on_load_clicked)
        layout.addWidget(self.btn_load)

    def _reset_table(self):
        rows = [
            ("Status", "—"),
            ("Pre-correction RMSE (px)", "—"),
            ("Post-correction RMSE (px)", "—"),
            ("Improvement (%)", "—"),
            ("Tie Points Used", "—"),
            ("Corrected Output", "—"),
        ]
        self.results_table.setRowCount(len(rows))
        for i, (m, v) in enumerate(rows):
            mi = QTableWidgetItem(m)
            mi.setFont(QFont("Segoe UI", 10, QFont.Normal))
            vi = QTableWidgetItem(v)
            vi.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self.results_table.setItem(i, 0, mi)
            self.results_table.setItem(i, 1, vi)
        self.results_table.resizeRowsToContents()

    def _on_run_clicked(self):
        eo_layer = self.combo_eo_layer.currentLayer()
        if not eo_layer or not isinstance(eo_layer, QgsRasterLayer) or not eo_layer.isValid():
            QMessageBox.warning(self, "Input Error", "Please select a valid EO reference layer.")
            return
        eo = (eo_layer.source() or "").split("|")[0].strip()

        th_layer = self.combo_th_layer.currentLayer()
        if not th_layer or not isinstance(th_layer, QgsRasterLayer) or not th_layer.isValid():
            QMessageBox.warning(self, "Input Error", "Please select a valid Thermal target layer.")
            return
        th = (th_layer.source() or "").split("|")[0].strip()

        if not os.path.exists(eo) or not os.path.exists(th):
            QMessageBox.warning(self, "Input Error", "One or both selected layers do not reference existing files.")
            return

        eo_stem = PathManager.sanitize_filename(eo_layer.name() or Path(eo).stem)
        th_stem = PathManager.sanitize_filename(th_layer.name() or Path(th).stem)
        
        # Dedicated datewise output folder for this co-registration pair
        subfolder = f"COREG_{th_stem}_wrt_{eo_stem}"
        out_dir = PathManager.get_activity_dir("coregistration", subfolder_name=subfolder)

        self._reset_table()
        self.btn_load.setEnabled(False)
        self._last_corrected_path = None

        params = {
            "task_type": "coregistration",
            "thermal_path": th,
            "eo_base_path": eo,
            "output_dir": out_dir,
            "resample_method": self.combo_resample.currentData(),
            "order": self.combo_order.currentData(),
            "ref_band": 8,
        }
        self.run_requested.emit(params)

    def set_result(self, payload: dict):
        """Populates the results table with output from CoregistrationTask."""
        status = payload.get("status", "UNKNOWN")
        pre = payload.get("pre_rmse_px")
        post = payload.get("post_rmse_px")
        pts = payload.get("n_tie_points", 0)
        corrected = payload.get("corrected_path", "")

        pre_str = f"{pre:.3f} px" if pre is not None else "N/A"
        post_str = f"{post:.3f} px" if post is not None else "N/A"

        imp_str = "—"
        if pre is not None and post is not None and pre > 0:
            imp = max(0.0, (pre - post) / pre * 100.0)
            imp_str = f"{imp:.1f} %"

        corr_name = os.path.basename(corrected) if corrected else "—"

        status_colors = {
            "PASS": "#35C88A",
            "CORRECTED": "#35C88A",
            "SKIP_ALREADY_ALIGNED": "#B39DFF",
            "FAILED": "#F1615D",
            "LOW_CONFIDENCE": "#F2B33D",
            "WARN_FEW_MATCHES": "#F2B33D",
            "NO_OVERLAP": "#F1615D",
        }
        col = status_colors.get(status, "#FFFFFF")

        self.results_table.item(0, 1).setText(status)
        self.results_table.item(0, 1).setForeground(QColor(col))
        self.results_table.item(1, 1).setText(pre_str)
        self.results_table.item(2, 1).setText(post_str)
        if post is not None and post < 1.0:
            self.results_table.item(2, 1).setForeground(QColor("#35C88A"))
        self.results_table.item(3, 1).setText(imp_str)
        self.results_table.item(4, 1).setText(str(pts))
        self.results_table.item(5, 1).setText(corr_name)
        self.results_table.item(5, 1).setToolTip(corrected)
        self.results_table.resizeRowsToContents()

        if corrected and os.path.exists(corrected):
            self._last_corrected_path = corrected
            self.btn_load.setEnabled(True)

    def _on_load_clicked(self):
        if not self._last_corrected_path or not os.path.exists(self._last_corrected_path):
            QMessageBox.warning(self, "Load Error", "No corrected output file found.")
            return

        name = os.path.splitext(os.path.basename(self._last_corrected_path))[0]
        layer = QgsRasterLayer(self._last_corrected_path, name)
        if not layer.isValid():
            QMessageBox.critical(self, "Load Error", f"Failed to load layer from {self._last_corrected_path}")
            return

        QgsProject.instance().addMapLayer(layer)
        if self.iface:
            self.iface.setActiveLayer(layer)
            self.iface.zoomToActiveLayer()
            self.iface.messageBar().pushSuccess("TIPS", f"Loaded co-registered layer: {name}")

    def set_enabled(self, enabled: bool):
        self.btn_run.setEnabled(enabled)
        self.combo_eo_layer.setEnabled(enabled)
        self.combo_th_layer.setEnabled(enabled)
        self.combo_resample.setEnabled(enabled)
        self.combo_order.setEnabled(enabled)
