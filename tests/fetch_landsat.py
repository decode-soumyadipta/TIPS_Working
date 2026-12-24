"""Download small Landsat 8/9 Collection 2 Level-2 crops (open data, Microsoft Planetary Computer, no login).
Run with the project env:  vendor/env/bin/python tests/fetch_landsat.py
(Windows: vendor\\env\\python.exe tests\\fetch_landsat.py; a bare conda python aborts on its first NumPy call.)
"""
import json, urllib.request, numpy as np, rasterio, os
from rasterio.windows import from_bounds
from rasterio.warp import transform_bounds
tok=json.load(urllib.request.urlopen("https://planetarycomputer.microsoft.com/api/sas/v1/token/landsat-c2-l2",timeout=60))["token"]

body={"collections":["landsat-c2-l2"],"bbox":[78.3,17.3,78.6,17.5],"datetime":"2024-01-01/2024-04-30","query":{"eo:cloud_cover":{"lt":5},"platform":{"in":["landsat-8","landsat-9"]}},"limit":6}
r=urllib.request.Request("https://planetarycomputer.microsoft.com/api/stac/v1/search",json.dumps(body).encode(),{"Content-Type":"application/json"})
items=json.load(urllib.request.urlopen(r,timeout=60))["features"]
bb=(78.30,17.30,78.60,17.50)
OUT=os.environ.get("TIPS_LANDSAT_DIR",os.path.expanduser("~/Developer/landsat_test")); os.makedirs(OUT,exist_ok=True); os.chdir(OUT)
def crop(href,out,conv=None,desc=None):
    with rasterio.Env(GDAL_HTTP_MAX_RETRY=3,GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".TIF"):
        with rasterio.open(href+"?"+tok) as s:
            w=from_bounds(*transform_bounds("EPSG:4326",s.crs,*bb),transform=s.transform).round_offsets().round_lengths()
            a=s.read(1,window=w); prof=s.profile; tr=s.window_transform(w); nd=s.nodata
    if conv:
        a=np.where(a==0,np.nan,a*0.00341802+149.0).astype("float32"); dt="float32"; nd=np.nan
    else: dt=a.dtype
    prof.update(driver="GTiff",height=a.shape[0],width=a.shape[1],transform=tr,dtype=dt,nodata=nd,compress="deflate",tiled=True,blockxsize=256,blockysize=256,count=1)
    with rasterio.open(out,"w",**prof) as d:
        d.write(a,1); 
        if desc: d.set_band_description(1,desc)
    print(out,a.shape,os.path.getsize(out)//1024,"KB")
for it in items:
    d=it["properties"]["datetime"][:10].replace("-","")
    crop(it["assets"]["lwir11"]["href"],f"Landsat_ST_B10_Kelvin_{d}.tif",conv=True,desc="Surface temperature (K)")
it=items[0]; d=it["properties"]["datetime"][:10].replace("-","")
for b in ("red","green","blue","nir08"):
    crop(it["assets"][b]["href"],f"Landsat_{b}_{d}_DN.tif")
