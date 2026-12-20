"""Inventory thumbnails: rainbow for single-band rasters, natural colour for RGB; originals untouched."""
import os, json
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from PIL import Image
from core import inventory as inv


def tif(path, bands, dtype):
    arr = bands
    with rasterio.open(path, "w", driver="GTiff", height=arr.shape[1], width=arr.shape[2], count=arr.shape[0],
                       dtype=dtype, crs="EPSG:32644", transform=from_origin(500000, 3000000, 30, 30), nodata=None) as d:
        d.write(arr.astype(dtype))


def test_single_band_thumbnail_is_rainbow(tmp_path):
    g = np.linspace(290, 320, 64 * 64, dtype="float32").reshape(1, 64, 64)
    p = str(tmp_path / "t.tif"); tif(p, g, "float32")
    before = open(p, "rb").read()
    out = str(tmp_path / "t_r.png")
    assert inv._make_thumbnail(p, out)
    im = np.asarray(Image.open(out).convert("RGB")).astype(int)
    assert im.shape[-1] == 3 and not (im[..., 0] == im[..., 1]).all()          # coloured, not grey
    lo, hi = im[:4], im[-4:]               # first rows = coldest, last rows = hottest
    assert lo[..., 2].mean() > lo[..., 0].mean()                                # cold end is blue/violet
    assert hi[..., 0].mean() > hi[..., 2].mean()                                # hot end is red
    assert open(p, "rb").read() == before                                       # raster itself untouched


def test_rgb_thumbnail_keeps_natural_colour(tmp_path):
    y, x = np.mgrid[0:32, 0:32]
    a = np.stack([x * 8, y * 8, (x + y) * 4]).astype("uint8")                  # three different channels
    p = str(tmp_path / "rgb.tif"); tif(p, a, "uint8")
    out = str(tmp_path / "rgb_r.png"); assert inv._make_thumbnail(p, out)
    im = np.asarray(Image.open(out).convert("RGB")).astype(float)
    c = lambda u, v: np.corrcoef(u.ravel(), v.ravel())[0, 1]
    assert c(im[..., 0], a[0]) > 0.95 and c(im[..., 1], a[1]) > 0.95            # each channel stays itself, no rainbow


def test_old_grey_thumbnails_are_rebuilt_on_load(tmp_path):
    g = np.linspace(290, 320, 32 * 32, dtype="float32").reshape(1, 32, 32)
    p = str(tmp_path / "scene.tif"); tif(p, g, "float32")
    index = str(tmp_path / "Inventory" / "index.json")
    I = inv.Inventory(index); I.ingest([str(tmp_path)])
    rid, rec = next(iter(I.records.items()))
    old = str(tmp_path / "old.png"); Image.new("L", (8, 8), 100).save(old)
    rec["thumbnail"] = old; I.save()
    J = inv.Inventory(index)
    assert J.records[rid]["thumbnail"].endswith(inv.THUMB_SUFFIX) and os.path.exists(J.records[rid]["thumbnail"])
