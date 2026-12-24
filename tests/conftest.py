import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
collect_ignore_glob = ["test_*gui*.py", "test_draw_select.py", "test_tool_switching.py",
                       "test_presets_naming.py", "test_layer_pickers.py",
                       "test_tiled_equivalence.py", "test_profile_inspect.py",
                       "test_drawing_features.py", "test_inventory.py", "test_draw_escape.py", "test_landsat_real.py", "fetch_landsat.py", "fetch_sensors.py", "test_sensors_real.py", "test_combo_popup.py", "test_open_product.py", "test_toolkit_rows.py", "test_gpu_worker_e2e.py", "test_dock_fusion.py", "test_inventory_udm.py", "test_color_ramp_original.py", "test_large_raster.py", "test_satvu_default.py", "test_report_editor.py", "test_extract_points_gui.py", "run_all.py"]
