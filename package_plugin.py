"""
TIPS Plugin Packager
====================

Builds the exact folder to carry to another machine, and a zip of it.

Run it with any Python 3 (the QGIS one or a system one)::

    python package_plugin.py            # writes dist/TIPS and dist/TIPS.zip
    python package_plugin.py --no-model # omit the super-resolution model

What is included is decided by an explicit allow-list rather than by copying the
whole working directory and deleting things afterwards. A packager that starts
from "everything" eventually ships a scratch file, a test output or a
multi-gigabyte sample dataset; one that starts from "nothing" cannot.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))

#: Directories copied whole (minus the excluded names below).
DIRS = ["core", "gui", "coregistration", "assets", "resources", "docs", "tests"]

#: Individual files that must travel.
FILES = ["__init__.py", "tips_plugin.py", "metadata.txt", "requirements-env.txt",
         "README_FIRST.txt",
         # The standalone mid-wave pipeline and its verification, which run
         # outside QGIS on any machine with the scientific stack.
         "hotsat_mwir_pipeline.py",
         "run_verification.sh"]

#: The trained super-resolution model. Everything else works without it.
MODEL_DIR = os.path.join("AnyTSRpp-superresolution", "checkpoints")

#: Offline emissivity libraries. Carried only on request: a full CAMEL year is
#: several gigabytes, and a scene-specific subset is usually what travels.
EMISSIVITY_DIR = os.path.join("data", "emissivity")

#: Optional extras carried inside the package when present.
VENDOR_DIR = "vendor"        # wheels and/or a ready-made compute environment
TOOLS_DIR = "tools"          # offline installer helpers

#: Never copied, wherever they appear.
EXCLUDE_DIRS = {"__pycache__", ".git", ".idea", ".vscode", "scratch", "dist",
                "test_output", "e2e_out", "backend_old_not-working", "database", "data"}
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".log", ".tmp", ".orig", ".rej")
EXCLUDE_PREFIXES = ("._",)


def _skip(name: str) -> bool:
    return (name.endswith(EXCLUDE_SUFFIXES) or name.startswith(EXCLUDE_PREFIXES))


def copy_tree(src: str, dst: str) -> int:
    """Copies a directory, skipping excluded names. Returns bytes copied."""
    total = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        rel = os.path.relpath(root, src)
        target = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target, exist_ok=True)
        for f in files:
            if _skip(f):
                continue
            s = os.path.join(root, f)
            shutil.copy2(s, os.path.join(target, f))
            total += os.path.getsize(s)
    return total


#: Written into an empty emissivity folder so the layout is obvious on arrival.
_EMISSIVITY_README = """Offline emissivity libraries live here.

    camel/       CAMEL CAM5K30EM monthly files -- mid-wave, 4.3 um  (use these)
    aster_ged/   ASTER GED AG100 v003 tiles    -- long-wave, 8-12 um

Nothing is downloaded while the plugin runs. Download once, copy here, and the
retrieval works with no network at all. See docs/EMISSIVITY_SETUP.md for the
portals, the commands and how much to fetch.

Without a library the panel still works: choose a constant emissivity or supply
your own raster. It will say plainly that the library is absent rather than
guessing a value.
"""


#: Runs at interpreter start inside the bundled environment, whoever launches it
#: (the plugin, a Command Prompt, a test runner). Puts the environment's own DLL
#: folder on PATH and selects the MKL threading layer that cannot collide with
#: PyTorch's OpenMP runtime. Without it, a bare ``python.exe`` aborts on the first
#: NumPy matrix product (exit code 0xC06D007F or "OMP: Error #15").
ENV_STARTUP_PTH = (
    "import os,sys; d=os.path.join(sys.prefix,'Library','bin'); "
    "os.path.isdir(d) and d.lower() not in os.environ.get('PATH','').lower() and "
    "os.environ.__setitem__('PATH', d+os.pathsep+os.environ.get('PATH','')); "
    "os.path.isfile(os.path.join(d,'tbb12.dll')) and os.environ.setdefault('MKL_THREADING_LAYER','TBB')"
    + chr(10)
)


def write_env_startup(env_root: str) -> str:
    """Installs ENV_STARTUP_PTH into a Windows conda-style environment."""
    sp = os.path.join(env_root, "Lib", "site-packages")
    if not os.path.isdir(sp):
        return ""
    path = os.path.join(sp, "tips_env_startup.pth")
    with open(path, "w", encoding="ascii") as fh:
        fh.write(ENV_STARTUP_PTH)
    return path


def build(out_dir: str, include_model: bool = True, include_vendor: bool = False,
          include_emissivity: bool = False, make_zip: bool = True,
          env_dir: str = "") -> dict:
    pkg = os.path.join(out_dir, "TIPS")
    if os.path.exists(pkg):
        shutil.rmtree(pkg)
    os.makedirs(pkg)

    report = {}
    total = 0
    for d in DIRS:
        src = os.path.join(HERE, d)
        if not os.path.isdir(src):
            continue
        n = copy_tree(src, os.path.join(pkg, d))
        report[d + os.sep] = n
        total += n

    for f in FILES:
        src = os.path.join(HERE, f)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(pkg, f))
            report[f] = os.path.getsize(src)
            total += report[f]

    if include_model:
        src = os.path.join(HERE, MODEL_DIR)
        if os.path.isdir(src):
            n = copy_tree(src, os.path.join(pkg, MODEL_DIR))
            report[MODEL_DIR + os.sep] = n
            total += n
        # The inference runner the model is launched through (core/sr_engine.py) and its helper module.
        for name in ("infer_satvu.py", "range_restore.py"):
            runner = os.path.join("AnyTSRpp-superresolution", name)
            if os.path.isfile(os.path.join(HERE, runner)):
                shutil.copy2(os.path.join(HERE, runner), os.path.join(pkg, runner))
                report[runner] = os.path.getsize(os.path.join(HERE, runner))
                total += report[runner]

    # A ready-made compute environment (Python + PyTorch/CUDA + OpenCV + rasterio
    # + SimpleITK). The plugin finds vendor/env/python.exe first, so the target
    # machine needs no Anaconda, no internet and no wheel installation.
    if env_dir:
        exe = os.path.join(env_dir, "python.exe" if os.name == "nt" else os.path.join("bin", "python"))
        if not os.path.isfile(exe):
            raise SystemExit("--with-env: no Python interpreter found at {}".format(exe))
        dst = os.path.join(pkg, VENDOR_DIR, "env")
        shutil.copytree(env_dir, dst)
        write_env_startup(dst)
        n = sum(os.path.getsize(os.path.join(r, f)) for r, _d, fs in os.walk(dst) for f in fs)
        report[os.path.join(VENDOR_DIR, "env") + os.sep] = n
        total += n

    # tools/ is tiny and makes the package self-servicing on the target.
    tools_src = os.path.join(HERE, TOOLS_DIR)
    if os.path.isdir(tools_src):
        n = copy_tree(tools_src, os.path.join(pkg, TOOLS_DIR))
        report[TOOLS_DIR + os.sep] = n
        total += n

    # The EPSG geoid grid (4 MB) always travels: the Frame Composite needs it to
    # put a sea-level terrain model on the ellipsoid, and newer QGIS releases no
    # longer ship it, so it cannot be assumed on the target machine.
    geoid_src = os.path.join(HERE, "data", "geoid")
    if os.path.isdir(geoid_src):
        n = copy_tree(geoid_src, os.path.join(pkg, "data", "geoid"))
        report[os.path.join("data", "geoid") + os.sep] = n
        total += n

    # The emissivity folder is always created, so the target machine has a
    # place to put a library and an explanation of what belongs there.
    emis_dst = os.path.join(pkg, EMISSIVITY_DIR)
    os.makedirs(os.path.join(emis_dst, "camel"), exist_ok=True)
    os.makedirs(os.path.join(emis_dst, "aster_ged"), exist_ok=True)
    with open(os.path.join(emis_dst, "README.txt"), "w", encoding="utf-8") as fh:
        fh.write(_EMISSIVITY_README)
    if include_emissivity:
        esrc = os.path.join(HERE, EMISSIVITY_DIR)
        if os.path.isdir(esrc):
            n = 0
            for root, dirs, files in os.walk(esrc):
                rel = os.path.relpath(root, esrc)
                target = emis_dst if rel == "." else os.path.join(emis_dst, rel)
                os.makedirs(target, exist_ok=True)
                for f in files:
                    if _skip(f):
                        continue
                    sp = os.path.join(root, f)
                    shutil.copy2(sp, os.path.join(target, f))
                    n += os.path.getsize(sp)
            report[EMISSIVITY_DIR + os.sep] = n
            total += n

    if include_vendor:
        vsrc = os.path.join(HERE, VENDOR_DIR)
        if os.path.isdir(vsrc):
            n = copy_tree(vsrc, os.path.join(pkg, VENDOR_DIR))
            report[VENDOR_DIR + os.sep] = n
            total += n

    if not make_zip:
        return {"folder": pkg, "zip": None, "bytes": total, "zip_bytes": 0, "parts": report}

    zip_path = os.path.join(out_dir, "TIPS.zip")
    if os.path.exists(zip_path):
        os.remove(zip_path)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(pkg):
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
            for f in files:
                p = os.path.join(root, f)
                # Stored with a leading TIPS/ so the zip unpacks straight into
                # the plugins directory with the right folder name.
                z.write(p, os.path.join("TIPS", os.path.relpath(p, pkg)))

    return {"folder": pkg, "zip": zip_path, "bytes": total,
            "zip_bytes": os.path.getsize(zip_path), "parts": report}


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the portable TIPS plugin package.")
    ap.add_argument("--out", default=os.path.join(HERE, "dist"))
    ap.add_argument("--no-model", action="store_true",
                    help="Leave out the super-resolution model file.")
    ap.add_argument("--with-vendor", action="store_true",
                    help="Also carry vendor/ (offline wheels or a bundled compute "
                         "environment). Large: a GPU build of the deep-learning "
                         "stack is several gigabytes.")
    ap.add_argument("--with-env", metavar="DIR", default="",
                    help="Copy a ready-made compute environment (for example the "
                         "conda environment TIPS_env) to vendor/env. The target "
                         "machine then needs no Anaconda and no downloads. ~6 GB.")
    ap.add_argument("--with-emissivity", action="store_true",
                    help="Also carry data/emissivity (the CAMEL and ASTER GED "
                         "libraries) so the target machine needs no download. "
                         "Large: a full CAMEL year is several gigabytes.")
    ap.add_argument("--zip", dest="make_zip", action="store_true", default=True,
                    help="Also write a zip (default).")
    ap.add_argument("--no-zip", dest="make_zip", action="store_false",
                    help="Skip the zip; useful when vendor/ makes it very large.")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    res = build(args.out, include_model=not args.no_model,
                include_vendor=args.with_vendor,
                include_emissivity=args.with_emissivity, make_zip=args.make_zip,
                env_dir=args.with_env)

    print("Package contents")
    for k in sorted(res["parts"]):
        print("  {:<44} {:>9.1f} MB".format(k, res["parts"][k] / 1e6))
    print("")
    print("Folder : {}".format(res["folder"]))
    if res["zip"]:
        print("Zip    : {}  ({:.1f} MB)".format(res["zip"], res["zip_bytes"] / 1e6))
    print("Total  : {:.1f} MB uncompressed".format(res["bytes"] / 1e6))
    print("")
    print("Copy the zip to the other machine and unpack it into the QGIS plugins")
    print("folder, or copy the TIPS folder there directly. See docs/INSTALL.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
