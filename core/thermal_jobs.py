"""Isolate CUDA, rasterio and their dependencies from the QGIS runtime."""
import json
import os
import subprocess
import tempfile
from . import device_utils


def process(options, progress_callback=None, is_cancelled=None):
    dest = options["output"]
    if os.path.exists(dest):
        raise ValueError("Choose a new output filename.")
    folder = os.path.dirname(os.path.abspath(dest))
    os.makedirs(folder, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        spec = os.path.join(tmp, "job.json")
        temp = os.path.join(tmp, "result.tif")
        with open(spec, "w") as f:
            json.dump(dict(options, output=temp, device=device_utils.get_active_device()), f)
        args = [device_utils.get_conda_python_path(),
                os.path.join(os.path.dirname(__file__), "thermal_worker.py"), spec]
        log = os.path.join(tmp, "log")
        with open(log, "w") as out:
            with subprocess.Popen(args, stdout=out, stderr=out, **device_utils.get_subprocess_kwargs()) as proc:
                while proc.poll() is None:
                    if is_cancelled and is_cancelled():
                        proc.kill()
                        proc.wait()
                        raise RuntimeError("Cancelled")
                    try:
                        proc.wait(timeout=.3)
                    except subprocess.TimeoutExpired:
                        with open(log, errors="replace") as f:
                            last = f.read().splitlines()
                        if progress_callback and last and last[-1].isdigit():
                            progress_callback(int(last[-1]), "Processing thermal pixels")
        with open(log, errors="replace") as f:
            lines = f.read().strip().splitlines()
        if proc.returncode or not lines:
            raise RuntimeError(lines[-1] if lines else "Thermal worker stopped.")
        result = json.loads(lines[-1])
        os.rename(temp, dest)
        return dict(result, output_path=dest)
