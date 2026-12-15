"""
Verify a collected wheel set before carrying it to an offline machine.

Run this on the machine that built the set. It checks, without installing
anything and without touching the network, that:

* every wheel is a valid archive with intact metadata;
* each one is built for the target's Python version and platform;
* the set resolves completely on its own, so nothing will be missing when the
  offline machine tries to install it.

That last point is the one that matters. A wheel set that is *almost* complete
installs fine on the machine that built it -- pip quietly reaches the network
for the gap -- and then fails on the machine that has no network, which is
exactly where it cannot be fixed.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)
WHEELS = os.path.join(PLUGIN_ROOT, "vendor", "wheels")

#: Exactly what tools/install_compute_env.py asks for, so a set that verifies
#: here is a set that installs there.
TOP_LEVEL = ["torch", "opencv-python-headless", "rasterio", "SimpleITK",
             "tifffile", "numpy<2"]


def read_build_info(wheel_dir):
    info = {}
    path = os.path.join(wheel_dir, "BUILD_INFO.txt")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    info[k] = v
    return info


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wheels", default=WHEELS)
    ap.add_argument("--python-version", default=None)
    ap.add_argument("--platform", default=None)
    args = ap.parse_args()

    info = read_build_info(args.wheels)
    pyver = args.python_version or info.get("python_version", "3.9")
    plat = args.platform or info.get("platform", "win_amd64")
    cuda = info.get("cuda", "unknown")

    if not os.path.isdir(args.wheels):
        print("No wheel folder at {}".format(args.wheels))
        return 1

    wheels = sorted(f for f in os.listdir(args.wheels) if f.endswith(".whl"))
    total = sum(os.path.getsize(os.path.join(args.wheels, f)) for f in wheels)
    print("Wheel set : {}".format(args.wheels))
    print("Built for : Python {} / {} / {}".format(pyver, plat, cuda))
    print("Contents  : {} wheels, {:.0f} MB\n".format(len(wheels), total / 1e6))
    if not wheels:
        print("FAIL: the folder contains no wheels.")
        return 1

    failures = []

    # 1. Every archive must be readable and carry metadata.
    print("Checking archives...")
    bad = []
    for w in wheels:
        p = os.path.join(args.wheels, w)
        try:
            with zipfile.ZipFile(p) as z:
                if z.testzip() is not None:
                    bad.append(w + " (corrupt member)")
                elif not any(n.endswith("METADATA") for n in z.namelist()):
                    bad.append(w + " (no METADATA)")
        except Exception as exc:
            bad.append("{} ({})".format(w, exc))
    print("  {} of {} archives valid".format(len(wheels) - len(bad), len(wheels)))
    if bad:
        failures.append("corrupt or incomplete wheels: " + ", ".join(bad[:5]))

    # 2. Tags must match the target, not the machine that downloaded them.
    print("Checking tags...")
    tag = "cp" + pyver.replace(".", "")
    mismatched = []
    for w in wheels:
        name = w.lower()
        pure = "-py3-none-any.whl" in name or "-py2.py3-none-any.whl" in name
        if pure:
            continue
        if plat.lower() not in name:
            mismatched.append(w)
        elif tag not in name and "abi3" not in name:
            # abi3 wheels are built against the stable ABI and are valid on any
            # later CPython, so cp37-abi3 is correct for a cp39 target.
            mismatched.append(w)
    print("  {} platform-specific wheels, {} mismatched".format(
        sum(1 for w in wheels if "none-any" not in w.lower()), len(mismatched)))
    if mismatched:
        failures.append("wrong Python or platform tag: " + ", ".join(mismatched[:5]))

    # 3. The set must resolve with the network switched off.
    print("Checking the set resolves offline...")
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [sys.executable, "-m", "pip", "install",
               "--no-index", "--find-links", args.wheels,
               "--target", tmp,
               "--python-version", pyver.replace(".", ""),
               "--platform", plat,
               "--only-binary=:all:",
               "--no-warn-script-location", "--disable-pip-version-check",
               "--quiet"] + TOP_LEVEL
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            print("  resolution FAILED")
            for line in tail[-6:]:
                print("    " + line)
            failures.append("the set does not resolve offline")
        else:
            installed = sorted(d for d in os.listdir(tmp)
                               if d.endswith(".dist-info"))
            print("  resolved: {} distributions installed into a scratch folder".format(
                len(installed)))
            for d in installed[:40]:
                print("    - " + d.replace(".dist-info", ""))

    print("")
    if failures:
        print("RESULT: NOT READY")
        for f in failures:
            print("  - " + f)
        return 1
    print("RESULT: READY to carry offline.")
    print("On the target, run:")
    print("  tools/install_compute_env.py   (with the target's QGIS Python)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
