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
QCT GIS2DXF Exporter
Part of the QCivilTools (QCT) suite -- github.com/QCivilTools

Author: Dat Vu <datmast@gmail.com>
"""

import os
import shutil
import sys


def _purge_pycache():
    """Drop stale bytecode so a reinstall never runs the previous version."""
    here = os.path.dirname(__file__)
    for root, dirs, _files in os.walk(here):
        for d in list(dirs):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
                dirs.remove(d)


def _purge_modules():
    """
    Evict our own submodules from sys.modules.

    Clearing __pycache__ is not enough on its own. When QGIS reloads a plugin
    it re-runs classFactory(), but any submodule already imported
    (qct_gis2dxf.raster_export and friends) is still sitting in
    sys.modules and gets handed straight back -- so a freshly installed ZIP
    keeps running the previous session's code until QGIS is restarted.
    Dropping the entries forces a genuine re-import.

    The package itself is deliberately left alone: it is the module currently
    executing.
    """
    prefix = __name__ + "."
    for name in [m for m in list(sys.modules) if m.startswith(prefix)]:
        del sys.modules[name]


def classFactory(iface):  # noqa: N802  (QGIS API name)
    _purge_pycache()
    _purge_modules()
    from .qct_gis2dxf import QctGis2DxfExporter
    return QctGis2DxfExporter(iface)
