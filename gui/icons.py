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
    "move": '<path d="M12 3v18M3 12h18M12 3l-3 3M12 3l3 3M12 21l-3-3M12 21l3-3M3 12l3-3M3 12l3 3M21 12l-3-3M21 12l-3 3" fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    "load": '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19.5h14" fill="none" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" fill="none" stroke="{c}" stroke-width="2" stroke-linejoin="round"/>',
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
    "thermometer": (
        '<path d="M10 14.5V5a2 2 0 0 1 4 0v9.5a4 4 0 1 1-4 0z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="12" y1="9" x2="12" y2="16" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "contrast": (
        '<circle cx="12" cy="12" r="8.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="{c}"/>'
    ),
    "timelapse": (
        '<circle cx="12" cy="12" r="8.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="12,7 12,12 15.5,14" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "swipe": (
        '<rect x="3.5" y="5" width="17" height="14" rx="1.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="12" y1="5" x2="12" y2="19" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="9,10 7,12 9,14" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="15,10 17,12 15,14" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "link": (
        '<rect x="3" y="6" width="7.5" height="12" rx="1.2" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="13.5" y="6" width="7.5" height="12" rx="1.2" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="10.5" y1="12" x2="13.5" y2="12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "ramp": (
        '<rect x="3" y="8" width="3.6" height="8" fill="{c}" opacity="0.25"/><rect x="6.6" y="8" width="3.6" height="8" fill="{c}" opacity="0.45"/><rect x="10.2" y="8" width="3.6" height="8" fill="{c}" opacity="0.65"/><rect x="13.8" y="8" width="3.6" height="8" fill="{c}" opacity="0.85"/><rect x="17.4" y="8" width="3.6" height="8" fill="{c}"/>'
    ),
    "sliders": (
        '<line x1="4" y1="7" x2="20" y2="7" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="4" y1="12" x2="20" y2="12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="4" y1="17" x2="20" y2="17" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="9" cy="7" r="2" fill="{c}"/><circle cx="15" cy="12" r="2" fill="{c}"/><circle cx="8" cy="17" r="2" fill="{c}"/>'
    ),
    "aoi": (
        '<polygon points="5,6 17,4 20,14 12,20 4,15" stroke-dasharray="3 2.4" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="12" cy="12" r="1.8" fill="{c}"/>'
    ),
    "noise": (
        '<polyline points="2,12 5,6 8,17 11,8 14,15 17,10 22,12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "frames": (
        '<rect x="3" y="3" width="13" height="13" rx="1.2" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="8" y="8" width="13" height="13" rx="1.2" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "align": (
        '<rect x="3.5" y="3.5" width="12" height="12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="8.5" y="8.5" width="12" height="12" stroke-dasharray="2.5 2" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "expand": (
        '<polyline points="4,9 4,4 9,4" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="15,4 20,4 20,9" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="20,15 20,20 15,20" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="9,20 4,20 4,15" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="9" y="9" width="6" height="6" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "merge": (
        '<circle cx="9" cy="12" r="5.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="15" cy="12" r="5.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "calc": (
        '<rect x="5" y="3" width="14" height="18" rx="1.8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="8" y1="8" x2="16" y2="8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="8.5" y1="12.5" x2="10" y2="12.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="14" y1="12.5" x2="15.5" y2="12.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="8.5" y1="16.5" x2="10" y2="16.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="14" y1="16.5" x2="15.5" y2="16.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "grid": (
        '<rect x="4" y="4" width="16" height="16" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="9.3" y1="4" x2="9.3" y2="20" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="14.7" y1="4" x2="14.7" y2="20" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="4" y1="9.3" x2="20" y2="9.3" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="4" y1="14.7" x2="20" y2="14.7" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "crop": (
        '<polyline points="7,3 7,17 21,17" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="3,7 17,7 17,21" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "dots": (
        '<circle cx="6" cy="6" r="1.8" fill="{c}"/><circle cx="12" cy="6" r="1.8" fill="{c}"/><circle cx="18" cy="6" r="1.8" fill="{c}"/><circle cx="6" cy="12" r="1.8" fill="{c}"/><circle cx="12" cy="12" r="1.8" fill="{c}"/><circle cx="18" cy="12" r="1.8" fill="{c}"/><circle cx="6" cy="18" r="1.8" fill="{c}"/><circle cx="12" cy="18" r="1.8" fill="{c}"/><circle cx="18" cy="18" r="1.8" fill="{c}"/>'
    ),
    "pin": (
        '<path d="M12 21s-6.5-6-6.5-11a6.5 6.5 0 0 1 13 0c0 5-6.5 11-6.5 11z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="12" cy="10" r="2.3" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "classes": (
        '<rect x="4" y="4" width="16" height="3.4" fill="{c}"/><rect x="4" y="10.3" width="11" height="3.4" fill="{c}" opacity="0.75"/><rect x="4" y="16.6" width="6" height="3.4" fill="{c}" opacity="0.5"/>'
    ),
    "swap": (
        '<line x1="4" y1="8" x2="19" y2="8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="15,4 19,8 15,12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="20" y1="16" x2="5" y2="16" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="9,12 5,16 9,20" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "alert": (
        '<path d="M12 3.5L21.5 20h-19z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="12" y1="10" x2="12" y2="14.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="12" cy="17.3" r="0.9" fill="{c}"/>'
    ),
    "mask": (
        '<rect x="3.5" y="3.5" width="17" height="17" rx="1.2" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M8 15c0-4 2-7 5-7s3 3 2 5-3 4-5 3z" fill="{c}"/>'
    ),
    "hotspot": (
        '<circle cx="12" cy="12" r="9" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none" opacity="0.5"/><circle cx="12" cy="12" r="5.8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none" opacity="0.8"/><circle cx="12" cy="12" r="2.6" fill="{c}"/>'
    ),
    "trend": (
        '<polyline points="3,17 9,11 13,14 21,6" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="15,6 21,6 21,12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "delta": (
        '<path d="M12 4L21 19H3z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "slope": (
        '<line x1="3" y1="19" x2="21" y2="19" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M3 19L21 6" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M9 19a6 6 0 0 0-1.3-3.7" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "zones": (
        '<polygon points="4,8 12,4 20,9 17,19 7,19" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="12" y1="4" x2="12" y2="19" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none" opacity="0.5"/><line x1="4" y1="12.5" x2="19" y2="12.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none" opacity="0.5"/>'
    ),
    "daynight": (
        '<circle cx="12" cy="12" r="8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M12 4a8 8 0 0 1 0 16z" fill="{c}"/>'
    ),
    "cube3d": (
        '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="4,7.5 12,12 20,7.5" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="12" y1="12" x2="12" y2="21" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "document": (
        '<path d="M6 3h8l4 4v14H6z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="14,3 14,7 18,7" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="9" y1="12" x2="15" y2="12" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="9" y1="16" x2="15" y2="16" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "vectorize": (
        '<polygon points="5,17 8,6 17,5 20,14 12,19" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="5" cy="17" r="1.6" fill="{c}"/><circle cx="8" cy="6" r="1.6" fill="{c}"/><circle cx="17" cy="5" r="1.6" fill="{c}"/><circle cx="20" cy="14" r="1.6" fill="{c}"/><circle cx="12" cy="19" r="1.6" fill="{c}"/>'
    ),
    "vector-io": (
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="9,14 12,11 15,14" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><line x1="12" y1="11" x2="12" y2="17" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "profile": (
        '<polyline points="3,20 3,4" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="3,20 21,20" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><polyline points="5,16 9,9 13,13 17,6 20,9" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "database": (
        '<ellipse cx="12" cy="6" rx="7" ry="2.8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M5 6v12c0 1.6 3.1 2.8 7 2.8s7-1.2 7-2.8V6" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><path d="M5 12c0 1.6 3.1 2.8 7 2.8s7-1.2 7-2.8" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
    "utilities": (
        '<rect x="4" y="4" width="6.5" height="6.5" rx="1" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1" stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
    ),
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
