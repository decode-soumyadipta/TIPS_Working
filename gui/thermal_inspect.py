"""Thermal profile inspector (front "Draw Thermal Profile" tool).

A read-only inspection view of the values along a drawn line. It has no
threshold line and no k multiplier: that belongs to the Activity Mask tool,
which keeps its own dialog (see thermal_profile_tool.ThermalProfileDialog).
"""
import csv
import math

import numpy as np

from qgis.PyQt.QtCore import Qt, QPointF, QRectF
from qgis.PyQt.QtGui import QColor, QPainter, QPen, QPainterPath, QFont, QGuiApplication
from qgis.PyQt.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QWidget, QLabel,
                                 QPushButton, QFileDialog, QGridLayout)
from qgis.core import QgsWkbTypes
from qgis.gui import QgsRubberBand, QgsVertexMarker

try:
    from .theme import GLOBAL_QSS
    from .plot_widget import nice_ticks, tick_label
    from .thermal_profile_tool import ThermalProfileMapTool
except ImportError:  # pragma: no cover
    from gui.theme import GLOBAL_QSS
    from gui.plot_widget import nice_ticks, tick_label
    from gui.thermal_profile_tool import ThermalProfileMapTool


def profile_stats(distances, values):
    """Summary of a transect. NaN samples are gaps and are ignored.

    Returns a dict with n, n_valid, n_gap, length, min/max (+ distance of each),
    mean, std, range and max_gradient (largest |change| per metre between two
    neighbouring valid samples; gaps are never bridged).
    """
    d = np.asarray(distances, dtype=float)
    v = np.asarray(values, dtype=float)
    ok = np.isfinite(v)
    out = {"n": int(v.size), "n_valid": int(ok.sum()), "n_gap": int((~ok).sum()),
           "length": float(d[-1] - d[0]) if d.size > 1 else 0.0}
    if not ok.any():
        for k in ("min", "max", "mean", "std", "range", "d_min", "d_max", "max_gradient"):
            out[k] = float("nan")
        return out
    vv, dd = v[ok], d[ok]
    out.update(min=float(vv.min()), max=float(vv.max()), mean=float(vv.mean()),
               std=float(vv.std()), range=float(vv.max() - vv.min()),
               d_min=float(dd[vv.argmin()]), d_max=float(dd[vv.argmax()]))
    both = ok[1:] & ok[:-1]
    step = np.diff(d)
    with np.errstate(divide="ignore", invalid="ignore"):
        g = np.abs(np.diff(v)) / step
    g = g[both & (step > 0)]
    out["max_gradient"] = float(g.max()) if g.size else float("nan")
    return out


def profile_csv_rows(distances, values, points=None):
    rows = [["distance_m", "value"] + (["x", "y"] if points else [])]
    for i, (dd, vv) in enumerate(zip(distances, values)):
        r = [dd, "" if not math.isfinite(vv) else vv]
        if points:
            r += [points[i].x(), points[i].y()]
        rows.append(r)
    return rows


def _fmt(x, nd=2):
    return "–" if x is None or not math.isfinite(x) else "{:.{}f}".format(x, nd)


class ProfileInspectCanvas(QWidget):
    """Plot of value against distance with a hover read-out. Nothing editable."""

    def __init__(self, distances, values, unit, parent=None):
        super().__init__(parent)
        self.d = np.asarray(distances, dtype=float)
        self.v = np.asarray(values, dtype=float)
        self.unit = unit
        self.stats = profile_stats(self.d, self.v)
        self.hover = None          # sample index under the pointer
        self.on_hover = None       # callback(index or None)
        self.setMouseTracking(True)
        self.setMinimumSize(520, 280)

    def _rect(self):
        return QRectF(62, 14, max(10, self.width() - 80), max(10, self.height() - 46))

    def _lims(self):
        lo, hi = self.stats["min"], self.stats["max"]
        if not math.isfinite(lo):
            lo, hi = 0.0, 1.0
        pad = (hi - lo) * 0.08 or 1.0
        return lo - pad, hi + pad

    def _xy(self, dist, val):
        r = self._rect()
        lo, hi = self._lims()
        span = (self.d[-1] - self.d[0]) or 1.0
        return QPointF(r.left() + (dist - self.d[0]) / span * r.width(),
                       r.bottom() - (val - lo) / (hi - lo) * r.height())

    def index_at(self, x):
        r = self._rect()
        span = (self.d[-1] - self.d[0]) or 1.0
        dist = self.d[0] + (x - r.left()) / r.width() * span
        return int(np.clip(np.abs(self.d - dist).argmin(), 0, self.d.size - 1))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0f1424"))
        r = self._rect()
        lo, hi = self._lims()
        f = QFont(self.font()); f.setPointSize(9); p.setFont(f)
        grid, txt = QColor(255, 255, 255, 30), QColor("#aab3c8")
        yt, ystep = nice_ticks(lo, hi, 5)
        for t in yt:
            y = self._xy(self.d[0], t).y()
            if r.top() <= y <= r.bottom():
                p.setPen(QPen(grid, 1)); p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
                p.setPen(txt); p.drawText(QRectF(0, y - 9, r.left() - 6, 18),
                                          Qt.AlignRight | Qt.AlignVCenter, tick_label(t, ystep))
        xt, xstep = nice_ticks(self.d[0], self.d[-1], 6)
        for t in xt:
            x = self._xy(t, lo).x()
            if r.left() <= x <= r.right():
                p.setPen(QPen(grid, 1)); p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                p.setPen(txt); p.drawText(QRectF(x - 30, r.bottom() + 4, 60, 16),
                                          Qt.AlignCenter, tick_label(t, xstep))
        p.setPen(txt)
        p.drawText(QRectF(r.left(), self.height() - 18, r.width(), 16), Qt.AlignCenter, "Distance (m)")
        p.save(); p.translate(12, r.center().y()); p.rotate(-90)
        p.drawText(QRectF(-60, -10, 120, 18), Qt.AlignCenter, self.unit); p.restore()

        # Curve: drawn in separate runs so a NoData gap stays a visible gap.
        pen = QPen(QColor("#06b6d4"), 2)
        p.setPen(pen)
        path, run = QPainterPath(), False
        for dist, val in zip(self.d, self.v):
            if not math.isfinite(val):
                run = False
                continue
            pt = self._xy(dist, val)
            if run:
                path.lineTo(pt)
            else:
                path.moveTo(pt); run = True
        p.drawPath(path)

        s = self.stats
        if math.isfinite(s["mean"]):
            p.setPen(QPen(QColor(255, 255, 255, 110), 1, Qt.DashLine))
            y = self._xy(self.d[0], s["mean"]).y()
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(txt)
            p.drawText(QRectF(r.right() - 90, y - 16, 88, 14), Qt.AlignRight, "mean " + _fmt(s["mean"]))
            for dist, val, col in ((s["d_max"], s["max"], "#f43f5e"), (s["d_min"], s["min"], "#60a5fa")):
                p.setPen(Qt.NoPen); p.setBrush(QColor(col))
                p.drawEllipse(self._xy(dist, val), 4, 4)

        if self.hover is not None and math.isfinite(self.v[self.hover]):
            pt = self._xy(self.d[self.hover], self.v[self.hover])
            p.setPen(QPen(QColor(255, 255, 255, 120), 1))
            p.drawLine(QPointF(pt.x(), r.top()), QPointF(pt.x(), r.bottom()))
            p.setPen(QPen(QColor("white"), 2)); p.setBrush(QColor("#06b6d4"))
            p.drawEllipse(pt, 5, 5)
        elif self.hover is not None:
            x = self._xy(self.d[self.hover], lo).x()
            p.setPen(QPen(QColor(255, 255, 255, 80), 1, Qt.DotLine))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        p.end()

    def mouseMoveEvent(self, e):
        r = self._rect()
        idx = self.index_at(e.pos().x()) if r.left() <= e.pos().x() <= r.right() else None
        if idx != self.hover:
            self.hover = idx
            self.update()
            if self.on_hover:
                self.on_hover(idx)

    def leaveEvent(self, _e):
        if self.hover is not None:
            self.hover = None
            self.update()
            if self.on_hover:
                self.on_hover(None)


class ThermalInspectDialog(QDialog):
    """Non-modal read-out of a transect: curve, hover value, statistics, export."""

    def __init__(self, distances, values, unit, canvas=None, map_points=None,
                 layer_name="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("TIPS — Thermal Profile")
        self.resize(820, 560)
        self.setStyleSheet(GLOBAL_QSS)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.map_canvas, self.map_points = canvas, list(map_points or [])
        self.distances, self.values, self.unit = list(distances), list(values), unit
        self._marker = self._line = None

        lay = QVBoxLayout(self)
        head = QLabel("<b>{}</b>".format(layer_name or "Thermal profile"))
        lay.addWidget(head)
        self.plot = ProfileInspectCanvas(distances, values, unit)
        self.plot.on_hover = self._on_hover
        lay.addWidget(self.plot, 1)
        self.readout = QLabel("Move the pointer over the curve to read a value.")
        lay.addWidget(self.readout)

        s = self.plot.stats
        self.stat_labels = {}
        grid = QGridLayout()
        cells = [("Length", "{} m".format(_fmt(s["length"], 1))),
                 ("Minimum", "{} {}".format(_fmt(s["min"]), unit)),
                 ("Maximum", "{} {}".format(_fmt(s["max"]), unit)),
                 ("Mean", "{} {}".format(_fmt(s["mean"]), unit)),
                 ("Std dev", "{} {}".format(_fmt(s["std"]), unit)),
                 ("Range", "{} {}".format(_fmt(s["range"]), unit)),
                 ("Steepest change", "{} {}/m".format(_fmt(s["max_gradient"], 3), unit)),
                 ("Samples", "{} ({} no-data)".format(s["n_valid"], s["n_gap"]))]
        for i, (k, v) in enumerate(cells):
            cap = QLabel(k); cap.setStyleSheet("color:#8791a8;font-size:11px;")
            val = QLabel(v); val.setStyleSheet("font-weight:600;")
            grid.addWidget(cap, 0, i); grid.addWidget(val, 1, i)
            self.stat_labels[k] = val
        lay.addLayout(grid)

        row = QHBoxLayout(); row.addStretch(1)
        self.btn_csv = QPushButton("Save CSV"); self.btn_copy = QPushButton("Copy values")
        self.btn_png = QPushButton("Save image"); self.btn_close = QPushButton("Close")
        for b in (self.btn_csv, self.btn_copy, self.btn_png, self.btn_close):
            row.addWidget(b)
        lay.addLayout(row)
        self.btn_csv.clicked.connect(self.save_csv)
        self.btn_copy.clicked.connect(self.copy_values)
        self.btn_png.clicked.connect(self.save_png)
        self.btn_close.clicked.connect(self.close)
        self._draw_map_graphics()

    # map synchronisation
    def _draw_map_graphics(self):
        if not self.map_canvas or not self.map_points:
            return
        self._line = QgsRubberBand(self.map_canvas, QgsWkbTypes.LineGeometry)
        self._line.setColor(QColor(6, 182, 212, 230)); self._line.setWidth(1)
        # The last vertex must update the band's bounding box. With every vertex
        # added "silently" the stale bounds clip the line away wherever the
        # hover marker triggers a repaint, which is how the line used to vanish.
        for pt in self.map_points[:-1]:
            self._line.addPoint(pt, False)
        self._line.addPoint(self.map_points[-1], True)
        self._line.setZValue(1000)
        self._line.show()
        self._marker = QgsVertexMarker(self.map_canvas)
        self._marker.setIconType(QgsVertexMarker.ICON_CIRCLE)
        self._marker.setColor(QColor("#f43f5e")); self._marker.setIconSize(9)
        self._marker.setPenWidth(2); self._marker.setZValue(500); self._marker.hide()

    def _on_hover(self, idx):
        if idx is None:
            self.readout.setText("Move the pointer over the curve to read a value.")
            if self._marker is not None:
                self._marker.hide()
            return
        v = self.values[idx]
        val = "no data" if not math.isfinite(v) else "{:.2f} {}".format(v, self.unit)
        extra = ""
        if idx < len(self.map_points):
            pt = self.map_points[idx]
            extra = "   ·   x {:.5f}, y {:.5f}".format(pt.x(), pt.y())
            if self._marker is not None:
                self._marker.setCenter(pt); self._marker.show()
                if self._line is not None:
                    self._line.updatePosition()
        self.readout.setText("Distance {:.1f} m   ·   {}{}".format(self.distances[idx], val, extra))

    # export
    def csv_rows(self):
        return profile_csv_rows(self.distances, self.values, self.map_points)

    def save_csv(self, path=None):
        path = path or QFileDialog.getSaveFileName(self, "Save profile", "thermal_profile.csv", "CSV (*.csv)")[0]
        if not path:
            return None
        with open(path, "w", newline="") as fh:
            csv.writer(fh).writerows(self.csv_rows())
        return path

    def copy_values(self):
        text = "\n".join("\t".join(str(c) for c in r) for r in self.csv_rows())
        QGuiApplication.clipboard().setText(text)
        return text

    def save_png(self, path=None):
        path = path or QFileDialog.getSaveFileName(self, "Save image", "thermal_profile.png", "PNG (*.png)")[0]
        if not path:
            return None
        self.plot.grab().save(path, "PNG")
        return path

    def _clear_map_graphics(self):
        scene = self.map_canvas.scene() if self.map_canvas else None
        for name in ("_marker", "_line"):
            item = getattr(self, name)
            if item is not None:
                item.hide()
                if scene is not None:
                    scene.removeItem(item)
                setattr(self, name, None)
        if self.map_canvas is not None:
            self.map_canvas.refresh()

    def done(self, result):
        self._clear_map_graphics()
        super().done(result)

    def closeEvent(self, e):
        self._clear_map_graphics()
        super().closeEvent(e)


class ThermalInspectTool(ThermalProfileMapTool):
    """Same line-drawing and sampling as the Activity Mask profile, without thresholds."""
