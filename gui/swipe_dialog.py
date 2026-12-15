"""
TIPS Multi-Layer Interactive Swipe Comparison Tool
==================================================
Real-paper curtain swipe comparison tool supporting up to 3 stacked layers
with smooth horizontal and vertical slider cutting, stack ordering management,
interactive on-canvas line dragging, and synchronized map navigation.
"""

from __future__ import annotations

import os
import sys
from typing import Optional, List, Tuple

from qgis.PyQt.QtCore import Qt, QRectF, QPointF, QRect, QPoint, QTimer, pyqtSignal
from qgis.PyQt.QtGui import (
    QPainter, QColor, QPen, QBrush, QImage, QPainterPath, QCursor, QFont,
    QLinearGradient
)
from qgis.PyQt.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QSlider, QRadioButton, QButtonGroup, QFrame, QSplitter,
    QCheckBox, QListWidget, QListWidgetItem, QSizePolicy, QMessageBox
)
from qgis.core import (
    QgsProject,
    QgsRasterLayer,
    QgsMapLayer,
    QgsRectangle,
    QgsMapSettings,
    QgsMapRendererParallelJob,
    QgsCoordinateTransform,
)

try:
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE, ACCENT_BUTTON_STYLE, COMBOBOX_STYLE, LIST_WIDGET_STYLE, GLOBAL_QSS
    from .icons import get_icon
except (ImportError, ValueError):
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE, ACCENT_BUTTON_STYLE, COMBOBOX_STYLE, LIST_WIDGET_STYLE, GLOBAL_QSS
    from gui.icons import get_icon


class SwipeViewport(QWidget):
    """
    High-performance QPainter viewport that renders up to 3 layers with
    paper-like curtain clipping and interactive draggable divider lines.
    """
    extent_changed = pyqtSignal(QgsRectangle)
    divider_moved = pyqtSignal(int, float)  # (divider_idx 1 or 2, fraction 0.0..1.0)

    def __init__(self, iface=None, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._layers: List[QgsMapLayer] = []
        self._layer_images: List[Optional[QImage]] = [None, None, None]
        self._is_rendering: bool = False

        self._extent: Optional[QgsRectangle] = None
        self._orientation: str = "horizontal"  # "horizontal" or "vertical"

        # Divider positions as fractions [0.0 .. 1.0]
        self._pos1: float = 0.50  # Between Layer 0 (Top) and Layer 1 (Middle)
        self._pos2: float = 0.75  # Between Layer 1 (Middle) and Layer 2 (Bottom)

        # Mouse interaction state
        self._dragging_divider: int = 0  # 0: None, 1: Divider 1, 2: Divider 2
        self._is_panning: bool = False
        self._pan_start_pos: QPoint = QPoint()
        self._pan_start_extent: Optional[QgsRectangle] = None

        # Off-screen re-renders are debounced: rapid bursts of calls (e.g. every
        # mouseMoveEvent while panning) are coalesced into one render shortly
        # after the burst settles, instead of blocking the UI thread on a
        # synchronous QgsMapRendererParallelJob for every pixel of movement.
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._do_refresh_render)

    def set_layers(self, layers: List[QgsMapLayer]):
        self._layers = layers[:3]
        self.refresh_render()

    def set_extent(self, extent: QgsRectangle):
        self._extent = QgsRectangle(extent)
        self.refresh_render()

    def set_orientation(self, orientation: str):
        self._orientation = orientation
        self.update()

    def set_divider_positions(self, pos1: float, pos2: float):
        self._pos1 = max(0.0, min(1.0, float(pos1)))
        self._pos2 = max(self._pos1, min(1.0, float(pos2)))
        self.update()

    def _get_dest_crs(self):
        """Resolves target CRS from map canvas or project."""
        if self.iface and hasattr(self.iface, "mapCanvas") and self.iface.mapCanvas() is not None:
            canvas_crs = self.iface.mapCanvas().mapSettings().destinationCrs()
            if canvas_crs and canvas_crs.isValid():
                return canvas_crs
        proj_crs = QgsProject.instance().crs()
        if proj_crs and proj_crs.isValid():
            return proj_crs
        for lyr in self._layers:
            if lyr and lyr.isValid() and lyr.crs().isValid():
                return lyr.crs()
        return QgsProject.instance().crs()

    def refresh_render(self):
        """Schedules an off-screen re-render a few milliseconds from now,
        coalescing bursts of rapid calls into a single render (see __init__)."""
        self._render_timer.start(30)

    def _do_refresh_render(self):
        """Renders each layer off-screen at current viewport size."""
        if not self._layers or self.width() <= 10 or self.height() <= 10:
            return

        w, h = self.width(), self.height()
        dest_crs = self._get_dest_crs()

        if not self._extent or self._extent.isEmpty():
            # If canvas extent is available, start from it
            if self.iface and hasattr(self.iface, "mapCanvas") and self.iface.mapCanvas() is not None:
                ce = self.iface.mapCanvas().extent()
                if ce and not ce.isEmpty():
                    self._extent = QgsRectangle(ce)

            if not self._extent or self._extent.isEmpty():
                rect = QgsRectangle()
                for lyr in self._layers:
                    if lyr and lyr.isValid():
                        try:
                            if lyr.crs().isValid() and dest_crs.isValid() and lyr.crs() != dest_crs:
                                ct = QgsCoordinateTransform(lyr.crs(), dest_crs, QgsProject.instance().transformContext())
                                lyr_rect = ct.transformBoundingBox(lyr.extent())
                            else:
                                lyr_rect = lyr.extent()
                            if not lyr_rect.isEmpty():
                                if rect.isEmpty():
                                    rect = QgsRectangle(lyr_rect)
                                else:
                                    rect.combineExtentWith(lyr_rect)
                        except Exception:
                            pass
                self._extent = rect if not rect.isEmpty() else QgsRectangle(0, 0, 1, 1)

        self._layer_images = [None, None, None]

        for i, lyr in enumerate(self._layers):
            if not lyr or not lyr.isValid():
                continue
            settings = QgsMapSettings()
            settings.setLayers([lyr])
            settings.setExtent(self._extent)
            settings.setOutputSize(self.size())
            settings.setOutputImageFormat(QImage.Format_ARGB32_Premultiplied)
            settings.setBackgroundColor(QColor(0, 0, 0, 0))
            settings.setDestinationCrs(dest_crs)
            settings.setTransformContext(QgsProject.instance().transformContext())

            job = QgsMapRendererParallelJob(settings)
            job.start()
            job.waitForFinished()
            self._layer_images[i] = job.renderedImage().copy()

        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_render()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        W = self.width()
        H = self.height()

        # Dark background
        painter.fillRect(0, 0, W, H, QColor(15, 23, 42))

        valid_imgs = [(idx, img) for idx, img in enumerate(self._layer_images) if img is not None]
        num_layers = len(valid_imgs)

        if num_layers == 0:
            painter.setPen(QColor(148, 163, 184))
            painter.setFont(QFont("Arial", 12, QFont.Normal))
            painter.drawText(self.rect(), Qt.AlignCenter, "No Active Layers Loaded.\nSelect up to 3 layers from the stack.")
            return

        # ── Rendering Layer Stacks with Paper-Like Clipping ────────────────
        if num_layers == 1:
            painter.drawImage(0, 0, valid_imgs[0][1])

        elif num_layers == 2:
            # Layer 1 (Underneath) covers full canvas
            painter.drawImage(0, 0, valid_imgs[1][1])

            # Layer 0 (Top) clipped to divider line
            painter.save()
            if self._orientation == "horizontal":
                clip_w = int(W * self._pos1)
                painter.setClipRect(0, 0, clip_w, H)
            else:
                clip_h = int(H * self._pos1)
                painter.setClipRect(0, 0, W, clip_h)
            painter.drawImage(0, 0, valid_imgs[0][1])
            painter.restore()

            # Draw Divider 1
            self._draw_divider(painter, self._pos1, "1", W, H)

        elif num_layers >= 3:
            # Layer 2 (Bottom layer): covers entire canvas
            painter.drawImage(0, 0, valid_imgs[2][1])

            # Layer 1 (Middle layer): clipped from 0 to pos2
            painter.save()
            if self._orientation == "horizontal":
                clip_w = int(W * self._pos2)
                painter.setClipRect(0, 0, clip_w, H)
            else:
                clip_h = int(H * self._pos2)
                painter.setClipRect(0, 0, W, clip_h)
            painter.drawImage(0, 0, valid_imgs[1][1])
            painter.restore()

            # Layer 0 (Top layer): clipped from 0 to pos1
            painter.save()
            if self._orientation == "horizontal":
                clip_w = int(W * self._pos1)
                painter.setClipRect(0, 0, clip_w, H)
            else:
                clip_h = int(H * self._pos1)
                painter.setClipRect(0, 0, W, clip_h)
            painter.drawImage(0, 0, valid_imgs[0][1])
            painter.restore()

            # Draw both Dividers
            self._draw_divider(painter, self._pos2, "2", W, H, color=QColor(245, 158, 11))
            self._draw_divider(painter, self._pos1, "1", W, H, color=QColor(179, 157, 255))

    def _draw_divider(self, painter: QPainter, pos_frac: float, label: str, W: int, H: int, color: QColor = QColor(179, 157, 255)):
        """Draws a paper-edge curtain divider line with grab handle."""
        painter.save()

        if self._orientation == "horizontal":
            x = int(W * pos_frac)

            # Drop shadow
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 80))
            painter.drawRect(x + 2, 0, 3, H)

            # Pure crisp line
            painter.setPen(QPen(color, 2, Qt.SolidLine))
            painter.drawLine(x, 0, x, H)

            # Center grab handle
            cy = H // 2
            handle_rect = QRect(x - 14, cy - 14, 28, 28)
            painter.setBrush(color)
            painter.setPen(QPen(Qt.white, 2))
            painter.drawEllipse(handle_rect)

            painter.setPen(QColor(15, 23, 42))
            painter.setFont(QFont("Arial", 9, QFont.Normal))
            painter.drawText(handle_rect, Qt.AlignCenter, label)

        else:
            y = int(H * pos_frac)

            # Drop shadow
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 80))
            painter.drawRect(0, y + 2, W, 3)

            # Pure crisp line
            painter.setPen(QPen(color, 2, Qt.SolidLine))
            painter.drawLine(0, y, W, y)

            # Center grab handle
            cx = W // 2
            handle_rect = QRect(cx - 14, y - 14, 28, 28)
            painter.setBrush(color)
            painter.setPen(QPen(Qt.white, 2))
            painter.drawEllipse(handle_rect)

            painter.setPen(QColor(15, 23, 42))
            painter.setFont(QFont("Arial", 9, QFont.Normal))
            painter.drawText(handle_rect, Qt.AlignCenter, label)

        painter.restore()

    # ── Interactive Mouse Handlers ─────────────────────────────────────────

    def mousePressEvent(self, event):
        pos = event.pos()
        W, H = self.width(), self.height()

        # Check if clicking near dividers
        if len([img for img in self._layer_images if img is not None]) >= 2:
            hit_tol = 12
            if self._orientation == "horizontal":
                x1 = int(W * self._pos1)
                x2 = int(W * self._pos2)
                if abs(pos.x() - x1) <= hit_tol:
                    self._dragging_divider = 1
                    return
                if len(self._layers) >= 3 and abs(pos.x() - x2) <= hit_tol:
                    self._dragging_divider = 2
                    return
            else:
                y1 = int(H * self._pos1)
                y2 = int(H * self._pos2)
                if abs(pos.y() - y1) <= hit_tol:
                    self._dragging_divider = 1
                    return
                if len(self._layers) >= 3 and abs(pos.y() - y2) <= hit_tol:
                    self._dragging_divider = 2
                    return

        # Otherwise Pan navigation
        if event.button() in (Qt.LeftButton, Qt.RightButton, Qt.MidButton):
            self._is_panning = True
            self._pan_start_pos = pos
            self._pan_start_extent = QgsRectangle(self._extent) if self._extent else None
            self.setCursor(QCursor(Qt.ClosedHandCursor))

    def mouseMoveEvent(self, event):
        pos = event.pos()
        W, H = self.width(), self.height()

        if self._dragging_divider > 0:
            if self._orientation == "horizontal":
                frac = max(0.02, min(0.98, pos.x() / float(W)))
            else:
                frac = max(0.02, min(0.98, pos.y() / float(H)))

            if self._dragging_divider == 1:
                self._pos1 = frac
                if self._pos1 > self._pos2:
                    self._pos2 = self._pos1
                self.divider_moved.emit(1, self._pos1)
            elif self._dragging_divider == 2:
                self._pos2 = frac
                if self._pos2 < self._pos1:
                    self._pos1 = self._pos2
                self.divider_moved.emit(2, self._pos2)
            self.update()
            return

        if self._is_panning and self._pan_start_extent and self._extent:
            dx = pos.x() - self._pan_start_pos.x()
            dy = pos.y() - self._pan_start_pos.y()

            res_x = self._pan_start_extent.width() / float(W)
            res_y = self._pan_start_extent.height() / float(H)

            geo_dx = dx * res_x
            geo_dy = dy * res_y

            new_extent = QgsRectangle(
                self._pan_start_extent.xMinimum() - geo_dx,
                self._pan_start_extent.yMinimum() + geo_dy,
                self._pan_start_extent.xMaximum() - geo_dx,
                self._pan_start_extent.yMaximum() + geo_dy,
            )
            self._extent = new_extent
            self.refresh_render()
            self.extent_changed.emit(self._extent)
            return

        # Cursor update based on proximity to dividers
        hit_tol = 10
        if self._orientation == "horizontal":
            x1 = int(W * self._pos1)
            x2 = int(W * self._pos2)
            if abs(pos.x() - x1) <= hit_tol or (len(self._layers) >= 3 and abs(pos.x() - x2) <= hit_tol):
                self.setCursor(QCursor(Qt.SizeHorCursor))
            else:
                self.setCursor(QCursor(Qt.OpenHandCursor))
        else:
            y1 = int(H * self._pos1)
            y2 = int(H * self._pos2)
            if abs(pos.y() - y1) <= hit_tol or (len(self._layers) >= 3 and abs(pos.y() - y2) <= hit_tol):
                self.setCursor(QCursor(Qt.SizeVerCursor))
            else:
                self.setCursor(QCursor(Qt.OpenHandCursor))

    def mouseReleaseEvent(self, event):
        self._dragging_divider = 0
        if self._is_panning:
            self._is_panning = False
            self.setCursor(QCursor(Qt.OpenHandCursor))

    def wheelEvent(self, event):
        """Zoom in / out on cursor position."""
        if not self._extent:
            return

        zoom_factor = 0.8 if event.angleDelta().y() > 0 else 1.25

        cx = self._extent.center().x()
        cy = self._extent.center().y()
        w = self._extent.width() * zoom_factor
        h = self._extent.height() * zoom_factor

        self._extent = QgsRectangle(cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
        self.refresh_render()
        self.extent_changed.emit(self._extent)


class MultiLayerSwipeDialog(QDialog):
    """
    Independent popup window with interactive curtain swipe sliders and stack manager.
    """
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.setWindowTitle("TIPS Multi-Layer Swipe Tool")
        self.resize(1020, 720)
        self.setStyleSheet(GLOBAL_QSS)

        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(8)

        # ── Left Control Sidebar ───────────────────────────────────────────
        sidebar = QWidget(self)
        sidebar.setFixedWidth(300)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(8)

        # Title / Header
        title_lbl = QLabel("Multi-Layer Swipe Tool", sidebar)
        title_lbl.setStyleSheet("font-size: 14px; font-weight: normal; color: #FFFFFF; background: transparent;")
        desc_lbl = QLabel("Interactive curtain swipe for up to 3 layers with real-time cutting.", sidebar)
        desc_lbl.setStyleSheet("font-size: 13px; color: #CBD5E1; background: transparent;")
        desc_lbl.setWordWrap(True)
        side_layout.addWidget(title_lbl)
        side_layout.addWidget(desc_lbl)

        # ── 1. Layer Stack Management ──
        stack_frame = QFrame(sidebar)
        stack_frame.setObjectName("StackFrame")
        stack_frame.setStyleSheet("QFrame#StackFrame { background: #1A1B1F; border: 1px solid #26272E; border-radius: 6px; padding: 6px; }")
        sf_layout = QVBoxLayout(stack_frame)
        sf_layout.setContentsMargins(6, 6, 6, 6)
        sf_layout.setSpacing(6)

        lbl_stack = QLabel("LAYER STACK (TOP TO BOTTOM):", stack_frame)
        lbl_stack.setStyleSheet("font-size: 11px; font-weight: normal; color: #FFFFFF;  background: transparent;")
        sf_layout.addWidget(lbl_stack)

        self.list_layers = QListWidget(stack_frame)
        self.list_layers.setFixedHeight(120)
        self.list_layers.setStyleSheet(LIST_WIDGET_STYLE)
        sf_layout.addWidget(self.list_layers)

        order_btns = QHBoxLayout()
        order_btns.setSpacing(4)
        self.btn_up = QPushButton(get_icon("arrow-up"), "Move Up", stack_frame)
        self.btn_up.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_up.clicked.connect(self._move_layer_up)
        self.btn_down = QPushButton(get_icon("arrow-down"), "Move Down", stack_frame)
        self.btn_down.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_down.clicked.connect(self._move_layer_down)
        self.btn_remove = QPushButton("Remove", stack_frame)
        self.btn_remove.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_remove.clicked.connect(self._remove_layer)
        order_btns.addWidget(self.btn_up)
        order_btns.addWidget(self.btn_down)
        order_btns.addWidget(self.btn_remove)
        sf_layout.addLayout(order_btns)

        # Add Layer Dropdown
        add_row = QHBoxLayout()
        add_row.setSpacing(4)
        self.combo_add_layer = QComboBox(stack_frame)
        self.combo_add_layer.setStyleSheet(COMBOBOX_STYLE)
        self.combo_add_layer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.btn_add = QPushButton("Add Layer", stack_frame)
        self.btn_add.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_add.clicked.connect(self._add_selected_layer)
        add_row.addWidget(self.combo_add_layer, 1)
        add_row.addWidget(self.btn_add)
        sf_layout.addLayout(add_row)

        side_layout.addWidget(stack_frame)

        # ── 2. Swipe Direction ──
        dir_frame = QFrame(sidebar)
        dir_frame.setObjectName("DirFrame")
        dir_frame.setStyleSheet("QFrame#DirFrame { background: #1A1B1F; border: 1px solid #26272E; border-radius: 6px; padding: 6px; }")
        df_layout = QVBoxLayout(dir_frame)
        df_layout.setContentsMargins(6, 6, 6, 6)
        df_layout.setSpacing(4)

        lbl_dir = QLabel("SWIPE ORIENTATION:", dir_frame)
        lbl_dir.setStyleSheet("font-size: 11px; font-weight: normal; color: #FFFFFF; background: transparent;")
        df_layout.addWidget(lbl_dir)

        dir_btns = QHBoxLayout()
        self.rb_horizontal = QRadioButton("Horizontal (left-right)", dir_frame)
        self.rb_horizontal.setChecked(True)
        self.rb_vertical = QRadioButton("Vertical (up-down)", dir_frame)
        self.bg_dir = QButtonGroup(dir_frame)
        self.bg_dir.addButton(self.rb_horizontal, 0)
        self.bg_dir.addButton(self.rb_vertical, 1)
        self.bg_dir.buttonClicked.connect(self._on_orientation_changed)
        dir_btns.addWidget(self.rb_horizontal)
        dir_btns.addWidget(self.rb_vertical)
        df_layout.addLayout(dir_btns)
        side_layout.addWidget(dir_frame)

        # ── 3. Sliders ──
        slider_frame = QFrame(sidebar)
        slider_frame.setObjectName("SliderFrame")
        slider_frame.setStyleSheet("QFrame#SliderFrame { background: #1A1B1F; border: 1px solid #26272E; border-radius: 6px; padding: 6px; }")
        slf_layout = QVBoxLayout(slider_frame)
        slf_layout.setContentsMargins(6, 6, 6, 6)
        slf_layout.setSpacing(6)

        lbl_s1 = QLabel("Divider 1 (Layer 1 / Layer 2):", slider_frame)
        lbl_s1.setStyleSheet("font-size: 13px; font-weight: normal; color: #B39DFF; background: transparent;")
        self.slider1 = QSlider(Qt.Horizontal, slider_frame)
        self.slider1.setRange(0, 100)
        self.slider1.setValue(50)
        self.slider1.valueChanged.connect(self._on_slider_changed)
        slf_layout.addWidget(lbl_s1)
        slf_layout.addWidget(self.slider1)

        self.lbl_s2 = QLabel("Divider 2 (Layer 2 / Layer 3):", slider_frame)
        self.lbl_s2.setStyleSheet("font-size: 13px; font-weight: normal; color: #F2B33D; background: transparent;")
        self.slider2 = QSlider(Qt.Horizontal, slider_frame)
        self.slider2.setRange(0, 100)
        self.slider2.setValue(75)
        self.slider2.valueChanged.connect(self._on_slider_changed)
        slf_layout.addWidget(self.lbl_s2)
        slf_layout.addWidget(self.slider2)
        side_layout.addWidget(slider_frame)

        # ── 4. Map Sync & Reset ──
        nav_frame = QFrame(sidebar)
        nav_frame.setObjectName("NavFrame")
        nav_frame.setStyleSheet("QFrame#NavFrame { background: #1A1B1F; border: 1px solid #26272E; border-radius: 6px; padding: 6px; }")
        nf_layout = QVBoxLayout(nav_frame)
        nf_layout.setContentsMargins(6, 6, 6, 6)
        nf_layout.setSpacing(6)

        self.btn_sync_qgis = QPushButton("Sync Canvas Extent with QGIS", nav_frame)
        self.btn_sync_qgis.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_sync_qgis.clicked.connect(self._sync_with_qgis)
        nf_layout.addWidget(self.btn_sync_qgis)

        self.btn_fit_full = QPushButton("Zoom to Layers Extent", nav_frame)
        self.btn_fit_full.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.btn_fit_full.clicked.connect(self._fit_layers_extent)
        nf_layout.addWidget(self.btn_fit_full)

        side_layout.addWidget(nav_frame)
        side_layout.addStretch(1)

        main_layout.addWidget(sidebar)

        # ── Right Main Swipe Viewport ──────────────────────────────────────
        self.viewport = SwipeViewport(self.iface, self)
        self.viewport.divider_moved.connect(self._on_viewport_divider_moved)
        main_layout.addWidget(self.viewport, 1)

        self._populate_available_layers()
        self._sync_with_qgis()

    # ── Helpers & Events ───────────────────────────────────────────────────

    def _populate_available_layers(self):
        self.combo_add_layer.clear()
        for layer in QgsProject.instance().mapLayers().values():
            if layer and layer.isValid():
                self.combo_add_layer.addItem(layer.name(), layer.id())

    def _add_selected_layer(self):
        if self.list_layers.count() >= 3:
            QMessageBox.information(self, "Limit Reached", "Maximum of 3 layers can be active in the swipe tool at once.")
            return

        layer_id = self.combo_add_layer.currentData()
        if not layer_id:
            return

        layer = QgsProject.instance().mapLayer(layer_id)
        if not layer:
            return

        # Prevent duplicate entries in stack
        for i in range(self.list_layers.count()):
            if self.list_layers.item(i).data(Qt.UserRole) == layer_id:
                return

        item = QListWidgetItem(f"{self.list_layers.count() + 1}. {layer.name()}")
        item.setData(Qt.UserRole, layer_id)
        self.list_layers.addItem(item)
        self._update_viewport_stack()

    def _remove_layer(self):
        row = self.list_layers.currentRow()
        if row >= 0:
            self.list_layers.takeItem(row)
            self._renumber_items()
            self._update_viewport_stack()

    def _move_layer_up(self):
        row = self.list_layers.currentRow()
        if row > 0:
            item = self.list_layers.takeItem(row)
            self.list_layers.insertItem(row - 1, item)
            self.list_layers.setCurrentRow(row - 1)
            self._renumber_items()
            self._update_viewport_stack()

    def _move_layer_down(self):
        row = self.list_layers.currentRow()
        if row >= 0 and row < self.list_layers.count() - 1:
            item = self.list_layers.takeItem(row)
            self.list_layers.insertItem(row + 1, item)
            self.list_layers.setCurrentRow(row + 1)
            self._renumber_items()
            self._update_viewport_stack()

    def _renumber_items(self):
        for i in range(self.list_layers.count()):
            item = self.list_layers.item(i)
            layer_id = item.data(Qt.UserRole)
            layer = QgsProject.instance().mapLayer(layer_id)
            name = layer.name() if layer else "Layer"
            item.setText(f"{i + 1}. {name}")

    def _update_viewport_stack(self):
        layers = []
        for i in range(self.list_layers.count()):
            layer_id = self.list_layers.item(i).data(Qt.UserRole)
            layer = QgsProject.instance().mapLayer(layer_id)
            if layer and layer.isValid():
                layers.append(layer)

        self.lbl_s2.setVisible(len(layers) >= 3)
        self.slider2.setVisible(len(layers) >= 3)

        self.viewport.set_layers(layers)

    def _on_orientation_changed(self):
        orient = "horizontal" if self.rb_horizontal.isChecked() else "vertical"
        self.viewport.set_orientation(orient)

    def _on_slider_changed(self):
        p1 = self.slider1.value() / 100.0
        p2 = self.slider2.value() / 100.0
        if p1 > p2:
            self.slider2.setValue(int(p1 * 100))
            p2 = p1
        self.viewport.set_divider_positions(p1, p2)

    def _on_viewport_divider_moved(self, idx: int, frac: float):
        if idx == 1:
            self.slider1.blockSignals(True)
            self.slider1.setValue(int(frac * 100))
            self.slider1.blockSignals(False)
        elif idx == 2:
            self.slider2.blockSignals(True)
            self.slider2.setValue(int(frac * 100))
            self.slider2.blockSignals(False)

    def _sync_with_qgis(self):
        if self.iface and hasattr(self.iface, "mapCanvas") and self.iface.mapCanvas() is not None:
            ext = self.iface.mapCanvas().extent()
            if ext and not ext.isEmpty():
                self.viewport.set_extent(ext)
                return
        self._fit_layers_extent()

    def _fit_layers_extent(self):
        dest_crs = self.viewport._get_dest_crs()
        rect = QgsRectangle()
        for i in range(self.list_layers.count()):
            lid = self.list_layers.item(i).data(Qt.UserRole)
            lyr = QgsProject.instance().mapLayer(lid)
            if lyr and lyr.isValid():
                try:
                    if lyr.crs().isValid() and dest_crs.isValid() and lyr.crs() != dest_crs:
                        ct = QgsCoordinateTransform(lyr.crs(), dest_crs, QgsProject.instance().transformContext())
                        lyr_rect = ct.transformBoundingBox(lyr.extent())
                    else:
                        lyr_rect = lyr.extent()
                    if not lyr_rect.isEmpty():
                        if rect.isEmpty():
                            rect = QgsRectangle(lyr_rect)
                        else:
                            rect.combineExtentWith(lyr_rect)
                except Exception:
                    pass
        if not rect.isEmpty():
            self.viewport.set_extent(rect)
