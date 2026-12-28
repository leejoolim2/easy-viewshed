# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Joolim Lee
"""The Easy Viewshed panel: input, background run, result layers and table."""
import csv
import html
import json
import math
import os
import re
import shutil
import time

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsFeature, QgsFeatureRequest, QgsField, QgsFields,
                       QgsGeometry, QgsPalettedRasterRenderer, QgsPointXY, QgsProject,
                       QgsProviderRegistry, QgsProcessingUtils, QgsRasterLayer, QgsRectangle,
                       QgsSettings, QgsTask, QgsVectorFileWriter, QgsVectorLayer)
from qgis.gui import (QgsCollapsibleGroupBox, QgsDockWidget, QgsFileWidget, QgsMapLayerComboBox,
                      QgsMapTool, QgsVertexMarker)
from qgis.PyQt.QtCore import QLocale, QMetaType, QRect, Qt, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QDesktopServices
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                                 QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
                                 QLabel, QLineEdit, QMenu, QProgressBar, QPushButton,
                                 QScrollArea, QTableWidget, QTableWidgetItem, QTabWidget,
                                 QTextBrowser, QToolButton, QVBoxLayout, QWidget)

from . import engine

COLORS = ["#d9622b", "#2b7bba", "#5a9e3d", "#8e5bb0", "#c9a227", "#c0417a"]
# Target types: label -> (colour, name used in file names)
TYPES = {"Sea": ("#0b6fa4", "sea"), "Park": ("#2e8b57", "park"), "Mountain": ("#8a5a2b", "mountain"),
         "River or lake": ("#1fa3a3", "water"), "Landmark": ("#7b3fa0", "landmark"),
         "Other": ("#555555", "other")}
MAX_TARGETS = 6
MAX_IMPORT = 200     # observers taken from a point layer
MAX_HEIGHTS = 10     # eye heights per observer
MAX_LAYERS = 12      # result rows that are also added to the map as separate layers
MAX_HEIGHT = 2000
NAME, HEIGHTS, GROUND = range(3)
RESULT_KEY = "easy_viewshed/result"
SETTINGS = "easy_viewshed/"
TERRAIN = ["Not sure", "Bare ground only (DTM)", "Includes buildings and trees (DSM)"]
DSM = 2              # index in TERRAIN
WIDTH = 400          # width of the window when it is opened for the first time
NOT_RASTERS = ["wms", "wcs", "arcgismapserver", "vectortile"]
NO_RASTER = "No raster in this project. Drag your elevation file (.tif) onto the map first."
RED, AMBER = "#b3261e", "#a86500"

ERRORS = {
    "no_crs": "The elevation layer or the map has no coordinate system (CRS).",
    "open_dem": "Cannot open the elevation raster. Use a raster file saved on this computer.",
    "outside": "The observers are outside the elevation raster, or on cells without a value.",
    "too_big": "The area is too large. Reduce the radius, or run distant observers separately.",
    "no_points": "Place an observer on the map first.",
    "write": "Cannot write to the output folder. Choose another folder.",
    "target": "Cannot read the target layer. Check the layer and its CRS.",
}
WARNINGS = {
    "coverage": "Part of the radius has no elevation data; percentages refer to the covered part only.",
    "target_values": "The raster has more than two different values. Every value except 0 and "
                     "NoData was counted as target. Is it the right layer?",
    "target_none": "No cells were found within the radius of at least one observer.",
    "target_small": "Fewer than 100 cells within the radius; the percentage is rough.",
    "target_nodata": "More than 10 % of the area has no elevation value and was left out.",
}


def warning_texts(run):
    """Messages for (code, target index) pairs; index -1 means the whole run."""
    return [(f"{run['targets'][k]['name']}: " if k >= 0 else "") + WARNINGS[code]
            for code, k in run["warnings"]]


def plugin_version():
    path = os.path.join(os.path.dirname(__file__), "metadata.txt")
    with open(path, encoding="utf-8") as f:
        return next(s.split("=", 1)[1].strip() for s in f if s.startswith("version="))


def parse_heights(text):
    """'1.6, 13.6; 43.6' -> [1.6, 13.6, 43.6]. None if anything is not a valid height."""
    parts = [s for s in re.split(r"[,;\s]+", str(text).strip()) if s]
    try:
        values = [float(s) for s in parts]
    except ValueError:
        return None
    if not values or len(values) > MAX_HEIGHTS or not all(0 <= h <= MAX_HEIGHT for h in values):
        return None
    return list(dict.fromkeys(values))


class ObserverTool(QgsMapTool):
    """Click: add. Drag: move. Right-click: delete."""
    added = pyqtSignal(QgsPointXY)
    moved = pyqtSignal(int, QgsPointXY, bool)
    removed = pyqtSignal(int)

    def __init__(self, canvas, markers):
        super().__init__(canvas)
        self.markers = markers
        self.drag = None
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _hit(self, pos):
        best, dist = None, 12
        for i, m in enumerate(self.markers()):
            p = self.toCanvasCoordinates(m.center())
            d = max(abs(p.x() - pos.x()), abs(p.y() - pos.y()))
            if d < dist:
                best, dist = i, d
        return best

    def canvasPressEvent(self, e):
        hit = self._hit(e.pos())
        if e.button() == Qt.MouseButton.RightButton:
            if hit is not None:
                self.removed.emit(hit)
        elif e.button() == Qt.MouseButton.LeftButton:
            if hit is None:
                self.added.emit(self.toMapCoordinates(e.pos()))
            else:
                self.drag = hit

    def canvasMoveEvent(self, e):
        if self.drag is not None:
            self.moved.emit(self.drag, self.toMapCoordinates(e.pos()), False)

    def canvasReleaseEvent(self, e):
        if self.drag is not None:
            i, self.drag = self.drag, None
            self.moved.emit(i, self.toMapCoordinates(e.pos()), True)


class ViewshedTask(QgsTask):
    def __init__(self, kwargs, meta, callback):
        super().__init__("Easy Viewshed", QgsTask.Flag.CanCancel)
        self.kwargs, self.meta, self.callback = kwargs, meta, callback
        self.result, self.error = None, None

    def run(self):
        try:
            self.result = engine.run(progress=self.setProgress, cancelled=self.isCanceled, **self.kwargs)
            return self.result is not None
        except engine.ViewshedError as e:
            self.error = e
        except Exception as e:  # errors in the worker thread are shown in the panel
            self.error = engine.ViewshedError("engine", str(e))
        return False

    def finished(self, ok):
        if self.callback is not None:
            self.callback(self)
        else:  # the plugin was unloaded or another project was opened: nobody needs the files
            shutil.rmtree(self.meta["dir"], ignore_errors=True)


class ViewshedDock(QgsDockWidget):
    def __init__(self, iface):
        super().__init__("Easy Viewshed", iface.mainWindow())
        self.setObjectName("EasyViewshedDock")
        self.iface, self.canvas = iface, iface.mapCanvas()
        self.corner = self.canvas.mapToGlobal(self.canvas.rect().topRight())  # before docking narrows the map
        self.points = []       # {pt, crs, name, heights, color, marker}
        self.task = None
        self.busy = False      # True while the code, not the user, edits the table
        self.rev = 0           # goes up with every input change; outdated runs are discarded
        self.serial = 0
        self.made = 0          # observers created so far, for names and colours
        self.last = None       # the run shown in the result table
        self.help = None       # help window, made when first opened
        self.stale = False     # True when inputs changed after the run in the result table
        self.mask = None       # (min, max) if the elevation raster looks like a 0/1 mask
        self.ready = False
        self._build()
        self.tool = ObserverTool(self.canvas, lambda: [p["marker"] for p in self.points])
        self.tool.added.connect(self.add_point)
        self.tool.moved.connect(self.move_point)
        self.tool.removed.connect(self.remove_point)
        self.tool.deactivated.connect(self._tool_off)
        project = QgsProject.instance()
        self.links = [(self.canvas.destinationCrsChanged, self.refresh_markers),
                      (project.layersAdded, self._layers_changed), (project.layersRemoved, self._layers_changed),
                      (project.cleared, self._project_cleared), (project.projectSaved, self._project_state),
                      (project.readProject, self._project_state)]
        for signal, slot in self.links:
            signal.connect(slot)
        self.visibilityChanged.connect(self._visibility)
        self.ready = True
        self._exclude_results()
        self._after_layers()

    # ---------- window ----------
    def open_first_time(self):
        """Float over the map unless the user docked the window last time."""
        floating = QgsSettings().value(SETTINGS + "floating", True, type=bool)
        self.setFloating(floating)
        self.setUserVisible(True)
        if floating:
            self._place_window()
        self.topLevelChanged.connect(self._floating_changed)

    def _place_window(self):
        try:
            x, y, w, h = (int(s) for s in QgsSettings().value(SETTINGS + "geometry", "", type=str).split(","))
            for screen in QApplication.screens():
                seen = screen.availableGeometry().intersected(QRect(x, y, w, h))
                if seen.width() >= 100 and seen.height() >= 100:
                    self.resize(w, h)
                    self.move(x, max(y, screen.availableGeometry().top()))
                    return
        except ValueError:  # nothing saved yet
            pass
        corner = self.corner
        area = self.canvas.screen().availableGeometry()
        y = max(area.top(), corner.y() + 16)
        self.resize(WIDTH, max(360, min(600, area.bottom() - y - 40)))
        self.move(max(area.left(), corner.x() - WIDTH - 16), y)

    def _floating_changed(self, floating):
        QgsSettings().setValue(SETTINGS + "floating", floating)

    def _save_place(self):
        if self.isFloating():
            QgsSettings().setValue(SETTINGS + "geometry",
                                   f"{self.x()},{self.y()},{self.width()},{self.height()}")

    # ---------- interface ----------
    def _build(self):
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_setup(), "Setup")
        self.tabs.addTab(self._build_results(), "Results")

        # Below the tabs, so that Run and the guidance are always in view
        self.btn_run = QPushButton("Run")
        self.btn_run.setStyleSheet("font-weight: bold; padding: 6px;")
        self.btn_run.clicked.connect(self.run_or_cancel)
        self.btn_help = QPushButton("Help")
        self.btn_help.setToolTip("How to use this window and how to read the results")
        self.btn_help.clicked.connect(self.show_help)
        self.bar = QProgressBar()
        self.bar.hide()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignTop)
        line = self.status.fontMetrics().lineSpacing()
        self.status.setMinimumHeight(2 * line + 4)
        self.status.setMaximumHeight(4 * line + 4)  # the full text is in the tooltip

        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 6, 6, 6)
        v.addWidget(self.tabs, 1)
        row = QHBoxLayout()
        row.addWidget(self.btn_run, 1)
        row.addWidget(self.btn_help)
        v.addLayout(row)
        v.addWidget(self.bar)
        v.addWidget(self.status)
        self.setWidget(w)

    @staticmethod
    def _tip(text=""):
        lab = QLabel(text)
        lab.setWordWrap(True)
        return lab

    def _build_setup(self):
        w = QWidget()
        v = QVBoxLayout(w)

        v.addWidget(self._title("1. Elevation"))
        form = QFormLayout()
        self.dem = QgsMapLayerComboBox()
        self.dem.setAllowEmptyLayer(True, "Choose elevation raster...")
        self.dem.setFilters(Qgis.LayerFilter.RasterLayer)
        self.dem.setExcludedProviders(NOT_RASTERS)
        self.dem.setCurrentIndex(0)  # the empty entry
        self.dem.layerChanged.connect(self._dem_changed)
        form.addRow("Elevation raster", self.dem)
        self.terrain = QComboBox()
        self.terrain.addItems(TERRAIN)
        self.terrain.setToolTip("Does this raster show the ground only, or also the tops of buildings and trees?\n"
                                "The answer does not change the calculation. It is written in the log and report,\n"
                                "because it changes what the result means.")
        self.terrain.currentIndexChanged.connect(self._changed)
        self.terrain.currentIndexChanged.connect(self._show_hint)
        form.addRow("Raster type", self.terrain)
        v.addLayout(form)
        self.hint = self._tip()
        self.hint.hide()
        v.addWidget(self.hint)

        v.addWidget(self._title("2. Observers"))
        form = QFormLayout()
        self.eye_height = self._spin(1.6, 0, MAX_HEIGHT, 1, " m")
        self.eye_height.valueChanged.connect(self._height_changed)
        form.addRow("Eye height for new observers", self.eye_height)
        v.addLayout(form)
        self.btn_place = QPushButton("Place observers on map")
        self.btn_place.setCheckable(True)
        self.btn_place.toggled.connect(self._toggle_tool)
        self.btn_import = QPushButton("From layer")
        self.menu = QMenu(self)
        self.menu.aboutToShow.connect(self._fill_menu)
        self.btn_import.setMenu(self.menu)
        row = QHBoxLayout()
        row.addWidget(self.btn_place, 1)
        row.addWidget(self.btn_import)
        v.addLayout(row)
        v.addWidget(self._tip("Click: add · Drag: move · Right-click: delete"))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Eye heights (m)", "Ground (m)"])
        self.table.horizontalHeaderItem(HEIGHTS).setToolTip(
            "One or more heights above the ground, separated by commas: 1.6, 13.6, 43.6")
        self.table.horizontalHeaderItem(GROUND).setToolTip(
            "Raster value at this point. If the raster includes buildings, this can be a roof,\n"
            "and eye heights start from there.")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(NAME, QHeaderView.ResizeMode.Stretch)
        self.table.setFixedHeight(100)
        self.table.itemChanged.connect(self._edited)
        v.addWidget(self.table)
        v.addWidget(self._tip("Double-click Eye heights to change. Several floors: 1.6, 13.6, 43.6 "
                              "(floor n = 1.6 + 3 x (n - 1) m)"))
        row = QHBoxLayout()
        b1 = QPushButton("Delete selected")
        b1.clicked.connect(self.remove_selected)
        b2 = QPushButton("Delete all")
        b2.clicked.connect(self.clear_points)
        row.addWidget(b1)
        row.addWidget(b2)
        v.addLayout(row)

        v.addWidget(self._title("3. Target (sea, park, mountain ...)"))
        v.addWidget(self._tip("Add a target to get how much of it is visible. "
                              "Skip this step if you only need the visible area."))
        self.target_box = QVBoxLayout()
        v.addLayout(self.target_box)
        self.targets = []  # {type, name, layer, selected, row}
        self.btn_target = QPushButton("Add a target")
        self.btn_target.clicked.connect(lambda: self.add_target())
        v.addWidget(self.btn_target)

        v.addWidget(self._title("4. Analysis"))
        form = QFormLayout()
        self.radius = self._spin(5000, 50, 100000, 0, " m")
        self.radius.setSingleStep(500)
        self.radius.valueChanged.connect(self._changed)
        form.addRow("Radius", self.radius)
        self.out = QgsFileWidget()
        self.out.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.out.fileChanged.connect(lambda *_: self._guide())
        form.addRow("Output folder", self.out)
        v.addLayout(form)
        self.want_report = QCheckBox("Also create a PDF report")
        self.want_report.setChecked(QgsSettings().value(SETTINGS + "report", False, type=bool))
        self.want_report.toggled.connect(lambda on: QgsSettings().setValue(SETTINGS + "report", on))
        v.addWidget(self.want_report)

        more = QgsCollapsibleGroupBox("More options")
        more.setSaveCollapsedState(False)
        box = QVBoxLayout(more)
        form = QFormLayout()
        self.target_h = self._spin(0, 0, MAX_HEIGHT, 1, " m")
        self.target_h.setToolTip("Height of the object to be seen. 0 = the ground or water surface.")
        self.target_h.valueChanged.connect(self._changed)
        form.addRow("Height of what is seen", self.target_h)
        box.addLayout(form)
        self.curv = QCheckBox("Earth curvature and refraction")
        self.curv.setChecked(True)
        self.curv.toggled.connect(self._changed)
        self.replace = QCheckBox("Replace previous results (untick to compare runs)")
        self.replace.setToolTip("Removes the layers and files of the previous run made in this session.\n"
                                "Runs with a PDF report keep their files.")
        self.replace.setChecked(True)
        self.auto = QCheckBox("Run as soon as an observer is placed or moved")
        for c in (self.curv, self.replace, self.auto):
            box.addWidget(c)
        more.setCollapsed(True)
        v.addWidget(more)
        v.addStretch(1)

        for box in (self.dem, self.terrain):
            self._narrow(box)
        area = QScrollArea()  # small laptop screens
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setMinimumWidth(w.minimumSizeHint().width() + area.verticalScrollBar().sizeHint().width() + 4)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(w)
        self.area = area
        return area

    def _build_results(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.run_line = self._tip("No results yet. Fill in Setup and press Run.")
        v.addWidget(self.run_line)
        self.old_line = self._tip("OUT OF DATE: inputs changed after this run. Press Run.")
        self.old_line.setStyleSheet(f"color: {AMBER}; font-weight: bold;")
        self.old_line.hide()
        v.addWidget(self.old_line)
        self.results = QTableWidget(0, 0)
        self.results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.results.verticalHeader().setVisible(False)
        self.results.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        v.addWidget(self.results, 1)
        self.notes = self._tip()
        self.notes.hide()
        v.addWidget(self.notes)
        row = QHBoxLayout()
        self.btn_copy = QPushButton("Copy table")
        self.btn_copy.clicked.connect(self.copy_table)
        self.btn_report = QPushButton("Create report")
        self.btn_report.clicked.connect(self.make_report)
        self.btn_folder = QPushButton("Open folder")
        self.btn_folder.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.last["dir"])))
        for b in (self.btn_copy, self.btn_report, self.btn_folder):
            b.setEnabled(False)
            row.addWidget(b)
        v.addLayout(row)
        return w

    @staticmethod
    def _narrow(box):
        """Let long layer names be cut off instead of widening the panel."""
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        box.setMinimumContentsLength(8)

    @staticmethod
    def _title(text):
        lab = QLabel(text)
        lab.setStyleSheet("font-weight: bold; margin-top: 4px;")
        return lab

    @staticmethod
    def _spin(value, lo, hi, dec, suffix):
        s = QDoubleSpinBox()
        loc = QLocale.c()
        loc.setNumberOptions(QLocale.NumberOption.OmitGroupSeparator)
        s.setLocale(loc)
        s.setDecimals(dec)
        s.setRange(lo, hi)
        s.setValue(value)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        return s

    def show_help(self, *_):
        """Open the help in its own window, so that it can stay open while working."""
        if self.help is None:
            self.help = QTextBrowser(self.iface.mainWindow())
            self.help.setWindowFlags(Qt.WindowType.Window)
            self.help.setWindowTitle("Easy Viewshed Help")
            with open(os.path.join(os.path.dirname(__file__), "help.html"), encoding="utf-8") as f:
                self.help.setHtml(f.read())
            screen = self.canvas.screen().availableGeometry()
            self.help.resize(min(560, screen.width() - 40), min(560, screen.height() - 80))
            corner = self.canvas.mapToGlobal(self.canvas.rect().topLeft())
            self.help.move(max(screen.left(), corner.x() + 16), max(screen.top(), corner.y() + 16))
        self.help.show()
        self.help.raise_()
        self.help.activateWindow()

    def say(self, text, error=False):
        self._status(html.escape(text), text, RED if error else "")

    def _status(self, rich, plain, color=""):
        self.status.setText(f'<span style="color:{color}">{rich}</span>' if color else rich)
        self.status.setToolTip(plain)

    def _stop(self, text, widget=None):
        """An error in the inputs: show it together with the field to correct."""
        self.tabs.setCurrentIndex(0)
        if widget is not None:
            self.area.ensureWidgetVisible(widget)
        self.say(text, True)

    # ---------- guidance ----------
    @staticmethod
    def _rasters():
        return [x for x in QgsProject.instance().mapLayers().values()
                if isinstance(x, QgsRasterLayer) and x.providerType() not in NOT_RASTERS
                and not x.customProperty(RESULT_KEY)]

    @staticmethod
    def _mask_range(lyr):
        """(min, max) if the raster looks like a mask such as 0/1, otherwise None. Uses a sample."""
        try:
            s = lyr.dataProvider().bandStatistics(
                1, Qgis.RasterBandStatistic.Min | Qgis.RasterBandStatistic.Max, lyr.extent(), 250000)
            lo, hi = s.minimumValue, s.maximumValue
        except Exception:  # no statistics: do not block the user
            return None
        return (lo, hi) if 0 <= hi - lo <= 1 else None

    def _mask_text(self):
        lo, hi = self.mask
        return (f"This raster only has values from {lo:g} to {hi:g}. It looks like a mask, not elevation. "
                "Choose another raster.")

    def _show_hint(self, *_):
        """The line under the elevation raster: a problem, or advice for rasters with buildings."""
        text, color = "", RED
        if not self._rasters():
            text, color = NO_RASTER, ""
        elif self.mask:
            text = self._mask_text()
        elif self.terrain.currentIndex() == DSM:
            text, color = ("On a building, eye height is counted from the roof. For a lower floor, "
                           "place the observer just outside the building."), ""
        self.hint.setText(text)
        self.hint.setStyleSheet(f"color: {color};" if color else "")
        self.hint.setVisible(bool(text))

    def _guide(self):
        """Before the first run, always say what to do next."""
        if not self.ready or self.task is not None or self.last is not None:
            return
        if not self._rasters():
            text = "Next: load an elevation raster. Drag a .tif file onto the map."
        elif self.dem.currentLayer() is None or self.mask:
            text = "Next: choose the elevation raster in step 1."
        elif not self.points:
            text = 'Next: press "Place observers on map", then click the map.'
        else:
            text = "Ready. Press Run."
            if self._base_dir()[1]:
                text += " Project not saved: results will be temporary. Save it first (Ctrl+S) to keep them."
        self.say(text)

    def _layers_changed(self, *_):
        self._exclude_results()
        QTimer.singleShot(0, self._after_layers)  # when the layer lists have been updated

    def _after_layers(self):
        if not self.ready:
            return
        found = self._rasters()
        if self.dem.currentLayer() is None and len(found) == 1 and found[0].bandCount() < 3 \
                and self._mask_range(found[0]) is None:
            self.dem.setLayer(found[0])
        self._project_state()

    def _project_state(self, *_):
        saved = bool(QgsProject.instance().absolutePath())
        self.out.lineEdit().setPlaceholderText("Next to the project file" if saved
                                               else "Temporary (project not saved)")
        self._show_hint()
        self._guide()

    def _project_cleared(self):
        """Another project: forget observers and results, but never delete the files of the last run."""
        self._drop_task()
        self.last = None
        self.clear_points()
        for t in list(self.targets):
            self.remove_target(t)
        self.results.setRowCount(0)
        self.results.setColumnCount(0)
        self.run_line.setText("No results yet. Fill in Setup and press Run.")
        self.notes.hide()
        for b in (self.btn_copy, self.btn_report, self.btn_folder):
            b.setEnabled(False)
        self._set_stale(False)
        self.tabs.setCurrentIndex(0)
        self._layers_changed()

    def _drop_task(self):
        if self.task is not None:
            self.task.callback = None
            self.task.cancel()
            self.task = None
            self.bar.hide()
            self.btn_run.setText("Run")

    def _set_stale(self, on):
        self.stale = on
        self.tabs.setTabText(1, "Results (old)" if on else "Results")
        self.old_line.setVisible(on)
        self.results.setStyleSheet("QTableWidget { color: #888888; }" if on else "")

    def _height_changed(self, *_):
        if self.points and self.task is None:
            self.say("Used for new observers only. To change an existing one, "
                     "double-click its Eye heights cell.")

    def _tool_off(self):
        self.btn_place.setChecked(False)

    def _toggle_tool(self, on):
        self.btn_place.setText("Stop placing" if on else "Place observers on map")
        if on:
            self.canvas.setMapTool(self.tool)
        elif self.canvas.mapTool() is self.tool:
            self.canvas.unsetMapTool(self.tool)

    def _visibility(self, visible):
        # Also called when another tab covers the panel: hide the markers only if it was closed.
        shown = visible or not self.isHidden()
        for p in self.points:
            p["marker"].setVisible(shown)
        if self.isHidden():
            self.btn_place.setChecked(False)
            self._save_place()

    # ---------- targets ----------
    def add_target(self, kind=None, layer=None, name=None, selected=False):
        """Add one target row: type, name, layer, and 'selected features only' for polygons."""
        if len(self.targets) >= MAX_TARGETS:
            return None
        if kind is None:
            used = {t["type"].currentText() for t in self.targets}
            kind = next((k for k in TYPES if k not in used), "Other")
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        box = QVBoxLayout(frame)
        box.setContentsMargins(4, 4, 4, 4)
        t = {"frame": frame, "type": QComboBox(), "name": QLineEdit(), "layer": QgsMapLayerComboBox(),
             "selected": QCheckBox("Selected features only")}
        t["type"].addItems(list(TYPES))
        t["type"].setCurrentText(kind)
        t["name"].setPlaceholderText("Name (optional)")
        t["name"].setText(name or "")
        t["name"].setToolTip("For example the name of the park or mountain. If empty, the type is used.")
        t["layer"].setAllowEmptyLayer(True, "Choose a layer...")
        t["layer"].setFilters(Qgis.LayerFilter.PolygonLayer | Qgis.LayerFilter.RasterLayer)
        t["layer"].setExcludedProviders(["wms", "wcs", "arcgismapserver", "vectortile"])
        t["layer"].setExceptedLayerList(self._result_layers())
        if layer is None:
            t["layer"].setCurrentIndex(0)  # the empty entry, "Choose a layer..."
        else:
            t["layer"].setLayer(layer)
        t["layer"].setToolTip("Polygon layer: the area inside the polygons.\n"
                              "Raster layer: all cells that are not 0 and not NoData.")
        t["selected"].setToolTip("Use only the polygons selected on the map, for example one mountain\n"
                                 "from a layer with many.")
        t["selected"].setChecked(selected)
        self._narrow(t["layer"])
        self._narrow(t["type"])
        t["name"].setMinimumWidth(60)
        remove = QToolButton()
        remove.setText("×")
        remove.setToolTip("Remove this target")
        remove.clicked.connect(lambda: self.remove_target(t))
        row = QHBoxLayout()
        row.addWidget(t["type"])
        row.addWidget(t["name"], 1)
        row.addWidget(remove)
        box.addLayout(row)
        form = QFormLayout()
        form.addRow("Layer", t["layer"])
        box.addLayout(form)
        box.addWidget(t["selected"])

        def layer_changed(*_):
            t["selected"].setVisible(isinstance(t["layer"].currentLayer(), QgsVectorLayer))
            self._changed()

        t["layer"].layerChanged.connect(layer_changed)
        t["type"].currentIndexChanged.connect(self._changed)
        t["name"].textChanged.connect(self._changed)
        t["selected"].toggled.connect(self._changed)
        self.targets.append(t)
        self.target_box.addWidget(frame)
        self.btn_target.setEnabled(len(self.targets) < MAX_TARGETS)
        layer_changed()
        return t

    def remove_target(self, t):
        self.targets.remove(t)
        self.target_box.removeWidget(t["frame"])
        t["frame"].deleteLater()
        self.btn_target.setEnabled(True)
        self._changed()

    @staticmethod
    def _result_layers():
        return [x for x in QgsProject.instance().mapLayers().values() if x.customProperty(RESULT_KEY)]

    def _exclude_results(self, *_):
        """Result rasters must not be offered as elevation or target."""
        made = self._result_layers()
        self.dem.setExceptedLayerList(made)
        for t in self.targets:
            t["layer"].setExceptedLayerList(made)

    # ---------- observers ----------
    def _changed(self, *_):
        self.rev += 1
        if self.last is None:
            return self._guide()
        self._set_stale(True)
        if self.task is None:
            self.say("Inputs changed. Press Run to update the results.")

    def _dem_changed(self, *_):
        lyr = self.dem.currentLayer()
        self.mask = self._mask_range(lyr) if lyr is not None else None
        self._show_hint()
        self._changed()
        self.refresh_ground()

    def add_point(self, pt, crs=None, name=None, heights=None, quiet=False):
        crs = crs or self.canvas.mapSettings().destinationCrs()
        used = {p["name"] for p in self.points}
        k = len(self.points) + 1
        while not name:
            if f"Observer {k}" not in used:
                name = f"Observer {k}"
            k += 1
        color = COLORS[self.made % len(COLORS)]
        self.made += 1
        m = QgsVertexMarker(self.canvas)
        m.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
        m.setIconSize(13)
        m.setPenWidth(3)
        m.setColor(QColor("#ffffff"))
        m.setFillColor(QColor(color))
        p = {"pt": QgsPointXY(pt), "crs": crs, "name": name, "color": color, "marker": m,
             "heights": heights or [round(self.eye_height.value(), 1)]}
        self.points.append(p)
        n = len(self.points) - 1
        self.busy = True
        self.table.insertRow(n)
        for col, text in ((NAME, name), (HEIGHTS, self._join(p["heights"])), (GROUND, "")):
            it = QTableWidgetItem(text)
            if col == GROUND:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if col == NAME:
                it.setForeground(QColor(color))
            self.table.setItem(n, col, it)
        self.busy = False
        self._changed()
        if not quiet:
            self.refresh_markers()
            self.table.selectRow(n)
            self.refresh_ground()
            self._auto_run()

    @staticmethod
    def _join(heights):
        return ", ".join(f"{h:g}" for h in heights)

    def move_point(self, i, pt, done):
        p = self.points[i]
        p["pt"], p["crs"] = QgsPointXY(pt), self.canvas.mapSettings().destinationCrs()
        p["marker"].setCenter(pt)
        if done:
            self._changed()
            self.refresh_ground()
            self._auto_run()

    def remove_point(self, i):
        self.canvas.scene().removeItem(self.points.pop(i)["marker"])
        self.busy = True
        self.table.removeRow(i)
        self.busy = False
        self._changed()

    def remove_selected(self):
        for i in sorted({x.row() for x in self.table.selectedIndexes()}, reverse=True):
            self.remove_point(i)

    def clear_points(self, *_):
        for i in range(len(self.points) - 1, -1, -1):
            self.remove_point(i)

    def refresh_markers(self):
        dst = self.canvas.mapSettings().destinationCrs()
        for p in self.points:
            t = QgsCoordinateTransform(p["crs"], dst, QgsProject.instance())
            p["marker"].setCenter(t.transform(p["pt"]))

    def refresh_ground(self):
        lyr = self.dem.currentLayer()
        self.busy = True
        for i, p in enumerate(self.points):
            text = "-"
            if lyr is not None:
                text = "no data"
                try:
                    t = QgsCoordinateTransform(p["crs"], lyr.crs(), QgsProject.instance())
                    val, ok = lyr.dataProvider().sample(t.transform(p["pt"]), 1)
                    if ok and val == val:
                        text = f"{val:.1f}"
                except Exception:  # a point that cannot be transformed is simply off the raster
                    text = "no data"
            self.table.item(i, GROUND).setText(text)
        self.busy = False

    def _edited(self, item):
        if self.busy:
            return
        p = self.points[item.row()]
        typed = item.text().strip()
        self.busy = True
        if item.column() == NAME:
            p["name"] = item.text().strip() or p["name"]
            item.setText(p["name"])
            ok = True
        else:
            heights = parse_heights(item.text())
            ok = heights is not None
            if ok:
                p["heights"] = heights
            item.setText(self._join(p["heights"]))
        self.busy = False
        if not ok:
            self.say(f"Eye heights must be numbers from 0 to {MAX_HEIGHT}, separated by commas "
                     f"(at most {MAX_HEIGHTS}). Use a point for decimals: 1.6, 13.6", True)
            return
        self._changed()
        if item.column() == HEIGHTS and re.fullmatch(r"\d+,\d+", typed) and len(p["heights"]) == 2:
            a, b = p["heights"]
            self.say(f"Read as two heights: {a:g} m and {b:g} m. "
                     f"For a decimal, use a point: {typed.replace(',', '.')}")
        self._auto_run()

    def _fill_menu(self):
        self.menu.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            if (isinstance(lyr, QgsVectorLayer) and not lyr.customProperty(RESULT_KEY)
                    and lyr.geometryType() == Qgis.GeometryType.Point):
                self.menu.addAction(lyr.name(), lambda checked=False, x=lyr: self.import_layer(x))
        if self.menu.isEmpty():
            self.menu.addAction("No point layers in the project").setEnabled(False)

    def import_layer(self, lyr):
        """Add the features of a point layer. Fields 'name' and 'height' are used if present."""
        names = {f.name().lower(): f.name() for f in lyr.fields()}
        f_name = names.get("name")
        f_h = next((names[k] for k in ("height", "heights", "eye_height") if k in names), None)
        n, limited = 0, False
        for f in (lyr.selectedFeatures() if lyr.selectedFeatureCount() else lyr.getFeatures()):
            if f.geometry().isEmpty():
                continue
            if n >= MAX_IMPORT:
                limited = True
                break
            self.add_point(f.geometry().centroid().asPoint(), lyr.crs(),
                           str(f[f_name]) if f_name and f[f_name] else None,
                           parse_heights(f[f_h]) if f_h else None, quiet=True)
            n += 1
        self.refresh_markers()
        self.refresh_ground()
        self.say(f"Added {n} observer(s)." + (f" Only the first {MAX_IMPORT} were taken." if limited else ""),
                 limited)

    # ---------- run ----------
    def _auto_run(self):
        if self.auto.isChecked() and self.points and self.dem.currentLayer() is not None and self.task is None:
            self.run_or_cancel()

    def _base_dir(self):
        """(folder, is_temporary)"""
        chosen = self.out.filePath().strip()
        if chosen:
            return chosen, False
        home = QgsProject.instance().absolutePath()
        if home:
            return os.path.join(home, "easy_viewshed_results"), False
        return os.path.join(QgsProcessingUtils.tempFolder(), "easy_viewshed_results"), True

    @staticmethod
    def _raster_source(lyr):
        """Path that GDAL can open, or None if the layer is not a GDAL raster."""
        if lyr.providerType() != "gdal":
            return None
        parts = QgsProviderRegistry.instance().decodeUri("gdal", lyr.source())
        if parts.get("layerName"):
            return lyr.source()  # a raster inside a container such as GeoPackage
        return parts.get("path") or lyr.source()

    def _target_specs(self, wkt):
        """(input for the engine, description for the table and report), one entry per target."""
        specs, info, seen = [], [], {}
        for k, t in enumerate(self.targets):
            lyr = t["layer"].currentLayer()
            kind = t["type"].currentText()
            if lyr is None:
                raise ValueError(f"Choose a layer for target {k + 1} ({kind}), or remove it.", t["frame"])
            only = t["selected"].isChecked() and isinstance(lyr, QgsVectorLayer)
            if only and not lyr.selectedFeatureCount():
                raise ValueError(f"No features are selected in the layer '{lyr.name()}'.", t["frame"])
            name = t["name"].text().strip() or kind
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                name = f"{name} {seen[name]}"
            color, short = TYPES[kind]
            specs.append(dict(self._target_spec(lyr, wkt, only), file=f"{short}{k + 1}"))
            info.append({"name": name, "type": kind, "color": color,
                         "layer": lyr.name() + (" (selected features)" if only else "")})
        return specs, info

    def _target_spec(self, lyr, wkt, only):
        if isinstance(lyr, QgsRasterLayer):
            path = self._raster_source(lyr)
            if path is None:
                raise engine.ViewshedError("target")
            return {"wkt": wkt(lyr.crs()), "path": path, "band": 1}
        # Polygons: read here, in the main thread, only what can lie within the radius.
        wgs = QgsCoordinateReferenceSystem("EPSG:4326")
        deg = self.radius.value() / 111000.0 * 1.1
        box = QgsRectangle()
        for p in self.points:
            q = QgsCoordinateTransform(p["crs"], wgs, QgsProject.instance()).transform(p["pt"])
            dx = deg / max(0.05, math.cos(math.radians(q.y())))
            box.combineExtentWith(QgsRectangle(q.x() - dx, q.y() - deg, q.x() + dx, q.y() + deg))
        box = QgsCoordinateTransform(wgs, lyr.crs(), QgsProject.instance()).transformBoundingBox(box)
        req = QgsFeatureRequest().setFilterRect(box).setNoAttributes()
        geoms = []
        for f in (lyr.getSelectedFeatures(req) if only else lyr.getFeatures(req)):
            if f.hasGeometry():
                g = QgsGeometry(f.geometry())
                g.convertToStraightSegment()
                geoms.append(bytes(g.asWkb()))
        return {"wkt": wkt(lyr.crs()), "geoms": geoms}

    def run_or_cancel(self, *_):
        if self.task is not None:
            self.task.cancel()
            return
        lyr = self.dem.currentLayer()
        if lyr is None:
            return self._stop("Choose an elevation raster first." if self._rasters() else NO_RASTER, self.dem)
        if lyr.bandCount() >= 3 and lyr.dataProvider().dataType(1) == Qgis.DataType.Byte:
            return self._stop("The selected raster looks like an image, not elevation data.", self.dem)
        self.mask = self._mask_range(lyr)
        if self.mask:
            return self._stop(self._mask_text(), self.dem)
        if not self.points:
            return self._stop(ERRORS["no_points"], self.btn_place)
        path = self._raster_source(lyr)
        if path is None:
            return self._stop(ERRORS["open_dem"], self.dem)
        if not lyr.crs().isValid() or not all(p["crs"].isValid() for p in self.points):
            return self._stop(ERRORS["no_crs"], self.dem)

        def wkt(crs):
            return crs.toWkt(Qgis.CrsWktVariant.Preferred)

        wgs = QgsCoordinateReferenceSystem("EPSG:4326")
        pts = []
        try:
            for site, p in enumerate(self.points):
                q = QgsCoordinateTransform(p["crs"], wgs, QgsProject.instance()).transform(p["pt"])
                pts += [{"name": p["name"], "x": q.x(), "y": q.y(), "height": h, "color": p["color"],
                         "site": site} for h in p["heights"]]
            specs, info = self._target_specs(wkt)
        except engine.ViewshedError as e:
            return self._error(e)
        except ValueError as e:
            return self._stop(*e.args)
        except Exception as e:
            return self.say(f"{ERRORS['no_crs']} ({e})", True)

        if not self.auto.isChecked():
            self.btn_place.setChecked(False)  # a click on the map must not add observers now
        base, temporary = self._base_dir()
        self.serial += 1
        run_id = time.strftime("run_%Y%m%d_%H%M%S") + f"_{self.serial:03d}"
        folder = os.path.join(base, run_id)
        meta = {
            "run_id": run_id, "rev": self.rev, "dir": folder, "temporary": temporary,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"), "dem": lyr.name(), "dem_layer": lyr.id(),
            "dem_source": path, "dem_crs": lyr.crs().authid(), "terrain": self.terrain.currentText(),
            "targets": info, "points": pts,
            "plugin_version": plugin_version(), "qgis_version": Qgis.version(),
        }
        self.task = ViewshedTask(dict(
            dem_path=path, dem_wkt=wkt(lyr.crs()),
            points=[{k: p[k] for k in ("name", "x", "y", "height")} for p in pts], pts_wkt=wkt(wgs),
            radius=self.radius.value(), target_height=self.target_h.value(),
            curvature=self.curv.isChecked(), out_dir=folder, targets=specs), meta, self._finished)
        self.task.progressChanged.connect(lambda x: self.bar.setValue(int(x)))
        self.bar.setValue(0)
        self.bar.show()
        self.btn_run.setText("Cancel")
        self.say("Calculating...")
        QgsApplication.taskManager().addTask(self.task)

    def _error(self, e):
        self.say(ERRORS.get(e.code, f"The calculation failed: {e}"), True)

    def _finished(self, task):
        self.task = None
        self.bar.hide()
        self.btn_run.setText("Run")
        meta = task.meta
        outdated = meta["rev"] != self.rev
        if task.error or task.result is None or outdated:
            shutil.rmtree(meta["dir"], ignore_errors=True)
            if outdated and not task.isCanceled():
                if self.auto.isChecked() and self.points:
                    # Start again only after this task's own callback has returned.
                    return QTimer.singleShot(0, self._auto_run)
                return self.say("Inputs changed during the calculation, so its result was discarded. "
                                "Press Run again.", True)
            if task.error:
                return self._error(task.error)
            return self.say("Cancelled.")
        try:
            self._show(task.result, task.kwargs, meta)
        except OSError as e:
            return self.say(f"{ERRORS['write']} ({e})", True)
        if self.want_report.isChecked():
            self.make_report()

    # ---------- results ----------
    def _drop_previous(self):
        if self.last is None:
            return
        project = QgsProject.instance()
        for g in project.layerTreeRoot().findGroups(True):
            if g.customProperty(RESULT_KEY) == self.last["run_id"]:
                ids = g.findLayerIds()
                g.parent().removeChildNode(g)
                project.removeMapLayers(ids)
        if not self.last.get("report"):
            shutil.rmtree(self.last["dir"], ignore_errors=True)

    def _add_layer(self, group, lyr, visible, run_id):
        lyr.setCustomProperty(RESULT_KEY, run_id)
        QgsProject.instance().addMapLayer(lyr, False)
        node = group.addLayer(lyr)
        node.setItemVisibilityChecked(visible)
        node.setExpanded(visible)

    def _show(self, res, kw, meta):
        rows = res["points"]
        for r, p in zip(rows, meta["points"]):
            r["color"], r["site"] = p["color"], p["site"]
        if len({r["site"] for r in rows}) == 1:  # several heights of one observer
            for i, r in enumerate(rows):
                r["color"] = COLORS[i % len(COLORS)]
        run = dict(meta, rows=rows, overlap=res["overlap"], wkt=res["wkt"], cell=res["cell"],
                   reprojected=res["reprojected"], method=res["method"], warnings=res["warnings"],
                   radius=kw["radius"], target_height=kw["target_height"], curvature=kw["curvature"])
        self._write_files(run)

        if self.replace.isChecked():
            self._drop_previous()
        self.last = run
        self._fill_results(run)

        run_id = run["run_id"]
        group = QgsProject.instance().layerTreeRoot().insertGroup(
            0, f"Viewshed {run['radius']:g} m ({run['time'][11:]})")
        group.setCustomProperty(RESULT_KEY, run_id)
        obs = QgsVectorLayer(os.path.join(run["dir"], "observers.gpkg"), "Observers", "ogr")
        if obs.isValid():
            self._add_layer(group, obs, True, run_id)
        if run["overlap"]:
            lyr = QgsRasterLayer(run["overlap"], overlap_name(rows))
            style_overlap(lyr, res["count"])
            self._add_layer(group, lyr, True, run_id)
        good = [r for r in rows if r["path"]]
        for r in good[:MAX_LAYERS]:
            label = f"{r['name']} ({r['height']:g} m)"
            for t, info in zip(r.get("targets", []), run["targets"]):
                lyr = QgsRasterLayer(t["path"], f"Visible {info['name']} - {label}")
                style_visible(lyr, info["color"], 190)
                self._add_layer(group, lyr, False, run_id)
            lyr = QgsRasterLayer(r["path"], label)
            style_visible(lyr, r["color"])
            self._add_layer(group, lyr, not run["overlap"], run_id)

        for b in (self.btn_copy, self.btn_report, self.btn_folder):
            b.setEnabled(True)
        notes = warning_texts(run)
        off = len(rows) - len(good)
        if off:
            notes.append(f"{off} result row(s) were skipped: outside the elevation raster or no value there.")
        if len(good) > MAX_LAYERS:
            notes.append(f"Only the first {MAX_LAYERS} viewsheds were added to the map; all files are in the folder.")
        if run["temporary"]:
            notes.insert(0, "these results are TEMPORARY. To keep them: save the project (Ctrl+S), then press Run again.")
        if run["reprojected"]:
            notes.append("The elevation raster was converted to a metric CRS for the calculation.")
        run["notes"], run["count"] = notes, len(good)
        self.run_line.setText(self._conditions(run))
        self.notes.setText("\n".join("Note: " + s for s in notes))
        self.notes.setVisible(bool(notes))
        self._set_stale(False)
        self.tabs.setCurrentIndex(1)
        self._say_done()

    @staticmethod
    def _conditions(run):
        return f"Radius {run['radius']:g} m · {run['dem']} · {run['time'][11:]}"

    def _say_done(self):
        """Success in the normal colour; only the notes are coloured."""
        run = self.last
        n = run["count"]
        done = f"Done: {n} visible-area layer{'' if n == 1 else 's'} added."
        if run.get("report"):
            done += " Report: viewshed_report.pdf in the output folder."
        rich, notes = f"<b>{html.escape(done)}</b>", run["notes"]
        if notes:
            more = " More notes are in the Results tab." if len(notes) > 1 else ""
            rich += f'<br><span style="color:{AMBER}">Note: {html.escape(notes[0] + more)}</span>'
        self._status(rich, "\n".join([done] + ["Note: " + s for s in notes]))

    @staticmethod
    def table_head(run):
        names = [t["name"] for t in run["targets"]]
        return (["Observer", "Eye (m)"] + [f"{n} visible (%)" for n in names]
                + ["All visible (%)", "All visible (km²)"] + [f"{n} visible (km²)" for n in names]
                + [f"{n} in radius (km²)" for n in names])

    @staticmethod
    def table_rows(run):
        """Result table as text, one list per row, in the order of table_head()."""
        out = []
        for r in run["rows"]:
            row = [r["name"], f"{r['height']:g}"]
            if r["path"] is None:
                row += [""] * len(run["targets"]) + ["no data", ""] + [""] * (2 * len(run["targets"]))
            else:
                ts = r["targets"]
                row += ["n/a" if t["percent"] is None else f"{t['percent']:.1f}" for t in ts]
                row += [f"{r['percent']:.1f}", f"{r['visible_km2']:.2f}"]
                row += [f"{t['visible_km2']:.2f}" for t in ts] + [f"{t['km2']:.2f}" for t in ts]
            out.append(row)
        return out

    def _fill_results(self, run):
        head, data = self.table_head(run), self.table_rows(run)
        self.results.setColumnCount(len(head))
        self.results.setHorizontalHeaderLabels(head)
        n = len(run["targets"])
        for i in range(n):
            self.results.horizontalHeaderItem(2 + i).setToolTip("Share of this target's area within the radius.")
        self.results.horizontalHeaderItem(2 + n).setToolTip(
            "Share of the whole area within the radius, land and water together.")
        self.results.setRowCount(len(data))
        for i, row in enumerate(data):
            for k, text in enumerate(row):
                it = QTableWidgetItem(text)
                if k:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.results.setItem(i, k, it)

    def copy_table(self, *_):
        lines = [[self._conditions(self.last)], self.table_head(self.last)] + self.table_rows(self.last)
        QApplication.clipboard().setText("\n".join("\t".join(x) for x in lines))
        if self.stale:
            self.say(f"Table copied. Note: it shows the previous run (radius {self.last['radius']:g} m).")
        else:
            self.say("Table copied. Paste it into a spreadsheet or a document.")

    def _write_files(self, run):
        crs = QgsCoordinateReferenceSystem.fromWkt(run["wkt"])
        run["crs"] = crs.authid() or crs.description()
        head = ["run_id", "observer", "x", "y", "crs", "eye_height_m", "ground_m", "visible_km2",
                "visible_pct", "radius_m", "height_seen_m", "cell_size_m", "curvature_refraction", "surface_type",
                "elevation_layer", "method", "plugin_version"]
        for t in run["targets"]:
            head += [f"{t['name']}: visible_km2", f"{t['name']}: visible_pct", f"{t['name']}: in_radius_km2"]

        def num(x, d):
            return "" if x is None else f"{x:.{d}f}"

        with open(os.path.join(run["dir"], "results.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(head)
            for r in run["rows"]:
                extra = []
                for t in r.get("targets", []):
                    extra += [num(t["visible_km2"], 4), num(t["percent"], 2), num(t["km2"], 4)]
                w.writerow([run["run_id"], r["name"], num(r["x"], 2), num(r["y"], 2), run["crs"],
                            f"{r['height']:g}", num(r.get("ground"), 2), num(r.get("visible_km2"), 4),
                            num(r.get("percent"), 2),
                            f"{run['radius']:g}", f"{run['target_height']:g}", f"{run['cell'][0]:.3f}",
                            "yes" if run["curvature"] else "no", run["terrain"], run["dem"],
                            run["method"], run["plugin_version"]] + extra)
        log = {k: run[k] for k in ("run_id", "time", "dem", "dem_source", "dem_crs", "terrain", "crs",
                                   "reprojected", "cell", "radius", "targets", "target_height",
                                   "curvature", "method", "warnings", "plugin_version", "qgis_version")}
        log["results"] = [{k: v for k, v in r.items() if k not in ("color", "site", "index")}
                          for r in run["rows"]]
        with open(os.path.join(run["dir"], "run_log.json"), "w", encoding="utf-8") as f:
            json.dump(log, f, ensure_ascii=False, indent=2)

        fields = QgsFields()
        fields.append(QgsField("name", QMetaType.Type.QString))
        cols = ("height", "ground", "visible_km2", "percent")
        for n in cols:
            fields.append(QgsField(n, QMetaType.Type.Double))
        opt = QgsVectorFileWriter.SaveVectorOptions()
        opt.driverName = "GPKG"
        wr = QgsVectorFileWriter.create(os.path.join(run["dir"], "observers.gpkg"), fields,
                                        Qgis.WkbType.Point, crs,
                                        QgsProject.instance().transformContext(), opt)
        for r in run["rows"]:
            f = QgsFeature(fields)
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(r["x"], r["y"])))
            f.setAttributes([r["name"]] + [r.get(n) for n in cols])
            wr.addFeature(f)
        del wr

    def make_report(self, *_):
        from . import report
        if self.last is None:
            return
        path = os.path.join(self.last["dir"], "viewshed_report.pdf")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report.create(self.last, path)
        except Exception as e:
            return self.say(f"The report could not be created: {e}", True)
        finally:
            QApplication.restoreOverrideCursor()
        self.last["report"] = path
        if self.stale:
            self.say(f"Report created from the previous run (radius {self.last['radius']:g} m).")
        else:
            self._say_done()

    def cleanup(self):
        if self.help is not None:
            self.help.close()
            self.help.deleteLater()
            self.help = None
        self._save_place()
        self.ready = False
        for signal, slot in self.links:
            signal.disconnect(slot)
        try:
            self.topLevelChanged.disconnect(self._floating_changed)  # removing the window is not docking it
        except TypeError:
            pass
        self._drop_task()
        self.btn_place.setChecked(False)
        self.clear_points()


def overlap_name(rows):
    """Short layer name; the report uses the longer overlap_title()."""
    one = len({r["site"] for r in rows}) == 1
    single = len({r["site"] for r in rows}) == len(rows)
    return "Overlap (eye heights)" if one else "Overlap (observers)" if single else "Overlap (observers and heights)"


def overlap_title(rows):
    """One observer with several heights is not 'several observers'."""
    one = len({r["site"] for r in rows}) == 1
    single = len({r["site"] for r in rows}) == len(rows)
    what = "eye heights" if one else "observers" if single else "observer-height pairs"
    return f"Number of {what} that see each cell"


def style_visible(lyr, color, alpha=150):
    c = QColor(color)
    c.setAlpha(alpha)
    lyr.setRenderer(QgsPalettedRasterRenderer(
        lyr.dataProvider(), 1, [QgsPalettedRasterRenderer.Class(1, c, "Visible")]))


def style_overlap(lyr, n, not_visible=True):
    """Colour 1..n; cell value 0 (analysed, seen by none) is grey, NoData (not analysed) stays clear."""
    a, b = QColor("#ffe08a"), QColor("#b10026")
    classes = [QgsPalettedRasterRenderer.Class(0, QColor(128, 128, 128, 90), "Not visible")] if not_visible else []
    for k in range(1, n + 1):
        t = (k - 1) / max(1, n - 1)
        c = QColor(*(round(x + (y - x) * t) for x, y in
                     ((a.red(), b.red()), (a.green(), b.green()), (a.blue(), b.blue()))), 175)
        classes.append(QgsPalettedRasterRenderer.Class(k, c, f"{k} of {n}"))
    lyr.setRenderer(QgsPalettedRasterRenderer(lyr.dataProvider(), 1, classes))
