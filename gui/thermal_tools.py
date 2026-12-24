"""Thermal preparation pages shared by the navigator and task queue."""
import json
import os
from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import (QComboBox, QDoubleSpinBox, QLabel, QInputDialog,
                                 QWidget, QHBoxLayout)
from qgis.core import QgsMapLayerProxyModel, QgsGeometry
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo
from .layer_combo import _is_float_type
from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
from .canvas_tools import GeometryDrawTool, CanvasToolSession, to_crs
from .aoi_overlay import AoiBar, AoiOverlay
from .ranges import stats_for
try:
    from ..core.thermal_jobs import process
    from ..core.path_manager import PathManager
except ImportError:
    from core.thermal_jobs import process
    from core.path_manager import PathManager


def number(value, lo, hi, decimals=3):
    w = QDoubleSpinBox()
    w.setDecimals(decimals)
    w.setRange(lo, hi)
    w.setValue(value)
    w.setSingleStep(.01 if hi <= 1 else .1)
    return w


def choices(items):
    w = QComboBox()
    for label, key in items:
        w.addItem(label,key)
    return w


class ProfilePage(ToolPage):
    """Inspect values along a line. Read-only: no threshold, no k multiplier.

    The k-sigma threshold profile lives in the Activity Mask tool only.
    """
    PRESETS = False
    TITLE = "Draw Thermal Profile"

    def __init__(self, iface, activity=None):
        super().__init__(iface)
        self.combo = self.add_row("Thermal raster", RasterCombo(self))
        self.activity = activity      # kept for call-compatibility; not used
        self.tool = None
        self.dialog = None
        self.add_run_button("Draw thermal profile", self.draw, "chart")
        self.set_status("Drag a line on the map to read the values along it. "
                        "Hover the curve to see each value on the map.")

    def _layer(self):
        layer = self.combo.currentLayer()
        return layer if layer is not None and layer.isValid() else None

    def draw(self):
        if self._layer() is None:
            self.warn("Select a thermal raster first.")
            return
        from .thermal_inspect import ThermalInspectTool
        canvas = self.iface.mapCanvas()
        self.tool = ThermalInspectTool(canvas, self._layer)
        self.tool.profile_extracted.connect(self._show)
        self.tool.error_occurred.connect(
            lambda msg: self.iface.messageBar().pushWarning("TIPS Profile", msg))
        canvas.setMapTool(self.tool)
        self.set_status("Click and drag across the area you want to inspect.")

    def _show(self, distances, values, mu, sigma, unit, map_points):
        from .thermal_inspect import ThermalInspectDialog
        canvas = self.iface.mapCanvas()
        try:
            canvas.unsetMapTool(self.tool)
        except Exception:
            pass
        layer = self._layer()
        if self.dialog is not None:
            try:
                self.dialog.close()
            except RuntimeError:
                pass
        self.dialog = ThermalInspectDialog(
            distances, values, unit, canvas=canvas, map_points=map_points,
            layer_name=layer.name() if layer else "", parent=self.iface.mainWindow())
        self.dialog.show()
        self.set_status("Drag another line to inspect a different place.")


class _FixedChoice:
    """Stands in for a method drop-down when only one method is offered."""

    def __init__(self, key):
        self._key = key

    def currentData(self):
        return self._key


class ThermalPage(ToolPage):
    def __init__(self, iface, mode):
        self.mode = mode
        self.TITLE = {"noise":"Noise Reduction","contrast":"Adaptive Contrast",
                      "open":"Load Open-Source Thermal Data","aoi":"AOI Emissivity Correction"}[mode]
        super().__init__(iface)
        self.combo = self.add_row("Input raster", RasterCombo(self))
        if mode == "aoi":
            self.setup_aoi()
        elif mode == "open":
            self.setup_product()
        else:
            noise = mode == "noise"
            if noise:
                self.method = self.add_row("Method", choices(
                    [("Guided filter","guided"),("Median · 3 × 3","median")]))
            else:
                # Low-contrast scenes: CLAHE is the one method offered; it runs without a choice.
                self.method = _FixedChoice("clahe")
            self.note("Guided filtering keeps edges while smoothing noise. Median removes isolated spikes. "
                      "Measure on the original raster." if noise else
                      "Brings out detail in low-contrast scenes (CLAHE). The result stays in the original unit and "
                      "inside the original value range, blended 50% with the original; measure on the original raster.")
            self.strength = self.advanced_row("Noise σ in input units" if noise else "Strength",
                                              number(.5 if noise else 2,.001,100))
            if noise:
                self.method.currentIndexChanged.connect(lambda i: self.strength.setEnabled(i==0))
        if mode in ("aoi","open"):
            self.unit = self.add_row("Output",choices([("Celsius","C"),("Kelvin","K")]))
        self.out = self.add_row("Save to", OutputRow("Thermal", formats=[("GeoTIFF",".tif")], parent=self))
        self.add_run_button("Create new raster", self.run)

    def note(self,text):
        label = QLabel(text,self)
        label.setWordWrap(True)
        self.form.addRow(label)
        return label

    def setup_product(self):
        self.method = self.add_row("Product",choices([
            ("Landsat C2 L2 · ST_B10 / B6","landsat"),
            ("MODIS MOD11A1 · day / night","modis"),
            ("ECOSTRESS L2 V1 · packed LST","eco"),
            ("Decoded LST · Kelvin","kelvin"),
            ("Other LST · metadata values","packed")]))
        self.hint = self.note("")
        self.qa = self.add_row("Quality (optional)",LayerCombo(self,role="any",allow_empty=True))
        self.qa.setLayer(None)
        self.extra = [self.add_row(label,number(val,-1e9,1e9,8)) for label,val in
                      [("K per DN",1),("Offset in K",0),("First valid DN",1),("Last valid DN",65535)]]
        self.method.currentIndexChanged.connect(self.product_changed)
        self.combo.layerChanged.connect(self.suggest_product)
        self.product_changed()
        self.suggest_product()

    @staticmethod
    def _is_decoded(layer):
        """True for a float raster (already Kelvin / Celsius), False for packed integer DN."""
        try:
            return _is_float_type(layer.dataProvider().dataType(1))
        except Exception:
            return None

    def suggest_product(self, *_):
        """Pick the product that fits the chosen raster, so the common mistake cannot happen."""
        layer = self.combo.currentLayer()
        decoded = self._is_decoded(layer) if layer is not None else None
        if decoded is None:
            return
        key = self.method.currentData()
        if decoded and key in ("landsat", "modis", "eco", "packed"):
            self.method.setCurrentIndex(self.method.findData("kelvin"))
            self.set_status("This raster is already decoded (floating point), so “Decoded LST · Kelvin” was selected.")
        elif not decoded and key == "kelvin":
            self.method.setCurrentIndex(self.method.findData("landsat"))
            self.set_status("This raster holds packed integer values, so “Landsat C2 L2” was selected. Change it if it is MODIS or ECOSTRESS.")

    def product_changed(self):
        key = self.method.currentData()
        self.hint.setText({
            "landsat":"Use original integer ST pixels. QA_PIXEL excludes fill, dilated cloud, cirrus, cloud, shadow and snow.",
            "modis":"Use original integer LST pixels. Match QC_Day or QC_Night. Only mandatory QA code 0 passes.",
            "eco":"Use geolocated integer LST at 0.02 K per DN. For floating-point Kelvin tiles choose Decoded LST.",
            "kelvin":"Use a georeferenced Kelvin layer, including decoded ASTER, ECOSTRESS or VIIRS LST.",
            "packed":"Enter factors and valid limits from the product metadata. Use surface temperature only, never radiance, fire flags or SWIR."}[key]
            + " Without quality data, screen clouds first.")
        for w in [self.qa]+self.extra:
            show = key in ("landsat","modis") if w is self.qa else key=="packed"
            w.setVisible(show)
            self.form.labelForField(w).setVisible(show)

    def buttons(self,*actions):
        w = QWidget(self)
        layout = QHBoxLayout(w)
        layout.setContentsMargins(0,0,0,0)
        for label,fn in actions:
            layout.addWidget(self.secondary_button(label,fn))
        self.add_widget(w)

    def setup_aoi(self):
        self.note("Brightness temperature only. Ignores atmosphere and reflected radiance. Outside the AOI is NoData.")
        self.input_unit = self.add_row("Input unit",choices([("Kelvin","K"),("Celsius","C")]))
        self.wave = self.add_row("Effective λ (µm)",number(0,0,20))
        self.wave.setSpecialValueText("Enter wavelength")
        self.note("Match λ to your sensor (Landsat B10: 10.9 µm; mid-wave: about 3.5-4 µm). The library picks the matching window.")
        self.session = CanvasToolSession(self.iface)
        self.area = None
        self.buttons(("Draw polygon",self.draw),("Use selection",self.selected))
        self.area_note = self.note("Draw and right-click to finish, or select polygons in the active layer.")
        self.overlay = AoiOverlay(self.iface.mapCanvas())
        self.aoi_bar = AoiBar(self.overlay, self.clear_area, "Show AOI on map", self)
        self.add_widget(self.aoi_bar)
        self.presets = json.loads(QSettings().value("TIPS/materials_v1",
            '{"Water":0.99,"Vegetation":0.98,"Concrete":0.94,"Asphalt":0.95}'))
        self.material = self.add_row("Material",QComboBox())
        self.eps = self.add_row("Emissivity",number(.98,.001,1,5))
        self.material.currentTextChanged.connect(self.choose)
        self.eps.valueChanged.connect(self.mark_custom)
        self.refresh()
        self.buttons(("Library…",self.open_library),("Save as preset",self.save),("Delete preset",self.delete))

    def open_library(self):
        try:
            from .emissivity_library_dialog import EmissivityLibraryDialog
        except ImportError:
            from gui.emissivity_library_dialog import EmissivityLibraryDialog
        dlg = EmissivityLibraryDialog(self.wave.value(),self)
        if dlg.exec_() and dlg.chosen:
            material,value = dlg.chosen
            self.eps.setValue(value)
            self.area_note.setText("{}: emissivity {:.2f}".format(material.name,value))

    def mark_custom(self,value):
        if value != self.presets.get(self.material.currentText()):
            self.material.setCurrentIndex(0)

    def choose(self,name):
        if name in self.presets:
            self.eps.setValue(self.presets[name])

    def refresh(self,name=""):
        self.material.clear()
        self.material.addItems(["Custom"]+sorted(self.presets))
        self.material.setCurrentText(name or "Custom")

    def save(self):
        name, ok = QInputDialog.getText(self,"Save emissivity","Material name")
        name = name.strip()
        if ok and name and name != "Custom":
            self.presets[name] = self.eps.value()
            QSettings().setValue("TIPS/materials_v1",json.dumps(self.presets))
            self.refresh(name)

    def delete(self):
        self.presets.pop(self.material.currentText(),None)
        QSettings().setValue("TIPS/materials_v1",json.dumps(self.presets))
        self.refresh()

    def clear_area(self):
        self.area = None
        self.overlay.clear()
        self.area_note.setText("Draw and right-click to finish, or select polygons in the active layer.")

    def draw(self):
        self.area = None
        self.overlay.clear()
        self.aoi_bar.refresh()
        tool = GeometryDrawTool(self.iface.mapCanvas(),"polygon")
        tool.geometry_finished.connect(self.accept_area)
        self.session.start(tool)
        self.area_note.setText("Click vertices, then right-click to finish.")

    def selected(self):
        layer = self.iface.activeLayer()
        if not hasattr(layer,"selectedFeatures") or layer.geometryType()!=2 or not layer.selectedFeatureCount():
            return self.warn("Select polygon features in the active vector layer.")
        self.accept_area(QgsGeometry.unaryUnion([f.geometry() for f in layer.selectedFeatures()]),layer.crs())

    def accept_area(self,g,crs):
        self.session.stop()
        self.area = None
        if g.isEmpty() or not g.isGeosValid():
            return self.warn("Invalid polygon. Draw again.")
        self.area = (QgsGeometry(g),crs)
        self.overlay.set_areas([self.area])
        self.aoi_bar.refresh()
        self.area_note.setText("Area ready · {:.6g} square map units".format(g.area()))

    def _out_name(self, layer, key):
        stem = layer.name()
        P = PathManager
        if key == "guided":
            return P.stem("Noise-guided", stem, "s" + P.num(self.strength.value(), 3))
        if key == "median":
            return P.stem("Noise-median", stem, "3x3")
        if key == "clahe":
            return P.stem("Contrast-clahe", stem, "s" + P.num(self.strength.value()))
        if key == "aoi":
            return P.stem("Emissivity", stem, "e" + P.num(self.eps.value(), 3), "w" + P.num(self.wave.value()))
        stem = P.drop_words(stem, ("kelvin", "celsius"))     # the output unit is the first word; the old one is dropped
        # "kelvin" is the decoded-LST product: naming it again would give Celsius_kelvin_...
        return P.stem("Celsius" if self.unit.currentData() == "C" else "Kelvin", stem, "" if key == "kelvin" else key)

    def run(self):
        layer = self.combo.currentLayer()
        if not layer:
            return self.warn("Select a single-band raster.")
        key = "aoi" if self.mode=="aoi" else self.method.currentData()
        if self.mode == "open" and key in ("landsat","modis","eco","packed") and self._is_decoded(layer):
            return self.warn("This raster is already decoded (floating point). Choose “Decoded LST · Kelvin” as the product; "
                             "Landsat / MODIS / ECOSTRESS products expect the original integer values.")
        try:
            options = dict(input=layer_path(layer),method=key,
                           output=self.out.resolve(self._out_name(layer,key)))
            if self.mode in ("aoi","open"):
                options.update(unit=self.unit.currentData())
            if self.mode == "aoi":
                if not self.area or not layer.crs().isValid() or not self.area[1].isValid():
                    return self.warn("Set an AOI and check both coordinate systems.")
                if self.wave.value()<2:
                    return self.warn("Enter the sensor's thermal wavelength: 2 µm or more (for example 3.9 or 10.9).")
                geom = to_crs(*self.area,layer.crs())
                options.update(geometry=json.loads(geom.asJson(15)),epsilon=self.eps.value(),
                               wave=self.wave.value(),input_unit=self.input_unit.currentData())
            elif self.mode=="open":
                if key in ("landsat","modis"):
                    options.update(qa=layer_path(self.qa.currentLayer()))
                elif key=="packed":
                    options.update(zip(("scale","offset","low","high"),[w.value() for w in self.extra]))
                    if options["scale"]<=0 or options["low"]>options["high"]:
                        return self.warn("Check scale and valid DN range.")
            else:
                options.update(strength=self.strength.value())
                if key=="clahe":
                    st = stats_for(layer)
                    lo, hi = float(st.minimumValue), float(st.maximumValue)
                    if st.approximate:            # a sampled range can miss the extremes: widen it a little
                        pad = 0.05*(hi-lo)
                        lo, hi = lo-pad, hi+pad
                    options.update(range=[lo,hi])
            self.submit(self.TITLE, process, {"options":options},self.done)
        except Exception as exc:
            self.warn(str(exc))

    def done(self,result):
        self.loader.add_raster(result["output_path"],replace=False)
        self.set_status("{:,} pixels · {} · {}".format(result["count"],result["unit"] or "source units",result["device"].upper()))
