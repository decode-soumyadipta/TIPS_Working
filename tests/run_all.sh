#!/bin/bash
# Runs every test. QGIS-dependent scripts use QGIS's bundled Python; the rest use pytest.
# Usage: tests/run_all.sh [/path/to/QGIS.app]
APP="${1:-/Applications/QGIS.app}"
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$HERE")"
export QT_QPA_PLATFORM=offscreen
export PROJ_DATA="$APP/Contents/Resources/qgis/proj" GDAL_DATA="$APP/Contents/Resources/qgis/gdal"
export PYTHONPATH="$APP/Contents/Resources/python:$PYTHONPATH"
rc=0
for t in inventory inventory_gui draw_select tool_switching presets_naming layer_pickers tiled_equivalence profile_inspect draw_escape landsat_real sensors_real toolkit_rows combo_popup open_product; do
  echo "== $t"; "$APP/Contents/MacOS/python" "$HERE/test_$t.py" 2>&1 | grep -E "FAIL|OK" || rc=1
done
"$ROOT/vendor/env/bin/python" -m pytest -q "$HERE" || rc=1
exit $rc
