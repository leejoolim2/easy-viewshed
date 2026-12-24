# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Joolim Lee
"""Plugin entry point: one toolbar button that opens the Easy Viewshed window."""
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QAction, QIcon

MENU = "Easy Viewshed"


class EasyViewshedPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.action = None
        self.help_action = None

    def initGui(self):
        icon = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        self.action = QAction(icon, MENU, self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.triggered.connect(self.toggle)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToRasterMenu(MENU, self.action)
        self.help_action = QAction("Help", self.iface.mainWindow())
        self.help_action.triggered.connect(self.show_help)
        self.iface.addPluginToRasterMenu(MENU, self.help_action)

    def toggle(self, *_):
        if self.dock is None:
            from .dock import ViewshedDock
            self.dock = ViewshedDock(self.iface)
            self.dock.visibilityChanged.connect(self.action.setChecked)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
            self.dock.open_first_time()
            self.action.setChecked(True)
            return
        # A docked window tabbed behind another one is not "user visible": bring it to the front.
        show = not self.dock.isUserVisible()
        self.dock.setUserVisible(show)
        self.action.setChecked(show)

    def show_help(self, *_):
        if self.dock is None or not self.dock.isUserVisible():
            self.toggle()
        self.dock.show_help()

    def unload(self):
        if self.dock is not None:
            self.dock.cleanup()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        self.iface.removePluginRasterMenu(MENU, self.action)
        self.iface.removePluginRasterMenu(MENU, self.help_action)
        self.iface.removeToolBarIcon(self.action)
