================================================================================
 THERMAL IMAGE PROCESSING SUITE (TIPS) - OFFLINE INSTALL
================================================================================

This folder is the complete package: the plugin, the super-resolution model,
and the GPU compute environment (vendor\env). Nothing is downloaded.

Works with: QGIS 3.16 LTR and QGIS 3.22 LTR (Windows 64-bit)
Compute   : vendor\env = its own Python 3.10 with PyTorch 2.5.1 + CUDA 12.1,
            OpenCV, rasterio/GDAL, SimpleITK. TIPS starts it as a separate
            program, so it never touches QGIS's own Python or other plugins.
            No Anaconda needed.
GPU       : NVIDIA, driver 531 or newer (built on RTX 500 Ada, driver 596.72)
Size      : about 6 GB


--------------------------------------------------------------------------------
 STEP 1 - FIND THE PLUGINS FOLDER OF THE EXISTING QGIS
--------------------------------------------------------------------------------

Close QGIS. You do NOT reinstall QGIS and you do NOT remove other plugins.

In QGIS: Settings -> User Profiles -> Open Active Profile Folder.
Inside it open  python\plugins  - the other plugins are already there.
(Usually: %APPDATA%\QGIS\QGIS3\profiles\default\python\plugins )


--------------------------------------------------------------------------------
 STEP 2 - COPY THIS FOLDER IN NEXT TO THE OTHER PLUGINS
--------------------------------------------------------------------------------

Close QGIS, then copy this whole "TIPS" folder into that plugins folder:

  plugins\
    (other plugins stay untouched)
    TIPS\
      __init__.py   tips_plugin.py   metadata.txt
      core\  gui\  coregistration\  assets\  docs\  tools\  data\
      AnyTSRpp-superresolution\
      vendor\env\python.exe          <- the GPU environment

The folder MUST be named "TIPS". If you get plugins\TIPS\TIPS\..., move the
inner folder up one level. If an older TIPS folder is already there, delete
or rename it (outside the plugins folder) first.


--------------------------------------------------------------------------------
 STEP 3 - CHECK THE GPU ENVIRONMENT  (Command Prompt)
--------------------------------------------------------------------------------

  nvidia-smi

must list the card. Then (one line):

  "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\TIPS\vendor\env\python.exe" -c "import torch;print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"

Expected:   2.5.1+cu121 True NVIDIA RTX 500 Ada Generation Laptop GPU
(adjust the path if the profile folder in Step 1 was different)


--------------------------------------------------------------------------------
 STEP 4 - ENABLE THE PLUGIN
--------------------------------------------------------------------------------

  1. Start QGIS.
  2. Plugins -> Manage and Install Plugins... -> "Installed" -> tick TIPS.
  3. A "TIPS" menu appears; TIPS -> Open TIPS Panel.
  4. Click "Log" at the bottom of the panel. It should say the accelerated
     paths use ...\TIPS\vendor\env\python.exe (environment bundled with the
     plugin) and report the GPU.
  5. At the top of the panel set "Output" to a folder on this machine.

Do NOT use "Install from ZIP".


--------------------------------------------------------------------------------
 IF SOMETHING GOES WRONG
--------------------------------------------------------------------------------

TIPS not in the plugin list     Wrong folder or nested TIPS\TIPS. See Step 2.
Ticked but no TIPS menu         Plugins -> Python Console shows the error.
CUDA False in Step 3            Driver missing/too old: update the NVIDIA driver.
Step 3 says python.exe missing  vendor\env was not copied completely - copy again.
Nothing is written anywhere     Output folder not set (Step 4.5).

Full documentation: docs\INSTALL.md, docs\TIPS_USER_GUIDE.md
================================================================================
