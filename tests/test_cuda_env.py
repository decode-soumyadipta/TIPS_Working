"""CUDA child-process environment: no Windows-unsupported allocator options."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import device_utils as du


def test_windows_never_requests_expandable_segments():
    conf = du.cuda_alloc_conf("win32")
    assert "expandable_segments" not in conf
    assert "max_split_size_mb:128" in conf


def test_other_platforms_keep_expandable_segments():
    for plat in ("linux", "darwin"):
        conf = du.cuda_alloc_conf(plat)
        assert conf.startswith("expandable_segments:True,")
        assert "max_split_size_mb:128" in conf


def test_child_environment_uses_it():
    env = du.get_clean_conda_env()
    assert env["PYTORCH_CUDA_ALLOC_CONF"] == du.cuda_alloc_conf()
    assert env["CUDA_MODULE_LOADING"] == "LAZY"


def test_mkl_layer_is_tbb_when_installed_else_sequential(tmp_path):
    (tmp_path / "Library" / "bin").mkdir(parents=True)
    assert du.mkl_threading_layer(str(tmp_path)) == "SEQUENTIAL"
    (tmp_path / "Library" / "bin" / "tbb12.dll").write_bytes(b"")
    assert du.mkl_threading_layer(str(tmp_path)) == "TBB"


def test_bundled_env_startup_file_content(tmp_path):
    import importlib.util
    import pytest
    packager = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "package_plugin.py")
    if not os.path.isfile(packager):
        pytest.skip("package_plugin.py is a development tool and is not part of the shipped plugin")
    spec = importlib.util.spec_from_file_location("pp", packager)
    pp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pp)
    (tmp_path / "Lib" / "site-packages").mkdir(parents=True)
    path = pp.write_env_startup(str(tmp_path))
    text = open(path).read()
    assert text.startswith("import ") and text.count("\n") == 1      # one line, as .pth requires
    assert "MKL_THREADING_LAYER" in text and "Library" in text
