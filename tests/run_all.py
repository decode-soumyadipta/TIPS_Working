"""Cross-platform test runner (Windows, macOS, Linux).

    python tests/run_all.py [--qgis-python PATH]

--qgis-python is QGIS's own Python (it has the qgis/osgeo modules), e.g.
  Windows:  "C:\\Program Files\\QGIS 3.44.0\\bin\\python-qgis.bat"  (or python.exe, run from the OSGeo4W shell)
  macOS:    /Applications/QGIS.app/Contents/MacOS/python
The pytest suites use the project's compute environment (vendor/env) when present.
"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
QGIS_SCRIPTS = ["inventory", "inventory_gui", "draw_select", "tool_switching", "presets_naming", "layer_pickers",
                "tiled_equivalence", "profile_inspect", "draw_escape", "landsat_real", "sensors_real",
                "toolkit_rows", "combo_popup", "open_product", "gpu_worker_e2e", "dock_fusion", "inventory_udm", "color_ramp_original", "large_raster", "satvu_default", "report_editor", "extract_points_gui"]


def env_python():
    for rel in ("vendor/env/Scripts/python.exe", "vendor/env/bin/python"):
        p = os.path.join(ROOT, *rel.split("/"))
        if os.path.exists(p):
            return p
    return sys.executable


def main(argv):
    qpy = None
    if "--qgis-python" in argv:
        qpy = argv[argv.index("--qgis-python") + 1]
    # Offscreen on every platform. (An earlier Windows-only workaround here hid a real crash: it is the
    # Fusion style, not offscreen mode, that exposed the stylesheet bug that crashed QGIS 3.16 at
    # start-up; tests/test_dock_fusion.py now covers that directly.)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    bad = 0
    if qpy:
        for t in QGIS_SCRIPTS:
            r = subprocess.run([qpy, os.path.join(HERE, "test_%s.py" % t)], env=env, capture_output=True, text=True)
            tail = [l for l in (r.stdout + r.stderr).splitlines() if "FAIL" in l or "OK" in l or "SKIP" in l]
            print("== %-18s rc=%d  %s" % (t, r.returncode, tail[-1] if tail else ""))
            bad += r.returncode != 0
    else:
        print("(QGIS scripts skipped: pass --qgis-python)")
    py = env_python()
    penv = dict(os.environ)
    root = os.path.dirname(py) if os.name == "nt" else os.path.dirname(os.path.dirname(py))
    dll = os.path.join(root, "Library", "bin")
    if os.path.isdir(dll):                       # conda-style Windows environment
        penv["PATH"] = dll + os.pathsep + penv.get("PATH", "")
        if os.path.isfile(os.path.join(dll, "tbb12.dll")):
            penv.setdefault("MKL_THREADING_LAYER", "TBB")
    bad += subprocess.run([py, "-m", "pytest", "-q", HERE], env=penv).returncode != 0
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
