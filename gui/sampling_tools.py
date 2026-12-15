"""
TIPS Drawing & Sampling Tools
=============================

Draw Features
    Draws points, lines, polygons, rectangles, arrows and text labels on the map
    into temporary (memory) layers -- "TIPS Points", "TIPS Lines", "TIPS Polygons",
    "TIPS Arrows", "TIPS Text" -- with name, remark, per-feature colour and
    geodesic length/area attributes. Uses TIPS's own canvas tools, not
    QGIS digitising, and exports to GeoPackage, Shapefile, GeoJSON or KML.

Pick Pixel Values
    Click to sample a raster. Each pick stores map and WGS 84 coordinates, the
    exact cell value and an editable remark. Picks are saved automatically per
    session. Earlier files are left intact.

Extract Values to Points
    Samples one or more rasters (typically a time series of the same site) at
    point locations. Every point gets its own colour, used both on the map and
    in the value chart, so a monitoring site can be followed across dates.
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import os

from qgis.PyQt.QtCore import QSizeF, QVariant, Qt
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QButtonGroup, QGridLayout, QInputDialog, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
    QHBoxLayout, QHeaderView,
    QLabel, QListWidget, QListWidgetItem, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
    QWidget,
)
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsDistanceArea, QgsFeature, QgsField,
    QgsFillSymbol, QgsGeometry, QgsLineSymbol, QgsMapLayerProxyModel, QgsMarkerSymbol, QgsPointXY,
    QgsProject, QgsRasterLayer, QgsSingleSymbolRenderer, QgsVectorFileWriter, QgsVectorLayer,
    QgsArrowSymbolLayer, QgsPalLayerSettings, QgsProperty, QgsSymbolLayer, QgsTextBackgroundSettings,
    QgsTextBufferSettings, QgsTextFormat, QgsUnitTypes, QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)
from qgis.gui import QgsColorButton, QgsMapLayerComboBox, QgsVertexMarker

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, VECTOR_FORMATS, layer_path
    from .canvas_tools import CanvasToolSession, ClickTool, GeometryDrawTool, to_crs
    from .plot_widget import PlotWidget
    from .icons import get_icon
    from . import theme
    from ..core import extraction_engine as ex
    from ..core.path_manager import PathManager
    from ..core.metadata_reader import read_acquisition_info
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, VECTOR_FORMATS, layer_path
    from gui.canvas_tools import CanvasToolSession, ClickTool, GeometryDrawTool, to_crs
    from gui.plot_widget import PlotWidget
    from gui.icons import get_icon
    from gui import theme
    from core import extraction_engine as ex
    from core.path_manager import PathManager
    from core.metadata_reader import read_acquisition_info


# Distinct, colour-blind-considerate palette (Tableau 20 ordering).
UNIQUE_COLORS = [
    (31, 119, 180), (255, 127, 14), (44, 160, 44), (214, 39, 40), (148, 103, 189), (140, 86, 75),
    (227, 119, 194), (127, 127, 127), (188, 189, 34), (23, 190, 207), (174, 199, 232), (255, 187, 120),
    (152, 223, 138), (255, 152, 150), (197, 176, 213), (196, 156, 148), (247, 182, 210), (199, 199, 199),
    (219, 219, 141), (158, 218, 229),
]

TEMP_STOPS = [(46, 8, 110), (140, 12, 150), (214, 48, 68), (246, 124, 18), (255, 206, 52)]


def _state_file(name):
    root = os.path.join(PathManager.get_default_output_dir(), ".tips")
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, name)


def _norm(path):
    return os.path.normcase(os.path.abspath(path)) if path else ""


def _table(parent, headers, height=150):
    t = QTableWidget(0, len(headers), parent)
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(18)
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    t.setMinimumHeight(height)
    return t


def _ro(text):
    it = QTableWidgetItem(str(text))
    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    return it


def _buttons(parent, *buttons):
    w = QWidget(parent)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for b in buttons:
        lay.addWidget(b)
    lay.addStretch(1)
    return w


def export_layer(parent, layer, default_name):
    filt = ";;".join("{} (*{})".format(l, e) for l, e in VECTOR_FORMATS if e != ".csv")
    path, selected = QFileDialog.getSaveFileName(parent, "Export {}".format(layer.name()), default_name, filt)
    if not path:
        return None
    ext = os.path.splitext(path)[1].lower()
    drivers = {".gpkg": "GPKG", ".shp": "ESRI Shapefile", ".geojson": "GeoJSON", ".kml": "KML"}
    if ext not in drivers:
        ext = ".gpkg"
        path += ext
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = drivers[ext]
    opts.fileEncoding = "UTF-8"
    if ext == ".kml":
        opts.ct = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
    res = QgsVectorFileWriter.writeAsVectorFormatV2(layer, path, QgsProject.instance().transformContext(), opts)
    err = res[0] if isinstance(res, tuple) else res
    if err != QgsVectorFileWriter.NoError:
        raise IOError(res[1] if isinstance(res, tuple) and len(res) > 1 else "Export failed")
    return path


# ─────────────────────────────────────────────────────────────────────────────
# Draw Features
# ─────────────────────────────────────────────────────────────────────────────

from qgis.PyQt.QtCore import QObject, QEvent
from qgis.PyQt.QtWidgets import QLabel as DragPreview


class LabelDrag(QObject):
    """Hit-test actual QGIS label bounds. Move the preview, commit once on release."""
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.canvas = page.iface.mapCanvas()
        self.drag = self.cursor = None
        if hasattr(self.canvas,"viewport"):
            self.canvas.viewport().installEventFilter(self)

    def reset(self, view):
        if self.drag:
            self.drag[-1].deleteLater()
            self.drag = None
        if self.cursor is not None:
            view.setCursor(self.cursor)
            self.cursor = None

    def eventFilter(self, view, e):
        if e.type() not in (QEvent.MouseMove,QEvent.MouseButtonPress,QEvent.MouseButtonRelease,
                            QEvent.Leave,QEvent.KeyPress):
            return False
        try:
            return self.handle(view,e)
        except Exception as exc:
            self.reset(view)
            if isinstance(exc, OSError):
                self.page.warn(str(exc))
            return False

    def handle(self,view,e):
        layer = self.page._layers.get("text")
        if layer is None or (e.type()==QEvent.Leave and not self.drag):
            self.reset(view)
            return False
        if e.type()==QEvent.KeyPress:
            if self.drag and e.key()==Qt.Key_Escape:
                self.reset(view)
                return True
            return False
        if e.type()==QEvent.Leave:
            return False
        transform = self.canvas.getCoordinateTransform()
        if self.drag:
            fid,start,anchor,preview = self.drag
            delta = e.pos()-start
            preview.move(anchor+delta)
            if e.type()==QEvent.MouseButtonRelease:
                self.reset(view)
                if delta.manhattanLength() < 2:
                    return True
                pt = transform.toMapCoordinates(anchor.x()+delta.x()+preview.width()//2,
                                                anchor.y()+delta.y()+preview.height()//2)
                geom = to_crs(QgsGeometry.fromPointXY(pt),self.canvas.mapSettings().destinationCrs(),layer.crs())
                if not layer.dataProvider().changeGeometryValues({fid:geom}):
                    self.page.warn("Could not move this label.")
                layer.updateExtents()
                layer.triggerRepaint()
                self.page._refresh_canvas()
            return True
        if e.type()==QEvent.MouseButtonRelease or e.buttons() and e.type()==QEvent.MouseMove:
            return False
        if e.type()==QEvent.MouseButtonPress and e.button()!=Qt.LeftButton:
            return False
        results = self.canvas.labelingResults()
        p = transform.toMapCoordinates(e.pos().x(),e.pos().y())
        hit = next((label for label in results.labelsAtPosition(p) if label.layerID==layer.id()),None) if results else None
        if hit is None:
            self.reset(view)
            return False
        if self.cursor is None:
            self.cursor = view.cursor()
        view.setCursor(Qt.OpenHandCursor)
        if e.type()==QEvent.MouseButtonPress:
            f = layer.getFeature(hit.featureId)
            pt = to_crs(f.geometry(),layer.crs(),self.canvas.mapSettings().destinationCrs()).asPoint()
            screen = transform.transform(pt.x(),pt.y())
            preview = DragPreview(str(f["text"]),view)
            preview.setAttribute(Qt.WA_TransparentForMouseEvents)
            preview.setStyleSheet("background:#202936;color:white;padding:3px;font-size:%dpt" % self.page.spin_text.value())
            preview.adjustSize()
            preview.move(round(screen.x())-preview.width()//2,round(screen.y())-preview.height()//2)
            preview.show()
            self.drag = (f.id(),e.pos(),preview.pos(),preview)
            view.setCursor(Qt.ClosedHandCursor)
            return True
        return False


class DrawFeaturesWidget(ToolPage):
    """Draws points, lines, polygons, rectangles, arrows and text labels.

    Every drawn feature carries its own colour (``color`` field, "r,g,b,a"),
    which the layer style reads, so each feature can be recoloured on its own
    from the table. The per-type colour buttons set the colour of new features
    and recolour existing ones that still use that type's colour.
    """

    TITLE = "Draw Features"
    KINDS = ("point", "line", "polygon", "arrow", "text")
    LAYER_NAMES = {"point": "TIPS Points", "line": "TIPS Lines", "polygon": "TIPS Polygons",
                   "arrow": "TIPS Arrows", "text": "TIPS Text"}
    #: Starting colours, chosen to stay legible over both warm and cool imagery.
    DEFAULT_COLORS = {"point": (255, 209, 102, 255), "line": (92, 200, 204, 255),
                      "polygon": (179, 157, 255, 255), "arrow": (255, 92, 92, 255),
                      "text": (255, 255, 255, 255)}
    _GEOM = {"point": "Point", "line": "LineString", "polygon": "Polygon",
             "arrow": "LineString", "text": "Point"}

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.session = CanvasToolSession(iface)
        self._layers = {}
        self._text_file = datetime.datetime.now().strftime("labels_%Y%m%d_%H%M%S_%f.geojson")
        self._drag_filter = LabelDrag(self)
        self._history = []
        self._kind_rgba = {}

        self.combo_crs = RasterCombo(self, allow_empty=True)
        self.combo_crs.setToolTip("New layers use this raster's CRS (project CRS when empty)")
        self.add_row("CRS of", self.combo_crs)

        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        mw = QWidget(self)
        ml = QGridLayout(mw)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(4)
        modes = (("point", "Point", "target"), ("line", "Line", "edit"),
                 ("polygon", "Polygon", "layers"), ("rectangle", "Rectangle", "crosshair"),
                 ("arrow", "Arrow", "arrow"), ("text", "Text", "text"))
        self.mode_buttons = {}
        for i, (key, label, icon) in enumerate(modes):
            b = self.secondary_button(label, lambda _c=False, k=key: self._start(k), icon)
            b.setCheckable(True)
            self.mode_group.addButton(b, i)
            self.mode_buttons[key] = b
            ml.addWidget(b, i // 3, i % 3)
        self.add_row("Draw", mw)

        hint = QLabel("Left click adds vertices. Right click or double click finishes. "
                      "Arrow: the head is at the last vertex. Text: click where the label goes. "
                      "Backspace undoes a vertex, Esc cancels.", self)
        hint.setWordWrap(True)
        hint.setStyleSheet(theme.hint_style())
        self.form.addRow(hint)

        # Per-type colours.
        self.color_buttons = {}
        cw = QWidget(self)
        cl = QGridLayout(cw)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setHorizontalSpacing(4)
        cl.setVerticalSpacing(2)
        for i, kind in enumerate(self.KINDS):
            btn = QgsColorButton(self)
            btn.setColor(QColor(*self.DEFAULT_COLORS[kind]))
            btn.setDefaultColor(QColor(*self.DEFAULT_COLORS[kind]))
            btn.setAllowOpacity(True)
            btn.setToolTip("Colour of new {} features (also recolours those still using it)".format(kind))
            btn.setMinimumWidth(44)
            btn.colorChanged.connect(lambda _c, k=kind: self._on_color_changed(k))
            self.color_buttons[kind] = btn
            self._kind_rgba[kind] = _rgba(btn.color())
            lbl = QLabel(kind.capitalize(), self)
            lbl.setStyleSheet(theme.hint_style())
            cl.addWidget(lbl, (i // 3) * 2, i % 3)
            cl.addWidget(btn, (i // 3) * 2 + 1, i % 3)
        self.add_row("Colours", cw)

        self.spin_size = QDoubleSpinBox(self)
        self.spin_size.setRange(0.5, 20.0)
        self.spin_size.setSingleStep(0.5)
        self.spin_size.setDecimals(1)
        self.spin_size.setValue(2.0)
        self.spin_size.setToolTip(
            "Point size, line/arrow width and polygon outline width, in millimetres on the map.")
        self.spin_size.valueChanged.connect(lambda _v: self._restyle_all())
        self.add_row("Size / width", self.spin_size)

        tw = QWidget(self)
        tl = QHBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(6)
        self.spin_text = QDoubleSpinBox(self)
        self.spin_text.setRange(4.0, 96.0)
        self.spin_text.setSingleStep(1.0)
        self.spin_text.setDecimals(0)
        self.spin_text.setValue(12.0)
        self.spin_text.setSuffix(" pt")
        self.spin_text.setToolTip("Font size of text labels")
        self.spin_text.valueChanged.connect(lambda _v: self._restyle_kind("text"))
        self.chk_bold = QCheckBox("Bold", self)
        self.chk_bold.setChecked(True)
        self.chk_bold.toggled.connect(lambda _v: self._restyle_kind("text"))
        self.chk_box = QCheckBox("Box", self)
        self.chk_box.setToolTip("Dark box behind the text instead of an outline")
        self.chk_box.toggled.connect(lambda _v: self._restyle_kind("text"))
        tl.addWidget(self.spin_text, 1)
        tl.addWidget(self.chk_bold)
        tl.addWidget(self.chk_box)
        self.add_row("Text", tw)

        self.table = _table(self, ["Layer", "ID", "Name / Text", "Colour", "Remark", "Length / Area"], 160)
        self.table.itemChanged.connect(self._on_edit)
        self.add_widget(self.table)

        self.btn_stop = self.secondary_button("Stop", self._stop, "stop")
        self.btn_undo = self.secondary_button("Undo", self._undo, "undo")
        self.btn_clear = self.secondary_button("Clear all", self._clear, "trash")
        self.btn_export = self.secondary_button("Export", self._export, "export")
        self.add_widget(_buttons(self, self.btn_stop, self.btn_undo, self.btn_clear, self.btn_export))
        self.lbl_status = QLabel("", self)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.contentLayout().addWidget(self.lbl_status)

        self.dist = QgsDistanceArea()
        self.dist.setEllipsoid("WGS84")

    # ── Appearance ──────────────────────────────────────────────────────────

    def _color(self, kind):
        btn = self.color_buttons.get(kind)
        return btn.color() if btn is not None else QColor(*self.DEFAULT_COLORS[kind])

    def _size(self):
        spin = getattr(self, "spin_size", None)
        return spin.value() if spin is not None else 2.0

    @staticmethod
    def _color_prop(layer, default_rgba, alpha=None):
        """Data-defined colour: the feature's own ``color``, else the type colour."""
        if layer.fields().indexOf("color") >= 0:
            expr = "coalesce(\"color\", '{}')".format(default_rgba)
        else:
            expr = "'{}'".format(default_rgba)
        if alpha is not None:
            expr = "set_color_part({}, 'alpha', {})".format(expr, int(alpha))
        return QgsProperty.fromExpression(expr)

    def _apply_symbology(self, layer, kind):
        """Styles one drawing layer; colours come from each feature's ``color``."""
        rgba = _rgba(self._color(kind))
        width = self._size()
        own = self._color_prop(layer, rgba)
        if kind == "polygon":
            # A translucent fill keeps the imagery underneath readable while the
            # outline stays fully opaque, which is what makes an area legible.
            sym = QgsFillSymbol.createSimple({"color": rgba, "outline_color": rgba,
                                              "outline_width": str(width), "style": "solid"})
            sl = sym.symbolLayer(0)
            sl.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor,
                                      self._color_prop(layer, rgba, alpha=60))
            sl.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, own)
        elif kind == "line":
            sym = QgsLineSymbol.createSimple({"line_color": rgba, "line_width": str(width),
                                              "capstyle": "round", "joinstyle": "round"})
            sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, own)
        elif kind == "arrow":
            arrow = QgsArrowSymbolLayer.create({
                "arrow_width": str(width), "arrow_start_width": str(width),
                "head_length": str(width * 3.0), "head_thickness": str(width * 1.6),
                "head_type": "0", "arrow_type": "0", "is_curved": "0", "is_repeated": "0",
            })
            fill = QgsFillSymbol.createSimple({"color": rgba, "outline_color": "20,20,24,200",
                                               "outline_width": "0.2", "style": "solid"})
            fill.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, own)
            arrow.setSubSymbol(fill)
            sym = QgsLineSymbol()
            sym.deleteSymbolLayer(0)
            sym.appendSymbolLayer(arrow)
        elif kind == "text":
            # The label is the feature; the anchor point itself is invisible.
            sym = QgsMarkerSymbol.createSimple({"name": "circle", "color": "0,0,0,0",
                                                "outline_style": "no", "size": "0.1"})
            layer.setLabeling(QgsVectorLayerSimpleLabeling(self._label_settings(layer, rgba)))
            layer.setLabelsEnabled(True)
        else:
            sym = QgsMarkerSymbol.createSimple({"name": "circle", "color": rgba,
                                                "outline_color": "20,20,24,255",
                                                "size": str(max(1.0, width * 2.25)),
                                                "outline_width": "0.6"})
            sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, own)
        layer.setRenderer(QgsSingleSymbolRenderer(sym))
        layer.triggerRepaint()

    def _label_settings(self, layer, rgba):
        spin = getattr(self, "spin_text", None)
        size = spin.value() if spin is not None else 12.0
        chk = getattr(self, "chk_bold", None)
        bold = chk.isChecked() if chk is not None else True
        chk = getattr(self, "chk_box", None)
        box = chk.isChecked() if chk is not None else False

        fmt = QgsTextFormat()
        font = QFont("Arial")
        font.setBold(bold)
        fmt.setFont(font)
        fmt.setSize(size)
        fmt.setSizeUnit(QgsUnitTypes.RenderPoints)
        fmt.setColor(_qcolor(rgba) or QColor(255, 255, 255))
        buf = QgsTextBufferSettings()
        buf.setEnabled(not box)
        buf.setSize(0.8)
        buf.setSizeUnit(QgsUnitTypes.RenderMillimeters)
        buf.setColor(QColor(20, 20, 24, 220))
        fmt.setBuffer(buf)
        bg = QgsTextBackgroundSettings()
        bg.setEnabled(box)
        bg.setType(QgsTextBackgroundSettings.ShapeRectangle)
        bg.setSizeType(QgsTextBackgroundSettings.SizeBuffer)
        bg.setSize(QSizeF(1.2, 0.8))
        bg.setSizeUnit(QgsUnitTypes.RenderMillimeters)
        bg.setFillColor(QColor(20, 20, 24, 200))
        bg.setStrokeColor(QColor(255, 255, 255, 120))
        bg.setStrokeWidth(0.2)
        fmt.setBackground(bg)

        s = QgsPalLayerSettings()
        s.fieldName = "text" if layer.fields().indexOf("text") >= 0 else "name"
        s.placement = QgsPalLayerSettings.OverPoint
        try:
            s.displayAll = True          # never hide a label the user placed
        except AttributeError:
            pass
        s.setFormat(fmt)
        props = s.dataDefinedProperties()
        props.setProperty(QgsPalLayerSettings.Color, self._color_prop(layer, rgba))
        s.setDataDefinedProperties(props)
        return s

    def _restyle_kind(self, kind):
        lyr = self._layers.get(kind)
        if lyr is None:
            return
        try:
            if lyr.isValid():
                self._apply_symbology(lyr, kind)
        except RuntimeError:
            return
        self._refresh_canvas()

    def _on_color_changed(self, kind):
        """New type colour: applies to new features and to existing ones that
        still use the previous type colour (individually recoloured ones keep
        their own)."""
        old = self._kind_rgba.get(kind)
        new = _rgba(self._color(kind))
        self._kind_rgba[kind] = new
        lyr = self._layers.get(kind)
        changed = 0
        if lyr is not None:
            try:
                idx = lyr.fields().indexOf("color")
                updates = {}
                if idx >= 0:
                    for f in lyr.getFeatures():
                        if f["color"] in (None, "", old):
                            updates[f.id()] = {idx: new}
                if updates:
                    lyr.dataProvider().changeAttributeValues(updates)
                    changed = len(updates)
                    for fid in updates:
                        self._set_row_color(kind, fid, new)
                self._apply_symbology(lyr, kind)
            except RuntimeError:
                pass
        self._refresh_canvas()
        self.set_status("{} colour updated{}.".format(
            kind.capitalize(), " ({} feature(s) recoloured)".format(changed) if changed else ""))

    def _restyle_all(self):
        for kind in list(self._layers):
            self._restyle_kind(kind)

    def _save_text(self):
        layer = self._layers.get("text")
        if layer is None:
            return
        try:
            path = _state_file(self._text_file)
            features = []
            for f in layer.getFeatures():
                geom = to_crs(f.geometry(),layer.crs(),QgsCoordinateReferenceSystem("EPSG:4326"))
                props = {k:str(f[k]) for k in ("name","text","color","remark")}
                features.append(dict(type="Feature",geometry=json.loads(geom.asJson(15)),properties=props))
            with io.open(path+".tmp","w",encoding="utf-8") as fh:
                json.dump(dict(type="FeatureCollection",features=features),fh)
            os.replace(path+".tmp",path)
        except (OSError,RuntimeError,ValueError) as exc:
            self.warn("Label autosave failed. "+str(exc))

    def _refresh_canvas(self):
        self._save_text()
        if self.iface is not None:
            try:
                self.iface.mapCanvas().refresh()
            except Exception:
                pass

    # ── Layers and drawing ──────────────────────────────────────────────────

    def _target_crs(self):
        layer = self.combo_crs.currentLayer()
        return layer.crs() if layer is not None else QgsProject.instance().crs()

    def _layer(self, kind):
        lyr = self._layers.get(kind)
        try:
            if lyr is not None and lyr.isValid() and QgsProject.instance().mapLayer(lyr.id()):
                return lyr
        except RuntimeError:
            pass
        lyr = QgsVectorLayer("{}?crs={}".format(self._GEOM[kind], self._target_crs().authid() or "EPSG:4326"),
                             self.LAYER_NAMES[kind], "memory")
        pr = lyr.dataProvider()
        pr.addAttributes([QgsField("id", QVariant.Int), QgsField("name", QVariant.String),
                          QgsField("text", QVariant.String), QgsField("color", QVariant.String),
                          QgsField("remark", QVariant.String), QgsField("length_m", QVariant.Double),
                          QgsField("area_m2", QVariant.Double)])
        lyr.updateFields()
        self._apply_symbology(lyr, kind)
        QgsProject.instance().addMapLayer(lyr)
        # Kept out of the Layers panel; the drawing table is the place to manage them.
        node = QgsProject.instance().layerTreeRoot().findLayer(lyr.id())
        if node:
            node.setCustomProperty("nodeHidden", "true")
        self._layers[kind] = lyr
        return lyr

    def _start(self, mode):
        kind = "polygon" if mode == "rectangle" else mode
        tool = GeometryDrawTool(self.iface.mapCanvas(), mode, self._color(kind))
        tool.geometry_finished.connect(lambda g, crs, m=mode: self._on_geometry(m, g, crs))
        tool.cancelled.connect(lambda: self.set_status("Cancelled."))
        self.session.start(tool)
        btn = self.mode_buttons.get(mode)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.set_status("Drawing {}.".format(mode))

    def _stop(self):
        self.session.stop()
        btn = self.mode_group.checkedButton()
        if btn is not None:
            self.mode_group.setExclusive(False)
            btn.setChecked(False)
            self.mode_group.setExclusive(True)
        self.set_status("")

    def _ask_text(self):
        """Label text for a new text feature; empty when cancelled."""
        text, ok = QInputDialog.getText(self, "Add text", "Label text:")
        return (text or "").strip() if ok else ""

    def _on_geometry(self, mode, geom, crs):
        kind = "polygon" if mode in ("polygon", "rectangle") else mode
        label = ""
        if kind == "text":
            label = self._ask_text()
            if not label:
                self.set_status("Text cancelled.")
                return
        lyr = self._layer(kind)
        g = to_crs(geom, crs, lyr.crs())
        self.dist.setSourceCrs(lyr.crs(), QgsProject.instance().transformContext())
        f = QgsFeature(lyr.fields())
        f.setGeometry(g)
        new_id = max([ft["id"] or 0 for ft in lyr.getFeatures()] + [0]) + 1
        f["id"] = new_id
        f["name"] = label or "{} {}".format(kind.capitalize(), new_id)
        f["text"] = label or None
        f["color"] = _rgba(self._color(kind))
        f["remark"] = ""
        if kind in ("line", "arrow"):
            f["length_m"] = round(self.dist.measureLength(g), 3)
        elif kind == "polygon":
            f["area_m2"] = round(self.dist.measureArea(g), 3)
            f["length_m"] = round(self.dist.measurePerimeter(g), 3)
        ok, added = lyr.dataProvider().addFeatures([f])
        lyr.updateExtents()
        lyr.triggerRepaint()
        self._refresh_canvas()
        if ok and added:
            self._history.append((kind, added[0].id()))
            self._append_row(kind, added[0])
        # Keep the tool active so several features can be drawn in a row.

    # ── Table ───────────────────────────────────────────────────────────────

    def _append_row(self, kind, feat):
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, _ro(self.LAYER_NAMES[kind]))
        self.table.setItem(r, 1, _ro(feat["id"]))
        name = QTableWidgetItem(str(feat["name"]))
        name.setData(Qt.UserRole, (kind, feat.id()))
        self.table.setItem(r, 2, name)

        cbtn = QgsColorButton(self.table)
        cbtn.setAllowOpacity(True)
        cbtn.setColor(_qcolor(feat["color"]) or self._color(kind))
        cbtn.setToolTip("Colour of this feature only")
        cbtn.colorChanged.connect(lambda c, k=kind, fid=feat.id(): self._set_feature_color(k, fid, c))
        self.table.setCellWidget(r, 3, cbtn)

        self.table.setItem(r, 4, QTableWidgetItem(""))
        if kind == "polygon":
            meas = "{:,.1f} m2".format(feat["area_m2"] or 0)
        elif kind in ("line", "arrow"):
            meas = "{:,.1f} m".format(feat["length_m"] or 0)
        else:
            p = feat.geometry().asPoint()
            meas = "{:.6f}, {:.6f}".format(p.x(), p.y())
        self.table.setItem(r, 5, _ro(meas))
        self.table.blockSignals(False)
        self.table.scrollToBottom()

    def _row_of(self, kind, fid):
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 2)
            if it is not None and it.data(Qt.UserRole) == (kind, fid):
                return r
        return -1

    def _set_row_color(self, kind, fid, rgba):
        r = self._row_of(kind, fid)
        w = self.table.cellWidget(r, 3) if r >= 0 else None
        if w is not None:
            w.blockSignals(True)
            w.setColor(_qcolor(rgba))
            w.blockSignals(False)

    def _set_feature_color(self, kind, fid, color):
        lyr = self._layers.get(kind)
        if lyr is None:
            return
        try:
            idx = lyr.fields().indexOf("color")
            lyr.dataProvider().changeAttributeValues({fid: {idx: _rgba(color)}})
            lyr.triggerRepaint()
        except RuntimeError:
            return
        self._refresh_canvas()

    def _on_edit(self, item):
        key_item = self.table.item(item.row(), 2)
        key = key_item.data(Qt.UserRole) if key_item is not None else None
        if not key:
            return
        kind, fid = key
        lyr = self._layers.get(kind)
        if lyr is None:
            return
        changes = {}
        if item.column() == 2:
            changes[lyr.fields().indexOf("name")] = item.text()
            if kind == "text":
                changes[lyr.fields().indexOf("text")] = item.text()
        elif item.column() == 4:
            changes[lyr.fields().indexOf("remark")] = item.text()
        if changes:
            lyr.dataProvider().changeAttributeValues({fid: changes})
            lyr.triggerRepaint()
            self._refresh_canvas()

    def _undo(self):
        if not self._history:
            return
        kind, fid = self._history.pop()
        lyr = self._layers.get(kind)
        if lyr is not None:
            lyr.dataProvider().deleteFeatures([fid])
            lyr.triggerRepaint()
            self._refresh_canvas()
        r = self._row_of(kind, fid)
        if r >= 0:
            self.table.removeRow(r)

    def _clear(self):
        for lyr in self._layers.values():
            try:
                lyr.dataProvider().truncate()
                lyr.triggerRepaint()
            except RuntimeError:
                pass
        self._refresh_canvas()
        self._history = []
        self.table.setRowCount(0)

    def _export(self):
        layers = [l for l in self._layers.values() if l is not None and l.isValid() and l.featureCount()]
        if not layers:
            return self.warn("Nothing drawn yet.")
        written = []
        for lyr in layers:
            try:
                path = export_layer(self, lyr, lyr.name().replace(" ", "_"))
            except IOError as exc:
                return self.warn(str(exc))
            if path:
                written.append(os.path.basename(path))
        if written:
            self.set_status("Exported: " + ", ".join(written))

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        for b in self.mode_group.buttons():
            b.setEnabled(enabled)


def _rgba(color):
    """QColor -> "r,g,b,a" (the form QGIS colour properties accept)."""
    return "{},{},{},{}".format(color.red(), color.green(), color.blue(), color.alpha())


def _qcolor(value):
    """"r,g,b,a" text -> QColor, or None when it cannot be parsed."""
    try:
        parts = [int(float(v)) for v in str(value).split(",")]
        if len(parts) in (3, 4):
            return QColor(*parts)
    except (TypeError, ValueError):
        pass
    return None

# ─────────────────────────────────────────────────────────────────────────────
# Pick Pixel Values
# ─────────────────────────────────────────────────────────────────────────────

class PixelPickerWidget(ToolPage):
    TITLE = "Pick Pixel Values"
    HEADERS = ["#", "X", "Y", "Lat", "Lon", "Value", "Remarks"]

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.session = CanvasToolSession(iface)
        self._records = []
        self._markers = []
        self._source = ""

        self.combo = self.add_row("Raster", RasterCombo(self))
        self.combo.layerChanged.connect(self._on_layer_changed)

        self.btn_pick = self.secondary_button("Pick on map", self._toggle_pick, "crosshair")
        self.btn_pick.setCheckable(True)
        self.add_widget(self.btn_pick)

        self.table = _table(self, self.HEADERS, 170)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemSelectionChanged.connect(self._highlight)
        self.add_widget(self.table)

        self.btn_del = self.secondary_button("Delete", self._delete_selected, "trash")
        self.btn_clear = self.secondary_button("Clear", self._clear, "undo")
        self.btn_csv = self.secondary_button("CSV", self._export_csv, "export")
        self.btn_layer = self.secondary_button("As layer", self._to_layer, "layers")
        self.add_widget(_buttons(self, self.btn_del, self.btn_clear, self.btn_csv, self.btn_layer))
        self.lbl_status = QLabel("New session. Picks are saved automatically in the output folder under .tips.", self)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.contentLayout().addWidget(self.lbl_status)

        self._on_layer_changed(self.combo.currentLayer())

    # ── Persistence ─────────────────────────────────────────────────────────

    def showEvent(self, event):
        super().showEvent(event)
        self._on_layer_changed(self.combo.currentLayer())

    def _current_source(self):
        # Read from the combo every time: QgsMapLayerComboBox does not emit
        # layerChanged when it auto-selects the first layer, so a cached value
        # can be stale or empty.
        layer = self.combo.currentLayer()
        return _norm(layer_path(layer)) if layer is not None else ""

    def _save(self):
        src = self._current_source()
        if src and src != self._source:
            self._source = src
        if not self._source:
            return
        path = _state_file(self._session_file)
        with io.open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({self._source:self._records}, fh, indent=1)
        os.replace(path + ".tmp", path)

    def _on_layer_changed(self, layer):
        self._source = _norm(layer_path(layer)) if layer is not None else ""
        self._session_file = datetime.datetime.now().strftime("picks_%Y%m%d_%H%M%S_%f.json")
        self._records = []
        self._render()
        self.set_status("New session. Previous picks remain in the output folder under .tips.")

    # ── Picking ─────────────────────────────────────────────────────────────

    def _toggle_pick(self, on):
        if on:
            tool = ClickTool(self.iface.mapCanvas())
            tool.clicked.connect(self._on_click)
            self.session.start(tool)
        else:
            self.session.stop()

    def _on_click(self, pt, crs):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a raster.")
        if self._current_source() != self._source:
            self._on_layer_changed(layer)
        ctx = QgsProject.instance().transformContext()
        lp = QgsCoordinateTransform(crs, layer.crs(), ctx).transform(pt)
        try:
            ll = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), ctx).transform(pt)
            lat, lon = ll.y(), ll.x()
        except Exception:
            lat = lon = None
        val, ok = layer.dataProvider().sample(lp, 1)
        if not ok or val is None or val != val:
            return self.set_status("No data at that location.")
        self._records.append({
            "id": (max([r["id"] for r in self._records]) + 1) if self._records else 1,
            "x": lp.x(), "y": lp.y(), "lat": lat, "lon": lon, "value": float(val), "remarks": "",
            "time": datetime.datetime.now().isoformat(timespec="seconds"),
        })
        self._save()
        self._render()
        self.table.scrollToBottom()

    # ── Table ───────────────────────────────────────────────────────────────

    def _render(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._records))
        geo = False
        layer = self.combo.currentLayer()
        if layer is not None:
            geo = layer.crs().isGeographic()
        for r, rec in enumerate(self._records):
            fx = "{:.8f}" if geo else "{:.3f}"
            self.table.setItem(r, 0, _ro(rec["id"]))
            self.table.setItem(r, 1, _ro(fx.format(rec["x"])))
            self.table.setItem(r, 2, _ro(fx.format(rec["y"])))
            self.table.setItem(r, 3, _ro("-" if rec.get("lat") is None else "{:.7f}".format(rec["lat"])))
            self.table.setItem(r, 4, _ro("-" if rec.get("lon") is None else "{:.7f}".format(rec["lon"])))
            self.table.setItem(r, 5, _ro("{:.4f}".format(rec["value"])))
            rem = QTableWidgetItem(rec.get("remarks", ""))
            rem.setToolTip("Double click to edit")
            self.table.setItem(r, 6, rem)
        self.table.blockSignals(False)
        self._draw_markers()

    def _on_item_changed(self, item):
        if item.column() == 6 and item.row() < len(self._records):
            self._records[item.row()]["remarks"] = item.text()
            self._save()

    def _draw_markers(self):
        canvas = self.iface.mapCanvas()
        for m in self._markers:
            canvas.scene().removeItem(m)
        self._markers = []
        layer = self.combo.currentLayer()
        if layer is None:
            return
        tr = QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance())
        for rec in self._records:
            m = QgsVertexMarker(canvas)
            m.setCenter(tr.transform(QgsPointXY(rec["x"], rec["y"])))
            m.setIconType(QgsVertexMarker.ICON_CROSS)
            m.setIconSize(9)
            m.setPenWidth(2)
            m.setColor(QColor(theme.AMBER))
            self._markers.append(m)
        self._highlight()

    def _highlight(self):
        rows = {i.row() for i in self.table.selectedItems()}
        for i, m in enumerate(self._markers):
            m.setColor(QColor(theme.ACCENT) if i in rows else QColor(theme.AMBER))
            m.setIconSize(13 if i in rows else 9)

    def _delete_selected(self):
        rows = sorted({i.row() for i in self.table.selectedItems()}, reverse=True)
        for r in rows:
            if r < len(self._records):
                self._records.pop(r)
        self._save()
        self._render()

    def _clear(self):
        self._records = []
        self._save()
        self._render()

    def _export_csv(self):
        if not self._records:
            return
        layer = self.combo.currentLayer()
        path, _ = QFileDialog.getSaveFileName(self, "Export picks", "pixel_picks.csv", "CSV (*.csv)")
        if not path:
            return
        with io.open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "x", "y", "crs", "lat", "lon", "value", "remarks", "raster", "time"])
            for rec in self._records:
                w.writerow([rec["id"], repr(rec["x"]), repr(rec["y"]), layer.crs().authid() if layer else "",
                            rec.get("lat"), rec.get("lon"), repr(rec["value"]), rec.get("remarks", ""),
                            layer_path(layer) if layer else "", rec.get("time", "")])
        self.set_status("Saved {}".format(os.path.basename(path)))

    def _to_layer(self):
        layer = self.combo.currentLayer()
        if layer is None or not self._records:
            return
        vl = QgsVectorLayer("Point?crs={}".format(layer.crs().authid()), "Picks - {}".format(layer.name()), "memory")
        pr = vl.dataProvider()
        pr.addAttributes([QgsField("id", QVariant.Int), QgsField("value", QVariant.Double),
                          QgsField("lat", QVariant.Double), QgsField("lon", QVariant.Double),
                          QgsField("remarks", QVariant.String)])
        vl.updateFields()
        feats = []
        for rec in self._records:
            f = QgsFeature(vl.fields())
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(rec["x"], rec["y"])))
            f["id"], f["value"], f["lat"], f["lon"], f["remarks"] = rec["id"], rec["value"], rec.get("lat"), rec.get("lon"), rec.get("remarks", "")
            feats.append(f)
        pr.addFeatures(feats)
        vl.updateExtents()
        self.loader.add_vector(vl, color="233,176,78,255")

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        for b in (self.btn_pick, self.btn_del, self.btn_clear, self.btn_csv, self.btn_layer):
            b.setEnabled(enabled)


# ─────────────────────────────────────────────────────────────────────────────
# Extract Values to Points
# ─────────────────────────────────────────────────────────────────────────────

class ExtractValuesWidget(ToolPage):
    TITLE = "Extract Values to Points"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.session = CanvasToolSession(iface)
        self._result_layer = None

        self.combo_pts = QgsMapLayerComboBox(self)
        self.combo_pts.setFilters(QgsMapLayerProxyModel.PointLayer)
        self.add_row("Points", self.combo_pts)
        self.btn_draw = self.secondary_button("Draw points", self._draw_points, "target")
        self.btn_draw.setCheckable(True)
        self.form.addRow(self.caption(""), self.btn_draw)

        self.list_rasters = QListWidget(self)
        self.list_rasters.setMinimumHeight(90)
        self.add_row("Rasters", self.list_rasters)
        self.add_widget(_buttons(self, self.secondary_button("Refresh", self._refresh_rasters, "refresh"),
                                 self.secondary_button("All", lambda: self._check_all(True)),
                                 self.secondary_button("None", lambda: self._check_all(False))))

        self.combo_method = QComboBox(self)
        self.combo_method.addItem("Nearest cell (exact values)", "nearest")
        self.combo_method.addItem("Bilinear", "bilinear")
        self.add_row("Sampling", self.combo_method)

        self.combo_color = QComboBox(self)
        self.combo_color.addItem("Unique colour per point", "unique")
        self.combo_color.addItem("Colour by first value", "value")
        self.add_row("Symbology", self.combo_color)

        self.out = OutputRow("extract_values", VECTOR_FORMATS, self)
        self.add_row("File", self.out)
        self.add_run_button("Extract values", self._run)

        self.plot = PlotWidget(self)
        self.plot.setMinimumHeight(200)
        self.contentLayout().addWidget(self.plot)
        self.table = _table(self, ["Point"], 120)
        self.contentLayout().addWidget(self.table)

        self._refresh_rasters()
        QgsProject.instance().layersAdded.connect(self._refresh_rasters)
        QgsProject.instance().layersRemoved.connect(self._refresh_rasters)

    def _refresh_rasters(self, *_):
        checked = {self.list_rasters.item(i).data(Qt.UserRole) for i in range(self.list_rasters.count())
                   if self.list_rasters.item(i).checkState() == Qt.Checked}
        self.list_rasters.clear()
        items = []
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and lyr.bandCount() == 1:
                path = layer_path(lyr)
                label, key = lyr.name(), ""
                try:
                    info = read_acquisition_info(path)
                    if info.get("found") and info.get("_datetime_utc_obj") is not None:
                        key = info["_datetime_utc_obj"].isoformat()
                        label = "{}  ({})".format(lyr.name(), info["datetime_utc"][:16])
                except Exception:
                    pass
                items.append((key or "9999" + lyr.name(), label, lyr.id()))
        for _k, label, lid in sorted(items):
            it = QListWidgetItem(label)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setData(Qt.UserRole, lid)
            it.setCheckState(Qt.Checked if lid in checked else Qt.Unchecked)
            self.list_rasters.addItem(it)

    def _check_all(self, on):
        for i in range(self.list_rasters.count()):
            self.list_rasters.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _draw_points(self, on):
        if not on:
            self.session.stop()
            return
        page = self._draw_page()
        tool = GeometryDrawTool(self.iface.mapCanvas(), "point")
        tool.geometry_finished.connect(lambda g, crs: self._add_drawn(page, g, crs))
        self.session.start(tool)

    def _draw_page(self):
        # Reuse the shared "TIPS Points" layer so drawn sites persist across tools.
        if not hasattr(self, "_draw_helper"):
            self._draw_helper = DrawFeaturesWidget(self.iface, None)
            self._draw_helper.loader = self.loader
        return self._draw_helper

    def _add_drawn(self, page, geom, crs):
        page._on_geometry("point", geom, crs)
        lyr = page._layers.get("point")
        if lyr is not None:
            self.combo_pts.setLayer(lyr)

    def _run(self):
        pts_layer = self.combo_pts.currentLayer()
        if pts_layer is None or pts_layer.featureCount() == 0:
            return self.warn("Choose or draw a point layer.")
        ids = [self.list_rasters.item(i).data(Qt.UserRole) for i in range(self.list_rasters.count())
               if self.list_rasters.item(i).checkState() == Qt.Checked]
        rasters = [QgsProject.instance().mapLayer(i) for i in ids]
        rasters = [r for r in rasters if r is not None]
        if not rasters:
            return self.warn("Tick at least one raster.")
        feats = list(pts_layer.getFeatures())
        coords = []
        for f in feats:
            g = f.geometry()
            p = g.asPoint() if not g.isMultipart() else g.asMultiPoint()[0]
            coords.append((p.x(), p.y()))
        out_path = self.out.resolve(PathManager.sanitize_filename("VALUES_" + pts_layer.name()))

        def done(res):
            self._build_output(pts_layer, feats, rasters, res["values"], out_path)

        self.submit("Extract Values to Points", ex.sample_rasters, {
            "points": coords, "points_crs_wkt": pts_layer.crs().toWkt(),
            "raster_paths": [layer_path(r) for r in rasters], "method": self.combo_method.currentData(),
        }, done)

    def _field_names(self, rasters, shapefile=False):
        """One field per raster, named by acquisition time where known.

        GeoPackage/GeoJSON/KML/CSV get readable names (``T_20231203_2025``);
        Shapefile's 10-character DBF limit gets a compact form (``T231203202``
        style is avoided: ``T2312032025`` would be truncated ambiguously, so
        the minute is dropped and a counter disambiguates).
        """
        names, used = [], set()
        for i, r in enumerate(rasters):
            dt = None
            try:
                info = read_acquisition_info(layer_path(r))
                if info.get("found"):
                    dt = info.get("_datetime_utc_obj")
            except Exception:
                pass
            if shapefile:
                base = ("T" + dt.strftime("%y%m%d%H")) if dt else "V{}".format(i + 1)
                limit = 10
            else:
                base = ("T_" + dt.strftime("%Y%m%d_%H%M")) if dt else "V{}_{}".format(i + 1, r.name())
                limit = 60
            base = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in base)[:limit]
            n, k = base, 2
            while n in used:
                suffix = "_{}".format(k)
                n = base[:limit - len(suffix)] + suffix
                k += 1
            used.add(n)
            names.append(n)
        return names

    def _build_output(self, src, feats, rasters, values, out_path):
        names = self._field_names(rasters, shapefile=out_path.lower().endswith(".shp"))
        vl = QgsVectorLayer("Point?crs={}".format(src.crs().authid() or "EPSG:4326"), "Values - {}".format(src.name()), "memory")
        pr = vl.dataProvider()
        fields = [QgsField("site", QVariant.Int)] + [QgsField(f.name(), f.type(), f.typeName(), f.length(), f.precision())
                                                     for f in src.fields() if f.name().lower() != "site"]
        fields += [QgsField(n, QVariant.Double) for n in names]
        pr.addAttributes(fields)
        vl.updateFields()
        out_feats = []
        for i, (f, vals) in enumerate(zip(feats, values)):
            nf = QgsFeature(vl.fields())
            nf.setGeometry(f.geometry())
            nf["site"] = i + 1
            for fld in src.fields():
                if fld.name().lower() != "site":
                    nf[fld.name()] = f[fld.name()]
            for n, v in zip(names, vals):
                nf[n] = v
            out_feats.append(nf)
        pr.addFeatures(out_feats)
        vl.updateExtents()

        if not out_path.lower().endswith(".csv"):
            opts = QgsVectorFileWriter.SaveVectorOptions()
            ext = os.path.splitext(out_path)[1].lower()
            opts.driverName = {".gpkg": "GPKG", ".shp": "ESRI Shapefile", ".geojson": "GeoJSON", ".kml": "KML"}.get(ext, "GPKG")
            QgsVectorFileWriter.writeAsVectorFormatV2(vl, out_path, QgsProject.instance().transformContext(), opts)
            saved = QgsVectorLayer(out_path, vl.name(), "ogr")
            layer = saved if saved.isValid() else vl
        else:
            with io.open(out_path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["site", "x", "y"] + names)
                for nf in out_feats:
                    p = nf.geometry().asPoint()
                    w.writerow([nf["site"], repr(p.x()), repr(p.y())] + [nf[n] for n in names])
            layer = vl
        self.loader.add_vector(layer, color="233,176,78,255")
        if self.combo_color.currentData() == "unique":
            self.loader.style_points_unique(layer, "site", UNIQUE_COLORS)
        else:
            self.loader.style_points_graduated(layer, names[0], TEMP_STOPS)

        # Chart and table
        self.plot.clear()
        xs = list(range(1, len(rasters) + 1))
        for i, vals in enumerate(values[:len(UNIQUE_COLORS) * 3]):
            ys = [float("nan") if v is None else v for v in vals]
            self.plot.add_line(xs, ys, QColor(*UNIQUE_COLORS[i % len(UNIQUE_COLORS)]), "Site {}".format(i + 1),
                               markers=True)
        cats = []
        for r in rasters:
            label = r.name()
            try:
                info = read_acquisition_info(layer_path(r))
                if info.get("found") and info.get("_datetime_utc_obj") is not None:
                    label = info["_datetime_utc_obj"].strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass
            cats.append(label[:18])
        self.plot.set_x_categories(cats)
        self.plot.set_labels("Raster (acquisition UTC)", "Value", "Values per site")
        self.table.setColumnCount(1 + len(names))
        self.table.setHorizontalHeaderLabels(["Site"] + names)
        self.table.setRowCount(len(values))
        for i, vals in enumerate(values):
            it = _ro("Site {}".format(i + 1))
            it.setForeground(QColor(*UNIQUE_COLORS[i % len(UNIQUE_COLORS)]))
            self.table.setItem(i, 0, it)
            for j, v in enumerate(vals):
                self.table.setItem(i, j + 1, _ro("-" if v is None else "{:.4f}".format(v)))
        self.set_status("{} points x {} rasters sampled. Saved {}.".format(len(values), len(rasters), os.path.basename(out_path)))

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        self.btn_draw.setEnabled(enabled)
