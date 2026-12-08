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
QCT GIS2DXF Exporter -- vector_export

Converts QGIS vector layers into DXF entities via dxf_writer.DxfDocument.

Author: Dat Vu
"""

import math

from qgis.core import (
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsRenderContext,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import Qt

from . import qct_log
from .dxf_writer import sanitize_name, to_ascii

# Valid AutoCAD lineweights, in 1/100 mm.
_LINEWEIGHTS = [0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80,
                90, 100, 106, 120, 140, 158, 200, 211]

_PENSTYLE_LTYPE = {}


def _init_penstyles():
    if _PENSTYLE_LTYPE:
        return
    _PENSTYLE_LTYPE[Qt.PenStyle.SolidLine] = "CONTINUOUS"
    _PENSTYLE_LTYPE[Qt.PenStyle.DashLine] = "DASHED"
    _PENSTYLE_LTYPE[Qt.PenStyle.DotLine] = "DOTTED"
    _PENSTYLE_LTYPE[Qt.PenStyle.DashDotLine] = "DASHDOT"
    _PENSTYLE_LTYPE[Qt.PenStyle.DashDotDotLine] = "DIVIDE"


def snap_lineweight(mm):
    """Snap a width in mm to the nearest legal DXF lineweight (1/100 mm)."""
    if mm is None or mm <= 0:
        return -3                       # ByLayer default
    v = mm * 100.0
    return min(_LINEWEIGHTS, key=lambda x: abs(x - v))


class VectorSpec(object):
    """Per-layer export settings."""

    COLOR_SYMBOL = "symbol"
    COLOR_BYLAYER = "bylayer"
    COLOR_BLACK = "black"

    BLOCK_NONE = ""
    BLOCK_SHAPES = ("cross", "circle", "circle_cross", "square", "triangle",
                    "dot")

    ATTR_ALL = "all"
    ATTR_NONE = "none"

    Z_NONE = "none"
    Z_GEOM = "geometry"
    Z_FIELD = "field"

    def __init__(self, layer):
        self.layer = layer
        self.dxf_layer = sanitize_name(layer.name())
        self.split_field = None          # append attribute value to layer name
        self.color_mode = self.COLOR_SYMBOL
        self.z_mode = self.Z_GEOM
        self.z_field = None
        self.z_offset = 0.0
        self.label_field = None
        self.label_height = 2.5
        self.label_suffix = "_TEXT"
        self.hatch_polygons = False
        self.hatch_transparency = 128    # 0..255, 255 = fully transparent
        self.clip = True
        self.selected_only = False
        # Point-as-block settings
        self.point_block = self.BLOCK_NONE
        self.block_size = 1.0
        self.block_attributes = self.ATTR_ALL
        self.attributes_visible = False
        self.attribute_height = 0.6
        self.use_symbol_lineweight = True


# ------------------------------------------------------------------ blocks --

def block_primitives(shape, size):
    """Marker geometry for a point block, in block coordinates."""
    h = float(size) / 2.0
    if shape == "circle":
        return [("circle", 0.0, 0.0, h)]
    if shape == "dot":
        return [("circle", 0.0, 0.0, h * 0.25)]
    if shape == "circle_cross":
        return [("circle", 0.0, 0.0, h),
                ("line", -size, 0.0, size, 0.0),
                ("line", 0.0, -size, 0.0, size)]
    if shape == "square":
        return [("line", -h, -h, h, -h), ("line", h, -h, h, h),
                ("line", h, h, -h, h), ("line", -h, h, -h, -h)]
    if shape == "triangle":
        return [("line", -h, -h * 0.6, h, -h * 0.6),
                ("line", h, -h * 0.6, 0.0, h),
                ("line", 0.0, h, -h, -h * 0.6)]
    # cross
    return [("line", -h, -h, h, h), ("line", -h, h, h, -h)]


def attribute_tag(name, used):
    """AutoCAD attribute tags are upper case and cannot contain spaces."""
    # Fold to ASCII first: AC1015 declares an ANSI code page, so a macron in
    # a field name would reach CAD as mojibake in the attribute tag.
    tag = "".join(c if (c.isalnum() or c == "_") else "_"
                  for c in to_ascii(name)).upper().strip("_")
    if not tag:
        tag = "FIELD"
    if tag[0].isdigit():
        tag = "F_" + tag
    tag = tag[:64]
    base, n = tag, 1
    while tag in used:
        n += 1
        tag = "%s_%d" % (base[:60], n)
    used.add(tag)
    return tag


def _attribute_value(value):
    if value is None:
        return ""
    try:
        if isinstance(value, float):
            return ("%.6f" % value).rstrip("0").rstrip(".")
    except Exception as exc:                                        # pragma: no cover
        qct_log.debug("vector export", exc)
    return str(value)


def build_block_context(doc, spec):
    """
    Define the block for a point layer once and describe its attributes.
    Returns None when the layer is not being exported as blocks.
    """
    if not spec.point_block:
        return None
    fields = spec.layer.fields()
    attrs = []
    if spec.block_attributes == VectorSpec.ATTR_ALL:
        used = set()
        for i, fld in enumerate(fields):
            attrs.append({"tag": attribute_tag(fld.name(), used),
                          "prompt": fld.name(), "index": i})

    size = float(spec.block_size)
    height = float(spec.attribute_height)
    invisible = not spec.attributes_visible
    attdefs = []
    for n, a in enumerate(attrs):
        attdefs.append({"tag": a["tag"], "prompt": a["prompt"], "default": "",
                        "x": size * 0.9, "y": -n * height * 1.4,
                        "height": height, "invisible": invisible})

    name = doc.define_block("QCT_" + spec.dxf_layer,
                            block_primitives(spec.point_block, size),
                            attdefs)
    return {"name": name, "attrs": attrs, "size": size, "height": height,
            "invisible": invisible}


# ---------------------------------------------------------------- geometry --

def _flat_type(geom):
    return QgsWkbTypes.flatType(geom.wkbType())


def _segmentized(geom):
    ag = geom.constGet()
    if ag is not None and ag.hasCurvedSegments():
        return QgsGeometry(ag.segmentize())
    return geom


def _ring_points(curve, z_const):
    """QgsCurve/QgsLineString -> list of (x, y, z)."""
    pts = []
    try:
        vertices = curve.points()
    except AttributeError:                                   # pragma: no cover
        vertices = [curve.pointN(i) for i in range(curve.numPoints())]
    for p in vertices:
        z = z_const
        if z is None:
            zv = p.z()
            z = 0.0 if (zv is None or not math.isfinite(zv)) else zv
        pts.append((p.x(), p.y(), z))
    return pts


def _z_varies(pts, tol=1e-6):
    if not pts:
        return False
    z0 = pts[0][2]
    return any(abs(p[2] - z0) > tol for p in pts)


# ------------------------------------------------------------------ export --

def export_vector_layer(doc, spec, target_crs, box_rect, project=None,
                        log=None, progress=None, cancel=None, clip_geom=None):
    """
    Write one vector layer into the DXF document.

    doc        : DxfDocument
    spec       : VectorSpec
    target_crs : QgsCoordinateReferenceSystem of the DXF
    box_rect   : QgsRectangle bounding box of the crop area, in target_crs
    clip_geom  : optional QgsGeometry polygon in target_crs. When given,
                 features are clipped to the polygon rather than the box.
    returns    : number of features written
    """
    _init_penstyles()
    layer = spec.layer
    project = project or QgsProject.instance()
    log = log or (lambda m: None)

    ct = QgsCoordinateTransform(layer.crs(), target_crs, project)
    ct_rev = QgsCoordinateTransform(target_crs, layer.crs(), project)

    # Crop box expressed in the layer's own CRS, for the spatial index filter.
    try:
        filter_rect = ct_rev.transformBoundingBox(box_rect)
    except Exception:                                        # pragma: no cover
        filter_rect = QgsRectangle()
    # Feature filtering always uses the bounding box (it drives the spatial
    # index); the polygon only refines the clip afterwards.
    if clip_geom is not None and not clip_geom.isEmpty():
        box_geom = clip_geom
    else:
        box_geom = QgsGeometry.fromRect(box_rect)

    req = QgsFeatureRequest()
    if not filter_rect.isEmpty():
        req.setFilterRect(filter_rect)

    # ---- renderer, for per-feature symbology ----
    renderer = None
    rctx = QgsRenderContext()
    if spec.color_mode == VectorSpec.COLOR_SYMBOL and layer.renderer():
        try:
            renderer = layer.renderer().clone()
            renderer.startRender(rctx, layer.fields())
        except Exception as exc:                             # pragma: no cover
            log("  renderer unavailable (%s); falling back to ByLayer" % exc)
            renderer = None

    block_ctx = build_block_context(doc, spec)
    if block_ctx:
        log("  points as block '%s' with %d attribute(s)"
            % (block_ctx["name"], len(block_ctx["attrs"])))

    base_layer = doc.add_layer(spec.dxf_layer)
    text_layer = None
    if spec.label_field:
        text_layer = doc.add_layer(spec.dxf_layer + (spec.label_suffix or ""))

    fields = layer.fields()
    split_idx = fields.indexOf(spec.split_field) if spec.split_field else -1
    z_idx = fields.indexOf(spec.z_field) if (spec.z_mode == VectorSpec.Z_FIELD
                                             and spec.z_field) else -1
    lbl_idx = fields.indexOf(spec.label_field) if spec.label_field else -1

    total = layer.featureCount() or 0
    written = 0
    seen = 0

    if spec.selected_only:
        features = layer.getSelectedFeatures(req)
        total = layer.selectedFeatureCount()
    else:
        features = layer.getFeatures(req)

    for feat in features:
        if cancel is not None and cancel():
            break
        seen += 1
        if progress and total:
            progress(int(100.0 * seen / total))

        geom = feat.geometry()
        if geom is None or geom.isEmpty():
            continue

        try:
            geom.transform(ct)
        except Exception as exc:
            qct_log.debug("vector export", exc)
            continue

        if spec.clip:
            try:
                geom = geom.intersection(box_geom)
            except Exception as exc:
                qct_log.debug("vector export", exc)
                continue
            if geom is None or geom.isEmpty():
                continue
        elif not geom.boundingBox().intersects(box_rect):
            continue

        geom = _segmentized(geom)

        # ---- target layer name ----
        dxf_layer = base_layer
        if split_idx >= 0:
            val = feat.attribute(split_idx)
            if val is not None:
                dxf_layer = doc.add_layer("%s_%s" % (spec.dxf_layer, val))

        # ---- colour / lineweight / linetype ----
        rgb, lw, ltype = _style_for(feat, renderer, rctx, spec)
        if rgb is not None:
            doc.add_layer(dxf_layer, rgb=rgb)

        # ---- elevation source ----
        z_const = None
        if spec.z_mode == VectorSpec.Z_NONE:
            z_const = spec.z_offset
        elif spec.z_mode == VectorSpec.Z_FIELD and z_idx >= 0:
            try:
                zv = feat.attribute(z_idx)
                z_const = float(zv) + spec.z_offset if zv is not None else spec.z_offset
            except (TypeError, ValueError):
                z_const = spec.z_offset

        _write_geometry(doc, dxf_layer, geom, z_const, spec, rgb, lw, ltype,
                        block_ctx=block_ctx, feat=feat)

        # ---- label ----
        if lbl_idx >= 0 and text_layer:
            val = feat.attribute(lbl_idx)
            if val is not None and str(val).strip():
                try:
                    anchor = geom.pointOnSurface()
                    p = anchor.asPoint()
                    zt = z_const if z_const is not None else 0.0
                    doc.add_text(text_layer, p.x(), p.y(), str(val),
                                 spec.label_height, z=zt, rgb=rgb)
                except Exception as exc:
                    qct_log.debug("vector export", exc)

        written += 1

    if renderer is not None:
        try:
            renderer.stopRender(rctx)
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("vector export", exc)

    return written


def _style_for(feat, renderer, rctx, spec):
    """Return (rgb|None, lineweight, linetype) for a feature."""
    rgb = None
    lw = -3
    ltype = None

    if spec.color_mode == VectorSpec.COLOR_BLACK:
        rgb = (0, 0, 0)
    elif spec.color_mode == VectorSpec.COLOR_SYMBOL and renderer is not None:
        try:
            symbols = renderer.symbolsForFeature(feat, rctx)
            if symbols:
                sym = symbols[0]
                c = sym.color()
                rgb = (c.red(), c.green(), c.blue())
                if spec.use_symbol_lineweight:
                    try:
                        lw = snap_lineweight(sym.width())
                    except Exception:
                        lw = -3
                try:
                    sl = sym.symbolLayer(0)
                    if hasattr(sl, "penStyle"):
                        ltype = _PENSTYLE_LTYPE.get(sl.penStyle())
                except Exception as exc:
                    qct_log.debug("vector export", exc)
        except Exception:
            rgb = None
    return rgb, lw, ltype


def _write_geometry(doc, dxf_layer, geom, z_const, spec, rgb, lw, ltype,
                    block_ctx=None, feat=None):
    """Dispatch a (possibly multi-part) geometry to the right DXF entities."""
    for part in geom.asGeometryCollection():
        if part is None or part.isEmpty():
            continue
        ftype = _flat_type(part)
        ag = part.constGet()

        # ------------------------------------------------------------ POINT
        if ftype == QgsWkbTypes.Type.Point:
            try:
                z = z_const
                if z is None:
                    zv = ag.z()
                    z = 0.0 if (zv is None or not math.isfinite(zv)) else zv
                if block_ctx:
                    _insert_point_block(doc, dxf_layer, ag.x(), ag.y(), z,
                                        block_ctx, feat, rgb)
                else:
                    doc.add_point(dxf_layer, ag.x(), ag.y(), z, rgb=rgb)
            except Exception as exc:
                qct_log.debug("vector export", exc)

        # ------------------------------------------------------- LINESTRING
        elif ftype == QgsWkbTypes.Type.LineString:
            pts = _ring_points(ag, z_const)
            if len(pts) < 2:
                continue
            _emit_polyline(doc, dxf_layer, pts, False, rgb, lw, ltype)

        # ---------------------------------------------------------- POLYGON
        elif ftype == QgsWkbTypes.Type.Polygon:
            rings = []
            ext = ag.exteriorRing()
            if ext is None:
                continue
            rings.append(_ring_points(ext, z_const))
            for i in range(ag.numInteriorRings()):
                rings.append(_ring_points(ag.interiorRing(i), z_const))
            for ring in rings:
                if len(ring) < 3:
                    continue
                _emit_polyline(doc, dxf_layer, ring, True, rgb, lw, ltype)
            if spec.hatch_polygons and rings and len(rings[0]) >= 3:
                elev = rings[0][0][2]
                doc.add_hatch_solid(
                    dxf_layer,
                    [[(p[0], p[1]) for p in r] for r in rings if len(r) >= 3],
                    elevation=elev, rgb=rgb,
                    transparency=spec.hatch_transparency)


def _insert_point_block(doc, dxf_layer, x, y, z, ctx, feat, rgb):
    """INSERT the point block, carrying this feature's field values as ATTRIBs."""
    attribs = []
    for n, a in enumerate(ctx["attrs"]):
        value = ""
        if feat is not None:
            try:
                value = _attribute_value(feat.attribute(a["index"]))
            except Exception:
                value = ""
        attribs.append({"tag": a["tag"], "value": value,
                        "x": x + ctx["size"] * 0.9,
                        "y": y - n * ctx["height"] * 1.4,
                        "height": ctx["height"],
                        "invisible": ctx["invisible"]})
    doc.add_insert(dxf_layer, ctx["name"], x, y, z, rgb=rgb, attribs=attribs)


def _emit_polyline(doc, dxf_layer, pts, closed, rgb, lw, ltype):
    """LWPOLYLINE when the elevation is constant, 3D POLYLINE when it varies."""
    if closed and len(pts) > 2 and pts[0][:2] == pts[-1][:2]:
        pts = pts[:-1]
    if _z_varies(pts):
        doc.add_polyline3d(dxf_layer, pts, closed=closed, rgb=rgb,
                           linetype=ltype, lineweight=lw)
    else:
        doc.add_lwpolyline(dxf_layer, [(p[0], p[1]) for p in pts],
                           closed=closed, elevation=pts[0][2], rgb=rgb,
                           linetype=ltype, lineweight=lw)
