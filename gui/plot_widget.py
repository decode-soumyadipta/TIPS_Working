"""
TIPS Interactive Plot
=====================

A small, dependency-free chart widget for precise scientific graphs.

* Axis ticks on the 1-2-5 sequence with labels formatted to the tick spacing,
  so values are shown with exactly the precision the scale supports.
* Hairline (1 px cosmetic) grid and antialiased data lines.
* Crosshair with a readout snapped to the nearest data point.
* Mouse wheel zooms around the cursor, drag pans, double click resets.
"""

from __future__ import annotations

import math

import numpy as np
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from qgis.PyQt.QtWidgets import QWidget

try:
    from . import theme
except (ImportError, ValueError):
    from gui import theme


def nice_ticks(lo, hi, target=6):
    """Tick positions on a 1-2-5 progression covering [lo, hi]."""
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        return [lo], 1.0
    raw = (hi - lo) / max(1, target)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.ceil(lo / step) * step
    ticks = []
    v = start
    while v <= hi + step * 1e-9:
        ticks.append(0.0 if abs(v) < step * 1e-9 else v)
        v += step
    return ticks, step


def tick_label(v, step):
    if step >= 1 and abs(v) < 1e6:
        return "{:.0f}".format(v)
    if abs(v) >= 1e6 or (0 < abs(v) < 1e-4):
        return "{:.2e}".format(v)
    decimals = max(0, -int(math.floor(math.log10(step))))
    return "{:.{d}f}".format(v, d=min(decimals, 6))


class PlotWidget(QWidget):
    point_hovered = pyqtSignal(int, int)     # series index, point index (-1 = none)

    ML, MR, MT, MB = 52, 12, 12, 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        self.series = []        # dicts: kind, x, y, color, name, width
        self.vlines = []        # (x, color, label)
        self.x_label = ""
        self.y_label = ""
        self.title = ""
        self._view = None       # (x0, x1, y0, y1)
        self._full = None
        self._hover = None      # (series, index)
        self.x_categories = None
        self._cursor = None
        self._drag = None

    # ── Data ────────────────────────────────────────────────────────────────

    def clear(self):
        self.series = []
        self.vlines = []
        self._view = None
        self._full = None
        self._hover = None
        self.update()

    def add_line(self, x, y, color, name="", width=1.4, markers=True):
        self.series.append({"kind": "line", "x": np.asarray(x, float), "y": np.asarray(y, float),
                            "color": QColor(color), "name": name, "width": width, "markers": markers})
        self._autorange()

    def add_bars(self, edges, counts, color, name=""):
        edges = np.asarray(edges, float)
        self.series.append({"kind": "bars", "x": (edges[:-1] + edges[1:]) / 2.0, "edges": edges,
                            "y": np.asarray(counts, float), "color": QColor(color), "name": name})
        self._autorange()

    def add_vline(self, x, color, label=""):
        self.vlines.append((float(x), QColor(color), label))
        self.update()

    def set_x_categories(self, labels):
        """Discrete x axis: ticks at 1..n labelled with ``labels``."""
        self.x_categories = list(labels) if labels else None
        self.update()

    def set_labels(self, x_label="", y_label="", title=""):
        self.x_label, self.y_label, self.title = x_label, y_label, title
        self.update()

    def _autorange(self):
        xs = [s["x"][np.isfinite(s["y"])] for s in self.series]
        ys = [s["y"][np.isfinite(s["y"])] for s in self.series]
        xs = np.concatenate([a for a in xs if a.size]) if any(a.size for a in xs) else np.array([0.0, 1.0])
        ys = np.concatenate([a for a in ys if a.size]) if any(a.size for a in ys) else np.array([0.0, 1.0])
        for s in self.series:
            if s["kind"] == "bars":
                xs = np.concatenate([xs, s["edges"][[0, -1]]])
                ys = np.concatenate([ys, [0.0]])
        x0, x1 = float(xs.min()), float(xs.max())
        y0, y1 = float(ys.min()), float(ys.max())
        if x1 <= x0:
            x0, x1 = x0 - 0.5, x1 + 0.5
        if y1 <= y0:
            y0, y1 = y0 - 0.5, y1 + 0.5
        py = (y1 - y0) * 0.06
        px = 0.0 if any(s["kind"] == "bars" for s in self.series) else (x1 - x0) * 0.03
        self._full = (x0 - px, x1 + px, y0 - (py if y0 != 0 else 0), y1 + py)
        self._view = self._full
        self.update()

    # ── Geometry ────────────────────────────────────────────────────────────

    def _rect(self):
        return QRectF(self.ML, self.MT + (14 if self.title else 0),
                      max(1, self.width() - self.ML - self.MR),
                      max(1, self.height() - self.MT - self.MB - (14 if self.title else 0)))

    def _to_px(self, x, y):
        r = self._rect()
        x0, x1, y0, y1 = self._view
        return (r.left() + (x - x0) / (x1 - x0) * r.width(),
                r.bottom() - (y - y0) / (y1 - y0) * r.height())

    def _to_data(self, px, py):
        r = self._rect()
        x0, x1, y0, y1 = self._view
        return (x0 + (px - r.left()) / r.width() * (x1 - x0),
                y0 + (r.bottom() - py) / r.height() * (y1 - y0))

    # ── Painting ────────────────────────────────────────────────────────────

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG_SURFACE))
        font = QFont("Segoe UI")
        font.setPixelSize(9)
        p.setFont(font)
        fm = QFontMetrics(font)
        r = self._rect()

        if not self.series or self._view is None:
            p.setPen(QColor(theme.TEXT_FAINT))
            p.drawText(self.rect(), Qt.AlignCenter, "No data")
            return

        x0, x1, y0, y1 = self._view
        grid = QPen(QColor(theme.BORDER), 1)
        grid.setCosmetic(True)
        axis_txt = QColor(theme.TEXT_DIM)

        xt, xs = nice_ticks(x0, x1, max(3, int(r.width() / 70)))
        yt, ys = nice_ticks(y0, y1, max(3, int(r.height() / 34)))
        for v in yt:
            _, py = self._to_px(x0, v)
            p.setPen(grid)
            p.drawLine(QPointF(r.left(), py), QPointF(r.right(), py))
            p.setPen(axis_txt)
            p.drawText(QRectF(0, py - 7, self.ML - 5, 14), Qt.AlignRight | Qt.AlignVCenter, tick_label(v, ys))
        if self.x_categories:
            xt = [i + 1 for i in range(len(self.x_categories)) if x0 <= i + 1 <= x1]
        for v in xt:
            px, _ = self._to_px(v, y0)
            p.setPen(grid)
            p.drawLine(QPointF(px, r.top()), QPointF(px, r.bottom()))
            p.setPen(axis_txt)
            text = self.x_categories[int(v) - 1] if self.x_categories else tick_label(v, xs)
            p.drawText(QRectF(px - 60, r.bottom() + 3, 120, 12), Qt.AlignHCenter, text)

        p.save()
        p.setClipRect(r)
        p.setRenderHint(QPainter.Antialiasing, True)
        for si, s in enumerate(self.series):
            if s["kind"] == "bars":
                p.setRenderHint(QPainter.Antialiasing, False)
                col = QColor(s["color"])
                col.setAlpha(200)
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(col))
                _, base = self._to_px(0, max(y0, 0.0))
                for i in range(len(s["y"])):
                    if not np.isfinite(s["y"][i]) or s["y"][i] <= 0:
                        continue
                    ax, ay = self._to_px(s["edges"][i], s["y"][i])
                    bx, _ = self._to_px(s["edges"][i + 1], 0)
                    p.drawRect(QRectF(ax, ay, max(1.0, bx - ax - 0.3), base - ay))
                p.setRenderHint(QPainter.Antialiasing, True)
                continue
            pen = QPen(s["color"], s["width"])
            pen.setCosmetic(True)
            p.setPen(pen)
            path = QPainterPath()
            started = False
            for x, y in zip(s["x"], s["y"]):
                if not np.isfinite(y):
                    started = False
                    continue
                px, py = self._to_px(x, y)
                if started:
                    path.lineTo(px, py)
                else:
                    path.moveTo(px, py)
                    started = True
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            if s.get("markers"):
                p.setBrush(QBrush(s["color"]))
                for x, y in zip(s["x"], s["y"]):
                    if np.isfinite(y):
                        px, py = self._to_px(x, y)
                        p.drawEllipse(QPointF(px, py), 2.2, 2.2)

        for x, col, label in self.vlines:
            px, _ = self._to_px(x, y0)
            pen = QPen(col, 1, Qt.DashLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawLine(QPointF(px, r.top()), QPointF(px, r.bottom()))
            if label:
                p.drawText(QPointF(px + 3, r.top() + 10), label)

        if self._cursor is not None and r.contains(self._cursor):
            pen = QPen(QColor(theme.TEXT_FAINT), 1, Qt.DotLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawLine(QPointF(self._cursor.x(), r.top()), QPointF(self._cursor.x(), r.bottom()))
            p.drawLine(QPointF(r.left(), self._cursor.y()), QPointF(r.right(), self._cursor.y()))
        p.restore()

        frame = QPen(QColor(theme.BORDER_STRONG), 1)
        frame.setCosmetic(True)
        p.setPen(frame)
        p.setBrush(Qt.NoBrush)
        p.drawRect(r)

        p.setPen(axis_txt)
        if self.x_label:
            p.drawText(QRectF(r.left(), r.bottom() + 15, r.width(), 12), Qt.AlignHCenter, self.x_label)
        if self.y_label:
            p.save()
            p.translate(10, r.center().y())
            p.rotate(-90)
            p.drawText(QRectF(-r.height() / 2, -8, r.height(), 12), Qt.AlignHCenter, self.y_label)
            p.restore()
        if self.title:
            p.setPen(QColor(theme.TEXT))
            p.drawText(QRectF(r.left(), 2, r.width(), 14), Qt.AlignLeft, self.title)

        # Legend
        names = [s for s in self.series if s.get("name")]
        if len(names) > 1:
            lx = r.right() - 6
            ly = r.top() + 6
            widths = [fm.width(s["name"]) if not hasattr(fm, "horizontalAdvance") else fm.horizontalAdvance(s["name"])
                      for s in names]
            box_w = max(widths) + 22
            p.fillRect(QRectF(lx - box_w, ly - 2, box_w, 13 * len(names) + 4), QColor(20, 21, 24, 210))
            for i, s in enumerate(names):
                yy = ly + 13 * i
                p.fillRect(QRectF(lx - box_w + 5, yy + 3, 9, 5), s["color"])
                p.setPen(QColor(theme.TEXT))
                p.drawText(QPointF(lx - box_w + 18, yy + 9), s["name"])

        if self._hover is not None:
            si, idx = self._hover
            s = self.series[si]
            hx, hy = s["x"][idx], s["y"][idx]
            px, py = self._to_px(hx, hy)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(QPen(QColor(theme.TEXT_HEADING), 1.2))
            p.setBrush(QBrush(s["color"]))
            p.drawEllipse(QPointF(px, py), 3.6, 3.6)
            xtxt = (self.x_categories[int(round(hx)) - 1]
                    if self.x_categories and 1 <= int(round(hx)) <= len(self.x_categories) else _fmt(hx))
            txt = "{}{}   {}".format((s["name"] + "   ") if s.get("name") else "", xtxt, _fmt(hy))
            tw = (fm.horizontalAdvance(txt) if hasattr(fm, "horizontalAdvance") else fm.width(txt)) + 10
            bx = min(max(r.left(), px + 8), r.right() - tw)
            by = max(r.top(), py - 20)
            p.fillRect(QRectF(bx, by, tw, 15), QColor(20, 21, 24, 230))
            p.setPen(QColor(theme.TEXT_HEADING))
            p.drawText(QRectF(bx + 5, by, tw, 15), Qt.AlignVCenter, txt)

    # ── Interaction ─────────────────────────────────────────────────────────

    def mouseMoveEvent(self, e):
        self._cursor = e.pos()
        if self._drag is not None and self._view is not None:
            dx, dy = self._to_data(self._drag.x(), self._drag.y())
            cx, cy = self._to_data(e.pos().x(), e.pos().y())
            x0, x1, y0, y1 = self._view
            self._view = (x0 + dx - cx, x1 + dx - cx, y0 + dy - cy, y1 + dy - cy)
            self._drag = e.pos()
        self._update_hover(e.pos())
        self.update()

    def _update_hover(self, pos):
        best = None
        best_d = 14.0 ** 2
        for si, s in enumerate(self.series):
            for i, (x, y) in enumerate(zip(s["x"], s["y"])):
                if not np.isfinite(y):
                    continue
                px, py = self._to_px(x, y)
                d = (px - pos.x()) ** 2 + ((py - pos.y()) ** 2 if s["kind"] != "bars" else 0)
                if d < best_d:
                    best, best_d = (si, i), d
        if best != self._hover:
            self._hover = best
            self.point_hovered.emit(best[0] if best else -1, best[1] if best else -1)

    def leaveEvent(self, e):
        self._cursor = None
        self._hover = None
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.pos()

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        self._view = self._full
        self.update()

    def wheelEvent(self, e):
        if self._view is None:
            return
        factor = 0.85 if e.angleDelta().y() > 0 else 1.0 / 0.85
        cx, cy = self._to_data(e.pos().x(), e.pos().y())
        x0, x1, y0, y1 = self._view
        if e.modifiers() & Qt.ShiftModifier:
            self._view = (x0, x1, cy - (cy - y0) * factor, cy + (y1 - cy) * factor)
        else:
            self._view = (cx - (cx - x0) * factor, cx + (x1 - cx) * factor, y0, y1)
        self.update()


def _fmt(v):
    v = float(v)
    if v != 0 and (abs(v) >= 1e6 or abs(v) < 1e-3):
        return "{:.4e}".format(v)
    return "{:.4f}".format(v).rstrip("0").rstrip(".")
