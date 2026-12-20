"""Layer pickers that never hide a layer, only fade out the ones that cannot be used.

* role "thermal": every raster is listed. Multi-band rasters are greyed out and cannot be
  picked, because TIPS tools work on one thermal band (the tooltip says why).
* role "eo": every raster is listed. Single-band rasters that clearly hold temperatures are
  greyed out, because these fields expect optical / EO imagery.
* role "any": every raster is listed and selectable.

Nothing is decided from a file name. Anything that is not clearly the wrong kind stays
selectable, so a useful layer is never refused.
"""
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QCursor
from qgis.PyQt.QtWidgets import QStyle, QStyledItemDelegate, QToolTip
from qgis.core import Qgis, QgsProject, QgsRasterLayer, QgsRasterBandStats
from qgis.gui import QgsMapLayerComboBox

try:
    from .qgis_compat import set_layer_filters
except ImportError:
    from gui.qgis_compat import set_layer_filters


def _is_float_type(dt):
    name = getattr(dt, "name", None)
    if isinstance(name, str):
        return "float" in name.lower()
    try:
        return int(dt) in (6, 7, 10, 11)          # Float32, Float64, CFloat32, CFloat64
    except (TypeError, ValueError):
        return False


def looks_thermal(layer):
    """True when a single-band raster clearly holds temperatures (K or deg C)."""
    try:
        if layer.bandCount() != 1:
            return False
        dp = layer.dataProvider()
        label = (dp.generateBandName(1) or "") + " " + (layer.dataProvider().bandDescription(1)
                                                        if hasattr(dp, "bandDescription") else "")
        if "temperature" in label.lower():
            return True
        if not _is_float_type(dp.dataType(1)):
            return False
        st = dp.bandStatistics(1, QgsRasterBandStats.Min | QgsRasterBandStats.Max, layer.extent(), 100000)
        lo, hi = st.minimumValue, st.maximumValue
        return (150.0 <= lo and hi <= 450.0) or (-120.0 <= lo and hi <= 150.0 and hi - lo > 1.0)
    except Exception:
        return False


class _FadeDelegate(QStyledItemDelegate):
    def __init__(self, combo):
        super().__init__(combo)
        self.combo = combo

    def _reason(self, index):
        return self.combo.reason_for_row(index.row())

    def paint(self, painter, option, index):
        if self._reason(index):
            option.state &= ~QStyle.State_Enabled
            option.state &= ~QStyle.State_MouseOver
            painter.setOpacity(0.45)
        super().paint(painter, option, index)
        painter.setOpacity(1.0)

    def helpEvent(self, event, view, option, index):
        r = self._reason(index)
        if r:
            QToolTip.showText(event.globalPos(), r, view)
            return True
        return super().helpEvent(event, view, option, index)


class LayerCombo(QgsMapLayerComboBox):
    def __init__(self, parent=None, role="any", allow_empty=False):
        super().__init__(parent)
        self.role = role
        set_layer_filters(self, "RasterLayer")
        self.setAllowEmptyLayer(allow_empty)
        self._cache = {}
        self._busy = False
        self._last_ok = None
        self.view().setItemDelegate(_FadeDelegate(self))
        self.currentIndexChanged.connect(self._guard)
        m = self.model()
        for sig in ("rowsInserted", "rowsRemoved", "modelReset"):
            getattr(m, sig).connect(lambda *_: QTimer.singleShot(0, self._ensure_ok))
        QTimer.singleShot(0, self._ensure_ok)

    # -- rules ----------------------------------------------------------------
    def reason(self, layer):
        if layer is None or not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            return None
        key = layer.id()
        if key in self._cache:
            return self._cache[key]
        r = None
        if self.role == "thermal" and layer.bandCount() > 1:
            r = ("{} bands. TIPS thermal tools work on one thermal band, so this layer is not offered here. "
                 "Extract the thermal band first (Raster > Conversion > Translate, or Layer > Save As)."
                 .format(layer.bandCount()))
        elif self.role == "eo" and looks_thermal(layer):
            r = "This is a thermal (temperature) raster. This field expects optical / EO imagery."
        self._cache[key] = r
        return r

    def layer_at(self, row):
        try:
            return self.layer(row)
        except Exception:
            return None

    def reason_for_row(self, row):
        return self.reason(self.layer_at(row))

    # -- behaviour --------------------------------------------------------------
    def _first_ok(self):
        for i in range(self.count()):
            lyr = self.layer_at(i)
            if lyr is not None and not self.reason(lyr):
                return i
        return None

    def _ensure_ok(self):
        if self.reason(super().currentLayer()):
            j = self._first_ok()
            if j is not None:
                self._busy = True
                self.setCurrentIndex(j)
                self._busy = False
        self._last_ok = self.currentIndex()

    def _guard(self, i):
        if self._busy:
            return
        r = self.reason(self.layer_at(i))
        if not r:
            self._last_ok = i
            return
        QToolTip.showText(QCursor.pos(), r, self)
        self._busy = True
        j = self._last_ok if (self._last_ok is not None and not self.reason(self.layer_at(self._last_ok))) else self._first_ok()
        if j is not None:
            self.setCurrentIndex(j)
        self._busy = False

    def currentLayer(self):
        lyr = super().currentLayer()
        return None if self.reason(lyr) else lyr


def add_unusable_rasters(list_widget):
    """List multi-band rasters at the end of a checkable raster list, greyed out and not
    selectable, with the reason in the tooltip (instead of leaving them out silently)."""
    from qgis.PyQt.QtWidgets import QListWidgetItem
    for lyr in QgsProject.instance().mapLayers().values():
        if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and lyr.bandCount() > 1:
            it = QListWidgetItem("{}  ({} bands, not usable here)".format(lyr.name(), lyr.bandCount()))
            it.setFlags(Qt.NoItemFlags)
            it.setToolTip("TIPS thermal tools work on one thermal band. Extract the thermal band first.")
            list_widget.addItem(it)


def checked_ids(list_widget, role=Qt.UserRole):
    """Layer ids of ticked, enabled rows."""
    out = []
    for i in range(list_widget.count()):
        it = list_widget.item(i)
        if (it.flags() & Qt.ItemIsEnabled) and it.checkState() == Qt.Checked:
            out.append(it.data(role))
    return out
