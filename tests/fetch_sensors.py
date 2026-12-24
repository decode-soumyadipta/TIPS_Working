"""Download small open-data crops from other sensors (Planetary Computer, no login):
MODIS Aqua LST (1 km thermal, Kelvin) and Sentinel-2 L2A visible/NIR (10 m, EO).
Run:  vendor/env/bin/python tests/fetch_sensors.py   (Windows: vendor\\env\\python.exe)
"""
import json, os, urllib.parse, urllib.request
import numpy as np, rasterio
from rasterio.windows import from_bounds
from rasterio.warp import transform_bounds

OUT = os.environ.get("TIPS_LANDSAT_DIR", os.path.expanduser("~/Developer/landsat_test"))
os.makedirs(OUT, exist_ok=True)
API = "https://planetarycomputer.microsoft.com/api"
BB = (78.30, 17.30, 78.60, 17.50)

def search(col, **kw):
    b = {"collections": [col], "bbox": list(BB), "limit": 2}; b.update(kw)
    r = urllib.request.Request(API + "/stac/v1/search", json.dumps(b).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=60))["features"]

def token(col):
    return json.load(urllib.request.urlopen(API + "/sas/v1/token/" + col, timeout=60))["token"]

def signed(href):
    j = json.load(urllib.request.urlopen(API + "/sas/v1/sign?href=" + urllib.parse.quote(href, safe=""), timeout=60))
    return j["href"]

def crop(href, tok, out, bb=BB, kelvin_scale=None, desc=None):
    if os.path.exists(out):
        return                      # already downloaded
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
        with rasterio.open(signed(href)) as s:
            w = from_bounds(*transform_bounds("EPSG:4326", s.crs, *bb), transform=s.transform).round_offsets().round_lengths()
            a = s.read(1, window=w); prof = s.profile; tr = s.window_transform(w)
    nd = None
    if kelvin_scale:
        a = np.where(a == 0, np.nan, a * kelvin_scale).astype("float32"); nd = np.nan
    prof.update(driver="GTiff", height=a.shape[0], width=a.shape[1], transform=tr, dtype=a.dtype,
                nodata=nd, compress="deflate", count=1)
    prof.pop("blockxsize", None); prof.pop("blockysize", None); prof.pop("tiled", None)
    with rasterio.open(out, "w", **prof) as d:
        d.write(a, 1)
        if desc: d.set_band_description(1, desc)
    print(out, a.shape, os.path.getsize(out) // 1024, "KB")

t = token("modis-11A1-061")
for it in search("modis-11A1-061", datetime="2024-04-01/2024-04-30")[:2]:
    day = (it["properties"].get("datetime") or it["properties"]["start_datetime"])[:10].replace("-", "")
    crop(it["assets"]["LST_Day_1km"]["href"], t, os.path.join(OUT, "MODIS_LST_Day_Kelvin_%s.tif" % day),
         bb=(78.0, 17.0, 79.0, 18.0), kelvin_scale=0.02, desc="Land surface temperature (K)")
t = token("sentinel-2-l2a")
it = search("sentinel-2-l2a", datetime="2024-04-20/2024-04-30", query={"eo:cloud_cover": {"lt": 5}})[0]
day = (it["properties"].get("datetime") or it["properties"]["start_datetime"])[:10].replace("-", "")
for b, n in (("B04", "red"), ("B03", "green"), ("B02", "blue"), ("B08", "nir")):
    crop(it["assets"][b]["href"], t, os.path.join(OUT, "Sentinel2_%s_%s_DN.tif" % (n, day)))

# ── Raw (packed integer) products for the "Product" drop-down of Temperature Conversion ──
it = search("landsat-c2-l2", datetime="2024-04-27T00:00:00Z/2024-04-27T23:59:59Z", query={"eo:cloud_cover": {"lt": 5}, "platform": {"eq": "landsat-8"}})[0]
crop(it["assets"]["lwir11"]["href"], "", os.path.join(OUT, "RAW_Landsat_ST_B10_20240427.tif"))
crop(it["assets"]["qa_pixel"]["href"], "", os.path.join(OUT, "RAW_Landsat_QA_PIXEL_20240427.tif"))
for it in search("modis-11A1-061", datetime="2024-04-30/2024-04-30")[:1]:
    for asset, name in (("LST_Day_1km", "RAW_MODIS_LST_Day_1km"), ("QC_Day", "RAW_MODIS_QC_Day")):
        crop(it["assets"][asset]["href"], "", os.path.join(OUT, name + "_20240430.tif"), bb=(78.0, 17.0, 79.0, 18.0))
