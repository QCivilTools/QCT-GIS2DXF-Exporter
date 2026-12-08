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
QCT GIS2DXF Exporter -- dxf_writer

A small, dependency-free writer for AutoCAD R2000 (AC1015) ASCII DXF files.

Why hand-rolled instead of QgsDxfExport:
  * QgsDxfExport cannot emit raster IMAGE (xref) entities, and post-processing
    its output means guessing at its handle sequence.
  * Full control of handles lets us emit a correct CLASSES + OBJECTS section
    (ACAD_IMAGE_DICT / IMAGEDEF / IMAGEDEF_REACTOR / RASTERVARIABLES) which is
    what AutoCAD, BricsCAD and Civil3D require before they will show an image.

Design notes:
  * Entities are streamed to a temporary file so that very large exports do not
    have to be held in memory.
  * Layer/linetype/block tables are collected in memory (they are small) and
    written out at save() time, so layers can be registered lazily.
  * $HANDSEED is only known after everything is written, hence the two-stage
    assembly in save().

Author: Dat Vu
"""

import math
import os
import tempfile
import unicodedata

from .dxf_defaults import (
    DIMSTYLE_STANDARD,
    HEADER_DEFAULTS,
    STYLE_STANDARD,
    VPORT_ACTIVE,
)

DXF_VERSION = "AC1015"

# The first ten AutoCAD Colour Index entries. Anything else is written as a
# true-colour (group 420) value with the nearest of these as the 62 fallback.
ACI_PALETTE = [
    (0, 0, 0),          # 0  ByBlock
    (255, 0, 0),        # 1  red
    (255, 255, 0),      # 2  yellow
    (0, 255, 0),        # 3  green
    (0, 255, 255),      # 4  cyan
    (0, 0, 255),        # 5  blue
    (255, 0, 255),      # 6  magenta
    (255, 255, 255),    # 7  white / black
    (128, 128, 128),    # 8  dark grey
    (192, 192, 192),    # 9  light grey
]

# Linetypes emitted in the LTYPE table. name -> (description, pattern length,
# list of dash lengths; +ve = dash, -ve = gap, 0 = dot)
LINETYPES = {
    "CONTINUOUS": ("Solid line", 0.0, []),
    "DASHED": ("Dashed __ __ __ __ __ __", 15.0, [10.0, -5.0]),
    "DASHED2": ("Dashed (.5x) _ _ _ _ _", 7.5, [5.0, -2.5]),
    "DOTTED": ("Dot . . . . . . . .", 6.35, [0.0, -6.35]),
    "DASHDOT": ("Dash dot __ . __ . __", 25.4, [12.7, -6.35, 0.0, -6.35]),
    "DIVIDE": ("Divide __ . . __ . . __", 31.75, [12.7, -6.35, 0.0, -6.35, 0.0, -6.35]),
}

_ILLEGAL_NAME_CHARS = '<>/\\":;?*|=`,'


def to_ascii(text):
    """
    Fold a string to plain ASCII. AC1015 declares an ANSI code page in
    $DWGCODEPAGE; raw UTF-8 bytes in names are read as mojibake by AutoCAD, so
    macrons and other accents are stripped rather than smuggled through
    (Whangarei, not Whang<utf8>rei).
    """
    if text is None:
        return ""
    norm = unicodedata.normalize("NFKD", str(text))
    return norm.encode("ascii", "ignore").decode("ascii")


def escape_text(text):
    """
    Encode a string for a TEXT entity: ASCII passes through, anything else
    becomes an AutoCAD \\U+XXXX escape so the glyph survives intact.
    """
    out = []
    for ch in str(text):
        if ord(ch) < 128:
            out.append(ch)
        else:
            out.append("\\U+%04X" % ord(ch))
    return "".join(out)


def sanitize_name(name, fallback="LAYER"):
    """Make a string safe to use as a DXF table (layer/block/linetype) name."""
    if name is None:
        name = ""
    name = to_ascii(name)
    out = []
    for ch in str(name):
        if ch in _ILLEGAL_NAME_CHARS or ord(ch) < 32:
            out.append("_")
        else:
            out.append(ch)
    s = "".join(out).strip()
    while "__" in s:
        s = s.replace("__", "_")
    if not s:
        s = fallback
    return s[:255]


def nearest_aci(rgb):
    """Nearest AutoCAD Colour Index for an (r, g, b) tuple. 0 is never returned."""
    if rgb is None:
        return 256  # ByLayer
    r, g, b = rgb
    best, best_d = 7, None
    for idx in range(1, len(ACI_PALETTE)):
        pr, pg, pb = ACI_PALETTE[idx]
        d = (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2
        if best_d is None or d < best_d:
            best, best_d = idx, d
    return best


def true_color(rgb):
    """Pack an (r, g, b) tuple into a DXF group 420 integer."""
    r, g, b = rgb
    return (int(r) << 16) | (int(g) << 8) | int(b)


def transparency_440(value):
    """
    Encode a 0-255 transparency (0 = opaque, 255 = invisible) as a DXF group
    440 value. AutoCAD stores ALPHA, not transparency, and requires the
    0x02000000 "transparency is set" flag -- a bare 0-255 integer is read back
    as fully opaque.
    """
    if value is None:
        return None
    v = max(0, min(255, int(value)))
    return 0x02000000 | (255 - v)


def _f(v):
    """Format a float for DXF output."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        v = 0.0
    if not math.isfinite(v):
        v = 0.0
    return "%.8f" % v


class DxfDocument(object):
    """Builds an AC1015 DXF file."""

    def __init__(self, insunits=6, pdmode=3, pdsize=0.0, ltscale=1.0,
                 write_layouts=True):
        """
        insunits: 0=unitless, 1=inches, 4=mm, 6=metres  ($INSUNITS)
        pdmode:   POINT display mode (3 = X marker)
        """
        self._next_handle = 0x100
        self.insunits = int(insunits)
        self.pdmode = int(pdmode)
        self.pdsize = float(pdsize)
        self.ltscale = float(ltscale)
        self.write_layouts = bool(write_layouts)

        # ---- fixed handles for the symbol tables and standard records ----
        self.h_tbl_vport = self._new()
        self.h_tbl_ltype = self._new()
        self.h_tbl_layer = self._new()
        self.h_tbl_style = self._new()
        self.h_tbl_view = self._new()
        self.h_tbl_ucs = self._new()
        self.h_tbl_appid = self._new()
        self.h_tbl_dimstyle = self._new()
        self.h_tbl_blkrec = self._new()

        self.h_vport_active = self._new()
        self.h_style_standard = self._new()
        self.h_appid_acad = self._new()
        self.h_dimstyle_standard = self._new()

        self.h_blkrec_model = self._new()
        self.h_blkrec_paper = self._new()
        self.h_block_model = self._new()
        self.h_endblk_model = self._new()
        self.h_block_paper = self._new()
        self.h_endblk_paper = self._new()

        self.h_root_dict = self._new()
        self.h_dict_group = self._new()
        self.h_dict_layout = self._new()
        self.h_layout_model = self._new()
        self.h_layout_paper = self._new()

        self.h_dict_mlinestyle = self._new()
        self.h_mlinestyle_std = self._new()
        self.h_dict_plotsettings = self._new()

        # plot style table: layers carry a 390 pointer into this dictionary
        self.h_dict_plotstyle = self._new()
        self.h_placeholder = self._new()

        # image support objects (only emitted when at least one image exists)
        self.h_dict_image = self._new()
        self.h_rastervars = self._new()

        self._ltype_handles = {}
        for name in LINETYPES:
            self._ltype_handles[name] = self._new()

        self._layers = {}          # upper name -> dict(name, handle, aci, rgb, ltype, lw, frozen)
        self._blocks = {}          # upper name -> dict(name, rec, begin, end, tags, attdefs)
        self._imagedefs = []       # dicts describing IMAGEDEF objects
        self._has_images = False
        self.image_frame = False   # RASTERVARIABLES: draw the image frame

        self._xmin = self._ymin = self._zmin = None
        self._xmax = self._ymax = self._zmax = None

        self._ents = tempfile.TemporaryFile(mode="w+", encoding="utf-8", newline="")
        self._closed = False
        self.entity_count = 0

        # layer "0" always exists
        self.add_layer("0", rgb=(255, 255, 255))

    # ------------------------------------------------------------------ util

    def _new(self):
        h = "%X" % self._next_handle
        self._next_handle += 1
        return h

    def _t(self, code, value):
        # Group codes are right-justified in a three character field. AutoCAD's
        # ASCII reader is not reliably tolerant of unpadded codes.
        self._ents.write("%3d\n%s\n" % (code, value))

    def _track(self, x, y, z=0.0):
        if self._xmin is None or x < self._xmin:
            self._xmin = x
        if self._xmax is None or x > self._xmax:
            self._xmax = x
        if self._ymin is None or y < self._ymin:
            self._ymin = y
        if self._ymax is None or y > self._ymax:
            self._ymax = y
        if self._zmin is None or z < self._zmin:
            self._zmin = z
        if self._zmax is None or z > self._zmax:
            self._zmax = z

    # ---------------------------------------------------------------- layers

    def add_layer(self, name, rgb=None, linetype="CONTINUOUS", lineweight=-3,
                  plottable=True):
        """Register (or update) a layer. Returns the sanitized layer name."""
        name = sanitize_name(name)
        key = name.upper()
        if linetype not in LINETYPES:
            linetype = "CONTINUOUS"
        if key in self._layers:
            rec = self._layers[key]
            if rgb is not None:
                rec["rgb"] = rgb
                rec["aci"] = nearest_aci(rgb)
            return rec["name"]
        self._layers[key] = {
            "name": name,
            "handle": self._new(),
            "rgb": rgb,
            "aci": nearest_aci(rgb) if rgb is not None else 7,
            "ltype": linetype,
            "lw": int(lineweight),
            "plot": 1 if plottable else 0,
        }
        return name

    def has_layer(self, name):
        return sanitize_name(name).upper() in self._layers

    # -------------------------------------------------------- entity helpers

    def _entity_head(self, dxftype, layer, rgb=None, linetype=None,
                     lineweight=None, subclass=None, transparency=None):
        layer = self.add_layer(layer)
        h = self._new()
        self._t(0, dxftype)
        self._t(5, h)
        self._t(330, self.h_blkrec_model)
        self._t(100, "AcDbEntity")
        self._t(8, layer)
        if rgb is not None:
            self._t(62, nearest_aci(rgb))
            self._t(420, true_color(rgb))
        if linetype and linetype in LINETYPES:
            self._t(6, linetype)
        if lineweight is not None:
            self._t(370, int(lineweight))
        if transparency is not None:
            # NB: 440 is an AcDbEntity attribute -- it must be emitted before
            # the subclass marker or AutoCAD ignores it.
            self._t(440, transparency_440(transparency))
        if subclass:
            self._t(100, subclass)
        self.entity_count += 1
        return h

    # --------------------------------------------------------------- POINT

    def add_point(self, layer, x, y, z=0.0, rgb=None):
        self._entity_head("POINT", layer, rgb=rgb, subclass="AcDbPoint")
        self._t(10, _f(x))
        self._t(20, _f(y))
        self._t(30, _f(z))
        self._track(x, y, z)

    # ---------------------------------------------------------- LWPOLYLINE

    def add_lwpolyline(self, layer, points, closed=False, elevation=0.0,
                       rgb=None, linetype=None, lineweight=None, width=None):
        """points: iterable of (x, y). Planar polyline at a single elevation."""
        pts = [(float(p[0]), float(p[1])) for p in points]
        if len(pts) < 2:
            return
        self._entity_head("LWPOLYLINE", layer, rgb=rgb, linetype=linetype,
                          lineweight=lineweight, subclass="AcDbPolyline")
        self._t(90, len(pts))
        self._t(70, 1 if closed else 0)
        if width:
            self._t(43, _f(width))
        if elevation:
            self._t(38, _f(elevation))
        for x, y in pts:
            self._t(10, _f(x))
            self._t(20, _f(y))
            self._track(x, y, elevation or 0.0)

    # ------------------------------------------------------------ POLYLINE

    def add_polyline3d(self, layer, points, closed=False, rgb=None,
                       linetype=None, lineweight=None):
        """points: iterable of (x, y, z). True 3D polyline (varying elevation)."""
        pts = [(float(p[0]), float(p[1]), float(p[2])) for p in points]
        if len(pts) < 2:
            return
        h_pl = self._entity_head("POLYLINE", layer, rgb=rgb, linetype=linetype,
                                 lineweight=lineweight,
                                 subclass="AcDb3dPolyline")
        self._t(66, 1)
        self._t(10, "0.0")
        self._t(20, "0.0")
        self._t(30, "0.0")
        self._t(70, 8 + (1 if closed else 0))
        self._t(75, 0)
        lname = sanitize_name(layer)
        for x, y, z in pts:
            self._t(0, "VERTEX")
            self._t(5, self._new())
            self._t(330, h_pl)          # owned by the POLYLINE
            self._t(100, "AcDbEntity")
            self._t(8, lname)
            self._t(100, "AcDbVertex")
            self._t(100, "AcDb3dPolylineVertex")
            self._t(10, _f(x))
            self._t(20, _f(y))
            self._t(30, _f(z))
            self._t(70, 32)
            self._track(x, y, z)
        self._t(0, "SEQEND")
        self._t(5, self._new())
        self._t(330, h_pl)
        self._t(100, "AcDbEntity")
        self._t(8, lname)

    # ---------------------------------------------------------------- TEXT

    def add_text(self, layer, x, y, text, height, z=0.0, rotation=0.0,
                 rgb=None, halign=1, valign=2, style="Standard"):
        """halign: 0=left 1=centre 2=right ; valign: 0=baseline 1=bottom 2=middle 3=top"""
        txt = escape_text(str(text).replace("\n", " ").replace("\r", " "))
        if not txt.strip():
            return
        self._entity_head("TEXT", layer, rgb=rgb, subclass="AcDbText")
        self._t(10, _f(x))
        self._t(20, _f(y))
        self._t(30, _f(z))
        self._t(40, _f(height))
        self._t(1, txt[:250])
        if rotation:
            self._t(50, _f(rotation))
        self._t(7, style)
        if halign:
            self._t(72, int(halign))
        self._t(11, _f(x))
        self._t(21, _f(y))
        self._t(31, _f(z))
        self._t(100, "AcDbText")
        if valign:
            self._t(73, int(valign))
        self._track(x, y, z)

    # --------------------------------------------------------------- HATCH

    def add_hatch_solid(self, layer, rings, elevation=0.0, rgb=None,
                        transparency=None):
        """rings: list of vertex lists [(x, y), ...]; first is the outer ring."""
        rings = [[(float(p[0]), float(p[1])) for p in r] for r in rings if len(r) >= 3]
        if not rings:
            return
        self._entity_head("HATCH", layer, rgb=rgb, subclass="AcDbHatch",
                          transparency=transparency)
        self._t(10, "0.0")
        self._t(20, "0.0")
        self._t(30, _f(elevation))
        self._t(210, "0.0")
        self._t(220, "0.0")
        self._t(230, "1.0")
        self._t(2, "SOLID")
        self._t(70, 1)          # solid fill
        self._t(71, 0)          # non-associative
        self._t(91, len(rings))
        for i, ring in enumerate(rings):
            pts = list(ring)
            if pts[0] != pts[-1]:
                pts.append(pts[0])
            # 2 = polyline path; 1 = external for the outer ring, inner rings
            # are plain derived boundaries (0), not "outermost" (16).
            flag = 2 | (1 if i == 0 else 0)
            self._t(92, flag)
            self._t(72, 0)      # no bulges
            self._t(73, 1)      # closed
            self._t(93, len(pts))
            for x, y in pts:
                self._t(10, _f(x))
                self._t(20, _f(y))
                self._track(x, y, elevation)
            self._t(97, 0)      # no source boundary objects
        self._t(75, 1)          # outer hatch style
        self._t(76, 1)          # predefined pattern
        self._t(47, _f(0.01))
        self._t(98, 0)

    # --------------------------------------------------------------- BLOCK

    def has_block(self, name):
        return sanitize_name(name).upper() in self._blocks

    def define_block(self, name, primitives=(), attdefs=()):
        """
        Define a block once.

        primitives : ("line", x1, y1, x2, y2) or ("circle", cx, cy, r),
                     in block coordinates about the insertion point
        attdefs    : dicts with tag / prompt / default / x / y / height /
                     invisible, describing the ATTDEFs the INSERT will fill in

        Returns the sanitized block name.
        """
        name = sanitize_name(name, "BLOCK")
        key = name.upper()
        if key in self._blocks:
            return self._blocks[key]["name"]

        h_rec = self._new()
        rec = {
            "name": name,
            "rec": h_rec,
            "begin": self._new(),
            "end": self._new(),
            "tags": [],
            "attdefs": [dict(a) for a in attdefs],
        }
        tags = rec["tags"]

        def t(code, value):
            tags.append((code, value))

        for prim in primitives:
            kind = prim[0]
            if kind == "line":
                _, x1, y1, x2, y2 = prim
                t(0, "LINE"); t(5, self._new()); t(330, h_rec)
                t(100, "AcDbEntity"); t(8, "0"); t(100, "AcDbLine")
                t(10, _f(x1)); t(20, _f(y1)); t(30, "0.0")
                t(11, _f(x2)); t(21, _f(y2)); t(31, "0.0")
            elif kind == "circle":
                _, cx, cy, r = prim
                t(0, "CIRCLE"); t(5, self._new()); t(330, h_rec)
                t(100, "AcDbEntity"); t(8, "0"); t(100, "AcDbCircle")
                t(10, _f(cx)); t(20, _f(cy)); t(30, "0.0"); t(40, _f(r))

        for a in rec["attdefs"]:
            t(0, "ATTDEF"); t(5, self._new()); t(330, h_rec)
            t(100, "AcDbEntity"); t(8, "0"); t(100, "AcDbText")
            t(10, _f(a.get("x", 0.0))); t(20, _f(a.get("y", 0.0))); t(30, "0.0")
            t(40, _f(a.get("height", 2.5)))
            t(1, escape_text(a.get("default", "")))
            t(7, "Standard")
            t(72, 0)
            t(11, _f(a.get("x", 0.0))); t(21, _f(a.get("y", 0.0))); t(31, "0.0")
            t(100, "AcDbAttributeDefinition")
            t(3, escape_text(a.get("prompt", a["tag"])))
            t(2, to_ascii(a["tag"]))
            t(70, 1 if a.get("invisible") else 0)
            t(73, 0)
            t(74, 2)

        self._blocks[key] = rec
        return name

    def add_insert(self, layer, block_name, x, y, z=0.0, scale=1.0,
                   rotation=0.0, rgb=None, attribs=None):
        """
        Insert a block. attribs is a list of dicts with tag / value / x / y /
        height / invisible, positioned in WCS.
        """
        block_name = sanitize_name(block_name, "BLOCK")
        h_ins = self._entity_head("INSERT", layer, rgb=rgb,
                                  subclass="AcDbBlockReference")
        if attribs:
            self._t(66, 1)              # attributes follow
        self._t(2, block_name)
        self._t(10, _f(x))
        self._t(20, _f(y))
        self._t(30, _f(z))
        if scale != 1.0:
            self._t(41, _f(scale))
            self._t(42, _f(scale))
            self._t(43, _f(scale))
        if rotation:
            self._t(50, _f(rotation))
        self._track(x, y, z)

        if not attribs:
            return

        lname = sanitize_name(layer)
        for a in attribs:
            ax = float(a.get("x", x))
            ay = float(a.get("y", y))
            self._t(0, "ATTRIB")
            self._t(5, self._new())
            self._t(330, h_ins)         # owned by the INSERT
            self._t(100, "AcDbEntity")
            self._t(8, lname)
            if rgb is not None:
                self._t(62, nearest_aci(rgb))
                self._t(420, true_color(rgb))
            self._t(100, "AcDbText")
            self._t(10, _f(ax)); self._t(20, _f(ay)); self._t(30, _f(z))
            self._t(40, _f(a.get("height", 2.5)))
            self._t(1, escape_text(a.get("value", "")))
            self._t(7, "Standard")
            self._t(72, 0)
            self._t(11, _f(ax)); self._t(21, _f(ay)); self._t(31, _f(z))
            self._t(100, "AcDbAttribute")
            self._t(2, to_ascii(a["tag"]))
            self._t(70, 1 if a.get("invisible") else 0)
            self._t(73, 0)
            self._t(74, 2)
            self._track(ax, ay, z)

        self._t(0, "SEQEND")
        self._t(5, self._new())
        self._t(330, h_ins)
        self._t(100, "AcDbEntity")
        self._t(8, lname)

    # --------------------------------------------------------------- IMAGE

    def add_image(self, layer, path, insert_xy, size_px, pixel_w, pixel_h,
                  z=0.0, brightness=50, contrast=50, fade=0, show_frame=False,
                  transparency=None, clip_pixels=None, use_transparency=False):
        """
        Attach a raster as a DXF IMAGE (an xref -- the pixels stay in the file
        on disk, only a reference is written into the DXF).

        layer      : DXF layer name for the IMAGE entity
        path       : path written into the IMAGEDEF (relative or absolute)
        insert_xy  : (x, y) of the LOWER-LEFT corner of the image in WCS
        size_px    : (ncols, nrows) of the image file
        pixel_w/h  : ground size of one pixel in WCS units
        clip_pixels: optional closed ring [(u, v), ...] in image pixel space
                     (origin at the image's top-left, v increasing downward)
                     giving a polygonal clip boundary applied by the CAD
                     package itself
        use_transparency: set the display flag that makes AutoCAD honour the
                     image's alpha channel. Without it a masked PNG renders
                     completely opaque and the clip appears to have done
                     nothing.
        """
        self._has_images = True
        if show_frame:
            self.image_frame = True
        ncols, nrows = int(size_px[0]), int(size_px[1])
        x0, y0 = float(insert_xy[0]), float(insert_xy[1])

        h_def = self._new()
        h_img = self._entity_head("IMAGE", layer, subclass="AcDbRasterImage",
                                  transparency=transparency)
        h_reactor = self._new()

        self._t(90, 0)
        self._t(10, _f(x0))
        self._t(20, _f(y0))
        self._t(30, _f(z))
        # U vector = one pixel across (+X), V vector = one pixel up (+Y)
        self._t(11, _f(pixel_w))
        self._t(21, "0.0")
        self._t(31, "0.0")
        self._t(12, "0.0")
        self._t(22, _f(pixel_h))
        self._t(32, "0.0")
        self._t(13, _f(ncols))
        self._t(23, _f(nrows))
        self._t(340, h_def)
        # Display flags: 1 = show image, 2 = show when not aligned,
        # 4 = use clipping boundary, 8 = honour image transparency.
        flags = 1 | 2 | 4
        if use_transparency:
            flags |= 8
        self._t(70, flags)

        ring = None
        if clip_pixels:
            ring = [(float(u), float(v)) for u, v in clip_pixels]
            # AutoCAD crashes on an unclosed polygonal boundary.
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            if len(ring) < 4:
                ring = None

        self._t(280, 1 if ring else 0)  # clipping on/off
        self._t(281, int(brightness))
        self._t(282, int(contrast))
        self._t(283, int(fade))
        self._t(360, h_reactor)
        if ring:
            self._t(71, 2)              # polygonal clip boundary
            self._t(91, len(ring))
            for u, v in ring:
                self._t(14, _f(u))
                self._t(24, _f(v))
        else:
            self._t(71, 1)              # rectangular clip boundary
            self._t(91, 2)
            self._t(14, _f(-0.5))
            self._t(24, _f(-0.5))
            self._t(14, _f(ncols - 0.5))
            self._t(24, _f(nrows - 0.5))

        self._track(x0, y0, z)
        self._track(x0 + ncols * pixel_w, y0 + nrows * pixel_h, z)

        self._imagedefs.append({
            "handle": h_def,
            "reactor": h_reactor,
            "image": h_img,
            "path": path,
            "ncols": ncols,
            "nrows": nrows,
            "name": os.path.basename(path),
        })

    # ----------------------------------------------------------------- save

    def save(self, filepath):
        """Assemble and write the finished DXF."""
        if self._closed:
            raise RuntimeError("DxfDocument already saved")
        self._ents.flush()
        self._ents.seek(0)

        if self._xmin is None:
            self._xmin = self._ymin = self._zmin = 0.0
            self._xmax = self._ymax = self._zmax = 0.0

        with open(filepath, "w", encoding="utf-8", newline="\r\n") as f:
            w = lambda c, v: f.write("%3d\n%s\n" % (c, v))  # noqa: E731
            self._write_header(w)
            self._write_classes(w)
            self._write_tables(w)
            self._write_blocks(w)

            # ---- ENTITIES: stream the temp file straight through ----
            w(0, "SECTION")
            w(2, "ENTITIES")
            while True:
                chunk = self._ents.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
            w(0, "ENDSEC")

            self._write_objects(w)
            w(0, "EOF")

        self._ents.close()
        self._closed = True
        return filepath

    # --------------------------------------------------------- section: HEADER

    def _write_header(self, w):
        """
        Emit the full R2000 header. Every variable AutoCAD expects is present:
        the defaults come from dxf_defaults.HEADER_DEFAULTS and only the
        drawing-specific ones are substituted.
        """
        cx = (self._xmin + self._xmax) / 2.0
        cy = (self._ymin + self._ymax) / 2.0
        overrides = {
            "$ACADVER": [(1, DXF_VERSION)],
            "$HANDSEED": [(5, "%X" % (self._next_handle + 16))],
            "$INSUNITS": [(70, self.insunits)],
            "$MEASUREMENT": [(70, 1)],
            "$LTSCALE": [(40, _f(self.ltscale))],
            "$PDMODE": [(70, self.pdmode)],
            "$PDSIZE": [(40, _f(self.pdsize))],
            "$PSTYLEMODE": [(290, 1)],
            "$CLAYER": [(8, "0")],
            "$TEXTSTYLE": [(7, "Standard")],
            "$DIMSTYLE": [(2, "Standard")],
            "$EXTMIN": [(10, _f(self._xmin)), (20, _f(self._ymin)),
                        (30, _f(self._zmin))],
            "$EXTMAX": [(10, _f(self._xmax)), (20, _f(self._ymax)),
                        (30, _f(self._zmax))],
            "$LIMMIN": [(10, _f(self._xmin)), (20, _f(self._ymin))],
            "$LIMMAX": [(10, _f(self._xmax)), (20, _f(self._ymax))],
            "$VIEWCTR": [(10, _f(cx)), (20, _f(cy))],
        }
        w(0, "SECTION")
        w(2, "HEADER")
        for name, tags in HEADER_DEFAULTS:
            w(9, name)
            for code, value in overrides.get(name, tags):
                w(code, value)
        w(0, "ENDSEC")

    # -------------------------------------------------------- section: CLASSES

    def _write_classes(self, w):
        """
        Register every non-fixed class used in the OBJECTS section.

        AutoCAD refuses to load a DXF that instantiates an object whose class
        is not declared here -- LAYOUT and ACDBPLACEHOLDER in particular. Only
        the raster classes are conditional.
        """
        classes = [
            ("ACDBDICTIONARYWDFLT", "AcDbDictionaryWithDefault",
             "ObjectDBX Classes", 0, 0, 0),
            ("ACDBPLACEHOLDER", "AcDbPlaceHolder", "ObjectDBX Classes", 0, 0, 0),
            ("DICTIONARYVAR", "AcDbDictionaryVar", "ObjectDBX Classes", 0, 0, 0),
        ]
        if self.write_layouts:
            classes.append(("LAYOUT", "AcDbLayout", "ObjectDBX Classes", 0, 0, 0))
        if self._has_images:
            classes += [
                ("RASTERVARIABLES", "AcDbRasterVariables", "ISM", 0, 0, 0),
                ("IMAGE", "AcDbRasterImage", "ISM", 2175, 0, 1),
                ("IMAGEDEF", "AcDbRasterImageDef", "ISM", 0, 0, 0),
                ("IMAGEDEF_REACTOR", "AcDbRasterImageDefReactor", "ISM",
                 1, 0, 0),
            ]
        w(0, "SECTION")
        w(2, "CLASSES")
        for rec, cpp, app, flags, was_proxy, is_ent in classes:
            w(0, "CLASS")
            w(1, rec)
            w(2, cpp)
            w(3, app)
            w(90, flags)
            w(280, was_proxy)
            w(281, is_ent)
        w(0, "ENDSEC")

    # --------------------------------------------------------- section: TABLES

    def _write_tables(self, w):
        w(0, "SECTION")
        w(2, "TABLES")

        # ---------------- VPORT ----------------
        cx = (self._xmin + self._xmax) / 2.0
        cy = (self._ymin + self._ymax) / 2.0
        hgt = max(self._ymax - self._ymin, 1.0)
        self._begin_table(w, "VPORT", self.h_tbl_vport, 1)
        w(0, "VPORT")
        w(5, self.h_vport_active)
        w(330, self.h_tbl_vport)
        vport_over = {12: _f(cx), 22: _f(cy), 40: _f(hgt * 1.1)}
        for code, value in VPORT_ACTIVE:
            w(code, vport_over.get(code, value))
        w(0, "ENDTAB")

        # ---------------- LTYPE ----------------
        self._begin_table(w, "LTYPE", self.h_tbl_ltype, len(LINETYPES) + 2)
        for special in ("ByBlock", "ByLayer"):
            w(0, "LTYPE")
            w(5, self._new())
            w(330, self.h_tbl_ltype)
            w(100, "AcDbSymbolTableRecord")
            w(100, "AcDbLinetypeTableRecord")
            w(2, special)
            w(70, 0)
            w(3, "")
            w(72, 65)
            w(73, 0)
            w(40, "0.0")
        for name, (desc, plen, pattern) in LINETYPES.items():
            w(0, "LTYPE")
            w(5, self._ltype_handles[name])
            w(330, self.h_tbl_ltype)
            w(100, "AcDbSymbolTableRecord")
            w(100, "AcDbLinetypeTableRecord")
            w(2, name)
            w(70, 0)
            w(3, desc)
            w(72, 65)
            w(73, len(pattern))
            w(40, _f(plen))
            for dash in pattern:
                w(49, _f(dash))
                w(74, 0)
        w(0, "ENDTAB")

        # ---------------- LAYER ----------------
        self._begin_table(w, "LAYER", self.h_tbl_layer, len(self._layers))
        for rec in self._layers.values():
            w(0, "LAYER")
            w(5, rec["handle"])
            w(330, self.h_tbl_layer)
            w(100, "AcDbSymbolTableRecord")
            w(100, "AcDbLayerTableRecord")
            w(2, rec["name"])
            w(70, 0)
            w(62, rec["aci"] if rec["aci"] else 7)
            if rec["rgb"] is not None:
                w(420, true_color(rec["rgb"]))
            w(6, rec["ltype"])
            w(290, rec["plot"])
            w(370, rec["lw"])
            w(390, self.h_placeholder)
        w(0, "ENDTAB")

        # ---------------- STYLE ----------------
        self._begin_table(w, "STYLE", self.h_tbl_style, 1)
        w(0, "STYLE")
        w(5, self.h_style_standard)
        w(330, self.h_tbl_style)
        for code, value in STYLE_STANDARD:
            w(code, value)
        w(0, "ENDTAB")

        # ---------------- VIEW / UCS (empty) ----------------
        self._begin_table(w, "VIEW", self.h_tbl_view, 0)
        w(0, "ENDTAB")
        self._begin_table(w, "UCS", self.h_tbl_ucs, 0)
        w(0, "ENDTAB")

        # ---------------- APPID ----------------
        self._begin_table(w, "APPID", self.h_tbl_appid, 1)
        w(0, "APPID")
        w(5, self.h_appid_acad)
        w(330, self.h_tbl_appid)
        w(100, "AcDbSymbolTableRecord")
        w(100, "AcDbRegAppTableRecord")
        w(2, "ACAD")
        w(70, 0)
        w(0, "ENDTAB")

        # ---------------- DIMSTYLE ----------------
        # The full dimension variable block matters: AutoCAD rejects a DIMSTYLE
        # record that only carries a name.
        w(0, "TABLE")
        w(2, "DIMSTYLE")
        w(5, self.h_tbl_dimstyle)
        w(330, "0")
        w(100, "AcDbSymbolTable")
        w(70, 1)
        w(100, "AcDbDimStyleTable")
        w(71, 0)
        w(0, "DIMSTYLE")
        w(105, self.h_dimstyle_standard)   # NB: DIMSTYLE uses 105, not 5
        w(330, self.h_tbl_dimstyle)
        for code, value in DIMSTYLE_STANDARD:
            w(code, value)
        w(340, self.h_style_standard)      # DIMTXSTY -> Standard text style
        w(0, "ENDTAB")

        # ---------------- BLOCK_RECORD ----------------
        self._begin_table(w, "BLOCK_RECORD", self.h_tbl_blkrec,
                          2 + len(self._blocks))
        for h, nm, hl in ((self.h_blkrec_model, "*Model_Space", self.h_layout_model),
                          (self.h_blkrec_paper, "*Paper_Space", self.h_layout_paper)):
            w(0, "BLOCK_RECORD")
            w(5, h)
            w(330, self.h_tbl_blkrec)
            w(100, "AcDbSymbolTableRecord")
            w(100, "AcDbBlockTableRecord")
            w(2, nm)
            if self.write_layouts:
                w(340, hl)
            w(70, 0)
            w(280, 1)
            w(281, 0)
        for rec in self._blocks.values():
            w(0, "BLOCK_RECORD")
            w(5, rec["rec"])
            w(330, self.h_tbl_blkrec)
            w(100, "AcDbSymbolTableRecord")
            w(100, "AcDbBlockTableRecord")
            w(2, rec["name"])
            w(70, 0)
            w(280, 1)
            w(281, 0)
        w(0, "ENDTAB")

        w(0, "ENDSEC")

    def _begin_table(self, w, name, handle, count):
        w(0, "TABLE")
        w(2, name)
        w(5, handle)
        w(330, "0")
        w(100, "AcDbSymbolTable")
        w(70, count)

    # --------------------------------------------------------- section: BLOCKS

    def _write_blocks(self, w):
        w(0, "SECTION")
        w(2, "BLOCKS")
        for hb, he, hbr, nm, space in (
                (self.h_block_model, self.h_endblk_model, self.h_blkrec_model,
                 "*Model_Space", 0),
                (self.h_block_paper, self.h_endblk_paper, self.h_blkrec_paper,
                 "*Paper_Space", 1)):
            w(0, "BLOCK")
            w(5, hb)
            w(330, hbr)
            w(100, "AcDbEntity")
            if space:
                w(67, 1)
            w(8, "0")
            w(100, "AcDbBlockBegin")
            w(2, nm)
            w(70, 0)
            w(10, "0.0"); w(20, "0.0"); w(30, "0.0")
            w(3, nm)
            w(1, "")
            w(0, "ENDBLK")
            w(5, he)
            w(330, hbr)
            w(100, "AcDbEntity")
            if space:
                w(67, 1)
            w(8, "0")
            w(100, "AcDbBlockEnd")

        for rec in self._blocks.values():
            w(0, "BLOCK")
            w(5, rec["begin"])
            w(330, rec["rec"])
            w(100, "AcDbEntity")
            w(8, "0")
            w(100, "AcDbBlockBegin")
            w(2, rec["name"])
            # 2 = block carries non-constant attribute definitions
            w(70, 2 if rec["attdefs"] else 0)
            w(10, "0.0"); w(20, "0.0"); w(30, "0.0")
            w(3, rec["name"])
            w(1, "")
            for code, value in rec["tags"]:
                w(code, value)
            w(0, "ENDBLK")
            w(5, rec["end"])
            w(330, rec["rec"])
            w(100, "AcDbEntity")
            w(8, "0")
            w(100, "AcDbBlockEnd")
        w(0, "ENDSEC")

    # -------------------------------------------------------- section: OBJECTS

    def _write_objects(self, w):
        w(0, "SECTION")
        w(2, "OBJECTS")

        # root named-object dictionary
        w(0, "DICTIONARY")
        w(5, self.h_root_dict)
        w(330, "0")
        w(100, "AcDbDictionary")
        w(281, 1)
        w(3, "ACAD_GROUP"); w(350, self.h_dict_group)
        w(3, "ACAD_MLINESTYLE"); w(350, self.h_dict_mlinestyle)
        w(3, "ACAD_PLOTSETTINGS"); w(350, self.h_dict_plotsettings)
        w(3, "ACAD_PLOTSTYLENAME"); w(350, self.h_dict_plotstyle)
        if self.write_layouts:
            w(3, "ACAD_LAYOUT"); w(350, self.h_dict_layout)
        if self._has_images:
            w(3, "ACAD_IMAGE_DICT"); w(350, self.h_dict_image)
            w(3, "ACAD_IMAGE_VARS"); w(350, self.h_rastervars)

        # ACAD_GROUP (empty)
        w(0, "DICTIONARY")
        w(5, self.h_dict_group)
        w(330, self.h_root_dict)
        w(100, "AcDbDictionary")
        w(281, 1)

        # ACAD_MLINESTYLE -- $CMLSTYLE in the header names "Standard", so the
        # style has to actually exist.
        w(0, "DICTIONARY")
        w(5, self.h_dict_mlinestyle)
        w(330, self.h_root_dict)
        w(100, "AcDbDictionary")
        w(281, 1)
        w(3, "Standard"); w(350, self.h_mlinestyle_std)

        w(0, "MLINESTYLE")
        w(5, self.h_mlinestyle_std)
        w(330, self.h_dict_mlinestyle)
        w(100, "AcDbMlineStyle")
        w(2, "Standard")
        w(70, 0)
        w(3, "")
        w(62, 256)
        w(51, "90.0")
        w(52, "90.0")
        w(71, 2)
        w(49, "0.5"); w(62, 256); w(6, "BYLAYER")
        w(49, "-0.5"); w(62, 256); w(6, "BYLAYER")

        # ACAD_PLOTSETTINGS (empty, but expected)
        w(0, "DICTIONARY")
        w(5, self.h_dict_plotsettings)
        w(330, self.h_root_dict)
        w(100, "AcDbDictionary")
        w(281, 1)

        # ACAD_PLOTSTYLENAME -- every LAYER carries a 390 pointer at the
        # ACDBPLACEHOLDER below, so it must not dangle.
        w(0, "ACDBDICTIONARYWDFLT")
        w(5, self.h_dict_plotstyle)
        w(330, self.h_root_dict)
        w(100, "AcDbDictionary")
        w(281, 1)
        w(3, "Normal"); w(350, self.h_placeholder)
        w(100, "AcDbDictionaryWithDefault")
        w(340, self.h_placeholder)

        w(0, "ACDBPLACEHOLDER")
        w(5, self.h_placeholder)
        w(330, self.h_dict_plotstyle)

        if self.write_layouts:
            # ACAD_LAYOUT
            w(0, "DICTIONARY")
            w(5, self.h_dict_layout)
            w(330, self.h_root_dict)
            w(100, "AcDbDictionary")
            w(281, 1)
            w(3, "Model"); w(350, self.h_layout_model)
            w(3, "Layout1"); w(350, self.h_layout_paper)

            self._write_layout(w, self.h_layout_model, "Model", 0,
                               self.h_blkrec_model)
            self._write_layout(w, self.h_layout_paper, "Layout1", 1,
                               self.h_blkrec_paper)

        if self._has_images:
            # ACAD_IMAGE_DICT
            w(0, "DICTIONARY")
            w(5, self.h_dict_image)
            w(330, self.h_root_dict)
            w(100, "AcDbDictionary")
            w(281, 1)
            used = set()
            for d in self._imagedefs:
                nm = d["name"]
                i = 1
                while nm.upper() in used:
                    i += 1
                    nm = "%s_%d" % (d["name"], i)
                used.add(nm.upper())
                d["dictname"] = nm
                w(3, nm)
                w(350, d["handle"])

            # RASTERVARIABLES
            w(0, "RASTERVARIABLES")
            w(5, self.h_rastervars)
            w(330, self.h_root_dict)
            w(100, "AcDbRasterVariables")
            w(90, 0)
            w(70, 1 if self.image_frame else 0)   # draw the image frame
            w(71, 1)     # high display quality
            w(72, 0)     # units: none (U/V vectors carry the scale)

            for d in self._imagedefs:
                w(0, "IMAGEDEF")
                w(5, d["handle"])
                w(330, self.h_dict_image)
                w(102, "{ACAD_REACTORS")
                w(330, d["reactor"])
                w(102, "}")
                w(100, "AcDbRasterImageDef")
                w(90, 0)
                w(1, d["path"])
                w(10, _f(d["ncols"]))
                w(20, _f(d["nrows"]))
                w(11, "1.0")
                w(21, "1.0")
                w(280, 1)    # image is loaded
                w(281, 0)    # resolution units: none

                w(0, "IMAGEDEF_REACTOR")
                w(5, d["reactor"])
                w(330, d["image"])
                w(100, "AcDbRasterImageDefReactor")
                w(90, 2)
                w(330, d["image"])

        w(0, "ENDSEC")

    def _write_layout(self, w, handle, name, tab_order, blkrec):
        w(0, "LAYOUT")
        w(5, handle)
        w(330, self.h_dict_layout)
        w(100, "AcDbPlotSettings")
        w(1, "")
        w(2, "none_device")
        w(4, "")
        w(6, "")
        w(40, "0.0"); w(41, "0.0"); w(42, "0.0")
        w(43, "0.0"); w(44, "0.0"); w(45, "0.0")
        w(46, "0.0"); w(47, "0.0"); w(48, "0.0")
        w(49, "0.0"); w(140, "0.0"); w(141, "0.0")
        w(142, "1.0"); w(143, "1.0")
        w(70, 688)
        w(72, 0); w(73, 0); w(74, 0)
        w(7, "")
        w(75, 0)
        w(147, "1.0")
        w(148, "0.0"); w(149, "0.0")
        w(100, "AcDbLayout")
        w(1, name)
        w(70, 1)
        w(71, tab_order)
        w(10, _f(self._xmin)); w(20, _f(self._ymin))
        w(11, _f(self._xmax)); w(21, _f(self._ymax))
        w(12, "0.0"); w(22, "0.0"); w(32, "0.0")
        w(14, _f(self._xmin)); w(24, _f(self._ymin)); w(34, _f(self._zmin))
        w(15, _f(self._xmax)); w(25, _f(self._ymax)); w(35, _f(self._zmax))
        w(146, "0.0")
        w(13, "0.0"); w(23, "0.0"); w(33, "0.0")
        w(16, "1.0"); w(26, "0.0"); w(36, "0.0")
        w(17, "0.0"); w(27, "1.0"); w(37, "0.0")
        w(76, 0)
        w(330, blkrec)
