"""
TIPS Interactive Thermal Profile Line Transect Tool & Curve Dialog
Allows drawing a 1D line cross-section on thermal imagery in QGIS,
visualizing temperature variations across structures/chimneys,
displaying statistical baseline lines (μ, μ+1σ, μ+2σ, μ+3σ),
and synchronizing mouse hover tracking points between the graph and the QGIS map canvas.
"""

import os
import sys
import math
import numpy as np

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, pyqtSignal, QPointF, QRectF
from qgis.PyQt.QtWidgets import (
    QDialog,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QDoubleSpinBox,
    QToolTip
)
from qgis.PyQt.QtGui import (
    QPainter,
    QPen,
    QBrush,
    QColor,
    QFont,
    QPolygonF,
    QCursor
)
from qgis.gui import (
    QgsMapTool,
    QgsRubberBand,
    QgsVertexMarker
)
try:
    from .theme import GLOBAL_QSS, SECONDARY_BUTTON, PRIMARY_BUTTON
    from .plot_widget import nice_ticks, tick_label
except (ImportError, ValueError):
    from gui.theme import GLOBAL_QSS, SECONDARY_BUTTON, PRIMARY_BUTTON
    from gui.plot_widget import nice_ticks, tick_label

from qgis.core import (
    QgsPointXY,
    QgsGeometry,
    QgsWkbTypes,
    QgsRasterLayer,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsUnitTypes,
    QgsProject
)


class ThermalProfileCanvas(QWidget):
    """
    Interactive custom Qt plot canvas for 1D thermal cross-section curves.
    Draws temperature vs distance, μ, μ+1σ, μ+2σ, μ+3σ lines,
    and emits point_hovered(index) for real-time map canvas synchronization.
    """
    point_clicked = pyqtSignal(float, float, float)   # (distance, temp, k_sigma)
    point_hovered = pyqtSignal(int)                   # index in distances array, or -1
    threshold_dragged = pyqtSignal(float)             # live k while dragging the cutoff line

    # Plot margins are fixed so the drag/hover hit-tests and paintEvent agree.
    MARGIN_L = 78          # room for the rotated axis title and the tick labels
    MARGIN_R = 25
    MARGIN_T = 30
    MARGIN_B = 52          # tick labels plus the axis title beneath them
    GRAB_TOLERANCE_PX = 7     # vertical distance that counts as "on" the cutoff line

    def __init__(self, distances, temperatures, mu, sigma, unit="K", parent=None):
        super().__init__(parent)
        self.distances = np.array(distances, dtype=float)
        self.temperatures = np.array(temperatures, dtype=float)
        self.mu = float(mu)
        self.sigma = max(1e-5, float(sigma))
        self.unit = unit

        self.hover_idx = -1
        self.hover_pos = None
        self.selected_idx = -1
        self.selected_k = 2.8

        # Threshold-line drag state
        self._dragging_threshold = False
        self._k_min = 0.1
        self._k_max = 15.0

        # Cached vertical plot range, refreshed on every paint so the hit-test
        # and the drag math use exactly the same mapping as the rendered line.
        self._t_plot_min = 0.0
        self._t_plot_max = 1.0

        self.setMouseTracking(True)
        self.setMinimumSize(600, 320)

    def set_selected_k(self, k):
        k = float(k)
        if abs(k - self.selected_k) < 1e-9:
            return
        self.selected_k = k
        self.update()

    # ── Geometry helpers (shared by paint, hit-test and drag) ───────────────

    def _plot_rect(self):
        plot_w = max(1, self.width() - self.MARGIN_L - self.MARGIN_R)
        plot_h = max(1, self.height() - self.MARGIN_T - self.MARGIN_B)
        return self.MARGIN_L, self.MARGIN_T, plot_w, plot_h

    def _temp_to_y(self, t):
        _, m_t, _, plot_h = self._plot_rect()
        span = (self._t_plot_max - self._t_plot_min) or 1e-9
        return m_t + plot_h - (t - self._t_plot_min) / span * plot_h

    def _y_to_temp(self, y):
        _, m_t, _, plot_h = self._plot_rect()
        span = (self._t_plot_max - self._t_plot_min) or 1e-9
        return self._t_plot_min + (m_t + plot_h - y) / plot_h * span

    def _threshold_y(self):
        return self._temp_to_y(self.mu + self.selected_k * self.sigma)

    def _is_on_threshold_line(self, pos):
        m_l, m_t, plot_w, plot_h = self._plot_rect()
        if not (m_l <= pos.x() <= m_l + plot_w and m_t <= pos.y() <= m_t + plot_h):
            return False
        return abs(pos.y() - self._threshold_y()) <= self.GRAB_TOLERANCE_PX

    def _k_from_y(self, y):
        temp = self._y_to_temp(float(y))
        k = (temp - self.mu) / self.sigma
        return float(min(self._k_max, max(self._k_min, k)))

    def paintEvent(self, event):
        if len(self.distances) < 2:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()

        # The same margins the hit-test and drag handlers use, so what is drawn
        # and what can be grabbed always agree.
        margin_l, margin_t, plot_w, plot_h = self._plot_rect()
        margin_r = self.MARGIN_R
        margin_b = self.MARGIN_B

        # Range calculations. Gaps in the transect are NaN, so the extremes are
        # taken over the valid samples only.
        finite = np.isfinite(self.temperatures)
        if not finite.any():
            return
        d_min, d_max = float(np.min(self.distances)), float(np.max(self.distances))
        t_min = float(np.min(self.temperatures[finite]))
        t_max = float(np.max(self.temperatures[finite]))

        # Distances are metres; long transects read better in kilometres.
        d_scale, d_unit = (0.001, "km") if d_max >= 2000.0 else (1.0, "m")

        upper_target = max(t_max, self.mu + 3.2 * self.sigma)
        lower_target = min(t_min, self.mu - 0.5 * self.sigma)
        pad_t = (upper_target - lower_target) * 0.08
        t_plot_min = lower_target - pad_t
        t_plot_max = upper_target + pad_t
        # Publish the live vertical range so _temp_to_y/_y_to_temp (used by the
        # drag handler) map identically to what is rendered here.
        self._t_plot_min = t_plot_min
        self._t_plot_max = t_plot_max

        def to_screen(d, t):
            sx = margin_l + (d - d_min) / (d_max - d_min + 1e-9) * plot_w
            sy = margin_t + plot_h - (t - t_plot_min) / (t_plot_max - t_plot_min + 1e-9) * plot_h
            return QPointF(sx, sy)

        # ── Scientific Publication White Theme ──────────────────────────────
        painter.fillRect(self.rect(), QColor(27, 30, 36))
        painter.fillRect(QRectF(margin_l, margin_t, plot_w, plot_h), QColor(25, 28, 34))

        # Grid lines
        painter.setPen(QPen(QColor(46, 52, 62), 1, Qt.SolidLine))
        tick_font = QFont("Segoe UI")
        tick_font.setPixelSize(9)
        grid_pen = QPen(QColor(38, 39, 46), 1, Qt.SolidLine)
        grid_pen.setCosmetic(True)
        yt, ystep = nice_ticks(t_plot_min, t_plot_max, max(3, int(plot_h / 40)))
        for val_y in yt:
            sy = margin_t + plot_h - (val_y - t_plot_min) / (t_plot_max - t_plot_min + 1e-9) * plot_h
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(margin_l, sy), QPointF(margin_l + plot_w, sy))
            painter.setPen(QPen(QColor(169, 171, 182)))
            painter.setFont(tick_font)
            painter.drawText(QRectF(0, sy - 8, margin_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter,
                             tick_label(val_y, ystep))

        # Tick labels carry the number only; the unit belongs on the axis title,
        # which is how a scientific plot is read.
        xt, xstep = nice_ticks(d_min * d_scale, d_max * d_scale, max(3, int(plot_w / 80)))
        span = (d_max - d_min) * d_scale + 1e-12
        for val_x in xt:
            sx = margin_l + (val_x - d_min * d_scale) / span * plot_w
            if sx < margin_l - 0.5 or sx > margin_l + plot_w + 0.5:
                continue
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(sx, margin_t), QPointF(sx, margin_t + plot_h))
            painter.setPen(QPen(QColor(169, 171, 182)))
            painter.setFont(tick_font)
            painter.drawText(QRectF(sx - 35, margin_t + plot_h + 4, 70, 14), Qt.AlignHCenter,
                             tick_label(val_x, xstep))

        # ── Axis titles ─────────────────────────────────────────────────────
        axis_font = QFont("Segoe UI")
        axis_font.setPixelSize(10)
        painter.setFont(axis_font)
        painter.setPen(QPen(QColor(210, 213, 224)))
        painter.drawText(QRectF(margin_l, margin_t + plot_h + 19, plot_w, 16), Qt.AlignHCenter,
                         "Distance along transect ({})".format(d_unit))
        painter.save()
        painter.translate(15, margin_t + plot_h / 2.0)
        painter.rotate(-90)
        painter.drawText(QRectF(-plot_h / 2.0, -11, plot_h, 16), Qt.AlignHCenter,
                         "Temperature ({})".format(self.unit))
        painter.restore()
        painter.setPen(grid_pen)

        # ── Profile temperature curve ───────────────────────────────────────
        # Drawn as one run per unbroken stretch of valid samples, so a gap in
        # the data reads as a gap instead of a straight line across ground that
        # was never measured.
        runs = []
        current = []
        for i in range(len(self.distances)):
            if finite[i]:
                current.append(i)
            elif current:
                runs.append(current)
                current = []
        if current:
            runs.append(current)

        for run in runs:
            if len(run) < 2:
                continue
            fill = QPolygonF()
            fill.append(to_screen(self.distances[run[0]], t_plot_min))
            for i in run:
                fill.append(to_screen(self.distances[i], self.temperatures[i]))
            fill.append(to_screen(self.distances[run[-1]], t_plot_min))
            painter.setBrush(QBrush(QColor(179, 157, 255, 55)))
            painter.setPen(Qt.NoPen)
            painter.drawPolygon(fill)

            line = QPolygonF()
            for i in run:
                line.append(to_screen(self.distances[i], self.temperatures[i]))
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(179, 157, 255), 2.2))
            painter.drawPolyline(line)

        # ── Statistical Baseline Reference Lines ────────────────────────────
        stat_lines = [
            (self.mu, "Mean (μ)", QColor(140, 152, 170), Qt.DashLine),
            (self.mu + 1.0 * self.sigma, "μ + 1σ", QColor(53, 200, 138), Qt.DashLine),
            (self.mu + 2.0 * self.sigma, "μ + 2σ (Hot)", QColor(242, 179, 61), Qt.DashLine),
            (self.mu + 3.0 * self.sigma, "μ + 3σ (Severe)", QColor(241, 97, 93), Qt.DashLine),
        ]

        for val, label_txt, color, style in stat_lines:
            if t_plot_min <= val <= t_plot_max:
                pt_left = to_screen(d_min, val)
                pt_right = to_screen(d_max, val)
                painter.setPen(QPen(color, 1.2, style))
                painter.drawLine(pt_left, pt_right)
                # Label on a backing plate, so it stays legible where the
                # curve runs underneath it.
                lbl_font = QFont("Segoe UI")
                lbl_font.setPixelSize(10)
                painter.setFont(lbl_font)
                txt = "{}: {:.2f} {}".format(label_txt, val, self.unit)
                tw = painter.fontMetrics().width(txt) + 8
                plate = QRectF(margin_l + 6, pt_left.y() - 15, tw, 13)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(QColor(25, 28, 34, 216)))
                painter.drawRoundedRect(plate, 2, 2)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(color))
                painter.drawText(plate, Qt.AlignCenter, txt)

        # ── Currently Selected k-Threshold Line ─────────────────────────────
        selected_temp = self.mu + self.selected_k * self.sigma
        if t_plot_min <= selected_temp <= t_plot_max:
            pt_sel_l = to_screen(d_min, selected_temp)
            pt_sel_r = to_screen(d_max, selected_temp)
            line_w = 3.0 if self._dragging_threshold else 2.2
            painter.setPen(QPen(QColor(241, 97, 93), line_w, Qt.SolidLine))
            painter.drawLine(pt_sel_l, pt_sel_r)

            # Drag handle -- makes it discoverable that the cutoff line can be
            # grabbed and dragged directly instead of only typed into the spin box.
            handle_y = pt_sel_l.y()
            painter.setBrush(QBrush(QColor(241, 97, 93)))
            painter.setPen(QPen(QColor(230, 234, 242), 1.5))
            painter.drawRoundedRect(QRectF(margin_l - 7, handle_y - 5, 14, 10), 3, 3)
            painter.setBrush(Qt.NoBrush)

            painter.setPen(QPen(QColor(241, 97, 93)))
            painter.setFont(QFont("Segoe UI", 9, QFont.Normal))
            _cf = QFont('Segoe UI')
            _cf.setPixelSize(10)
            painter.setFont(_cf)
            ctxt = "Cutoff: {:.2f} {}   (k = {:.2f}σ)   drag to adjust".format(
                selected_temp, self.unit, self.selected_k)
            cw = painter.fontMetrics().width(ctxt) + 10
            cplate = QRectF(margin_l + plot_w - cw - 4, handle_y - 17, cw, 14)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(25, 28, 34, 216)))
            painter.drawRoundedRect(cplate, 2, 2)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(241, 97, 93)))
            painter.drawText(cplate, Qt.AlignCenter, ctxt)

        # ── Hover Indicator ─────────────────────────────────────────────────
        if 0 <= self.hover_idx < len(self.distances):
            hd = self.distances[self.hover_idx]
            ht = self.temperatures[self.hover_idx]
            sx_h = margin_l + (hd - d_min) / (d_max - d_min + 1e-9) * plot_w

            # Vertical tracking line
            painter.setPen(QPen(QColor(140, 152, 170), 1, Qt.DashLine))
            painter.drawLine(QPointF(sx_h, margin_t), QPointF(sx_h, margin_t + plot_h))

            # The marker is only meaningful where there is a measurement.
            if np.isfinite(ht):
                painter.setBrush(QBrush(QColor(27, 30, 36)))
                painter.setPen(QPen(QColor(179, 157, 255), 2.5))
                painter.drawEllipse(to_screen(hd, ht), 5, 5)

        # ── Axes Border ─────────────────────────────────────────────────────
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(60, 67, 79), 1.5))
        painter.drawRect(QRectF(margin_l, margin_t, plot_w, plot_h))

        # Title & Guidance
        _tf = QFont("Segoe UI")
        _tf.setPixelSize(11)
        painter.setFont(_tf)
        painter.setPen(QPen(QColor(242, 245, 250)))
        painter.drawText(QPointF(margin_l, margin_t - 8), "Thermal Cross-Section Profile — hover to track on map, drag the red cutoff line to set the threshold")

    def mouseMoveEvent(self, event):
        pos = event.pos()

        # -- Threshold line drag takes priority over curve hover --------------
        if self._dragging_threshold:
            # Continuous (un-rounded) k so the line tracks the cursor 1:1 with
            # no stair-stepping; the spin box rounds only for display.
            self.selected_k = self._k_from_y(pos.y())
            cutoff = self.mu + self.selected_k * self.sigma
            QToolTip.showText(
                self.mapToGlobal(pos),
                f"Cutoff: {cutoff:.2f} {self.unit}   (k = {self.selected_k:.2f} σ)",
                self
            )
            self.threshold_dragged.emit(self.selected_k)
            self.update()
            return

        # Cursor affordance: vertical resize cursor over the grab zone.
        self.setCursor(
            QCursor(Qt.SizeVerCursor) if self._is_on_threshold_line(pos)
            else QCursor(Qt.CrossCursor)
        )

        m_l, _, plot_w, _ = self._plot_rect()
        d_min, d_max = float(np.min(self.distances)), float(np.max(self.distances))

        x = pos.x()
        if m_l <= x <= m_l + plot_w and len(self.distances) > 0:
            target_d = d_min + ((x - m_l) / plot_w) * (d_max - d_min)
            idx = int(np.argmin(np.abs(self.distances - target_d)))
            # Only repaint / re-sync the map marker when the sampled index
            # actually changes -- this is what makes hover tracking smooth.
            if idx != self.hover_idx:
                self.hover_idx = idx
                self.point_hovered.emit(idx)
                self.update()
            self.hover_pos = pos

            temp_val = self.temperatures[idx]
            dist_val = self.distances[idx]
            d_txt = ("{:.3f} km".format(dist_val / 1000.0) if dist_val >= 2000.0
                     else "{:.1f} m".format(dist_val))
            if np.isfinite(temp_val):
                k_val = (temp_val - self.mu) / self.sigma
                body = ("Temperature: {:.2f} {}\nk-multiplier: {:+.2f}\n"
                        "(Point synchronised on the map)".format(temp_val, self.unit, k_val))
            else:
                body = "No data at this point\n(Point synchronised on the map)"
            QToolTip.showText(self.mapToGlobal(pos),
                              "Distance: {}\n{}".format(d_txt, body), self)
        elif self.hover_idx != -1:
            self.hover_idx = -1
            self.point_hovered.emit(-1)
            self.update()

    def leaveEvent(self, event):
        if self.hover_idx != -1:
            self.hover_idx = -1
            self.point_hovered.emit(-1)
            self.update()
        self.unsetCursor()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return

        # Grab the cutoff line if the press landed on (or very near) it.
        if self._is_on_threshold_line(event.pos()):
            self._dragging_threshold = True
            self.setCursor(QCursor(Qt.SizeVerCursor))
            self.selected_k = self._k_from_y(event.pos().y())
            self.threshold_dragged.emit(self.selected_k)
            self.update()
            return

        if 0 <= self.hover_idx < len(self.distances):
            dist_val = float(self.distances[self.hover_idx])
            temp_val = float(self.temperatures[self.hover_idx])
            k_val = float((temp_val - self.mu) / self.sigma)
            self.selected_idx = self.hover_idx
            self.selected_k = max(self._k_min, round(k_val, 2))
            self.point_clicked.emit(dist_val, temp_val, self.selected_k)
            self.update()

    def mouseReleaseEvent(self, event):
        if self._dragging_threshold and event.button() == Qt.LeftButton:
            self._dragging_threshold = False
            # Final emit so the spin box lands on the rounded value.
            self.selected_k = round(self.selected_k, 2)
            self.threshold_dragged.emit(self.selected_k)
            self.update()


class ThermalProfileDialog(QDialog):
    """
    Dialog displaying the interactive 1D thermal transect curve with synchronized
    map canvas point tracking and controls to apply the chosen threshold k.
    """
    threshold_applied = pyqtSignal(float, float)  # (k_sigma, abs_temp)

    def __init__(
        self,
        distances,
        temperatures,
        mu,
        sigma,
        unit="K",
        canvas=None,
        map_points=None,
        parent=None
    ):
        super().__init__(parent)
        self.setWindowTitle("TIPS — Thermal Profile & Threshold Selector")
        self.resize(780, 500)
        self.setStyleSheet(GLOBAL_QSS)

        self.canvas = canvas
        self.map_points = map_points or []
        self.mu = mu
        self.sigma = sigma
        self.unit = unit

        # Map Synchronized Marker (Glowing Red/Rose Point on Canvas)
        self.map_marker = None
        self.map_line_rubberband = None
        self._syncing_k = False

        if self.canvas and self.map_points:
            # Draw persistent transect line on canvas while dialog is open
            self.map_line_rubberband = QgsRubberBand(self.canvas, QgsWkbTypes.LineGeometry)
            self.map_line_rubberband.setColor(QColor(6, 182, 212, 200))  # Vivid Cyan
            self.map_line_rubberband.setWidth(2.5)
            for pt in self.map_points[:-1]:
                self.map_line_rubberband.addPoint(pt, False)
            self.map_line_rubberband.addPoint(self.map_points[-1], True)   # update bounds
            self.map_line_rubberband.setZValue(1000)
            self.map_line_rubberband.show()

            # Tracking point marker.
            #
            # A QgsVertexMarker is used rather than a second QgsRubberBand: a
            # point rubber band shares the rubber-band render pass with the
            # transect line above, so resetting it on every hover event made the
            # transect line flicker and disappear while the cursor moved along
            # the curve. QgsVertexMarker is an independent canvas item that can
            # be repositioned without touching the line at all.
            self.map_marker = QgsVertexMarker(self.canvas)
            self.map_marker.setIconType(QgsVertexMarker.ICON_CIRCLE)
            self.map_marker.setColor(QColor(225, 29, 72))     # Vibrant Ruby
            self.map_marker.setFillColor(QColor(255, 255, 255))
            self.map_marker.setIconSize(13)
            self.map_marker.setPenWidth(3)
            self.map_marker.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Plot Canvas
        self.plot_canvas = ThermalProfileCanvas(distances, temperatures, mu, sigma, unit=unit, parent=self)
        self.plot_canvas.point_clicked.connect(self._on_plot_point_clicked)
        self.plot_canvas.point_hovered.connect(self._on_plot_point_hovered)
        self.plot_canvas.threshold_dragged.connect(self._on_threshold_dragged)
        layout.addWidget(self.plot_canvas, 1)

        # Bottom Control & Action Bar
        bottom_bar = QFrame(self)
        bottom_bar.setStyleSheet("""
            QFrame {
                background-color: #212228;
                border: 1px solid #26272E;
                border-radius: 4px;
                padding: 4px;
            }
        """)
        bb_layout = QHBoxLayout(bottom_bar)
        bb_layout.setContentsMargins(6, 6, 6, 6)
        bb_layout.setSpacing(10)

        bb_layout.addWidget(QLabel("Std dev multiplier (k)"))
        self.spin_k = QDoubleSpinBox(bottom_bar)
        self.spin_k.setRange(0.1, 15.0)
        self.spin_k.setSingleStep(0.1)
        self.spin_k.setValue(2.8)
        self.spin_k.setDecimals(2)
        self.spin_k.valueChanged.connect(self._on_spin_k_changed)
        bb_layout.addWidget(self.spin_k)

        self.lbl_temp_info = QLabel(f"Cutoff Temp: {mu + 2.8 * sigma:.2f} {unit}")
        self.lbl_temp_info.setStyleSheet("font-weight: normal; color: #B39DFF; font-size: 13px;")
        bb_layout.addWidget(self.lbl_temp_info)

        bb_layout.addStretch()

        self.btn_apply = QPushButton("Apply to Activity Mask Tool", bottom_bar)
        self.btn_apply.setStyleSheet("""
            QPushButton {
                background-color: #8D74E8;
                color: #FFFFFF;
                font-weight: normal;
                font-size: 13px;
                border: none;
                border-radius: 3px;
                padding: 6px 14px;
            }
            QPushButton:hover { background-color: #B39DFF; }
        """)
        self.btn_apply.clicked.connect(self._on_apply_clicked)
        bb_layout.addWidget(self.btn_apply)

        btn_close = QPushButton("Close", bottom_bar)
        btn_close.clicked.connect(self.close)
        bb_layout.addWidget(btn_close)

        layout.addWidget(bottom_bar)

    def _on_plot_point_clicked(self, dist, temp, k):
        self.spin_k.setValue(k)
        self.lbl_temp_info.setText(f"Cutoff Temp: {temp:.2f} {self.unit}")

    def _on_plot_point_hovered(self, idx):
        """Synchronizes the map canvas point marker with the graph hover location.

        Only the marker moves; the transect rubber band is never touched, so the
        drawn line stays visible for the whole hover traverse.
        """
        if not self.map_marker:
            return

        if 0 <= idx < len(self.map_points):
            self.map_marker.setCenter(self.map_points[idx])
            self.map_marker.show()
        else:
            self.map_marker.hide()

    def _on_spin_k_changed(self, val):
        if self._syncing_k:
            return
        self.plot_canvas.set_selected_k(val)
        calc_temp = self.mu + val * self.sigma
        self.lbl_temp_info.setText(f"Cutoff Temp: {calc_temp:.2f} {self.unit}")

    def _on_threshold_dragged(self, k):
        """Live feedback while the user drags the cutoff line on the graph."""
        calc_temp = self.mu + k * self.sigma
        self.lbl_temp_info.setText(f"Cutoff Temp: {calc_temp:.2f} {self.unit}")
        # Update the spin box without bouncing the value back into the canvas,
        # which would quantise the line to the spin box step and make the drag
        # feel jumpy.
        self._syncing_k = True
        try:
            self.spin_k.setValue(round(float(k), 2))
        finally:
            self._syncing_k = False

    def _on_apply_clicked(self):
        k = float(self.spin_k.value())
        abs_temp = float(self.mu + k * self.sigma)
        self.threshold_applied.emit(k, abs_temp)
        self.accept()

    def _clear_map_graphics(self):
        """Removes the transect line and tracking marker from the map canvas.

        Both items are detached from the canvas scene, not merely reset: a reset
        rubber band is invisible but still a live scene item, so repeated
        profile runs would otherwise leak one item per run.
        """
        scene = self.canvas.scene() if self.canvas else None

        if self.map_marker is not None:
            self.map_marker.hide()
            if scene is not None:
                scene.removeItem(self.map_marker)
            self.map_marker = None

        if self.map_line_rubberband is not None:
            self.map_line_rubberband.reset(QgsWkbTypes.LineGeometry)
            self.map_line_rubberband.hide()
            if scene is not None:
                scene.removeItem(self.map_line_rubberband)
            self.map_line_rubberband = None

        if self.canvas is not None:
            self.canvas.refresh()

    def done(self, result):
        """Single cleanup point.

        accept() and reject() do not raise closeEvent, so cleaning up there
        alone left the transect line painted on the canvas after the user hit
        "Apply" or Esc. done() is the one method every close path goes through.
        """
        self._clear_map_graphics()
        super().done(result)

    def closeEvent(self, event):
        self._clear_map_graphics()
        super().closeEvent(event)


class ThermalProfileMapTool(QgsMapTool):
    """
    QGIS Canvas Map Tool for drawing a straight line transect across thermal imagery.
    Supports both click-and-drag and 2-click (start-click, end-click) drawing modes.
    Automatically reprojects canvas coordinates to layer CRS for flawless pixel sampling.
    """
    profile_extracted = pyqtSignal(list, list, float, float, str, list)  # (distances, temps, mu, sigma, unit, map_points)
    error_occurred = pyqtSignal(str)

    def __init__(self, canvas, get_active_raster_func):
        super().__init__(canvas)
        self.canvas = canvas
        self.get_raster = get_active_raster_func
        self.setCursor(QCursor(Qt.CrossCursor))

        self.rubber_band = QgsRubberBand(canvas, QgsWkbTypes.LineGeometry)
        self.rubber_band.setColor(QColor(6, 182, 212, 230))
        self.rubber_band.setWidth(2.5)

        self.is_drawing = False
        self.start_point = None
        self.drag_mode = False

    def canvasPressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pt = self.toMapCoordinates(event.pos())
            if not self.is_drawing:
                # First click / Start drawing
                self.start_point = pt
                self.is_drawing = True
                self.drag_mode = False
                self.rubber_band.reset(QgsWkbTypes.LineGeometry)
                self.rubber_band.addPoint(self.start_point, True)
                self.rubber_band.show()
            else:
                # Second click (Two-click mode)
                end_point = pt
                self.is_drawing = False
                self.rubber_band.reset(QgsWkbTypes.LineGeometry)
                if self.start_point and self._map_dist(self.start_point, end_point) > 0:
                    self._extract_line_profile(self.start_point, end_point)
                self.start_point = None

    def canvasMoveEvent(self, event):
        if self.is_drawing and self.start_point:
            curr_pt = self.toMapCoordinates(event.pos())
            self.drag_mode = True
            self.rubber_band.reset(QgsWkbTypes.LineGeometry)
            self.rubber_band.addPoint(self.start_point, False)
            self.rubber_band.addPoint(curr_pt, True)
            self.rubber_band.show()

    def canvasReleaseEvent(self, event):
        # Handle Click-and-Drag release (if dragged more than a minimal threshold)
        if self.is_drawing and event.button() == Qt.LeftButton and self.drag_mode:
            end_point = self.toMapCoordinates(event.pos())
            if self.start_point and self._map_dist(self.start_point, end_point) > 1e-6:
                self.is_drawing = False
                self.drag_mode = False
                self.rubber_band.reset(QgsWkbTypes.LineGeometry)
                self._extract_line_profile(self.start_point, end_point)
                self.start_point = None

    def _map_dist(self, p1: QgsPointXY, p2: QgsPointXY):
        dx = p2.x() - p1.x()
        dy = p2.y() - p1.y()
        return math.sqrt(dx * dx + dy * dy)

    def _extract_line_profile(self, p1_map: QgsPointXY, p2_map: QgsPointXY):
        """
        Extracts raster values along the line segment between p1 and p2,
        correctly handling CRS coordinate transformations and retaining map coordinates for sync.
        """
        layer = self.get_raster()
        if not layer or not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            return

        dp = layer.dataProvider()
        if not dp:
            return

        # ── 1. Coordinate Reprojection from Canvas CRS to Layer CRS ─────────
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        layer_crs = layer.crs()

        p1_layer = p1_map
        p2_layer = p2_map

        if canvas_crs.isValid() and layer_crs.isValid() and canvas_crs != layer_crs:
            try:
                tr = QgsCoordinateTransform(canvas_crs, layer_crs, QgsProject.instance())
                p1_layer = tr.transform(p1_map)
                p2_layer = tr.transform(p2_map)
            except Exception:
                p1_layer = p1_map
                p2_layer = p2_map

        # ── 2. Line length as a true ground distance, in metres ─────────────
        # The transect is walked in layer-CRS units, but the plot's x axis must
        # be a real distance. Taking the CRS-unit length directly is wrong for a
        # geographic layer, where it is a span in degrees: a transect a few
        # hundred metres long measures about 0.008, which then rounds away to
        # zero and collapses the whole axis. The ellipsoidal measurement below
        # is correct for projected and geographic layers alike.
        dx_layer = p2_layer.x() - p1_layer.x()
        dy_layer = p2_layer.y() - p1_layer.y()
        total_dist_layer = math.sqrt(dx_layer * dx_layer + dy_layer * dy_layer)
        if total_dist_layer <= 0:
            return

        total_m = 0.0
        try:
            da = QgsDistanceArea()
            da.setSourceCrs(layer_crs, QgsProject.instance().transformContext())
            # A project with ellipsoidal measurement switched off reports its
            # ellipsoid as the string "NONE", which is truthy -- accepting it
            # would quietly fall back to a planar measurement in degrees. The
            # transect axis is a physical distance, so an ellipsoid is always used.
            ellipsoid = (QgsProject.instance().ellipsoid() or "").strip()
            if not ellipsoid or ellipsoid.upper() == "NONE":
                ellipsoid = "WGS84"
            da.setEllipsoid(ellipsoid)
            total_m = float(da.convertLengthMeasurement(
                da.measureLine(p1_layer, p2_layer), QgsUnitTypes.DistanceMeters))
        except Exception:
            total_m = 0.0

        if not (total_m > 0) or not math.isfinite(total_m):
            # Fallback: planar length, converted from degrees at the scene
            # latitude if the layer is geographic.
            if layer_crs.isValid() and layer_crs.isGeographic():
                lat = math.radians((p1_layer.y() + p2_layer.y()) / 2.0)
                m_per_deg_lat = 111132.92 - 559.82 * math.cos(2 * lat) + 1.175 * math.cos(4 * lat)
                m_per_deg_lon = 111412.84 * math.cos(lat) - 93.5 * math.cos(3 * lat)
                total_m = math.hypot(dx_layer * m_per_deg_lon, dy_layer * m_per_deg_lat)
            else:
                total_m = total_dist_layer
        if not (total_m > 0):
            return

        dx_map = p2_map.x() - p1_map.x()
        dy_map = p2_map.y() - p1_map.y()

        # Sample at roughly two points per pixel, so the profile resolves the
        # raster's own detail without inventing structure between cells.
        res_x = abs(layer.rasterUnitsPerPixelX()) or 1.0
        num_samples = max(30, min(1000, int(total_dist_layer / (res_x * 0.5))))

        distances = []
        temperatures = []
        map_points = []

        nodata_val = dp.sourceNoDataValue(1) if dp.sourceHasNoDataValue(1) else None

        for i in range(num_samples + 1):
            frac = i / float(num_samples)
            sx_l = p1_layer.x() + frac * dx_layer
            sy_l = p1_layer.y() + frac * dy_layer

            # Map canvas point
            sx_m = p1_map.x() + frac * dx_map
            sy_m = p1_map.y() + frac * dy_map

            val, ok = dp.sample(QgsPointXY(sx_l, sy_l), 1)
            value = float("nan")
            if ok and val is not None and not math.isnan(val):
                if not (nodata_val is not None and math.isfinite(nodata_val)
                        and val == nodata_val):
                    value = float(val)

            # Gaps are kept as gaps rather than dropped: removing them would
            # join the curve straight across missing ground and silently
            # misstate both the distance axis and the statistics.
            distances.append(round(frac * total_m, 3))
            temperatures.append(value)
            map_points.append(QgsPointXY(sx_m, sy_m))

        t_arr = np.array(temperatures, dtype=float)
        valid = t_arr[np.isfinite(t_arr)]
        if valid.size >= 3:
            mu = float(valid.mean())
            sigma = float(valid.std())
            unit = "°C" if mu < 100 else "K"
            if layer.name().startswith("DISPLAY_"):
                unit = "index"
            self.profile_extracted.emit(distances, temperatures, mu, sigma, unit, map_points)
        else:
            self.error_occurred.emit(
                "Only {} valid pixel(s) fall on this transect. Draw the line across a "
                "part of the image that has data.".format(int(valid.size)))

    def activate(self):
        super().activate()
        self.canvas.setFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.is_drawing = False
            self.drag_mode = False
            self.start_point = None
            self.rubber_band.reset(QgsWkbTypes.LineGeometry)
            event.accept()

    def deactivate(self):
        if self.rubber_band:
            self.rubber_band.reset(QgsWkbTypes.LineGeometry)
        self.is_drawing = False
        self.start_point = None
        super().deactivate()
