"""
Collect the accelerated-compute packages for offline installation.

**Run this on a machine that has internet**, then carry the resulting
``vendor/wheels`` folder with the plugin. On the offline machine,
``tools/install_compute_env.py`` installs from it without touching the network.

    python tools/fetch_compute_wheels.py --python-version 3.9 --cuda cu121

Why wheels and not a copied environment
---------------------------------------
A conda or virtual environment has absolute paths baked into its scripts and is
built for one exact Python version. Copying one to a different machine works
until it quietly does not. Wheels are the format designed to be moved: they are
verified on install, and they are matched to the target's Python version rather
than to the one that happened to build them.

The target's Python version matters. QGIS ships its own interpreter, and the
wheels must match it:

    QGIS 3.16 -> Python 3.7      QGIS 3.22 -> Python 3.9
    QGIS 3.28 -> Python 3.9      QGIS 3.34+ -> Python 3.12

Check the target with **Plugins -> Python Console**::

    import sys; print(sys.version)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)

#: Index that serves the CUDA builds of the deep-learning stack.
TORCH_INDEX = "https://download.pytorch.org/whl/{cuda}"

#: Pinned so the same package is produced every time, and so the versions are
#: known to work together on the target's Python.
#:
#: numpy is held below 2.0 deliberately: the imaging and geospatial wheels are
#: compiled against the 1.x binary interface, and mixing them with numpy 2.x
#: produces import errors that only appear at run time on the target machine.
PINS = {
    "torch": "torch==2.5.1",
    "others": ["opencv-python-headless==4.10.0.84", "rasterio==1.3.11",
               "SimpleITK==2.4.0", "tifffile==2024.8.30", "numpy==1.26.4"],
}



def torch_requirements(wheel_dir, python_version):
    """Non-platform-specific requirements declared by the downloaded torch wheel."""
    import glob
    import zipfile
    cands = glob.glob(os.path.join(wheel_dir, "torch-*.whl"))
    if not cands:
        return ["filelock", "typing-extensions", "sympy", "networkx", "jinja2", "fsspec"]
    with zipfile.ZipFile(cands[0]) as z:
        meta = [n for n in z.namelist() if n.endswith("METADATA")][0]
        text = z.read(meta).decode("utf-8", "ignore")

    want = []
    for line in text.splitlines():
        if not line.startswith("Requires-Dist:"):
            continue
        req = line.split("Requires-Dist:", 1)[1].strip()
        spec, _, marker = req.partition(";")
        marker = marker.strip()
        # Skip anything for another platform or an optional extra.
        if "platform_system" in marker or "extra ==" in marker:
            continue
        if "python_version" in marker:
            # Keep only the branch that applies to the target's Python.
            import re
            m = re.search(r'python_version\s*(==|>=|<|>|<=)\s*"([\d.]+)"', marker)
            if m:
                op, ver = m.group(1), m.group(2)
                tgt = tuple(int(x) for x in python_version.split(".")[:2])
                cmp_to = tuple(int(x) for x in ver.split(".")[:2])
                keep = {"==": tgt == cmp_to, ">=": tgt >= cmp_to, "<=": tgt <= cmp_to,
                        ">": tgt > cmp_to, "<": tgt < cmp_to}.get(op, True)
                if not keep:
                    continue
        want.append(spec.strip())
    # mpmath and MarkupSafe arrive transitively, but naming them keeps the set
    # complete even if a future sympy or jinja2 stops declaring them.
    want += ["mpmath", "MarkupSafe"]
    return want


def run(cmd):
    print("  $ " + " ".join(cmd), flush=True)
    return subprocess.call(cmd)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--python-version", default="3.9",
                    help="Python version on the TARGET machine, e.g. 3.9 for QGIS 3.22.")
    ap.add_argument("--cuda", default="cu118",
                    help="CUDA build: cu118 (default; works with drivers from 452.39, "
                         "so it is the safe choice for a machine you cannot check), "
                         "cu121 (needs 527.41+), cu124, or 'cpu'.")
    ap.add_argument("--platform", default="win_amd64",
                    help="Target platform tag, e.g. win_amd64 or manylinux2014_x86_64.")
    ap.add_argument("--out", default=os.path.join(PLUGIN_ROOT, "vendor", "wheels"))
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    pyver = args.python_version.replace(".", "")

    print("Collecting wheels for Python {} / {} / {}".format(
        args.python_version, args.platform, args.cuda))
    print("Into: {}\n".format(args.out))

    base = [sys.executable, "-m", "pip", "download",
            "--dest", args.out,
            "--only-binary=:all:",
            "--python-version", pyver,
            "--platform", args.platform]

    rc = 0
    if args.cuda != "cpu":
        # The CUDA builds live on a separate index; everything else comes from
        # the default one. --no-deps keeps pip from pulling that index's own
        # copies of unrelated packages.
        rc |= run(base + ["--index-url", TORCH_INDEX.format(cuda=args.cuda),
                          "--no-deps", PINS["torch"]])
        # torch's own dependencies, taken from the wheel that was just
        # downloaded rather than guessed. torch pins some of them exactly
        # (sympy==1.13.1 for Python 3.9), and fetching a newer one produces a
        # set that resolves here but not on the offline machine.
        rc |= run(base + torch_requirements(args.out, args.python_version))
    else:
        rc |= run(base + [PINS["torch"]])
    for pkg in PINS["others"]:
        rc |= run(base + [pkg])

    # The installer needs a modern pip *inside* the new environment. QGIS's
    # embedded Python can ship a pip too old to read current wheel metadata,
    # and upgrading it on the offline machine would need the network -- so the
    # upgrade is carried too. These are tiny and architecture independent.
    rc |= run([sys.executable, "-m", "pip", "download", "--dest", args.out,
               "--only-binary=:all:", "pip", "setuptools", "wheel"])

    # Drop any duplicate of a pinned package that arrived as a transitive
    # dependency. Leaving both in the folder lets the offline installer resolve
    # to the wrong one, which is how an ABI mismatch reaches the target.
    for pin in PINS["others"]:
        if "==" not in pin:
            continue
        name, want = pin.split("==")
        prefix = name.lower().replace("-", "_")
        for f in list(os.listdir(args.out)):
            if not f.endswith(".whl"):
                continue
            fl = f.lower()
            if fl.startswith(prefix + "-") and want not in f:
                os.remove(os.path.join(args.out, f))
                print("  removed duplicate {} (keeping {})".format(f, want))

    files = [f for f in os.listdir(args.out) if f.endswith(".whl")]
    size = sum(os.path.getsize(os.path.join(args.out, f)) for f in files)
    print("\n{} wheel(s), {:.0f} MB total".format(len(files), size / 1e6))
    if rc != 0:
        print("\nSome downloads failed. The most common cause is a platform or Python")
        print("version with no published build; check the values you passed.")
        return 1
    print("\nNow build the package carrying them:")
    print("  python package_plugin.py --with-vendor --no-zip")
    print("and copy dist/TIPS to the offline machine.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
