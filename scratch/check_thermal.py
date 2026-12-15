import glob, os, sys, tempfile
sys.path.insert(0,os.getcwd())
from core.thermal_worker import run
import rasterio as rio, numpy as np

path=glob.glob('../Software-Testing/Pak-Sahiwal/*/*SBT.tiff')[0]
with rio.open(path) as src, tempfile.TemporaryDirectory() as tmp:
    a=src.read(1)
    for m in ['guided','median','local','clahe','aoi','kelvin']:
        results=[]
        for device in ['cuda','cpu']:
            out=tmp+'/'+device+'.tif'
            r=run(dict(input=path,output=out,method=m,device=device,strength=2,range=[np.nanmin(a),np.nanmax(a)],
                       input_unit='K',unit='C' if m in ('aoi','kelvin') else '',epsilon=.97,wave=10.9,
                       geometry=dict(type="Polygon",coordinates=[[[72.14,32],[72.16,32],[72.16,32.03],[72.14,32.03],[72.14,32]]])))
            assert r['device']==device
            with rio.open(out) as d:
                assert d.transform==src.transform and d.crs==src.crs
                b=d.read(1)
                results.append(b)
                if m!='aoi': assert np.array_equal(np.isfinite(a),np.isfinite(b))
                if m=='aoi':
                    assert np.isnan(b[0,0])
                    c=14387.76877/10.9
                    expected=c/np.log1p(.97*np.expm1(c/a))-273.15
                    np.testing.assert_allclose(b[np.isfinite(b)],expected[np.isfinite(b)],atol=1e-5)
                if m=='kelvin': np.testing.assert_allclose(b,a-273.15,atol=1e-5)
        print(m,r,np.nanmin(b),np.nanmax(b),np.nanmax(np.abs(results[0]-results[1])),flush=True)
        np.testing.assert_allclose(*results,atol=3e-4)

    for m in ['landsat','modis','eco','packed']:
        t=tmp+"/packed.tif"
        q=tmp+"/qa.tif"
        out=tmp+"/lst.tif"
        v=44000 if m=="landsat" else 15000
        for fname,data in [(t,[[v,0],[v,v+1]]),(q,[[0,0],[1,0]])]:
            with rio.open(fname,"w",driver="GTiff",count=1,dtype="uint16",width=2,height=2,
                          crs=src.crs,transform=src.transform) as d:
                d.write(np.array(data,dtype=np.uint16),1)
        r=run(dict(method=m,input=t,output=out,device="cuda",unit="K",qa=q if m in ("landsat","modis") else "",
                   scale=.02,offset=0,low=1,high=65535))
        with rio.open(out) as d:
            result=d.read(1)
            assert np.isnan(result[0,1])
            if m in ("landsat","modis"): assert np.isnan(result[1,0])
            assert abs(result[0,0]-(v*.00341802+149 if m=="landsat" else 300))<.00003
        print(m,"passed")
