"""
TIPS Master Dock Widget
=======================

Assembles every TIPS tool into one dark, scrollable console panel, grouped into
colour-tinted workflow sections, and runs all long operations as background
QGIS tasks so the interface never freezes.

Panel order
-----------
    Quick Tools            Convert to Decimal Degrees
                           Raster Info & Statistics
                           Temperature Unit Conversion
    Visualization
    Calibration & Alignment
    Analysis
    Utilities

Every task result that produces a file is loaded into the Layers panel
automatically, and every file is written under the configured output folder,
so nothing an analyst generates is left only in memory.
"""
from __future__ import annotations
try:
    from .ranges import stats_for, fit_legend
except ImportError:
    from gui.ranges import stats_for, fit_legend


import math
import os
import sys

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, QSize
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QScrollArea, QStackedWidget, QTabWidget, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)
from qgis.gui import QgsDockWidget
from qgis.core import (
    QgsApplication,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
)

try:
    from .header_widget import HeaderWidget
    from .output_directory_widget import OutputDirectoryWidget
    from .reproject_widget import ReprojectWidget
    from .raster_statistics_widget import RasterStatisticsWidget
    from .kelvin_widget import KelvinConverterWidget
    from .coregistration_widget import CoregistrationWidget
    from .sr_widget import SuperResolutionWidget
    from .fusion_widget import FusionWidget
    from .anomaly_widget import ThermalAnomalyWidget
    from .activity_mask_widget import ActivityMaskWidget
    from .histogram_widget import HistogramWidget
    from .classification_widget import ClassificationWidget
    from .timeseries_widget import TimeSeriesWidget
    from .swipe_widget import SwipeWidget
    from .geolink_widget import GeolinkWidget
    from .color_ramp_widget import ColorRampWidget
    from .log_widget import LogWidget
    from .raster_calculator_widget import RasterCalculatorWidget as _Calc
    from .processing_tools import AggregateWidget, ExtractByMaskWidget, RasterToPointWidget
    from .sampling_tools import DrawFeaturesWidget, ExtractValuesWidget, PixelPickerWidget as _Picker
    from .reclassify_widget import ReclassifyWidget
    from .surface_tools import ThermalSurfaceWidget
    from .advanced_tools import HotspotWidget, TrendWidget, ChangeDetectionWidget, GradientWidget
    from .zonal_tools import ZonalStatsWidget, DiurnalContrastWidget
    from .vector_tools import VectorizeRasterWidget, VectorManagerWidget
    from .display_tools import LayerDisplayWidget
    from .reporting_widget import ReportingWidget
    from .inventory_widget import InventoryPanel, InsertDataDialog
    from ..core.inventory import Inventory
    from .layer_loader import LayerLoader
    from .icons import get_icon
    from . import theme
    from ..core.background_tasks import FunctionTask, SuperResolutionTask, TaskSignaler
    from ..core.coregistration_task import CoregistrationTask
    from ..core.fusion_task import EOThermalFusionTask
    from ..core.device_utils import get_active_device
    from ..core.path_manager import PathManager
    from ..core import task_jobs
    from ..core import perf
    from ..core import compat
except (ImportError, ValueError):
    from gui.header_widget import HeaderWidget
    from gui.output_directory_widget import OutputDirectoryWidget
    from gui.reproject_widget import ReprojectWidget
    from gui.raster_statistics_widget import RasterStatisticsWidget
    from gui.kelvin_widget import KelvinConverterWidget
    from gui.coregistration_widget import CoregistrationWidget
    from gui.sr_widget import SuperResolutionWidget
    from gui.fusion_widget import FusionWidget
    from gui.anomaly_widget import ThermalAnomalyWidget
    from gui.activity_mask_widget import ActivityMaskWidget
    from gui.histogram_widget import HistogramWidget
    from gui.classification_widget import ClassificationWidget
    from gui.timeseries_widget import TimeSeriesWidget
    from gui.swipe_widget import SwipeWidget
    from gui.geolink_widget import GeolinkWidget
    from gui.color_ramp_widget import ColorRampWidget
    from gui.log_widget import LogWidget
    from gui.raster_calculator_widget import RasterCalculatorWidget as _Calc
    from gui.processing_tools import AggregateWidget, ExtractByMaskWidget, RasterToPointWidget
    from gui.sampling_tools import DrawFeaturesWidget, ExtractValuesWidget, PixelPickerWidget as _Picker
    from gui.reclassify_widget import ReclassifyWidget
    from gui.surface_tools import ThermalSurfaceWidget
    from gui.advanced_tools import HotspotWidget, TrendWidget, ChangeDetectionWidget, GradientWidget
    from gui.zonal_tools import ZonalStatsWidget, DiurnalContrastWidget
    from gui.vector_tools import VectorizeRasterWidget, VectorManagerWidget
    from gui.display_tools import LayerDisplayWidget
    from gui.reporting_widget import ReportingWidget
    from gui.inventory_widget import InventoryPanel, InsertDataDialog
    from core.inventory import Inventory
    from gui.layer_loader import LayerLoader
    from gui.icons import get_icon
    from gui import theme
    from core.background_tasks import FunctionTask, SuperResolutionTask, TaskSignaler
    from core.coregistration_task import CoregistrationTask
    from core.fusion_task import EOThermalFusionTask
    from core.device_utils import get_active_device
    from core.path_manager import PathManager
    from core import task_jobs
    from core import perf
    from core import compat


# Human-readable task names for the activity log.
_TASK_LABELS = {
    "temperature_conversion": "Temperature Conversion",
    "reproject_degrees": "Reprojection to Decimal Degrees",
    "histogram": "Pixel Frequency Distribution",
    "classification_analyse": "Classification Analysis",
    "classification_apply": "Classified Raster",
    "anomaly_detection": "Thermal Anomaly Detection",
    "activity_mask": "Activity Mask Extraction",
    "super_resolution": "Super-Resolution",
    "coregistration": "Co-registration",
    "eo_thermal_fusion": "EO-Thermal Fusion",
}


def _pick(params, keys):
    """Subset of ``params`` restricted to ``keys`` that are present."""
    return {k: params[k] for k in keys if k in params}


# Navigator catalogue: (group, [(title, attribute, factory key), ...]).
CATALOG = [
    ("Quick Tools", [
        ("Draw Thermal Profile", "profile_widget"),
        ("Convert to Decimal Degrees", "reproject_widget"),
        ("Raster Info & Statistics", "statistics_widget"),
        ("Temperature Conversion", "kelvin_widget"),
    ]),
    ("Visualization", [
        ("Adaptive Contrast", "contrast_widget"),
        ("Swipe", "swipe_widget"),
        ("Geo-Linking", "geolink_widget"),
        ("Colour Ramp", "color_ramp_widget"),
        ("Display & Enhancement", "layer_display_widget"),
    ]),
    ("Calibration & Alignment", [
        ("AOI Emissivity Correction", "aoi_widget"),
        ("Noise Reduction", "noise_widget"),
        ("Co-registration", "coreg_widget"),
        ("Super-Resolution", "sr_widget"),
        ("EO-Thermal Fusion", "fusion_widget"),
    ]),
    ("Raster Processing", [
        ("Raster Calculator", "calculator_widget"),
        ("Aggregate", "aggregate_widget"),
        ("Extract by Mask", "extract_mask_widget"),
        ("Raster to Point", "raster_to_point_widget"),
        ("Extract Values to Points", "extract_values_widget"),
    ]),
    ("Classification", [
        ("Classify", "classification_widget"),
        ("Reclassify", "reclassify_widget"),
        ("Pixel Frequency", "histogram_widget"),
    ]),
    ("Detection", [
        ("Thermal Anomaly Detection", "anomaly_widget"),
        ("Activity Mask", "activity_mask_widget"),
    ]),
    ("Advanced Analysis", [
        ("Hot Spot Analysis (Gi*)", "hotspot_widget"),
        ("Thermal Gradient", "gradient_widget"),
        ("Zonal Statistics", "zonal_widget"),
    ]),
    ("Reporting", [
        ("Export Map Report", "reporting_widget"),
    ]),
    ("Vector & Masks", [
        ("Vectorize Raster", "vectorize_widget"),
        ("Vector Import & Export", "vector_manager_widget"),
    ]),
    ("Drawing & Sampling", [
        ("Draw Features", "draw_widget"),
        ("Pick Pixel Values", "pixel_picker_widget"),
    ]),
    ("Other Utilities", [
        ("Time Series Viewer", "timeseries_widget"),
        ("Temporal Trend", "trend_widget"),
        ("Change Detection", "change_widget"),
        ("Diurnal Contrast", "diurnal_widget"),
        ("Thermal Surface 3D", "surface_widget"),
        ("Load Open-Source Thermal Data", "open_widget"),
    ]),
]

# Icon shown beside each tool in the navigator (see gui/icons.py).
TOOL_ICONS = {
    "profile_widget": "profile", "reproject_widget": "globe", "statistics_widget": "chart",
    "kelvin_widget": "thermometer", "contrast_widget": "contrast", "swipe_widget": "swipe",
    "geolink_widget": "link", "color_ramp_widget": "ramp", "layer_display_widget": "sliders",
    "aoi_widget": "aoi", "noise_widget": "noise", "coreg_widget": "align", "sr_widget": "expand",
    "fusion_widget": "merge", "calculator_widget": "calc", "aggregate_widget": "grid",
    "extract_mask_widget": "crop", "raster_to_point_widget": "dots", "extract_values_widget": "pin",
    "classification_widget": "classes", "reclassify_widget": "swap", "histogram_widget": "chart",
    "anomaly_widget": "alert", "activity_mask_widget": "mask", "hotspot_widget": "hotspot",
    "gradient_widget": "slope", "zonal_widget": "zones", "reporting_widget": "document",
    "vectorize_widget": "vectorize", "vector_manager_widget": "vector-io", "draw_widget": "edit",
    "pixel_picker_widget": "crosshair", "timeseries_widget": "timelapse",
    "trend_widget": "trend", "change_widget": "delta",
    "diurnal_widget": "daynight", "surface_widget": "cube3d", "open_widget": "database",
}

# Bright RGB-style colour per tool, so each entry is recognisable at a glance.
_RED, _ORANGE, _YELLOW, _GREEN, _CYAN, _BLUE, _VIOLET, _PINK = (
    "#FF5A5F", "#FF9F1C", "#FFD93D", "#34D399", "#2EE6D6", "#4C9BFF", "#B388FF", "#FF5CC8")
TOOL_COLORS = {
    "profile_widget": _CYAN, "reproject_widget": _BLUE, "statistics_widget": _GREEN, "kelvin_widget": _RED,
    "contrast_widget": _YELLOW, "swipe_widget": _CYAN, "geolink_widget": _BLUE, "color_ramp_widget": _PINK,
    "layer_display_widget": _ORANGE, "aoi_widget": _GREEN, "noise_widget": _CYAN, "coreg_widget": _BLUE,
    "sr_widget": _VIOLET, "fusion_widget": _PINK, "calculator_widget": _YELLOW, "aggregate_widget": _ORANGE,
    "extract_mask_widget": _RED, "raster_to_point_widget": _GREEN, "extract_values_widget": _PINK,
    "classification_widget": _VIOLET, "reclassify_widget": _BLUE, "histogram_widget": _CYAN,
    "anomaly_widget": _ORANGE, "activity_mask_widget": _RED, "hotspot_widget": _RED, "gradient_widget": _YELLOW,
    "zonal_widget": _GREEN, "reporting_widget": _BLUE, "vectorize_widget": _CYAN, "vector_manager_widget": _ORANGE,
    "draw_widget": _PINK, "pixel_picker_widget": _GREEN, "timeseries_widget": _BLUE,
    "trend_widget": _GREEN, "change_widget": _ORANGE, "diurnal_widget": _YELLOW, "surface_widget": _CYAN,
    "open_widget": _PINK,
}


def _tool_icon(attr):
    try:
        from .tool_icons import tool_icon
    except ImportError:
        from gui.tool_icons import tool_icon
    return tool_icon(attr, size=17, pad_right=9)


TOOL_ROW_H = 28          # every tool row
SECTION_PAD_TOP = 6      # space above a section banner
SECTION_PAD_BOTTOM = 4   # space between a banner and its first tool
SECTION_ROW_H = 26 + SECTION_PAD_TOP + SECTION_PAD_BOTTOM


class SectionBannerWidget(QFrame):
    """Collapsible purple rectangular banner for navigation section titles."""

    def __init__(self, title: str, gitem: QTreeWidgetItem, parent=None):
        super().__init__(parent)
        self.gitem = gitem
        self.setObjectName("SectionBanner")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(26)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(6)

        self.title_lbl = QLabel(title.upper(), self)
        self.title_lbl.setStyleSheet("font-size: 12px; font-weight: bold; color: #FFFFFF; letter-spacing: 0.5px; background: transparent;")
        lay.addWidget(self.title_lbl, 1)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(14, 14)
        self.icon_lbl.setStyleSheet("font-size: 9px; font-weight: bold; color: #FFFFFF; background: transparent;")
        lay.addWidget(self.icon_lbl)

        self.setStyleSheet("""
            QFrame#SectionBanner {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 0px;
            }}
            QFrame#SectionBanner:hover {{
                background-color: {hover};
                border: 1px solid #7E63A4;
            }}
        """.format(bg=theme.BANNER_PURPLE_BG, border=theme.BANNER_PURPLE_BORDER, hover=theme.BANNER_PURPLE_HOVER))

    def update_state(self):
        is_exp = self.gitem.isExpanded()
        self.icon_lbl.setPixmap(get_icon("chevron-down" if is_exp else "chevron-right", color="#FFFFFF", size=12).pixmap(12, 12))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.gitem.setExpanded(not self.gitem.isExpanded())
            self.update_state()
            event.accept()
        else:
            super().mousePressEvent(event)


def _lab(path):
    """Label the quantity/unit of a result raster (only files TIPS wrote)."""
    try:
        from ..core.units import ensure_label
    except ImportError:
        from core.units import ensure_label
    ensure_label(path)
    return path


def _vector_name(path):
    """Layer name of a mask's vector twin: Anomaly_k2.5_x -> Anomaly-vector_k2.5_x."""
    try:
        from ..core.naming import tagged
    except ImportError:
        from core.naming import tagged
    return os.path.basename(tagged(os.path.splitext(path)[0], "vector"))


def _attach_card_presets(pairs):
    """Presets menu for the tools that are not built on ToolPage."""
    try:
        from .presets import attach_presets
    except ImportError:
        from gui.presets import attach_presets
    for w, key in pairs:
        try:
            attach_presets(w, key)
        except Exception:
            pass


class TIPSDockWidget(QgsDockWidget):
    """Main dock widget: a tool navigator with one page per tool."""

    def __init__(self, iface, parent=None):
        super().__init__("TIPS", parent)
        self.iface = iface
        self.setObjectName("TIPSDockWidget")
        self.setStyleSheet(theme.GLOBAL_QSS)
        self.loader = LayerLoader(iface)

        root = QWidget(self)
        rl = QVBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)

        # ── Top bar ─────────────────────────────────────────────────────────
        top = QWidget(root)
        tl = QVBoxLayout(top)
        tl.setContentsMargins(8, 6, 8, 6)
        tl.setSpacing(5)
        hrow = QHBoxLayout()
        hrow.setSpacing(4)
        self.header_widget = HeaderWidget(top)
        hrow.addWidget(self.header_widget, 1)
        self.btn_insert = QPushButton(get_icon("folder", size=16), " Insert data", top)
        self.btn_insert.setToolTip("Index folders of scenes (nothing is copied)")
        self.btn_insert.clicked.connect(self._insert_data)
        hrow.addWidget(self.btn_insert)
        self.btn_menu = QToolButton(top)
        self.btn_menu.setIcon(get_icon("layers", size=16))
        self.btn_menu.setToolTip("All tools")
        self.btn_menu.setPopupMode(QToolButton.InstantPopup)
        hrow.addWidget(self.btn_menu)
        tl.addLayout(hrow)
        self.output_dir_widget = OutputDirectoryWidget(top)
        tl.addWidget(self.output_dir_widget)
        rl.addWidget(top)
        sep = QFrame(root)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: {};".format(theme.BORDER))
        rl.addWidget(sep)

        # ── Pages ───────────────────────────────────────────────────────────
        self.inventory = Inventory()
        self.main_tabs = QTabWidget(root)
        self.main_tabs.setDocumentMode(True)
        self.main_tabs.tabBar().setExpanding(True)
        self.main_tabs.tabBar().setDrawBase(False)
        self.main_tabs.setStyleSheet(
            "QTabWidget::pane{{border:none;top:0px;}}"
            "QTabBar{{background:{base};}}"
            "QTabBar::tab{{padding:4px 8px;margin:5px 2px 0 2px;min-width:70px;background:{surf};"
            "color:{dim};border:1px solid {bd};border-radius:0px;font-weight:normal;}}"
            "QTabBar::tab:selected{{background:{acc};color:#1C1D21;border:1px solid {acc};font-weight:bold;}}"
            "QTabBar::tab:hover:!selected{{background:{hov};color:#FFFFFF;}}".format(
                base=theme.BG_BASE, surf=theme.BG_SURFACE, dim=theme.TEXT_FAINT, bd=theme.BORDER,
                acc=theme.ACCENT, hov=theme.BG_HOVER))
        rl.addWidget(self.main_tabs, 1)
        self.stack = QStackedWidget(self.main_tabs)
        self.inventory_panel = InventoryPanel(iface, self.loader, self.inventory, self.main_tabs)
        self.main_tabs.addTab(self.inventory_panel, "Inventory")
        self.main_tabs.addTab(self.stack, "Toolkit")

        home = QWidget(self.stack)
        hl = QVBoxLayout(home)
        hl.setContentsMargins(6, 6, 6, 0)
        hl.setSpacing(4)
        self.search = QLineEdit(home)
        self.search.setPlaceholderText("Search tools")
        self.search.textChanged.connect(self._filter_tree)
        hl.addWidget(self.search)
        self.tree = QTreeWidget(home)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(16)
        self.tree.setIconSize(QSize(26, 17))
        self.tree.setRootIsDecorated(False)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.itemClicked.connect(self._on_tree_clicked)
        self.tree.itemExpanded.connect(self._on_tree_expansion_changed)
        self.tree.itemCollapsed.connect(self._on_tree_expansion_changed)
        hl.addWidget(self.tree, 1)
        self.stack.addWidget(home)

        self._pages = {}
        self._titles = {}
        self._build_tools()
        self._build_navigation()

        # ── Status ──────────────────────────────────────────────────────────
        self.log_widget = LogWidget(root)
        self.log_widget.cancel_requested.connect(self._on_cancel_task)
        rl.addWidget(self.log_widget)

        self.setWidget(root)
        self._current_task = None
        self._current_signaler = None
        self._queue = []
        perf.configure()
        # Report the host up front. On a machine the plugin was not built on,
        # naming what is missing here is the difference between a clear message
        # and an obscure failure inside a tool later.
        try:
            report = compat.check()
            self.log_widget.append_log("[Host] {}".format(compat.summary_line(report)))
            for msg in report.get("messages", []):
                self.log_widget.append_log("[Host] {}".format(msg))
        except Exception as exc:
            self.log_widget.append_log("[Host] Compatibility check failed: {}".format(exc))
        self.log_widget.append_log("[Hardware] {}".format(perf.summary_line()))
        try:
            from ..core.device_utils import describe_compute_interpreter
        except (ImportError, ValueError):
            from core.device_utils import describe_compute_interpreter
        try:
            d = describe_compute_interpreter()
            self.log_widget.append_log("[Compute] Accelerated paths use {} ({}).".format(
                d["path"], d["source"]))
        except Exception:
            pass

    def _insert_data(self):
        dlg = InsertDataDialog(self.inventory, self)
        dlg.ingested.connect(self.inventory_panel.refresh)
        dlg.exec_()
        self.main_tabs.setCurrentWidget(self.inventory_panel)
        self.inventory_panel.refresh()

    # ── Tool construction ───────────────────────────────────────────────────

    def _build_tools(self):
        i = self.iface
        self.reproject_widget = ReprojectWidget(i)
        self.statistics_widget = RasterStatisticsWidget(i)
        self.kelvin_widget = KelvinConverterWidget()
        self.coreg_widget = CoregistrationWidget(i)
        self.sr_widget = SuperResolutionWidget()
        self.fusion_widget = FusionWidget(i)
        self.calculator_widget = _Calc(i)
        self.aggregate_widget = AggregateWidget(i)
        self.extract_mask_widget = ExtractByMaskWidget(i)
        self.raster_to_point_widget = RasterToPointWidget(i)
        self.extract_values_widget = ExtractValuesWidget(i)
        self.classification_widget = ClassificationWidget(i)
        self.reclassify_widget = ReclassifyWidget(i)
        self.histogram_widget = HistogramWidget(i)
        self.anomaly_widget = ThermalAnomalyWidget(i)
        self.activity_mask_widget = ActivityMaskWidget(i)
        from .draw_state import DrawStateManager
        DrawStateManager.install(i)
        from .thermal_tools import ProfilePage, ThermalPage
        self.profile_widget = ProfilePage(i, self.activity_mask_widget)
        for mode in ("open", "noise", "contrast", "aoi"):
            setattr(self, mode + "_widget", ThermalPage(i, mode))
        self.hotspot_widget = HotspotWidget(i)
        self.trend_widget = TrendWidget(i)
        self.change_widget = ChangeDetectionWidget(i)
        self.gradient_widget = GradientWidget(i)
        self.zonal_widget = ZonalStatsWidget(i)
        self.diurnal_widget = DiurnalContrastWidget(i)
        self.surface_widget = ThermalSurfaceWidget(i)
        self.timeseries_widget = TimeSeriesWidget(i)
        self.swipe_widget = SwipeWidget(i)
        self.geolink_widget = GeolinkWidget(i)
        self.color_ramp_widget = ColorRampWidget(i)
        self._attach_presets()
        self.vectorize_widget = VectorizeRasterWidget(i)
        self.vector_manager_widget = VectorManagerWidget(i)
        self.layer_display_widget = LayerDisplayWidget(i)
        self.reporting_widget = ReportingWidget(i)
        self.draw_widget = DrawFeaturesWidget(i)
        self.pixel_picker_widget = _Picker(i)

        for w in self._tool_widgets():
            if hasattr(w, "run_requested"):
                w.run_requested.connect(self._on_run_task)
            w.loader = self.loader
            if hasattr(w, "set_page_mode"):
                w.set_page_mode(True)

    def _attach_presets(self):
        _attach_card_presets([
            (self.anomaly_widget, "Thermal Anomaly Detection"), (self.classification_widget, "Classify"),
            (self.fusion_widget, "EO-Thermal Fusion"), (self.sr_widget, "Super-Resolution"),
            (self.coreg_widget, "Co-registration"), (self.histogram_widget, "Pixel Frequency"),
            (self.color_ramp_widget, "Colour Ramp")])

    def _build_navigation(self):
        menu = QMenu(self.btn_menu)
        home_act = menu.addAction("Home")
        home_act.triggered.connect(lambda: self.stack.setCurrentIndex(0))
        menu.addSeparator()
        for group, tools in CATALOG:
            gitem = QTreeWidgetItem([group])
            gitem.setFlags(Qt.ItemIsEnabled)
            gitem.setSizeHint(0, QSize(100, SECTION_ROW_H))
            self.tree.addTopLevelItem(gitem)
            banner = SectionBannerWidget(group, gitem, self.tree)
            # The banner sits in a padded holder so the gap above and below it is the
            # same for every section, and the first tool under it has the same
            # breathing room as every other row.
            holder = QWidget(self.tree)
            hl_ = QVBoxLayout(holder)
            hl_.setContentsMargins(0, SECTION_PAD_TOP, 0, SECTION_PAD_BOTTOM)
            hl_.setSpacing(0)
            hl_.addWidget(banner)
            self.tree.setItemWidget(gitem, 0, holder)

            sub = menu.addMenu(group.replace("&", "&&"))
            for title, attr in tools:
                page = self._make_page(title, attr)
                self._pages[attr] = page
                self._titles[attr] = title
                it = QTreeWidgetItem([title])
                it.setSizeHint(0, QSize(100, TOOL_ROW_H))
                f = it.font(0)
                f.setPixelSize(theme.FONT_SIZE - 1)
                it.setFont(0, f)
                it.setForeground(0, QColor("#FFFFFF"))
                it.setData(0, Qt.UserRole, attr)
                if attr in TOOL_ICONS:
                    it.setIcon(0, _tool_icon(attr))
                gitem.addChild(it)
                act = sub.addAction(title.replace("&", "&&"))
                act.triggered.connect(lambda _c=False, a=attr: self.open_tool(a))
            gitem.setExpanded(True)
            banner.update_state()
        self.btn_menu.setMenu(menu)

    def _make_page(self, title, attr):
        widget = getattr(self, attr)
        page = QWidget(self.stack)
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)
        bar = QWidget(page)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(4, 4, 8, 4)
        bl.setSpacing(4)
        back = QToolButton(bar)
        back.setIcon(get_icon("chevron-left", size=16))
        back.setToolTip("All tools")
        back.clicked.connect(lambda: self.stack.setCurrentIndex(0))
        back.setStyleSheet("""
            QToolButton {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 0px;
                padding: 3px 6px;
                color: #FFFFFF;
            }}
            QToolButton:hover {{
                background-color: {hover};
                border: 1px solid #A84949;
            }}
            QToolButton:pressed {{
                background-color: {press};
            }}
        """.format(bg=theme.BACK_RED_BG, border=theme.BACK_RED_BORDER, hover=theme.BACK_RED_HOVER, press=theme.BACK_RED_PRESS))
        bl.addWidget(back)
        lbl = QLabel(title, bar)
        lbl.setStyleSheet(theme.label_style(theme.FONT_SIZE_TITLE, color=theme.TEXT_HEADING))
        bl.addWidget(lbl, 1)
        pl.addWidget(bar)
        line = QFrame(page)
        line.setFixedHeight(1)
        line.setStyleSheet("background: {};".format(theme.BORDER))
        pl.addWidget(line)
        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addWidget(widget)
        hl.addStretch(1)
        scroll.setWidget(holder)
        pl.addWidget(scroll, 1)
        self.stack.addWidget(page)
        return page

    def open_tool(self, attr):
        page = self._pages.get(attr)
        if page is not None:
            self.main_tabs.setCurrentWidget(self.stack)
            self.stack.setCurrentWidget(page)

    def _on_tree_clicked(self, item, _col):
        attr = item.data(0, Qt.UserRole)
        if attr:
            self.open_tool(attr)
        else:
            item.setExpanded(not item.isExpanded())
            w = self.tree.itemWidget(item, 0)
            if w and hasattr(w, "update_state"):
                w.update_state()

    def _on_tree_expansion_changed(self, item):
        w = self.tree.itemWidget(item, 0)
        if w and hasattr(w, "update_state"):
            w.update_state()

    def _filter_tree(self, text):
        t = text.strip().lower()
        for gi in range(self.tree.topLevelItemCount()):
            g = self.tree.topLevelItem(gi)
            g_title = g.text(0)
            any_visible = False
            for ci in range(g.childCount()):
                c = g.child(ci)
                vis = not t or t in c.text(0).lower() or t in g_title.lower()
                c.setHidden(not vis)
                any_visible = any_visible or vis
            g.setHidden(not any_visible)
            if t and any_visible:
                g.setExpanded(True)
            w = self.tree.itemWidget(g, 0)
            if w and hasattr(w, "update_state"):
                w.update_state()
            if t:
                g.setExpanded(True)

    def _tool_widgets(self):
        return tuple(getattr(self, attr) for _g, tools in CATALOG for _t, attr in tools)

    def _set_tools_enabled(self, enabled: bool):
        for w in self._tool_widgets():
            try:
                w.set_enabled(enabled)
            except Exception as exc:
                self.log_widget.append_log("[Warning] {} could not toggle: {}".format(type(w).__name__, exc))

    # ─────────────────────────────────────────────────────────────────────────
    # Task dispatch
    # ─────────────────────────────────────────────────────────────────────────

    def _on_run_task(self, params):
        task_type = params.get("task_type")

        # Break recomputation is interactive and cheap (vectorised Jenks over a
        # 1024-bin histogram is ~0.1 s), so it runs inline without locking the
        # panel -- otherwise dragging a manual break would flash the whole UI.
        if task_type == "classification_breaks":
            self._run_breaks_inline(params)
            return

        # Heavy operations run one at a time: several at once would contend for
        # memory and disk and finish later than if they had been queued, which
        # is exactly the behaviour that makes a desktop GIS feel stalled.
        # Requests made while something is running are queued, not refused.
        if self._current_task is not None:
            self._queue.append(dict(params))
            self._announce_queue()
            return

        self._start_task(params)

    def _announce_queue(self):
        n = len(self._queue)
        if not n:
            return
        labels = ", ".join(
            p.get("label") or _TASK_LABELS.get(p.get("task_type"),
                                               str(p.get("task_type")).replace("_", " ").title())
            for p in self._queue[:3])
        more = "" if n <= 3 else " (+{} more)".format(n - 3)
        self.log_widget.append_log("[Queued] {} waiting: {}{}".format(n, labels, more))
        self.log_widget.set_queue_depth(n)

    def _drain_queue(self):
        """Starts the next queued operation, if any."""
        while self._queue:
            nxt = self._queue.pop(0)
            self.log_widget.set_queue_depth(len(self._queue))
            try:
                self._start_task(nxt)
                return
            except Exception as exc:
                self.log_widget.append_log("[Error] Queued operation could not start: {}".format(exc))
        self.log_widget.set_queue_depth(0)

    def _start_task(self, params):
        task_type = params.get("task_type")
        label = params.get("label") or _TASK_LABELS.get(task_type, str(task_type).replace("_", " ").title())

        # Reprojection rewrites files in place, which Windows only allows once
        # QGIS has released them, so the layers are detached *before* the task.
        prepared = None
        if task_type == "reproject_degrees":
            prepared = self._detach_layers_for_reprojection(params)
            if not prepared:
                return

        self._set_tools_enabled(False)
        self.log_widget.set_busy(True, "Running {}...".format(label))

        self._current_signaler = TaskSignaler()
        self._current_signaler.progress_updated.connect(self.log_widget.set_progress)

        task = self._build_task(task_type, label, params, prepared)
        if task is None:
            return

        self._current_task = task
        QgsApplication.taskManager().addTask(task)

    def _function_task(self, label, func, kwargs, on_success):
        return FunctionTask(
            description="TIPS {}".format(label),
            func=func,
            kwargs=kwargs,
            on_success=on_success,
            on_error=self._on_task_error,
            signaler=self._current_signaler,
        )

    def _build_task(self, task_type, label, params, prepared):
        if task_type == "generic":
            on_done = params.get("on_done")

            def _success(result, _cb=on_done, _label=label):
                self._finish_task("{} complete.".format(_label))
                if _cb is not None:
                    try:
                        _cb(result)
                    except Exception as exc:
                        self.log_widget.append_log("[Error] {} result handling: {}".format(_label, exc))
                        self.iface.messageBar().pushWarning("TIPS", "{}: {}".format(_label, exc))

            return self._function_task(label, params["func"], params.get("kwargs", {}), _success)

        if task_type == "temperature_conversion":
            return self._function_task(
                label, task_jobs.job_temperature_conversion,
                _pick(params, ("input_path", "output_path", "direction")),
                lambda res: self._on_temperature_finished(res, params),
            )

        if task_type == "reproject_degrees":
            return self._function_task(
                label, task_jobs.job_reproject,
                {"paths": [t["path"] for t in prepared],
                 "target_epsg": params.get("target_epsg", 4326),
                 "resampling": params.get("resampling", "auto")},
                lambda res: self._on_reproject_finished(res, prepared),
            )

        if task_type == "histogram":
            return self._function_task(
                label, task_jobs.job_histogram,
                _pick(params, ("input_path", "band", "bins")),
                lambda res: self._on_histogram_finished(res, params),
            )

        if task_type == "classification_analyse":
            return self._function_task(
                label, task_jobs.job_classification_analyse,
                _pick(params, ("input_path", "band", "bins", "method", "n_classes", "ramp", "manual_breaks")),
                self._on_classification_analysed,
            )

        if task_type == "classification_apply":
            stem = PathManager.sanitize_filename(params.get("layer_name") or "raster")
            out_path = PathManager.resolve_output_path(
                "classification",
                PathManager.stem("Classes", stem, "{}-{}".format(str(params.get("method", "classes")).lower().replace("_", "-"),
                                                                 params.get("n_classes", ""))),
                ext=".tif",
            )
            kwargs = _pick(params, ("input_path", "edges", "band", "ramp"))
            kwargs["output_path"] = out_path
            return self._function_task(
                label, task_jobs.job_classification_apply, kwargs,
                self._on_classification_applied,
            )

        if task_type == "anomaly_detection":
            return self._function_task(
                label, task_jobs.job_anomaly_detection,
                _pick(params, ("input_path", "output_mask_path", "output_vector_path", "sensitivity")),
                lambda res: self._on_mask_finished(res, params, self.anomaly_widget, "Anomaly"),
            )

        if task_type == "activity_mask":
            return self._function_task(
                label, task_jobs.job_activity_mask,
                _pick(params, ("input_path", "output_raster_path", "output_vector_path", "k_sigma",
                               "window_size", "min_area_pixels", "min_delta_t", "abs_temp_thresh",
                               "roi_bbox")),
                lambda res: self._on_mask_finished(res, params, self.activity_mask_widget, "Activity"),
            )

        if task_type == "super_resolution":
            return SuperResolutionTask(
                description="TIPS Super-Resolution",
                input_path=params["input_path"],
                output_path=params["output_path"],
                checkpoint_path=params.get("checkpoint_path"),
                scale=params["scale"],
                device_choice=get_active_device(),
                patch_size=params["patch_size"],
                overlap=params["overlap"],
                restore_range=params["restore_range"],
                on_success=lambda out_file: self._on_sr_finished(out_file, params),
                on_error=self._on_task_error,
                signaler=self._current_signaler,
            )

        if task_type == "coregistration":
            return CoregistrationTask(
                description="TIPS Thermal-to-EO Co-registration",
                thermal_path=params["thermal_path"],
                eo_base_path=params["eo_base_path"],
                output_dir=params["output_dir"],
                resample_method=params.get("resample_method", "bilinear"),
                order=params.get("order", 1),
                ref_band=params.get("ref_band", 8),
                on_success=self._on_coreg_finished,
                on_error=self._on_task_error,
                signaler=self._current_signaler,
            )

        if task_type == "eo_thermal_fusion":
            return EOThermalFusionTask(
                description="TIPS EO-Thermal Fusion",
                eo_path=params["eo_path"],
                thermal_path=params["thermal_path"],
                output_path=params["output_path"],
                method=params.get("method", "activity_heatmap"),
                blend_weight=params.get("blend_weight", 0.60),
                colormap_name=params.get("colormap_name", "turbo"),
                enhance_contrast=params.get("enhance_contrast", True),
                target_grid=params.get("target_grid", "eo"),
                guided_sharpen=params.get("guided_sharpen", True),
                on_success=self._on_fusion_finished,
                on_error=self._on_task_error,
                signaler=self._current_signaler,
            )

        self._on_task_error(RuntimeError("Unknown task type: {}".format(task_type)))
        return None

    def _finish_task(self, message: str):
        self.log_widget.set_progress(100, message)
        self.log_widget.set_busy(False)
        self._set_tools_enabled(True)
        self._current_task = None
        self._drain_queue()

    # ─────────────────────────────────────────────────────────────────────────
    # Layer helpers
    # ─────────────────────────────────────────────────────────────────────────

    def _add_layer(self, layer, replace_same_name: bool = True, zoom: bool = False):
        project = QgsProject.instance()
        if replace_same_name:
            for old in project.mapLayersByName(layer.name()):
                project.removeMapLayer(old.id())
        if isinstance(layer, QgsRasterLayer) and layer.bandCount() == 1:
            fit_legend(layer)
        project.addMapLayer(layer)
        if self.iface:
            self.iface.setActiveLayer(layer)
            if zoom:
                self.iface.zoomToActiveLayer()
        return layer

    @staticmethod
    def _style_outline_only(vlayer: QgsVectorLayer, color: str = "255,214,10,255", width: str = "0.5"):
        """Boundary-only polygon styling: no fill, so the imagery underneath stays visible."""
        from qgis.core import QgsFillSymbol, QgsSingleSymbolRenderer
        sym = QgsFillSymbol.createSimple({
            "style": "no",
            "outline_color": color,
            "outline_width": width,
            "outline_style": "solid",
        })
        vlayer.setRenderer(QgsSingleSymbolRenderer(sym))
        vlayer.triggerRepaint()

    @staticmethod
    def _style_mask_raster(rlayer: QgsRasterLayer, rgba=(241, 97, 93, 150)):
        """0 = transparent background; mask pixels = translucent highlight."""
        from qgis.core import QgsPalettedRasterRenderer
        classes = [QgsPalettedRasterRenderer.Class(255, QColor(*rgba), "Mask")]
        rlayer.setRenderer(QgsPalettedRasterRenderer(rlayer.dataProvider(), 1, classes))
        rlayer.triggerRepaint()

    # ─────────────────────────────────────────────────────────────────────────
    # Quick tools
    # ─────────────────────────────────────────────────────────────────────────

    def _on_temperature_finished(self, res, params):
        out = res.get("output_path") if res else None
        direction = params.get("direction", "k2c")
        unit = "Celsius" if direction == "k2c" else "Kelvin"
        self._finish_task("{} conversion complete: {}".format(unit, os.path.basename(out or "")))

        if not out or not os.path.exists(out):
            self.log_widget.append_log("[Warning] Conversion produced no output file.")
            return

        rlayer = QgsRasterLayer(_lab(out), os.path.splitext(os.path.basename(out))[0])
        if not rlayer.isValid():
            self.log_widget.append_log("[Warning] Failed to load converted raster: {}".format(out))
            return

        offset = -273.15 if direction == "k2c" else 273.15
        self._transfer_shifted_style(
            params.get("input_layer"), rlayer, offset, "°C" if direction == "k2c" else "K"
        )
        self._add_layer(rlayer, zoom=True)
        self.iface.messageBar().pushSuccess("TIPS", "{} layer added: {}".format(unit, rlayer.name()))

    def _transfer_shifted_style(self, src_layer, dst_layer, offset, unit_label):
        """Copies the source colour styling onto the converted layer, shifting every
        class break by the unit offset so the same physical temperature keeps the
        same colour."""
        try:
            if not src_layer or not src_layer.isValid() or not src_layer.renderer():
                return
        except RuntimeError:
            return
        try:
            from qgis.core import (
                QgsColorRampShader, QgsContrastEnhancement, QgsRasterShader,
                QgsSingleBandGrayRenderer, QgsSingleBandPseudoColorRenderer,
            )
            orig = src_layer.renderer()
            if isinstance(orig, QgsSingleBandPseudoColorRenderer) and orig.shader():
                fn = orig.shader().rasterShaderFunction()
                if isinstance(fn, QgsColorRampShader):
                    new_fn = QgsColorRampShader(fn.minimumValue() + offset, fn.maximumValue() + offset)
                    new_fn.setColorRampType(fn.colorRampType())
                    new_fn.setColorRampItemList([
                        QgsColorRampShader.ColorRampItem(
                            it.value + offset, it.color,
                            "{:.2f} {}".format(it.value + offset, unit_label) if it.label else "",
                        )
                        for it in fn.colorRampItemList()
                    ])
                    shader = QgsRasterShader()
                    shader.setRasterShaderFunction(new_fn)
                    dst_layer.setRenderer(QgsSingleBandPseudoColorRenderer(dst_layer.dataProvider(), 1, shader))
            elif isinstance(orig, QgsSingleBandGrayRenderer) and orig.contrastEnhancement():
                ce = orig.contrastEnhancement()
                new_r = QgsSingleBandGrayRenderer(dst_layer.dataProvider(), 1)
                new_ce = QgsContrastEnhancement(dst_layer.dataProvider().dataType(1))
                new_ce.setContrastEnhancementAlgorithm(ce.contrastEnhancementAlgorithm())
                new_ce.setMinimumValue(ce.minimumValue() + offset)
                new_ce.setMaximumValue(ce.maximumValue() + offset)
                new_r.setContrastEnhancement(new_ce)
                dst_layer.setRenderer(new_r)
        except Exception as exc:
            self.log_widget.append_log("[Warning] Could not transfer layer style: {}".format(exc))

    def _detach_layers_for_reprojection(self, params):
        """Captures each target layer's name, style, opacity and tree position,
        then removes it so GDAL releases the file for in-place replacement."""
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        prepared = []
        for t in params.get("targets", []):
            layer = project.mapLayer(t["layer_id"])
            if not isinstance(layer, QgsRasterLayer):
                continue
            node = root.findLayer(layer.id())
            parent = node.parent() if node else root
            try:
                index = parent.children().index(node) if node else 0
            except ValueError:
                index = 0
            renderer = layer.renderer().clone() if layer.renderer() else None
            prepared.append({
                "layer_id": t["layer_id"],
                "path": t["path"],
                "name": layer.name(),
                "renderer": renderer,
                "opacity": layer.renderer().opacity() if layer.renderer() else 1.0,
                "parent": parent,
                "index": index,
                "visible": node.isVisible() if node else True,
            })
        if not prepared:
            self.iface.messageBar().pushWarning("TIPS", "No convertible layers were found.")
            return None
        for item in prepared:
            if project.mapLayer(item["layer_id"]) is not None:
                project.removeMapLayer(item["layer_id"])
        return prepared

    def _on_reproject_finished(self, res, prepared):
        results = {r.get("path"): r for r in res.get("results", [])}
        n_ok = res.get("n_converted", 0)
        n_skip = res.get("n_skipped", 0)
        n_fail = res.get("n_failed", 0)
        self._finish_task(
            "Decimal-degree conversion: {} converted, {} already geographic, {} failed.".format(n_ok, n_skip, n_fail)
        )

        # Restore every layer -- including failed ones, whose files were left
        # untouched -- so nothing silently disappears from the project.
        project = QgsProject.instance()
        for item in prepared:
            layer = QgsRasterLayer(item["path"], item["name"])
            if not layer.isValid():
                self.log_widget.append_log("[Warning] Could not reload {}".format(item["path"]))
                continue
            if item["renderer"] is not None:
                # Renderer band statistics are in data units, not CRS units, so
                # the captured style remains valid on the reprojected grid.
                layer.setRenderer(item["renderer"])
                layer.renderer().setOpacity(item["opacity"])
                fit_legend(layer)
            project.addMapLayer(layer, False)
            parent = item["parent"] if item["parent"] is not None else project.layerTreeRoot()
            try:
                node = parent.insertLayer(min(item["index"], len(parent.children())), layer)
            except (RuntimeError, AttributeError):
                node = project.layerTreeRoot().insertLayer(0, layer)
            if node is not None:
                node.setItemVisibilityChecked(item["visible"])

            r = results.get(item["path"], {})
            if r.get("status") == "FAILED":
                self.log_widget.append_log("[Failed] {}: {}".format(item["name"], r.get("reason")))
            elif r.get("status") == "SUCCESS":
                self.log_widget.append_log(
                    "[OK] {} -> {} ({} x {} px)".format(item["name"], r.get("dst_crs"), r.get("width"), r.get("height"))
                )

        self.reproject_widget.refresh_layers()
        self.reproject_widget.set_status(
            "{} converted, {} already in EPSG:4326, {} failed.".format(n_ok, n_skip, n_fail)
        )
        if self.iface:
            self.iface.mapCanvas().refreshAllLayers()
            push = self.iface.messageBar().pushSuccess if n_fail == 0 else self.iface.messageBar().pushWarning
            push("TIPS", "Decimal-degree conversion: {} converted, {} skipped, {} failed.".format(n_ok, n_skip, n_fail))

    # ─────────────────────────────────────────────────────────────────────────
    # Analysis
    # ─────────────────────────────────────────────────────────────────────────

    def _on_histogram_finished(self, hist, params):
        self._finish_task("Distribution computed: {:,} valid pixels.".format(hist.get("valid_pixels", 0)))
        self.histogram_widget.set_result(hist, params.get("layer_name", ""))

    def _on_classification_analysed(self, res):
        self._finish_task("Classification analysis complete.")
        self.classification_widget.set_histogram(res["hist"])

    def _run_breaks_inline(self, params):
        hist = params.get("hist")
        if not hist:
            return
        try:
            out = task_jobs.compute_breaks_now(
                hist, params.get("method", "natural_breaks"), params.get("n_classes", 5),
                params.get("ramp", "thermal"), params.get("manual_breaks"),
            )
        except Exception as exc:
            self.classification_widget.set_status("Could not compute breaks: {}".format(exc))
            return
        self.classification_widget.set_breaks(out["breaks"], out["colors"])

    def _on_classification_applied(self, res):
        out = res.get("output_path")
        self._finish_task("Classified raster written: {}".format(os.path.basename(out or "")))
        if not out or not os.path.exists(out):
            return

        rlayer = QgsRasterLayer(_lab(out), os.path.splitext(os.path.basename(out))[0])
        if not rlayer.isValid():
            self.log_widget.append_log("[Warning] Failed to load classified raster: {}".format(out))
            return

        from qgis.core import QgsPalettedRasterRenderer
        edges = res.get("edges", [])
        colors = res.get("colors", [])
        pcts = res.get("class_percent", [])
        classes = []
        for i, rgb in enumerate(colors):
            if i + 1 >= len(edges):
                break
            label = "{:.3f} - {:.3f}  ({:.2f}%)".format(edges[i], edges[i + 1], pcts[i] if i < len(pcts) else 0.0)
            classes.append(QgsPalettedRasterRenderer.Class(i + 1, QColor(*rgb), label))
        rlayer.setRenderer(QgsPalettedRasterRenderer(rlayer.dataProvider(), 1, classes))

        self._add_layer(rlayer)
        self.classification_widget.set_status("Saved and added to Layers: {}".format(os.path.basename(out)))
        self.iface.messageBar().pushSuccess(
            "TIPS", "Classified raster added ({} classes): {}".format(res.get("n_classes"), rlayer.name())
        )

    def _on_mask_finished(self, res, params, widget, kind):
        if res.get("status") == "CANCELLED":
            self._finish_task("{} extraction cancelled.".format(kind))
            return

        mask_path = res.get("mask_path")
        vec_path = res.get("vector_path")
        n_px = res.get("num_hotspots", 0)
        n_poly = res.get("num_polygons", 0)
        self._finish_task("{} mask complete: {:,} pixels in {} polygons.".format(kind, n_px, n_poly))

        base = params.get("layer_name") or os.path.splitext(os.path.basename(params.get("input_path", "")))[0]

        rlayer = None
        if mask_path and os.path.isfile(mask_path):
            rlayer = QgsRasterLayer(_lab(mask_path), os.path.splitext(os.path.basename(mask_path))[0])
            if rlayer.isValid():
                self._style_mask_raster(rlayer)
                self._add_layer(rlayer)
            else:
                rlayer = None

        vlayer = None
        if vec_path and os.path.isfile(vec_path):
            vlayer = QgsVectorLayer(vec_path, _vector_name(vec_path), "ogr")
            if vlayer.isValid():
                self._style_outline_only(vlayer)
                self._add_layer(vlayer, zoom=True)
            else:
                vlayer = None

        if vlayer is not None and rlayer is not None:
            widget.editor.attach(vlayer, rlayer, mask_path)
        elif n_poly == 0:
            self.log_widget.append_log("[Info] {} extraction found no regions above the threshold.".format(kind))

        self.iface.messageBar().pushSuccess(
            "TIPS", "{} mask: {:,} pixels in {} polygons (raster + vector added).".format(kind, n_px, n_poly)
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Calibration & alignment
    # ─────────────────────────────────────────────────────────────────────────

    def _on_sr_finished(self, output_file, params):
        self._finish_task("Super-resolution complete: {}".format(os.path.basename(output_file)))
        if not os.path.exists(output_file):
            return

        rlayer = QgsRasterLayer(_lab(output_file), os.path.splitext(os.path.basename(output_file))[0])
        if not rlayer.isValid():
            self.log_widget.append_log("[Warning] Failed to load raster layer: {}".format(output_file))
            return

        input_layer = params.get("input_layer")
        try:
            if input_layer and input_layer.isValid() and input_layer.renderer():
                try:
                    from .color_ramp_widget import style_like_with_full_range
                except ImportError:
                    from gui.color_ramp_widget import style_like_with_full_range
                # Same palette as the input, stretched over the full range so the hottest pixels
                # are not saturated; falls back to a plain copy of the input's style.
                if not style_like_with_full_range(rlayer, input_layer):
                    rlayer.setRenderer(input_layer.renderer().clone())
        except Exception as exc:
            self.log_widget.append_log("[Warning] Could not copy input layer's style: {}".format(exc))

        # The output declares its own NoData. Zero Celsius is a valid measurement.
        self._add_layer(rlayer, replace_same_name=False, zoom=True)
        self.iface.messageBar().pushSuccess("TIPS", "Super-resolved layer added: {}".format(rlayer.name()))

    def _on_coreg_finished(self, payload: dict):
        status = payload.get("status", "UNKNOWN")
        pre = payload.get("pre_rmse_px")
        post = payload.get("post_rmse_px")
        corrected = payload.get("corrected_path")

        pre_str = "{:.3f} px".format(pre) if pre is not None else "N/A"
        post_str = "{:.3f} px".format(post) if post is not None else "N/A"
        self._finish_task("Co-registration {} | pre {} | post {}".format(status, pre_str, post_str))
        self.coreg_widget.set_result(payload)

        method = payload.get("stage2_method")
        if method:
            self.log_widget.append_log("[Info] Tie-point matcher used: {}".format(str(method).replace("_", " ")))

        if status in ("PASS", "CORRECTED", "SKIP_ALREADY_ALIGNED", "LOW_CONFIDENCE"):
            if corrected and os.path.exists(corrected):
                rlayer = QgsRasterLayer(_lab(corrected), os.path.splitext(os.path.basename(corrected))[0])
                if rlayer.isValid():
                    self._add_layer(rlayer, zoom=True)
                    self.iface.mapCanvas().refresh()
            if status == "LOW_CONFIDENCE":
                issues = "; ".join(payload.get("confidence_issues", []))
                self.iface.messageBar().pushWarning(
                    "TIPS Co-registration",
                    "Low confidence (post RMSE {}): {}".format(post_str, issues[:160]),
                )
            else:
                self.iface.messageBar().pushSuccess(
                    "TIPS Co-registration", "Corrected (post RMSE {})".format(post_str)
                )
        else:
            self.iface.messageBar().pushWarning(
                "TIPS Co-registration", "Status {}: {}".format(status, str(payload.get("reason", ""))[:160])
            )

    def _on_fusion_finished(self, payload: dict):
        status = payload.get("status", "UNKNOWN")
        out_path = payload.get("output_path")
        res_note = ""
        if payload.get("output_resolution"):
            res_note = " at {} units/px (EO native)".format(payload["output_resolution"])
        self._finish_task("EO-Thermal fusion {}{}".format(str(status).lower(), res_note))

        if status == "SUCCESS" and out_path and os.path.exists(out_path):
            rlayer = QgsRasterLayer(_lab(out_path), os.path.splitext(os.path.basename(out_path))[0])
            if rlayer.isValid():
                self._add_layer(rlayer, zoom=True)
                if payload.get("thermal_upsample_factor"):
                    self.log_widget.append_log(
                        "[Info] Thermal upsampled {}x onto the EO grid{}.".format(
                            payload["thermal_upsample_factor"],
                            " with guided sharpening" if payload.get("guided_sharpen") else "",
                        )
                    )
                self.iface.messageBar().pushSuccess(
                    "TIPS Fusion", "Fused layer added: {}{}".format(rlayer.name(), res_note)
                )
            else:
                self.iface.messageBar().pushWarning(
                    "TIPS Fusion", "Fusion finished but layer invalid: {}".format(out_path)
                )
        else:
            self.iface.messageBar().pushWarning(
                "TIPS Fusion", "Status {}: {}".format(status, payload.get("reason", "unknown error"))
            )

    # ─────────────────────────────────────────────────────────────────────────
    # Errors, cancellation, teardown
    # ─────────────────────────────────────────────────────────────────────────

    def _on_task_error(self, exception):
        err_msg = str(exception)
        self.log_widget.set_progress(0, "Error: {}".format(err_msg))
        self.log_widget.append_log("[Error] {}".format(err_msg))
        self.log_widget.set_busy(False)
        self._set_tools_enabled(True)
        self._current_task = None
        if self.iface:
            self.iface.messageBar().pushCritical("TIPS Error", err_msg)
        # One operation failing must not strand the ones queued behind it.
        self._drain_queue()

    def _on_cancel_task(self):
        """Cancels the running operation and discards anything queued behind it.

        Cancelling is a request to stop, so the queue is cleared too: silently
        starting the next queued operation would be the opposite of what the
        button appears to do.
        """
        dropped = len(self._queue)
        self._queue = []
        self.log_widget.set_queue_depth(0)
        if self._current_task:
            self._current_task.cancel()
            self.log_widget.append_log(
                "[User] Cancelling running operation{}.".format(
                    " and discarding {} queued".format(dropped) if dropped else ""))
            self.log_widget.set_busy(False)
            self._set_tools_enabled(True)
            self._current_task = None
        elif dropped:
            self.log_widget.append_log("[User] Discarded {} queued operation(s).".format(dropped))

    def cleanup(self):
        """Releases child resources such as the GeoLink secondary dock."""
        if hasattr(self, "draw_widget"):
            drag = self.draw_widget._drag_filter
            try:
                view = drag.canvas.viewport()
                drag.reset(view)
                view.removeEventFilter(drag)
                self.aoi_widget.session.stop()
            except RuntimeError:
                pass
        if hasattr(self, "geolink_widget") and self.geolink_widget:
            self.geolink_widget.cleanup()
