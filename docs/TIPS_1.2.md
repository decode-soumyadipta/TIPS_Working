# TIPS 1.2 · Thermal workflows

## Work from the measured range

Use Colour Ramp with Full Range. A percentile or custom stretch changes the display. Use the data limits shown by the calculator for thresholds. A resampled grid may legitimately have different extrema, especially after averaging. Raster Info reads full-resolution pixels and caches statistics for local GeoTIFFs. The first scan of a large image can take time.

Use the original single band for analysis. Export RGB view saves colours. Adaptive Contrast writes a separate display index. Its CLAHE and local standardization outputs have no temperature units. Noise Reduction writes filtered values in the source units. Compare guided and median results with the source before interpreting small hotspots.

## From the power-plant dataset table

Load a georeferenced single-band file in QGIS, then choose Calibration & Alignment → Open Thermal Data. Extract and geolocate HDF subdatasets before use. Match the product and version to its metadata. Apply a cloud mask before analysis when QA is absent.

| Input | Conversion to kelvin | Optional QA |
| --- | --- | --- |
| [Landsat C2 Level 2 ST](https://www.usgs.gov/landsat-missions/landsat-collection-2-surface-temperature) | Original ST DN × 0.00341802 + 149, zero excluded | QA_PIXEL bits 0–5 clear |
| [MODIS MOD11A1](https://developers.google.com/earth-engine/datasets/catalog/MODIS_061_MOD11A1) | Day or night DN × 0.02, valid from 7500 | Corresponding QC bits 0–1 equal zero |
| [ECOSTRESS L2 LSTE V1](https://lpdaac.usgs.gov/documents/299/ECO2_ASD_V1.pdf) | Geolocated packed LST × 0.02, zero excluded | Screen before import |
| Decoded Kelvin | Physical Kelvin including embedded scale and offset | Screen before import |
| Other packed LST | Enter valid DN range, scale and offset from product metadata | Screen before import |

Use the last two modes for compatible surface-temperature layers such as ASTER or VIIRS LST. Fire detections, Nightfire, SWIR, commercial imagery and uncalibrated TIR radiance cannot be interpreted as LST directly. This is an offline processor. It does not download scenes.

## AOI emissivity correction

Select brightness temperature, confirm K or °C, and enter effective wavelength in micrometres from the sensor documentation. Draw a polygon and right-click to finish, or select polygons in the active vector layer. Enter measured band emissivity where available. The supplied material values are approximate longwave examples. Presets can be saved or deleted.

The estimate inverts monochromatic Planck radiance divided by emissivity, assuming unit atmospheric transmission and negligible reflected or path radiance. Wavelength, surface condition and atmosphere matter. Avoid applying it to an existing LST product. Pixels outside the area are NoData.

## Annotated maps

Use Draw Features to add text. Drag a label and release to update it. The output folder contains session snapshots under .tips, including GeoJSON labels and JSON picks. Reopening Pick Pixel Values starts fresh. Export all drawing layers for reuse.

In Export Map Report, choose Add view for each page. Select a page to change its title, subtitle and notes. Choose Update map to replace the selected map after a drawing change. Drag rows to reorder pages. Export the PDF before closing QGIS. Page snapshots are temporary. The colour scale describes the top continuous pseudocolour ramp. Edge labels are geographic samples, and the distance scale and north arrow are computed at the map centre.

Quick Tools → Draw Thermal Profile shares the Activity Mask threshold selector. In Thermal Surface 3D drag to orbit, use Shift-drag or right-drag to pan, scroll to zoom and double-click to reset.
