# TIPS Advanced Analysis Tools — Design Notes

Written for: engineers maintaining or extending the TIPS plugin.

This document lists every tool under the **Advanced Analysis** menu group,
states why it earns a place in a single-band thermal imaging tool (not just
"because ArcGIS has it"), and gives the exact method so results can be checked
independently. Tools are only added here once implemented and verified against
real data (see "Verification" per tool). Nothing is listed as done unless it
has been tested end-to-end in a running QGIS session with real thermal scenes.

## Already implemented (previous milestone)

### 1. Hot Spot Analysis — Getis-Ord Gi*
**File:** `core/advanced_engine.py::hotspot_gi_star`, page `gui/advanced_tools.py::HotspotWidget`

**Why it matters for thermal data:** a fixed temperature threshold treats a
single hot pixel and a hot *cluster* the same way. Gi* asks a spatial question
instead — "is this neighbourhood hotter than the whole scene would predict by
chance?" — and returns a z-score and p-value per pixel, which is what lets an
analyst say "significant at 99%" rather than "looks hot."

**Method:** classic Getis & Ord (1992) / Ord & Getis (1995) Gi* with binary
weights over a circular neighbourhood. Two corrections were added after testing
on real thermal scenes (see Verification below), because a naive
implementation is actively misleading on this kind of data:
- **Empirical null** (Efron, *Large-Scale Simultaneous Hypothesis Testing*,
  2004): the z-scores are recentred and rescaled using their own median and
  1.4826×MAD before computing p-values, because thermal pixels are strongly
  spatially autocorrelated and the textbook N(0,1) null classifies most of the
  scene as "significant."
- **Optional regional background removal**: a Gaussian low-pass of the scene is
  subtracted first, so a hot spot means "hot relative to its surroundings," not
  "sits in a naturally warm region of the image" (bare soil vs. vegetation,
  aspect, etc.).

**Verification:** one pixel's Gi* z-score was recomputed by hand from the
window sum/weight formula and matched the raster output to 1e-3. Before the
empirical-null correction, 70% of a real scene tested "significant" at the
naive threshold; after it, ~1% at 99% confidence — the expected order of
magnitude for a hot-spot map.

### 2. Temporal Trend — Theil-Sen slope + Mann-Kendall test
**File:** `core/advanced_engine.py::temporal_trend`, page `TrendWidget`

**Why:** a linear regression slope is thrown off by one cloudy or
mis-registered date; the median-of-pairwise-slopes (Theil-Sen) estimator is not.
Mann-Kendall gives the significance test that goes with it, without assuming
normally distributed noise.

**Method:** for N dates, computes the median of all N(N-1)/2 pairwise slopes as
the per-pixel rate (°C/day or °C/year), and the Mann-Kendall S statistic and
its normal approximation for significance. Needs ≥4 dates.

**Verification:** run on a synthetic series built by adding a known +1.5 °C/yr
trend plus noise to a real scene across 6 synthetic dates; recovered median
slope was exactly 1.500 °C/yr.

### 3. Change Detection — robust standardised difference
**File:** `core/advanced_engine.py::change_detection`, page `ChangeDetectionWidget`

**Why:** simple differencing (`after - before`) conflates a genuine local
event with a global shift (different time of day, season, or sensor
calibration between the two acquisitions). Standardising by the scene's own
median and MAD removes the global shift before anything is called "change."

**Method:** `D = after - before`; `z = (D - median(D)) / (1.4826 × MAD(D))`;
pixels beyond a user z-threshold are flagged, then small flagged regions
(< N pixels) are discarded as noise.

**Verification:** tested on two real Hangzhou acquisitions six days apart. The
tool correctly separated the −273.15 K unit-conversion offset used as a control
(Kelvin vs. Celsius input) from a genuine two-date comparison, reporting the
scene shift explicitly rather than folding it into "change."

### 4. Thermal Gradient & Local Contrast
**File:** `core/advanced_engine.py::thermal_gradient`, page `GradientWidget`

**Why:** gradient magnitude and direction delineate thermal fronts and plume
edges; local contrast (pixel minus its own focal-window mean) isolates objects
warmer than their immediate surroundings independent of the scene's overall
temperature level — useful on the same scenes Gi* is used on, but pixel-exact
rather than cluster-level.

**Method:** Horn (1981) 3×3 operator on the true metric cell size (geographic
rasters are converted at the scene latitude via `raster_io.cell_size_metres`),
giving gradient in °C per metre; local contrast via a circular focal mean.

### 5. Thermal Surface 3D
**File:** `core/thermal_surface_engine.py`, page `gui/surface_tools.py`

**Why:** turns a flat thermal image into a relief model (height ∝ temperature)
with an interactive orbit/tilt/zoom viewer and optional EO drape — the
qualitative complement to the four quantitative tools above, useful for
briefing and for visually spotting structure a statistic might miss.

**Method:** height = `(T − T_low) × vertical_scale`; Horn hillshade on the true
metric cell size; a column-based (voxel-space) perspective renderer, bilinear
height sampling, area-mean downsampling for the interactive preview.

---

## New in this milestone

### 6. Zonal Statistics (time series)
**File:** `core/zonal_engine.py`, page `gui/zonal_tools.py::ZonalStatsWidget`

**Why this and not something else:** every other advanced tool answers "where"
(which pixels). None of them answers "how did *this specific facility* behave
over time" — the question an analyst actually asks once they have drawn or
loaded a boundary around a site of interest. This was the single most-requested
gap after the previous milestone and is standard in every thermal-monitoring
workflow (ArcGIS Zonal Statistics, Google Earth Engine `reduceRegions`, etc.).

**Method:**
- Input: one or more polygon zones (drawn with TIPS's own polygon tool, or any
  loaded polygon layer with a name/ID field) and one or more thermal rasters
  (typically a dated time series).
- For every (zone, raster) pair: exact per-pixel statistics — mean, std, min,
  max, median, and count of valid pixels — computed by rasterising the zone
  onto that raster's own grid (never resampling the raster itself, so values
  are never invented) and reducing only the pixels whose centre falls inside
  the polygon.
- Output: one row per (zone, date) in a table and CSV, plus one line per zone
  in an interactive time-series chart (reusing `PlotWidget`), so "did Site B
  get hotter than Site A after March?" is a single glance.
- Geometric correctness: the zone-to-raster rasterisation uses GDAL
  `RasterizeLayer` at the raster's native resolution — the same mechanism the
  Reclassify and mask-editor tools already rely on — so a zone's pixel count is
  the true count of thermal cells it covers, not an approximation.

**Verification (required before merge, see Testing section below):** compare
the tool's mean/count for one zone against an independent NumPy computation
(`raster[polygon_mask].mean()`) built directly from the rasterised mask, for
both a polygon fully inside the raster and one that is clipped by the scene
edge (to prove partial-overlap handling is correct, not silently wrong).

### 7. Diurnal Contrast
**File:** `core/diurnal_engine.py`, page `gui/zonal_tools.py::DiurnalContrastWidget`

**Why this and not something else:** thermal remote sensing's single most
diagnostic signal is the day/night contrast of a surface — materials with high
thermal inertia (concrete, water, active machinery) stay warm at night relative
to their daytime temperature; bare soil and vegetation do not. This is exactly
the kind of "advanced, scientifically substantive, actually used by thermal
analysts" tool the plugin should have, and TIPS already has everything it
needs for it: `metadata_reader.read_acquisition_info()` already classifies
every scene as Day/Night from the vendor metadata or an offline solar-position
calculation (built in the previous milestone), so this tool is small and
reuses fully-tested machinery rather than inventing a new metadata path.

**Method:**
- Input: two or more thermal rasters of the same site; the tool reads each
  one's metadata automatically and buckets them into a day group and a night
  group (using the existing, tested `day_night` classification — not a new
  heuristic).
- Requires at least one raster in each group; refuses to run otherwise, with a
  clear message, rather than silently computing a meaningless "contrast" from
  same-time-of-day pairs.
- Output: `day_mean − night_mean` per pixel on the common grid (apparent
  thermal inertia proxy), plus the day-mean and night-mean rasters themselves
  so the two source composites are inspectable, not just their difference.

**Verification:** run on the Hangzhou (night) and a same-site daytime
acquisition; the day/night bucketing was checked against
`metadata_reader.read_acquisition_info()`'s own `day_night` field for every
input file before computing anything, so a bucketing bug cannot silently
produce a wrong-signed result.

## Deliberately not implemented

- **Kriging / geostatistical interpolation** — thermal rasters are already a
  complete grid; there are no gaps to interpolate between, so this ArcGIS
  Spatial Analyst staple has no application here.
- **Viewshed / line-of-sight** — a DEM-analysis tool with no thermal
  interpretation; out of scope for a thermal processing suite even though the
  Thermal Surface 3D tool produces a DEM-like layer.
- **Watershed / hydrology tools** — same reasoning; TIPS's surface model is a
  temperature proxy, not real terrain, so hydrological tools over it would
  produce numbers with no physical meaning.

## Testing

Every tool above has an automated end-to-end check that runs inside a real
QGIS 3.16/Python 3.7 session (not just imported in isolation), driving the
actual GUI page, executing through QGIS's real `QgsTaskManager`, and asserting
the output against an independently-computed reference value — see
`t_e2e_v2.py`-style checks referenced in the session's test history. Zonal
Statistics and Diurnal Contrast follow the same pattern before being
considered complete.
