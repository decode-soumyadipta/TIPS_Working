import sys,os,tempfile
sys.path.insert(0,os.path.dirname(os.getcwd()))
from qgis.testing import start_app
from qgis.core import QgsRasterLayer
from osgeo import gdal,osr
import numpy as np
app=start_app()
from TIPS.core import calculator_engine as ce, classification_engine as cl
from TIPS.gui.ranges import stats_for,fit_legend
from TIPS.core.reprojection_engine import reproject_raster_to_degrees
with tempfile.TemporaryDirectory() as tmp:
    p=tmp+"/source.tif"
    d=gdal.GetDriverByName("GTiff").Create(p,30,20,1,gdal.GDT_UInt16)
    d.SetGeoTransform([430000,30,0,3500000,0,-30])
    srs=osr.SpatialReference()
    srs.ImportFromEPSG(32643)
    d.SetProjection(srs.ExportToWkt())
    band=d.GetRasterBand(1)
    band.SetNoDataValue(0)
    band.SetScale(.02)
    band.SetOffset(149.)
    values=np.arange(600,dtype="uint16").reshape(20,30)
    band.WriteArray(values)
    band=None
    d=None
    layer=QgsRasterLayer(p,"scaled")
    st=stats_for(layer)
    print(st)
    assert st.minimumValue==149.02 and st.maximumValue==160.98
    fit_legend(layer)
    out=tmp+"/out.tif"
    ce.run_calculation('Con(A>=159,A,0)',{'A':p},out)
    v=gdal.Open(out).ReadAsArray()
    np.testing.assert_equal(v,np.where(values==0,np.nan,np.where(values>=500,149+values*.02,0)).astype('float32'))
    path=tmp+"/projected.tif"
    reproject_raster_to_degrees(p,in_place=False,output_path=path)
    new=QgsRasterLayer(path,"reprojected")
    print("projected",stats_for(new))
    assert abs(stats_for(new).maximumValue-160.98)<.1
    from TIPS.core import raster_io as rio
    aligned=rio.aligned_dataset(rio.info(path),p,"nearest",exact=True)
    z=rio.read_block(aligned,0,0,aligned.RasterXSize,aligned.RasterYSize)
    assert np.nanmax(z)==160.98
    hist=cl.compute_histogram(p)
    assert hist["max"]==160.98
    del aligned,layer,new
print('scale passed')
