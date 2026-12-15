# Installing the Thermal Image Processing Suite on an offline machine

Written for: whoever is moving the plugin to a second computer that has **no
internet connection**.

Verified against QGIS 3.16. Declared compatible with QGIS 3.16 through 3.x; the
plugin checks the host at start-up and states plainly what it found.

---

## 1. Read this first: what can and cannot be packaged

| Part | Can it be carried offline? | Size |
|---|---|---|
| **The plugin itself** | Yes, completely | ~8 MB |
| Everything it computes with (numerical, scientific, imaging, geospatial libraries) | **Already inside QGIS** — nothing to carry | 0 |
| The super-resolution model | Yes, included by default | 6 MB |
| The accelerated stack (deep-learning, computer-vision, registration) | Yes, as wheels — see section 5 | 2–3 GB |
| **The graphics-card driver** | **No.** See below. | — |

> **The GPU driver cannot be bundled.** It is a signed vendor installer tied to
> the exact graphics card and operating system of the target machine, and it
> installs into the system, not into the plugin. If the target already runs
> `nvidia-smi` successfully, its driver is installed and you need nothing more.
>
> **The CUDA toolkit is *not* needed.** The accelerated packages bundle their
> own CUDA runtime. Only the **display driver** has to be present.

### Which CUDA build to choose

This is the one decision that will silently break an install if it is wrong.
Check the target's driver first:

```
nvidia-smi
```

The header shows the driver version and the highest CUDA version it supports.
Then pick the build whose requirement it meets:

| Build | Needs driver (Windows) | Use when |
|---|---|---|
| **cu118** (default) | **452.39** or newer | Safe choice. Works on any driver from the CUDA 11.0 family onward. |
| cu121 | 527.41 or newer | Only if the target is known to have a recent driver. |
| cu124 | 550.54 or newer | Newest hardware and drivers. |
| cpu | any | No NVIDIA card. |

A cu118 build runs on a CUDA 11.4 driver through CUDA 11.x minor-version
compatibility: the wheel carries its own runtime, so only the 11.x driver
interface has to match. This is why cu118 is the default here — a cu121 package
fails outright on a driver that cu118 handles.

**Graphics cards supported** by these builds: Maxwell (2014) through Hopper,
which covers essentially every NVIDIA card from the GTX 900 series and every
RTX/Quadro/T-series onward. AMD and Intel graphics are not CUDA devices at all
and fall back to the processor.

So a complete USB stick for a GPU-capable offline laptop holds three things:

1. `TIPS.zip` — the plugin (always).
2. The QGIS installer — only if that machine has no QGIS yet.
3. The graphics driver installer — **only if `nvidia-smi` does not already work
   on that machine.**

---

## 2. Build the package

On the machine that already has the plugin, open a terminal in the plugin
folder:

```
python package_plugin.py
```

This writes:

| Item | What it is |
|---|---|
| `dist/TIPS.zip` | ~7 MB. The thing to copy. Unzips to a folder named `TIPS`. |
| `dist/TIPS/` | The same content unpacked, if you prefer copying a folder. |

Useful variants:

```
python package_plugin.py --no-model      # ~2 MB; drops super-resolution only
python package_plugin.py --with-vendor --no-zip   # includes offline wheels (large)
```

### What is inside

| Part | Size | Needed for |
|---|---|---|
| `core/`, `gui/`, `coregistration/` | 1.2 MB | All processing and all panels |
| `assets/`, `resources/`, `docs/` | 0.9 MB | Icon, graphics, guides |
| `tools/` | tiny | The offline installer helpers |
| `tips_plugin.py`, `__init__.py`, `metadata.txt` | tiny | The plugin itself |
| `AnyTSRpp-superresolution/checkpoints/` | 6.1 MB | Super-resolution only |

Sample imagery, test output, `__pycache__` folders and version-control history
are never included — the packager works from an explicit list of what belongs in
a release rather than copying everything and deleting afterwards.

---

## 3. Install the plugin

### Step 1 — Find the plugins folder

With QGIS running on the target machine:

**Settings → User Profiles → Open Active Profile Folder**, then go into
`python/plugins`. Create `plugins` if it is not there.

Otherwise the usual locations are:

| System | Path |
|---|---|
| Windows | `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\` |
| Linux | `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/` |
| macOS | `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins/` |

### Step 2 — Put the folder there

Unzip `TIPS.zip` into that folder. The result must look exactly like this:

```
plugins/
└── TIPS/
    ├── __init__.py
    ├── tips_plugin.py
    ├── metadata.txt
    ├── core/   gui/   coregistration/
    ├── assets/  resources/  docs/  tools/
    └── AnyTSRpp-superresolution/checkpoints/
```

> **The folder must be named `TIPS`.** If your unzip tool produced
> `plugins/TIPS/TIPS/...`, move the inner folder up one level. A wrong folder
> name is the commonest reason a plugin never appears.

### Step 3 — Enable it

1. Start or restart QGIS.
2. **Plugins → Manage and Install Plugins…**
3. Open the **Installed** tab.
4. Tick **TIPS**.

No internet is used at any point, and "Install from ZIP" is not needed.

### Step 4 — Confirm

- A **TIPS** menu appears on the menu bar, immediately before **Help**.
- **TIPS → Open TIPS Panel** opens the panel on the right.
- Open the **Log** at the bottom right of the panel. It reports the host it
  found, for example:

```
[Host] QGIS 3.22.16-Białowieża, Python 3.9.5, GDAL 3.4.3 - all capabilities present
[Hardware] 8 cores (7 for work), 12.4 GB RAM free of 16.0 GB, GDAL cache 512 MB, compute: CPU
[Compute] Accelerated paths use C:\...\python.exe (QGIS's own Python).
```

If any capability is missing on that QGIS build, the log names it and the
affected controls are hidden rather than failing when clicked.

### Step 5 — Set the output folder

At the top of the panel, set **Output** to a folder on that machine. This is
per-machine and does not travel with the plugin.

**At this point everything works on the processor.** Stop here unless you want
GPU acceleration.

---

## 4. Checking whether the GPU will be used

Open the panel. The header shows the compute device, and the log line above says
which interpreter the accelerated paths use.

The plugin reports a GPU when **all** of these are true:

1. An NVIDIA card is present.
2. Its **display driver** is installed (the plugin probes the driver directly).
3. A Python environment with the CUDA build of the deep-learning package is
   reachable.

If (1) and (2) hold but (3) does not, the panel still reports the card and runs
everything on the processor. That is a complete, correct setup — only
super-resolution is slower.

---

## 5. GPU acceleration offline

> **If you were handed a package that already contains `vendor/wheels`, skip
> straight to 5b.** The collection step has already been done for you. Check
> `vendor/wheels/BUILD_INFO.txt` to see what it was built for.

### The collection step (only if vendor/wheels is missing)

Do this only if the target machine has an NVIDIA card and you need
super-resolution to run fast.

#### 5a. On a machine **with** internet

First find the target's Python version. On the target, open
**Plugins → Python Console** and run `import sys; print(sys.version)`.

| QGIS | Python |
|---|---|
| 3.16 | 3.7 |
| 3.22 | 3.9 |
| 3.28 | 3.9 |
| 3.34 and newer | 3.12 |

Then collect the matching wheels:

```
python tools/fetch_compute_wheels.py --python-version 3.9 --cuda cu118 --platform win_amd64
python tools/verify_wheels.py
python package_plugin.py --with-vendor --no-zip
```

The middle step matters. It confirms the wheel set resolves **on its own**,
with the network switched off. A set that is only *almost* complete installs
fine on the machine that built it, because pip quietly fetches the gap, and
then fails on the offline machine -- which is the one place it cannot be
fixed.

Copy `dist/TIPS` (now several GB) to the USB stick, along with the graphics
driver installer you downloaded from the card vendor.

### 5b. On the offline machine

1. Install the graphics driver, and restart the machine.
2. Install the plugin folder as in section 3.
3. From inside the installed plugin folder, run the installer **with QGIS's own
   Python**:

```
"C:\Program Files\QGIS 3.22\bin\python-qgis-ltr.bat" tools\install_compute_env.py
```

It creates `vendor/env` beside the plugin and installs the wheels into it with
no network access, then prints whether CUDA is visible.

4. Restart QGIS. The log should now read:

```
[Compute] Accelerated paths use ...\TIPS\vendor\env\Scripts\python.exe (environment bundled with the plugin).
```

To re-check later:

```
"C:\Program Files\QGIS 3.22\bin\python-qgis-ltr.bat" tools\install_compute_env.py --check-only
```

### Pointing at an environment you already have

If the target already has a suitable environment, you do not need `vendor/` at
all. Either:

- set the environment variable `TIPS_PYTHON` to that interpreter, or
- create a file `compute_python.txt` beside `tips_plugin.py` containing its full
  path on the first line.

The plugin prefers, in order: `TIPS_PYTHON`, `compute_python.txt`, an
environment bundled in `vendor/env`, a conda environment named `TIPS_env`, and
finally QGIS's own Python.

---

## 6. If something goes wrong

| Symptom | Cause | Fix |
|---|---|---|
| TIPS is not in the plugin list | Wrong folder, or nested `TIPS/TIPS/` | Check the layout in Step 2; restart QGIS |
| TIPS is listed but will not tick | QGIS older than 3.16 | **Help → About**; upgrade QGIS |
| Ticked, but no menu appears | Another plugin failed and interrupted loading | **Plugins → Python Console** and read the error |
| Log says a capability is missing | That QGIS build lacks it | Those controls are hidden; everything else works |
| Panel says compute: CPU, but the machine has an NVIDIA card | Driver missing, or no accelerated environment | Section 5; check the driver first |
| `install_compute_env.py` fails on a wheel | Wheels built for a different Python | Re-fetch with the target's `--python-version` |
| CUDA available: False after installing | Display driver missing or too old | Install the vendor driver and restart |
| Super-resolution says the model is missing | Packaged with `--no-model` | Copy `AnyTSRpp-superresolution/checkpoints/` across too |
| Results are not written anywhere | Output folder not set | Set **Output** at the top of the panel |
| A large image is slow to draw | The file has no reduced-resolution copies | Right-click the layer and build pyramids/overviews once |

Full error text is always available in **Plugins → Python Console**.

---

## 7. Moving it again later

Run `python package_plugin.py` on any machine that has the plugin folder. The
packager works from an explicit allow-list, so it produces the same clean
package every time regardless of what test output or scratch files happen to be
lying around.
