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
QCT GIS2DXF Exporter -- dialog

Non-modal export dialog: pick vector + raster layers, define a crop box
(drawn on the canvas or typed in), and write a single DXF with the rasters
attached as image xrefs.

Author: Dat Vu
"""

import os
import time
import traceback

from qgis.core import (
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsColorButton, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QSettings, Qt
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import qct_log
from .dxf_writer import DxfDocument, sanitize_name
from .extent_tool import (
    CropBoxTool,
    CropPolygonTool,
    make_band,
    show_geometry,
    show_rect,
)
from .help_dialog import HelpDialog
from .raster_export import (
    RasterSpec,
    export_raster_layer,
    native_pixel_size,
    clear_image_folder,
    new_image_session,
)
from .vector_export import VectorSpec, export_vector_layer


# ------------------------------------------------------------ Qt enum shims

def _checked():
    return Qt.CheckState.Checked


def _unchecked():
    return Qt.CheckState.Unchecked


def _item_flag(name):
    return getattr(Qt.ItemFlag, name)


def _stretch():
    return QHeaderView.ResizeMode.Stretch


def _resize_to_contents():
    return QHeaderView.ResizeMode.ResizeToContents


SETTINGS_KEY = "QCivilTools/Gis2Dxf"


def _scrollable(widget):
    """Wrap a tab page so it can be scrolled when the window is short."""
    area = QScrollArea()
    area.setWidget(widget)
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    return area


def _interactive():
    return QHeaderView.ResizeMode.Interactive


def _vertical():
    return Qt.Orientation.Vertical


def _scroll_per_pixel():
    return QAbstractItemView.ScrollMode.ScrollPerPixel


def _tune_table(table, stretch_col):
    """
    Columns sized to their contents with a horizontal scrollbar, rather than
    squeezed to fit. Stretch mode makes seven columns unreadable on a laptop.
    """
    header = table.horizontalHeader()
    header.setSectionResizeMode(_interactive())
    header.setMinimumSectionSize(70)
    header.setStretchLastSection(False)
    table.resizeColumnsToContents()
    header.setSectionResizeMode(stretch_col, _stretch())
    table.setHorizontalScrollMode(_scroll_per_pixel())
    table.setVerticalScrollMode(_scroll_per_pixel())
    table.setMinimumHeight(120)


def _is_point_geometry(layer):
    """Compare a layer's geometry type against Point, surviving the
    3.36+ move of this enum from QgsWkbTypes.GeometryType to
    Qgis.GeometryType (same underlying integer value either way)."""
    gt = layer.geometryType()
    try:
        return gt == QgsWkbTypes.GeometryType.PointGeometry
    except TypeError:
        return int(gt) == 0


def _is_polygon_geometry(layer):
    """Compare a layer's geometry type against Polygon, surviving the
    3.36+ move of this enum from QgsWkbTypes.GeometryType to
    Qgis.GeometryType (same underlying integer value either way)."""
    gt = layer.geometryType()
    try:
        return gt == QgsWkbTypes.GeometryType.PolygonGeometry
    except TypeError:
        return int(gt) == 2


def _no_selection():
    return QAbstractItemView.SelectionMode.NoSelection


# ------------------------------------------------------------------ dialog

class DxfExportDialog(QDialog):

    (V_COL_NAME, V_COL_DXF, V_COL_COLOUR, V_COL_Z, V_COL_LABEL, V_COL_SPLIT,
     V_COL_BLOCK) = range(7)
    (R_COL_NAME, R_COL_DXF, R_COL_MODE, R_COL_COLOUR, R_COL_BW, R_COL_PX,
     R_COL_FMT) = range(7)

    def __init__(self, iface, parent=None):
        super(DxfExportDialog, self).__init__(parent)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.setWindowTitle("QCT GIS2DXF Exporter")
        self.setModal(False)                 # keep the map canvas usable
        # Small enough to fit a laptop screen; every tab scrolls, so the
        # window can be dragged smaller still without hiding controls.
        self.setMinimumSize(620, 380)
        self.resize(960, 720)

        self._cancel = False
        self._running = False
        self._box_band = make_band(self.canvas, (255, 0, 0), 2, 20, dashed=True)
        self._tool = None
        self._poly_tool = None
        self._help = None
        self._clip_geom = None       # QgsGeometry polygon
        self._clip_crs = None        # CRS the polygon is stored in
        self._clip_band = make_band(self.canvas, (0, 140, 255), 2, 30)

        self._build_ui()
        self._restore_geometry()
        self.reload_layers()
        self.use_canvas_extent()

    # ------------------------------------------------------------------ UI

    def _restore_geometry(self):
        try:
            saved = QSettings().value(SETTINGS_KEY + "/geometry")
            if saved:
                self.restoreGeometry(saved)
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("dialog", exc)

    def _save_geometry(self):
        try:
            QSettings().setValue(SETTINGS_KEY + "/geometry",
                                 self.saveGeometry())
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("dialog", exc)

    def _build_ui(self):
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self.tabs.addTab(self._build_layers_tab(), "Layers")
        self.tabs.addTab(_scrollable(self._build_extent_tab()),
                         "Crop box && options")
        self.tabs.addTab(self._build_log_tab(), "Log")

        # ---- output row ----
        out = QHBoxLayout()
        out.addWidget(QLabel("Output DXF:"))
        self.ed_output = QLineEdit()
        self.ed_output.setPlaceholderText("C:/path/to/export.dxf")
        out.addWidget(self.ed_output, 1)
        btn_browse = QPushButton("Browse…")
        btn_browse.clicked.connect(self.browse_output)
        out.addWidget(btn_browse)
        root.addLayout(out)

        self.progress = QProgressBar()
        self.progress.setValue(0)
        root.addWidget(self.progress)

        btns = QHBoxLayout()
        btn_help = QPushButton("Help")
        btn_help.setToolTip("How the tool works, and what to try when CAD "
                            "will not open the drawing")
        btn_help.clicked.connect(self.show_help)
        btns.addWidget(btn_help)
        self.lbl_status = QLabel("")
        btns.addWidget(self.lbl_status, 1)
        self.btn_export = QPushButton("Export DXF")
        self.btn_export.setDefault(True)
        self.btn_export.clicked.connect(self.run_export)
        btns.addWidget(self.btn_export)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._request_cancel)
        btns.addWidget(self.btn_cancel)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.close)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _build_layers_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        bar = QHBoxLayout()
        btn_reload = QPushButton("Reload from project")
        btn_reload.clicked.connect(self.reload_layers)
        bar.addWidget(btn_reload)
        btn_all = QPushButton("Check all")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        bar.addWidget(btn_all)
        btn_none = QPushButton("Uncheck all")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        bar.addWidget(btn_none)
        btn_vis = QPushButton("Only visible layers")
        btn_vis.clicked.connect(self._check_visible_only)
        bar.addWidget(btn_vis)
        bar.addStretch(1)
        lay.addLayout(bar)

        gb_v = QGroupBox("Vector layers")
        vl = QVBoxLayout(gb_v)
        self.tbl_vec = QTableWidget(0, 7)
        self.tbl_vec.setHorizontalHeaderLabels(
            ["Layer", "DXF layer", "Colour", "Elevation", "Label field",
             "Split layer by field", "Point block"])
        self.tbl_vec.verticalHeader().setVisible(False)
        self.tbl_vec.setSelectionMode(_no_selection())
        vl.addWidget(self.tbl_vec)

        gb_r = QGroupBox("Raster layers  (written as image xrefs)")
        rl = QVBoxLayout(gb_r)
        self.tbl_ras = QTableWidget(0, 7)
        self.tbl_ras.setHorizontalHeaderLabels(
            ["Layer", "DXF layer", "Source", "Colour", "+ B&&W copy",
             "Pixel size (map units)", "Format"])
        self.tbl_ras.verticalHeader().setVisible(False)
        self.tbl_ras.setSelectionMode(_no_selection())
        rl.addWidget(self.tbl_ras)

        split = QSplitter(_vertical())
        split.addWidget(gb_v)
        split.addWidget(gb_r)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)
        return w

    def _build_extent_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        # -------------------------------------------------------- crop box
        gb = QGroupBox("Crop box")
        g = QGridLayout(gb)

        self.btn_draw = QPushButton("Draw box on map…")
        self.btn_draw.clicked.connect(self.start_draw)
        g.addWidget(self.btn_draw, 0, 0)

        btn_canvas = QPushButton("Use canvas extent")
        btn_canvas.clicked.connect(self.use_canvas_extent)
        g.addWidget(btn_canvas, 0, 1)

        btn_layers = QPushButton("Use checked layers extent")
        btn_layers.clicked.connect(self.use_layers_extent)
        g.addWidget(btn_layers, 0, 2)

        self.cb_show_box = QCheckBox("Show on canvas")
        self.cb_show_box.setChecked(True)
        self.cb_show_box.toggled.connect(self._refresh_band)
        g.addWidget(self.cb_show_box, 0, 3)

        self.btn_poly = QPushButton("Draw polygon on map…")
        self.btn_poly.setToolTip(
            "Click each vertex; right-click or double-click to close.\n"
            "Backspace removes the last vertex, Esc cancels.")
        self.btn_poly.clicked.connect(self.start_draw_polygon)
        g.addWidget(self.btn_poly, 1, 0)

        btn_sel = QPushButton("Use selected polygon")
        btn_sel.setToolTip(
            "Use the selected feature(s) of the active polygon layer "
            "as the clip boundary.")
        btn_sel.clicked.connect(self.use_selected_polygon)
        g.addWidget(btn_sel, 1, 1)

        self.btn_clear_poly = QPushButton("Clear polygon")
        self.btn_clear_poly.clicked.connect(self.clear_polygon)
        self.btn_clear_poly.setEnabled(False)
        g.addWidget(self.btn_clear_poly, 1, 2)

        self.lbl_poly = QLabel("Clip: rectangle")
        g.addWidget(self.lbl_poly, 1, 3)

        self.ed_xmin = self._coord_edit()
        self.ed_ymin = self._coord_edit()
        self.ed_xmax = self._coord_edit()
        self.ed_ymax = self._coord_edit()
        g.addWidget(QLabel("X min"), 2, 0); g.addWidget(self.ed_xmin, 2, 1)
        g.addWidget(QLabel("Y min"), 2, 2); g.addWidget(self.ed_ymin, 2, 3)
        g.addWidget(QLabel("X max"), 3, 0); g.addWidget(self.ed_xmax, 3, 1)
        g.addWidget(QLabel("Y max"), 3, 2); g.addWidget(self.ed_ymax, 3, 3)

        g.addWidget(QLabel("Buffer (map units)"), 4, 0)
        self.sp_buffer = QDoubleSpinBox()
        self.sp_buffer.setRange(0.0, 1e7)
        self.sp_buffer.setDecimals(2)
        self.sp_buffer.setValue(0.0)
        g.addWidget(self.sp_buffer, 4, 1)

        g.addWidget(QLabel("Output CRS"), 4, 2)
        self.crs_widget = QgsProjectionSelectionWidget()
        self.crs_widget.setCrs(QgsProject.instance().crs())
        self.crs_widget.crsChanged.connect(self._crs_changed)
        g.addWidget(self.crs_widget, 4, 3)

        self.lbl_box = QLabel("")
        f = QFont(); f.setItalic(True)
        self.lbl_box.setFont(f)
        g.addWidget(self.lbl_box, 5, 0, 1, 4)
        lay.addWidget(gb)

        # ------------------------------------------------------- vector opts
        gb_v = QGroupBox("Vector options")
        fv = QFormLayout(gb_v)
        self.cb_clip = QCheckBox("Clip geometries to the crop box")
        self.cb_clip.setChecked(True)
        fv.addRow(self.cb_clip)
        self.cb_selected = QCheckBox("Selected features only (where a selection exists)")
        fv.addRow(self.cb_selected)
        self.cb_hatch = QCheckBox("Fill polygons with a solid HATCH")
        fv.addRow(self.cb_hatch)
        self.sp_hatch_tr = QSpinBox()
        self.sp_hatch_tr.setRange(0, 90)
        self.sp_hatch_tr.setValue(50)
        self.sp_hatch_tr.setSuffix(" %")
        fv.addRow("Hatch transparency", self.sp_hatch_tr)
        self.cb_lw = QCheckBox("Carry symbol line width across as DXF lineweight")
        self.cb_lw.setChecked(True)
        fv.addRow(self.cb_lw)
        self.sp_text = QDoubleSpinBox()
        self.sp_text.setRange(0.01, 1000.0)
        self.sp_text.setDecimals(2)
        self.sp_text.setValue(2.5)
        fv.addRow("Label text height (map units)", self.sp_text)
        self.cmb_attr = QComboBox()
        self.cmb_attr.addItem("All fields", VectorSpec.ATTR_ALL)
        self.cmb_attr.addItem("No attributes", VectorSpec.ATTR_NONE)
        fv.addRow("Block attributes", self.cmb_attr)
        self.cb_attr_vis = QCheckBox("Show block attributes in the drawing")
        self.cb_attr_vis.setToolTip(
            "Off by default: the values are still stored and extractable, "
            "they just do not clutter the plot.")
        fv.addRow(self.cb_attr_vis)
        self.sp_block = QDoubleSpinBox()
        self.sp_block.setRange(0.01, 10000.0)
        self.sp_block.setDecimals(3)
        self.sp_block.setValue(1.0)
        fv.addRow("Block marker size (map units)", self.sp_block)
        self.sp_attr_h = QDoubleSpinBox()
        self.sp_attr_h.setRange(0.01, 1000.0)
        self.sp_attr_h.setDecimals(2)
        self.sp_attr_h.setValue(0.6)
        fv.addRow("Attribute text height (map units)", self.sp_attr_h)

        self.sp_zoff = QDoubleSpinBox()
        self.sp_zoff.setRange(-10000.0, 10000.0)
        self.sp_zoff.setDecimals(3)
        fv.addRow("Elevation offset", self.sp_zoff)
        lay.addWidget(gb_v)

        # ------------------------------------------------------- raster opts
        gb_r = QGroupBox("Raster / image xref options")
        fr = QFormLayout(gb_r)
        self.cb_relpath = QCheckBox("Write relative image paths into the DXF")
        self.cb_relpath.setChecked(True)
        fr.addRow(self.cb_relpath)
        self.cb_frame = QCheckBox("Show image frame in CAD")
        fr.addRow(self.cb_frame)
        self.sp_bright = self._spin(0, 100, 50)
        fr.addRow("Brightness", self.sp_bright)
        self.sp_contrast = self._spin(0, 100, 50)
        fr.addRow("Contrast", self.sp_contrast)
        self.sp_fade = self._spin(0, 100, 0)
        fr.addRow("Fade", self.sp_fade)
        self.sp_jpg = self._spin(10, 100, 85)
        fr.addRow("JPEG quality", self.sp_jpg)
        self.cmb_grey = QComboBox()
        self.cmb_grey.addItem("Lightness  (matches QGIS Colorize)",
                              RasterSpec.LIGHTNESS)
        self.cmb_grey.addItem("Luminosity", RasterSpec.LUMINOSITY)
        self.cmb_grey.addItem("Average", RasterSpec.AVERAGE)
        self.cmb_grey.setToolTip(
            "How a pixel is reduced to a single value, matching the three "
            "methods QGIS offers.")
        fr.addRow("Greyscale method", self.cmb_grey)

        self.btn_colorize = QgsColorButton()
        self.btn_colorize.setColor(QColor(0, 0, 0))
        self.btn_colorize.setToolTip(
            "Tint for the Black & white (colorize) mode. Black gives plain "
            "monochrome; any other colour tints the image, exactly as the "
            "QGIS Colorize option does.")
        fr.addRow("Colorize colour", self.btn_colorize)

        self.sp_strength = self._spin(0, 100, 100)
        self.sp_strength.setSuffix(" %")
        self.sp_strength.setToolTip(
            "0 leaves the original colours, 100 fully colorized -- the same "
            "Strength slider as in QGIS.")
        fr.addRow("Colorize strength", self.sp_strength)

        self.sp_mono = self._spin(1, 254, 128)
        self.sp_mono.setToolTip(
            "Cut-off for the Threshold (1-bit) mode only. Lower keeps more "
            "detail dark, higher keeps more white.")
        fr.addRow("Threshold (1-bit) cut-off", self.sp_mono)
        lay.addWidget(gb_r)

        # ---------------------------------------------------------- general
        gb_g = QGroupBox("Drawing")
        fg = QFormLayout(gb_g)
        self.cmb_units = QComboBox()
        for label, code in (("Metres", 6), ("Millimetres", 4), ("Feet", 2),
                            ("US survey feet", 21), ("Unitless", 0)):
            self.cmb_units.addItem(label, code)
        fg.addRow("$INSUNITS", self.cmb_units)
        self.cb_minimal = QCheckBox(
            "Maximum compatibility (omit LAYOUT / paper-space objects)")
        self.cb_minimal.setToolTip(
            "Writes the leanest legal AC1015 file. Try this if your CAD "
            "refuses to open the DXF.")
        fg.addRow(self.cb_minimal)
        self.cb_open = QCheckBox("Open the output folder when finished")
        self.cb_open.setChecked(True)
        fg.addRow(self.cb_open)
        lay.addWidget(gb_g)

        lay.addStretch(1)
        return w

    def _build_log_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(5000)
        lay.addWidget(self.txt_log)
        row = QHBoxLayout()
        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self.txt_log.clear)
        row.addStretch(1)
        row.addWidget(btn_clear)
        lay.addLayout(row)
        return w

    @staticmethod
    def _spin(lo, hi, val):
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setValue(val)
        return sp

    def _coord_edit(self):
        ed = QLineEdit()
        ed.editingFinished.connect(self._refresh_band)
        return ed

    # -------------------------------------------------------------- layers

    def reload_layers(self):
        vec, ras = [], []
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer) and lyr.isValid():
                vec.append(lyr)
            elif isinstance(lyr, QgsRasterLayer) and lyr.isValid():
                ras.append(lyr)
        vec.sort(key=lambda x: x.name().lower())
        ras.sort(key=lambda x: x.name().lower())
        self._fill_vector_table(vec)
        self._fill_raster_table(ras)
        self.log("Loaded %d vector and %d raster layer(s) from the project."
                 % (len(vec), len(ras)))

    def _fill_vector_table(self, layers):
        t = self.tbl_vec
        t.setRowCount(0)
        for lyr in layers:
            r = t.rowCount()
            t.insertRow(r)

            it = QTableWidgetItem(lyr.name())
            it.setFlags(it.flags() | _item_flag("ItemIsUserCheckable"))
            it.setCheckState(_checked() if self._is_visible(lyr) else _unchecked())
            it.setData(Qt.ItemDataRole.UserRole, lyr.id())
            t.setItem(r, self.V_COL_NAME, it)

            t.setItem(r, self.V_COL_DXF, QTableWidgetItem(sanitize_name(lyr.name())))

            cmb_c = QComboBox()
            cmb_c.addItem("From symbology", VectorSpec.COLOR_SYMBOL)
            cmb_c.addItem("Black", VectorSpec.COLOR_BLACK)
            cmb_c.addItem("ByLayer", VectorSpec.COLOR_BYLAYER)
            t.setCellWidget(r, self.V_COL_COLOUR, cmb_c)

            cmb_z = QComboBox()
            has_z = QgsWkbTypes.hasZ(lyr.wkbType())
            cmb_z.addItem("2D (flat)", (VectorSpec.Z_NONE, None))
            cmb_z.addItem("Geometry Z", (VectorSpec.Z_GEOM, None))
            for fld in lyr.fields():
                if fld.isNumeric():
                    cmb_z.addItem("Field: " + fld.name(),
                                  (VectorSpec.Z_FIELD, fld.name()))
            cmb_z.setCurrentIndex(1 if has_z else 0)
            t.setCellWidget(r, self.V_COL_Z, cmb_z)

            cmb_l = QComboBox()
            cmb_l.addItem("— none —", None)
            for fld in lyr.fields():
                cmb_l.addItem(fld.name(), fld.name())
            t.setCellWidget(r, self.V_COL_LABEL, cmb_l)

            cmb_s = QComboBox()
            cmb_s.addItem("— none —", None)
            for fld in lyr.fields():
                cmb_s.addItem(fld.name(), fld.name())
            t.setCellWidget(r, self.V_COL_SPLIT, cmb_s)

            cmb_b = QComboBox()
            is_point = _is_point_geometry(lyr)
            cmb_b.addItem("— none —", VectorSpec.BLOCK_NONE)
            if is_point:
                for shape, label in (("cross", "Cross"),
                                     ("circle", "Circle"),
                                     ("circle_cross", "Circle + cross"),
                                     ("square", "Square"),
                                     ("triangle", "Triangle"),
                                     ("dot", "Dot")):
                    cmb_b.addItem(label, shape)
                cmb_b.setToolTip(
                    "Insert each point as a block carrying its field values "
                    "as attributes,\nso CAD can extract them with ATTEXT or "
                    "data extraction.")
            else:
                cmb_b.setEnabled(False)
                cmb_b.setToolTip("Point layers only.")
            t.setCellWidget(r, self.V_COL_BLOCK, cmb_b)

        _tune_table(t, self.V_COL_NAME)

    def _fill_raster_table(self, layers):
        t = self.tbl_ras
        t.setRowCount(0)
        target = (self.crs_widget.crs() if hasattr(self, "crs_widget")
                  else QgsProject.instance().crs())
        for lyr in layers:
            r = t.rowCount()
            t.insertRow(r)

            it = QTableWidgetItem(lyr.name())
            it.setFlags(it.flags() | _item_flag("ItemIsUserCheckable"))
            it.setCheckState(_checked() if self._is_visible(lyr) else _unchecked())
            it.setData(Qt.ItemDataRole.UserRole, lyr.id())
            t.setItem(r, self.R_COL_NAME, it)

            t.setItem(r, self.R_COL_DXF,
                      QTableWidgetItem(sanitize_name("IMG_" + lyr.name())))

            cmb_m = QComboBox()
            cmb_m.addItem("Styled render (as shown in QGIS)", RasterSpec.MODE_STYLED)
            cmb_m.addItem("Source pixels (GeoTIFF clip)", RasterSpec.MODE_SOURCE)
            t.setCellWidget(r, self.R_COL_MODE, cmb_m)

            cmb_c = QComboBox()
            cmb_c.addItem("Colour", RasterSpec.COLOUR)
            cmb_c.addItem("Greyscale", RasterSpec.GREY)
            cmb_c.addItem("Black & white (colorize)", RasterSpec.BW)
            cmb_c.addItem("Threshold (1-bit)", RasterSpec.THRESHOLD)
            cmb_c.setToolTip(
                "Black & white (colorize) matches the QGIS Hue/Saturation "
                "Colorize option with black at 100%:\neach pixel keeps its "
                "lightness, so the full tonal range survives.\n\n"
                "Threshold (1-bit) forces every pixel to pure black or white "
                "-- only useful for scanned line drawings.")
            t.setCellWidget(r, self.R_COL_COLOUR, cmb_c)

            bw = QTableWidgetItem("")
            bw.setFlags(bw.flags() | _item_flag("ItemIsUserCheckable"))
            bw.setCheckState(_unchecked())
            bw.setToolTip(
                "Also write a separate black & white copy and attach it on a "
                "companion <layer>_BW layer, so the drawing carries both and "
                "you can freeze whichever you do not want.")
            t.setItem(r, self.R_COL_BW, bw)

            sp = QDoubleSpinBox()
            sp.setDecimals(4)
            sp.setRange(0.0, 100000.0)
            sp.setSpecialValueText("native")
            try:
                sp.setValue(round(native_pixel_size(lyr, target), 4))
            except Exception:
                sp.setValue(0.0)
            t.setCellWidget(r, self.R_COL_PX, sp)

            cmb_f = QComboBox()
            cmb_f.addItem("PNG (alpha)", RasterSpec.FMT_PNG)
            cmb_f.addItem("JPEG (smaller)", RasterSpec.FMT_JPG)
            t.setCellWidget(r, self.R_COL_FMT, cmb_f)

        _tune_table(t, self.R_COL_NAME)

    def _is_visible(self, layer):
        try:
            node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
            return bool(node and node.isVisible())
        except Exception:                                    # pragma: no cover
            return True

    def _set_all_checked(self, state):
        cs = _checked() if state else _unchecked()
        for t, col in ((self.tbl_vec, self.V_COL_NAME),
                       (self.tbl_ras, self.R_COL_NAME)):
            for r in range(t.rowCount()):
                t.item(r, col).setCheckState(cs)

    def _check_visible_only(self):
        for t, col in ((self.tbl_vec, self.V_COL_NAME),
                       (self.tbl_ras, self.R_COL_NAME)):
            for r in range(t.rowCount()):
                item = t.item(r, col)
                lyr = self._layer_of(item)
                item.setCheckState(_checked() if (lyr and self._is_visible(lyr))
                                   else _unchecked())

    def _layer_of(self, item):
        role = Qt.ItemDataRole.UserRole
        return QgsProject.instance().mapLayer(item.data(role))

    # -------------------------------------------------------------- extent

    def target_crs(self):
        crs = self.crs_widget.crs()
        return crs if crs.isValid() else QgsProject.instance().crs()

    def _crs_changed(self):
        self._refresh_band()

    def set_box(self, rect):
        self.ed_xmin.setText("%.4f" % rect.xMinimum())
        self.ed_ymin.setText("%.4f" % rect.yMinimum())
        self.ed_xmax.setText("%.4f" % rect.xMaximum())
        self.ed_ymax.setText("%.4f" % rect.yMaximum())
        self._refresh_band()

    def box(self):
        """Crop box in the target CRS, buffer applied. None when invalid."""
        try:
            xmin = float(self.ed_xmin.text())
            ymin = float(self.ed_ymin.text())
            xmax = float(self.ed_xmax.text())
            ymax = float(self.ed_ymax.text())
        except (TypeError, ValueError):
            return None
        rect = QgsRectangle(min(xmin, xmax), min(ymin, ymax),
                            max(xmin, xmax), max(ymin, ymax))
        b = self.sp_buffer.value()
        if b > 0:
            rect = QgsRectangle(rect.xMinimum() - b, rect.yMinimum() - b,
                                rect.xMaximum() + b, rect.yMaximum() + b)
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        return rect

    def _refresh_band(self):
        self._refresh_clip_band()
        rect = self.box()
        if rect is None:
            self.lbl_box.setText("Crop box is not set.")
            show_rect(self._box_band, None)
            show_geometry(self._clip_band, None)
            for tool in (self._tool, self._poly_tool):
                if tool is not None and self.canvas.mapTool() is tool:
                    self.canvas.unsetMapTool(tool)
            return
        self.lbl_box.setText("Box: %.1f x %.1f map units (%s)"
                             % (rect.width(), rect.height(),
                                self.target_crs().authid() or "unknown CRS"))
        if not self.cb_show_box.isChecked():
            show_rect(self._box_band, None)
            show_geometry(self._clip_band, None)
            for tool in (self._tool, self._poly_tool):
                if tool is not None and self.canvas.mapTool() is tool:
                    self.canvas.unsetMapTool(tool)
            return
        try:
            canvas_crs = self.canvas.mapSettings().destinationCrs()
            if canvas_crs != self.target_crs():
                ct = QgsCoordinateTransform(self.target_crs(), canvas_crs,
                                            QgsProject.instance())
                rect = ct.transformBoundingBox(rect)
            show_rect(self._box_band, rect)
        except Exception:
            show_rect(self._box_band, None)
            show_geometry(self._clip_band, None)
            for tool in (self._tool, self._poly_tool):
                if tool is not None and self.canvas.mapTool() is tool:
                    self.canvas.unsetMapTool(tool)

    def _refresh_clip_band(self):
        geom = self.clip_geometry()
        if geom is None or not self.cb_show_box.isChecked():
            show_geometry(self._clip_band, None)
            return
        try:
            canvas_crs = self.canvas.mapSettings().destinationCrs()
            if canvas_crs != self.target_crs():
                ct = QgsCoordinateTransform(self.target_crs(), canvas_crs,
                                            QgsProject.instance())
                geom = QgsGeometry(geom)
                geom.transform(ct)
            show_geometry(self._clip_band, geom)
        except Exception:
            show_geometry(self._clip_band, None)

    def use_canvas_extent(self):
        rect = self.canvas.extent()
        rect = self._to_target(rect, self.canvas.mapSettings().destinationCrs())
        if rect:
            self.set_box(rect)

    def use_layers_extent(self):
        union = None
        for t, col in ((self.tbl_vec, self.V_COL_NAME),
                       (self.tbl_ras, self.R_COL_NAME)):
            for r in range(t.rowCount()):
                item = t.item(r, col)
                if item.checkState() != _checked():
                    continue
                lyr = self._layer_of(item)
                if lyr is None:
                    continue
                ext = self._to_target(lyr.extent(), lyr.crs())
                if ext is None or ext.isEmpty():
                    continue
                union = QgsRectangle(ext) if union is None else union
                union.combineExtentWith(ext)
        if union is None:
            QMessageBox.information(self, "QCT GIS2DXF Exporter",
                                    "No checked layers with a usable extent.")
            return
        self.set_box(union)

    def _to_target(self, rect, src_crs):
        target = self.target_crs()
        if rect is None or rect.isEmpty():
            return None
        if src_crs == target or not src_crs.isValid():
            return QgsRectangle(rect)
        try:
            ct = QgsCoordinateTransform(src_crs, target, QgsProject.instance())
            return ct.transformBoundingBox(rect)
        except Exception:
            return None

    def clip_geometry(self):
        """The clip polygon in the current output CRS, or None."""
        if self._clip_geom is None or self._clip_geom.isEmpty():
            return None
        geom = QgsGeometry(self._clip_geom)
        target = self.target_crs()
        if self._clip_crs is not None and self._clip_crs != target:
            try:
                ct = QgsCoordinateTransform(self._clip_crs, target,
                                            QgsProject.instance())
                geom.transform(ct)
            except Exception:
                return None
        b = self.sp_buffer.value()
        if b > 0:
            try:
                geom = geom.buffer(b, 8)
            except Exception as exc:
                qct_log.debug("dialog", exc)
        return geom

    def set_clip_polygon(self, geom, crs):
        self._clip_geom = QgsGeometry(geom) if geom is not None else None
        self._clip_crs = crs
        has = self._clip_geom is not None and not self._clip_geom.isEmpty()
        self.btn_clear_poly.setEnabled(has)
        if has:
            n = len(self._clip_geom.asWkt().split(","))
            self.lbl_poly.setText("Clip: polygon (%d vertices)" % n)
            self.set_box(self.clip_geometry().boundingBox())
        else:
            self.lbl_poly.setText("Clip: rectangle")
            self._refresh_band()

    def clear_polygon(self):
        self.set_clip_polygon(None, None)

    def start_draw_polygon(self):
        if self._poly_tool is None:
            self._poly_tool = CropPolygonTool(self.canvas)
            self._poly_tool.polygonChosen.connect(self._polygon_drawn)
            self._poly_tool.cancelled.connect(
                lambda: (self.btn_poly.setEnabled(True),
                         self.lbl_status.setText("")))
        self.btn_poly.setEnabled(False)
        self.lbl_status.setText(
            "Click each vertex; right-click or double-click to close "
            "(Backspace undoes, Esc cancels).")
        self._poly_tool.remember_previous()
        self.canvas.setMapTool(self._poly_tool)

    def _polygon_drawn(self, geom):
        self.btn_poly.setEnabled(True)
        self.lbl_status.setText("")
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        self.set_clip_polygon(geom, canvas_crs)
        self.tabs.setCurrentIndex(1)

    def use_selected_polygon(self):
        layer = self.iface.activeLayer()
        if not isinstance(layer, QgsVectorLayer) or \
                not _is_polygon_geometry(layer):
            QMessageBox.information(
                self, "QCT GIS2DXF Exporter",
                "Select one or more features in a polygon layer first, then "
                "make that layer active in the Layers panel.")
            return
        feats = list(layer.selectedFeatures())
        if not feats:
            QMessageBox.information(
                self, "QCT GIS2DXF Exporter",
                "That layer has no selected features.")
            return
        parts = [f.geometry() for f in feats
                 if f.geometry() is not None and not f.geometry().isEmpty()]
        if not parts:
            return
        geom = parts[0]
        for extra in parts[1:]:
            geom = geom.combine(extra)
        self.set_clip_polygon(geom, layer.crs())
        self.log("Clip polygon taken from %d selected feature(s) in '%s'."
                 % (len(parts), layer.name()))

    def start_draw(self):
        if self._tool is None:
            self._tool = CropBoxTool(self.canvas)
            self._tool.extentChosen.connect(self._box_drawn)
            self._tool.cancelled.connect(lambda: self.btn_draw.setEnabled(True))
        self.btn_draw.setEnabled(False)
        self.lbl_status.setText("Drag a rectangle on the map (Esc to cancel).")
        self._tool.remember_previous()
        self.canvas.setMapTool(self._tool)

    def _box_drawn(self, rect):
        self.btn_draw.setEnabled(True)
        if self._clip_geom is not None:
            self.set_clip_polygon(None, None)
        self.lbl_status.setText("")
        rect = self._to_target(rect, self.canvas.mapSettings().destinationCrs())
        if rect:
            self.set_box(rect)
            self.tabs.setCurrentIndex(1)

    # -------------------------------------------------------------- output

    def browse_output(self):
        start = self.ed_output.text() or os.path.expanduser("~")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save DXF as", start, "AutoCAD DXF (*.dxf)")
        if path:
            if not path.lower().endswith(".dxf"):
                path += ".dxf"
            self.ed_output.setText(path)

    def show_help(self):
        if getattr(self, "_help", None) is None:
            plugin_dir = os.path.dirname(os.path.abspath(__file__))
            self._help = HelpDialog(plugin_dir, self)
        self._help.show()
        self._help.raise_()
        self._help.activateWindow()

    def log(self, msg):
        self.txt_log.appendPlainText(msg)
        QApplication.processEvents()

    def _request_cancel(self):
        self._cancel = True
        self.lbl_status.setText("Cancelling…")

    # --------------------------------------------------------------- specs

    def _vector_specs(self):
        specs = []
        role = Qt.ItemDataRole.UserRole
        for r in range(self.tbl_vec.rowCount()):
            item = self.tbl_vec.item(r, self.V_COL_NAME)
            if item.checkState() != _checked():
                continue
            lyr = QgsProject.instance().mapLayer(item.data(role))
            if lyr is None:
                continue
            spec = VectorSpec(lyr)
            name_item = self.tbl_vec.item(r, self.V_COL_DXF)
            spec.dxf_layer = sanitize_name(name_item.text() if name_item else lyr.name())
            spec.color_mode = self.tbl_vec.cellWidget(r, self.V_COL_COLOUR).currentData()
            zmode, zfield = self.tbl_vec.cellWidget(r, self.V_COL_Z).currentData()
            spec.z_mode = zmode
            spec.z_field = zfield
            spec.label_field = self.tbl_vec.cellWidget(r, self.V_COL_LABEL).currentData()
            spec.split_field = self.tbl_vec.cellWidget(r, self.V_COL_SPLIT).currentData()
            spec.label_height = self.sp_text.value()
            spec.clip = self.cb_clip.isChecked()
            spec.hatch_polygons = self.cb_hatch.isChecked()
            spec.hatch_transparency = int(round(self.sp_hatch_tr.value() * 2.55))
            spec.use_symbol_lineweight = self.cb_lw.isChecked()
            spec.z_offset = self.sp_zoff.value()
            spec.point_block = self.tbl_vec.cellWidget(
                r, self.V_COL_BLOCK).currentData()
            spec.block_attributes = self.cmb_attr.currentData()
            spec.attributes_visible = self.cb_attr_vis.isChecked()
            spec.block_size = self.sp_block.value()
            spec.attribute_height = self.sp_attr_h.value()
            spec.selected_only = (self.cb_selected.isChecked()
                                  and lyr.selectedFeatureCount() > 0)
            specs.append(spec)
        return specs

    def _raster_specs(self):
        specs = []
        role = Qt.ItemDataRole.UserRole
        for r in range(self.tbl_ras.rowCount()):
            item = self.tbl_ras.item(r, self.R_COL_NAME)
            if item.checkState() != _checked():
                continue
            lyr = QgsProject.instance().mapLayer(item.data(role))
            if lyr is None:
                continue
            spec = RasterSpec(lyr)
            name_item = self.tbl_ras.item(r, self.R_COL_DXF)
            spec.dxf_layer = sanitize_name(name_item.text() if name_item
                                           else "IMG_" + lyr.name())
            spec.mode = self.tbl_ras.cellWidget(r, self.R_COL_MODE).currentData()
            spec.colour_mode = self.tbl_ras.cellWidget(
                r, self.R_COL_COLOUR).currentData()
            spec.mono_threshold = self.sp_mono.value()
            spec.grey_method = self.cmb_grey.currentData()
            c = self.btn_colorize.color()
            spec.colorize_rgb = (c.red(), c.green(), c.blue())
            spec.colorize_strength = self.sp_strength.value()
            bw_item = self.tbl_ras.item(r, self.R_COL_BW)
            spec.extra_bw = (bw_item is not None
                             and bw_item.checkState() == _checked())
            spec.pixel_size = self.tbl_ras.cellWidget(r, self.R_COL_PX).value()
            spec.fmt = self.tbl_ras.cellWidget(r, self.R_COL_FMT).currentData()
            spec.jpg_quality = self.sp_jpg.value()
            spec.brightness = self.sp_bright.value()
            spec.contrast = self.sp_contrast.value()
            spec.fade = self.sp_fade.value()
            spec.show_frame = self.cb_frame.isChecked()
            specs.append(spec)
        return specs

    # -------------------------------------------------------------- export

    def run_export(self):
        if self._running:
            return
        out_path = self.ed_output.text().strip()
        if not out_path:
            QMessageBox.warning(self, "QCT GIS2DXF Exporter",
                                "Choose an output DXF file first.")
            return
        if not out_path.lower().endswith(".dxf"):
            out_path += ".dxf"
            self.ed_output.setText(out_path)

        box = self.box()
        clip_geom = self.clip_geometry()
        if box is None:
            QMessageBox.warning(self, "QCT GIS2DXF Exporter",
                                "The crop box is empty. Draw one on the map, "
                                "or use the canvas / layer extent buttons.")
            self.tabs.setCurrentIndex(1)
            return

        vspecs = self._vector_specs()
        rspecs = self._raster_specs()
        if not vspecs and not rspecs:
            QMessageBox.warning(self, "QCT GIS2DXF Exporter",
                                "Check at least one layer to export.")
            self.tabs.setCurrentIndex(0)
            return

        out_dir = os.path.dirname(out_path) or os.getcwd()
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            QMessageBox.critical(self, "QCT GIS2DXF Exporter",
                                 "Cannot create output folder:\n%s" % exc)
            return

        base_name = os.path.splitext(os.path.basename(out_path))[0]
        target = self.target_crs()

        self._running = True
        self._cancel = False
        self.btn_export.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.tabs.setCurrentIndex(2)
        self.progress.setValue(0)
        t0 = time.time()

        self.log("=" * 62)
        self.log("QCT DXF export -> %s" % out_path)
        self.log("CRS   : %s" % (target.authid() or target.description()))
        self.log("Box   : %.3f %.3f  ->  %.3f %.3f  (%.1f x %.1f)"
                 % (box.xMinimum(), box.yMinimum(), box.xMaximum(),
                    box.yMaximum(), box.width(), box.height()))
        self.log("Clip  : %s" % ("polygon" if clip_geom is not None
                                 else "rectangle"))

        clear_image_folder(out_dir, base_name, self.log)
        image_session = new_image_session()
        doc = DxfDocument(insunits=self.cmb_units.currentData(),
                          write_layouts=not self.cb_minimal.isChecked())
        total_feats = 0
        images = []
        errors = 0

        try:
            # ---------------- rasters first, so they sit at the back -------
            for i, spec in enumerate(rspecs):
                if self._cancel:
                    break
                self.lbl_status.setText("Raster: %s" % spec.layer.name())
                self.log("Raster %d/%d: %s [%s]"
                         % (i + 1, len(rspecs), spec.layer.name(), spec.mode))
                try:
                    paths = export_raster_layer(
                        doc, spec, target, box, out_dir, base_name,
                        relative_paths=self.cb_relpath.isChecked(),
                        project=QgsProject.instance(), log=self.log,
                        clip_geom=clip_geom, session=image_session)
                    images.extend(paths)
                except Exception as exc:
                    errors += 1
                    self.log("  FAILED: %s" % exc)
                    self.log(traceback.format_exc())
                self.progress.setValue(
                    int(100.0 * (i + 1) / max(1, len(rspecs) + len(vspecs))))
                QApplication.processEvents()

            # ---------------- vectors --------------------------------------
            for i, spec in enumerate(vspecs):
                if self._cancel:
                    break
                self.lbl_status.setText("Vector: %s" % spec.layer.name())
                self.log("Vector %d/%d: %s -> layer '%s'"
                         % (i + 1, len(vspecs), spec.layer.name(), spec.dxf_layer))
                try:
                    n = export_vector_layer(
                        doc, spec, target, box,
                        project=QgsProject.instance(), log=self.log,
                        progress=None, cancel=lambda: self._cancel,
                        clip_geom=clip_geom)
                    total_feats += n
                    self.log("  %d feature(s)" % n)
                except Exception as exc:
                    errors += 1
                    self.log("  FAILED: %s" % exc)
                    self.log(traceback.format_exc())
                self.progress.setValue(
                    int(100.0 * (len(rspecs) + i + 1)
                        / max(1, len(rspecs) + len(vspecs))))
                QApplication.processEvents()

            if self._cancel:
                self.log("Cancelled by user — writing what has been built so far.")

            doc.save(out_path)
            self.progress.setValue(100)
            dt = time.time() - t0
            self.log("Wrote %s" % out_path)
            self.log("  %d entities, %d feature(s), %d image xref(s), %.1f s"
                     % (doc.entity_count, total_feats, len(images), dt))
            if errors:
                self.log("  %d layer(s) failed — see above." % errors)
            self.lbl_status.setText("Done: %d entities in %.1f s"
                                    % (doc.entity_count, dt))

            if self.cb_open.isChecked():
                self._open_folder(out_dir)

        except Exception as exc:                             # pragma: no cover
            self.log("FATAL: %s" % exc)
            self.log(traceback.format_exc())
            QMessageBox.critical(self, "QCT GIS2DXF Exporter",
                                 "Export failed:\n%s" % exc)
        finally:
            self._running = False
            self.btn_export.setEnabled(True)
            self.btn_cancel.setEnabled(False)

    def _open_folder(self, path):
        try:
            from qgis.PyQt.QtGui import QDesktopServices
            from qgis.PyQt.QtCore import QUrl
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("dialog", exc)

    # ------------------------------------------------------------- closing

    def closeEvent(self, event):
        self._save_geometry()
        try:
            if self._help is not None:
                self._help.close()
            show_rect(self._box_band, None)
            show_geometry(self._clip_band, None)
            for tool in (self._tool, self._poly_tool):
                if tool is not None and self.canvas.mapTool() is tool:
                    self.canvas.unsetMapTool(tool)
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("dialog", exc)
        super(DxfExportDialog, self).closeEvent(event)
