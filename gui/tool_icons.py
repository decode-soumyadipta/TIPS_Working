"""
TIPS colour tool icons
======================
Theme-matched flat SVG icons (shades from white to violet), one per tool, shown in the navigator. Each
icon is drawn to say what its tool does (a thermometer for temperature
conversion, a rainbow bar for the colour ramp, a pencil for drawing, ...). They
are transparent, scale cleanly and are rendered once and cached.
"""
from __future__ import annotations

from typing import Dict

from qgis.PyQt.QtCore import QByteArray, Qt
from qgis.PyQt.QtGui import QIcon, QPainter, QPixmap
from qgis.PyQt.QtSvg import QSvgRenderer

B, G, R, O, Y, P, C, K, S, D = ("#B39DFF", "#E6DEFF", "#8B6FE0", "#C9B8FF", "#FFFFFF",
                                "#9D7BFF", "#D4C6FF", "#A98BFF", "#A39CC0", "#2E2848")


def _grad(i, stops, x2="1", y2="0"):
    st = "".join('<stop offset="{}" stop-color="{}"/>'.format(o, c) for o, c in stops)
    return '<linearGradient id="{}" x1="0" y1="0" x2="{}" y2="{}">{}</linearGradient>'.format(i, x2, y2, st)


_ICONS: Dict[str, str] = {
    "profile_widget": (
        '<rect x="2.5" y="2.5" width="19" height="19" rx="3" fill="#27223D"/>'
        '<path d="M5 18V6M5 18h14" stroke="#8F88AE" stroke-width="1.4" fill="none" stroke-linecap="round"/>'
        '<polyline points="6.5,15 10,9.5 13,13 18,6.5" stroke="#C9B8FF" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        '<circle cx="10" cy="9.5" r="1.5" fill="#8B6FE0"/><circle cx="18" cy="6.5" r="1.5" fill="#8B6FE0"/>'),
    "reproject_widget": (
        '<circle cx="12" cy="12" r="9.5" fill="#B39DFF"/>'
        '<path d="M7 6c2-1.5 4-1 5 .5s-1 2.5-2 3.5-3 .5-4 2-1.2-4.5 1-6z" fill="#E6DEFF"/>'
        '<path d="M13 13c2-.5 4 0 5 2s-1 4.5-3 5-2-3-2-7z" fill="#E6DEFF"/>'
        '<ellipse cx="12" cy="12" rx="4" ry="9.5" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="1"/>'
        '<line x1="2.5" y1="12" x2="21.5" y2="12" stroke="#fff" stroke-opacity=".45" stroke-width="1"/>'),
    "statistics_widget": (
        '<rect x="3" y="12" width="4.6" height="8" rx="1" fill="#B39DFF"/>'
        '<rect x="9.7" y="6" width="4.6" height="14" rx="1" fill="#E6DEFF"/>'
        '<rect x="16.4" y="9" width="4.6" height="11" rx="1" fill="#C9B8FF"/>'
        '<line x1="2.5" y1="21" x2="21.5" y2="21" stroke="#A39CC0" stroke-width="1.5" stroke-linecap="round"/>'),
    "kelvin_widget": (
        '<rect x="9.5" y="2.5" width="5" height="12.5" rx="2.5" fill="#F4F1FB"/>'
        '<circle cx="12" cy="17" r="4.6" fill="#8B6FE0"/>'
        '<rect x="11" y="7" width="2" height="10" rx="1" fill="#8B6FE0"/>'
        '<path d="M16 5h3M16 8h2M16 11h3" stroke="#A39CC0" stroke-width="1.3" stroke-linecap="round"/>'),
    "contrast_widget": (
        '<circle cx="12" cy="12" r="9.5" fill="#2E2848" stroke="#A39CC0" stroke-width="1"/>'
        '<path d="M12 2.5a9.5 9.5 0 0 1 0 19z" fill="#FFFFFF"/>'
        '<circle cx="12" cy="12" r="9.5" fill="none" stroke="#fff" stroke-opacity=".5" stroke-width="1"/>'),
    "swipe_widget": (
        '<rect x="2.5" y="4.5" width="9.5" height="15" rx="2" fill="#B39DFF"/>'
        '<rect x="12" y="4.5" width="9.5" height="15" rx="2" fill="#C9B8FF"/>'
        '<rect x="11" y="3" width="2" height="18" rx="1" fill="#fff"/>'
        '<circle cx="12" cy="12" r="3.3" fill="#fff"/><path d="M10.7 12l1-1v2zM13.3 12l-1-1v2z" fill="#2E2848"/>'),
    "geolink_widget": (
        '<rect x="2.5" y="5" width="8.5" height="12" rx="1.8" fill="#E6DEFF"/>'
        '<rect x="13" y="7" width="8.5" height="12" rx="1.8" fill="#B39DFF"/>'
        '<path d="M9 11.5l6 1" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>'
        '<circle cx="9" cy="11.5" r="1.8" fill="#FFFFFF"/><circle cx="15" cy="12.5" r="1.8" fill="#FFFFFF"/>'),
    "color_ramp_widget": (
        '<defs>' + _grad("rb", [(0, "#8B6FE0"), (.2, "#B39DFF"), (.4, "#E6DEFF"), (.6, "#FFFFFF"), (.8, "#B39DFF"), (1, "#8B6FE0")]) + '</defs>'
        '<rect x="2.5" y="7" width="19" height="10" rx="2.5" fill="url(#rb)"/>'
        '<rect x="2.5" y="7" width="19" height="10" rx="2.5" fill="none" stroke="#fff" stroke-opacity=".5"/>'),
    "layer_display_widget": (
        '<rect x="2.5" y="4" width="19" height="3" rx="1.5" fill="#6F6890"/>'
        '<rect x="2.5" y="10.5" width="19" height="3" rx="1.5" fill="#6F6890"/>'
        '<rect x="2.5" y="17" width="19" height="3" rx="1.5" fill="#6F6890"/>'
        '<circle cx="8" cy="5.5" r="3" fill="#8B6FE0"/><circle cx="15.5" cy="12" r="3" fill="#E6DEFF"/><circle cx="10" cy="18.5" r="3" fill="#B39DFF"/>'),
    "aoi_widget": (
        '<polygon points="4,8 13,3.5 20.5,9 18,19 7,20" fill="#E6DEFF" fill-opacity=".35" stroke="#E6DEFF" stroke-width="1.8" stroke-dasharray="3 2" stroke-linejoin="round"/>'
        '<circle cx="12.5" cy="12.5" r="3.2" fill="#8B6FE0"/><circle cx="12.5" cy="12.5" r="1.2" fill="#F1ECFF"/>'),
    "noise_widget": (
        '<circle cx="4.5" cy="14" r="1.2" fill="#A39CC0"/><circle cx="7" cy="8" r="1.2" fill="#A39CC0"/><circle cx="10" cy="16" r="1.2" fill="#A39CC0"/>'
        '<circle cx="13" cy="7" r="1.2" fill="#A39CC0"/><circle cx="16" cy="15" r="1.2" fill="#A39CC0"/><circle cx="19" cy="9" r="1.2" fill="#A39CC0"/>'
        '<path d="M2.5 12c3-3 5.500 3 8.500 0s5.500-3 10 0" stroke="#D4C6FF" stroke-width="2.4" fill="none" stroke-linecap="round"/>'),
    "coreg_widget": (
        '<rect x="3" y="3" width="12" height="12" rx="1.5" fill="#B39DFF"/>'
        '<rect x="9" y="9" width="12" height="12" rx="1.5" fill="#C9B8FF" fill-opacity=".9"/>'
        '<path d="M12 3v18M3 12h18" stroke="#fff" stroke-width="1.2" stroke-opacity=".8"/>'
        '<circle cx="12" cy="12" r="2.4" fill="none" stroke="#fff" stroke-width="1.6"/>'),
    "sr_widget": (
        '<rect x="2.5" y="12.5" width="8" height="8" rx="1" fill="#D9CEFF"/>'
        '<rect x="11" y="2.5" width="10.5" height="10.5" rx="1.5" fill="#9D7BFF"/>'
        '<path d="M5 11l5-5M10 6v3.5M10 6H6.500" stroke="#A98BFF" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M14 8h4M16 6v4" stroke="#fff" stroke-width="1.4" stroke-linecap="round"/>'),
    "fusion_widget": (
        '<circle cx="9" cy="12" r="6.5" fill="#8B6FE0" fill-opacity=".85"/>'
        '<circle cx="15" cy="12" r="6.5" fill="#B39DFF" fill-opacity=".85"/>'
        '<path d="M12 6.800a6.500 6.500 0 0 1 0 10.400a6.500 6.500 0 0 1 0-10.400z" fill="#9D7BFF"/>'),
    "calculator_widget": (
        '<rect x="4.500" y="2.500" width="15" height="19" rx="2.500" fill="#B39DFF"/>'
        '<rect x="7" y="5" width="10" height="4.500" rx="1" fill="#F1ECFF"/>'
        '<g fill="#fff"><circle cx="8.500" cy="13" r="1.200"/><circle cx="12" cy="13" r="1.200"/><circle cx="8.500" cy="17" r="1.200"/><circle cx="12" cy="17" r="1.200"/></g>'
        '<rect x="14.800" y="11.800" width="2.400" height="6.400" rx="1.200" fill="#C9B8FF"/>'),
    "aggregate_widget": (
        '<rect x="3" y="3" width="8.500" height="8.500" rx="1.500" fill="#CDBEFF"/><rect x="12.500" y="3" width="8.500" height="8.500" rx="1.500" fill="#E6DEFF"/>'
        '<rect x="3" y="12.500" width="8.500" height="8.500" rx="1.500" fill="#E6DEFF"/><rect x="12.500" y="12.500" width="8.500" height="8.500" rx="1.500" fill="#9D7BFF"/>'),
    "extract_mask_widget": (
        '<rect x="3" y="3" width="18" height="18" rx="2" fill="#6F6890"/>'
        '<rect x="8" y="8" width="11" height="11" fill="#E6DEFF"/>'
        '<path d="M7 2v15h15M2 7h15v15" stroke="#C9B8FF" stroke-width="2" fill="none" stroke-linecap="round"/>'),
    "raster_to_point_widget": (
        '<rect x="2.500" y="2.500" width="19" height="19" rx="2.500" fill="#2E2848"/>'
        '<g><circle cx="7" cy="7" r="1.800" fill="#E6DEFF"/><circle cx="12" cy="7" r="1.800" fill="#FFFFFF"/><circle cx="17" cy="7" r="1.800" fill="#8B6FE0"/>'
        '<circle cx="7" cy="12" r="1.800" fill="#D4C6FF"/><circle cx="12" cy="12" r="1.800" fill="#E6DEFF"/><circle cx="17" cy="12" r="1.800" fill="#C9B8FF"/>'
        '<circle cx="7" cy="17" r="1.800" fill="#B39DFF"/><circle cx="12" cy="17" r="1.800" fill="#D4C6FF"/><circle cx="17" cy="17" r="1.800" fill="#E6DEFF"/></g>'),
    "extract_values_widget": (
        '<rect x="2.500" y="12" width="19" height="9" rx="2" fill="#B39DFF" fill-opacity=".5"/>'
        '<path d="M12 2.500c-3.500 0-6 2.500-6 5.800 0 4 6 10 6 10s6-6 6-10c0-3.300-2.500-5.800-6-5.800z" fill="#8B6FE0"/>'
        '<circle cx="12" cy="8.300" r="2.400" fill="#fff"/>'),
    "classification_widget": (
        '<rect x="3" y="3.500" width="18" height="4.200" rx="1.500" fill="#8B6FE0"/>'
        '<rect x="3" y="9.900" width="13" height="4.200" rx="1.500" fill="#C9B8FF"/>'
        '<rect x="3" y="16.300" width="8" height="4.200" rx="1.500" fill="#E6DEFF"/>'),
    "reclassify_widget": (
        '<path d="M4 9a8 8 0 0 1 14-3.200" stroke="#B39DFF" stroke-width="2.600" fill="none" stroke-linecap="round"/><path d="M19 2.500v5h-5z" fill="#B39DFF"/>'
        '<path d="M20 15a8 8 0 0 1-14 3.200" stroke="#E6DEFF" stroke-width="2.600" fill="none" stroke-linecap="round"/><path d="M5 21.500v-5h5z" fill="#E6DEFF"/>'),
    "histogram_widget": (
        '<rect x="3" y="14" width="3.200" height="6" fill="#B39DFF"/><rect x="6.500" y="9" width="3.200" height="11" fill="#D4C6FF"/>'
        '<rect x="10" y="3.500" width="3.200" height="16.500" fill="#E6DEFF"/><rect x="13.500" y="8" width="3.200" height="12" fill="#FFFFFF"/>'
        '<rect x="17" y="15" width="3.200" height="5" fill="#8B6FE0"/><line x1="2.500" y1="21" x2="21.500" y2="21" stroke="#A39CC0" stroke-width="1.400"/>'),
    "anomaly_widget": (
        '<path d="M12 2.800L22 20.500H2z" fill="#FFFFFF" stroke="#C9B8FF" stroke-width="1.200" stroke-linejoin="round"/>'
        '<rect x="11" y="9" width="2" height="6" rx="1" fill="#6A4FC4"/><circle cx="12" cy="17.500" r="1.200" fill="#6A4FC4"/>'),
    "activity_mask_widget": (
        '<rect x="2.500" y="2.500" width="19" height="19" rx="2.500" fill="#2E2848"/>'
        '<path d="M12 4c1 3 4.500 4.500 4.500 9a4.500 4.500 0 0 1-9 0c0-2 1-3 2-4 0 2 1 2.500 1.500 2.500C11 9.500 11 7 12 4z" fill="#B39DFF"/>'
        '<path d="M12 12c.800 1.200 2 1.800 2 3.300a2 2 0 0 1-4 0c0-1 .8-1.600 1.200-2.200.2.600.5.800.8.900z" fill="#FFFFFF"/>'),
    "hotspot_widget": (
        '<defs><radialGradient id="hs"><stop offset="0" stop-color="#FFFFFF"/><stop offset=".35" stop-color="#B39DFF"/><stop offset=".7" stop-color="#8B6FE0"/><stop offset="1" stop-color="#3A2F66" stop-opacity="0"/></radialGradient></defs>'
        '<circle cx="12" cy="12" r="10" fill="url(#hs)"/>'),
    "gradient_widget": (
        '<defs>' + _grad("gr", [(0, "#B39DFF"), (.5, "#FFFFFF"), (1, "#8B6FE0")]) + '</defs>'
        '<path d="M2.500 20.500L21.500 20.500 21.500 4.500z" fill="url(#gr)"/>'
        '<path d="M2.500 20.500L21.500 4.500" stroke="#fff" stroke-width="1.400" stroke-linecap="round"/>'),
    "zonal_widget": (
        '<polygon points="4,8 12,3.500 20.500,9 17.500,19.500 6.500,20" fill="#E6DEFF" fill-opacity=".45" stroke="#E6DEFF" stroke-width="1.800" stroke-linejoin="round"/>'
        '<path d="M12 3.500v16M5 13.500h14" stroke="#fff" stroke-opacity=".6" stroke-width="1"/>'
        '<text x="12" y="15.500" font-size="9" font-weight="bold" text-anchor="middle" fill="#fff" font-family="Arial">&#931;</text>'),
    "reporting_widget": (
        '<path d="M5.500 2.500h9l4.500 4.500v14.500h-13.500z" fill="#fff"/>'
        '<path d="M14.500 2.500v4.500h4.500z" fill="#D6D0E8"/>'
        '<rect x="5.500" y="2.500" width="9" height="3" fill="#B39DFF"/>'
        '<rect x="8" y="9" width="8" height="1.800" rx=".9" fill="#C9B8FF"/><rect x="8" y="12.500" width="8" height="1.800" rx=".9" fill="#E6DEFF"/><rect x="8" y="16" width="5" height="1.800" rx=".9" fill="#8B6FE0"/>'),
    "vectorize_widget": (
        '<polygon points="4.500,16.500 7,6 16.500,4.500 20,13 12.500,19.500" fill="#D4C6FF" fill-opacity=".4" stroke="#D4C6FF" stroke-width="1.800" stroke-linejoin="round"/>'
        '<g fill="#fff" stroke="#6A4FC4" stroke-width="1.300"><circle cx="4.500" cy="16.500" r="2"/><circle cx="7" cy="6" r="2"/><circle cx="16.500" cy="4.500" r="2"/><circle cx="20" cy="13" r="2"/><circle cx="12.500" cy="19.500" r="2"/></g>'),
    "vector_manager_widget": (
        '<path d="M2.500 7a2 2 0 0 1 2-2h4.500l2 2.500h8.500a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2z" fill="#E6DEFF"/>'
        '<path d="M2.500 10h19v8a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2z" fill="#C9B8FF"/>'
        '<path d="M12 12.500v5M9.500 15l2.500 2.800 2.500-2.800" stroke="#fff" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'),
    "draw_widget": (
        '<path d="M3 21l1.200-4.800L16 4.500l4 4L8.200 20.200z" fill="#FFFFFF"/>'
        '<path d="M16 4.500l1.800-1.800a1.500 1.500 0 0 1 2.100 0l1.400 1.400a1.500 1.500 0 0 1 0 2.100L20 8.500z" fill="#A98BFF"/>'
        '<path d="M3 21l1.200-4.800 3.600 3.600z" fill="#FFFFFF"/><path d="M3 21l.6-2.400 1.800 1.800z" fill="#2E2848"/>'
        '<path d="M16 4.500l4 4" stroke="#C9B8FF" stroke-width="1"/>'),
    "pixel_picker_widget": (
        '<rect x="3" y="3" width="18" height="18" rx="2" fill="#2E2848"/>'
        '<g fill="#B39DFF"><rect x="5" y="5" width="4" height="4"/><rect x="13" y="13" width="4" height="4"/></g><g fill="#E6DEFF"><rect x="9" y="9" width="4" height="4"/></g><g fill="#C9B8FF"><rect x="13" y="5" width="4" height="4"/><rect x="5" y="13" width="4" height="4"/></g>'
        '<circle cx="12" cy="12" r="6.500" fill="none" stroke="#8B6FE0" stroke-width="1.600"/><path d="M12 3.500v4M12 16.500v4M3.500 12h4M16.500 12h4" stroke="#8B6FE0" stroke-width="1.600" stroke-linecap="round"/>'),
    "timeseries_widget": (
        '<circle cx="12" cy="12" r="9.500" fill="#fff" stroke="#B39DFF" stroke-width="2.400"/>'
        '<path d="M12 6v6l4 2.500" stroke="#2E2848" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        '<circle cx="12" cy="2.800" r="1.100" fill="#8B6FE0"/><circle cx="21.200" cy="12" r="1.100" fill="#E6DEFF"/><circle cx="12" cy="21.200" r="1.100" fill="#C9B8FF"/>'),
    "frame_stack_widget": (
        '<rect x="2.500" y="2.500" width="13" height="13" rx="2" fill="#9D7BFF" fill-opacity=".55" stroke="#9D7BFF" stroke-width="1.400"/>'
        '<rect x="6" y="6" width="13" height="13" rx="2" fill="#B39DFF" fill-opacity=".6" stroke="#B39DFF" stroke-width="1.400"/>'
        '<rect x="9.500" y="9.500" width="12" height="12" rx="2" fill="#C9B8FF" stroke="#fff" stroke-width="1.200"/>'),
    "trend_widget": (
        '<rect x="2.500" y="2.500" width="19" height="19" rx="3" fill="#27223D"/>'
        '<polyline points="5,17 10,12 13,14.500 19,7" stroke="#E6DEFF" stroke-width="2.200" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M14.500 6.500H19.500V11.500z" fill="#E6DEFF"/>'),
    "change_widget": (
        '<rect x="2.500" y="6" width="12" height="12" rx="1.500" fill="#8B6FE0" fill-opacity=".8"/>'
        '<rect x="9.500" y="6" width="12" height="12" rx="1.500" fill="#E6DEFF" fill-opacity=".8"/>'
        '<path d="M9.500 6h5v12h-5z" fill="#FFFFFF"/>'),
    "diurnal_widget": (
        '<circle cx="12" cy="12" r="9.500" fill="#4B3A8F"/>'
        '<path d="M12 2.500a9.500 9.500 0 0 1 0 19z" fill="#FFFFFF"/>'
        '<circle cx="7.500" cy="9" r="1" fill="#fff"/><circle cx="8.500" cy="15" r=".8" fill="#fff"/>'
        '<path d="M17 9.500l1.500-1M17.500 12h2M17 14.500l1.500 1" stroke="#B39DFF" stroke-width="1.300" stroke-linecap="round"/>'),
    "surface_widget": (
        '<defs>' + _grad("sf", [(0, "#B39DFF"), (.5, "#E6DEFF"), (1, "#8B6FE0")], "0", "1") + '</defs>'
        '<path d="M12 2.500l9 5v9l-9 5-9-5v-9z" fill="url(#sf)"/>'
        '<path d="M3 7.500l9 5 9-5M12 12.500v9" stroke="#fff" stroke-opacity=".75" stroke-width="1.300" fill="none"/>'
        '<path d="M12 2.500l9 5-9 5-9-5z" fill="#fff" fill-opacity=".22"/>'),
    "open_widget": (
        '<ellipse cx="12" cy="6" rx="7.500" ry="3" fill="#CDBEFF"/>'
        '<path d="M4.500 6v11.500c0 1.700 3.400 3 7.500 3s7.500-1.300 7.500-3V6c0 1.700-3.400 3-7.500 3S4.500 7.700 4.500 6z" fill="#B39DFF"/>'
        '<path d="M4.500 11.500c0 1.700 3.400 3 7.500 3s7.500-1.300 7.500-3" stroke="#E4DCFF" stroke-width="1" fill="none"/>'
        '<circle cx="18" cy="18" r="5" fill="#E6DEFF"/><path d="M18 15.500v5M15.800 18.500L18 20.700l2.200-2.200" stroke="#fff" stroke-width="1.700" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'),
}

_cache: Dict[tuple, QIcon] = {}


def has_tool_icon(attr: str) -> bool:
    return attr in _ICONS


def tool_icon(attr: str, size: int = 17, pad_right: int = 9) -> QIcon:
    """Colour icon for a tool, with clear space on its right so the title is not crowded."""
    key = (attr, size, pad_right)
    if key in _cache:
        return _cache[key]
    body = _ICONS.get(attr)
    if body is None:
        return QIcon()
    scale = 4  # render large, then let Qt smooth it down: crisp on high-DPI screens
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{}</svg>'.format(body)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    big = QPixmap(size * scale, size * scale)
    big.fill(Qt.transparent)
    painter = QPainter(big)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter)
    painter.end()
    glyph = big.scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    pm = QPixmap(size + pad_right, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.drawPixmap(0, 0, glyph)
    painter.end()
    icon = QIcon(pm)
    _cache[key] = icon
    return icon
