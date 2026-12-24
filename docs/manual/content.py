# -*- coding: utf-8 -*-
"""Text of the TIPS user manual.

Everything a reader sees lives here; build_manual.py only lays it out. Each tool
entry names the real plugin page (the screenshot is img/<key>.png, taken from the
running plugin by capture_screenshots.py) and lists only controls that exist on
that page. Inline markup: **bold**, `code`.
"""

VERSION = "1.3.1"
DATE = "December 2026"

# ───────────────────────────────────────────────────────────────────────────
# Front matter and the first chapters (prose)
# ───────────────────────────────────────────────────────────────────────────

INTRO = (
    "TIPS is a QGIS plugin for working with thermal satellite and aerial imagery: finding scenes, "
    "turning raw values into temperatures, cleaning and sharpening them, spotting hot or changing areas, "
    "and producing a report. It runs entirely offline. This manual explains every page of the plugin, "
    "what each setting means, and what you get back."
)

HOW_TO_READ = [
    "**Chapters 1-2** tell you what the computer needs and how to check the installation.",
    "**Chapter 3** explains the parts of the panel that every tool shares. Read it once.",
    "**Chapters 4-15** follow the plugin's own menu, in the same order. Each tool has a screenshot of the real page, "
    "a one-line purpose, a table of its settings, and what it produces.",
    "**Chapter 16** strings the tools together into three typical jobs. **Chapter 17** lists what to try when something does not work.",
]

REQUIREMENTS_INTRO = (
    "TIPS is built for **Windows 10 and 11 (64-bit)** and is tuned for **NVIDIA graphics cards**. "
    "A card is optional: every tool also runs on the processor, only more slowly where a tool can use the card."
)

# (item, requirement, note)
REQUIREMENTS = [
    ("Operating system", "Windows 10 or 11, 64-bit",
     "Developed and tested on Windows 11."),
    ("QGIS", "QGIS 3.16 LTR or newer (3.x)",
     "Tested in full on QGIS 3.16.16. QGIS 3.22 LTR is inside the supported range. TIPS installs next to your other plugins and does not touch them."),
    ("Graphics card", "NVIDIA, CUDA-capable (GeForce GTX 900 series / RTX / Quadro / T-series or newer)",
     "Tested on an RTX 500 Ada Laptop GPU with 4 GB of video memory. AMD and Intel graphics are not used; TIPS falls back to the processor."),
    ("NVIDIA driver", "Version 527.41 or newer; 531 or newer recommended",
     "Only the display driver is needed. The CUDA Toolkit does not have to be installed: the bundled environment carries its own CUDA 12.1 runtime. Check with `nvidia-smi`."),
    ("Memory (RAM)", "8 GB minimum, 16 GB or more recommended",
     "Large scenes are processed in tiles, and a tool that cannot do so stops early with a clear message instead of freezing QGIS."),
    ("Disk space", "About 6 GB for TIPS plus room for results",
     "Most of the 6 GB is the bundled GPU environment. Results can be large; use a short folder such as `C:\\TIPS_Output`."),
    ("Internet", "Not needed",
     "Nothing is downloaded while the plugin runs. Emissivity libraries are copied in once, beforehand."),
]

GPU_TABLE_INTRO = (
    "Where TIPS can use the NVIDIA card, and where it cannot, so there are no surprises. "
    "The device chosen in the panel header (GPU or CPU) applies to all of them."
)

# (tool, runs on, note)
GPU_TABLE = [
    ("Super-Resolution", "GPU (CPU fallback)", "The deep-learning model runs on the card with TF32 enabled for speed. On the processor it is much slower."),
    ("Adaptive Contrast, Noise Reduction, AOI Emissivity Correction, Load Open-Source Thermal Data",
     "GPU (CPU fallback)", "Run in the separate compute environment, window by window, so the input is only ever read."),
    ("Hot Spot Analysis, Thermal Gradient, Thermal Surface 3D",
     "CPU, tiled", "These contain CUDA routines, but they only switch on when QGIS's own Python has PyTorch. "
                   "Standard QGIS does not, so they run on the processor. Large scenes are tiled, so they still finish."),
    ("Everything else", "CPU", "Co-registration, calculator, statistics, vector tools and so on."),
]

WINDOWS_TIPS = [
    "**Keep the output folder short**, for example `C:\\TIPS_Output`. Windows stops at 260 characters in a path. "
    "TIPS shortens long names and removes characters Windows rejects, but a short folder avoids the problem altogether.",
    "**Do not put the output folder inside a cloud-sync folder** (OneDrive, Dropbox). Syncing can lock files while a tool is writing them.",
    "**Close a layer before replacing its file.** Windows will not overwrite a raster that QGIS still has open. "
    "This matters for Convert to Decimal Degrees, which replaces the original file.",
    "**Laptops with two graphics chips:** set QGIS to use the NVIDIA card in Windows Settings > System > Display > Graphics, "
    "otherwise the panel may list the card but Windows may power it down.",
]

INSTALL_STEPS = [
    "Close QGIS. You do not reinstall QGIS and you do not remove other plugins.",
    "In QGIS open **Settings > User Profiles > Open Active Profile Folder**, then the folder `python\\plugins`. "
    "Close QGIS.",
    "Copy the whole **TIPS** folder from the delivered package into that `plugins` folder. The result must be "
    "`plugins\\TIPS\\__init__.py`, not `plugins\\TIPS\\TIPS\\__init__.py`. If an older TIPS folder is there, move it out first.",
    "Check the graphics card (see below).",
    "Start QGIS, open **Plugins > Manage and Install Plugins > Installed**, and tick **TIPS**. Do not use *Install from ZIP*.",
    "Open **TIPS > Open TIPS Panel**. Click **Log** at the bottom right: it should say the accelerated paths use "
    "`...\\TIPS\\vendor\\env\\python.exe` and name your card.",
    "Set the **Output** folder at the top of the panel.",
]

CHECK_GPU = (
    "Open Command Prompt and run the check that ships with the plugin. It tests the driver, PyTorch, a real calculation "
    "on the card, and every library the plugin needs:"
)
CHECK_GPU_CMD = ('"%APPDATA%\\QGIS\\QGIS3\\profiles\\default\\python\\plugins\\TIPS\\vendor\\env\\python.exe" '
                 '"%APPDATA%\\QGIS\\QGIS3\\profiles\\default\\python\\plugins\\TIPS\\tools\\check_gpu.py"')
CHECK_GPU_RESULT = (
    "Every line should read `[ ok ]` and the last line `READY: the GPU path will be used.` If it ends with `NOT READY`, "
    "TIPS still works on the processor; the failed line says what to fix (usually the NVIDIA driver)."
)

CHECK_STARTUP = (
    "Run the start-up check. It starts your real QGIS a few times, waits for TIPS to load, closes QGIS again, and reports "
    "the result. Do this once after installing, and again after any QGIS update. Close QGIS first; the check refuses to run while QGIS is open."
)
CHECK_STARTUP_CMD = ('powershell -ExecutionPolicy Bypass -File '
                     '"%APPDATA%\\QGIS\\QGIS3\\profiles\\default\\python\\plugins\\TIPS\\tools\\check_qgis_startup.ps1"')
CHECK_STARTUP_RESULT = (
    "The last line should read `PASS: TIPS loaded in all 3 launches.` If QGIS ever shows *This plugin is disabled because it "
    "previously crashed QGIS*, run this check: it clears that flag and shows whether the crash comes back."
)

# ───────────────────────────────────────────────────────────────────────────
# Chapter 3: the panel
# ───────────────────────────────────────────────────────────────────────────

PANEL_INTRO = (
    "TIPS lives in one dockable panel, opened from **TIPS > Open TIPS Panel**. The top strip and the status bar are "
    "always visible; the middle changes between two tabs, **Inventory** and **Toolkit**."
)

# (part, what it does)
PANEL_PARTS = [
    ("Processing device", "The first drop-down shows the card (for example *GPU (NVIDIA RTX 500 Ada...)*) or *CPU*. "
                          "Switch it here; it takes effect for the next run. The small circular-arrow button next to it re-detects hardware."),
    ("Insert data", "Opens the dialog that indexes folders of scenes for the Inventory tab. Nothing is copied."),
    ("All tools (layers icon)", "A menu listing every tool by section, for jumping straight to one."),
    ("Output", "The folder where every result is written. Type a path or use **...** to browse; the arrow button opens the folder in Explorer. "
               "The setting is remembered per computer."),
    ("Inventory / Toolkit tabs", "Inventory finds scenes you indexed. Toolkit is the list of tools."),
    ("Search tools", "Type part of a tool's name to filter the Toolkit list."),
    ("Section banners", "Purple bars (Quick Tools, Visualization...). Click one to fold or unfold its tools."),
    ("Back arrow", "Inside a tool page, the arrow at the top left returns to the Toolkit list."),
    ("Status bar and Log", "Shows *Ready* or the running task with a progress bar and a **Cancel** button. **Log** opens the detailed message history."),
]

# (control, meaning) - shared by most tool pages
SHARED = [
    ("Input raster / Raster / Layer", "The layer to work on, chosen from the layers in your QGIS project. The original file is never changed "
                                      "(the one exception is Convert to Decimal Degrees, which says so)."),
    ("Save to / File / Output prefix", "Leave it showing *Automatic (output folder)* and TIPS names the result for you inside the Output folder. "
                                       "Click **...** to choose your own file name."),
    ("Advanced settings", "A button that unfolds the less-used options. The defaults are sensible; open it only when you need to tune."),
    ("Presets", "Save the current settings of a tool under a name and bring them back later. Presets can be exported to a small file "
                "and imported on another computer, so a team can share the same values. Layer choices and file paths are never stored."),
    ("Run button", "The purple button at the bottom (*Create new raster*, *Compute*, *Run*...). Long jobs run in the background; QGIS stays usable "
                   "and results are loaded into the project when they finish."),
]

NAMING = (
    "Result files are named **Process_parameters_input** so you can read the history from the name, for example "
    "`Aggregate_mean-f3_Celsius_Thermal_Scene` (an Aggregate, mean, factor 3, of the Celsius version of Thermal_Scene). "
    "Running the same tool with the same settings again never overwrites: `_1`, `_2`... are added. "
    "Names are shortened and cleaned to be safe on Windows."
)

LEGEND_NOTE = (
    "Every raster TIPS loads gets a label that QGIS shows in the Layers panel legend (for example *Band 1: Temperature (K)* "
    "or *Z-score*), so you can always tell a temperature from a z-score or a class code."
)

BIG_SCENES = (
    "Before reading a large raster, TIPS estimates how much memory the tool needs. Scenes that fit are processed in memory; "
    "larger ones are processed in tiles by the tools that support it; tools that cannot tile stop with a message that says so. "
    "Large images (over 8 million pixels per band, such as a high-resolution RGB base map) never freeze QGIS: their statistics are "
    "sampled from a spread of small windows instead of reading every pixel, are marked with a leading ~, and Raster Info & Statistics "
    "fills its table in band by band in the background. Exact figures are still used for ordinary images, and Display & Enhancement "
    "can be switched to Exact when a range must be reproducible."
)

EO_THERMAL = (
    "TIPS tells the two kinds of image apart everywhere, so an optical reference is never mistaken for a thermal scene. "
    "A raster with two or more bands is an **EO** image (RGB or multispectral); a single band holding temperatures is **Thermal**. "
    "Every layer picker shows a small chip on the right of each entry: teal **EO · 3 bands**, orange **Thermal**; a single band that is "
    "neither (a DN band, a mask, a class map) has no chip. Layers keep their place in the Layers panel (no groups are made). Thermal tools list a multiband "
    "image faded out with the reason, and EO fields fade out temperature rasters."
)

# ───────────────────────────────────────────────────────────────────────────
# Chapter 4: Inventory
# ───────────────────────────────────────────────────────────────────────────

INVENTORY_INTRO = (
    "Inventory is your catalogue of scenes. You point TIPS at folders once (**Insert data**), and it records where each scene is, "
    "where on Earth it covers, and when it was taken. Afterwards you search that catalogue by place, by date and time, by day or night, or all at once, "
    "tick the scenes you want, and load them into QGIS. **No file is copied or moved.**"
)

INSERT_STEPS = [
    "Click **Insert data** at the top of the panel.",
    "**Add folder** and choose a folder that holds your scenes (add as many as you like). **Remove** drops one from the list.",
    "Leave **Include sub-folders** ticked to search inside them too.",
    "Click **Index folders**. TIPS reads each GeoTIFF's footprint and its metadata file, and makes a small thumbnail. "
    "Scenes without a coordinate system are skipped, with a reason. Mask files (UDM) are not indexed as scenes and are never listed or loaded; "
    "the summary says how many were left out.",
]

INVENTORY_PARAMS = [
    ("Place: Latitude, Longitude", "Centre of the area you care about, in decimal degrees. The round button beside the fields fills them with the centre of the current map view."),
    ("Buffer km", "Search radius around that centre. Empty means 20 km. Scenes whose footprint touches the circle are listed, nearest first."),
    ("Date", "Tick to filter by a date range (from - to)."),
    ("Time", "Tick to filter by time of day (from - to). The drop-down next to it chooses which clock: **Local** (the scene's own local time) or **UTC**."),
    ("Day or night", "Show all, **Day only** or **Night only**, taken from each scene's acquisition metadata."),
    ("Name contains", "Keep only scenes whose name contains this text."),
    ("Clear", "Resets every filter."),
    ("Image type", "**All images**, **Thermal images** or **EO base layers (multiband)**. TIPS decides this from the file itself, not its name: "
                   "two or more bands is an EO base layer; one band holding temperatures is thermal. An EO base layer's card shows only what the file "
                   "knows (bands, pixel size, size, coordinate system, footprint), with no capture date or time, and the date, time and day/night filters never hide it."),
    ("Select all", "Ticks every scene currently listed."),
    ("Load selected", "Adds the ticked scenes to QGIS, with their original values and styling. Scenes already in the project are marked *in project*."),
    ("Remove from index", "Forgets the ticked scenes. Their files are not touched."),
]
INVENTORY_NOTE = "All the filters work together: place, date, time, day/night and name are combined."

# ───────────────────────────────────────────────────────────────────────────
# Tools
# ───────────────────────────────────────────────────────────────────────────
# key (screenshot name) -> entry. 'opts' are (setting, meaning) rows.

TOOLS = {}

def tool(key, title, what, opts, result, tip=None):
    TOOLS[key] = dict(key=key, title=title, what=what, opts=opts, result=result, tip=tip)

# ── Quick Tools ────────────────────────────────────────────────────────────
tool("profile_widget", "Draw Thermal Profile",
     "Read the temperature along a line without creating anything. Pick the raster, press the button, then drag a line across the map. "
     "A graph opens; move the mouse over the curve and the matching point lights up on the map.",
     [("Thermal raster", "The layer to read."),
      ("Draw thermal profile", "Switches the map to line-drawing. Drag from the start to the end of the line.")],
     "Nothing is saved. It is a read-only inspection tool.")

tool("reproject_widget", "Convert to Decimal Degrees",
     "Reprojects rasters to EPSG:4326 (latitude/longitude in degrees) by **overwriting each source file**. "
     "Use it when a tool or a colleague needs degrees instead of metres.",
     [("Raster layers to convert", "Tick the layers. **Select All**, **Clear** and **Active Layer** (only the layer selected in QGIS) help; the circular-arrow button reloads the list."),
      ("Resampling", "*Auto* uses bilinear for continuous data such as temperature and nearest for integer or class rasters, so class codes are never blended into invented classes. "
                     "You can also force Bilinear, Cubic, Nearest or Lanczos."),
      ("Reload converted layers", "Puts the converted layers back into the project afterwards."),
      ("Convert to Degrees", "Runs the conversion.")],
     "The original files are replaced; no new files are made. Keep a copy first if you may need the original grid.",
     "If Windows says the file is in use, remove that layer from the QGIS project and run it again. Windows will not replace an open file.")

tool("statistics_widget", "Raster Info & Statistics",
     "A table of what each raster contains: size, coordinate system, cell size and value statistics. The table appears at once and the statistics fill in band by band in the background, so even a very large multiband image does not slow QGIS; sampled figures carry a leading ~.",
     [("Scope", "**Selected layer** (the one in the box below) or **All raster layers** in the project."),
      ("Refresh", "Recalculates the table."),
      ("Copy", "Copies the table to the clipboard as tab-separated text, ready to paste into Excel."),
      ("Export CSV", "Saves the table as a CSV file.")],
     "A table on screen; optionally a CSV file.")

tool("kelvin_widget", "Temperature Conversion",
     "Converts a temperature raster between Kelvin and Celsius (C = K - 273.15).",
     [("Kelvin to Celsius / Celsius to Kelvin", "Choose the direction. The label under the layer box follows your choice."),
      ("Input raster", "The layer to convert; it must be in the unit you chose as the source."),
      ("Convert", "Runs it. The button text changes with the direction.")],
     "A new raster named like `Celsius_<input>` (or `Kelvin_<input>`).")

# ── Visualization ──────────────────────────────────────────────────────────
tool("contrast_widget", "Adaptive Contrast",
     "Brings out detail in low-contrast scenes using local histogram equalisation (CLAHE). "
     "The result stays in the original unit and inside the original value range, blended 50 % with the original, so it is still a temperature.",
     [("Input raster", "The scene to enhance."),
      ("Strength (Advanced settings)", "How hard local contrast is pushed. The default 2 suits most scenes; raise it for flat scenes, lower it if noise becomes obvious."),
      ("Save to", "Automatic or your own file name."),
      ("Create new raster", "Runs on the GPU when available. Presets are available at the top right.")],
     "A new raster of the same unit. Take measurements from the original raster, not from the enhanced one.")

tool("swipe_widget", "Swipe",
     "Compares up to three layers by sliding a curtain across the map, which is the quickest way to see what changed between two images.",
     [("Open Swipe Compare", "Opens the comparison window: pick the layers, drag the divider, and change their stacking order there.")],
     "A viewing window. Nothing is saved.")

tool("geolink_widget", "Geo-Linking",
     "Two side-by-side map panes that move together, so you can look at two images of the same place at once.",
     [("Open Dual-Pane View", "Opens the two-pane window. Panning and zooming in one pane is mirrored in the other, and the cursor position is shown in both. The strip under the panes shows the latitude/longitude on the left, and the pixel value under the cursor of the **left** and **right** pane on the right (several values, one per band, for a colour image).")],
     "A viewing window. Nothing is saved.")

tool("color_ramp_widget", "Colour Ramp",
     "Applies a thermal palette to a layer so hot and cold read at a glance. This changes only how the layer is **drawn**, never its values.",
     [("Thermal Input Layer", "The layer to colour."),
      ("Thermal Palette", "**SatVu Default** (slate, pale blue, amber, orange; the provider's own colour style, kept inside TIPS so no file is needed), VIBGYOR Rainbow, Ironbow, Inferno, Magma, White Hot or Black Hot, or **Grayscale**. "
                         "Grayscale is not a ramp: it takes any ramp off and puts the layer back to the look it had before TIPS coloured it, "
                         "including its own colours, stretch and opacity. It works after several ramps in a row (it goes back to before the first), "
                         "and the old look is kept on the layer, so it also works after you save and reopen the project. "
                         "If a ramp was applied by an older version and nothing was remembered, you get QGIS's default look for the file; "
                         "a layer that was never coloured is left as it is. Choose it and press Apply, like any other palette. "
                         "Stretch, Invert and Export are greyed out while it is chosen. Every thermal image loaded by TIPS (Inventory, Insert data, tool results) opens "
                         "in **SatVu Default** with a 2-98 % stretch, and this page shows exactly that for the selected layer; change it here whenever you like. "
                         "Inventory thumbnails use the same colours."),
      ("Contrast Stretch", "Which values map to the ends of the palette: **Auto Stretch (2-98 %)** ignores extreme pixels; **Full Range** uses min to max; "
                           "**Standard Dev (2 sigma)** uses mean +/- 2 standard deviations; **Custom Range** uses the Min and Max you type."),
      ("Raster Band / Min / Max", "The band to draw, and (for Custom Range) the limits."),
      ("Invert Palette", "Swaps cold and hot ends."),
      ("Opacity", "Layer transparency."),
      ("Apply Color Ramp to Layer", "Applies the chosen palette and stretch to the layer (or, with Grayscale, restores the layer's own look). Apply again with another choice whenever you like."),
      ("Export RGB view...", "Saves the coloured picture as an image. It holds display colours only; calculate temperatures on the original band.")],
     "The layer is restyled in place.")

tool("layer_display_widget", "Display & Enhancement",
     "Full control of how any raster is drawn: stretch, gamma, brightness, contrast, transparency. Like Colour Ramp it never alters stored values.",
     [("Layer / Band", "What to adjust and which band drives the display."),
      ("Stretch: Method", "*None* (raw), *Minimum / maximum*, *Percent clip* (ignore a small tail at each end; the usual choice), *Standard deviation*, or *Custom range*."),
      ("Clip at / Standard deviations / Range", "The numbers for the chosen method. Type the same range on several images to make them directly comparable."),
      ("Statistics from (Advanced)", "Measure over the **Whole raster** or only the **Current map view**."),
      ("Exact / Estimated", "*Estimated* samples the raster and is near-instant; *Exact* reads every pixel for a reproducible range."),
      ("Gamma", "Below 1 lifts the dark end; above 1 favours the bright end."),
      ("Saturation / Greyscale", "Colour intensity, or draw a colour layer as grey (luminosity, average or lightness)."),
      ("Brightness / Contrast", "Shift or expand the displayed range."),
      ("Invert", "Swaps the ends; on grey thermal imagery this switches white-hot and black-hot."),
      ("Opacity", "Transparency of the whole layer."),
      ("Draw NoData as transparent", "Keeps ground outside the scene see-through."),
      ("Also hide this value", "Makes one pixel value transparent. Set it to 0 to show only the detected areas of a mask."),
      ("Apply to all rasters", "Gives every loaded raster this exact range and enhancement, which makes a set of images comparable."),
      ("Reset", "Returns to the layer's defaults.")],
     "The layer is restyled in place.")

# ── Calibration & Alignment ────────────────────────────────────────────────
tool("aoi_widget", "AOI Emissivity Correction",
     "Corrects the temperature of one area (a roof, a pond, an asphalt yard) for its real surface emissivity. "
     "It works on **brightness temperature only**: it does not model the atmosphere or reflected sunlight. Outside the area the result is NoData.",
     [("Input raster / Input unit", "The temperature raster and whether it is in Kelvin or Celsius."),
      ("Effective wavelength (um)", "The sensor's wavelength, because emissivity depends on it. Landsat band 10 is 10.9; mid-wave sensors are about 3.5-4. The library uses it to pick the matching spectral window."),
      ("Draw polygon / Use selection", "Mark the area: draw a polygon (right-click to finish) or use polygons you have selected in the active layer."),
      ("Show AOI on map / Clear area", "Display or remove the outline."),
      ("Material", "Custom, Asphalt, Concrete, Vegetation or Water. Choosing one fills in its emissivity."),
      ("Emissivity", "A number from 0.001 to 1 (default 0.98). Lower values mean a shinier surface."),
      ("Library...", "Opens the offline emissivity library to look up a value for your wavelength."),
      ("Save as preset / Delete preset", "Keep your own material and its emissivity for later."),
      ("Output", "Celsius or Kelvin."),
      ("Create new raster", "Runs the correction.")],
     "A new raster inside the area only, named like `Emissivity_<input>_e0.92-w10.9`.")

tool("noise_widget", "Noise Reduction",
     "Smooths random noise while keeping real edges and hot spots.",
     [("Input raster", "The scene to clean."),
      ("Method", "**Guided filter** (default) smooths noise but keeps edges. **Median 3 x 3** removes isolated spikes such as dead or hot pixels."),
      ("Noise sigma (Advanced settings)", "How noisy the image is, in the raster's own unit (default 0.5). Detail whose local variation is below about three times this value is treated as noise."),
      ("Create new raster", "Runs on the GPU when available.")],
     "A new, cleaner raster. Measure on the original raster, not the filtered one.",
     "On a real Landsat scene with added noise, the guided filter gave lower error and better edge fidelity than a 3 x 3 median at 1 K noise.")

tool("coreg_widget", "Co-registration",
     "Aligns a thermal image to an optical (EO) reference of the same place so features line up exactly.",
     [("EO Reference (Base Layer)", "The sharp optical image that stays fixed."),
      ("Thermal Target (To Correct)", "The thermal image that will be moved to match."),
      ("Resampling (Advanced settings)", "**Nearest Neighbour** keeps raw values untouched (best for measurements); Bilinear and Cubic give smoother pictures but blend values."),
      ("Model", "**Similarity / Affine** (recommended) corrects shift, rotation and scale together without shear. **Quadratic Warping** also bends the image for stubborn distortion."),
      ("Run Co-registration", "Finds matching features, computes the correction and applies it."),
      ("Results table", "After a run: **Status**, the **RMSE before and after** correction in pixels (lower is better), the **Improvement** in percent, and the number of **tie points** used. A large RMSE after correction means the match is unreliable."),
      ("Load Corrected Image in QGIS", "Adds the aligned result to the project.")],
     "A corrected thermal raster aligned to the reference.")

tool("sr_widget", "Super-Resolution",
     "Makes a thermal image sharper with the bundled deep-learning model (AnyTSR++), producing more pixels with finer detail.",
     [("Thermal Raster Layer", "The scene to enlarge."),
      ("Scale Multiplier", "**4.0x (High Clarity)**, **2.0x (Fast Preview)**, or **Custom Scale** (then set Height and Width factors between 1 and 16)."),
      ("Run Super-Resolution", "Starts the model. It uses the NVIDIA card when the header shows GPU.")],
     "A new raster with the chosen number of times more pixels. Its value range matches the original: the hottest and coldest pixels are kept (the hottest were being pulled down), and the layer opens in the same palette stretched over the full range so extreme values are not clipped.",
     "Treat the result as an enhanced picture for interpretation; for temperature measurements use the original resolution.")

tool("fusion_widget", "EO-Thermal Fusion",
     "Overlays a thermal image on an optical image into one picture that shows both temperature and structure.",
     [("Optical (EO) Base Layer", "The sharp optical image."),
      ("Thermal (TIR) Layer", "The thermal image to blend in."),
      ("Fusion Mode", "**Thermal Heatmap** shows temperature as colour over the optical image; **Natural Structural** keeps natural colours and borrows only structure."),
      ("Colormap", "VIBGYOR Rainbow, Ironbow, Inferno or Magma."),
      ("Thermal Weight", "How strongly the thermal layer shows (default 60 %)."),
      ("Run Fusion", "Creates the fused picture.")],
     "A picture at the optical layer's native resolution; the thermal band is enlarged and edge-sharpened against it first.")

# ── Raster Processing ──────────────────────────────────────────────────────
tool("calculator_widget", "Raster Calculator",
     "Cell-by-cell maths between rasters, for example temperature difference, thresholds or z-scores. "
     "You can type an expression or build one from clicks.",
     [("Rasters", "The layers you can use, lettered **A**, **B**, **C**... Use **Add raster** for more."),
      ("Expression", "The formula, using the letters, numbers and the buttons below it (+ - * / ** ( ) > >= < <= == != and or not). "
                     "The *Presets* list offers ready-made ones (change A-B, hot pixels above a threshold, z-score...). *Functions* lists the maths functions."),
      ("Condition builder", "Builds a yes/no test without typing: combine conditions with **and** / **or**, compare a raster to a number or another raster, press **Add condition**."),
      ("Where true / Otherwise", "What a cell becomes when the test is true or false: a fixed **Value**, the **Original values** of A or B, or **NoData**."),
      ("Write expression", "Turns the builder choices into a formula."),
      ("Grid of", "Which input defines the extent, cell size and coordinate system of the result."),
      ("Resampling (Advanced)", "How inputs on a different grid are matched (Bilinear, Nearest, Cubic)."),
      ("Palette from", "Which input's colours to reuse for the result, or Automatic or None."),
      ("File / Calculate", "Output name and run.")],
     "A new raster holding the calculated values.")

tool("aggregate_widget", "Aggregate",
     "Combines blocks of neighbouring cells into one value, which smooths a scene or makes it coarser.",
     [("Raster", "The layer to aggregate."),
      ("Cell factor", "Block size: 3 means each 3 x 3 group becomes one value (2-512)."),
      ("Statistic", "Mean, Median, Minimum, Maximum, Sum, Range, Standard deviation, Variety, Majority, Minority, Count of valid cells, or Centre cell (keeps an original value)."),
      ("Output grid (Advanced)", "**Keep image size** fills each block with its value so the image looks the same size; **Coarse cells** makes the pixels bigger."),
      ("Edges", "**Expand** includes partial blocks at the border; **Truncate** uses complete blocks only."),
      ("Ignore NoData within blocks", "Calculate from the valid cells in each block instead of giving up on the block."),
      ("File / Aggregate", "Output name and run. A line below shows the resulting cell size.")],
     "A new raster, named like `Aggregate_mean-f3_<input>`.")

tool("extract_mask_widget", "Extract by Mask",
     "Cuts a raster to an area you define and blanks everything outside it.",
     [("Raster", "The layer to cut."),
      ("Mask from", "**Draw** on the map (Polygon or Rectangle, Clear to start over), **File** (GeoPackage, Shapefile, GeoJSON, KML, KMZ, DXF...), or a **Layer** in the project. The **AOI** button uses the area set in Vector Import & Export."),
      ("Crop extent to mask", "Shrinks the output to the mask's bounding box."),
      ("Include cells touched by the boundary", "Keeps pixels the outline only partly covers."),
      ("Show mask on map / Clear area", "Display or remove the drawn outline."),
      ("File / Extract", "Output name and run.")],
     "A new raster containing values only inside the mask.")

tool("raster_to_point_widget", "Raster to Point",
     "Turns raster cells into points that carry the cell value, ready for tables, charts or GIS analysis.",
     [("Raster", "The layer to convert."),
      ("Value range", "Tick **Min** and/or **Max** and type limits to keep only cells in that range (for example only the hot ones)."),
      ("Every Nth cell (Advanced)", "Keeps one cell in N in each direction, to thin out dense data."),
      ("Add WGS 84 latitude / longitude fields", "Adds degree coordinates to each point."),
      ("Add to map", "Loads the points after creating them."),
      ("File and format", "GeoPackage, Shapefile or CSV."),
      ("Convert", "Runs it. At most 65,536 points are created; NoData cells are skipped.")],
     "A point file with one point per kept cell.")

tool("extract_values_widget", "Extract Values to Points",
     "Reads the values of one or more rasters at points you place, which suits following a monitoring site over many dates.",
     [("Points / Draw points", "Click on the map to place the sampling points."),
      ("Rasters", "Tick the rasters to sample (**Refresh**, **All**, **None**). Several dates of the same place work well."),
      ("Sampling", "**Nearest cell** gives the exact stored value; **Bilinear** interpolates between cells."),
      ("Symbology", "**Unique colour per point** (used on the map and in the chart) or **Colour by first value**."),
      ("File and format", "GeoPackage, Shapefile, GeoJSON, KML or CSV."),
      ("Extract values", "Runs it.")],
     "A point file with one column per raster, and a chart of the values. Works with any number of points: a million points are read, sampled and saved in about a minute while QGIS stays responsive; the chart shows the first sites and the table the first 500 rows, and a layer with more than 300 points is coloured by value instead of one colour each.")

# ── Classification ─────────────────────────────────────────────────────────
tool("classification_widget", "Classify",
     "Groups a continuous raster (such as temperature) into a small number of classes and colours them.",
     [("Layer", "The raster to classify."),
      ("Method", "**Natural Breaks (Jenks)**, **Equal Interval**, **Quantile (equal count)**, **Standard Deviation**, **Geometric Interval**, or **Manual Breaks**."),
      ("Classes", "How many classes (2-24)."),
      ("Colours", "Thermal, Turbo, Viridis, Magma, Red-Blue or Grayscale."),
      ("Breaks", "For Manual Breaks, type the class limits separated by commas, or drag the handles on the histogram."),
      ("Analyse", "Calculates the distribution and previews the breaks."),
      ("Create Classified Raster", "Makes the result.")],
     "A new class-coded raster.")

tool("reclassify_widget", "Reclassify",
     "Rewrites raster values using a table you control: merge classes, set some to NoData, or group values into ranges.",
     [("Raster", "The layer to reclassify."),
      ("Old values", "**Unique values** (one row per distinct value) or **Ranges** (rows built by a classification method and a number of classes; press **Classify**)."),
      ("Table buttons", "**Assign** a new value to the selected rows, set them to **NoData**, **Reset**, **Add** or **Delete** rows, **Load CSV** / **Save CSV** to reuse a table."),
      ("Values not in the table become NoData", "Anything you did not list is removed."),
      ("Colours", "Palette for the result."),
      ("File / Reclassify", "Output name and run.")],
     "A new reclassified raster.",
     "A raster with more than 512 distinct values must be reclassified by ranges.")

tool("histogram_widget", "Pixel Frequency",
     "Counts how many pixels fall into each value interval over every valid pixel, and draws the distribution.",
     [("Layer / Band", "What to count."),
      ("Intervals", "Number of bins: 32 to 1024."),
      ("Compute", "Draws the histogram."),
      ("Table & Full View", "Opens a larger chart and the counts as a table.")],
     "A chart and a table. Nothing is saved unless you export from the full view.")

# ── Detection ──────────────────────────────────────────────────────────────
MASK_EDIT = ("Edit mask tools",
             "After a run you can fix the mask by hand: **Add area** and **Erase area** (draw a polygon), **Delete polygon** (click one), "
             "**Brush** and **Erase brush** (paint pixels; the mouse wheel changes the size; **Brush width** sets it in pixels), "
             "**Undo**, **Save and Sync** (store edits and rebuild the mask raster) or **Discard**.")

tool("anomaly_widget", "Thermal Anomaly Detection",
     "Finds pixels that are unusually hot compared with their surroundings.",
     [("Thermal raster", "The scene to search."),
      ("Sensitivity", "**Balanced (2.5 sigma)**, **High confidence (3.0 sigma)** for fewer, surer detections, or **Sensitive (2.0 sigma)** for more. A pixel is flagged when it exceeds its local mean by that many standard deviations."),
      ("Detect Anomalies", "Runs the search."),
      MASK_EDIT],
     "A mask raster plus a matching mask vector (shapefile) of the detected areas.")

tool("activity_mask_widget", "Activity Mask",
     "Outlines active, warmer-than-background regions such as hot machinery or a plume source, with tunable strictness.",
     [("Thermal raster", "The scene to search."),
      ("Search area", "**Draw box** to search only inside a box, **Whole scene** to clear it; tick **Show the box on the map** to keep it visible."),
      ("Std dev multiplier (k)", "How many standard deviations above the local background a pixel must be (default 2.8). Lower finds more but risks false alarms."),
      ("Local window (Advanced)", "Size of the neighbourhood that counts as background: 31 px (small sources), 51 px (standard), 71 px (large structures), 101 px (extended facilities). It should be clearly larger than what you look for."),
      ("Minimum rise", "A region must also be at least this much warmer than its background, in the raster's unit (default 3). This suppresses false alarms over flat, uniform areas."),
      ("Minimum region", "Discards regions smaller than this many pixels (default 4)."),
      ("Thermal profile along a line", "Drag a line to see its temperature curve and judge the right multiplier."),
      ("Extract activity mask", "Runs it."),
      MASK_EDIT],
     "A mask raster and a matching mask vector.")

# ── Advanced Analysis ──────────────────────────────────────────────────────
tool("hotspot_widget", "Hot Spot Analysis (Gi*)",
     "A statistical test of where hot and cold clusters are more concentrated than chance would explain.",
     [("Thermal raster", "The scene to analyse."),
      ("Neighbourhood", "Radius in pixels (default 5). Choose roughly the size of the structures of interest."),
      ("Remove regional background", "Subtracts the broad trend first (window in pixels, default 40) so local clusters stand out."),
      ("Empirical null", "Corrects the test for neighbouring pixels being alike (spatial autocorrelation)."),
      ("False discovery rate correction", "Limits false positives when thousands of pixels are tested at once."),
      ("Output prefix / Run hot spot analysis", "Output name and run.")],
     "Several rasters: a z-score, a p-value and a hot/cold class map, named like `Hotspot-z_r5_<input>`.")

tool("gradient_widget", "Thermal Gradient",
     "Shows where temperature changes quickly, such as the edge of a hot structure.",
     [("Thermal raster", "The scene to analyse."),
      ("Contrast radius (Advanced)", "Size, in pixels (default 7), of the surroundings used for local thermal contrast."),
      ("Output prefix / Compute gradient", "Output name and run.")],
     "Rasters for gradient magnitude (change per metre), gradient direction (degrees) and local contrast.")

tool("zonal_widget", "Zonal Statistics",
     "Summarises raster values inside each area: mean, extremes and so on, per zone and per raster.",
     [("Zones from layer", "Choose a polygon layer and press **Load from layer**, or press **Draw zone** and draw areas by hand."),
      ("Show zones / Clear area / Clear zones", "Display or remove the zone outlines or the zone list."),
      ("Rasters", "Tick which rasters to summarise (**Refresh**, **All**, **None**)."),
      ("Include boundary-touched cells", "Count pixels that the outline only partly covers."),
      ("File / Compute zonal statistics", "Output name and run.")],
     "A table of statistics per zone and raster.")

# ── Reporting ──────────────────────────────────────────────────────────────
tool("reporting_widget", "Export Map Report",
     "Builds a formal A4 portrait PDF from what you see on the map: an optional cover page, then one page per captured view. "
     "A live preview at the top shows exactly what will be exported; the three tabs below it hold the settings.",
     [("Preview (top)", "The page as it will print. Use the arrows to flip through the pages, and **Expand** to open the report editor."),
      ("Expand: the report editor", "Every page, the cover included, can be edited directly. **Select / move**: click any text, the map, the scale bar, "
       "the colour scale or the logo to select it, then drag it (arrow keys nudge; Shift for bigger steps). Double-click a title, subtitle, observations, "
       "summary or cover details to retype them. Delete hides a built-in item (**Show hidden** brings it back). "
       "The format bar changes the selected item: font, size in points, **B**old, *I*talic, <u>U</u>nderline, left/centre/right, text colour, and **Size %** for the map, "
       "scale bar, logo and colour scale. **Text box, Point, Line, Polygon, Rectangle, Ellipse** draw on top of the page: drag for a text box, rectangle, ellipse or "
       "straight line; click corners for a polygon or multi-point line (double-click, Enter or right-click finishes; Backspace removes the last corner; hold Shift for straight "
       "angles). Selected shapes show handles: drag a corner to resize, a vertex to reshape. Line, fill, fill opacity, width, arrow and point size are in the bar too. "
       "**Undo** and **Redo** (Ctrl+Z, Ctrl+Y) cover every change, including moved items and retyped text; **Duplicate** (Ctrl+D) copies a shape. "
       "Edits stay with their page, survive **Update map**, and are printed exactly as shown."),
      ("Cover tab: Include a cover page", "Tick it, then fill in the report title, site or area, prepared by, and the **executive summary**."),
      ("Pages tab: Add view", "Captures the current map view as a new page. Frame the map first, then press it."),
      ("Pages tab: Update map / Remove", "Re-capture the selected page from the current view (do this after moving a drawing), or delete the page."),
      ("Pages tab: figure title, subtitle, observations", "The caption and notes printed under each map."),
      ("Export tab: Choose logo / Clear logo", "Place your organisation's logo on the report."),
      ("Export tab: Coordinates, north arrow and scale bar", "Draws latitude/longitude labels on the map edges, a north arrow and a scale bar."),
      ("Export tab: Colour scale", "Adds a colour bar for the displayed raster."),
      ("Export PDF (Export tab, or in the editor)", "Asks where to save (the Reporting output folder is suggested), writes the PDF, then tells you where it went with **Open PDF** and **Show folder** buttons. If something is wrong it says what.")],
     "A PDF; the suggested name is `map_report.pdf` in the Reporting folder, and a second export is suggested as `map_report_1.pdf`. Choosing an existing name asks before replacing it.")

# ── Vector & Masks ─────────────────────────────────────────────────────────
tool("vectorize_widget", "Vectorize Raster",
     "Turns a raster, usually a mask or classified raster, into polygons you can measure and edit.",
     [("Raster", "The layer to vectorize."),
      ("Group pixels by", "**Distinct values** (classified raster), **Above a threshold** (detections, hot areas) or **Value ranges**."),
      ("Threshold", "The limit for the threshold mode."),
      ("Minimum region", "Drops patches smaller than this many pixels (default 4)."),
      ("Simplify", "Smooths the outlines in map units. 0 keeps exact pixel edges, which is what you want if you will measure area or shape."),
      ("One feature per connected region", "On: every separate patch is its own polygon. Off: all patches of a class become one multi-part feature."),
      ("Summarise values from", "Optional. A raster on the same grid, normally the thermal image the mask came from, whose values are summarised inside each polygon."),
      ("Output and format", "GeoPackage, Shapefile, GeoJSON, KML or CSV."),
      ("Vectorize", "Runs it.")],
     "A vector layer of polygons with their statistics.")

tool("vector_manager_widget", "Vector Import & Export",
     "Brings vector files into the project and saves layers out. It is also where you nominate an **area of interest** that other tools can reuse.",
     [("Import: Source / Browse", "Pick a vector file (GeoPackage, Shapefile, KML/KMZ, GeoJSON, DXF...)."),
      ("Layers", "Files such as GeoPackage or KML can hold several layers; choose the one you want."),
      ("Reproject to", "Leave empty to keep the file's coordinate system, or choose one to reproject on import. The original file is never changed."),
      ("Add to map", "Loads the chosen layer."),
      ("Use as area of interest", "Remembers the layer as the AOI, which Extract by Mask offers through its **AOI** button."),
      ("Export: Layer / Output / format / Export layer", "Saves a project vector layer as GeoPackage, Shapefile, GeoJSON, KML or CSV.")],
     "A layer in the project, or a file in the Output folder.")

# ── Drawing & Sampling ─────────────────────────────────────────────────────
tool("draw_widget", "Draw Features",
     "Draws points, lines, polygons, rectangles, **arrows** and **text labels** on the map, each with its own colour, and exports them. "
     "These annotations also appear in map reports.",
     [("CRS of", "New drawing layers take this raster's coordinate system (the project's when empty)."),
      ("Draw: Point, Line, Polygon, Rectangle, Arrow, Text", "Pick a tool and click on the map. Left-click adds vertices and right-click (or double-click) finishes. "
                                                              "For an **Arrow**, the head is at the last point. For **Text**, click where the label goes and type it."),
      ("Select / move", "Click a drawing and drag to move it; **Delete** removes it. The *Selected drawing* box then lets you edit its label text, colour and width."),
      ("Colours", "One colour button per type for new drawings (also recolours those still using it). A drawing you coloured individually keeps its own colour."),
      ("Size / width", "Point size, line and arrow width, polygon outline width, in millimetres on the map."),
      ("Text size, Bold, Box", "Font size, bold, and a dark box behind the text instead of an outline."),
      ("Stop / Undo / Clear all", "Stop drawing, undo the last drawing, or remove everything."),
      ("Export", "Saves the drawings as GeoPackage, Shapefile, GeoJSON or KML.")],
     "Temporary map layers *TIPS Points, Lines, Polygons, Arrows, Text*, each feature with name, remark, colour and length or area.",
     "Backspace removes the last vertex while drawing; Esc cancels the current drawing.")

tool("pixel_picker_widget", "Pick Pixel Values",
     "Click on a raster to record its exact value and position. Picks are saved automatically and come back when the raster is loaded again.",
     [("Raster", "The layer to read."),
      ("Pick on map", "Turn on, then click. Each pick stores map and WGS 84 coordinates, the cell value and an editable remark."),
      ("Delete / Clear", "Remove the selected picks, or all of them."),
      ("CSV", "Saves the table as a CSV file."),
      ("As layer", "Turns the picks into a point layer.")],
     "A table of picks; optionally a CSV or a point layer.")

# ── Other Utilities ────────────────────────────────────────────────────────
tool("timeseries_widget", "Time Series Viewer",
     "Plays a folder of scenes of one place as a timelapse and charts values over time.",
     [("Scenes folder", "A folder of scenes; sub-folders are searched too."),
      ("Base layer / Co-register all scenes first", "Tick to align every scene to the base layer before playing, which removes frame-to-frame jitter."),
      ("Open Timelapse Player", "Opens the player window to step through or play the scenes and export the timelapse.")],
     "A playback window; the timelapse can be exported from it.")

tool("trend_widget", "Temporal Trend",
     "Fits a trend through a stack of dated rasters to show which areas are warming or cooling, and how fast.",
     [("Rasters", "Tick the dated rasters to use (**Refresh list** reloads them)."),
      ("Rate unit", "Degrees per year or degrees per day."),
      ("Significance (Advanced)", "p-value limit for calling a trend real (default 0.05)."),
      ("Output prefix / Compute trend", "Output name and run.")],
     "A trend (slope) raster and a significance raster.")

tool("change_widget", "Change Detection",
     "Compares two dates and outlines where the temperature changed significantly.",
     [("Before / After", "The earlier and later rasters."),
      ("Threshold", "How large a difference counts as real, in standard deviations (default 3)."),
      ("Minimum area (Advanced)", "Ignores changed patches smaller than this many pixels (default 6)."),
      ("Output prefix / Detect change", "Output name and run.")],
     "A change raster and outlines of the changed areas.")

tool("diurnal_widget", "Diurnal Contrast",
     "Shows how much hotter an area is by day than by night.",
     [("Rasters", "Tick the day and night scenes together (**Refresh**, **All**, **None**). TIPS sorts them into Day and Night from each scene's own acquisition metadata."),
      ("Output prefix / Compute diurnal contrast", "Output name and run.")],
     "A raster of day mean minus night mean.")

tool("surface_widget", "Thermal Surface 3D",
     "Draws the temperature field as a 3D surface, with an optional optical image draped over it.",
     [("Thermal raster", "The scene to show."),
      ("Smoothing (Advanced)", "Smooths the surface in pixels (default 1.5)."),
      ("Clip range", "Ignores this percentage at both ends of the temperature range (default 1 %)."),
      ("Vertical scale", "**Auto**, or a fixed metres-per-degree."),
      ("Stretch", "Linear, Histogram equalize, Square root or Logarithmic."),
      ("EO opacity / Drape EO", "Choose an optical layer to drape and how visible it is."),
      ("Preview detail", "Grid size of the 3D view, from Fast (300 cells) to Maximum (850 cells). Larger resolves finer relief but takes more time and memory."),
      ("Colours", "Palette (Ironbow, Thermal, Turbo, Rainbow, Hot, Magma, Viridis, Grayscale)."),
      ("Open 3D view", "Opens the interactive 3D window."),
      ("Export surface products", "Saves the rendered products to the Output folder.")],
     "An interactive 3D view and exported images.")

tool("open_widget", "Load Open-Source Thermal Data",
     "Turns the raw numbers of public thermal products into real temperatures, with the correct scale factors and valid-value limits for each product.",
     [("Input raster", "The downloaded raster. TIPS checks whether it is raw integer data or already decoded and suggests the matching product."),
      ("Product", "**Landsat C2 L2 (ST_B10 / B6)**: temperature = 0.00341802 x value + 149 K. **MODIS MOD11A1** day or night: 0.02 K per value. **ECOSTRESS L2 V1**: 0.02 K per value. "
                  "**Decoded LST - Kelvin**: already in Kelvin (decoded ASTER, ECOSTRESS or VIIRS). **Other LST**: type the factors yourself."),
      ("Quality (optional)", "A quality layer (Landsat QA_PIXEL, MODIS QC) used to remove cloud, shadow, snow and fill pixels."),
      ("K per DN / Offset in K / First and Last valid DN", "For *Other LST*: scale factor, offset, and the range of values that are valid."),
      ("Output", "Celsius or Kelvin."),
      ("Save to / Create new raster", "Output name and run.")],
     "A new temperature raster in Kelvin or Celsius. Without quality data, screen clouds first.")

# ───────────────────────────────────────────────────────────────────────────
# Chapters of tools: order follows the plugin menu
# ───────────────────────────────────────────────────────────────────────────
CHAPTERS = [
    ("Quick Tools", "Small tools you will use all the time.",
     ["profile_widget", "reproject_widget", "statistics_widget", "kelvin_widget"]),
    ("Visualization", "Change how images look and compare them. These never change stored values (except where a tool says it creates a new raster).",
     ["contrast_widget", "swipe_widget", "geolink_widget", "color_ramp_widget", "layer_display_widget"]),
    ("Calibration & Alignment", "Correct, clean, align and sharpen thermal images.",
     ["aoi_widget", "noise_widget", "coreg_widget", "sr_widget", "fusion_widget"]),
    ("Raster Processing", "General raster operations.",
     ["calculator_widget", "aggregate_widget", "extract_mask_widget", "raster_to_point_widget", "extract_values_widget"]),
    ("Classification", "Group values into classes and see their distribution.",
     ["classification_widget", "reclassify_widget", "histogram_widget"]),
    ("Detection", "Find hot or active areas.",
     ["anomaly_widget", "activity_mask_widget"]),
    ("Advanced Analysis", "Statistics for spatial patterns.",
     ["hotspot_widget", "gradient_widget", "zonal_widget"]),
    ("Reporting", "Produce a PDF report.",
     ["reporting_widget"]),
    ("Vector & Masks", "Move between rasters and vectors.",
     ["vectorize_widget", "vector_manager_widget"]),
    ("Drawing & Sampling", "Annotate the map and read values.",
     ["draw_widget", "pixel_picker_widget"]),
    ("Other Utilities", "Time, burst and 3D tools, and the loader for public thermal data.",
     ["timeseries_widget", "trend_widget", "change_widget", "diurnal_widget", "surface_widget", "open_widget"]),
]

# ───────────────────────────────────────────────────────────────────────────
# Recipes and troubleshooting
# ───────────────────────────────────────────────────────────────────────────

# (title, goal, steps)
RECIPES = [
    ("Find a hot spot at a site and report it",
     "From a folder of scenes to a PDF.",
     ["**Insert data**: index your scenes folder.",
      "**Inventory**: enter the site's latitude and longitude, a buffer, and *Night only* if you want the quiet hours. **Load selected**.",
      "**Temperature Conversion** (Kelvin to Celsius) if the scene is in Kelvin.",
      "**Noise Reduction** (guided filter) to clean the image.",
      "**Activity Mask** or **Thermal Anomaly Detection** to outline the hot area. Fix it with the edit-mask tools if needed.",
      "**Vectorize Raster** to get polygons with statistics.",
      "**Draw Features**: add an arrow and a label to the key spot.",
      "**Export Map Report**: Add view, fill the cover page, Export PDF."]),
    ("Get a sharper, aligned thermal picture",
     "Clean, align and enlarge a single scene.",
     ["**Noise Reduction** on the thermal scene.",
      "**Co-registration** against an optical image of the same place; load the corrected image.",
      "**Super-Resolution** (4x for the best clarity, 2x for a quick preview).",
      "**EO-Thermal Fusion** to see temperature over the optical image.",
      "**Display & Enhancement** or **Colour Ramp** to choose how it looks."]),
    ("See what changed over time",
     "Several dates of the same place.",
     ["Load the dated scenes (Inventory is the quickest way).",
      "**Display & Enhancement**: type the same range and use **Apply to all rasters**, so the dates are comparable.",
      "**Swipe** two dates to look at the difference.",
      "**Change Detection** for two dates, or **Temporal Trend** for a longer series.",
      "**Time Series Viewer** to play them as a movie."]),
]

# (problem, what to do)
TROUBLE = [
    ("TIPS is not in the plugin list", "The folder is in the wrong place or nested. It must be `plugins\\TIPS\\__init__.py`. Restart QGIS."),
    ("QGIS says *This plugin is disabled because it previously crashed QGIS*", "QGIS switches a plugin off after a crash. Run `tools\\check_qgis_startup.ps1` (chapter 2): it clears the flag and shows whether TIPS now loads. If it fails, send the QGIS version and the output."),
    ("The TIPS box is ticked but there is no TIPS menu", "Open Plugins > Python Console to see the error message."),
    ("The header says CPU, not GPU", "Run `tools\\check_gpu.py` (see chapter 2). Update the NVIDIA driver if it reports one; on a laptop with two graphics chips, assign QGIS to the NVIDIA card in Windows graphics settings. Then press the hardware refresh button in the header."),
    ("`check_gpu.py` says the environment is missing", "The `vendor\\env` folder was not copied completely. Copy the TIPS folder again."),
    ("A tool says it needs more memory", "The scene is too large for that tool to tile. Crop it with **Extract by Mask** or aggregate it first."),
    ("Convert to Decimal Degrees says it could not replace the file", "Windows has the file open. Remove the layer from the QGIS project and run it again."),
    ("Super-Resolution is very slow", "It is probably running on the processor. Check the device in the header and the GPU check above."),
    ("Nothing is written anywhere", "The Output folder is not set or not writable. Set it at the top of the panel."),
    ("A result is missing in the Layers panel", "Some helper layers (like Draw Features) are hidden from the list on purpose. Results of tools are always loaded."),
    ("A very long name or path fails", "Use a short Output folder such as `C:\\TIPS_Output`."),
]

GLOSSARY = [
    ("AOI", "Area of interest: a polygon marking where to work."),
    ("Brightness temperature", "The temperature a perfect emitter would need to give the measured radiation. Real surfaces are a little cooler, which is what emissivity corrects."),
    ("CLAHE", "Contrast-limited adaptive histogram equalisation: local contrast enhancement."),
    ("CUDA", "NVIDIA's technology for running calculations on the graphics card."),
    ("DN", "Digital number: the raw integer stored in a raster before it is converted to a temperature."),
    ("Emissivity", "How well a surface radiates heat compared with a perfect emitter (0 to 1)."),
    ("EO", "Earth observation; here, an ordinary optical image."),
    ("Gi*", "Getis-Ord statistic: tests whether a hot or cold cluster is stronger than chance."),
    ("LST", "Land surface temperature."),
    ("NoData", "A cell with no valid value, shown transparent."),
    ("Sigma", "A standard deviation: the usual spread of values around the average."),
    ("TIR", "Thermal infrared."),
    ("z-score", "How many standard deviations a value is from the average."),
]
