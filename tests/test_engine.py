# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Joolim Lee
r"""Engine tests on made-up terrain. No data files and no QGIS window are needed.

Run with the Python that comes with QGIS, for example on Windows:
    "C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests\test_engine.py
"""
import importlib.util
import os
import sys
import tempfile
import unittest

import numpy as np
from osgeo import gdal, ogr, osr

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location(
    "engine", os.path.join(HERE, "..", "easy_viewshed", "engine.py"))
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)
from reference_los import visible  # noqa: E402

gdal.UseExceptions()
X0, Y0, CELL = 500000.0, 1280000.0, 10.0


def wkt(epsg):
    s = osr.SpatialReference()
    s.ImportFromEPSG(epsg)
    return s.ExportToWkt()


UTM = wkt(32648)


def save(path, a, nodata=None):
    ds = gdal.GetDriverByName("GTiff").Create(path, a.shape[1], a.shape[0], 1, gdal.GDT_Float32)
    ds.SetGeoTransform((X0, CELL, 0, Y0, 0, -CELL))
    ds.SetProjection(UTM)
    if nodata is not None:
        ds.GetRasterBand(1).SetNoDataValue(nodata)
    ds.GetRasterBand(1).WriteArray(a)
    ds = None
    return path


def at(row, col, h, name="A"):
    return {"name": name, "x": X0 + (col + .5) * CELL, "y": Y0 - (row + .5) * CELL, "height": h}


def read(path):
    ds = gdal.Open(path)
    return ds.ReadAsArray()


def hills(n=201, seed=1):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:n, 0:n]
    z = np.zeros((n, n))
    for _ in range(25):
        r, c, s, h = rng.uniform(0, n), rng.uniform(0, n), rng.uniform(6, 25), rng.uniform(5, 60)
        z += h * np.exp(-((yy - r) ** 2 + (xx - c) ** 2) / (2 * s * s))
    return z


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = os.path.join(self.tmp.name, "kết quả ភ្នំពេញ")  # spaces and non-ASCII on purpose
        os.makedirs(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def run_it(self, a, pts, radius=900, nodata=None, **kw):
        dem = save(os.path.join(self.dir, "dem.tif"), a, nodata)
        return engine.run(dem, UTM, pts, UTM, radius, 0, False, os.path.join(self.dir, "out"), **kw)

    def test_flat_ground_is_fully_visible(self):
        r = self.run_it(np.zeros((201, 201)), [at(100, 100, 1.6)])["points"][0]
        self.assertAlmostEqual(r["percent"], 100.0)
        self.assertAlmostEqual(r["visible_km2"], np.pi * 0.9 ** 2, delta=0.02)

    def test_shadow_behind_wall(self):
        # Eye 10 m, wall 5 m high at 300 m: the ground is hidden from the wall to 600 m.
        a = np.zeros((201, 201))
        a[:, 130] = 5
        seen = read(self.run_it(a, [at(100, 100, 10)])["points"][0]["path"])
        row = seen[seen.shape[0] // 2, seen.shape[1] // 2:]
        self.assertTrue((row[1:31] == 1).all())
        self.assertTrue((row[31:59] == 0).all())
        self.assertTrue((row[62:88] == 1).all())

    def test_even_slope_is_fully_visible(self):
        a = np.tile(np.arange(201) * 0.5, (201, 1))
        self.assertGreater(self.run_it(a, [at(100, 100, 1.6)])["points"][0]["percent"], 99.9)

    def test_agrees_with_line_of_sight_reference(self):
        for seed in (1, 2, 3):
            a = hills(seed=seed).astype(np.float32).astype(float)
            for h in (1.6, 13.6, 43.6):
                got = read(self.run_it(a, [at(100, 100, h)])["points"][0]["path"])
                ref, circle = visible(a, 100, 100, h, 900, CELL)
                k = (201 - got.shape[0]) // 2
                ref, circle = (m[k:201 - k, k:201 - k] for m in (ref, circle))
                ok = circle & (got != engine.OUT)
                self.assertGreater((ref[ok] == (got[ok] == 1)).mean(), 0.95, (seed, h))

    def test_overlap_counts_rows(self):
        res = self.run_it(np.zeros((201, 201)), [at(100, 100, h) for h in (1.6, 5, 9)])
        self.assertEqual(int(read(res["overlap"])[100 if read(res["overlap"]).shape[0] > 190 else 90, 95]), 3)

    def test_targets_raster_and_polygon(self):
        a = np.zeros((201, 201))
        a[:, 130] = 5
        t = np.zeros((201, 201))
        t[90:110, 135:155] = 1    # hidden behind the wall
        t[90:110, 60:80] = 1      # in the open
        ras = save(os.path.join(self.dir, "t.tif"), t)
        west = ogr.CreateGeometryFromWkt("POLYGON((%f %f,%f %f,%f %f,%f %f,%f %f))" % (
            X0 + 600, Y0 - 900, X0 + 800, Y0 - 900, X0 + 800, Y0 - 1100, X0 + 600, Y0 - 1100, X0 + 600, Y0 - 900))
        far = west.Clone()
        far.Transform(osr.CoordinateTransformation(engine._srs(UTM), engine._srs(UTM)))
        res = self.run_it(a, [at(100, 100, 10)], targets=[
            {"wkt": UTM, "path": ras, "file": "both"},
            {"wkt": UTM, "geoms": [bytes(west.ExportToWkb())], "file": "west"},
            {"wkt": UTM, "geoms": [], "file": "none"}])
        both, west_r, none = res["points"][0]["targets"]
        self.assertAlmostEqual(both["km2"], 0.08)
        self.assertAlmostEqual(both["percent"], 50.0)
        self.assertAlmostEqual(west_r["km2"], 0.04)
        self.assertAlmostEqual(west_r["percent"], 100.0)
        self.assertIsNone(none["percent"])
        self.assertIn(("target_none", 2), res["warnings"])

    def test_target_with_many_values_is_reported(self):
        a = np.zeros((201, 201))
        ras = save(os.path.join(self.dir, "t.tif"), hills())
        res = self.run_it(a, [at(100, 100, 2)], targets=[{"wkt": UTM, "path": ras, "file": "x"}])
        self.assertIn(("target_values", 0), res["warnings"])

    def test_nodata_and_outside(self):
        a = np.zeros((201, 201))
        a[:, 150:] = -9999
        res = self.run_it(a, [at(100, 100, 2), at(100, 170, 2), at(100, 5000, 2)], nodata=-9999, radius=900)
        self.assertEqual([bool(r["path"]) for r in res["points"]], [True, False, False])
        self.assertIn(("coverage", -1), res["warnings"])
        with self.assertRaises(engine.ViewshedError) as e:
            self.run_it(a, [at(100, 170, 2)], nodata=-9999)
        self.assertEqual(e.exception.code, "outside")

    def test_degrees_are_converted(self):
        a = hills()
        self.run_it(a, [at(100, 100, 13.6)])
        geo = os.path.join(self.dir, "geo.tif")
        ds = gdal.Warp(geo, os.path.join(self.dir, "dem.tif"), dstSRS="EPSG:4326", dstNodata=-9999)
        ds = None
        utm = self.run_it(a, [at(100, 100, 13.6)])["points"][0]["percent"]
        res = engine.run(geo, wkt(4326), [at(100, 100, 13.6)], UTM, 900, 0, False, os.path.join(self.dir, "g"))
        self.assertTrue(res["reprojected"])
        self.assertAlmostEqual(res["points"][0]["percent"], utm, delta=3)

    def test_too_big_missing_and_cancel(self):
        dem = save(os.path.join(self.dir, "dem.tif"), np.zeros((50, 50)))
        with self.assertRaises(engine.ViewshedError) as e:
            engine.run(os.path.join(self.dir, "nope.tif"), UTM, [at(1, 1, 2)], UTM, 100, 0, False, self.dir)
        self.assertEqual(e.exception.code, "open_dem")
        old, engine.MAX_CELLS = engine.MAX_CELLS, 100
        try:
            with self.assertRaises(engine.ViewshedError) as e:
                engine.run(dem, UTM, [at(25, 25, 2)], UTM, 200, 0, False, self.dir)
            self.assertEqual(e.exception.code, "too_big")
        finally:
            engine.MAX_CELLS = old
        self.assertIsNone(engine.run(dem, UTM, [at(25, 25, 2)], UTM, 200, 0, False, self.dir, cancelled=lambda: True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
