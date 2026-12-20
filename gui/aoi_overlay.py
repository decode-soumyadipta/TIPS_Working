"""A drawn area of interest that stays on the map until the user clears it.

``AoiOverlay`` owns the map graphics. ``AoiBar`` is the small control strip for
a tool panel: a Show / hide checkbox and a Clear button.
"""

from __future__ import annotations

from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QCheckBox, QHBoxLayout, QPushButton, QWidget
from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsWkbTypes
from qgis.gui import QgsRubberBand

try:
    from .canvas_tools import to_crs
    from .styles import SECONDARY_BUTTON_STYLE
except (ImportError, ValueError):
    from gui.canvas_tools import to_crs
    from gui.styles import SECONDARY_BUTTON_STYLE

GOLD = QColor(233, 176, 78)


class AoiOverlay:
    """Persistent outline of one or more areas, redrawn when the map CRS changes."""

    def __init__(self, canvas, color=GOLD):
        self.canvas = canvas
        self.color = QColor(color)
        self._items = []          # [(QgsGeometry, crs)]
        self._bands = []
        self._visible = True
        try:
            canvas.destinationCrsChanged.connect(self._redraw)
        except Exception:
            pass

    @property
    def visible(self):
        return self._visible

    def has_any(self):
        return bool(self._items)

    def set_areas(self, items):
        """Replace everything with ``[(geometry, crs), ...]``."""
        self._items = [(QgsGeometry(g), crs) for g, crs in items if g is not None and not g.isNull()]
        self._redraw()

    def clear(self):
        self._items = []
        self._redraw()

    def set_visible(self, on):
        self._visible = bool(on)
        self._redraw()

    def _drop_bands(self):
        for band in self._bands:
            try:
                self.canvas.scene().removeItem(band)
            except Exception:
                pass
        self._bands = []

    def _redraw(self, *args):
        self._drop_bands()
        if not self._visible:
            return
        dest = self.canvas.mapSettings().destinationCrs()
        for geom, crs in self._items:
            g = to_crs(geom, crs, dest)
            band = QgsRubberBand(self.canvas, QgsWkbTypes.PolygonGeometry)
            band.setStrokeColor(self.color)
            fill = QColor(self.color)
            fill.setAlpha(40)
            band.setFillColor(fill)
            band.setWidth(2)
            band.setToGeometry(g, QgsCoordinateReferenceSystem())
            self._bands.append(band)

    def remove(self):
        self._items = []
        self._drop_bands()


class AoiBar(QWidget):
    """Show / hide and Clear for an overlay. ``on_clear`` also resets the tool's own state."""

    def __init__(self, overlay, on_clear=None, label="Show area on map", parent=None):
        super().__init__(parent)
        self.overlay = overlay
        self._on_clear = on_clear
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.show_box = QCheckBox(label)
        self.show_box.setChecked(True)
        self.show_box.toggled.connect(self._toggled)
        self.clear_btn = QPushButton("Clear area")
        self.clear_btn.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.clear_btn.clicked.connect(self.clear)
        lay.addWidget(self.show_box, 1)
        lay.addWidget(self.clear_btn)
        self.refresh()

    def _toggled(self, on):
        self.overlay.set_visible(on)

    def clear(self):
        self.overlay.clear()
        if self._on_clear:
            self._on_clear()
        self.refresh()

    def refresh(self):
        """Call after the overlay changes so the controls reflect it."""
        has = self.overlay.has_any()
        self.clear_btn.setEnabled(has)
