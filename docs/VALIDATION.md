# Validation

Date: 24 December 2026. Plugin 0.9.0 (the calculation has not changed up to 1.0.0), GDAL viewshed engine in Edge mode.

## 1. Terrain with a known answer

`tests/test_engine.py` checks flat ground (everything visible), a wall that casts a shadow of known length, an even slope, targets of known area, missing data and a raster in degrees. All tests pass in QGIS 4.0.3 and 4.4.0.

## 2. Comparison with an independent line-of-sight calculation

`tests/reference_los.py` draws a straight line from the observer to every cell and interpolates the surface wherever the line crosses the grid. It shares no code with the plugin engine. On nine artificial hill landscapes the automated test requires at least 95 % of cells to agree.

On real terrain (Ha Long Bay, Viet Nam; Copernicus 30 m surface model; one site; radius 5 km; earth curvature off):

| Eye height | Cells that agree with the reference | Visible sea: reference | Visible sea: plugin | Visible sea: GRASS r.viewshed |
|---|---|---|---|---|
| 1.6 m | 99.1 % | 44.5 % | 43.5 % | 40.4 % |
| 13.6 m | 98.6 % | 50.5 % | 49.7 % | 50.4 % |
| 43.6 m | 97.8 % | 57.6 % | 55.4 % | 57.6 % |

At 1.6 m the plugin is closer to the reference; at 13.6 m and 43.6 m GRASS is closer. This is one site, so it is not a general ranking of the programs.

## 3. Why do programs differ?

A line of sight rarely passes exactly through cell centres. Each program uses its own rule to estimate the surface height between centres. Near the edge of a shadow, a few centimetres decide whether a cell counts as visible. Differences of a few percentage points between programs are therefore normal. Do not mix programs in one comparison.

## 4. Same result in both QGIS versions

With the default settings (earth curvature and refraction on), QGIS 4.0.3 and 4.4.0 gave the same table for this site: visible sea 43.2, 49.6 and 55.3 %.

## Not tested

QGIS 3, macOS, Linux, very large rasters, and comparison with photographs on site.

Map data in the screenshot: produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved. Contains modified Copernicus Sentinel data 2026.
