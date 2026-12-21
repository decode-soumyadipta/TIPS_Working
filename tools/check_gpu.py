"""One-command health check of the TIPS compute environment (Windows / NVIDIA CUDA).

Run it with the environment's own Python, from anywhere:

    "%APPDATA%\\QGIS\\QGIS3\\profiles\\default\\python\\plugins\\TIPS\\vendor\\env\\python.exe" ^
        "%APPDATA%\\QGIS\\QGIS3\\profiles\\default\\python\\plugins\\TIPS\\tools\\check_gpu.py"

It reports the NVIDIA driver, the PyTorch/CUDA build, runs a real computation on
the card, and imports every library the plugin needs. Exit code 0 means the
GPU path is ready; 1 means the plugin will still work, on the processor.
"""
import os
import shutil
import subprocess
import sys
import time

# Same startup the plugin gives this environment, so the check reflects real use
# even when launched bare: the environment's DLL folder on PATH, and an MKL
# threading layer that cannot collide with PyTorch's OpenMP runtime.
_dll = os.path.join(sys.prefix, "Library", "bin")
if os.path.isdir(_dll) and _dll.lower() not in os.environ.get("PATH", "").lower():
    os.environ["PATH"] = _dll + os.pathsep + os.environ.get("PATH", "")
if os.path.isfile(os.path.join(_dll, "tbb12.dll")):
    os.environ.setdefault("MKL_THREADING_LAYER", "TBB")

OK, BAD = "[ ok ]", "[FAIL]"
problems = []


def line(ok, text):
    print("{} {}".format(OK if ok else BAD, text))
    if not ok:
        problems.append(text)


def driver():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=name,driver_version,memory.total",
                              "--format=csv,noheader"], capture_output=True, text=True, timeout=20)
        return out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


def main():
    print("Python {} at {}".format(sys.version.split()[0], sys.executable))
    d = driver()
    line(d is not None, "NVIDIA driver: {}".format(d or "nvidia-smi found no card (install or update the NVIDIA display driver)"))

    try:
        import torch
        line(True, "PyTorch {} (CUDA build {})".format(torch.__version__, torch.version.cuda))
        cuda = torch.cuda.is_available()
        line(cuda, "CUDA available: {}".format(cuda))
        if cuda:
            p = torch.cuda.get_device_properties(0)
            print("       {} - {:.1f} GB, compute capability {}.{}".format(
                p.name, p.total_memory / 1e9, p.major, p.minor))
            import numpy as np
            m = np.random.rand(600, 600)            # a CPU matrix product too: this is what aborted
            line(bool(np.isfinite(m @ m).all()), "NumPy matrix product alongside PyTorch (no OpenMP clash)")
            x = torch.randn(3000, 3000, device="cuda")
            torch.cuda.synchronize()
            t = time.time()
            for _ in range(10):
                y = x @ x
            torch.cuda.synchronize()
            line(bool(torch.isfinite(y).all()), "GPU computation works ({:.0f} ms for ten 3000x3000 products)".format((time.time() - t) * 1000))
    except Exception as exc:                                    # noqa: BLE001 - report, never crash
        line(False, "PyTorch: {}".format(exc))

    for name, probe in (("OpenCV", lambda m: m.__version__), ("rasterio", lambda m: "{} (GDAL {})".format(m.__version__, m.__gdal_version__)),
                        ("SimpleITK", lambda m: m.Version_VersionString()), ("numpy", lambda m: m.__version__),
                        ("scipy", lambda m: m.__version__)):
        mod = {"OpenCV": "cv2"}.get(name, name)
        try:
            m = __import__(mod)
            line(True, "{} {}".format(name, probe(m)))
        except Exception as exc:                                # noqa: BLE001
            line(False, "{}: {}".format(name, exc))

    try:
        from rasterio.warp import transform
        x, y = transform("EPSG:4326", "EPSG:32644", [80.0], [20.0])
        line(abs(x[0] - 395390.7) < 1 and abs(y[0] - 2211793.6) < 1, "Map projections work (80E 20N -> UTM 44N)")
    except Exception as exc:                                    # noqa: BLE001
        line(False, "Map projections: {}".format(exc))

    print()
    print("READY: the GPU path will be used." if not problems else
          "NOT READY: {} problem(s). TIPS still runs on the processor.".format(len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
