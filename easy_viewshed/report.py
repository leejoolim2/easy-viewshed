# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Joolim Lee
"""One-page A4 PDF report, made with the QGIS print layout engine only."""
import os

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry,
                       QgsHillshadeRenderer, QgsLayoutExporter, QgsLayoutItemLabel, QgsLayoutItemMap,
                       QgsLayoutItemPage, QgsLayoutItemScaleBar, QgsLayoutItemShape, QgsLayoutPoint,
                       QgsLayoutSize, QgsPointXY, QgsPrintLayout, QgsProject, QgsRasterLayer,
                       QgsRectangle, QgsTextFormat, QgsVectorLayer, QgsFillSymbol, QgsMarkerSymbol)
from qgis.PyQt.QtGui import QColor, QFont, QFontDatabase

from . import dock as ui

MM = Qgis.LayoutUnit.Millimeters
LEFT, WIDTH = 20, 170
MAX_MAPS, MAX_ROWS = 4, 8


def _sentence(rows, value, what):
    """One factual sentence about the range of a percentage. No interpretation."""
    good = [dict(r, v=value(r)) for r in rows if value(r) is not None]
    if not good:
        return ""

    def who(r):
        return f"{r['name']} at {r['height']:g} m"

    if len(good) == 1:
        return f"{good[0]['v']:.1f} % of {what} is visible from {who(good[0])}."
    lo, hi = min(good, key=lambda r: r["v"]), max(good, key=lambda r: r["v"])
    return (f"The visible share of {what} ranges from {lo['v']:.1f} % ({who(lo)}) "
            f"to {hi['v']:.1f} % ({who(hi)}).")


class _Page:
    def __init__(self, layout):
        self.layout = layout
        self.family = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()

    def put(self, item, x, y, w, h):
        self.layout.addLayoutItem(item)
        item.attemptMove(QgsLayoutPoint(x, y, MM))
        item.attemptResize(QgsLayoutSize(w, h, MM))
        return item

    def text(self, s, x, y, w, h, size=9, bold=False, color="#222222"):
        item = QgsLayoutItemLabel(self.layout)
        font = QFont(self.family)
        font.setBold(bold)
        fmt = QgsTextFormat()
        fmt.setFont(font)
        fmt.setSize(size)
        fmt.setColor(QColor(color))
        item.setTextFormat(fmt)
        item.setText(s)
        return self.put(item, x, y, w, h)

    def box(self, x, y, w, h, fill=None, line="#999999"):
        item = QgsLayoutItemShape(self.layout)
        item.setShapeType(QgsLayoutItemShape.Shape.Rectangle)
        item.setSymbol(QgsFillSymbol.createSimple({
            "color": fill or "255,255,255,0", "outline_color": line, "outline_width": "0.2"}))
        return self.put(item, x, y, w, h)


def _backdrop(run):
    """Hillshade of the elevation raster, or None if its layer or file is gone."""
    lyr = QgsProject.instance().mapLayer(run["dem_layer"])
    if lyr is None:
        lyr = QgsRasterLayer(run["dem_source"], "dem")
    else:
        lyr = lyr.clone()
    if not lyr.isValid():
        return None
    metric = not lyr.crs().isGeographic()
    r = QgsHillshadeRenderer(lyr.dataProvider(), 1, 315, 45)
    r.setZFactor(1.0 if metric else 1.0 / 111320.0)
    lyr.setRenderer(r)
    lyr.setOpacity(0.55)
    return lyr


def _overlay(run, crs, rows):
    """Observer points and the outline of the analysis radius."""
    pts = QgsVectorLayer("Point", "observers", "memory")
    ring = QgsVectorLayer("Polygon", "radius", "memory")
    for lyr in (pts, ring):
        lyr.setCrs(crs)
    for x, y in {(r["x"], r["y"]) for r in rows}:
        g = QgsGeometry.fromPointXY(QgsPointXY(x, y))
        for lyr, geom in ((pts, g), (ring, g.buffer(run["radius"], 64))):
            f = QgsFeature()
            f.setGeometry(geom)
            lyr.dataProvider().addFeature(f)
    pts.renderer().setSymbol(QgsMarkerSymbol.createSimple(
        {"name": "circle", "color": "#111111", "outline_color": "#ffffff", "size": "1.8"}))
    ring.renderer().setSymbol(QgsFillSymbol.createSimple(
        {"color": "255,255,255,0", "outline_color": "#333333", "outline_width": "0.25"}))
    return [pts, ring]


def create(run, path):
    rows = [r for r in run["rows"] if r["path"]]
    crs = QgsCoordinateReferenceSystem.fromWkt(run["wkt"])
    project = QgsProject.instance()
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.pageCollection().page(0).setPageSize("A4", QgsLayoutItemPage.Orientation.Portrait)
    page = _Page(layout)
    targets = run["targets"]

    page.text("Viewshed report", LEFT, 14, WIDTH, 9, 17, True)
    page.text(f"{run['time'][:16]}  ·  elevation: {run['dem']}  ·  radius {run['radius']:,.0f} m",
              LEFT, 23.5, WIDTH, 5, 9, color="#555555")

    # Maps. The layers must stay referenced until the export has finished.
    keep = []
    base = _backdrop(run)
    if len(rows) <= MAX_MAPS:
        panels = [(f"{r['name']}, eye height {r['height']:g} m", [r]) for r in rows]
    else:
        panels = [(ui.overlap_title(rows) + " (darker = more)", None)]
    n, gap = len(panels), 4
    size = min(84.0 if len(rows) <= MAX_MAPS else 76.0, (WIDTH - gap * (n - 1)) / n)
    top = 32
    last_map = None
    for k, (title, part) in enumerate(panels):
        use = rows if part is None else part
        layers = _overlay(run, crs, use)
        if part is None:
            lyr = QgsRasterLayer(run["overlap"], "overlap")
            ui.style_overlap(lyr, len(rows), not_visible=False)
            layers.append(lyr)
        else:
            r = part[0]
            for t, info in zip(r["targets"], targets):
                lyr = QgsRasterLayer(t["path"], "target")
                ui.style_visible(lyr, info["color"], 220)
                layers.append(lyr)
            lyr = QgsRasterLayer(r["path"], "visible")
            ui.style_visible(lyr, ui.COLORS[0], 170)
            layers.append(lyr)
        if base is not None:
            layers.append(base)
        keep.append(layers)
        x = LEFT + k * (size + gap)
        m = QgsLayoutItemMap(layout)
        page.put(m, x, top, size, size)
        m.setCrs(crs)
        m.setLayers(layers)
        m.setKeepLayerSet(True)
        m.setFrameEnabled(True)
        pad = run["radius"] * 1.04
        cx = [r["x"] for r in use]
        cy = [r["y"] for r in use]
        half = max(max(cx) - min(cx), max(cy) - min(cy)) / 2 + pad
        mx, my = (max(cx) + min(cx)) / 2, (max(cy) + min(cy)) / 2
        m.setExtent(QgsRectangle(mx - half, my - half, mx + half, my + half))
        page.text(title, x, top + size + 1, size, 8, 8, True)
        last_map = (m, half)

    y = top + size + 9
    m, half = last_map
    bar = QgsLayoutItemScaleBar(layout)
    bar.setStyle("Single Box")
    bar.setLinkedMap(m)
    bar.setUnits(Qgis.DistanceUnit.Kilometers)
    bar.setUnitLabel("km")
    step = next((s for s in (0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20) if s >= half / 3000.0), 50)
    bar.setUnitsPerSegment(step)
    bar.setNumberOfSegments(2)
    bar.setNumberOfSegmentsLeft(0)
    bar.setHeight(1.5)
    fmt = QgsTextFormat()
    fmt.setFont(QFont(page.family))
    fmt.setSize(8)
    bar.setTextFormat(fmt)
    page.put(bar, LEFT, y, 50, 9)
    if len(rows) <= MAX_MAPS:
        legend = [(ui.COLORS[0], "Visible")] + [(t["color"], "Visible: " + t["name"]) for t in targets]
        for k, (color, label) in enumerate(legend):
            x, yy = LEFT + 56 + (k % 3) * 38, y + 1 + (k // 3) * 4.5
            page.box(x, yy + 0.7, 4, 3, color, color)
            page.text(label[:26], x + 5, yy, 33, 5, 7.5)
        y += 4.5 * ((len(legend) - 1) // 3)
    y += 11

    # Table: one column per target, "visible km² (share of the target within the radius)"
    page.text("Results", LEFT, y, WIDTH, 6, 11, True)
    y += 7
    head = ["Observer", "Eye height (m)", "Visible area, km² (%)"] + [f"{t['name']} visible, km² (%)" for t in targets]
    first = 40
    w = min(42.0, (WIDTH - first) / (len(head) - 1))
    small = 8 if len(targets) <= 3 else 7

    def cells(texts, height, size, bold=False):
        for k, s in enumerate(texts):
            page.text(s, LEFT + (0 if k == 0 else first + (k - 1) * w) + 1, y,
                      (first if k == 0 else w) - 1, height, size, bold)

    page.box(LEFT, y - 0.8, WIDTH, 9, "#eeeeee", "#eeeeee")
    cells(head, 8, small, True)
    y += 9
    for r in run["rows"][:MAX_ROWS]:
        row = [r["name"], f"{r['height']:g}"]
        if r["path"] is None:
            row.append("no data")
        else:
            row.append(f"{r['visible_km2']:.2f} ({r['percent']:.1f})")
            row += ["none in radius" if t["percent"] is None else f"{t['visible_km2']:.2f} ({t['percent']:.1f})"
                    for t in r["targets"]]
        cells(row, 5, small + 0.5)
        y += 5
    if len(run["rows"]) > MAX_ROWS:
        page.text(f"... {len(run['rows']) - MAX_ROWS} more rows in results.csv", LEFT + 1, y, WIDTH, 5, 8,
                  color="#555555")
        y += 5
    y += 2
    facts = [_sentence(rows, lambda r: r["percent"], "the analysed area")]
    facts += [_sentence(rows, lambda r, k=k: r["targets"][k]["percent"], f"{t['name']} within the radius")
              for k, t in enumerate(targets)]
    facts = [s for s in facts if s]
    page.text("\n".join(facts), LEFT, y, WIDTH, 5 * len(facts) + 2, 8.5)
    y += 4.6 * len(facts) + 4

    # Settings and limits
    page.text("Settings, data and limitations", LEFT, y, WIDTH, 6, 11, True)
    y += 6.5
    cell = run["cell"][0]
    lines = [
        f"Method: {run['method']}; cell size {cell:.3g} m; {run['crs']}; earth curvature and refraction "
        f"{'included' if run['curvature'] else 'not included'}; height of what is seen {run['target_height']:g} m.",
        f"Surface type stated by the user: {run['terrain']}. A bare-ground raster ignores the blocking effect of "
        "buildings and trees; a coarse surface model smooths individual buildings.",
        "Percentages refer to cells within the radius that have an elevation value"
        + ("; the percentage of a target refers to its own cells among them, so the base differs between "
           "observers. Areas are measured on the map plane, not along slopes." if targets else "."),
    ]
    if run["reprojected"]:
        lines.append("The elevation raster was converted to a metric coordinate system before the calculation.")
    if targets:
        lines.append("Targets: " + "; ".join(f"{t['name']} = {t['type'].lower()}, layer {t['layer']}" for t in targets) + ".")
    lines += ui.warning_texts(run)
    lines.append("Different viewshed programs give slightly different results. Compare only results made with the "
                 "same method, raster and settings. Check important views on site.")
    page.text("\n".join("- " + s for s in lines), LEFT, y, WIDTH, 45, 8)
    y += 3 + 3.6 * sum(1 + len(s) // 125 for s in lines)
    src = ""
    lyr = project.mapLayer(run["dem_layer"])
    if lyr is not None:
        src = "; ".join(lyr.metadata().rights()) or lyr.serverProperties().attribution()
    page.text("Elevation data source and licence: " + (src or "_" * 60), LEFT, y, WIDTH, 9, 8)
    y += 9
    if y < 255:  # leave it out rather than run off the page
        page.text("Interpretation (to be written by the author)", LEFT, y, WIDTH, 6, 11, True)
        page.box(LEFT, y + 7, WIDTH, 274 - y)
    page.text(f"Easy Viewshed {run['plugin_version']} · QGIS {run['qgis_version'].split('-')[0]} · {run['run_id']}",
              LEFT, 284, WIDTH, 5, 7, color="#777777")

    settings = QgsLayoutExporter.PdfExportSettings()
    settings.dpi = 200
    if QgsLayoutExporter(layout).exportToPdf(path, settings) != QgsLayoutExporter.ExportResult.Success \
            or not os.path.exists(path):
        raise RuntimeError("PDF export failed. Is the file open in another program?")
    del keep
