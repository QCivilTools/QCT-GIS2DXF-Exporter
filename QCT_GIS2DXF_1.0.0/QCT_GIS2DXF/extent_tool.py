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
QCT GIS2DXF Exporter -- extent_tool

Rubber-band rectangle map tool for drawing the export crop box, plus a
persistent preview band that shows the current box on the canvas.

Follows the QCT map-tool pattern: remember the previous tool on activation,
guard re-entry with _active, restore the previous tool once the box is drawn.

Author: Dat Vu
"""

from . import qct_log
from qgis.core import QgsGeometry, QgsPointXY, QgsRectangle, QgsWkbTypes
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor


def _geom_type_polygon():
    return QgsWkbTypes.GeometryType.PolygonGeometry


def _mouse_left():
    return Qt.MouseButton.LeftButton


def _pen_dash():
    return Qt.PenStyle.DashLine


def _cursor_cross():
    return Qt.CursorShape.CrossCursor


def make_band(canvas, colour=(255, 0, 0), width=2, fill_alpha=25, dashed=False):
    band = QgsRubberBand(canvas, _geom_type_polygon())
    r, g, b = colour
    band.setColor(QColor(r, g, b, 220))
    band.setFillColor(QColor(r, g, b, fill_alpha))
    band.setWidth(width)
    if dashed:
        try:
            band.setLineStyle(_pen_dash())
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("extent tool", exc)
    return band


def show_rect(band, rect):
    """Draw a QgsRectangle into an existing rubber band."""
    band.reset(_geom_type_polygon())
    if rect is None or rect.isEmpty():
        return
    pts = [QgsPointXY(rect.xMinimum(), rect.yMinimum()),
           QgsPointXY(rect.xMaximum(), rect.yMinimum()),
           QgsPointXY(rect.xMaximum(), rect.yMaximum()),
           QgsPointXY(rect.xMinimum(), rect.yMaximum())]
    for i, p in enumerate(pts):
        band.addPoint(p, i == len(pts) - 1)


class CropBoxTool(QgsMapTool):
    """Click-drag a rectangle; emits extentChosen(QgsRectangle) in canvas CRS."""

    extentChosen = pyqtSignal(QgsRectangle)
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super(CropBoxTool, self).__init__(canvas)
        self.canvas = canvas
        self._band = make_band(canvas, (255, 0, 0), 2, 25)
        self._start = None
        self._dragging = False
        self._active = False
        self._prev_tool = None
        self.setCursor(_cursor_cross())

    # ---------------------------------------------------------- lifecycle --

    def activate(self):
        super(CropBoxTool, self).activate()
        if not self._active:
            self._active = True

    def remember_previous(self):
        """Call immediately before canvas.setMapTool(self)."""
        cur = self.canvas.mapTool()
        if cur is not self:
            self._prev_tool = cur

    def deactivate(self):
        self._band.reset(_geom_type_polygon())
        self._start = None
        self._dragging = False
        self._active = False
        super(CropBoxTool, self).deactivate()

    def _restore(self):
        self._band.reset(_geom_type_polygon())
        if self._prev_tool is not None:
            self.canvas.setMapTool(self._prev_tool)
        else:
            self.canvas.unsetMapTool(self)

    # ------------------------------------------------------------- events --

    def canvasPressEvent(self, event):
        if event.button() != _mouse_left():
            return
        self._start = self.toMapCoordinates(event.pos())
        self._dragging = True
        self._band.reset(_geom_type_polygon())

    def canvasMoveEvent(self, event):
        if not self._dragging or self._start is None:
            return
        cur = self.toMapCoordinates(event.pos())
        show_rect(self._band, QgsRectangle(self._start, cur))

    def canvasReleaseEvent(self, event):
        if not self._dragging or self._start is None:
            return
        self._dragging = False
        cur = self.toMapCoordinates(event.pos())
        rect = QgsRectangle(self._start, cur)
        self._start = None
        if rect.width() <= 0 or rect.height() <= 0:
            self._restore()
            self.cancelled.emit()
            return
        self.extentChosen.emit(rect)
        self._restore()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._dragging = False
            self._start = None
            self._restore()
            self.cancelled.emit()

    def isTransient(self):
        return False

    def isEditTool(self):
        return False


class CropPolygonTool(QgsMapTool):
    """
    Click vertices to build a clip polygon; right-click or double-click to
    close it. Emits polygonChosen(QgsGeometry) in canvas CRS.

    Backspace removes the last vertex, Esc abandons the whole thing.
    """

    polygonChosen = pyqtSignal(QgsGeometry)
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super(CropPolygonTool, self).__init__(canvas)
        self.canvas = canvas
        self._band = make_band(canvas, (255, 0, 0), 2, 25)
        self._temp = make_band(canvas, (255, 140, 0), 1, 0, dashed=True)
        self._points = []
        self._active = False
        self._prev_tool = None
        self.setCursor(_cursor_cross())

    # ---------------------------------------------------------- lifecycle --

    def activate(self):
        super(CropPolygonTool, self).activate()
        self._active = True

    def remember_previous(self):
        cur = self.canvas.mapTool()
        if cur is not self:
            self._prev_tool = cur

    def deactivate(self):
        self._reset_bands()
        self._points = []
        self._active = False
        super(CropPolygonTool, self).deactivate()

    def _reset_bands(self):
        self._band.reset(_geom_type_polygon())
        self._temp.reset(_geom_type_polygon())

    def _restore(self):
        self._reset_bands()
        self._points = []
        if self._prev_tool is not None:
            self.canvas.setMapTool(self._prev_tool)
        else:
            self.canvas.unsetMapTool(self)

    # ------------------------------------------------------------ drawing --

    def _redraw(self, hover=None):
        self._temp.reset(_geom_type_polygon())
        pts = list(self._points)
        if hover is not None:
            pts.append(hover)
        if len(pts) < 2:
            return
        for i, p in enumerate(pts):
            self._temp.addPoint(QgsPointXY(p), i == len(pts) - 1)

    def _finish(self):
        if len(self._points) < 3:
            return False
        ring = [QgsPointXY(p) for p in self._points]
        ring.append(ring[0])
        geom = QgsGeometry.fromPolygonXY([ring])
        if geom is None or geom.isEmpty():
            return False
        if not geom.isGeosValid():
            fixed = geom.makeValid()
            if fixed is not None and not fixed.isEmpty():
                geom = fixed
        self.polygonChosen.emit(geom)
        self._restore()
        return True

    # ------------------------------------------------------------- events --

    def canvasPressEvent(self, event):
        pass

    def canvasReleaseEvent(self, event):
        if event.button() == _mouse_left():
            self._points.append(self.toMapCoordinates(event.pos()))
            self._redraw()
        else:
            if not self._finish():
                self._restore()
                self.cancelled.emit()

    def canvasDoubleClickEvent(self, event):
        # The double click also delivered a release, so the vertex is already
        # in the list -- just close the ring.
        if not self._finish():
            self._restore()
            self.cancelled.emit()

    def canvasMoveEvent(self, event):
        if self._points:
            self._redraw(self.toMapCoordinates(event.pos()))

    def keyPressEvent(self, event):
        esc = Qt.Key.Key_Escape
        backspace = Qt.Key.Key_Backspace
        enter = Qt.Key.Key_Return
        if event.key() == esc:
            self._restore()
            self.cancelled.emit()
        elif event.key() == backspace and self._points:
            self._points.pop()
            self._redraw()
        elif event.key() == enter:
            if not self._finish():
                self._restore()
                self.cancelled.emit()

    def isTransient(self):
        return False

    def isEditTool(self):
        return False


def show_geometry(band, geom):
    """Draw a QgsGeometry (polygon) into a rubber band."""
    band.reset(_geom_type_polygon())
    if geom is None or geom.isEmpty():
        return
    band.setToGeometry(geom, None)
