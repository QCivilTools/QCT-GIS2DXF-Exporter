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
QCT GIS2DXF Exporter -- qct_log

One place to record non-fatal failures.

Swallowing an exception with a bare ``pass`` throws away the only evidence
that something went wrong. These are genuinely non-fatal -- a rubber band that
would not take a dash pattern, a geometry that would not buffer -- so the
export should continue, but the reason belongs in the QGIS message log where
it can be found afterwards.

Author: Dat Vu
"""

from qgis.core import Qgis, QgsMessageLog

LOG_TAG = "QCT GIS2DXF"


def debug(context, exc):
    """Record a non-fatal failure against the plugin's log tag."""
    try:
        QgsMessageLog.logMessage("%s: %s" % (context, exc), LOG_TAG,
                                 Qgis.MessageLevel.Info)
    except Exception:
        # The logger itself is unavailable; there is nowhere left to report to.
        return
