"""
Install the accelerated-compute environment on an offline machine.

Run this **with the QGIS Python interpreter on the target machine**, from inside
the installed plugin folder::

    "C:\\Program Files\\QGIS 3.22\\bin\\python-qgis-ltr.bat" tools/install_compute_env.py

It creates ``vendor/env`` next to the plugin and installs the wheels found in
``vendor/wheels`` into it, without any network access. The plugin discovers that
environment automatically and prefers it over anything else on the machine.

Nothing here is required. The plugin is complete on the processor alone; this
only enables super-resolution and the accelerated video export path.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)
WHEELS = os.path.join(PLUGIN_ROOT, "vendor", "wheels")
ENV = os.path.join(PLUGIN_ROOT, "vendor", "env")


def venv_python(env_dir: str) -> str:
    for rel in (("Scripts", "python.exe"), ("bin", "python")):
        p = os.path.join(env_dir, *rel)
        if os.path.exists(p):
            return p
    return os.path.join(env_dir, "Scripts", "python.exe")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wheels", default=WHEELS)
    ap.add_argument("--env", default=ENV)
    ap.add_argument("--check-only", action="store_true",
                    help="Report what would happen and verify an existing environment.")
    args = ap.parse_args()

    print("Plugin folder : {}".format(PLUGIN_ROOT))
    print("Interpreter   : {} ({})".format(sys.executable,
                                           ".".join(map(str, sys.version_info[:3]))))
    print("Wheels        : {}".format(args.wheels))
    print("Environment   : {}\n".format(args.env))

    if args.check_only:
        py = venv_python(args.env)
        if not os.path.exists(py):
            print("No environment installed yet.")
            return 1
        return subprocess.call([py, "-c",
                                "import torch;print('torch', torch.__version__,"
                                "'cuda', torch.cuda.is_available())"])

    # Check the wheels were built for THIS interpreter before installing. A
    # mismatch otherwise surfaces as a confusing resolver error part-way
    # through a multi-gigabyte install.
    info_path = os.path.join(args.wheels, "BUILD_INFO.txt")
    if os.path.isfile(info_path):
        info = {}
        with open(info_path, encoding="utf-8") as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    info[k] = v
        built_for = info.get("python_version", "")
        mine = ".".join(map(str, sys.version_info[:2]))
        print("Wheels were built for Python {} / {} / {}".format(
            built_for, info.get("platform", "?"), info.get("cuda", "?")))
        if built_for and built_for != mine:
            print("")
            print("MISMATCH: this interpreter is Python {}, but the wheels are for {}.".format(
                mine, built_for))
            print("Re-run tools/fetch_compute_wheels.py --python-version {} on a".format(mine))
            print("machine with internet, then rebuild the package.")
            return 1
        print("This interpreter is Python {} - matches.".format(mine))
        print("")

    if not os.path.isdir(args.wheels) or not [f for f in os.listdir(args.wheels)
                                              if f.endswith(".whl")]:
        print("No wheels found. This package was built without them, so the")
        print("accelerated paths are unavailable and everything else still works.")
        print("To add them, run tools/fetch_compute_wheels.py on a machine with")
        print("internet and rebuild the package with --with-vendor.")
        return 1

    if not os.path.exists(venv_python(args.env)):
        print("Creating the environment...")
        # --system-site-packages is deliberately NOT used: the accelerated stack
        # must not shadow the numpy and GDAL that QGIS itself depends on.
        rc = subprocess.call([sys.executable, "-m", "venv", args.env])
        if rc != 0:
            print("Could not create the environment. Is the venv module available?")
            return rc

    py = venv_python(args.env)

    # Bring pip inside the environment up to date from the carried wheels
    # first. A pip old enough to ship with an embedded interpreter cannot read
    # the metadata of current wheels, and the failure it produces names the
    # package rather than itself, which sends people looking in the wrong place.
    print("Updating the installer inside the environment...")
    subprocess.call([py, "-m", "pip", "install", "--no-index",
                     "--find-links", args.wheels, "--disable-pip-version-check",
                     "--quiet", "pip", "setuptools", "wheel"])

    print("Installing from local wheels (no network)...")
    rc = subprocess.call([py, "-m", "pip", "install",
                          "--no-index", "--find-links", args.wheels,
                          # numpy is pinned below 2.0 on purpose: the imaging
                          # and geospatial wheels are compiled against the 1.x
                          # binary interface and fail at import with 2.x.
                          "torch", "opencv-python-headless", "rasterio",
                          "SimpleITK", "tifffile", "numpy<2"])
    if rc != 0:
        print("\nInstallation failed. The usual cause is a wheel built for a")
        print("different Python version than this interpreter. Re-fetch the")
        print("wheels with --python-version {}.".format(
            ".".join(map(str, sys.version_info[:2]))))
        return rc

    print("\nVerifying...")
    subprocess.call([py, "-c",
                     "import torch;print('  torch', torch.__version__);"
                     "print('  CUDA available:', torch.cuda.is_available());"
                     "print('  device:', torch.cuda.get_device_name(0)"
                     " if torch.cuda.is_available() else 'none')"])
    print("")
    print("Done. Restart QGIS; the panel log will name this environment.")
    print("If CUDA shows False, the display driver is missing or too old for this")
    print("build. A cu118 package needs driver 452.39 or newer; cu121 needs 527.41.")
    print("Check the driver with:  nvidia-smi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
