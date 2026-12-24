"""
TIPS Geo-Linking Dual-Pane Onscreen Sub-Window
Features:
1. Strict Crosshair cursor on BOTH panes (no hand/palm cursor).
2. Instant auto-fit on initial open (no blank screen).
3. Red Dot Marker tool with adjustable brush/dot size, synchronized across Left Pane,
   Right Pane, and the Main QGIS Canvas as a persistent memory layer.
4. Bidirectional pan/zoom and real-time crosshair cursor tracking.
"""

import os
import sys

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, QObject, QEvent, pyqtSignal, QTimer, QVariant
from qgis.PyQt.QtWidgets import (
    QDialog,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QComboBox,
    QCheckBox,
    QPushButton,
    QFrame,
    QSplitter,
    QSpinBox,
    QButtonGroup,
    QRadioButton
)
from qgis.PyQt.QtGui import QColor, QIcon, QCursor
from qgis.gui import (
    QgsMapCanvas,
    QgsVertexMarker,
    QgsMapToolPan,
    QgsMapToolEmitPoint
)
from qgis.core import (
    QgsRaster,
    QgsRasterLayer,
    QgsProject,
    QgsCoordinateTransform,
    QgsPointXY,
    QgsMapLayer,
    QgsVectorLayer,
    QgsFeature,
    QgsGeometry,
    QgsField,
    QgsMarkerSymbol,
    QgsSingleSymbolRenderer
)

try:
    from .icons import get_icon
    from .format_utils import format_lonlat
    from .styles import GLOBAL_QSS
except (ImportError, ValueError):
    from gui.icons import get_icon
    from gui.format_utils import format_lonlat
    from gui.styles import GLOBAL_QSS


try:
    from .qgis_compat import make_field
except (ImportError, ValueError):
    from gui.qgis_compat import make_field


class CanvasLeaveEventFilter(QObject):
    """Detects when mouse leaves a canvas to hide the crosshair marker."""
    def __init__(self, on_leave_callback, parent=None):
        super().__init__(parent)
        self._on_leave = on_leave_callback

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Leave, QEvent.FocusOut):
            if self._on_leave:
                self._on_leave()
        return False


class GeolinkDualWindow(QDialog):
    """
    Independent resizable 2-pane sub-window with strict crosshair cursors,
    instant auto-fit on first load, and persistent red dot marker placement.
    """
    closed = pyqtSignal()

    COLOR_OPTIONS = [
        ("Vibrant Cyan", QColor(0, 229, 255)),
        ("High-Vis Red", QColor(255, 23, 68)),
        ("Bright Yellow", QColor(255, 234, 0)),
        ("Lime Green", QColor(0, 230, 118)),
        ("Vivid Orange", QColor(255, 145, 0)),
    ]

    LAYER_POINTS_NAME = "TIPS GeoLink Markers"

    def __init__(self, iface, parent=None):
        super().__init__(parent, Qt.Window)
        self.iface = iface
        self.main_qgis_canvas = iface.mapCanvas()
        self.setWindowTitle("TIPS — Geo-Linked Dual-Pane Comparison Window")
        self.resize(1240, 750)
        self.setStyleSheet(GLOBAL_QSS)

        # Set window icon if available
        icon_path = os.path.join(plugin_dir, "assets", "icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        # Sync & tool states
        self.sync_extent_enabled = True
        self.sync_cursor_enabled = True
        self._is_syncing = False
        self._marker_color = QColor(0, 229, 255)
        self._marker_type = QgsVertexMarker.ICON_CROSS
        self._current_mode = "pan"  # "pan" or "point"
        self._dot_size_px = 8

        # Marker layer: only attached if annotations already exist or when first placed
        self.points_layer = None
        self.points_layer = self._get_existing_points_layer()

        # Main Layout
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(5)

        # ── 1. Top Control Bar ──────────────────────────────────────────────
        top_bar = QFrame(self)
        top_bar.setStyleSheet("""
            QFrame {
                background: #1A1B1F;
                border: 1px solid #26272E;
                border-radius: 4px;
                padding: 2px;
            }
        """)
        tb_layout = QHBoxLayout(top_bar)
        tb_layout.setContentsMargins(6, 3, 6, 3)
        tb_layout.setSpacing(8)

        # Left Layer Selector
        tb_layout.addWidget(QLabel("<b>Left:</b>"))
        self.combo_left_layer = QComboBox(top_bar)
        self.combo_left_layer.setMinimumWidth(160)
        self.combo_left_layer.currentIndexChanged.connect(self._on_left_layer_changed)
        tb_layout.addWidget(self.combo_left_layer)

        # Right Layer Selector
        tb_layout.addWidget(QLabel("<b>Right:</b>"))
        self.combo_right_layer = QComboBox(top_bar)
        self.combo_right_layer.setMinimumWidth(160)
        self.combo_right_layer.currentIndexChanged.connect(self._on_right_layer_changed)
        tb_layout.addWidget(self.combo_right_layer)

        # Refresh Layers
        btn_refresh = QPushButton(top_bar)
        btn_refresh.setIcon(get_icon("refresh"))
        btn_refresh.setToolTip("Refresh project layers list")
        btn_refresh.setStyleSheet("padding: 3px 8px;")
        btn_refresh.clicked.connect(self.refresh_layer_lists)
        tb_layout.addWidget(btn_refresh)

        # Separator 1
        sep1 = QFrame(top_bar)
        sep1.setFrameShape(QFrame.VLine)
        sep1.setFrameShadow(QFrame.Sunken)
        tb_layout.addWidget(sep1)

        # Tool Mode: Pan vs Red Dot
        self.rb_mode_pan = QRadioButton("Pan / Zoom", top_bar)
        self.rb_mode_point = QRadioButton("Drop Marker Dot", top_bar)
        self.rb_mode_pan.setChecked(True)

        self.bg_tools = QButtonGroup(top_bar)
        self.bg_tools.addButton(self.rb_mode_pan, 0)
        self.bg_tools.addButton(self.rb_mode_point, 1)
        self.bg_tools.buttonClicked.connect(self._on_mode_changed)

        tb_layout.addWidget(self.rb_mode_pan)
        tb_layout.addWidget(self.rb_mode_point)

        # Dot Size Selector
        tb_layout.addWidget(QLabel("Dot Size:"))
        self.spin_dot_size = QSpinBox(top_bar)
        self.spin_dot_size.setRange(2, 36)
        self.spin_dot_size.setValue(self._dot_size_px)
        self.spin_dot_size.setSuffix(" px")
        self.spin_dot_size.valueChanged.connect(self._on_dot_size_changed)
        tb_layout.addWidget(self.spin_dot_size)

        # Clear dots button
        btn_clear_dots = QPushButton("Clear Dots", top_bar)
        btn_clear_dots.setStyleSheet("font-size: 11px; padding: 3px 6px;")
        btn_clear_dots.clicked.connect(self._on_clear_dots_clicked)
        tb_layout.addWidget(btn_clear_dots)

        # Separator 2
        sep2 = QFrame(top_bar)
        sep2.setFrameShape(QFrame.VLine)
        sep2.setFrameShadow(QFrame.Sunken)
        tb_layout.addWidget(sep2)

        # Sync Checkboxes
        self.chk_sync_extent = QCheckBox("Sync Pan/Zoom", top_bar)
        self.chk_sync_extent.setChecked(True)
        self.chk_sync_extent.toggled.connect(self._on_sync_extent_toggled)
        tb_layout.addWidget(self.chk_sync_extent)

        self.chk_sync_cursor = QCheckBox("Sync Cursor", top_bar)
        self.chk_sync_cursor.setChecked(True)
        self.chk_sync_cursor.toggled.connect(self._on_sync_cursor_toggled)
        tb_layout.addWidget(self.chk_sync_cursor)

        # Crosshair Color Dropdown
        tb_layout.addWidget(QLabel("Color:"))
        self.combo_color = QComboBox(top_bar)
        for label, qcol in self.COLOR_OPTIONS:
            self.combo_color.addItem(label, qcol)
        self.combo_color.currentIndexChanged.connect(self._on_color_changed)
        tb_layout.addWidget(self.combo_color)

        # Fit View to Data button
        btn_fit_both = QPushButton("Fit Both Panes", top_bar)
        btn_fit_both.setStyleSheet("font-size: 13px; padding: 3px 8px; font-weight: normal; background-color: #B39DFF; color: white; border-radius: 3px;")
        btn_fit_both.clicked.connect(self.fit_both_canvases)
        tb_layout.addWidget(btn_fit_both)

        tb_layout.addStretch()
        root_layout.addWidget(top_bar)

        # ── 2. Two-Pane Split View Canvases ─────────────────────────────────
        self.splitter = QSplitter(Qt.Horizontal, self)
        self.splitter.setHandleWidth(6)
        self.splitter.setStyleSheet("QSplitter::handle { background: rgba(120, 140, 160, 0.4); }")

        # ── Left Pane Container ──
        left_container = QWidget(self.splitter)
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(2)

        left_header = QFrame(left_container)
        left_header.setStyleSheet("background: rgba(2, 132, 199, 0.15); border-radius: 3px; padding: 2px;")
        lh_layout = QHBoxLayout(left_header)
        lh_layout.setContentsMargins(6, 2, 6, 2)
        self.lbl_left_title = QLabel("<b>[Left View]</b>", left_header)
        lh_layout.addWidget(self.lbl_left_title)
        lh_layout.addStretch()
        btn_left_zoom_full = QPushButton("Zoom Extent", left_header)
        btn_left_zoom_full.setStyleSheet("font-size: 11px; padding: 2px 6px;")
        btn_left_zoom_full.clicked.connect(self._fit_left_canvas)
        lh_layout.addWidget(btn_left_zoom_full)
        left_layout.addWidget(left_header)

        self.left_canvas = QgsMapCanvas(left_container)
        self.left_canvas.setCanvasColor(self.main_qgis_canvas.canvasColor())
        self.left_canvas.enableAntiAliasing(True)
        # Set strict CrossCursor
        self.left_canvas.setCursor(QCursor(Qt.CrossCursor))
        left_layout.addWidget(self.left_canvas, 1)

        self.splitter.addWidget(left_container)

        # ── Right Pane Container ──
        right_container = QWidget(self.splitter)
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(2)

        right_header = QFrame(right_container)
        right_header.setStyleSheet("background: rgba(16, 185, 129, 0.15); border-radius: 3px; padding: 2px;")
        rh_layout = QHBoxLayout(right_header)
        rh_layout.setContentsMargins(6, 2, 6, 2)
        self.lbl_right_title = QLabel("<b>[Right View]</b>", right_header)
        rh_layout.addWidget(self.lbl_right_title)
        rh_layout.addStretch()
        btn_right_zoom_full = QPushButton("Zoom Extent", right_header)
        btn_right_zoom_full.setStyleSheet("font-size: 11px; padding: 2px 6px;")
        btn_right_zoom_full.clicked.connect(self._fit_right_canvas)
        rh_layout.addWidget(btn_right_zoom_full)
        right_layout.addWidget(right_header)

        self.right_canvas = QgsMapCanvas(right_container)
        self.right_canvas.setCanvasColor(self.main_qgis_canvas.canvasColor())
        self.right_canvas.enableAntiAliasing(True)
        # Set strict CrossCursor
        self.right_canvas.setCursor(QCursor(Qt.CrossCursor))
        right_layout.addWidget(self.right_canvas, 1)

        self.splitter.addWidget(right_container)

        # Equal 50/50 split
        self.splitter.setSizes([600, 600])
        root_layout.addWidget(self.splitter, 1)

        # ── 2b. Status Bar: live coordinate readout under the cursor ────────
        status_bar = QFrame(self)
        status_bar.setStyleSheet("QFrame { background: #1A1B1F; border: 1px solid #26272E; border-radius: 4px; padding: 2px; }")
        sb_layout = QHBoxLayout(status_bar)
        sb_layout.setContentsMargins(8, 2, 8, 2)
        self.lbl_coord_readout = QLabel("Coordinates: --", status_bar)
        self.lbl_coord_readout.setStyleSheet("font-size: 13px; color: #FFFFFF; font-family: Consolas, monospace; background: transparent;")
        sb_layout.addWidget(self.lbl_coord_readout)
        sb_layout.addStretch(1)
        # Pixel value of each pane's layer under the cursor (left / right ends of the strip).
        _val_css = "font-size: 13px; color: #FFD479; font-family: Consolas, monospace; background: transparent;"
        self.lbl_left_value = QLabel("Left: --", status_bar)
        self.lbl_left_value.setStyleSheet(_val_css)
        self.lbl_right_value = QLabel("Right: --", status_bar)
        self.lbl_right_value.setStyleSheet(_val_css)
        sb_layout.addWidget(self.lbl_left_value)
        sb_layout.addSpacing(18)
        sb_layout.addWidget(self.lbl_right_value)
        root_layout.addWidget(status_bar)

        # ── 3. Map Tools with Strict Crosshair Cursor ───────────────────────
        self.left_pan_tool = QgsMapToolPan(self.left_canvas)
        self.left_pan_tool.setCursor(QCursor(Qt.CrossCursor))
        self.left_point_tool = QgsMapToolEmitPoint(self.left_canvas)
        self.left_point_tool.setCursor(QCursor(Qt.CrossCursor))
        self.left_point_tool.canvasClicked.connect(lambda pt, btn: self._on_canvas_clicked(pt, "left"))

        self.right_pan_tool = QgsMapToolPan(self.right_canvas)
        self.right_pan_tool.setCursor(QCursor(Qt.CrossCursor))
        self.right_point_tool = QgsMapToolEmitPoint(self.right_canvas)
        self.right_point_tool.setCursor(QCursor(Qt.CrossCursor))
        self.right_point_tool.canvasClicked.connect(lambda pt, btn: self._on_canvas_clicked(pt, "right"))

        # Default map tools
        self.left_canvas.setMapTool(self.left_pan_tool)
        self.right_canvas.setMapTool(self.right_pan_tool)

        # ── 4. Crosshair Vertex Markers ─────────────────────────────────────
        self.left_marker = QgsVertexMarker(self.left_canvas)
        self.left_marker.setIconType(self._marker_type)
        self.left_marker.setColor(self._marker_color)
        self.left_marker.setIconSize(20)
        self.left_marker.setPenWidth(2)
        self.left_marker.hide()

        self.right_marker = QgsVertexMarker(self.right_canvas)
        self.right_marker.setIconType(self._marker_type)
        self.right_marker.setColor(self._marker_color)
        self.right_marker.setIconSize(20)
        self.right_marker.setPenWidth(2)
        self.right_marker.hide()

        # Canvas leave filters
        self._left_leave_filter = CanvasLeaveEventFilter(self._on_mouse_leave_canvases, self)
        self._right_leave_filter = CanvasLeaveEventFilter(self._on_mouse_leave_canvases, self)
        self.left_canvas.installEventFilter(self._left_leave_filter)
        self.left_canvas.viewport().installEventFilter(self._left_leave_filter)
        self.right_canvas.installEventFilter(self._right_leave_filter)
        self.right_canvas.viewport().installEventFilter(self._right_leave_filter)

        # Connect signals
        self._connect_signals()

        # Populate layers
        self.refresh_layer_lists()

    def showEvent(self, event):
        """Ensures canvases fit their layers cleanly on initial window open without blank screen."""
        super().showEvent(event)
        # Use singleShot to guarantee widget geometry layout is completed by Qt
        QTimer.singleShot(80, self.fit_both_canvases)

    def _connect_signals(self):
        """Connect cross-canvas synchronization signals."""
        self.left_canvas.extentsChanged.connect(self._on_left_extents_changed)
        self.right_canvas.extentsChanged.connect(self._on_right_extents_changed)

        self.left_canvas.xyCoordinates.connect(self._on_left_mouse_move)
        self.right_canvas.xyCoordinates.connect(self._on_right_mouse_move)

        QgsProject.instance().layersAdded.connect(self.refresh_layer_lists)
        QgsProject.instance().layersRemoved.connect(self.refresh_layer_lists)

    def _disconnect_signals(self):
        try:
            self.left_canvas.extentsChanged.disconnect(self._on_left_extents_changed)
        except Exception:
            pass
        try:
            self.right_canvas.extentsChanged.disconnect(self._on_right_extents_changed)
        except Exception:
            pass
        try:
            self.left_canvas.xyCoordinates.disconnect(self._on_left_mouse_move)
        except Exception:
            pass
        try:
            self.right_canvas.xyCoordinates.disconnect(self._on_right_mouse_move)
        except Exception:
            pass
        try:
            QgsProject.instance().layersAdded.disconnect(self.refresh_layer_lists)
        except Exception:
            pass
        try:
            QgsProject.instance().layersRemoved.disconnect(self.refresh_layer_lists)
        except Exception:
            pass

    # ── Persistent Red Dot Points Layer ─────────────────────────────────────

    def _get_existing_points_layer(self):
        """Safely retrieves existing points layer if it still exists in the project and is valid."""
        if self.points_layer is not None:
            try:
                if self.points_layer.isValid() and QgsProject.instance().mapLayer(self.points_layer.id()) is not None:
                    return self.points_layer
            except (RuntimeError, ReferenceError):
                pass
            self.points_layer = None

        proj = QgsProject.instance()
        for lyr in proj.mapLayers().values():
            try:
                if lyr and lyr.isValid() and lyr.name() == self.LAYER_POINTS_NAME and isinstance(lyr, QgsVectorLayer):
                    self.points_layer = lyr
                    return self.points_layer
            except (RuntimeError, ReferenceError):
                continue
        return None

    def _get_or_create_points_layer(self):
        """Creates points layer only when an annotation is actually placed."""
        lyr = self._get_existing_points_layer()
        if lyr is not None:
            return lyr

        crs_auth = self.main_qgis_canvas.mapSettings().destinationCrs().authid() or "EPSG:4326"
        vlayer = QgsVectorLayer(f"Point?crs={crs_auth}", self.LAYER_POINTS_NAME, "memory")
        pr = vlayer.dataProvider()
        pr.addAttributes([
            make_field("id", "Int"),
            make_field("geo_x", "Double"),
            make_field("geo_y", "Double")
        ])
        vlayer.updateFields()

        # Set Red Dot Marker Style
        sym = QgsMarkerSymbol.createSimple({
            "name": "circle",
            "color": "255,23,68,255",             # Solid bright red
            "outline_color": "255,255,255,255",   # White outline
            "outline_width": "0.8",
            "size": str(self._dot_size_px),
            "size_unit": "Pixel"
        })
        vlayer.setRenderer(QgsSingleSymbolRenderer(sym))
        QgsProject.instance().addMapLayer(vlayer)
        self.points_layer = vlayer

        # Ensure newly created points layer is rendered on top of both sub-canvases
        for canvas in (self.left_canvas, self.right_canvas):
            c_layers = canvas.layers()
            if vlayer not in c_layers:
                c_layers.insert(0, vlayer)
                canvas.setLayers(c_layers)
                canvas.refresh()

        return vlayer

    def _on_canvas_clicked(self, point: QgsPointXY, source_pane: str):
        """Drops a persistent red dot marker when clicking on either pane."""
        if self._current_mode != "point":
            return

        pts_layer = self._get_or_create_points_layer()
        if not pts_layer:
            return

        source_canvas = self.left_canvas if source_pane == "left" else self.right_canvas
        source_crs = source_canvas.mapSettings().destinationCrs()
        layer_crs = pts_layer.crs()

        # Reproject point to points layer CRS if necessary
        target_pt = point
        if source_crs.isValid() and layer_crs.isValid() and source_crs != layer_crs:
            try:
                tr = QgsCoordinateTransform(source_crs, layer_crs, QgsProject.instance())
                target_pt = tr.transform(point)
            except Exception:
                pass

        # Add feature to memory vector layer
        feat = QgsFeature(pts_layer.fields())
        feat.setGeometry(QgsGeometry.fromPointXY(target_pt))
        feat.setAttribute("id", pts_layer.featureCount() + 1)
        feat.setAttribute("geo_x", target_pt.x())
        feat.setAttribute("geo_y", target_pt.y())

        pts_layer.dataProvider().addFeatures([feat])
        pts_layer.updateExtents()
        pts_layer.triggerRepaint()

        # Refresh all 3 canvases so the dot appears simultaneously everywhere!
        self.left_canvas.refresh()
        self.right_canvas.refresh()
        self.main_qgis_canvas.refresh()

    def _on_clear_dots_clicked(self):
        """Clears all placed red dot markers."""
        pts_layer = self._get_existing_points_layer()
        if pts_layer:
            fids = [f.id() for f in pts_layer.getFeatures()]
            pts_layer.dataProvider().deleteFeatures(fids)
            pts_layer.updateExtents()
            pts_layer.triggerRepaint()
            self.left_canvas.refresh()
            self.right_canvas.refresh()
            self.main_qgis_canvas.refresh()

    def _on_dot_size_changed(self, val):
        """Dynamically adjusts red dot brush/marker size."""
        self._dot_size_px = val
        pts_layer = self._get_existing_points_layer()
        if pts_layer:
            sym = QgsMarkerSymbol.createSimple({
                "name": "circle",
                "color": "255,23,68,255",
                "outline_color": "255,255,255,255",
                "outline_width": "0.8",
                "size": str(val),
                "size_unit": "Pixel"
            })
            pts_layer.setRenderer(QgsSingleSymbolRenderer(sym))
            pts_layer.triggerRepaint()
            self.left_canvas.refresh()
            self.right_canvas.refresh()
            self.main_qgis_canvas.refresh()

    def _on_mode_changed(self):
        """Toggles between Pan mode and Drop Red Dot mode."""
        if self.rb_mode_point.isChecked():
            self._current_mode = "point"
            self.left_canvas.setMapTool(self.left_point_tool)
            self.right_canvas.setMapTool(self.right_point_tool)
        else:
            self._current_mode = "pan"
            self.left_canvas.setMapTool(self.left_pan_tool)
            self.right_canvas.setMapTool(self.right_pan_tool)

        # Enforce CrossCursor
        self.left_canvas.setCursor(QCursor(Qt.CrossCursor))
        self.right_canvas.setCursor(QCursor(Qt.CrossCursor))

    # ── Extent & Fit Management (No Blank Screen) ───────────────────────────

    def fit_both_canvases(self):
        """Fits both panes to their respective data extents and syncs them."""
        self._fit_left_canvas()
        self._fit_right_canvas()
        if self.sync_extent_enabled:
            self._on_left_extents_changed()

    def sync_from_main_qgis_canvas(self):
        """Aligns both left and right canvases to the main QGIS map canvas extent."""
        try:
            main_crs = self.main_qgis_canvas.mapSettings().destinationCrs()
            main_extent = self.main_qgis_canvas.extent()
            main_center = self.main_qgis_canvas.center()
            main_scale = self.main_qgis_canvas.scale()

            if main_extent.isEmpty():
                self.fit_both_canvases()
                return

            for canvas in (self.left_canvas, self.right_canvas):
                c_crs = canvas.mapSettings().destinationCrs()
                target_center = main_center
                if main_crs.isValid() and c_crs.isValid() and main_crs != c_crs:
                    tr = QgsCoordinateTransform(main_crs, c_crs, QgsProject.instance())
                    target_center = tr.transform(main_center)
                canvas.setCenter(target_center)
                canvas.zoomScale(main_scale)
                canvas.refresh()
        except Exception:
            self.fit_both_canvases()

    def _fit_left_canvas(self):
        mode = self.combo_left_layer.currentData()
        proj = QgsProject.instance()
        if mode and mode != "mirror":
            layer = proj.mapLayer(mode)
            if layer and layer.isValid() and not layer.extent().isEmpty():
                self.left_canvas.setExtent(layer.extent())
        else:
            if not self.main_qgis_canvas.extent().isEmpty():
                self.left_canvas.setExtent(self.main_qgis_canvas.extent())
            else:
                self.left_canvas.zoomToFullExtent()
        self.left_canvas.refresh()

    def _fit_right_canvas(self):
        mode = self.combo_right_layer.currentData()
        proj = QgsProject.instance()
        if mode and mode != "mirror":
            layer = proj.mapLayer(mode)
            if layer and layer.isValid() and not layer.extent().isEmpty():
                self.right_canvas.setExtent(layer.extent())
        else:
            if not self.main_qgis_canvas.extent().isEmpty():
                self.right_canvas.setExtent(self.main_qgis_canvas.extent())
            else:
                self.right_canvas.zoomToFullExtent()
        self.right_canvas.refresh()

    def _on_left_extents_changed(self):
        if not self.sync_extent_enabled or self._is_syncing:
            return
        self._is_syncing = True
        try:
            left_crs = self.left_canvas.mapSettings().destinationCrs()
            right_crs = self.right_canvas.mapSettings().destinationCrs()

            center_pt = self.left_canvas.center()
            if left_crs.isValid() and right_crs.isValid() and left_crs != right_crs:
                tr = QgsCoordinateTransform(left_crs, right_crs, QgsProject.instance())
                center_pt = tr.transform(center_pt)

            self.right_canvas.setCenter(center_pt)
            self.right_canvas.zoomScale(self.left_canvas.scale())
            self.right_canvas.refresh()
        except Exception:
            pass
        finally:
            self._is_syncing = False

    def _on_right_extents_changed(self):
        if not self.sync_extent_enabled or self._is_syncing:
            return
        self._is_syncing = True
        try:
            left_crs = self.left_canvas.mapSettings().destinationCrs()
            right_crs = self.right_canvas.mapSettings().destinationCrs()

            center_pt = self.right_canvas.center()
            if left_crs.isValid() and right_crs.isValid() and left_crs != right_crs:
                tr = QgsCoordinateTransform(right_crs, left_crs, QgsProject.instance())
                center_pt = tr.transform(center_pt)

            self.left_canvas.setCenter(center_pt)
            self.left_canvas.zoomScale(self.right_canvas.scale())
            self.left_canvas.refresh()
        except Exception:
            pass
        finally:
            self._is_syncing = False

    # ── Mouse Cursor Tracking (Crosshair) ───────────────────────────────────

    def _update_coord_readout(self, point: QgsPointXY, crs) -> None:
        try:
            is_geo = bool(crs.isGeographic()) if crs is not None and crs.isValid() else False
            self.lbl_coord_readout.setText("Coordinates: " + format_lonlat(point.x(), point.y(), is_geo))
        except Exception:
            self.lbl_coord_readout.setText("Coordinates: --")

    def _pane_layer(self, pane: str):
        """The raster a pane shows: its chosen layer, or the top visible raster in mirror mode."""
        combo = self.combo_left_layer if pane == "left" else self.combo_right_layer
        proj = QgsProject.instance()
        mode = combo.currentData()
        if mode and mode != "mirror":
            lyr = proj.mapLayer(mode)
            return lyr if isinstance(lyr, QgsRasterLayer) else None
        root = proj.layerTreeRoot()
        for node in root.findLayers():
            lyr = node.layer()
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and node.isVisible():
                return lyr
        return None

    def _value_text(self, layer, point: QgsPointXY, point_crs) -> str:
        """Pixel value(s) of ``layer`` at ``point`` (given in ``point_crs``), as short text."""
        if layer is None:
            return "--"
        try:
            pt = point
            if point_crs.isValid() and layer.crs().isValid() and point_crs != layer.crs():
                pt = QgsCoordinateTransform(point_crs, layer.crs(), QgsProject.instance()).transform(point)
            if not layer.extent().contains(pt):
                return "outside"
            res = layer.dataProvider().identify(pt, QgsRaster.IdentifyFormatValue)
            vals = res.results() if res is not None and res.isValid() else {}
            if not vals:
                return "--"
            out = []
            for band in sorted(vals):
                v = vals[band]
                if v is None:
                    out.append("nodata")
                elif isinstance(v, float):
                    out.append("{:.2f}".format(v) if abs(v) < 1e6 else "{:.3g}".format(v))
                else:
                    out.append(str(v))
            return ", ".join(out[:4]) + (" ..." if len(out) > 4 else "")
        except Exception:
            return "--"

    def _update_value_readout(self, point: QgsPointXY, point_crs) -> None:
        try:
            self.lbl_left_value.setText("Left: " + self._value_text(self._pane_layer("left"), point, point_crs))
            self.lbl_right_value.setText("Right: " + self._value_text(self._pane_layer("right"), point, point_crs))
        except Exception:
            pass

    def _on_left_mouse_move(self, point: QgsPointXY):
        self._update_coord_readout(point, self.left_canvas.mapSettings().destinationCrs())
        self._update_value_readout(point, self.left_canvas.mapSettings().destinationCrs())
        if not self.sync_cursor_enabled:
            self.right_marker.hide()
            return
        try:
            left_crs = self.left_canvas.mapSettings().destinationCrs()
            right_crs = self.right_canvas.mapSettings().destinationCrs()

            target_pt = point
            if left_crs.isValid() and right_crs.isValid() and left_crs != right_crs:
                tr = QgsCoordinateTransform(left_crs, right_crs, QgsProject.instance())
                target_pt = tr.transform(point)

            self.right_marker.setCenter(target_pt)
            self.right_marker.show()
            self.left_marker.hide()
        except Exception:
            self.right_marker.hide()

    def _on_right_mouse_move(self, point: QgsPointXY):
        self._update_coord_readout(point, self.right_canvas.mapSettings().destinationCrs())
        self._update_value_readout(point, self.right_canvas.mapSettings().destinationCrs())
        if not self.sync_cursor_enabled:
            self.left_marker.hide()
            return
        try:
            left_crs = self.left_canvas.mapSettings().destinationCrs()
            right_crs = self.right_canvas.mapSettings().destinationCrs()

            target_pt = point
            if left_crs.isValid() and right_crs.isValid() and left_crs != right_crs:
                tr = QgsCoordinateTransform(right_crs, left_crs, QgsProject.instance())
                target_pt = tr.transform(point)

            self.left_marker.setCenter(target_pt)
            self.left_marker.show()
            self.right_marker.hide()
        except Exception:
            self.left_marker.hide()

    def _on_mouse_leave_canvases(self):
        if self.left_marker:
            self.left_marker.hide()
        if self.right_marker:
            self.right_marker.hide()

    # ── Layer Management ────────────────────────────────────────────────────

    def refresh_layer_lists(self):
        """Populates both left and right layer selector dropdowns."""
        self.combo_left_layer.blockSignals(True)
        self.combo_right_layer.blockSignals(True)

        prev_left = self.combo_left_layer.currentData()
        prev_right = self.combo_right_layer.currentData()

        self.combo_left_layer.clear()
        self.combo_right_layer.clear()

        self.combo_left_layer.addItem("All Visible Project Layers", "mirror")
        self.combo_right_layer.addItem("All Visible Project Layers", "mirror")

        layers = []
        for lyr in QgsProject.instance().mapLayers().values():
            try:
                if lyr and lyr.isValid() and lyr.name() != self.LAYER_POINTS_NAME:
                    layers.append(lyr)
            except (RuntimeError, ReferenceError):
                continue

        for layer in layers:
            try:
                self.combo_left_layer.addItem(f"{layer.name()}", layer.id())
                self.combo_right_layer.addItem(f"{layer.name()}", layer.id())
            except (RuntimeError, ReferenceError):
                continue

        # Select first layer for Left, second for Right (or fallback to top layer)
        if prev_left:
            idx = self.combo_left_layer.findData(prev_left)
            self.combo_left_layer.setCurrentIndex(idx if idx >= 0 else 1 if len(layers) > 0 else 0)
        else:
            self.combo_left_layer.setCurrentIndex(1 if len(layers) > 0 else 0)

        if prev_right:
            idx = self.combo_right_layer.findData(prev_right)
            self.combo_right_layer.setCurrentIndex(idx if idx >= 0 else (2 if len(layers) > 1 else (1 if len(layers) > 0 else 0)))
        else:
            self.combo_right_layer.setCurrentIndex(2 if len(layers) > 1 else (1 if len(layers) > 0 else 0))

        self.combo_left_layer.blockSignals(False)
        self.combo_right_layer.blockSignals(False)

        self._on_left_layer_changed()
        self._on_right_layer_changed()

    def _on_left_layer_changed(self):
        mode = self.combo_left_layer.currentData()
        proj = QgsProject.instance()
        canvas_layers = []

        if mode == "mirror" or not mode:
            canvas_layers = [lyr for lyr in self.main_qgis_canvas.layers()]
            self.lbl_left_title.setText("<b>Left Pane: All Visible Project Layers</b>")
            self.left_canvas.setDestinationCrs(self.main_qgis_canvas.mapSettings().destinationCrs())
        else:
            try:
                layer = proj.mapLayer(mode)
                if layer and layer.isValid():
                    canvas_layers = [layer]
                    if layer.crs().isValid():
                        self.left_canvas.setDestinationCrs(layer.crs())
                    self.lbl_left_title.setText(f"<b>Left Pane: {layer.name()}</b>")
            except (RuntimeError, ReferenceError):
                layer = None

        # Include the marker dots layer on top only if it actually exists/has been created
        pts_layer = self._get_existing_points_layer()
        if pts_layer and pts_layer not in canvas_layers:
            canvas_layers.insert(0, pts_layer)

        self.left_canvas.setLayers(canvas_layers)
        self.left_canvas.setCursor(QCursor(Qt.CrossCursor))
        self.left_canvas.refresh()

    def _on_right_layer_changed(self):
        mode = self.combo_right_layer.currentData()
        proj = QgsProject.instance()
        canvas_layers = []

        if mode == "mirror" or not mode:
            canvas_layers = [lyr for lyr in self.main_qgis_canvas.layers()]
            self.lbl_right_title.setText("<b>Right Pane: All Visible Project Layers</b>")
            self.right_canvas.setDestinationCrs(self.main_qgis_canvas.mapSettings().destinationCrs())
        else:
            try:
                layer = proj.mapLayer(mode)
                if layer and layer.isValid():
                    canvas_layers = [layer]
                    if layer.crs().isValid():
                        self.right_canvas.setDestinationCrs(layer.crs())
                    self.lbl_right_title.setText(f"<b>Right Pane: {layer.name()}</b>")
            except (RuntimeError, ReferenceError):
                layer = None

        # Include the marker dots layer on top only if it actually exists/has been created
        pts_layer = self._get_existing_points_layer()
        if pts_layer and pts_layer not in canvas_layers:
            canvas_layers.insert(0, pts_layer)

        self.right_canvas.setLayers(canvas_layers)
        self.right_canvas.setCursor(QCursor(Qt.CrossCursor))
        self.right_canvas.refresh()

    # ── Controls ────────────────────────────────────────────────────────────

    def _on_sync_extent_toggled(self, checked):
        self.sync_extent_enabled = checked
        if checked:
            self._on_left_extents_changed()

    def _on_sync_cursor_toggled(self, checked):
        self.sync_cursor_enabled = checked
        if not checked:
            self._on_mouse_leave_canvases()

    def _on_color_changed(self):
        color = self.combo_color.currentData()
        if isinstance(color, QColor):
            self._marker_color = color
            if self.left_marker:
                self.left_marker.setColor(color)
            if self.right_marker:
                self.right_marker.setColor(color)

    # ── Cleanup ─────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        self._on_mouse_leave_canvases()
        self.closed.emit()
        super().closeEvent(event)

    def cleanup(self):
        self._disconnect_signals()
        self._on_mouse_leave_canvases()
        if self.left_marker:
            try:
                self.left_canvas.scene().removeItem(self.left_marker)
            except Exception:
                pass
            self.left_marker = None
        if self.right_marker:
            try:
                self.right_canvas.scene().removeItem(self.right_marker)
            except Exception:
                pass
            self.right_marker = None
