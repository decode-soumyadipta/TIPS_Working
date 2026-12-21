"""End to end: real thermal jobs run on the NVIDIA card through the compute environment.

Starts the same subprocess the plugin starts (thermal_jobs.process -> thermal_worker.py in the
compute environment), once on CUDA and once on the processor, and checks that

* the job really executed on the device that was asked for (CUDA is not silently skipped),
* the output is a valid raster, the input file is untouched,
* GPU and CPU agree (a GPU path that changes the numbers would be a defect).

Run with QGIS's Python:  python tests/test_gpu_worker_e2e.py
Skips (exit 0) when no compute environment with CUDA is available.
"""
import hashlib
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(HERE))
PKG = os.path.basename(HERE)

import numpy as np
from osgeo import gdal
from qgis.core import QgsApplication

app = QgsApplication([], False)
app.initQgis()

du = __import__(PKG + ".core.device_utils", fromlist=["x"])
tj = __import__(PKG + ".core.thermal_jobs", fromlist=["x"])

fails = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


py = du.get_conda_python_path()
status = du.get_hardware_status()
if not py or not status.get("has_gpu"):
    print("SKIP: no compute environment with a CUDA device on this machine")
    sys.exit(0)
print("compute interpreter:", py)

work = tempfile.mkdtemp(prefix="tips_gpu_e2e_")
src = os.path.join(work, "scene.tif")
yy, xx = np.mgrid[0:700, 0:900]                                   # > one 512 px window in both directions
rng = np.random.default_rng(7)
clean = 300 + 6 * np.sin(xx / 60.0) + 20 * np.exp(-((xx - 500) ** 2 + (yy - 300) ** 2) / 900.0)
noisy = (clean + rng.normal(0, 0.5, clean.shape)).astype("float32")
ds = gdal.GetDriverByName("GTiff").Create(src, 900, 700, 1, gdal.GDT_Float32)
ds.SetGeoTransform((500000, 30, 0, 3000000, 0, -30))
ds.SetProjection("EPSG:32644")
ds.GetRasterBand(1).WriteArray(noisy)
ds = None
before = sha(src)


def run(method, device, tag="", **extra):
    du.set_active_device(device)
    out = os.path.join(work, "{}_{}{}.tif".format(method, device, tag))
    options = dict(input=src, output=out, method=method, strength=0.5)
    options.update(extra)
    res = tj.process(options)
    ds = gdal.Open(out)
    arr = ds.GetRasterBand(1).ReadAsArray().astype("float64")
    ds = None
    return res, arr


try:
    for method, extra in (("guided", {}), ("median", {}), ("clahe", {"range": [float(noisy.min()), float(noisy.max())]})):
        gres, g = run(method, "cuda", **extra)
        cres, c = run(method, "cpu", **extra)
        check(gres.get("device") == "cuda", "{}: ran on CUDA".format(method))
        check(cres.get("device") == "cpu", "{}: CPU run ran on the processor".format(method))
        check(g.shape == noisy.shape and np.isfinite(g).mean() > 0.95, "{}: valid output of the same size".format(method))
        diff = np.nanmax(np.abs(g - c))
        check(diff < 0.05, "{}: GPU and CPU agree (max difference {:.4f})".format(method, diff))
    # the filter must reduce error against the noise-free scene, on the GPU
    gres, g = run("guided", "cuda", tag="_noise")
    err_in, err_out = np.sqrt(np.mean((noisy - clean) ** 2)), np.sqrt(np.nanmean((g - clean) ** 2))
    check(err_out < err_in, "guided filter lowers the error on the GPU ({:.3f} -> {:.3f} K)".format(err_in, err_out))
    check(sha(src) == before, "the input file is untouched")
finally:
    du.set_active_device("cuda")

print("FAILURES: %d" % len(fails))
sys.exit(1 if fails else 0)
