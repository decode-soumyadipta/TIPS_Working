"""Tests for the data inventory (ingest, index file, spatial + attribute search).

Run with the QGIS Python so metadata and time-zone resolution are available:
    /Applications/QGIS.app/Contents/MacOS/python test_inventory.py
"""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import numpy as np
from osgeo import gdal, osr


def write_tif(path, data, crs_epsg=None, origin=None, res=30.0):
    """Writes a one-band GeoTIFF with GDAL (rasterio is not in the standard QGIS Python)."""
    h, w = data.shape
    typ = {"float32": gdal.GDT_Float32, "uint8": gdal.GDT_Byte}[str(data.dtype)]
    ds = gdal.GetDriverByName("GTiff").Create(path, w, h, 1, typ)
    if crs_epsg:
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(crs_epsg)
        ds.SetProjection(srs.ExportToWkt())
        ds.SetGeoTransform((origin[0], res, 0, origin[1], 0, -res))
    ds.GetRasterBand(1).WriteArray(data)
    ds.FlushCache()
    ds = None

from core.inventory import Inventory, distance_to_footprint_km, fmt_latlon


def make_scene(root, stem, when_utc, sun_elev, easting, northing, png=True, meta=True):
    """A scene folder like a vendor delivery: GeoTIFF + preview PNG + metadata.json."""
    folder = os.path.join(root, stem)
    os.makedirs(folder)
    rng = np.random.default_rng(abs(hash(stem)) % 1000)
    data = (rng.random((200, 300)) * 30 + 280).astype("float32")
    write_tif(os.path.join(folder, stem + ".tiff"), data, 32643, (easting, northing))
    if png:
        from PIL import Image
        Image.fromarray((data[::2, ::2] - 280).astype("uint8") * 8).save(os.path.join(folder, stem + "_preview.png"))
    if meta:
        with open(os.path.join(folder, "metadata.json"), "w") as fh:
            json.dump({"id": stem, "collection": "hotsat-sbt",
                       "properties": {"datetime": when_utc, "platform": "hotsat-1", "gsd": 30,
                                      "view:sun_elevation": sun_elev, "view:off_nadir": 4.2,
                                      "proj:epsg": 32643, "eo:cloud_cover": 3}}, fh)
    return folder


def build(tmp):
    data = os.path.join(tmp, "incoming")
    os.makedirs(data)
    # UTM 43N, central meridian 75E. A: Delhi-ish night, B: ~35 km north day, C: far away (Mumbai-ish) night
    make_scene(data, "20231203_202513_HS1_SBT", "2023-12-03T20:25:13Z", -40.0, 700000, 3180000)
    make_scene(data, "20240115_053000_HS1_SBT", "2024-01-15T05:30:00Z", 38.0, 700000, 3215000)
    make_scene(data, "20240320_190000_HS1_SBT", "2024-03-20T19:00:00Z", -35.0, 300000, 2100000, png=False)
    make_scene(data, "20240401_101010_HS1_SBT", "2024-04-01T10:10:10Z", 60.0, 702000, 3182000, meta=False)
    return data


def test_everything():
    tmp = tempfile.mkdtemp()
    try:
        data = build(tmp)
        inv = Inventory(os.path.join(tmp, "idx", "inventory_index.json"))
        seen = []
        summary = inv.ingest([data], progress=lambda i, n, name: seen.append((i, n)) or True)
        assert summary["added"] == 4 and not summary["skipped"], summary
        assert seen[-1] == (4, 4)
        # index file exists and nothing was copied: records point at the original files
        assert os.path.exists(inv.index_path)
        for rec in inv.records.values():
            assert os.path.commonpath([rec["path"], data]) == data
            assert os.path.exists(rec["thumbnail"])
        # re-ingest updates, does not duplicate
        assert Inventory(inv.index_path).ingest([data])["updated"] == 4
        inv2 = Inventory(inv.index_path)
        assert len(inv2.records) == 4

        a = next(r for r in inv2.records.values() if r["name"].startswith("20231203"))
        assert a["has_metadata"] and a["day_night"] == "Night" and a["utc"] == "2023-12-03T20:25:13"
        assert a["platform"] == "hotsat-1" and a["gsd_m"] == 30
        assert len(a["corners"]) == 4
        # The generated rainbow thumbnail now takes priority over a vendor preview PNG
        # (the PNG is only the fallback when the raster cannot be rendered).
        assert a["thumbnail"].endswith("_r.png") and "thumbnails" in a["thumbnail"]
        c = next(r for r in inv2.records.values() if r["name"].startswith("20240320"))
        assert c["thumbnail"].endswith(".png") and "thumbnails" in c["thumbnail"]   # generated
        d = next(r for r in inv2.records.values() if r["name"].startswith("20240401"))
        assert not d["has_metadata"] and d["day_night"] == "Unknown"
        assert a.get("local") == "2023-12-04T01:55:13" and a["local_label"] == "IST", a.get("local")
        print("centre of A:", fmt_latlon(*a["centre"]), "| local:", a.get("local"), a.get("local_label"))

        names = lambda res: sorted(r["name"][:8] for r, _ in res)
        clat, clon = a["centre"]
        # spatial: default 20 km buffer around A's centre -> A and D (overlapping), not B (35 km N), not C
        assert names(inv2.search(clat, clon)) == ["20231203", "20240401"], names(inv2.search(clat, clon))
        # explicit larger buffer picks up B
        assert names(inv2.search(clat, clon, 60)) == ["20231203", "20240115", "20240401"]
        # tiny buffer still returns scenes containing the point
        assert "20231203" in names(inv2.search(clat, clon, 1))
        # attribute only
        assert names(inv2.search(day_night="Night")) == ["20231203", "20240320"]
        assert names(inv2.search(date_from=dt.date(2024, 1, 1), date_to=dt.date(2024, 3, 31))) == ["20240115", "20240320"]
        assert names(inv2.search(text="0115")) == ["20240115"]
        # progressive: spatial + attribute
        assert names(inv2.search(clat, clon, 60, day_night="Night")) == ["20231203"]
        # (scene D has no metadata, hence no capture time, so a date filter cannot match it)
        assert names(inv2.search(clat, clon, 60, date_from=dt.date(2024, 1, 1))) == ["20240115"]
        # time of day (UTC basis): 05:30 only
        assert names(inv2.search(time_from=dt.time(5, 0), time_to=dt.time(6, 0), time_basis="utc")) == ["20240115"]
        # time range wrapping midnight (UTC): 19:00-21:00 -> A (20:25) and C (19:00)
        assert names(inv2.search(time_from=dt.time(19, 0), time_to=dt.time(21, 0), time_basis="utc")) == ["20231203", "20240320"]
        # results ordered nearest-first for spatial search
        res = inv2.search(clat, clon, 60)
        assert [round(x[1], 1) for x in res] == sorted(round(x[1], 1) for x in res)
        # remove from index leaves files alone
        assert inv2.remove([a["id"]]) == 1 and os.path.exists(a["path"])
        assert len(Inventory(inv.index_path).records) == 3
        # a non-geo tiff is skipped with a reason, not a crash
        bad = os.path.join(tmp, "bad"); os.makedirs(bad)
        write_tif(os.path.join(bad, "plain.tif"), np.zeros((4, 4), "uint8"))
        s = inv2.ingest([bad])
        assert s["added"] == 0 and len(s["skipped"]) == 1, s
        # point-in-polygon sanity
        assert distance_to_footprint_km(0.5, 0.5, [[0, 0], [0, 1], [1, 1], [1, 0]]) == 0
        assert 100 < distance_to_footprint_km(2, 0.5, [[0, 0], [0, 1], [1, 1], [1, 0]]) < 115
        print("inventory OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        from qgis.core import QgsApplication
        _app = QgsApplication([], False)
        _app.initQgis()
    except ImportError:
        pass
    test_everything()
