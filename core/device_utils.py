"""
TIPS Device and Hardware Management Utility
Handles automatic detection and configuration of CUDA (NVIDIA GPU) and CPU
across Conda environments and embedded QGIS Python with zero console window popups.
"""

import sys
import platform
import io
import os
import subprocess
import ctypes
import logging

logger = logging.getLogger(__name__)

# Global runtime device preference ("cuda" or "cpu")
_CURRENT_ACTIVE_DEVICE = None
_COMPUTE_CAP_CACHE = {}
_HARDWARE_INFO_CACHE = None


def configure_thermal_safeguards():
    """
    Configures balanced performance environment variables to ensure high GPU throughput.
    """
    safe_threads = str(min(4, max(2, os.cpu_count() // 2 if os.cpu_count() else 2)))
    os.environ["OMP_NUM_THREADS"] = safe_threads
    os.environ["MKL_NUM_THREADS"] = safe_threads
    os.environ["OPENBLAS_NUM_THREADS"] = safe_threads
    os.environ["VECLIB_MAXIMUM_THREADS"] = safe_threads
    os.environ["NUMEXPR_NUM_THREADS"] = safe_threads


def get_clean_conda_env():
    """
    Builds a clean environment dictionary for conda python subprocesses,
    stripping QGIS embedded Python (Python 3.7) PYTHONPATH/PYTHONHOME pollution.
    """
    configure_thermal_safeguards()
    env = dict(os.environ)
    # PYTHONHOME/PYTHONPATH are stripped so a *separate* interpreter is not
    # polluted by QGIS's own. They must be kept when the subprocess is QGIS's
    # interpreter itself, which locates its standard library through them --
    # removing them there leaves it unable to import even argparse.
    py_exe = get_conda_python_path()
    if py_exe and _is_valid_python_exe(py_exe) and os.path.abspath(py_exe) != os.path.abspath(sys.executable or ""):
        for k in ["PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONOPTIMIZE"]:
            env.pop(k, None)

    env["OMP_NUM_THREADS"] = os.environ["OMP_NUM_THREADS"]
    env["MKL_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"]
    env["OPENBLAS_NUM_THREADS"] = os.environ["OPENBLAS_NUM_THREADS"]
    env["VECLIB_MAXIMUM_THREADS"] = os.environ["VECLIB_MAXIMUM_THREADS"]
    env["NUMEXPR_NUM_THREADS"] = os.environ["NUMEXPR_NUM_THREADS"]
    env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True,max_split_size_mb:128"
    env["CUDA_MODULE_LOADING"] = "LAZY"
    env["PYTHONIOENCODING"] = "utf-8"

    if _is_valid_python_exe(py_exe):
        env_dir = os.path.dirname(py_exe)
        scripts_dir = os.path.join(env_dir, "Scripts")
        bin_dir = os.path.join(env_dir, "Library", "bin")
        usr_bin = os.path.join(env_dir, "Library", "usr", "bin")
        mingw_bin = os.path.join(env_dir, "Library", "mingw-w64", "bin")

        conda_dirs = [env_dir, scripts_dir, bin_dir, usr_bin, mingw_bin]
        existing_path = env.get("PATH", "")
        valid_dirs = [d for d in conda_dirs if os.path.isdir(d)]
        if valid_dirs:
            env["PATH"] = ";".join(valid_dirs) + ";" + existing_path
        env["CONDA_PREFIX"] = env_dir

    return env


def close_process(proc, reader_thread=None, join_timeout=2.0):
    """Releases a finished subprocess's pipes.

    A ``Popen`` created with ``stdout=PIPE`` owns real file objects. Reading
    until end-of-file does not close them, so unless they are closed explicitly
    they survive until the garbage collector runs and Python then reports
    "ResourceWarning: unclosed file" from whatever unrelated code happened to be
    executing at that moment. Every subprocess the plugin launches is finalised
    through here so that cannot happen.
    """
    if reader_thread is not None:
        try:
            reader_thread.join(timeout=join_timeout)
        except RuntimeError:
            pass
    for name in ("stdout", "stderr", "stdin"):
        stream = getattr(proc, name, None)
        if stream is not None and not getattr(stream, "closed", True):
            try:
                stream.close()
            except Exception as exc:
                logger.debug("Could not close subprocess %s: %s", name, exc)
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
    except Exception as exc:
        logger.debug("Could not finalise subprocess: %s", exc)


def get_subprocess_kwargs(with_clean_env=True):
    """
    Returns platform-specific subprocess kwargs to completely suppress console/cmd window popups on Windows,
    run with power-safe priority to prevent thermal lockups,
    and provide a clean conda environment isolated from QGIS Python 3.7.
    """
    kwargs = {}
    if os.name == 'nt':
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs['startupinfo'] = startupinfo
        # CREATE_NO_WINDOW (0x08000000) | BELOW_NORMAL_PRIORITY_CLASS (0x00004000)
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000) | 0x00004000
    if with_clean_env:
        kwargs['env'] = get_clean_conda_env()
    return kwargs


#: Name of the folder a compute environment is carried in, inside the plugin.
BUNDLED_ENV_DIRNAME = os.path.join("vendor", "env")

#: File beside the plugin that may name the interpreter to use, one path per
#: line. Lets a site point at an existing environment without editing code.
PYTHON_CONFIG_FILE = "compute_python.txt"


def _plugin_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _candidate_interpreters():
    """Every place a compute interpreter might be, best first.

    Ordered so that what travels *with* the plugin wins over whatever happens to
    be installed on the machine: a package carried to an offline laptop should
    behave the same there as it did on the machine it was built on.
    """
    root = _plugin_root()
    exe = "python.exe" if os.name == "nt" else "python"
    cands = []

    # 1. An explicit choice, from the environment or a file beside the plugin.
    env_override = os.environ.get("TIPS_PYTHON", "").strip()
    if env_override:
        cands.append(env_override)
    cfg = os.path.join(root, PYTHON_CONFIG_FILE)
    if os.path.isfile(cfg):
        try:
            with io.open(cfg, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        cands.append(line)
        except (IOError, OSError) as exc:
            logger.debug("Could not read %s: %s", cfg, exc)

    # 2. An environment bundled inside the plugin folder.
    bundled = os.path.join(root, BUNDLED_ENV_DIRNAME)
    cands.append(os.path.join(bundled, exe))                 # venv layout (Windows)
    cands.append(os.path.join(bundled, "Scripts", exe))      # venv layout (Windows)
    cands.append(os.path.join(bundled, "bin", "python"))     # venv layout (POSIX)

    # 3. A conda environment installed on this machine.
    home = os.path.expanduser("~")
    for base in (os.path.join(home, "anaconda3"),
                 os.path.join(home, "miniconda3"),
                 os.path.join(home, "AppData", "Local", "anaconda3"),
                 os.path.join(home, "AppData", "Local", "miniconda3"),
                 "C:/ProgramData/anaconda3",
                 "C:/ProgramData/miniconda3",
                 "/opt/conda", "/usr/local/anaconda3"):
        for name in ("TIPS_env", "tips_env"):
            cands.append(os.path.join(base, "envs", name, exe))
            cands.append(os.path.join(base, "envs", name, "bin", "python"))

    # 4. Whatever conda environment is currently active.
    prefix = os.environ.get("CONDA_PREFIX")
    if prefix:
        cands.append(os.path.join(prefix, exe))
        cands.append(os.path.join(prefix, "bin", "python"))

    return cands


def _is_valid_python_exe(path):
    """Returns True only if *path* is a real Python executable we can safely
    launch as a subprocess.

    Guards against two Windows-specific traps:
    * ``sys.executable`` inside QGIS can be an empty string or a directory.
    * The Windows Store Python shim lives in ``C:\\Windows\\system32\\`` and
      silently redirects every invocation to the Store -- we never want to use
      it, because Windows surfaces its path in error dialogs, making QGIS
      report the entire probe command string (which starts with
      ``import torch;``) as an "Invalid Data Source".
    """
    if not path:
        return False
    try:
        if not os.path.isfile(path):
            return False
        # It must be a Python interpreter. Inside QGIS, sys.executable is the
        # application binary (qgis-bin.exe), and launching THAT with
        # -c "import torch; ..." starts a second QGIS which tries to open the
        # command text as a layer -- the "Invalid Data Source: ...import torch"
        # message. Only names that are a Python interpreter are accepted.
        base = os.path.basename(path).lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if not (base == "python" or base == "pythonw"
                or (base.startswith("python") and base[6:].replace(".", "").isdigit())):
            return False
        # Reject Windows Store shims (python.exe in system32 or WindowsApps)
        norm = os.path.normcase(os.path.abspath(path))
        bad_roots = (
            os.path.normcase(os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32")),
            os.path.normcase(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")),
        )
        for bad in bad_roots:
            if bad and norm.startswith(bad):
                return False
        return True
    except (OSError, ValueError):
        return False



def _host_python_candidates():
    """Real Python interpreters belonging to the running QGIS, best first.

    ``sys.executable`` is the application binary inside QGIS, so the
    interpreter has to be located from the Python installation's own prefixes.
    """
    exe = "python.exe" if os.name == "nt" else "python3"
    out = [sys.executable]
    for prefix in (getattr(sys, "base_prefix", ""), sys.prefix, sys.exec_prefix):
        if not prefix:
            continue
        out.append(os.path.join(prefix, exe))
        out.append(os.path.join(prefix, "bin", "python3"))
        out.append(os.path.join(prefix, "bin", "python"))
    try:
        import sysconfig
        bindir = sysconfig.get_config_var("BINDIR")
        if bindir:
            out.append(os.path.join(bindir, exe))
            out.append(os.path.join(bindir, "python3"))
    except Exception:
        pass
    # A Windows QGIS keeps its interpreter in <root>pps\PythonNN\python.exe.
    if os.name == "nt":
        import glob
        probe = sys.prefix
        for _ in range(4):
            probe = os.path.dirname(probe)
            if not probe:
                break
            out.extend(glob.glob(os.path.join(probe, "apps", "Python*", "python.exe")))
    return out


def host_python() -> str:
    """The interpreter running QGIS, or "" when it cannot be located."""
    for c in _host_python_candidates():
        if _is_valid_python_exe(c):
            return c
    return ""


def get_conda_python_path():
    """Interpreter to use for the accelerated code paths.

    Falls back to the interpreter running QGIS only when it is a real,
    launchable executable -- ``sys.executable`` inside the embedded QGIS Python
    can be an empty string, a directory, or the Windows Store shim, none of
    which are safe to spawn as a subprocess.
    """
    for c in _candidate_interpreters():
        try:
            if _is_valid_python_exe(c):
                return c
        except (OSError, ValueError):
            continue
    # Fallback: the interpreter running QGIS, located properly rather than
    # assumed to be sys.executable.
    return host_python()


def describe_compute_interpreter():
    """Where the compute interpreter came from, for the panel and the log."""
    found = get_conda_python_path()
    root = _plugin_root()
    if not found:
        return {"path": "", "source": "none found", "bundled": False}
    host = host_python()
    if host and os.path.abspath(found) == os.path.abspath(host):
        return {"path": found, "source": "QGIS's own Python", "bundled": False}
    if os.path.abspath(found).startswith(os.path.abspath(os.path.join(root, "vendor"))):
        return {"path": found, "source": "environment bundled with the plugin", "bundled": True}
    if os.environ.get("TIPS_PYTHON", "").strip() == found:
        return {"path": found, "source": "TIPS_PYTHON environment variable", "bundled": False}
    return {"path": found, "source": "environment found on this machine", "bundled": False}


def set_active_device(device_name):
    """
    Dynamically sets the active execution device ('cuda' or 'cpu').
    Takes effect immediately for all subsequent processing tasks.
    """
    global _CURRENT_ACTIVE_DEVICE
    dev = str(device_name).upper().strip()
    if "GPU" in dev or "CUDA" in dev:
        _CURRENT_ACTIVE_DEVICE = "cuda"
    else:
        _CURRENT_ACTIVE_DEVICE = "cpu"


def get_active_device():
    """
    Device deep-learning work will actually run on: 'cuda' or 'cpu'.

    Resolves to 'cuda' only when a card is present *and* an interpreter with the
    deep-learning package can see it, so a machine with a card but no
    accelerated environment correctly reports 'cpu' instead of failing later.
    """
    global _CURRENT_ACTIVE_DEVICE
    if _CURRENT_ACTIVE_DEVICE is not None:
        return _CURRENT_ACTIVE_DEVICE

    status = get_hardware_status()
    if status.get("has_gpu", False):
        _CURRENT_ACTIVE_DEVICE = "cuda"
        return "cuda"

    _CURRENT_ACTIVE_DEVICE = "cpu"
    return "cpu"


def get_available_devices():
    """
    Returns a dictionary of available compute devices with metadata.
    """
    status = get_hardware_status()
    has_gpu = status.get("has_gpu", False)
    gpu_name = status.get("gpu_name", "NVIDIA GPU")

    devices = {
        "cuda": {
            "name": "GPU" + (f" ({gpu_name})" if has_gpu else ""),
            "available": has_gpu,
            "type": "cuda"
        },
        "cpu": {
            "name": "CPU",
            "available": True,
            "type": "cpu"
        }
    }
    return devices


def _fast_detect_cuda_via_ctypes():
    """
    Instantly queries NVIDIA Driver and GPU via nvcuda.dll in ~0.001s without launching any external process.
    """
    if os.name != 'nt':
        return False, ""
    try:
        cuda = ctypes.windll.LoadLibrary('nvcuda.dll')
        if cuda.cuInit(0) != 0:
            return False, ""
        count = ctypes.c_int()
        if cuda.cuDeviceGetCount(ctypes.byref(count)) != 0 or count.value <= 0:
            return False, ""
        dev = ctypes.c_int()
        if cuda.cuDeviceGet(ctypes.byref(dev), 0) != 0:
            return True, "NVIDIA GPU"
        name = ctypes.create_string_buffer(256)
        if cuda.cuDeviceGetName(name, 256, dev) == 0:
            return True, name.value.decode('utf-8', errors='ignore').strip()
        return True, "NVIDIA GPU"
    except Exception as e:
        logger.debug("ctypes CUDA driver probe failed (nvcuda.dll unavailable or no NVIDIA driver): %s", e)
        return False, ""


def compute_capability(force: bool = False):
    """Whether the accelerated deep-learning stack is actually usable.

    Distinguishes three states that are easy to confuse and that mean very
    different things to a user:

    * a graphics card is present (the driver answers), but nothing can use it;
    * an interpreter with the deep-learning package exists and sees the card;
    * an interpreter exists but the package is missing or cannot see the card.

    Returns:
        ``{"interpreter", "source", "torch", "torch_version", "cuda", "device",
        "reason"}``. ``cuda`` is True only when deep-learning work will really
        run on the card.
    """
    global _COMPUTE_CAP_CACHE
    info = describe_compute_interpreter()
    key = info["path"]
    if not force and _COMPUTE_CAP_CACHE.get("interpreter") == key:
        return _COMPUTE_CAP_CACHE

    result = {"interpreter": key, "source": info["source"], "torch": False,
              "torch_version": "", "cuda": False, "device": "",
              "reason": "Not checked."}

    # Last line of defence: never hand "-c <code>" to something that is not a
    # Python interpreter. Anything else treats the code as a file argument.
    if not _is_valid_python_exe(key):
        result["reason"] = (
            "No Python interpreter is available for the accelerated paths, so "
            "super-resolution is unavailable. Everything else works.")
        _COMPUTE_CAP_CACHE = result
        return result
    probe = ("import torch,sys;"
             "print('CAP|'+torch.__version__+'|'+str(torch.cuda.is_available())+'|'"
             "+(torch.cuda.get_device_name(0) if torch.cuda.is_available() else ''))")
    if not key or not _is_valid_python_exe(key):
        result["reason"] = "No usable compute interpreter found on this machine."
        _COMPUTE_CAP_CACHE = result
        return result
    try:
        p = subprocess.Popen([key, "-c", probe], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, **get_subprocess_kwargs())
        out, err = p.communicate(timeout=30)
        close_process(p)
        if "CAP|" in (out or ""):
            parts = out.strip().split("CAP|")[1].split("|")
            result["torch"] = True
            result["torch_version"] = parts[0]
            result["cuda"] = (parts[1].strip().lower() == "true")
            result["device"] = parts[2].strip() if len(parts) > 2 else ""
            result["reason"] = ("Ready." if result["cuda"] else
                                "Installed, but it cannot see a usable graphics card. "
                                "The display driver is usually missing or too old.")
        else:
            detail = (err or "").strip().splitlines()
            result["reason"] = (
                "No deep-learning package in {}. Super-resolution is unavailable "
                "until one is installed; see docs/INSTALL.md.".format(info["source"]))
            if detail:
                logger.debug("Compute probe stderr: %s", detail[-1][:200])
    except subprocess.TimeoutExpired:
        result["reason"] = "The compute interpreter did not respond within 30 seconds."
    except Exception as exc:
        result["reason"] = "Could not run the compute interpreter: {}".format(exc)

    _COMPUTE_CAP_CACHE = result
    return result


def get_hardware_status():
    """
    Detects system GPU and PyTorch environment cleanly and instantly without popping up any console windows.
    """
    global _HARDWARE_INFO_CACHE
    if _HARDWARE_INFO_CACHE is not None:
        return _HARDWARE_INFO_CACHE

    has_gpu = False
    gpu_name = ""
    torch_ver = "2.5.1"

    # Step 1: Ultra-fast 0ms driver check via ctypes (zero console windows)
    driver_has_gpu, driver_gpu_name = _fast_detect_cuda_via_ctypes()
    if driver_has_gpu:
        has_gpu = True
        gpu_name = driver_gpu_name

    # Step 2: Probe Conda Python for PyTorch version and CUDA verification
    py_exe = get_conda_python_path()
    if _is_valid_python_exe(py_exe):
        try:
            cmd = [
                py_exe,
                "-c",
                "import torch; print('TORCH_OK|' + torch.__version__ + '|' + str(torch.cuda.is_available()) + '|' + (torch.cuda.get_device_name(0) if torch.cuda.is_available() else ''))"
            ]
            sub_kwargs = get_subprocess_kwargs()
            p = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                **sub_kwargs
            )
            out, _ = p.communicate(timeout=15)
            close_process(p)
            if "TORCH_OK" in out:
                parts = out.strip().split("|")
                torch_ver = parts[1]
                cuda_avail = (parts[2].strip().lower() == "true")
                if cuda_avail:
                    has_gpu = True
                    if len(parts) > 3 and parts[3].strip():
                        gpu_name = parts[3].strip()
            else:
                logger.debug("Conda python PyTorch probe did not return TORCH_OK; stdout=%r", out)
        except subprocess.TimeoutExpired:
            logger.debug("Conda python PyTorch probe timed out after 15s (%s)", py_exe)
            close_process(p)
        except (IndexError, ValueError) as e:
            logger.debug("Conda python PyTorch probe returned unexpected output: %s", e)
        except Exception as e:
            logger.debug("Conda python PyTorch probe failed (%s): %s", py_exe, e)
    else:
        logger.debug("No conda python executable found for PyTorch/CUDA probing.")

    # Step 3: Fallback to nvidia-smi with CREATE_NO_WINDOW if still not detected
    if not has_gpu:
        try:
            sub_kwargs = get_subprocess_kwargs()
            p = subprocess.Popen(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                **sub_kwargs
            )
            out, _ = p.communicate(timeout=3)
            close_process(p)
            if out and len(out.strip()) > 0:
                has_gpu = True
                gpu_name = out.strip().splitlines()[0].strip()
        except Exception as e:
            logger.debug("nvidia-smi fallback GPU probe failed (nvidia-smi not on PATH or no GPU): %s", e)

    # A graphics card being *present* and it being *usable for deep learning*
    # are different facts. Reporting the first as if it were the second told
    # users acceleration was enabled on machines where nothing could use it.
    cap = compute_capability()
    usable = bool(has_gpu and cap.get("cuda"))
    cpu_arch = platform.processor() or platform.machine() or "x86_64"

    if usable:
        _HARDWARE_INFO_CACHE = {
            "status_text": f"GPU ({gpu_name})" if gpu_name else "GPU (NVIDIA CUDA)",
            "device_key": "cuda",
            "is_gpu": True,
            "has_gpu": True,
            "gpu_available": True,
            "gpu_name": gpu_name,
            "compute_ready": True,
            "details": "Deep-learning package {} using {}.".format(
                cap.get("torch_version") or "installed", gpu_name or "the graphics card"),
        }
    elif has_gpu:
        _HARDWARE_INFO_CACHE = {
            "status_text": f"CPU (GPU present, not usable)",
            "device_key": "cpu",
            "is_gpu": False,
            "has_gpu": False,
            "gpu_available": True,
            "gpu_name": gpu_name,
            "compute_ready": False,
            "details": "{} detected, but deep-learning work cannot use it. {}".format(
                gpu_name or "A graphics card", cap.get("reason", "")),
        }
    else:
        _HARDWARE_INFO_CACHE = {
            "status_text": "CPU",
            "device_key": "cpu",
            "is_gpu": False,
            "has_gpu": False,
            "gpu_available": False,
            "gpu_name": "",
            "compute_ready": bool(cap.get("torch")),
            "details": "Processor execution ({}).".format(cpu_arch),
        }

    return _HARDWARE_INFO_CACHE

