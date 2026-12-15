# Thermal Image Processing Suite — User Guide

A QGIS panel for analysing single-band thermal images: calibration, alignment,
enhancement, classification, detection, statistics, 3D relief and vector output.

This guide lists **every section and every option**, and for each one states:

- **Input** — what you give it
- **Processing** — what it does to that input
- **Output** — what you get back
- **Use case** — when you would reach for it

Read the bold lines for a working answer; read the indented notes for the
reasoning and the numerical detail.

---

## 1. Orientation

### 1.1 What the software assumes

- Your data are **single-band thermal images** — one value per pixel, that
  value being a temperature or a radiometric quantity.
- You may have **one image or several hundred** of the same or different areas.
- Your machine may be modest. Every operation is budgeted against the memory
  and cores actually present, and falls back to CPU when no graphics
  accelerator is usable.
- You are offline. Nothing contacts a network.

### 1.2 Opening the panel

- The **TIPS** menu sits on the QGIS menu bar, immediately before **Help**.
- **TIPS → Open TIPS Panel** shows the panel; it docks on the right.
- A toolbar button does the same thing.

### 1.3 How the panel is laid out

| Part | Purpose |
|---|---|
| Header | Compute device in use, output folder |
| Navigator | Tree of sections and tools, with a search box |
| Tool page | The selected tool's options and its Run button |
| Status strip | Progress, queue depth, cancel, and an expandable log |

### 1.4 Things that are true of every tool

- **Output folder.** Set once in the header. Every tool writes into a dated
  sub-folder for its own activity, so results are never scattered.
- **Automatic naming.** Leave the output box empty and a collision-free name is
  generated. Type a path to override it.
- **Results are loaded for you.** Anything written to disk is added to the
  Layers panel; you never have to go and find it.
- **Work runs in the background.** The map stays usable while a tool runs.
- **Operations queue.** Start a second tool while one is running and it waits
  its turn rather than being refused. The status strip shows `+n queued`.
  Cancel stops the running operation *and* discards the queue, because that is
  what pressing cancel looks like it should do.
- **Coordinate systems are preserved.** Outputs carry the input's coordinate
  system and grid unless you explicitly ask for a different one. Nothing is
  silently reprojected and no coordinate system is ever guessed for data that
  does not declare one.
- **Existing styling survives.** Tools that derive a raster from another copy
  the source's colour settings, so a colour ramp you applied stays applied.

---

## 2. Quick Tools

### 2.1 Convert to Decimal Degrees

- **Input** — one or more raster layers in any projected coordinate system.
- **Processing** — reprojects each to geographic coordinates (degrees),
  rewriting the file in place.
- **Output** — the same files, now in degrees, reloaded into the map.
- **Use case** — you need latitude/longitude for a report, a hand-off, or a
  tool that only accepts degrees.

| Option | Meaning |
|---|---|
| Resampling: **Auto (by data type)** | Nearest for whole-number data, bilinear for measurements. The safe default. |
| Resampling: **Nearest** | Copies the closest original pixel. Use for class codes and masks — it never invents a value that was not in the data. |
| Resampling: **Bilinear / Cubic / Lanczos** | Increasingly smooth interpolation for continuous measurements. |
| **Reload converted layers** | Re-adds the files to the map after conversion. |

> Layers are detached from the map before the rewrite, because the operating
> system will not let a file be replaced while it is open for drawing.

### 2.2 Raster Info & Statistics

- **Input** — one raster layer, or all of them.
- **Processing** — reads the grid description and pixel statistics, and reads
  any acquisition details found in a companion metadata file beside the image.
- **Output** — an on-screen report: size, pixel size, coordinate system,
  extent, NoData, minimum, maximum, mean, standard deviation; and where
  available the acquisition date, the time in Coordinated Universal Time, in
  Indian Standard Time and in the local civil time of the imaged location, plus
  whether the scene is a day or a night acquisition.
- **Use case** — the first thing to run on unfamiliar data, and the quickest
  way to confirm two images really share a grid.

> Day or night is taken from the acquisition metadata when it states it, and
> otherwise computed from the sun's elevation at the scene's position and time.
> Local civil time is resolved offline from a built-in world boundary dataset
> and time-zone database — no network lookup.

### 2.3 Temperature Conversion

- **Input** — a thermal raster whose values are in kelvin, or in Celsius.
- **Processing** — adds or subtracts 273.15 in double precision, preserving
  NoData.
- **Output** — a new raster in the other unit.
- **Use case** — your data are in kelvin and your audience thinks in Celsius,
  or a downstream tool expects one particular unit.

| Option | Meaning |
|---|---|
| **Convert to Celsius** | Treats input as kelvin. `C = K − 273.15` |
| **Convert to Kelvin** | Treats input as Celsius. `K = C + 273.15` |

> The input's value range is checked for plausibility first, so converting an
> already-Celsius image "to Celsius" is caught rather than silently producing
> values near −273.

---

## 3. Calibration & Alignment

### 3.0 Frame Composite

- **Input** — a HotSat Primary acquisition: its folder, its frames folder or
  archive, or any one frame (selecting a frame layer fills it in).
- **Processing** — calibrates every frame with its own coefficients, registers
  them by image content, leaves out smeared or noisy frames, measures and
  removes the detector's fixed pattern, locates the scene from all frames'
  sensor models, and stacks straight onto a north-up UTM grid.
- **Output** — one TOA-radiance image with a quality layer and a
  `metadata.json`, in a folder named like it. On a real 25-frame burst the total
  noise fell from about 217 mK in one frame to 37 mK.
- **Use case** — the best single image from a Primary acquisition; convert it to
  temperature next, in Radiometric Conversion.

Full details, including what it cannot do: `FRAME_COMPOSITE.md`.

### 3.1 Radiometric Conversion

- **Input** — a thermal image at any processing level, plus the product
  metadata that sits beside it.
- **Processing** — converts between processing levels using the mission's
  published equations. Radiance and temperature are related through a look-up
  table built by integrating the Planck function across the instrument's
  spectral response, because that relationship has no closed-form inverse and
  the detector measures band-integrated rather than single-wavelength radiance.
- **Output** — a folder named like the product, holding the raster and a
  `metadata.json` in the mission's field names, so a later conversion of it
  fills in the filter and atmosphere itself. A raw sensor frame is placed on the
  ground automatically; an already-georeferenced image keeps its grid exactly.
  Only the conversions that start from the image's level are listed.
- **Use case** — producing the intermediate levels the vendor does not deliver:
  calibrated radiance for comparison with other instruments, or land surface
  temperature corrected for emissivity.

**Conversions offered**

| From | To | Needs |
|---|---|---|
| Digital numbers | Top-of-atmosphere radiance | gain, offset |
| Digital numbers | Bottom-of-atmosphere radiance | gain, offset, transmission, upwelling |
| Digital numbers | Brightness temperature | gain, offset, transmission, upwelling |
| Digital numbers | Land surface temperature | all of the above plus downwelling and emissivity |
| Brightness temperature | Bottom-of-atmosphere radiance | nothing |
| Brightness temperature | Top-of-atmosphere radiance | transmission, upwelling |
| Brightness temperature | Land surface temperature | transmission, downwelling, emissivity |
| Brightness temperature | Land surface temperature (mid-wave) | emissivity |
| Digital numbers | Land surface temperature (mid-wave) | gain, offset, transmission, upwelling, downwelling, emissivity |
| Radiance | Brightness temperature | nothing |
| Brightness temperature | Radiance | nothing |

> The two **mid-wave** retrievals are the ones to use with this instrument.
> They invert at the band's central wavelength and, for a daytime scene,
> subtract the reflected sunlight that a mid-wave measurement also carries —
> leaving it in makes the surface read hotter than it is. Day or night is taken
> from the scene's own sun elevation and filter, and the panel states which it
> will apply before you run. See `RADIOMETRY_GUIDE.md`.

**Parameters, and where they come from**

| Option | Meaning |
|---|---|
| **Radiometric gain / offset** | The calibration of the frame being converted. Read automatically from the product's frame index, matched to that specific frame — frames in one acquisition do not share a calibration, so applying one frame's to another is a silent error. |
| **Atmospheric transmission** | Band-integrated transmission. Read from the product metadata when present. |
| **Upwelling radiance** | Band-integrated radiance emitted by the atmosphere toward the sensor. |
| **Downwelling radiance** | Band-integrated downwelling radiance **already multiplied by transmission**, exactly as the metadata supplies it. It is not scaled by transmission a second time. |
| **Emissivity** | Not supplied with the product. Choose a source: a typed constant, a per-pixel raster of your own, or the offline **CAMEL 4.3 um library**, which gives emissivity at the wavelength this instrument actually observes. A long-wave figure such as ASTER GED describes a different part of the spectrum and biases the retrieval by around a degree; see `EMISSIVITY_SETUP.md` for the one-time download. |
| **Response** | Which spectral response integrates the Planck curve. Taken from the product's day/night filter automatically; the stated passbands are treated as a uniform response, and a measured response file can be loaded for the most accurate result. |

> **Every parameter shows where its value came from** — "from metadata" or
> "enter value" — because a conversion is only reproducible if you know whether
> a number was measured for that scene or typed in. Values read from metadata
> are used at full precision even though the box can only display a dozen
> digits; typing over one switches to your value.
>
> Products differ in what they carry. A brightness-temperature product usually
> has the filter but not the calibration or atmospheric terms; a primary product
> has all of them. Whatever is absent is reported as absent and asked for,
> never defaulted.

### 3.2 Co-registration

- **Input** — a thermal image and a higher-resolution optical image covering
  the same ground.
- **Processing** — two stages. First, distinctive structure is found in both
  images using a descriptor designed to match across different sensing types,
  and candidate pairs are filtered down to a robust set. Second, that coarse
  alignment is refined to sub-pixel accuracy on a multi-scale pyramid.
- **Output** — a corrected thermal image on the optical image's geometry, plus
  a report giving tie-point count, the error before and after, and a confidence
  status.
- **Use case** — the thermal image is offset from everything else in your
  project, so overlays and measurements do not line up.

| Option | Meaning |
|---|---|
| **Transform order 1 — Similarity / Affine** | Shift, rotation, scale and shear. The recommended default. |
| **Transform order 2 — Quadratic Warping** | Adds curvature terms. Only for genuinely distorted imagery; it can bend good data. |
| **Resampling: Nearest** | Preserves raw values exactly. Use when the numbers must not change. |
| **Resampling: Bilinear** | Smooth sub-pixel result. The usual choice for measurements. |
| **Resampling: Cubic** | Sharper, at the cost of slight overshoot at edges. |

> The result is reported honestly. If too few genuine tie points are found, the
> status is a failure or low confidence — never a corrected-looking output with
> an invented accuracy figure. Resampled whole-number data is rounded rather
> than truncated, so no systematic cold bias is introduced.

### 3.3 Super-Resolution

- **Input** — a thermal image.
- **Processing** — a trained model reconstructs detail at a finer grid,
  processing the image in overlapping tiles and blending them.
- **Output** — an enlarged thermal image with the same geographic extent and a
  finer pixel size.
- **Use case** — features of interest are only a few pixels across and you need
  them larger to interpret or to delineate.

| Option | Meaning |
|---|---|
| **2.0x (Fast Preview)** | Doubles each dimension. Quick look. |
| **4.0x (High Clarity)** | Four times each dimension. The usual production setting. |
| **Custom Scale** | Any other factor. |
| **Patch size / Overlap** | Tile geometry. Larger patches are faster; larger overlap hides tile seams. |
| **Restore range** | Rescales the output back to the input's value range, so results stay physically meaningful. |

> Runs on a graphics accelerator when one is available and on the processor
> otherwise, with no change in how you use it.

### 3.4 EO-Thermal Fusion

- **Input** — a thermal image and an optical image of the same area.
- **Processing** — the thermal image is first sharpened onto the optical
  image's finer grid using the optical image as a structural guide, so the
  fused product keeps the optical resolution instead of dragging it down to the
  thermal one. The two are then combined by the chosen method.
- **Output** — a fused colour image on the optical grid.
- **Use case** — a presentation product where a reader must see *what* the hot
  area is, not only that it is hot.

| Option | Meaning |
|---|---|
| **Natural Structural** | Optical detail carries the structure, thermal drives the tint. Most realistic. |
| **Thermal Heatmap** | Thermal colours dominate, optical supplies texture. Most legible for heat. |
| **Colour palette** | Ironbow, Inferno, Magma, rainbow. |
| **Blend weight** | How strongly thermal colour overrides optical colour. |
| **Enhance contrast** | Stretches the result for display. |
| **Guided sharpen** | Turns the resolution-preserving step on or off. |

---

## 4. Raster Processing

### 4.1 Raster Calculator

- **Input** — up to eight single-band thermal images, loaded into slots A–H.
- **Processing** — evaluates a conditional expression per pixel. The core
  pattern is a condition, a value to use where it is true, and a value to use
  otherwise. Only a fixed, checked vocabulary of functions and operators is
  allowed.
- **Output** — a new raster.
- **Use case** — "show me only the pixels that are hotter than their scene
  average", "combine three dates by rule", "mask out everything below a cutoff".

| Option | Meaning |
|---|---|
| **Add raster (A–H)** | Assigns a loaded layer to a slot referred to by letter in the expression. |
| **Where true** | The value written where the condition holds. Set it to the input letter to keep the **original pixel value**. |
| **Otherwise** | The value written elsewhere. Commonly NoData. |
| **Grid of** | Which input's grid the result uses. Every other input is aligned onto it. |
| **Resampling** | How other inputs are aligned: nearest, bilinear or cubic. |
| **Stretch from** | Which input's display range the result inherits, so a filtered result is shaded **identically to its source** and is visually comparable. |
| **Presets** | Ready-made expressions for common cases. |

> Qualifying pixels keep their original values and their original display
> stretch. That is the point of the tool: a filtered image you can still read as
> temperature, not a silhouette.

### 4.2 Aggregate

- **Input** — one raster and a cell factor.
- **Processing** — divides the image into blocks of *factor × factor* cells and
  reduces each block to one statistic.
- **Output** — a raster, either at the original size with each block filled by
  its block value, or at the reduced size.
- **Use case** — suppressing pixel noise, matching a coarser dataset, or
  summarising before comparison.

| Option | Meaning |
|---|---|
| **Cell factor** (2–512) | Block edge in cells. 3 means 9 cells become 1 value. |
| **Statistic** | Mean, median, minimum, maximum, sum, range, standard deviation, variety (count of distinct values), majority, minority. |
| **Output grid: Keep image size** | Same dimensions, blocks filled. Overlays directly on the original. |
| **Output grid: Coarse cells** | Genuinely smaller image with larger cells. |
| **Edges: Expand** | Includes partial blocks at the right and bottom. |
| **Edges: Truncate** | Uses only complete blocks. |
| **Ignore NoData within blocks** | A block with some missing cells is still summarised from the cells it has, instead of becoming NoData. |

### 4.3 Extract by Mask

- **Input** — a raster, and an area given either by drawing on the map or by
  loading a polygon file.
- **Processing** — clips the raster to that area, snapping the cut to the
  raster's own cell boundaries so no half-pixel shift is introduced.
- **Output** — a clipped raster.
- **Use case** — restricting analysis and statistics to a site rather than the
  whole scene.

| Option | Meaning |
|---|---|
| **Mask from: Draw** | Draw a polygon or rectangle on the map. |
| **Mask from: File** | Load a polygon file in any supported format. |
| **Crop extent to mask** | On: the output is trimmed to the mask. Off: full extent kept, outside set to NoData. |
| **Include cells touched by the boundary** | On: any cell the polygon touches is kept — never lose an edge feature. Off: only cells whose centre is inside — exact area accounting. |

### 4.4 Raster to Point

- **Input** — a raster, optionally limited to a value range.
- **Processing** — emits one point at the centre of each qualifying cell,
  carrying that cell's value.
- **Output** — a point layer.
- **Use case** — feeding pixel values into point-based statistics, charts or
  external tools; exporting a value table with coordinates.

| Option | Meaning |
|---|---|
| **Value range** | Only cells within these limits become points. |
| **Every Nth cell** | Regular thinning. Essential on large images — every cell of a large scene is millions of points. |
| **Add WGS 84 latitude / longitude** | Adds degree coordinates as attributes alongside the native ones. |
| **Add to map** | Loads the result immediately. |

### 4.5 Extract Values to Points

- **Input** — points (drawn on the map or loaded), and one or more rasters.
- **Processing** — samples every raster at every point.
- **Output** — a point layer with one attribute column per raster.
- **Use case** — comparing several dates or several products at the same set of
  locations; building a small table for analysis.

| Option | Meaning |
|---|---|
| **Draw points** | Place sample points directly on the map. |
| **Sampling: Nearest cell** | Returns the exact stored pixel value. Correct for reporting measured values. |
| **Sampling: Bilinear** | Interpolates between neighbouring cells. Smoother, but the value is computed, not measured. |
| **Symbology: Unique colour per point** | Each point a distinct colour, for tracking individual sites. |
| **Symbology: Colour by first value** | Graduated colour by the first sampled raster. |

---

## 5. Classification

### 5.1 Classify

- **Input** — a thermal raster and a class count or a set of break values.
- **Processing** — computes class boundaries by the chosen method and assigns
  each pixel a class code.
- **Output** — a classified raster with a colour legend and named classes, plus
  a distribution plot.
- **Use case** — turning a continuous temperature field into a small number of
  interpretable zones.

| Option | Meaning |
|---|---|
| **Natural breaks** | Boundaries placed where the data itself is sparse, maximising the difference between classes. Best general choice. |
| **Equal interval** | Equal-width temperature bands. Easy to explain; poor when data are skewed. |
| **Quantile** | Equal pixel counts per class. Good for ranking, misleading about magnitude. |
| **Mean and standard deviation** | Classes at ±1σ, ±2σ around the mean. Shows how unusual a value is. |
| **Manual** | Type break values directly, e.g. `5, 12.5, 20, 31`. |
| **Number of classes** | How many output classes. |
| **Colours** | Palette applied to the classes. |

> The classified raster is written and added to the map automatically, with its
> class names and colours stored in the file so they survive reopening.

### 5.2 Reclassify

- **Input** — a raster and a remap table of old values to new values.
- **Processing** — applies the table. Several old values or ranges may map to
  one new value.
- **Output** — a new raster carrying the new codes, with class names.
- **Use case** — collapsing many classes into a few; renumbering to match
  another scheme; turning selected classes into NoData.

| Option | Meaning |
|---|---|
| **Colour swatch** | The colour that class is being drawn in on the map right now, so the table can be read against the image without consulting the legend separately. Taken from the layer's own legend, falling back to the colour table stored in the file. |
| **Old values** | Single values or ranges on the left of the table. Selecting a classified raster shows its own classes; selecting a continuous one falls back to computed ranges, and switching back to a classified raster returns to its classes. |
| **Label** | The class name. Read from the file, or from the legend when the file carries none. |
| **Ranges by** | Build ranges automatically by interval or by count. |
| **New value** | Target code, as a number or a class name. |
| **Values not in the table** | Keep them as they are, or send them to NoData. |
| **Colours** | Palette for the new classes. |
| **Export / import table (CSV)** | Save a remap table and reuse it across images, so a scheme is applied identically to a whole set. |

### 5.3 Pixel Frequency

- **Input** — a raster and a bin count.
- **Processing** — builds the value distribution.
- **Output** — an interactive plot with crosshair readout, zoom and pan, and
  the underlying counts.
- **Use case** — choosing thresholds and class breaks by looking at where the
  data actually sit, before committing to them.

---

## 6. Detection

### 6.1 Thermal Anomaly Detection

- **Input** — a thermal raster and a sensitivity.
- **Processing** — measures how far each pixel departs from the scene's typical
  value using an outlier-resistant spread estimate, so a few extreme pixels do
  not raise the bar for everything else.
- **Output** — an anomaly mask raster **and** a matching mask vector.
- **Use case** — a first, assumption-light sweep for anything unusually warm.

| Option | Meaning |
|---|---|
| **Sensitive (2.0 sigma)** | More detections, more false alarms. Screening. |
| **Balanced (2.5 sigma)** | Default. |
| **High confidence (3.0 sigma)** | Fewer, stronger detections. Reporting. |

### 6.2 Activity Mask

- **Input** — a thermal raster, a neighbourhood size, and thresholds.
- **Processing** — compares each pixel with its **local** surroundings rather
  than the whole scene, so a warm object is found against its own background
  and not drowned out by a hotter district elsewhere. Regions below the minimum
  size or the minimum temperature rise are discarded.
- **Output** — exactly two artefacts: a mask raster and a mask vector,
  describing the same regions.
- **Use case** — locating discrete active sources — stacks, flares, machinery,
  vehicles — in a scene with varied background.

| Option | Meaning |
|---|---|
| **Thermal raster** | The single-band image to search. |
| **Search area: Draw box** | Drag a box on the map to search only inside it. |
| **Search area: Whole scene** | Clears the box and searches the entire image. |
| **Show the box on the map** | Displays the area being searched. Available once a box exists. |
| **Std dev multiplier (k)** | How far above its *local* background a pixel must be. Lower finds more and risks false alarms; higher keeps only the strongest sources. |
| **Local window** | The neighbourhood that defines "background": 31 px for small sharp sources, 51 px standard, 71 px for large structures, 101 px for extended facilities. It should be comfortably larger than the features you are looking for. |
| **Minimum rise** | A region must also be at least this much warmer than its background, in the raster's own units. This is what suppresses false alarms over flat, uniform ground, where the local spread is tiny. Set 0 to disable. |
| **Minimum region** | Discards regions smaller than this, in pixels. |
| **Thermal profile along a line** | Drag a line on the map to read its temperature profile, and set the multiplier directly from the curve. |

**Editing the mask** — the pair stays in step whichever way you edit.

| Control | What it does |
|---|---|
| **Add area** | Draw a polygon to add a region to the mask. |
| **Erase area** | Draw a polygon to cut a region out. |
| **Delete polygon** | Click a mask polygon to remove it entirely. |
| **Brush** | Paint mask pixels directly. Drag to draw; the wheel resizes the brush. |
| **Erase brush** | Rub mask pixels out the same way. |
| **Brush width** | Brush diameter in mask-raster pixels, so a stroke covers exactly the cells you see it cover. |
| **Undo** | Step back through polygon edits. |
| **Save and Sync** | Commit polygon edits and rebuild the mask raster from them. |
| **Discard** | Throw away unsaved polygon edits. |

> **Why both a polygon tool and a brush.** Drawing a polygon is the right way to
> add or remove a *region*; it is the wrong way to tidy an edge, where what you
> want is to say "these pixels, not those". The brush works in the mask's own
> units, so a stroke lands exactly where you draw it.
>
> **They cannot drift apart.** A polygon edit is burned into the raster when you
> save. A brush stroke writes the pixels first and then retraces the polygons
> from them, through the same code the Vectorize tool uses. Either way the
> raster and the vector describe the same regions afterwards -- verified as an
> exact match, not an approximation. Unsaved polygon edits are committed
> automatically before a brush stroke, so nothing is silently lost.

> **Reading the profile.** The profile window plots temperature against true
> ground distance along the line, with the mean and the ±1σ, ±2σ and ±3σ
> reference levels marked. Drag the red cutoff line, or type a multiplier, then
> apply it to the extraction. Hovering the curve tracks the matching point on
> the map. Gaps where the line crosses missing data are shown as gaps, and are
> excluded from the statistics rather than interpolated across.

> **Editing keeps the pair in step.** You can add, erase or delete mask areas,
> and both the raster and the vector are updated together. A vector edited and
> burned back onto the raster reproduces the mask exactly — verified as an exact
> match, not an approximation.

---

## 7. Advanced Analysis

### 7.1 Hot Spot Analysis (Gi*)

- **Input** — one thermal raster and a neighbourhood radius.
- **Processing** — tests, for every pixel, whether its neighbourhood is warmer
  or cooler than the scene as a whole by more than chance would explain.
- **Output** — three rasters: a z-score, a significance value, and a
  classification into significant hot, significant cold, and not significant.
- **Use case** — distinguishing a genuine *cluster* of warmth from a scatter of
  individually warm pixels. Answers "is this area really a hot zone?".

| Option | Meaning |
|---|---|
| **Neighbourhood** (default 5 px) | Radius defining "local". |
| **Background** | Optionally removes a broad trend first, so a city-wide warm bias does not mark the whole scene as significant. |
| **Empirical null** | Calibrates significance against the image's own spatial structure. Strongly recommended: without it, adjacent pixels are treated as independent evidence and far too much of the scene is declared significant. |
| **False discovery rate correction** | Controls the expected proportion of false positives when millions of pixels are tested at once. |

### 7.2 Temporal Trend

- **Input** — three or more thermal rasters of the same area with known dates.
- **Processing** — fits a rate of change per pixel using a method that ignores
  outliers, and tests each trend for significance.
- **Output** — a rate raster, a significance raster, and a significant-trend
  mask.
- **Use case** — "which parts of this site are warming or cooling, and can I
  trust it?" — monitoring, seasonal study, gradual change.

| Option | Meaning |
|---|---|
| **Rate unit** | Degrees per year, or per day. |
| **Significance** (default 0.05) | The confidence threshold for the trend mask. |
| **Refresh list** | Re-reads dates from the loaded layers. |

> Dates come from acquisition metadata, not from file names, so a renamed file
> cannot corrupt the time axis.

### 7.3 Change Detection

- **Input** — two thermal rasters of the same area, before and after.
- **Processing** — differences them on a common grid and scores each pixel
  against the outlier-resistant spread of the whole difference image.
- **Output** — a difference raster, a change score, and a change mask.
- **Use case** — "what changed between these two dates, beyond ordinary
  variation?" — incident assessment, before/after comparison.

| Option | Meaning |
|---|---|
| **Threshold** (default 3.0 sigma) | How large a departure counts as change. |
| **Minimum area** (default 6 px) | Suppresses isolated pixel-level noise. |

### 7.4 Thermal Gradient

- **Input** — one thermal raster and a contrast radius.
- **Processing** — computes how steeply temperature changes across each pixel,
  in true ground units, plus the direction of steepest change and local
  contrast.
- **Output** — gradient magnitude, gradient direction, local contrast, and a
  relief-shaded view.
- **Use case** — finding thermal *boundaries*: plume edges, material changes,
  water margins, the outline of a facility.

| Option | Meaning |
|---|---|
| **Contrast radius** (default 7 px) | The scale over which local contrast is measured. |

### 7.5 Zonal Statistics

- **Input** — one or more zone polygons (drawn or loaded) and one or more
  thermal rasters.
- **Processing** — each zone is rasterised onto **each raster's own grid**, so
  the reported values are the raster's real pixel values and never interpolated
  approximations.
- **Output** — a table of count, mean, standard deviation, minimum, maximum,
  median and sum per zone and per raster; exportable.
- **Use case** — following one specific site — a building, a pond, a stack —
  across many dates instead of staring at whole scenes.

| Option | Meaning |
|---|---|
| **Zones from layer** | Use an existing polygon layer as the zones. |
| **Draw zone** | Draw zones directly on the map. |
| **Clear zones** | Start again. |
| **Include boundary-touched cells** | On: counts every cell the zone touches. Off: only cells whose centre is inside — the exact-area choice. |

### 7.6 Diurnal Contrast

- **Input** — several thermal rasters of one area, some daytime and some
  night-time.
- **Processing** — sorts them into day and night from their acquisition
  metadata, averages each group on a common grid, and subtracts.
- **Output** — a day-mean raster, a night-mean raster, and their difference.
- **Use case** — separating materials by how fast they cool. Concrete, water
  and running machinery stay warm at night; soil and vegetation do not. This is
  one of the most diagnostic signals in thermal work and cannot be obtained from
  a single image.

> A raster whose day/night status cannot be determined is excluded with a stated
> reason, never guessed.

### 7.7 Thermal Surface 3D

- **Input** — a thermal raster, optionally with an optical image to drape over
  it.
- **Processing** — builds a relief surface whose height is proportional to
  temperature, then shades and renders it in perspective.
- **Output** — an interactive 3D window, and on export four georeferenced
  products: the surface, a shaded-relief raster, a colour relief image, and the
  draped version.
- **Use case** — making heat structure immediately legible to a viewer, and
  producing presentation imagery.

**Viewer controls**

| Action | Effect |
|---|---|
| Left-button drag | Orbit and tilt |
| Middle or right drag, or Shift + left drag | Pan |
| Wheel | Zoom |
| Double click, or **Reset view** | Return to the starting camera |
| Arrow keys, `+` / `−`, `Home` | The same moves from the keyboard |

| Option | Meaning |
|---|---|
| **Smoothing** (default 1.5 px) | Smoothing of the **colours**, in source pixels. |
| **Relief smoothing** (viewer, default 3 cells) | Smoothing of the **geometry** only. Separate from colour on purpose: enough smoothing to make the surface readable, without blurring the values you read off it. |
| **Clip range** (default 1 %) | Trims this percentage from each end of the value range before scaling, so a handful of extreme pixels cannot flatten everything else. |
| **Vertical scale: Auto** | Picks a relief height of about 3.5 % of the scene width — legible at any temperature range. |
| **Vertical scale: manual** | Metres of height per degree, when you need two scenes exaggerated identically. |
| **Colours / Stretch** | Palette, and how values map onto it: linear, histogram equalise, square root, logarithmic. |
| **Drape EO** | An optical image to lay over the relief. |
| **EO opacity / Overlay opacity** | Balance between optical detail and thermal colour. |
| **Preview detail** | Fast (300) / Balanced (420) / **Detailed (600, the default)** / Maximum (850) cells. Affects the interactive view only, never exported products. Rendering cost barely depends on this, so the detailed grid is close to free. |
| **Depth cue** | Fades distant ground toward the background. Without it a perspective view reads as a flat pattern rather than as depth. |
| **Exaggeration, Sun azimuth, Sun altitude, Shading** | Live appearance controls. |
| **Save image** | Writes the current view to a picture file. |

> **Why the preview is fast.** Both the thermal image and the overlay are read
> *already reduced* to the preview grid. A large overlay is reduced once, near
> the display resolution, instead of being resampled at full resolution and then
> shrunk — which is the difference between the view opening in about three
> seconds and appearing to hang for the better part of a minute.
>
> **Why it stays smooth.** Frames are rendered on a separate thread. The
> interface only hands over a camera position and paints the frame that comes
> back, so dragging never blocks the window. Frames drawn during a drag use
> reduced detail and are replaced by a full-quality frame once you stop.
>
> **Why the surface is not blocky.** Three things, all on by default. Colour is
> sampled smoothly across cells instead of painting each cell as a flat block.
> The point where each view ray meets the surface is solved *between* depth
> steps, which removes the horizontal terracing a stepped ray march would
> otherwise draw across every slope. And the settled frame is rendered larger
> than the window and scaled down, which removes stair-stepping along the
> silhouette.
>
> **Values are preserved.** The relief and the colours share one clip range, and
> the window states that range, so a colour and a height always mean the same
> number.

---

## 8. Visualization

### 8.1 Time Series & Timelapse

- **Input** — a folder or a set of thermal rasters of one area.
- **Processing** — orders them by acquisition date, places each frame on a
  common footprint, applies a consistent colour treatment, and optionally
  overlays detection outlines.
- **Output** — an animated preview and an exported video file.
- **Use case** — showing change over time to someone who will not read a table.

| Option | Meaning |
|---|---|
| **Frame rate / hold** | Playback speed. |
| **Colour palette and range** | Fixed across all frames, so a colour means the same temperature throughout — essential for an honest animation. |
| **Show activity mask outlines** | Draws mask boundaries as unfilled outlines, so the imagery underneath stays visible. |
| **Outline source: automatic** | Draws the mask found beside each image, so the outline follows that frame. |
| **Outline source: a loaded layer** | Draws that one layer over every frame -- a site boundary, an area of interest, or anything else you have loaded or drawn. |
| **Caption / date stamp** | Burns the acquisition date into each frame. |
| **Export video** | Writes the animation to a file. |

### 8.2 Swipe

- **Input** — two loaded layers.
- **Processing** — draws one over the other with a draggable divider.
- **Output** — an interactive comparison view.
- **Use case** — before-and-after, or thermal-against-optical, in one glance.

### 8.3 Geo-Linking

- **Input** — two loaded layers.
- **Processing** — shows them side by side with synchronised pan and zoom.
- **Output** — a dual-pane view.
- **Use case** — inspecting the same place in two products at once without
  losing your position.

### 8.4 Colour Ramp

- **Input** — a raster layer.
- **Processing** — applies a palette and a value range to the display only. The
  pixel data are not modified.
- **Output** — a restyled layer; the style can also be exported.
- **Use case** — making a thermal image readable, and making a set of images
  comparable by giving them one shared range.

| Option | Meaning |
|---|---|
| **Palette** | Ironbow, Inferno, Magma, rainbow, white-hot, black-hot. |
| **Auto Stretch (2 %–98 %)** | Ignores extreme outliers. Good default. |
| **Full Range (Min–Max)** | Uses the true extremes. |
| **Standard Dev (2σ)** | Range centred on the mean. |
| **Custom Range** | Type the limits — **use this to make several images comparable**. |
| **Invert Palette** | Reverses cold and hot. |

### 8.5 Display & Enhancement

- **Input** — any loaded layer, raster or vector.
- **Processing** — changes how the layer is drawn: the value range mapped onto
  the display, then brightness, contrast, gamma, saturation and transparency.
- **Output** — a restyled layer. **No pixel value is ever modified**, so any
  tool run afterwards still sees the original data.
- **Use case** — making a thermal image readable, making several images
  comparable, and showing a result over its source without hiding either.

**Stretch** — how stored values map onto what you see.

| Option | Meaning |
|---|---|
| **None (raw values)** | No mapping; values are drawn as stored. |
| **Minimum / maximum** | Uses the band's full range. Honest, but one extreme pixel can flatten everything else. |
| **Percent clip (cumulative count cut)** | Ignores a tail at each end — 2% and 98% by default. The usual choice for thermal data. |
| **Standard deviation** | Range is the mean plus and minus n standard deviations. Shows how unusual a value is. |
| **Custom range** | Type the limits. **This is how you make several images comparable** — give them all the same range. |
| **Statistics from** | Measure over the whole raster, or only over what is currently on screen. |
| **Accuracy: Estimated** | Samples the raster; near-instant. Ranges derived from it are labelled *approximately*. |
| **Accuracy: Exact** | Reads every pixel. Use when the displayed range must be exactly reproducible. |
| **Band** | Which band drives the display. Shown only for multi-band layers. |

**Enhancement** — applied after the stretch.

| Option | Meaning |
|---|---|
| **Brightness** (−255 to 255) | Shifts every displayed value up or down. |
| **Contrast** (−100 to 100) | Expands or compresses the display range about its middle. |
| **Gamma** (0.10 to 4.00) | Bends the mapping between value and brightness. Below 1 lifts the dark end, which brings out cool background detail; above 1 favours the bright end. |
| **Saturation** (−100 to 100) | Colour intensity. No effect on a grey display. |
| **Greyscale** | Draws a colour layer as grey, by luminosity, average or lightness. |
| **Invert** | Swaps the ends of the range — white-hot becomes black-hot. |

**Transparency**

| Option | Meaning |
|---|---|
| **Opacity** (0–100%) | Overall see-through level. |
| **Draw NoData as transparent** | Keeps ground outside the scene see-through instead of a solid block. |
| **Also hide this value** | Makes one specific pixel value see-through — set 0 to show only the detected areas of a mask. |
| **Apply to all rasters** | Gives every loaded raster this exact range and enhancement. The range is applied as a fixed custom range, so the images become genuinely comparable rather than each stretched to its own data. |
| **Reset** | Returns the layer to a plain, unenhanced display. Double-clicking any slider resets just that slider. |

> The status line always states the range in use and what it was derived from,
> so a display can be written down, reproduced, and defended. Two images
> stretched to different ranges look comparable and are not; this is the single
> most common way a thermal image is misread.

## 9. Vector & Masks

### 9.1 Vectorize Raster

- **Input** — any mask, activity-level, detection or classified raster;
  optionally a second raster whose values should be summarised.
- **Processing** — groups pixels into classes, finds connected regions, traces
  their outlines, and measures each one.
- **Output** — a polygon layer in the raster's own coordinate system, with
  attributes: region ID, class code, class name, pixel count, area in square
  metres, and — when a value raster is given — the mean, minimum, maximum and
  sum of those values inside each polygon.
- **Use case** — turning any raster result into countable, measurable,
  shareable features: "how many hot regions, how big, how hot, where".

| Option | Meaning |
|---|---|
| **Group pixels by: Distinct values** | One class per pixel value. For classified rasters and levelled masks. |
| **Group pixels by: Above a threshold** | Everything at or above a cutoff becomes one class. For continuous data and detections. |
| **Threshold** | The cutoff for the above mode. |
| **Minimum region** (default 4 px) | Discards regions smaller than this. |
| **Simplify** | Geometry simplification in map units. **Leave at 0** when area or shape will be measured; raise it only to reduce file size for display. |
| **One feature per connected region** | On: each patch is its own polygon with its own statistics. Off: all patches of a class form one multi-part feature. |
| **Summarise values from** | The raster whose values are measured inside each polygon — normally the thermal image the mask came from. |
| **Output** | GeoPackage, Shapefile, GeoJSON, KML or CSV. |

> **Areas are exact.** Regions are grouped allowing diagonal contact (two cells
> meeting at a corner are one feature) but traced so that every outline is a
> simple, valid shape, and the parts are then reassembled into one multi-part
> feature. Tracing diagonal contact directly produces a shape that touches
> itself, and the standard repair for that quietly deletes one of its lobes —
> which would under-report area. Vectorising a mask and burning it back to a
> raster reproduces the original mask exactly.
>
> Continuous measurements are **refused** in "distinct values" mode, with a
> pointer to threshold mode, rather than being rounded into invented classes.

### 9.2 Vector Import & Export

- **Input** — a vector file in any supported format, or a loaded vector layer.
- **Processing** — lists the layers inside the file, loads the chosen one, and
  optionally reprojects it. Export writes a chosen layer out in another format
  and coordinate system.
- **Output** — a layer on the map, a nominated area of interest, or a written
  file.
- **Use case** — bringing in site boundaries, plot outlines or an area of
  interest; handing results to someone who needs a different format.

| Option | Meaning |
|---|---|
| **Source / Browse** | Reads GeoPackage, Shapefile, GeoJSON, KML, KMZ, GML, GPX, DXF, MapInfo, zipped Shapefile, CSV and FlatGeobuf. Compressed files are read directly, with no unpacking step. |
| **Layers** | The layers found inside, each with its geometry type, feature count and coordinate system. Multi-layer files are common, so the layer is chosen explicitly rather than assumed. |
| **Reproject to** (import) | Leave unset to keep the source system. Set one to reproject on import; the original file is never modified. |
| **Add to map** | Loads the chosen layer. |
| **Use as area of interest** | Nominates it as the working area for tools that clip or summarise by shape. |
| **Layer** (export) | The loaded layer to write out. |
| **Reproject to** (export) | Optional target coordinate system. |
| **Output** | Target file and format. |

> Long attribute names are shortened only where the chosen format requires it,
> and are kept **distinct** when shortened — the renaming is reported rather
> than left for you to discover. A layer with no declared coordinate system is
> refused for reprojection with an explanation instead of being assumed to be in
> degrees.

---

## 10. Drawing & Sampling

### 10.1 Draw Features

- **Input** — your clicks on the map, and a layer supplying the coordinate
  system.
- **Processing** — builds points, lines or polygons in a temporary layer.
- **Output** — a temporary vector layer in the Layers panel, which you can save
  to any supported format.
- **Use case** — marking areas of interest, sketching zones, producing a quick
  mask, without leaving the panel.

| Option | Meaning |
|---|---|
| **CRS of** | The layer whose coordinate system the drawing adopts. |
| **Draw: Point / Line / Polygon / Rectangle** | Geometry to create. |
| **Colours** | A separate colour for points, lines and polygons. Changing one restyles the layer that already exists as well as anything drawn afterwards, so the map always matches the panel. |
| **Size / width** | Point size, line width and polygon outline width, in millimetres on the map. |
| **Undo last / Clear** | Correct mistakes. |

> Drawing is provided by the plugin itself, so it does not depend on the host's
> own editing tools being enabled. A polygon's fill stays translucent whatever
> colour you pick, so the imagery underneath remains readable.

### 10.2 Pick Pixel Values

- **Input** — clicks on the map over a raster.
- **Processing** — reads the exact pixel value and coordinates at each click.
- **Output** — a growing table of picks with a free-text **Remarks** column,
  saved to disk and restored automatically when the same raster is loaded again.
- **Use case** — building an annotated record of specific locations — a quick,
  defensible field notebook for an image.

| Option | Meaning |
|---|---|
| **Pick on map** | Starts picking. |
| **Remarks** | Your note against each pick. |
| **Export** | Writes the table out. |
| **Clear** | Empties the table for the current raster. |

> If a coordinate cannot be transformed, the pick is reported and skipped rather
> than recorded at a fabricated position.

---

## 11. Performance and hardware

- **Budgeting.** Memory and cores are measured at start-up. Each operation is
  given a bounded share, and the shared image cache is capped so a background
  job cannot starve map drawing. The panel logs what it found.
- **Queueing.** Heavy operations run one at a time. Running several at once
  makes them all finish later and makes the interface feel stalled.
- **Reduced reads.** Anything that only needs a coarse view reads a reduced
  version through the image library, using the file's own reduced-resolution
  copies when it has them. When a very large image has none, a reduced copy of
  just the overlapping area is built on the fly.
- **Graphics acceleration** is used when present and usable, and the processor
  is used otherwise. The choice never changes the numbers, only the speed.
- **If a large image feels slow to draw**, build reduced-resolution copies for
  it once (right-click the layer, then the pyramids/overviews option). This
  helps every tool, not just this plugin.

---

## 12. Moving the plugin to another machine

The target machine needs **QGIS 3.16 or newer**. Nothing else has to be
installed, and no internet connection is needed on either machine.

Run `python package_plugin.py` in the plugin folder. It writes `dist/TIPS.zip`
(about 7 MB) containing exactly what has to travel; copy that to the other
machine and unzip it into the QGIS plugins folder.

| Item | Size | Needed for |
|---|---|---|
| `core/`, `gui/`, `coregistration/` | 1.2 MB | All processing and all panels |
| `assets/`, `resources/`, `docs/` | 0.9 MB | Icon, graphics, guides |
| `tips_plugin.py`, `__init__.py`, `metadata.txt` | tiny | The plugin itself |
| `AnyTSRpp-superresolution/checkpoints/` | 6.1 MB | Super-resolution only. Everything else works without it; `--no-model` omits it. |

**Already provided by QGIS** — do not install separately: the numerical,
scientific, imaging, geospatial, time-zone and date libraries the plugin uses.
Every module is verified to load with no additional package present.

**Optional, for the accelerated paths only.** Super-resolution and one video
export route can use a separate compute environment (see
`requirements-env.txt`). It is found automatically if present, and **if it is
absent nothing breaks** — those features fall back or report clearly that they
are unavailable. Setting it up needs internet, so skip it on an offline machine.

**What does not travel:** your output folder and saved pixel picks are tied to
their paths. Set the output folder again on the new machine.

**Step-by-step instructions, including where the plugins folder lives on each
operating system and what to do when it does not appear, are in
`docs/INSTALL.md`.**

## 13. If something goes wrong

| Symptom | What it means | What to do |
|---|---|---|
| "Another operation is queued" | Something heavy is already running | It will start by itself; the strip shows the queue depth |
| An output name gains `_1`, `_2` | The intended file is open elsewhere | Nothing to do — the data are complete, under the new name |
| A tool reports low confidence or failure | The result is not trustworthy | Believe it. It is deliberately reported rather than dressed up as success |
| "No coordinate system declared" | The file does not say where it is | Set its coordinate system, then retry |
| "Continuous measurements, not class codes" | Vectorising would invent classes | Use threshold mode, or classify first |
| Colours differ between two images | Each was stretched to its own range | Give both the same **Custom Range** in Colour Ramp |
| The 3D view looks noisy | Relief smoothing is too low | Raise **Relief smoothing** in the viewer; colours are unaffected |
| The 3D view looks flat | Depth cue is off | Raise **Depth cue**; distance fading is what makes relief read as depth |
| A range reads "approximately" | Statistics were sampled | Switch **Accuracy** to Exact in Display & Enhancement |
| A profile's distance axis looks wrong | The line was drawn across missing data | Gaps are shown as gaps by design; redraw across data if you need a continuous curve |

## 8.5 Map Reporting

**Export Map Report** captures the current main QGIS canvas exactly as displayed,
including visible raster and vector layers, polygons, activity-mask overlays and
other canvas graphics. It writes a compact, high-resolution A4 portrait PDF under
`Reporting_Output/<date>/` without changing the map view or overwriting an older
report. Each page includes a concise title, timestamp and a north arrow rotated
to match the canvas orientation.
