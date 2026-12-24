"""
TIPS Super-Resolution Processing Engine
Integrates AnyTSR++ deep learning inference with full GeoTIFF GIS georeferencing.
Supports dual execution: in-process (Python 3.10+) and out-of-process conda runner (QGIS Python 3.7).
"""

import os
import sys
import math
import subprocess
import json
import logging
import threading
import queue
import numpy as np

logger = logging.getLogger(__name__)

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

sr_pkg_dir = os.path.join(plugin_dir, "AnyTSRpp-superresolution")
if sr_pkg_dir not in sys.path:
    sys.path.insert(0, sr_pkg_dir)

try:
    from .device_utils import (get_conda_python_path, get_subprocess_kwargs, get_active_device,
                           close_process, compute_capability, describe_compute_interpreter)
except (ImportError, ValueError):
    from core.device_utils import (get_conda_python_path, get_subprocess_kwargs, get_active_device,
                              close_process, compute_capability, describe_compute_interpreter)


def _resolve_device(device_choice):
    """Resolves a user-facing device choice ('auto'/'gpu'/'cuda'/'cpu') to 'cuda' or 'cpu'."""
    choice = str(device_choice).strip().lower()
    if choice in ("gpu", "cuda"):
        return "cuda"
    if choice == "cpu":
        return "cpu"
    return get_active_device()


def run_super_resolution(
    input_path,
    output_path,
    checkpoint_path=None,
    scale=(4.0, 4.0),
    device_choice="auto",
    patch_size=64,
    overlap=16,
    restore_range=True,
    progress_callback=None,
    is_cancelled=None
):
    """
    Executes AnyTSR++ super-resolution using the dedicated TIPS_env Python environment.
    """
    py_exe = get_conda_python_path()
    runner_script = os.path.join(sr_pkg_dir, "infer_satvu.py")

    if not os.path.isfile(runner_script):
        raise FileNotFoundError(f"AnyTSR++ inference script not found at: {runner_script}")

    scale_h = scale[0] if isinstance(scale, (list, tuple)) else float(scale)
    scale_w = scale[1] if isinstance(scale, (list, tuple)) else float(scale)

    if not checkpoint_path:
        satvu_finetuned = os.path.join(sr_pkg_dir, "checkpoints", "satvu_finetuned.pth")
        satvu_last = os.path.join(sr_pkg_dir, "checkpoints", "satvu_last.pth")
        satvu_best = os.path.join(sr_pkg_dir, "checkpoints", "satvu_best.pth")
        base_best = os.path.join(sr_pkg_dir, "checkpoints", "best.pth")
        if os.path.exists(satvu_finetuned):
            checkpoint_path = satvu_finetuned
        elif os.path.exists(satvu_last):
            checkpoint_path = satvu_last
        elif os.path.exists(satvu_best):
            checkpoint_path = satvu_best
        elif os.path.exists(base_best):
            checkpoint_path = base_best
        else:
            raise FileNotFoundError(
                f"No AnyTSR++ checkpoint found in {os.path.join(sr_pkg_dir, 'checkpoints')} "
                "(expected satvu_finetuned.pth, satvu_last.pth, satvu_best.pth, or best.pth)."
            )

    cmd = [
        py_exe,
        runner_script,
        "--input", input_path,
        "--output", output_path,
        "--checkpoint", checkpoint_path,
        "--scale_h", str(scale_h),
        "--scale_w", str(scale_w),
        "--patch_size", str(patch_size),
        "--overlap", str(overlap),
        "--device", _resolve_device(device_choice)
    ]
    if not restore_range:
        cmd.append("--no_restore_range")

    if progress_callback:
        progress_callback(15, "Launching GPU AnyTSR++ inference in TIPS environment...")

    # Preflight. Launching without the deep-learning package produces a
    # traceback from inside the inference script that says nothing about the
    # real cause; checking first turns that into one actionable sentence.
    cap = compute_capability()
    if not cap["torch"]:
        where = describe_compute_interpreter()
        raise RuntimeError(
            "Super-resolution needs the deep-learning package, which is not installed "
            "in the interpreter this plugin found ({}, {}). {} "
            "Every other tool works without it. To enable super-resolution, follow "
            "section 5 of docs/INSTALL.md, or point the plugin at an existing "
            "environment with the TIPS_PYTHON environment variable.".format(
                where["path"], where["source"], cap["reason"]))

    if _resolve_device(device_choice) == "cuda" and not cap["cuda"]:
        if progress_callback:
            progress_callback(16, "No usable graphics card; running on the processor.")

    sub_kwargs = get_subprocess_kwargs()
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        universal_newlines=True,
        **sub_kwargs
    )

    # Read stdout on a background thread so cancellation is checked on a fixed
    # cadence even if the subprocess produces no output for a long stretch
    # (e.g. stalled model load or a hung GPU driver) rather than only between
    # blocking readline() calls.
    line_queue = queue.Queue()

    def _reader():
        try:
            for line in iter(process.stdout.readline, ""):
                line_queue.put(line)
        finally:
            line_queue.put(None)

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

    output_lines = []
    cancelled = False
    while True:
        if is_cancelled and is_cancelled():
            cancelled = True
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            break

        try:
            line = line_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        if line is None:
            break

        line_str = line.strip()
        if line_str:
            output_lines.append(line_str)
            if "[PROGRESS:" in line_str:
                try:
                    pct = int(line_str.split("[PROGRESS:")[1].split("]")[0])
                    msg = line_str.split("]")[1].strip() if "]" in line_str else line_str
                    if progress_callback:
                        progress_callback(pct, msg)
                except Exception as e:
                    logger.debug("Could not parse SR progress line %r: %s", line_str, e)
            elif "%" in line_str and ("(" in line_str and "%)" in line_str):
                try:
                    pct_str = line_str.split("(")[1].split("%")[0].strip()
                    pct = int(pct_str)
                    if progress_callback:
                        progress_callback(pct, line_str)
                except Exception as e:
                    logger.debug("Could not parse SR progress line %r: %s", line_str, e)
            elif "Processing" in line_str or "Tile" in line_str:
                if progress_callback:
                    progress_callback(30, line_str)

    # The pipe is closed on every path out of this function -- cancelled,
    # failed or successful -- so no file object is left for the collector.
    close_process(process, reader_thread)

    if cancelled:
        return None

    # stdout closing (EOF) does not guarantee the process has fully exited yet --
    # there can be a brief gap between the pipe closing and the OS marking the
    # process as terminated. Wait (bounded) for the real exit code instead of
    # polling instantly, which could otherwise see None and be misreported as
    # a failure even though the process completed successfully.
    try:
        rc = process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        rc = process.poll()

    if rc != 0:
        err_detail = "\n".join(output_lines[-10:]) if output_lines else "Unknown error"
        raise RuntimeError(f"AnyTSR++ super-resolution process failed (Exit Code {rc}):\n{err_detail}")

    if progress_callback:
        progress_callback(100, f"Super-resolution completed: {os.path.basename(output_path)}")

    return os.path.abspath(output_path)
