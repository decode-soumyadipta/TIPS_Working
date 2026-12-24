"""Annotations drawn on report pages: text boxes, points, lines, polygons, rectangles and ellipses.

An annotation is a plain dict in page coordinates (1 unit = 0.1 mm, the page is 2100 x 2970), so it can be
saved, copied for undo, hit-tested and painted without any widget. Pages and the PDF writer call
``paint_annotation`` so what is seen while editing is exactly what is exported.
"""
from __future__ import annotations

import copy
import math
import uuid

from qgis.PyQt.QtCore import QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF

TEXT, POINT, LINE, POLYGON, RECT, ELLIPSE = "text", "point", "line", "polygon", "rect", "ellipse"
KINDS = (TEXT, POINT, LINE, POLYGON, RECT, ELLIPSE)

DEFAULTS = {
    "family": "Arial", "size": 40, "bold": False, "italic": False, "underline": False,
    "text_color": "#262626", "text_alpha": 255, "align": "left",
    "stroke": "#D32F2F", "width": 6, "fill": "#FFD54F", "alpha": 70, "arrow": False,
    "point_size": 34,
}


def new_state():
    """Edits and annotations of one page: ``edits`` per movable element id, ``annots`` list."""
    return {"edits": {}, "annots": []}


def new_id():
    return uuid.uuid4().hex[:10]


def make(kind, style=None, **geom):
    """A new annotation of ``kind``; ``style`` carries the current defaults (colours, width, font...)."""
    s = dict(DEFAULTS)
    s.update(style or {})
    a = {"id": new_id(), "type": kind}
    if kind == TEXT:
        a.update(x=geom["x"], y=geom["y"], w=geom.get("w", 700), h=geom.get("h", 160), text=geom.get("text", "Text"),
                 family=s["family"], size=s["size"], bold=s["bold"], italic=s["italic"], underline=s["underline"],
                 color=s["text_color"], text_alpha=s["text_alpha"], align=s["align"], fill=None, stroke=None, width=3)
    elif kind == POINT:
        a.update(x=geom["x"], y=geom["y"], size=s["point_size"], color=s["stroke"], fill=s["fill"], width=4)
    elif kind == LINE:
        a.update(pts=[list(p) for p in geom["pts"]], color=s["stroke"], width=s["width"], arrow=s["arrow"])
    elif kind == POLYGON:
        a.update(pts=[list(p) for p in geom["pts"]], color=s["stroke"], width=s["width"], fill=s["fill"], alpha=s["alpha"])
    elif kind in (RECT, ELLIPSE):
        a.update(x=geom["x"], y=geom["y"], w=geom["w"], h=geom["h"], color=s["stroke"], width=s["width"],
                 fill=s["fill"], alpha=s["alpha"])
    return a


def duplicate(a, offset=60):
    b = copy.deepcopy(a)
    b["id"] = new_id()
    translate(b, offset, offset)
    return b


def translate(a, dx, dy):
    if "pts" in a:
        a["pts"] = [[x + dx, y + dy] for x, y in a["pts"]]
    else:
        a["x"] += dx
        a["y"] += dy


def bounds(a):
    """Bounding box (x0, y0, x1, y1) of an annotation."""
    t = a["type"]
    if "pts" in a:
        xs = [p[0] for p in a["pts"]]
        ys = [p[1] for p in a["pts"]]
        return min(xs), min(ys), max(xs), max(ys)
    if t == POINT:
        r = a["size"] / 2.0
        return a["x"] - r, a["y"] - r, a["x"] + r, a["y"] + r
    return a["x"], a["y"], a["x"] + a["w"], a["y"] + a["h"]


def _seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _inside_polygon(px, py, pts):
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > py) != (yj > py) and px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def hit(a, x, y, tol):
    """True when page point (x, y) is on the annotation (``tol`` page units of slack)."""
    t = a["type"]
    x0, y0, x1, y1 = bounds(a)
    if t == LINE:
        return any(_seg_dist(x, y, *a["pts"][i], *a["pts"][i + 1]) <= tol + a["width"] / 2.0
                   for i in range(len(a["pts"]) - 1))
    if t == POLYGON:
        pts = a["pts"]
        if _inside_polygon(x, y, pts) and (a.get("fill") and a.get("alpha", 0) > 0):
            return True
        return any(_seg_dist(x, y, *pts[i], *pts[(i + 1) % len(pts)]) <= tol + a["width"] / 2.0
                   for i in range(len(pts)))
    if t == POINT:
        return math.hypot(x - a["x"], y - a["y"]) <= a["size"] / 2.0 + tol
    if t == ELLIPSE:
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        rx, ry = max(1.0, (x1 - x0) / 2.0 + tol), max(1.0, (y1 - y0) / 2.0 + tol)
        d = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
        if a.get("fill") and a.get("alpha", 0) > 0:
            return d <= 1.0
        rx2, ry2 = max(1.0, (x1 - x0) / 2.0 - tol), max(1.0, (y1 - y0) / 2.0 - tol)
        return d <= 1.0 and ((x - cx) / rx2) ** 2 + ((y - cy) / ry2) ** 2 >= 1.0
    if t == RECT and not (a.get("fill") and a.get("alpha", 0) > 0):
        inner = x0 + tol < x < x1 - tol and y0 + tol < y < y1 - tol
        return (x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol) and not inner
    return x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol      # text box, filled rectangle


def handles(a):
    """Draggable handles as [(name, x, y)]: vertices of lines/polygons, corner of boxes."""
    if "pts" in a:
        return [("v%d" % i, p[0], p[1]) for i, p in enumerate(a["pts"])]
    if a["type"] in (TEXT, RECT, ELLIPSE):
        x0, y0, x1, y1 = bounds(a)
        return [("br", x1, y1)]
    return []


def move_handle(a, name, x, y):
    if name.startswith("v"):
        a["pts"][int(name[1:])] = [x, y]
    elif name == "br":
        a["w"] = max(40.0, x - a["x"])
        a["h"] = max(30.0, y - a["y"])


def _qcolor(hexcolor, alpha=255):
    c = QColor(hexcolor or "#000000")
    c.setAlpha(int(alpha))
    return c


def text_font(a):
    f = QFont(a.get("family") or "Arial")
    f.setPixelSize(max(4, int(a.get("size", 40))))
    f.setBold(bool(a.get("bold")))
    f.setItalic(bool(a.get("italic")))
    f.setUnderline(bool(a.get("underline")))
    return f


_ALIGN = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter, "right": Qt.AlignRight, "justify": Qt.AlignJustify}


def text_flags(a):
    return Qt.TextWordWrap | Qt.AlignTop | _ALIGN.get(a.get("align", "left"), Qt.AlignLeft)


def fit_height(a, painter=None):
    """Height a text box needs for its text (so a box grows to show everything typed in it)."""
    from qgis.PyQt.QtGui import QFontMetricsF
    fm = QFontMetricsF(text_font(a))
    r = fm.boundingRect(QRectF(0, 0, max(10.0, a["w"] - 24), 100000), int(text_flags(a)), a.get("text", ""))
    return r.height() + 24


def paint_annotation(p, a):
    t = a["type"]
    p.save()
    try:
        p.setRenderHint(QPainter.Antialiasing)
        if t == TEXT:
            r = QRectF(a["x"], a["y"], a["w"], a["h"])
            if a.get("fill"):
                p.fillRect(r, _qcolor(a["fill"], a.get("alpha", 255) if a.get("alpha") is not None else 255))
            if a.get("stroke"):
                p.setPen(QPen(_qcolor(a["stroke"]), a.get("width", 3)))
                p.setBrush(Qt.NoBrush)
                p.drawRect(r)
            p.setFont(text_font(a))
            p.setPen(_qcolor(a.get("color", "#262626"), a.get("text_alpha", 255)))
            p.drawText(r.adjusted(12, 12, -12, -12), int(text_flags(a)), a.get("text", ""))
        elif t == POINT:
            r = a["size"] / 2.0
            p.setPen(QPen(_qcolor(a["color"]), a.get("width", 4)))
            p.setBrush(QBrush(_qcolor(a.get("fill") or a["color"], 200)))
            p.drawEllipse(QPointF(a["x"], a["y"]), r, r)
            p.drawLine(QPointF(a["x"] - r * 1.5, a["y"]), QPointF(a["x"] + r * 1.5, a["y"]))
            p.drawLine(QPointF(a["x"], a["y"] - r * 1.5), QPointF(a["x"], a["y"] + r * 1.5))
        elif t == LINE:
            pen = QPen(_qcolor(a["color"]), a["width"])
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            pts = [QPointF(x, y) for x, y in a["pts"]]
            p.drawPolyline(QPolygonF(pts))
            if a.get("arrow") and len(pts) >= 2:
                (x0, y0), (x1, y1) = a["pts"][-2], a["pts"][-1]
                ang = math.atan2(y1 - y0, x1 - x0)
                size = max(40.0, a["width"] * 5)
                p.setBrush(QBrush(_qcolor(a["color"])))
                p.drawPolygon(QPolygonF([
                    QPointF(x1, y1),
                    QPointF(x1 - size * math.cos(ang - 0.4), y1 - size * math.sin(ang - 0.4)),
                    QPointF(x1 - size * math.cos(ang + 0.4), y1 - size * math.sin(ang + 0.4))]))
        elif t == POLYGON:
            p.setPen(QPen(_qcolor(a["color"]), a["width"], Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(QBrush(_qcolor(a["fill"], a.get("alpha", 70))) if a.get("fill") else Qt.NoBrush)
            p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in a["pts"]]))
        elif t in (RECT, ELLIPSE):
            p.setPen(QPen(_qcolor(a["color"]), a["width"]))
            p.setBrush(QBrush(_qcolor(a["fill"], a.get("alpha", 70))) if a.get("fill") else Qt.NoBrush)
            r = QRectF(a["x"], a["y"], a["w"], a["h"])
            (p.drawEllipse if t == ELLIPSE else p.drawRect)(r)
    finally:
        p.restore()
