# Offline Emissivity Setup

TIPS never downloads anything while it runs. Land surface temperature needs a
surface emissivity, and emissivity comes from a library of files you download
**once**, on a machine that has internet, and then copy alongside the plugin.
After that the whole retrieval works on an air-gapped laptop.

Two libraries are supported. Which one you need depends on the band:

| Library | Wavelengths | Use it for |
|---|---|---|
| **CAMEL** (`CAM5K30EM`) | ten hinge points, 3.6–14.3 µm, **including 4.3 µm** | HotSat / SatVu mid-wave retrievals — **the default** |
| **ASTER GED** (`AG100.003`) | ASTER bands 10–14, 8–12 µm | long-wave sensors (Landsat TIRS, ECOSTRESS, MODIS) |

**Do not substitute one for the other.** ASTER GED describes the long-wave
window. A mid-wave instrument observes near 4.3 µm, where bare soil and sand are
markedly less emissive — around 0.92 rather than 0.97. At 300 K that difference
moves the retrieved surface temperature by roughly a degree, in the direction
that makes hot targets look cooler than they are. TIPS therefore offers CAMEL as
the emissivity source for mid-wave work and keeps ASTER GED available for
long-wave products only.

---

## 1. CAMEL — mid-wave emissivity at 4.3 µm

CAMEL is the Combined ASTER and MODIS Emissivity over Land climatology. It is
global, monthly, on a 0.05° grid, and gives emissivity at ten hinge
wavelengths; the second hinge is 4.3 µm, which is what TIPS reads.

### Where to get it

**NASA Earthdata Search** (needs a free Earthdata Login)

1. Go to <https://search.earthdata.nasa.gov>.
2. Search for `CAM5K30EM`.
3. Choose **CAMEL Monthly Global 0.05 Deg Emissivity V003** (LP DAAC).
4. Filter by the months you need, then **Download All** → *Direct Download*.

**LP DAAC Data Pool** (plain HTTPS directory listing, easiest to script)

```
https://e4ftl01.cr.usgs.gov/MEASURES/CAM5K30EM.003/
```

Each dated folder holds one month. A `.netrc` with your Earthdata credentials
lets `wget` fetch a whole year in one command:

```bash
wget -r -np -nH --cut-dirs=3 -A "*.nc" \
     --load-cookies ~/.urs_cookies --save-cookies ~/.urs_cookies \
     --keep-session-cookies \
     https://e4ftl01.cr.usgs.gov/MEASURES/CAM5K30EM.003/
```

**Google Earth Engine** — the asset is `NASA/CAMEL/EMISSIVITY/V003`. Export the
4.3 µm band to GeoTIFF over your area of interest and drop the file in the
library folder; TIFF is accepted alongside NetCDF/HDF5.

### How much to download

A single global monthly file is a few hundred megabytes. You do not need the
whole record:

- **Minimum:** the twelve months of any one year, ~2–4 GB. CAMEL is a
  climatology, so a month from a neighbouring year is a sound estimate for the
  same month in another year. TIPS uses that substitution automatically and
  says so in the output's provenance rather than hiding it.
- **Better:** the months that match your actual acquisitions, in their own
  years.

### Where to put it

```
<plugin folder>/data/emissivity/camel/
    CAM5K30EM_emis_2023_01_V003.nc
    CAM5K30EM_emis_2023_02_V003.nc
    ...
    CAM5K30EM_emis_2023_12_V003.nc
```

Any `.nc`, `.nc4`, `.h5`, `.hdf`, `.hdf5` or `.tif` file whose **name contains
the two-digit month** is accepted, so a slightly different naming scheme still
works. The year in the name is preferred but not required.

Point somewhere else by setting `TIPS_CAMEL`, or by typing the path into the
**CAMEL library** box on the Radiometric Conversion panel. The panel reports how
many files it found and which months they cover *before* you run anything.

---

## 2. ASTER GED — long-wave emissivity (8–12 µm)

Only for long-wave sensors. AG100 v003 is a 1°×1° tiled, 100 m product giving
mean emissivity for ASTER bands 10–14.

### Where to get it

**NASA Earthdata Search:** search `AG100` and choose *ASTER Global Emissivity
Dataset 100m V003*. Draw your area of interest, then Download All.

**LP DAAC Data Pool:**

```
https://e4ftl01.cr.usgs.gov/ASTT/AG100.003/2000.01.01/
```

**Google Earth Engine:** asset `NASA/ASTER_GED/AG100_003`.

### Where to put it

```
<plugin folder>/data/emissivity/aster_ged/
    AG100.v003.N32E054.0001.h5
    AG100.v003.N32E055.0001.h5
    AG100.v003.S26W051.0001.h5
    ...
```

Tiles are named by the **south-west corner** of the degree square:
`N32E054` covers 32°–33° N, 54°–55° E. Download only the tiles your scenes
touch — the global set is ~140 GB, whereas a city-scale area of interest is
usually one to four tiles at roughly 40 MB each.

Override the folder with `TIPS_ASTER_GED`.

`.h5` needs no extra software: QGIS ships GDAL with the HDF5 driver, so the
tiles are read directly. GeoTIFF conversions of the same tiles are also
accepted.

---

## 3. Checking the setup

Open **Radiometric Conversion**, choose a land surface temperature pathway, and
set **Emissivity source** to *CAMEL 4.3 µm library*. The line under the library
box states what was found:

- `12 file(s), months 01, 02, …` — ready.
- `No folder at that path` / `The folder is empty` — the download has not landed
  where the plugin is looking.

A run that cannot find its month refuses with a message naming the folder and
the months present; it never silently falls back to a guessed emissivity.

Where the climatology genuinely has no value — open water, for instance — the
typed emissivity fills the gap, and the coverage fraction is reported in the
status line and written into the output band description, so the product says
how it was made.

---

## 4. Moving the plugin to another machine

The libraries are plain files inside the plugin folder, so copying the plugin
copies the emissivity with it. Nothing re-downloads, nothing phones home, and
the retrieval produces identical numbers on the target machine.

If disk space is tight, carry only the months and tiles your scenes need; the
panel will tell the next analyst exactly what is missing if a scene falls
outside what you brought.
