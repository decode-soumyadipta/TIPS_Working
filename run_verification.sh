#!/usr/bin/env bash
#
# Verifies the land surface temperature pipeline.
#
# Everything the suite needs it creates itself, so this runs with no network
# and no external dataset. If a real product happens to be present the suite
# uses it as an extra check, but never requires one.
#
#   ./run_verification.sh              # use whatever python is on PATH
#   ./run_verification.sh --offline    # never attempt to install anything
#   PYTHON=/path/to/python ./run_verification.sh
#
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE" || exit 1

OFFLINE=0
for arg in "$@"; do
    [ "$arg" = "--offline" ] && OFFLINE=1
done

# ── Pick an interpreter that already has the scientific stack ───────────────
pick_python() {
    if [ -n "${PYTHON:-}" ]; then echo "$PYTHON"; return; fi
    for cand in \
        "$HOME/anaconda3/envs/TIPS_env/python.exe" \
        "$HOME/miniconda3/envs/TIPS_env/python.exe" \
        "$HERE/vendor/env/Scripts/python.exe" \
        "$HERE/vendor/env/bin/python" \
        python3 python
    do
        if command -v "$cand" >/dev/null 2>&1 || [ -x "$cand" ]; then
            if "$cand" -c "import rasterio, numpy, pytest" >/dev/null 2>&1; then
                echo "$cand"; return
            fi
        fi
    done
    # Nothing complete found; fall back to the first working interpreter so the
    # dependency check below can report precisely what is missing.
    for cand in python3 python; do
        command -v "$cand" >/dev/null 2>&1 && { echo "$cand"; return; }
    done
    echo ""
}

PY="$(pick_python)"
if [ -z "$PY" ]; then
    echo "No Python interpreter found. Set PYTHON=/path/to/python and retry."
    exit 1
fi

echo "=============================================================="
echo " Mid-wave Land Surface Temperature pipeline - verification"
echo "=============================================================="
echo "Interpreter : $PY"
"$PY" -c "import sys; print('Version     :', sys.version.split()[0])"
echo ""

# ── Dependencies ───────────────────────────────────────────────────────────
REQUIRED="rasterio numpy scipy pytest shapely"
MISSING=""
for mod in rasterio numpy scipy pytest shapely; do
    "$PY" -c "import $mod" >/dev/null 2>&1 || MISSING="$MISSING $mod"
done

if [ -n "$MISSING" ]; then
    echo "Missing:$MISSING"
    if [ "$OFFLINE" -eq 1 ]; then
        echo "Running with --offline, so nothing will be installed."
        echo "Point PYTHON at an interpreter that already has these packages."
        exit 1
    fi
    if [ -d "$HERE/vendor/wheels" ]; then
        echo "Installing from the local wheel folder (no network)..."
        "$PY" -m pip install --no-index --find-links "$HERE/vendor/wheels" \
              --disable-pip-version-check $REQUIRED || true
    else
        echo "Installing from the package index..."
        "$PY" -m pip install --disable-pip-version-check $REQUIRED || true
    fi
    STILL=""
    for mod in rasterio numpy scipy pytest shapely; do
        "$PY" -c "import $mod" >/dev/null 2>&1 || STILL="$STILL $mod"
    done
    if [ -n "$STILL" ]; then
        echo ""
        echo "Still missing:$STILL - cannot run the suite."
        exit 1
    fi
fi

echo "Dependencies: present"
"$PY" - <<'PYEOF'
import rasterio, numpy, scipy, shapely, pytest
for m in (rasterio, numpy, scipy, shapely, pytest):
    print("  %-10s %s" % (m.__name__, getattr(m, "__version__", "?")))
PYEOF
echo ""

# ── Physical constants, before any test runs ───────────────────────────────
echo "Constants:"
"$PY" - <<'PYEOF'
from hotsat_mwir_pipeline import RHO_K, C2_M_K, LAMBDA_UM, SOLAR_IRRADIANCE_MWIR
print("  lambda   = %.2f um" % LAMBDA_UM)
print("  c2       = %.9e m K" % C2_M_K)
print("  rho=c2/l = %.4f K" % RHO_K)
print("  E_sun    = %.1f W m-2 um-1" % SOLAR_IRRADIANCE_MWIR)
PYEOF
echo ""

# ── The suite ──────────────────────────────────────────────────────────────
echo "Running pytest..."
echo "--------------------------------------------------------------"
"$PY" -m pytest tests/test_hotsat_mwir_pipeline.py -v --tb=short -p no:cacheprovider
STATUS=$?
echo "--------------------------------------------------------------"

if [ $STATUS -eq 0 ]; then
    echo "RESULT: all tests passed."
else
    echo "RESULT: failures above (exit $STATUS)."
fi
exit $STATUS
