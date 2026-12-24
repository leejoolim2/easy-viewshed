# Easy Viewshed: quick start

**Question:** how much can be seen from a place, and does a higher floor change it?

**You need:** QGIS 4.0 or later, `easy_viewshed-<version>.zip`, and an elevation raster (DEM). No internet is needed.

**Install (once):** Plugins > Manage and Install Plugins > Install from ZIP > choose the file > Install Plugin.

![Window and result](images/easy_viewshed.png)

1. **Save your QGIS project first.** Results are stored next to it.
2. Drag your elevation file (.tif) onto the map. Click the eye-and-hill button; the window opens over the map. Choose your **elevation raster** and its type. If you do not know, leave *Not sure*.
3. Press **Place observers on map** and click the place. Drag to move it, right-click to delete it.
4. In the table, type the **eye heights**, separated by commas. 1.6 is a standing person. With 3 m floors, floor n = 1.6 + 3 x (n - 1): floors 1, 5 and 15 are `1.6, 13.6, 43.6`.
5. Optional: press **Add a target**, choose *Sea*, *Park*, *Mountain* ... and its layer.
6. Set the **radius** and press **Run**. Tick *Also create a PDF report* if you need one.
7. Read the table in the **Results** tab. *Sea visible (%)* is the share of the sea; *All visible (%)* is land and water together.
8. Read the map: yellow = seen from few heights or observers, dark red = seen from many, no colour = not visible or outside the radius.

**No sea layer?** If the sea is exactly 0 in your raster, use Raster > Raster Calculator with `"your_dem@1" = 0` and choose the result as target. Check it on the map: low land can also be 0.

**Before you write your conclusion, answer these:**

- Does my raster include buildings and trees? What would change if it did not?
- Why this radius? Would 3 km or 10 km change the answer? Untick *Replace previous results* (under *More options*) first.
- Percent of what? Look at *in radius (km²)* before you compare two places.

| Message | What to do |
|---|---|
| Observers are outside the raster | Check that the point is on the raster and that its Ground value is a number |
| The area is too large | Reduce the radius |
| It looks like a mask, not elevation | You chose the sea layer as elevation. Choose the DEM |
| Results are TEMPORARY | Save the project and press Run again |
| More than two different values | The target raster is probably the wrong layer |

The **Help** button in the window has the full guide.

Map data in the screenshot: produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved. Contains modified Copernicus Sentinel data 2026.
