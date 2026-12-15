# Frame Composite — Quick Guide

Turns a HotSat **Primary** acquisition (up to 25 frames per second, raw sensor
geometry) into **one calibrated, orthorectified image** with most of the noise
removed — the "single stacked frame" the mission's SBT product is built from,
made here from the Primary delivery, fully offline.

Use it first; then convert the composite to temperature in **Radiometric
Conversion**.

---

## What it does, and what it measured on real data

On a real 25-frame HotSat-2 night acquisition (19 Aug 2026, 05:49 UTC):

| | one frame | composite |
|---|---|---|
| random noise | 42 mK | 7.4 mK |
| detector fixed pattern | 213 mK | 36 mK left (96% removed) |
| **total** | **≈217 mK** | **37 mK — about 6× lower** |
| frames used | — | 25 of 25 |
| geolocation, 25 sensor models agree to | — | 0.4 m |
| run time (this laptop) | — | about 2½ minutes |

Two kinds of noise are in every frame:

- **Random noise** changes from frame to frame; averaging N frames divides it
  by about √N.
- **The detector's fixed pattern** — a small constant offset per detector
  pixel — was five times larger, and averaging cannot touch it because it is
  identical in every frame. But the scene drifts across the detector during the
  burst (1.3 px on this acquisition), so the two can be told apart: the pattern
  is measured from the frames themselves and subtracted.

The noise figures in the status line and `metadata.json` are the **total**,
pattern included. On synthetic data with a known answer the reported total
matched the actual error to within about 15%.

## The panel

| Control | Default | What it is for |
|---|---|---|
| **Acquisition** | filled from the selected frame | The Primary folder, its frames folder or archive, or any one frame — the rest are found from the frame index. |
| **Combine by** | Robust mean | Drops single-frame outliers (a glint, a missed bad pixel) and averages the rest. *Median* is more conservative and about 25% noisier. |
| **Remove the detector's fixed pattern** | on | Leave on. Off only to compare. |
| **Terrain model** | none | Optional DEM for rugged terrain. Without one the scene's reference height is used — exact on flat ground. Sea-level heights (SRTM, Copernicus) are put on the ellipsoid automatically with the bundled EGM96 geoid. |
| **Pixel size** | Native | The native ground sampling (≈3.6 m). A smaller value only interpolates — see *Limits*. |
| **Output** | automatic | A folder named like the product. |

The line under **Acquisition** summarises the burst: frame count, filter, time
span and integration time.

## What happens, in order

1. **Calibrate each frame** with its own gain and offset from the frame index
   (never combined in raw counts).
2. **Mask each frame** with its own usable-data mask, zero counts and the
   outermost detector ring.
3. **Register the frames by image content** — affine least squares on
   low-passed images, to about 1/1000 of a pixel. The frames' own sensor
   models are not used for relative alignment: they disagree with the image
   content by up to a pixel.
4. **Screen**: a frame smeared during its exposure, or unusually noisy, is left
   out and the reason recorded.
5. **Measure and remove the fixed pattern** (per spatial frequency, exact
   Fourier shifts; masked pixels are imputed from the model so a mask over a
   bright target cannot bleed into the pattern).
6. **Locate the scene** from all accepted frames' sensor models — their mean.
7. **Stack onto a north-up UTM grid**: each output pixel is traced into every
   frame and sampled once, so small hot targets are not softened by repeated
   interpolation. The robust mean rejects only single-frame transients; genuine
   sharp targets are kept.
8. **Correct** the few pixels no frame measured, and flag them.

## Output

```
Frame_Composite_Output/<date>/COMPOSITE_<acquisition>/
    COMPOSITE_<acquisition>.tif           TOA radiance, W m-2 sr-1 um-1, UTM
    COMPOSITE_<acquisition>_quality.tif   band 1: frames used per pixel (0 = corrected)
                                          band 2: standard error of the radiance
    metadata.json
```

`metadata.json` uses the mission's field names (`satvu:filter`, the three
`satvu:atmospheric_model_…` terms, `view:sun_elevation`, `proj:epsg`, `gsd`,
`platform`, `datetime`, `bbox`), so **Radiometric Conversion** recognises the
composite as TOA radiance and fills in every parameter itself. The
`tips:stacking` block records everything: every frame's calibration, measured
shift, noise, sharpness and whether it was used; the pattern's level and how
much was removed; the registration method and precision; the geolocation
consistency and height model.

## Limits, stated plainly

- **Resolution is not improved beyond the native sampling.** A real gain needs
  frames that sample the ground at many different sub-pixel positions *in both
  directions*; a burst drifts along one direction only. The measured drift is in
  the metadata.
- **About 4% of the fixed pattern cannot be separated from the scene** — the
  part that barely varies along the drift direction. It remains as faint
  streaks parallel to the detector rows, visible in flat areas at a tight
  contrast stretch, and is included in the reported total noise.
- **Absolute geolocation** is set by the mission's sensor models (specified as
  30 m CE90 for the delivered product). The composite averages 25 of them, and
  on real data they agreed with each other to 0.4 m; an independent single-frame
  GDAL orthorectification landed within 0.33 m of the composite.
- **Isolated hot pixels are not removed** unless the delivered usable-data mask
  flags them. An algorithm that erased isolated bright pixels would also erase
  real small fires and flares.
- If a burst barely drifts (under 0.25 px), the pattern cannot be separated;
  the composite still removes random noise and the status says so.
