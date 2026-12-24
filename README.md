# Easy Viewshed

A QGIS plugin for asking **what can be seen from here, and from how high?** in one window.

Click observers on the map, give each one one or more eye heights, choose an elevation raster and press **Run**. If you want to know how much of the sea, a park or a mountain is visible, add it as a target.

![Easy Viewshed window and result](docs/images/easy_viewshed.png)

## What you get from one run

- one viewshed raster for every observer and eye height (1 = visible, 0 = not visible)
- an overlap map: how many eye heights or observers see each cell
- a table with visible area (km²) and share (%), also saved as `results.csv`
- for each target (sea, park, mountain, river or lake, landmark, other): visible area, visible share and total area within the radius
- an optional one-page PDF report with maps, table, settings and limitations
- `run_log.json` with every setting, so that the run can be repeated

## Requirements

- QGIS 4.0 or later. Tested on Windows with QGIS 4.0.3 and 4.4.0. Not tested on QGIS 3, macOS or Linux.
- No extra Python packages and no internet connection.

## Install

1. Download `easy_viewshed-<version>.zip` from [Releases](https://github.com/leejoolim2/easy-viewshed/releases). Do not unzip it, and do not use the green *Code > Download ZIP* button.
2. In QGIS: **Plugins > Manage and Install Plugins... > Install from ZIP**.
3. Choose the file and press **Install Plugin**.
4. Click the eye-and-hill button in the toolbar, or **Raster > Easy Viewshed**.

## Use

Press **Help** in the window for instructions inside QGIS. A one-page guide for students is in [docs/QUICK_START.md](docs/QUICK_START.md) ([PDF](docs/QUICK_START.pdf)).

1. **Elevation.** Choose the elevation raster and choose its type: bare ground, or also buildings and trees.
2. **Observers.** Press *Place observers on map* and click. Drag to move, right-click to delete. To compare floors, type several eye heights: `1.6, 13.6, 43.6`.
3. **Target (optional).** Press *Add a target*, choose a type and a layer. A polygon layer counts the area inside the polygons; *Selected features only* picks, for example, one mountain from a layer with many. A raster layer counts all cells that are not 0 and not NoData. Up to six targets; each is calculated separately, so they may overlap.
4. **Analysis.** Set the radius and press **Run**.

Results are saved in `easy_viewshed_results` next to the project file, or in the folder you choose. **If the project has not been saved, results go to a temporary folder and may be deleted.** With *Replace previous results* ticked, a new run deletes the layers and files of the previous run from the same session, except runs with a PDF report.

## Read this before you trust a number

- **The elevation raster decides the answer.** A bare-ground model ignores buildings and trees. A 30 m surface model smooths single buildings away.
- **Compare like with like.** Only compare results that use the same raster, radius and settings.
- **Percentages have a base.** *All visible (%)* is the share of cells within the radius that have an elevation value. A target percentage is the share of that target's own cells within the radius.
- **Areas are measured on the map plane**, not along slopes. A steep mountainside looks larger to the eye than its map area suggests.
- **Other programs give slightly different results**, because they draw the lines of sight differently. See [docs/VALIDATION.md](docs/VALIDATION.md).
- Rasters in degrees or Web Mercator are converted to UTM for the calculation. The original file is not changed.
- One run is limited to 25 million cells. If you reach the limit, reduce the radius or run distant observers separately.

## Related tools

Visibility Analysis (intervisibility, visibility index), LoS Tools (lines of sight, horizons) and GRASS `r.viewshed` cover questions that this plugin does not.

## Tests

```
"C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests\test_engine.py
```

Build the ZIP with `python scripts/build_zip.py`.

## About

This plugin was written with Claude (Anthropic), an AI coding assistant, under the direction of Joolim Lee, who defined the requirements. Results were checked against analytical test cases and an independent line-of-sight calculation; see [docs/VALIDATION.md](docs/VALIDATION.md).

Map data in the screenshot: produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved. Contains modified Copernicus Sentinel data 2026.

Questions and problems: please open an [issue](https://github.com/leejoolim2/easy-viewshed/issues).

## Licence

GPL-2.0-or-later. See [LICENSE](LICENSE).
