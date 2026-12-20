import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
collect_ignore_glob = ["test_*gui*.py", "test_draw_select.py", "test_tool_switching.py",
                       "test_presets_naming.py", "test_layer_pickers.py",
                       "test_tiled_equivalence.py", "test_profile_inspect.py",
                       "test_drawing_features.py", "test_inventory.py", "test_draw_escape.py", "test_landsat_real.py", "fetch_landsat.py", "fetch_sensors.py", "test_sensors_real.py", "test_combo_popup.py", "test_open_product.py", "test_toolkit_rows.py", "run_all.py"]
