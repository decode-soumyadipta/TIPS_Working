# Radiometric Conversion — Quick Guide

One panel, fifteen conversions, between the processing levels defined in the
mission's Advanced Processing Guide. This page says which conversion to pick,
what it needs, and what you get.

Everything runs offline. Parameters come from the product's own metadata
whenever they exist; anything missing is typed in, and every field shows which
of the two it was.

---

## 1. The levels

```
Primary (DN) ──G·DN+O──▶ TOA radiance ──atmosphere──▶ BOA radiance ──emissivity──▶ LST
                                              ▲                │
                                              └── Planck ──────┴──▶ Brightness temperature
```

| Level | What it is | Unit |
|---|---|---|
| **Primary (DN)** | raw counts as delivered | — |
| **TOA radiance** (L1C) | what reached the sensor | W m⁻² sr⁻¹ µm⁻¹ |
| **BOA radiance** (L2A) | what left the surface | W m⁻² sr⁻¹ µm⁻¹ |
| **Brightness temperature** | temperature a blackbody would need to emit that radiance | K |
| **LST** (L2B) | actual land surface temperature | K |

Brightness temperature is **not** surface temperature. Because no real surface
emits as a blackbody, it always reads low. The LST conversions are what correct
for that.

---

## 2. Choosing a conversion

Start from what you have.

### From a Primary (DN) product

| Conversion | Needs | Gives | Use it when |
|---|---|---|---|
| `Digital numbers to TOA radiance (L1C)` | gain, offset | TOA radiance | Sensor-level work; cross-calibration; feeding another atmospheric model. |
| `Digital numbers to BOA radiance (L2A)` | gain, offset, τ, L↑ | BOA radiance | You want surface radiance but will apply emissivity yourself. |
| `Digital numbers to brightness temperature` | gain, offset, τ, L↑ | K | Quick thermal map; relative comparisons; anomaly detection where absolute accuracy is secondary. |
| `Digital numbers to LST (L2B)` | gain, offset, τ, L↑, L↓τ, ε | K | Band-integrated absolute temperature over a broad passband. |
| **`Digital numbers to LST (mid-wave)`** | gain, offset, τ, L↑, L↓τ, ε | K | **The recommended full retrieval for this instrument.** Single-wavelength inversion at 4.35 µm, with reflected sunlight removed for daytime scenes. |

### From a brightness-temperature (SBT) product

| Conversion | Needs | Gives | Use it when |
|---|---|---|---|
| `Brightness temperature to BOA radiance` | nothing | W m⁻² sr⁻¹ µm⁻¹ | Back to radiance for radiative work. Needs no parameters at all. |
| `Brightness temperature to TOA radiance` | τ, L↑ | W m⁻² sr⁻¹ µm⁻¹ | Simulating what the sensor saw; comparing against a Primary product. |
| `Brightness temperature to LST (L2B)` | τ, L↓τ, ε | K | Band-integrated emissivity correction, with the atmosphere accounted for. |
| **`Brightness temperature to LST (mid-wave)`** | ε only | K | **The simplest correct upgrade of an SBT product.** One parameter, no atmospheric numbers needed. |

### From TOA radiance (a Frame Composite, or a TIPS output)

| Conversion | Needs | Gives | Use it when |
|---|---|---|---|
| `TOA radiance to BOA radiance (L2A)` | τ, L↑ | BOA radiance | Surface radiance from a composite. |
| `TOA radiance to surface brightness temperature` | τ, L↑ | K | A low-noise thermal map from all frames. |
| `TOA radiance to LST (L2B)` | τ, L↑, L↓τ, ε | K | Band-integrated land surface temperature. |
| **`TOA radiance to LST (mid-wave)`** | τ, L↑, L↓τ, ε | K | **The recommended retrieval from a composite.** |

A composite already carries τ, L↑ and L↓τ in its `metadata.json`, so only
emissivity is chosen.

### Utility conversions

| Conversion | Needs | Gives |
|---|---|---|
| `Radiance to brightness temperature` | nothing | K |
| `Brightness temperature to radiance` | nothing | W m⁻² sr⁻¹ µm⁻¹ |

Both use the band-integrated look-up table, so they are exact inverses of each
other.

---

## 3. The parameters

| Field | Symbol | Comes from | If missing |
|---|---|---|---|
| Radiometric gain | G | frame index CSV, `scale`, matched to **this frame** | Cannot be guessed; get the frame index. |
| Radiometric offset | O | frame index CSV, `offset` | As above. |
| Atmospheric transmission | τ | `metadata.json`, `atmospheric_model_transmission` | Type it; 0 < τ ≤ 1. Run a radiative transfer model or use a published value for the date and site. |
| Upwelling radiance | L↑ | `metadata.json`, `atmospheric_model_upwelling` | As above. |
| Downwelling radiance | L↓τ | `metadata.json`, `atmospheric_model_downwelling` | Already multiplied by transmission, exactly as the metadata supplies it. |
| Emissivity | ε | your choice of source — see below | Defaults to a typed value. |
| Spectral response | — | `metadata.json`, `filter` (day 4.2–5.0 µm, night 3.7–5.0 µm) | Choose the filter by hand. |
| Sun elevation | — | `metadata.json`, `view:sun_elevation` | Treated as night, i.e. no solar term. |

The panel writes each field's origin beside it — *from metadata* or *enter
value*. Metadata values are held at full precision even though the box shows a
rounded figure: gain needs about sixteen significant digits, and typing over the
box is the only thing that replaces the exact number.

---

## 4. Emissivity: three sources

| Source | What it does | When |
|---|---|---|
| **Constant value** | one figure for the whole scene | Uniform surface, or a first look. |
| **CAMEL 4.3 µm library** | per-pixel emissivity at the wavelength this instrument actually observes, from a local monthly climatology | **The scientifically correct default.** Requires the one-time download in `EMISSIVITY_SETUP.md`. |
| **Raster layer** | your own emissivity map, resampled onto the scene grid | You have a better local product, or an NDVI-derived map. |

CAMEL picks the monthly file matching the acquisition date. If that exact year
is absent, the same month from another year is used as a climatology — and the
substitution is stated in the status line and in the output's band description,
never hidden. Pixels the climatology does not cover fall back to the typed
value, and the coverage fraction is reported.

**Do not use ASTER GED for mid-wave work.** It reports emissivity for 8–12 µm.
At 4.3 µm bare soil and sand are around 0.92, not 0.97, and the difference moves
the retrieved temperature by roughly a degree — downward, exactly where it
matters for hot targets.

---

## 5. Day and night

Mid-wave is the band where sunlight and thermal emission overlap. In daylight,
part of what the sensor measures is reflected solar radiation, not emission from
a warm surface. Leaving it in makes the surface look hotter than it is.

The two mid-wave conversions handle this automatically:

- The panel reads `view:sun_elevation` and the filter name and states, above the
  Output row, whether the scene will be treated as **day** or **night**.
- For a daytime scene, the reflected-solar term `(1−ε)·(E_sun/π)·cos θ_z·τ` is
  subtracted before the Planck inversion.
- For a night scene, no solar term is applied.
- With no illumination information at all, night is assumed, and the panel says
  so rather than guessing silently.

The illumination handling is written into the output band description, so the
product records how it was made.

---

## 6. Where the result lands on the map

Primary frames are delivered as **raw sensor frames**: no geotransform, only a
sensor model (rational polynomial coefficients) relating pixel to ground. QGIS
therefore reports *"Layer has no coordinate reference system set"* for a frame
and for anything made from it.

The panel handles this automatically — there is nothing to tick:

| Source | What happens |
|---|---|
| Raw sensor frame with a sensor model | The model is applied and the result is written in EPSG:4326, on the footprint the product's own metadata declares. |
| Already georeferenced (an SBT product, a composite, an earlier TIPS output) | Nothing is warped: grid, geotransform and CRS are kept exactly. |
| Neither | Nothing can place it. The values are still correct, and the status line says the product will not be mappable. |

The footprint is not stretched across a bounding box — a frame is rotated and
distorted with respect to north — the sensor model is evaluated properly, at the
scene's reference height.

## 7. Output: one folder per product, with its metadata

Every conversion writes a **folder named like the product**, holding the
GeoTIFF and a `metadata.json`:

```
Radiometric_Conversion_Output/<date>/
    BT_20260819_054925_HS2_PRM_0001/
        BT_20260819_054925_HS2_PRM_0001.tif
        metadata.json
```

`metadata.json` uses the mission's own field names — `satvu:filter`,
`satvu:atmospheric_model_transmission`, `…_upwelling`, `…_downwelling`,
`view:sun_elevation`, `proj:epsg`, `gsd`, `platform`, `datetime` — so any tool
that reads a vendor product reads this one too. A `tips:` block records how the
product was made: the conversion, source and target levels, unit, spectral
response, emissivity source, gain and offset, whether it was placed on the
ground, the source image and the time of processing.

**Chaining works with nothing typed.** Load a product TIPS made and choose a
further conversion: the filter, the atmospheric terms and the illumination are
read back from its `metadata.json`. Converting a brightness temperature back to
radiance, for example, no longer asks which filter was used.

Values are computed in double precision and written as float32; NoData stays
NaN and is never replaced by a made-up number.

## 8. Only the conversions that apply

The panel reads what the image *is* and lists only the conversions that start
from it:

| The image is | Listed |
|---|---|
| A Primary frame (DN) | the five `Digital numbers to …` conversions |
| A brightness temperature (delivered SBT, or a TIPS output) | the `Brightness temperature to …` conversions |
| TOA radiance (a Frame Composite, or a TIPS output) | the `TOA radiance to …` conversions |
| Unknown | everything |

The level is taken only when the metadata names **this very file**: a file
saved beside a product (say `…_SBT_Celsius.tif`) shares its name but not its
units, so for it every conversion is offered rather than guessed. Likewise only
the parameters the chosen conversion needs are shown; emissivity appears only
for a temperature retrieval, the CAMEL folder only when CAMEL is chosen, and the
day/night line only for the mid-wave retrievals.

## 9. A typical session

1. For the best result from a Primary acquisition, first run **Frame
   Composite** (see `FRAME_COMPOSITE.md`) — one calibrated, orthorectified image
   from all the frames, with most of the noise removed.
2. Load the composite (or a single frame) here. The metadata line names the
   file read and what it found; the conversion list shows only what applies.
3. Pick the conversion — for temperature, **TOA radiance to LST (mid-wave)** or
   **… to surface brightness temperature**.
4. For LST, set **Emissivity source** (CAMEL 4.3 µm if downloaded).
5. Run. The output lands in its own folder with its `metadata.json`, ready for
   the next step.

Nothing in that sequence touches the network.
