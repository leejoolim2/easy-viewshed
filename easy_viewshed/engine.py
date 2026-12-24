# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Joolim Lee
"""Viewshed calculation. Uses only GDAL and numpy, independent of the QGIS interface."""
import math
import os

import numpy as np
from osgeo import gdal, ogr, osr

MAX_CELLS = 25_000_000  # keeps memory use reasonable on an 8 GB laptop
OUT = 255  # outside the radius, or no elevation value
# 1 - refraction coefficient (1/7), the default of gdal_viewshed for Earth.
CURVATURE = 0.85714


class ViewshedError(Exception):
    """The code selects the message shown in the panel."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code} {detail}".strip())
        self.code = code
        self.detail = detail


def _open(path, code):
    try:
        ds = gdal.Open(path)
    except RuntimeError:
        ds = None
    if ds is None:
        raise ViewshedError(code, path)
    return ds


def method_name():
    return f"GDAL {gdal.__version__} viewshed (Edge mode)"


def _srs(wkt):
    s = osr.SpatialReference()
    if not wkt or s.ImportFromWkt(wkt) != 0:
        raise ViewshedError("no_crs")
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def _is_mercator(srs):
    return (srs.GetAttrValue("PROJECTION") or "").lower().startswith(
        ("mercator", "popular_visualisation")) or srs.GetAuthorityCode(None) == "3857"


def _is_metric(srs):
    """True if map distances are metres. Web Mercator is excluded because it stretches distances."""
    return bool(srs.IsProjected()) and abs(srs.GetLinearUnits() - 1) < 1e-6 and not _is_mercator(srs)


def _utm(lon, lat):
    s = osr.SpatialReference()
    zone = min(60, max(1, int((lon + 180) // 6) + 1))
    s.ImportFromEPSG((32600 if lat >= 0 else 32700) + zone)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def _load(dem_path, dem_wkt, points, pts_wkt, radius, band):
    src = _open(dem_path, "open_dem")
    s_dem, s_pts = _srs(dem_wkt), _srs(pts_wkt)
    gt = src.GetGeoTransform()
    nodata = src.GetRasterBand(band).GetNoDataValue()

    if _is_metric(s_dem):
        work = s_dem
    else:
        wgs = osr.SpatialReference()
        wgs.ImportFromEPSG(4326)
        wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        t = osr.CoordinateTransformation(s_pts, wgs)
        ll = [t.TransformPoint(p["x"], p["y"]) for p in points]
        lon = sum(q[0] for q in ll) / len(ll)
        lat = sum(q[1] for q in ll) / len(ll)
        work = _utm(lon, lat)

    t = osr.CoordinateTransformation(s_pts, work)
    xy = [t.TransformPoint(p["x"], p["y"])[:2] for p in points]
    x0, x1 = min(q[0] for q in xy) - radius, max(q[0] for q in xy) + radius
    y0, y1 = min(q[1] for q in xy) - radius, max(q[1] for q in xy) + radius

    plain = work is s_dem and gt[2] == 0 and gt[4] == 0 and gt[5] < 0
    if plain:
        # Cut the original grid; values are not resampled.
        c0 = max(0, int(math.floor((x0 - gt[0]) / gt[1])))
        c1 = min(src.RasterXSize, int(math.ceil((x1 - gt[0]) / gt[1])))
        r0 = max(0, int(math.floor((y1 - gt[3]) / gt[5])))
        r1 = min(src.RasterYSize, int(math.ceil((y0 - gt[3]) / gt[5])))
        if c1 <= c0 or r1 <= r0:
            raise ViewshedError("outside")
        if (c1 - c0) * (r1 - r0) > MAX_CELLS:
            raise ViewshedError("too_big")
        ds = gdal.Translate("", src, format="MEM", bandList=[band], unscale=True,
                            outputType=gdal.GDT_Float32, srcWin=[c0, r0, c1 - c0, r1 - r0])
        res = gt[1]
    else:
        if s_dem.IsGeographic():
            res = abs(gt[5]) * 111320.0
        else:
            res = math.hypot(gt[4], gt[5]) * s_dem.GetLinearUnits()
            if _is_mercator(s_dem):
                res *= math.cos(math.radians(lat))
        if ((x1 - x0) / res) * ((y1 - y0) / res) > MAX_CELLS:
            raise ViewshedError("too_big")
        nodata = -9999.0
        one = gdal.Translate("", src, format="VRT", bandList=[band], unscale=True,
                             outputType=gdal.GDT_Float32)
        ds = gdal.Warp("", one, format="MEM", srcSRS=s_dem.ExportToWkt(), dstSRS=work.ExportToWkt(),
                       outputBounds=[x0, y0, x1, y1], xRes=res, yRes=res,
                       resampleAlg="bilinear", dstNodata=nodata, outputType=gdal.GDT_Float32)
    if ds is None:
        raise ViewshedError("open_dem", gdal.GetLastErrorMsg())

    arr = ds.GetRasterBand(1).ReadAsArray()
    valid = np.isfinite(arr)
    if nodata is not None and not math.isnan(nodata):
        valid &= ~np.isclose(arr, nodata, rtol=1e-6, atol=0)
    if not valid.any():
        raise ViewshedError("outside")
    # Cells without a value must not block the view: use the lowest value, exclude them from results.
    arr[~valid] = arr[valid].min()
    mem = gdal.GetDriverByName("MEM").Create("", ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Float32)
    mem.SetGeoTransform(ds.GetGeoTransform())
    mem.SetProjection(work.ExportToWkt())
    mem.GetRasterBand(1).WriteArray(arr)
    return mem, arr, valid, xy, work.ExportToWkt(), not plain


def _save(path, arr, gt, wkt, dtype, nodata):
    ds = gdal.GetDriverByName("GTiff").Create(path, arr.shape[1], arr.shape[0], 1, dtype,
                                              ["COMPRESS=DEFLATE", "TILED=YES"])
    if ds is None:
        raise ViewshedError("write", path)
    ds.SetGeoTransform(gt)
    ds.SetProjection(wkt)
    ds.GetRasterBand(1).SetNoDataValue(nodata)
    ds.GetRasterBand(1).WriteArray(arr)
    ds.FlushCache()


def _target_mask(target, dem, wkt):
    """Return (boolean mask on the DEM grid, number of distinct raster values).

    target: {"wkt", "geoms": [WKB, ...]} for polygons (a cell belongs to the target if its
    centre is inside) or {"wkt", "path", "band"} for a raster (every value other than 0 and
    NoData belongs to the target).
    """
    gt, cols, rows = dem.GetGeoTransform(), dem.RasterXSize, dem.RasterYSize
    if "geoms" in target:
        srs = _srs(wkt)
        tr = osr.CoordinateTransformation(_srs(target["wkt"]), srs)
        try:
            vec = gdal.GetDriverByName("MEM").Create("", 0, 0, 0, gdal.GDT_Unknown)
            lyr = vec.CreateLayer("t", srs, ogr.wkbUnknown)
        except (AttributeError, RuntimeError):
            vec = ogr.GetDriverByName("Memory").CreateDataSource("t")
            lyr = vec.CreateLayer("t", srs, ogr.wkbUnknown)
        for wkb in target["geoms"]:
            g = ogr.CreateGeometryFromWkb(wkb)
            if g is None or g.Transform(tr) != 0:
                raise ViewshedError("target")
            f = ogr.Feature(lyr.GetLayerDefn())
            f.SetGeometry(g)
            lyr.CreateFeature(f)
        out = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, gdal.GDT_Byte)
        out.SetGeoTransform(gt)
        out.SetProjection(wkt)
        gdal.RasterizeLayer(out, [1], lyr, burn_values=[1])
        return out.GetRasterBand(1).ReadAsArray() == 1, 2

    src = _open(target["path"], "target")
    fill = -1.0e30
    one = gdal.Translate("", src, format="VRT", bandList=[target.get("band", 1)],
                         outputType=gdal.GDT_Float64)
    bounds = [gt[0], gt[3] + rows * gt[5], gt[0] + cols * gt[1], gt[3]]
    ds = gdal.Warp("", one, format="MEM", srcSRS=_srs(target["wkt"]).ExportToWkt(), dstSRS=wkt,
                   outputBounds=bounds, width=cols, height=rows, resampleAlg="near",
                   dstNodata=fill, outputType=gdal.GDT_Float64)
    if ds is None:
        raise ViewshedError("target", gdal.GetLastErrorMsg())
    a = ds.GetRasterBand(1).ReadAsArray()
    has = np.isfinite(a) & (a != fill)
    return has & (a != 0), len(np.unique(a[has]))


def run(dem_path, dem_wkt, points, pts_wkt, radius, target_height, curvature,
        out_dir, band=1, targets=None, progress=None, cancelled=None):
    """Calculate one viewshed per entry of points: [{name, x, y, height}].

    All rows of one run share the same grid, radius, method and settings, so they can be
    compared with each other. targets is a list of dicts for _target_mask() with an extra
    "file" key used in file names; each target is evaluated on its own, so they may overlap.
    Returns None if cancelled.
    """
    if not points:
        raise ViewshedError("no_points")
    dem, elev, valid, xy, wkt, reproj = _load(dem_path, dem_wkt, points, pts_wkt, radius, band)
    gt = dem.GetGeoTransform()
    rows, cols = elev.shape
    cell_km2 = abs(gt[1] * gt[5]) / 1e6
    warnings = []
    masks = []
    for k, target in enumerate(targets or []):
        mask, distinct = _target_mask(target, dem, wkt)
        masks.append(mask)
        if distinct > 2:
            warnings.append(("target_values", k))
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as e:
        raise ViewshedError("write", str(e)) from e
    many = len(points) > 1
    total = np.zeros(elev.shape, np.uint16) if many else None
    covered = np.zeros(elev.shape, bool) if many else None
    results, done = [], 0

    for i, (p, (x, y)) in enumerate(zip(points, xy)):
        if cancelled and cancelled():
            return None
        r = {"index": i, "name": p["name"], "x": x, "y": y, "height": p["height"], "path": None}
        results.append(r)
        c, w = int((x - gt[0]) // gt[1]), int((y - gt[3]) // gt[5])
        if not (0 <= c < cols and 0 <= w < rows) or not valid[w, c]:
            r["error"] = "outside"
            continue
        r["ground"] = float(elev[w, c])
        vs = gdal.ViewshedGenerate(
            dem.GetRasterBand(1), "MEM", "", [], x, y, float(p["height"]), float(target_height),
            1, 0, OUT, -1, CURVATURE if curvature else 0.0, gdal.GVM_Edge, float(radius))
        if vs is None:
            raise ViewshedError("engine", gdal.GetLastErrorMsg())
        a = vs.GetRasterBand(1).ReadAsArray().astype(np.uint8)
        g = vs.GetGeoTransform()
        oc, ow = int(round((g[0] - gt[0]) / gt[1])), int(round((g[3] - gt[3]) / gt[5]))
        win = (slice(ow, ow + a.shape[0]), slice(oc, oc + a.shape[1]))
        in_radius = a != OUT
        a[~valid[win]] = OUT
        seen, inside = a == 1, a != OUT
        n_seen, n_inside = int(seen.sum()), int(inside.sum())
        r["visible_km2"] = n_seen * cell_km2
        r["analysed_km2"] = n_inside * cell_km2
        r["percent"] = 100.0 * n_seen / n_inside if n_inside else 0.0
        r["path"] = os.path.join(out_dir, f"viewshed_{i + 1:03d}.tif")
        _save(r["path"], a, g, wkt, gdal.GDT_Byte, OUT)
        if n_inside * cell_km2 < 0.98 * math.pi * (radius / 1000.0) ** 2:
            warnings.append(("coverage", -1))

        r["targets"] = []
        for k, mask in enumerate(masks):
            t_all = mask[win] & in_radius
            t = t_all & inside
            n_t, n_tv = int(t.sum()), int((t & seen).sum())
            path = os.path.join(out_dir, f"visible_{targets[k]['file']}_{i + 1:03d}.tif")
            r["targets"].append({
                "km2": n_t * cell_km2, "visible_km2": n_tv * cell_km2,
                "percent": 100.0 * n_tv / n_t if n_t else None, "path": path})
            b = np.full(a.shape, OUT, np.uint8)
            b[t] = 0
            b[t & seen] = 1
            _save(path, b, g, wkt, gdal.GDT_Byte, OUT)
            n_all = int(t_all.sum())
            if n_all - n_t > 0.1 * n_all:
                warnings.append(("target_nodata", k))
            if n_t == 0:
                warnings.append(("target_none", k))
            elif n_t < 100:
                warnings.append(("target_small", k))

        done += 1
        if many:
            total[win] += seen
            covered[win] |= inside
        if progress:
            progress(100.0 * (i + 1) / len(points))

    if not done:
        raise ViewshedError("outside")
    overlap = None
    if done > 1:
        total[~covered] = 65535
        overlap = os.path.join(out_dir, "overlap.tif")
        _save(overlap, total, gt, wkt, gdal.GDT_UInt16, 65535)
    return {"points": results, "overlap": overlap, "count": done, "wkt": wkt, "reprojected": reproj,
            "cell": (abs(gt[1]), abs(gt[5])), "warnings": sorted(set(warnings)),
            "method": method_name()}
