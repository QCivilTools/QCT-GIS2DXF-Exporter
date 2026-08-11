# -*- coding: utf-8 -*-
#
# QCT GIS2DXF Exporter -- part of the QCivilTools (QCT) suite
# Copyright (C) 2026 Dat Vu <datmast@gmail.com>
#
# This program is free software; you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the Free
# Software Foundation; either version 2 of the License, or (at your option)
# any later version. See the LICENSE file for details.
#
"""
QCT GIS2DXF Exporter -- plugin entry point

Registers the tool on the shared top-level QCivilTools menu and toolbar so it
sits alongside the rest of the QCT suite rather than under Plugins -> ... .

Author: Dat Vu
"""

import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from . import qct_log
from .dialog import DxfExportDialog
from .qct_menu import (
    add_to_qct_menu,
    add_to_qct_toolbar,
    remove_from_qct_menu,
    remove_from_qct_toolbar,
)

PLUGIN_TITLE = "GIS2DXF Exporter"
SHORT_LABEL = "DXF"


class QctGis2DxfExporter(object):

    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.action = None
        self.dialog = None

    # ------------------------------------------------------------- QGIS API

    def initGui(self):
        icon_path = os.path.join(self.plugin_dir, "resources", "icon.png")
        icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()

        self.action = QAction(icon, PLUGIN_TITLE, self.iface.mainWindow())
        self.action.setObjectName("QctGis2DxfExporterAction")
        self.action.setIconText(SHORT_LABEL)
        self.action.setToolTip(
            "QCT GIS2DXF Exporter\n"
            "Export vector and raster layers to DXF with image xrefs")
        self.action.setStatusTip(
            "Export vector and raster layers to a DXF with image xrefs")
        self.action.setWhatsThis(
            "Exports any mix of QGIS vector and raster layers to a single "
            "AutoCAD DXF, clipped to a crop box, with rasters attached as "
            "image xrefs.")
        self.action.triggered.connect(self.run)

        add_to_qct_menu(self.iface, self.action)
        add_to_qct_toolbar(self.iface, self.action)

    def unload(self):
        if self.dialog is not None:
            try:
                self.dialog.close()
                self.dialog.deleteLater()
            except Exception as exc:
                qct_log.debug("plugin", exc)
            self.dialog = None
        if self.action is not None:
            remove_from_qct_menu(self.iface, self.action)
            remove_from_qct_toolbar(self.iface, self.action)
            self.action.deleteLater()
            self.action = None

    # ----------------------------------------------------------------- run

    def run(self):
        if self.dialog is None:
            self.dialog = DxfExportDialog(self.iface, self.iface.mainWindow())
        else:
            self.dialog.reload_layers()
        self.dialog.show()      # non-modal: the map canvas stays usable
        self.dialog.raise_()
        self.dialog.activateWindow()
