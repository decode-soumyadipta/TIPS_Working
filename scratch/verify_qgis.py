import os,sys,glob,tempfile
sys.path.insert(0,os.environ.get("TIPS_TEST_PARENT",os.path.dirname(os.getcwd())))
from qgis.core import *
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.testing.mocked import get_iface
from osgeo import gdal
import numpy as np
import traceback, faulthandler
faulthandler.enable()
def hook(ty,val,tb):
    traceback.print_exception(ty,val,tb)
sys.excepthook=hook
from qgis.PyQt import sip
from qgis.testing import start_app
app=start_app(cleanup=False)
from TIPS.gui import tips_dockwidget as td
print("Testing",td.__file__)
from TIPS.core.path_manager import PathManager
from TIPS.core import calculator_engine as calc
from TIPS.gui.ranges import stats_for,fit_legend
def verify():
    tmp=tempfile.TemporaryDirectory()
    PathManager.get_default_output_dir=classmethod(lambda cls:tmp.name)
    path=os.path.abspath(glob.glob('../Software-Testing/Pak-Sahiwal/*/*SBT.tiff')[0])
    project=QgsProject.instance()
    layer=project.addMapLayer(QgsRasterLayer(path,'Sahiwal'))
    project.setCrs(layer.crs())
    iface=get_iface()
    canvas=QgsMapCanvas()
    canvas.resize(900,620)
    canvas.setDestinationCrs(layer.crs())
    canvas.setLayers([layer])
    canvas.setExtent(layer.extent())
    from qgis.PyQt.QtCore import Qt
    canvas.setAttribute(Qt.WA_DontShowOnScreen,True)
    canvas.show()
    iface.mapCanvas=lambda:canvas
    dock=td.TIPSDockWidget(iface)
    dock.resize(480,920)
    dock.setAttribute(Qt.WA_DontShowOnScreen,True)
    dock.show()
    app.processEvents()
    for key in dock._pages:
        dock.open_tool(key)
        app.processEvents()
    print('dock',len(dock._pages))
    st=stats_for(layer)
    a=gdal.Open(path).ReadAsArray()
    assert (st.minimumValue,st.maximumValue)==(np.nanmin(a),np.nanmax(a))
    color=dock.color_ramp_widget
    r=color._build_pseudo_renderer(layer,1,'turbo',st.minimumValue,st.maximumValue,False)
    layer.setRenderer(r)
    out=tmp.name+'/calc.tif'
    result=calc.run_calculation(expression='Con(A > 285, A)',rasters={'A':path},output_path=out)
    b=gdal.Open(out).ReadAsArray()
    np.testing.assert_equal(b,np.where(a>285,a,np.nan).astype('float32'))
    derived=QgsRasterLayer(out,'threshold')
    derived.setRenderer(layer.renderer().clone())
    fit_legend(derived)
    fn=derived.renderer().shader().rasterShaderFunction()
    print('calc',result,fn.colorRampItemList()[0].label)
    assert fn.colorRampItemList()[0].value==np.nanmin(b)
    assert fn.colorRampItemList()[-1].value==np.nanmax(b)
    print('OK',flush=True)

    from TIPS.core import thermal_jobs,device_utils
    from qgis.PyQt.QtCore import Qt,QPoint,QEvent
    from qgis.PyQt.QtGui import QMouseEvent
    from qgis.PyQt.QtTest import QTest
    draw=dock.draw_widget
    draw._ask_text=lambda:"Test label"
    draw._on_geometry("text",QgsGeometry.fromPointXY(layer.extent().center()),layer.crs())
    labels=draw._layers["text"]
    canvas.setLayers([labels,layer])
    canvas.refresh()
    QTest.qWait(1800)
    canvas.waitWhileRendering()
    report=dock.reporting_widget
    from qgis.PyQt.QtGui import QImage
    report.logo=QImage("assets/tips_logo.png")
    report.title_edit.setText("Sahiwal power station")
    report.subtitle.setText("Surface brightness temperature")
    report.footer.setPlainText("Test page with annotated thermal imagery.")
    report.add_view()
    print(report.status.text())
    assert report.pages.count()==1
    print('geo',report.pages.item(0).data(Qt.UserRole).keys())
    canvas.setRotation(21.)
    report.add_view()
    report.title_edit.setText("Rotated view")
    PathManager.get_activity_dir=classmethod(lambda cls,key:os.path.abspath("scratch"))
    pdf=report.export_current_canvas()
    print(report.status.text())
    assert pdf
    canvas.setRotation(0.)
    canvas.refresh()
    QTest.qWait(1200)
    canvas.waitWhileRendering()
    p=canvas.getCoordinateTransform().transform(layer.extent().center())
    pt=QPoint(round(p.x()),round(p.y()))
    view=canvas.viewport()
    flt=draw._drag_filter
    before=next(labels.getFeatures()).geometry().asPoint()
    for t,pos,button,buttons in [(QEvent.MouseMove,pt,Qt.NoButton,Qt.NoButton),(QEvent.MouseButtonPress,pt,Qt.LeftButton,Qt.LeftButton),(QEvent.MouseMove,pt+QPoint(45,23),Qt.NoButton,Qt.LeftButton),(QEvent.MouseButtonRelease,pt+QPoint(45,23),Qt.LeftButton,Qt.NoButton)]:
        print('drag',flt.handle(view,QMouseEvent(t,pos,button,buttons,Qt.NoModifier)))
    after=next(labels.getFeatures()).geometry().asPoint()
    print(before,after)
    assert after.x()>before.x() and after.y()<before.y()
    print('worker',device_utils.get_conda_python_path())
    if not os.environ.get('FAST'): print(thermal_jobs.process(dict(input=path,output=tmp.name+'/guided.tif',method='guided',strength=.5)))
    from TIPS.core.aggregate_engine import aggregate
    for i in (0,1,2):
        color.combo_stretch.setCurrentIndex(i)
        limits=color._calculate_stretch_range(layer,1)
        print("stretch",limits)
        if i==1: assert limits==(np.nanmin(a),np.nanmax(a))
    agg=tmp.name+"/agg.tif"
    aggregate(path,agg,3,grid="coarse")
    z=gdal.Open(agg).ReadAsArray()
    import warnings
    warnings.filterwarnings("ignore",message="Mean of empty slice")
    expected=np.nanmean(a.reshape(395,3,595,3),axis=(1,3)).astype('float32')
    np.testing.assert_allclose(z,expected,atol=1e-4)
    agglayer=QgsRasterLayer(agg,"agg")
    agglayer.setRenderer(layer.renderer().clone())
    fit_legend(agglayer)
    assert agglayer.renderer().classificationMin()==np.nanmin(z)
    assert agglayer.renderer().classificationMax()==np.nanmax(z)
    print("aggregate",np.nanmin(z),np.nanmax(z))
    picker=dock.pixel_picker_widget
    picker.combo.setLayer(layer)
    iy,ix=np.argwhere(a>285)[0]
    gt=gdal.Open(path).GetGeoTransform()
    picker._on_click(QgsPointXY(gt[0]+gt[1]*(ix+.5),gt[3]+gt[5]*(iy+.5)),layer.crs())
    assert len(picker._records)==1
    file=picker._session_file
    picker._on_layer_changed(layer)
    assert not picker._records and os.path.isfile(tmp.name+"/.tips/"+file)
    print('picks passed')
    from TIPS.gui.surface_tools import Surface3DView
    v=Surface3DView()
    v.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress,QPoint(2,2),Qt.LeftButton,Qt.LeftButton,Qt.NoModifier))
    v.mouseMoveEvent(QMouseEvent(QEvent.MouseMove,QPoint(25,25),Qt.NoButton,Qt.LeftButton,Qt.NoModifier))
    assert v.yaw<35 and v.pitch>.45
    v.close()
    print('orbit passed')
    from TIPS.gui.thermal_profile_tool import ThermalProfileMapTool
    page=dock.profile_widget
    page.combo.setLayer(layer)
    page.draw()
    tool=canvas.mapTool()
    assert isinstance(tool,ThermalProfileMapTool)
    assert tool.get_raster()==layer
    tool.profile_extracted.disconnect()
    profiles=[]
    tool.profile_extracted.connect(lambda *args:profiles.append(args))
    tool._extract_line_profile(QgsPointXY(72.15,32.01),QgsPointXY(72.17,32.01))
    assert profiles and len(profiles[0][0])>10
    print("profile",len(profiles[0][0]))
    canvas.unsetMapTool(tool)
    aoi=dock.aoi_widget
    aoi.combo.setLayer(layer)
    aoi.accept_area(QgsGeometry.fromRect(QgsRectangle(72.14,32,72.16,32.03)),layer.crs())
    aoi.wave.setValue(10.9)
    aoi.eps.setValue(.97)
    aoi.out.edit.setText(tmp.name+"/aoi.tif")
    jobs=[]
    aoi.submit=lambda *args:jobs.append(args)
    aoi.run()
    assert jobs
    if not os.environ.get("FAST"):
        r=jobs[0][1](**jobs[0][2])
        assert r["count"]==264538
        print("AOI from UI",r)
    from qgis.PyQt import sip
    dock.cleanup()
    canvas.setLayers([])
    canvas.close()
    dock.close()
    canvas.waitWhileRendering()
    print("delete dock")
    sip.delete(dock)
    print("delete canvas")
    sip.delete(canvas)
    sip.delete(iface.mainWindow())
    sip.delete(derived)
    sip.delete(agglayer)
    sip.delete(v)
    print("clear project")
    project.clear()
    app.processEvents()
    import gc
    gc.collect()
    tmp.cleanup()
    print("exit qgis")
    # QGIS testing owns application teardown.
    print('all passed',flush=True)

verify()
import gc
gc.collect()
app.exitQgis()
sip.delete(app)
print("shutdown complete")
