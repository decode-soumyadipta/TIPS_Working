"""
TIPS Formal Icon Set
=====================
Minimal, formal, monochrome line/glyph icons rendered from inline SVG at
runtime and cached as QIcon objects. Replaces informal emoji/dingbat
characters (e.g. "▶", "⏮", "✚", "↺") previously used as button glyphs
throughout the plugin's widgets.

Usage:
    from .icons import get_icon
    btn.setIcon(get_icon("play"))                      # default dark slate
    btn.setIcon(get_icon("export", color="#FFFFFF"))   # white, for colored buttons
"""
from __future__ import annotations

from typing import Dict, Tuple

from qgis.PyQt.QtCore import QByteArray, QSize, Qt
from qgis.PyQt.QtGui import QIcon, QPixmap, QPainter
from qgis.PyQt.QtSvg import QSvgRenderer

# Default icon colour matches the dark theme's primary text tone. A dark
# slate glyph (the previous default) is effectively invisible against the
# near-black panel ground, so the default tracks the theme rather than a
# fixed light-theme value.
try:
    from .theme import TEXT as DEFAULT_COLOR
except (ImportError, ValueError):
    from gui.theme import TEXT as DEFAULT_COLOR

# Each entry is the inner SVG body for a 24x24 viewBox. Shapes use plain
# rects/lines/polylines/simple paths only (no hand-tuned bezier curves) so
# they render predictably without a visual design pass.
_ICON_BODIES: Dict[str, str] = {
    # -- Tool glyphs for the analysis and utility panels ---------------------
    "globe": (
        '<circle cx="12" cy="12" r="9" fill="none" stroke="{c}" stroke-width="1.8"/>'
        '<ellipse cx="12" cy="12" rx="4" ry="9" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<line x1="3" y1="12" x2="21" y2="12" stroke="{c}" stroke-width="1.5"/>'
        '<line x1="4.5" y1="7" x2="19.5" y2="7" stroke="{c}" stroke-width="1.2"/>'
        '<line x1="4.5" y1="17" x2="19.5" y2="17" stroke="{c}" stroke-width="1.2"/>'
    ),
    "chart": (
        '<rect x="4" y="13" width="3.4" height="7" fill="{c}"/>'
        '<rect x="9" y="8" width="3.4" height="12" fill="{c}"/>'
        '<rect x="14" y="10" width="3.4" height="10" fill="{c}"/>'
        '<line x1="3" y1="21" x2="21" y2="21" stroke="{c}" stroke-width="1.6"/>'
    ),
    "layers": (
        '<polygon points="12,3 21,8 12,13 3,8" fill="none" stroke="{c}" stroke-width="1.8" stroke-linejoin="round"/>'
        '<polyline points="3,12 12,17 21,12" fill="none" stroke="{c}" stroke-width="1.6" stroke-linejoin="round"/>'
        '<polyline points="3,16 12,21 21,16" fill="none" stroke="{c}" stroke-width="1.6" stroke-linejoin="round"/>'
    ),
    "info": (
        '<circle cx="12" cy="12" r="9" fill="none" stroke="{c}" stroke-width="1.8"/>'
        '<rect x="11" y="10.5" width="2" height="7" rx="1" fill="{c}"/>'
        '<circle cx="12" cy="7.2" r="1.3" fill="{c}"/>'
    ),
    "edit": (
        '<path d="M4 17.2V20h2.8L17 9.8 14.2 7z" fill="{c}"/>'
        '<path d="M16.1 5.1l2.8 2.8 1.5-1.5a1.4 1.4 0 0 0 0-2l-0.8-0.8a1.4 1.4 0 0 0 -2 0z" fill="{c}"/>'
    ),
    "sync": (
        '<path d="M5 9a7 7 0 0 1 11.5-3.3" fill="none" stroke="{c}" stroke-width="1.9" stroke-linecap="round"/>'
        '<polyline points="17,3 17,7 13,7" fill="none" stroke="{c}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M19 15a7 7 0 0 1 -11.5 3.3" fill="none" stroke="{c}" stroke-width="1.9" stroke-linecap="round"/>'
        '<polyline points="7,21 7,17 11,17" fill="none" stroke="{c}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "save": (
        '<path d="M5 4h11l4 4v12H5z" fill="none" stroke="{c}" stroke-width="1.8" stroke-linejoin="round"/>'
        '<rect x="8" y="4" width="7" height="5" fill="{c}"/>'
        '<rect x="8" y="13" width="9" height="6" fill="none" stroke="{c}" stroke-width="1.6"/>'
    ),
    "trash": (
        '<path d="M6 7h12l-1 13H7z" fill="none" stroke="{c}" stroke-width="1.8" stroke-linejoin="round"/>'
        '<line x1="4.5" y1="7" x2="19.5" y2="7" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>'
        '<path d="M9.5 7V4.8h5V7" fill="none" stroke="{c}" stroke-width="1.6"/>'
    ),
    "target": (
        '<circle cx="12" cy="12" r="8.2" fill="none" stroke="{c}" stroke-width="1.7"/>'
        '<circle cx="12" cy="12" r="3.6" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<circle cx="12" cy="12" r="1.2" fill="{c}"/>'
    ),
    "play": '<polygon points="7,4 20,12 7,20" fill="{c}"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" fill="{c}"/><rect x="14" y="4" width="4" height="16" fill="{c}"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" fill="{c}"/>',
    "prev": '<rect x="5" y="5" width="2.4" height="14" fill="{c}"/><polygon points="19,5 19,19 8,12" fill="{c}"/>',
    "next": '<polygon points="5,5 5,19 16,12" fill="{c}"/><rect x="16.6" y="5" width="2.4" height="14" fill="{c}"/>',
    "loop": (
        '<path d="M4 12a8 8 0 0 1 13.6-5.7" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round"/>'
        '<polyline points="20,4 20,9 15,9" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M20 12a8 8 0 0 1 -13.6 5.7" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round"/>'
        '<polyline points="4,20 4,15 9,15" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "refresh": (
        '<path d="M20 11A8 8 0 1 0 4 14" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round"/>'
        '<polyline points="4,6 4,12 10,12" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "copy": (
        '<rect x="4" y="4" width="12" height="12" rx="1.5" fill="none" stroke="{c}" stroke-width="1.8"/>'
        '<path d="M8 20h11a1 1 0 0 0 1-1V8" fill="none" stroke="{c}" stroke-width="1.8" stroke-linejoin="round"/>'
    ),
    "export": (
        '<path d="M12 3v11" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round"/>'
        '<polyline points="7,10 12,15 17,10" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        '<rect x="5" y="19" width="14" height="2" fill="{c}"/>'
    ),
    "undo": '<path d="M7 7L3 11l4 4M3 11h11.5a5.5 5.5 0 0 1 0 11H12" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "redo": '<path d="M17 7l4 4-4 4M21 11H9.5a5.5 5.5 0 0 0 0 11H12" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "add": '<line x1="12" y1="5" x2="12" y2="19" stroke="{c}" stroke-width="2.2" stroke-linecap="round"/><line x1="5" y1="12" x2="19" y2="12" stroke="{c}" stroke-width="2.2" stroke-linecap="round"/>',
    "backspace": (
        '<path d="M8 5L3 12l5 7h12a1 1 0 0 0 1-1V6a1 1 0 0 0 -1-1H8z" fill="none" stroke="{c}" stroke-width="1.8" stroke-linejoin="round"/>'
        '<line x1="10" y1="9" x2="16" y2="15" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>'
        '<line x1="16" y1="9" x2="10" y2="15" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>'
    ),
    "chevron-up": '<polyline points="6,15 12,9 18,15" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-down": '<polyline points="6,9 12,15 18,9" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-left": '<polyline points="15,6 9,12 15,18" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-right": '<polyline points="9,6 15,12 9,18" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "arrow": '<line x1="5" y1="19" x2="18" y2="6" stroke="{c}" stroke-width="2" stroke-linecap="round"/><polyline points="10,6 18,6 18,14" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "text": '<polyline points="5,7 5,5 19,5 19,7" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><line x1="12" y1="5" x2="12" y2="19" stroke="{c}" stroke-width="2" stroke-linecap="round"/><line x1="9" y1="19" x2="15" y2="19" stroke="{c}" stroke-width="2" stroke-linecap="round"/>',
    "arrow-up": '<line x1="12" y1="19" x2="12" y2="6" stroke="{c}" stroke-width="2" stroke-linecap="round"/><polyline points="6,11 12,5 18,11" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "arrow-down": '<line x1="12" y1="5" x2="12" y2="18" stroke="{c}" stroke-width="2" stroke-linecap="round"/><polyline points="6,13 12,19 18,13" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "crosshair": (
        '<circle cx="12" cy="12" r="3.2" fill="none" stroke="{c}" stroke-width="1.6"/>'
        '<line x1="12" y1="2" x2="12" y2="7.5" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        '<line x1="12" y1="16.5" x2="12" y2="22" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        '<line x1="2" y1="12" x2="7.5" y2="12" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        '<line x1="16.5" y1="12" x2="22" y2="12" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
}

_cache: Dict[Tuple[str, str, int], QIcon] = {}


def get_icon(name: str, color: str = DEFAULT_COLOR, size: int = 18) -> QIcon:
    """Returns a cached QIcon for `name`, rendered from inline SVG in the given color."""
    key = (name, color, size)
    cached = _cache.get(key)
    if cached is not None:
        return cached

    body = _ICON_BODIES.get(name)
    if body is None:
        return QIcon()

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="{size}" height="{size}">{body.format(c=color)}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(QSize(size, size))
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()

    icon = QIcon(pixmap)
    _cache[key] = icon
    return icon
