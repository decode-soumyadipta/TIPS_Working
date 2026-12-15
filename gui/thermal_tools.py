"""Thermal preparation pages shared by the navigator and task queue."""
import json
import os
from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import (QComboBox, QDoubleSpinBox, QLabel, QInputDialog,
                                 QWidget, QHBoxLayout)
from qgis.core import QgsMapLayerProxyModel, QgsGeometry
from qgis.gui import QgsMapLayerComboBox
from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
from .canvas_tools import GeometryDrawTool, CanvasToolSession, to_crs
from .ranges import stats_for
try:
    from ..core.thermal_jobs import process
except ImportError:
    from core.thermal_jobs import process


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
    TITLE = "Draw Thermal Profile"

    def __init__(self, iface, activity):
        super().__init__(iface)
        self.combo = self.add_row("Thermal raster", RasterCombo(self))
        self.activity = activity
        self.add_run_button("Draw thermal profile", self.draw, "chart")
        self.set_status("Drag a line on the map. Applying a threshold updates Activity Mask.")

    def draw(self):
        self.activity.combo_layer.setLayer(self.combo.currentLayer())
        self.activity._on_draw_profile_clicked()


class ThermalPage(ToolPage):
    def __init__(self, iface, mode):
        self.mode = mode
        self.TITLE = {"noise":"Noise Reduction","contrast":"Adaptive Contrast",
                      "open":"Open Thermal Data","aoi":"AOI Emissivity Correction"}[mode]
        super().__init__(iface)
        self.combo = self.add_row("Input raster", RasterCombo(self))
        if mode == "aoi":
            self.setup_aoi()
        elif mode == "open":
            self.setup_product()
        else:
            noise = mode == "noise"
            self.method = self.add_row("Method", choices(
                [("Guided filter","guided"),("Median · 3 × 3","median")] if noise else
                [("CLAHE","clahe"),("Local standardization","local")]))
            self.note("Guided filtering smooths noise while retaining edges. Use median for isolated spikes. "
                      "Use the original raster for measurements." if noise else
                      "Creates a display index from 0 to 1. Use the original raster for temperatures.")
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
        self.qa = self.add_row("Quality (optional)",RasterCombo(self,allow_empty=True))
        self.qa.setLayer(None)
        self.extra = [self.add_row(label,number(val,-1e9,1e9,8)) for label,val in
                      [("K per DN",1),("Offset in K",0),("First valid DN",1),("Last valid DN",65535)]]
        self.method.currentIndexChanged.connect(self.product_changed)
        self.product_changed()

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
        self.note("Use brightness temperature only. This single-wavelength estimate ignores atmospheric path and reflected radiance. Outside the AOI is NoData.")
        self.input_unit = self.add_row("Input unit",choices([("Kelvin","K"),("Celsius","C")]))
        self.wave = self.add_row("Effective λ (µm)",number(0,0,20))
        self.wave.setSpecialValueText("Enter wavelength")
        self.note("Match λ to your sensor. 10.9 µm is a Landsat B10 example. Material values are approximate longwave examples.")
        self.session = CanvasToolSession(self.iface)
        self.area = None
        self.buttons(("Draw polygon",self.draw),("Use selection",self.selected))
        self.area_note = self.note("Draw and right-click to finish, or select polygons in the active layer.")
        self.presets = json.loads(QSettings().value("TIPS/materials_v1",
            '{"Water":0.99,"Vegetation":0.98,"Concrete":0.94,"Asphalt":0.95}'))
        self.material = self.add_row("Material",QComboBox())
        self.eps = self.add_row("Emissivity",number(.98,.001,1,5))
        self.material.currentTextChanged.connect(self.choose)
        self.eps.valueChanged.connect(self.mark_custom)
        self.refresh()
        self.buttons(("Save as preset",self.save),("Delete preset",self.delete))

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

    def draw(self):
        self.area = None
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
        self.area_note.setText("Area ready · {:.6g} square map units".format(g.area()))

    def run(self):
        layer = self.combo.currentLayer()
        if not layer:
            return self.warn("Select a single-band raster.")
        key = "aoi" if self.mode=="aoi" else self.method.currentData()
        try:
            options = dict(input=layer_path(layer),method=key,
                           output=self.out.resolve(("DISPLAY_" if self.mode=="contrast" else "")+key+"_"+os.path.splitext(os.path.basename(layer_path(layer)))[0]))
            if self.mode in ("aoi","open"):
                options.update(unit=self.unit.currentData())
            if self.mode == "aoi":
                if not self.area or not layer.crs().isValid() or not self.area[1].isValid():
                    return self.warn("Set an AOI and check both coordinate systems.")
                if self.wave.value()<2:
                    return self.warn("Enter the effective thermal wavelength from your sensor metadata.")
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
                    options.update(range=[float(st.minimumValue),float(st.maximumValue)])
            self.submit(self.TITLE, process, {"options":options},self.done)
        except Exception as exc:
            self.warn(str(exc))

    def done(self,result):
        self.loader.add_raster(result["output_path"],replace=False)
        self.set_status("{:,} pixels · {} · {}".format(result["count"],result["unit"] or "source units",result["device"].upper()))
