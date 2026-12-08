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
QCT GIS2DXF Exporter -- raster_export

Turns QGIS raster layers into image files on disk, then attaches each one to
the DXF as an IMAGE entity (an xref -- the DXF only stores the path, the pixels
live in the sidecar file, exactly like an AutoCAD image attachment).

Two production modes:

  STYLED  - renders the layer through its current QGIS renderer with
            QgsMapRendererSequentialJob. This is the mode to use for DEMs,
            hillshades, singleband pseudocolour, contrast-stretched imagery --
            anything where what you see in QGIS is what you want in CAD.

  SOURCE  - gdal.Warp clip of the original pixels to the crop box and target
            CRS, written as a GeoTIFF. Keeps the source radiometry, useful for
            plain RGB orthophotos.

Author: Dat Vu
"""

import os

import numpy as np
from qgis.PyQt.QtCore import Qt
from . import qct_log
from qgis.core import (
    QgsCoordinateTransform,
    QgsMapRendererSequentialJob,
    QgsMapSettings,
    QgsProject,
    QgsRasterFileWriter,
    QgsRasterPipe,
    QgsRasterProjector,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QPointF, QSize
from qgis.PyQt.QtGui import QColor, QImage, QPainter, QPainterPath, QPolygonF

MAX_DIM = 16384          # per-side pixel ceiling; AutoCAD chokes well before this


class RasterSpec(object):
    """Per-layer raster export settings."""

    MODE_STYLED = "styled"
    MODE_SOURCE = "source"

    FMT_PNG = "PNG"
    FMT_JPG = "JPG"
    FMT_TIF = "TIF"

    COLOUR = "colour"          # leave the styled colours alone
    GREY = "grey"              # desaturate
    BW = "bw"                  # QGIS-style colorize (black by default)
    THRESHOLD = "threshold"    # hard 1-bit cut

    # Greyscale methods, same three QGIS offers
    LIGHTNESS = "lightness"    # (max + min) / 2   -- what Colorize uses
    LUMINOSITY = "luminosity"  # 0.21 R + 0.72 G + 0.07 B
    AVERAGE = "average"        # (R + G + B) / 3

    def __init__(self, layer):
        self.layer = layer
        self.dxf_layer = "IMAGE_" + layer.name()
        self.mode = self.MODE_STYLED
        self.pixel_size = 0.0            # ground units per pixel; 0 = native
        self.fmt = self.FMT_PNG
        self.jpg_quality = 85
        self.colour_mode = self.COLOUR
        self.grey_method = self.LIGHTNESS
        self.colorize_rgb = (0, 0, 0)    # black => plain monochrome
        self.colorize_strength = 100     # per cent
        self.mono_threshold = 128        # only used by THRESHOLD
        self.extra_bw = False            # also attach a separate B&W copy
        self.bw_suffix = "_BW"
        self.brightness = 50             # DXF IMAGE 281 (0-100)
        self.contrast = 50               # DXF IMAGE 282 (0-100)
        self.fade = 0                    # DXF IMAGE 283 (0-100)
        self.show_frame = False
        self.transparency = None         # DXF group 440, 0-255


def _rgb32_format():
    """Opaque 32-bit format, used when flattening for JPEG."""
    return QImage.Format.Format_RGB32


def _argb32_format():
    return QImage.Format.Format_ARGB32


def _image_nbytes(img):
    """QImage.sizeInBytes() on Qt>=5.10, byteCount() before that."""
    if hasattr(img, "sizeInBytes"):
        return img.sizeInBytes()
    return img.byteCount()          # pragma: no cover


def _grey_from(r, g, b, method):
    """Greyscale value as float, using whichever of QGIS's three methods."""
    if method == RasterSpec.LUMINOSITY:
        return 0.21 * r + 0.72 * g + 0.07 * b
    if method == RasterSpec.AVERAGE:
        return (r + g + b) / 3.0
    # LIGHTNESS -- this is what QColor.lightness() returns, and what the
    # Colorize renderer in QGIS builds its HSL colour from.
    return (np.maximum(np.maximum(r, g), b) +
            np.minimum(np.minimum(r, g), b)) / 2.0


def _hsl_to_rgb(hue, sat, lum):
    """
    Vectorised HSL -> RGB.

    hue 0..1, sat 0..1, lum array 0..1. Mirrors QColor.fromHsl() so a colorize
    tint matches what QGIS draws on screen.
    """
    c = (1.0 - np.abs(2.0 * lum - 1.0)) * sat
    hp = (hue % 1.0) * 6.0
    x = c * (1.0 - abs((hp % 2.0) - 1.0))
    m = lum - c / 2.0
    zero = np.zeros_like(lum)
    if hp < 1:
        r, g, b = c, x + zero, zero
    elif hp < 2:
        r, g, b = x + zero, c, zero
    elif hp < 3:
        r, g, b = zero, c, x + zero
    elif hp < 4:
        r, g, b = zero, x + zero, c
    elif hp < 5:
        r, g, b = x + zero, zero, c
    else:
        r, g, b = c, zero, x + zero
    return r + m, g + m, b + m


def _rgb_to_hs(rgb):
    """
    Hue and saturation of the colorize colour, exactly as QGIS reads them.

    Note the quirk worth preserving: QGIS passes QColor.saturation() -- which
    is the *HSV* saturation -- into QColor.fromHsl(). Deriving a proper HSL
    saturation here would be more correct in theory and would not match what
    QGIS actually draws, so HSV saturation it is.
    """
    r, g, b = [v / 255.0 for v in rgb]
    mx, mn = max(r, g, b), min(r, g, b)
    if mx == mn or mx == 0.0:
        return 0.0, 0.0                 # achromatic: black, white or grey
    delta = mx - mn
    sat = delta / mx                    # HSV saturation, as QColor reports it
    if mx == r:
        hue = ((g - b) / delta) % 6.0
    elif mx == g:
        hue = (b - r) / delta + 2.0
    else:
        hue = (r - g) / delta + 4.0
    # Qt hands back integer degrees and an integer 0-255 saturation; quantise
    # the same way so the output matches QGIS to the last bit.
    hue_deg = int((hue / 6.0 * 360.0) % 360.0)
    return hue_deg / 360.0, round(sat * 255.0) / 255.0


def apply_colour_mode(img, colour_mode, threshold=128,
                      grey_method=None, colorize_rgb=(0, 0, 0), strength=100):
    """
    Desaturate or colorize a rendered QImage.

    BW reproduces the QGIS Hue/Saturation renderer's Colorize option: each
    pixel keeps its lightness and takes the hue and saturation of the colorize
    colour. With black that is plain monochrome, and unlike a threshold it
    keeps the full tonal range -- which is what makes an aerial still readable
    underneath linework.

    Works on the raw ARGB32 buffer rather than QImage.Format_Grayscale8,
    because that format discards alpha and nodata would turn opaque black.
    """
    if colour_mode == RasterSpec.COLOUR:
        return img
    grey_method = grey_method or RasterSpec.LIGHTNESS
    img = img.convertToFormat(_argb32_format())
    w, h = img.width(), img.height()
    if w == 0 or h == 0:
        return img

    ptr = img.constBits()
    ptr.setsize(_image_nbytes(img))
    stride = img.bytesPerLine() // 4
    # ARGB32 is stored little-endian, i.e. B, G, R, A in memory order.
    src = np.frombuffer(ptr, np.uint8).reshape(h, stride, 4)[:, :w, :]
    b = src[..., 0].astype(np.float32)
    g = src[..., 1].astype(np.float32)
    r = src[..., 2].astype(np.float32)

    if colour_mode == RasterSpec.THRESHOLD:
        grey = _grey_from(r, g, b, grey_method)
        v = np.where(grey >= float(threshold), 255, 0).astype(np.uint8)
        out_r = out_g = out_b = v
    elif colour_mode == RasterSpec.GREY:
        v = np.clip(_grey_from(r, g, b, grey_method), 0, 255)
        out_r = out_g = out_b = np.rint(v).astype(np.uint8)
    else:                                   # BW / colorize
        lum = np.clip(_grey_from(r, g, b, RasterSpec.LIGHTNESS), 0, 255) / 255.0
        hue, sat = _rgb_to_hs(colorize_rgb)
        if sat <= 0.0:
            cr = cg = cb = lum * 255.0      # achromatic tint => monochrome
        else:
            fr, fg, fb = _hsl_to_rgb(hue, sat, lum)
            cr, cg, cb = fr * 255.0, fg * 255.0, fb * 255.0
        k = max(0.0, min(100.0, float(strength))) / 100.0
        if k < 1.0:
            cr = r + (cr - r) * k
            cg = g + (cg - g) * k
            cb = b + (cb - b) * k
        out_r = np.rint(np.clip(cr, 0, 255)).astype(np.uint8)
        out_g = np.rint(np.clip(cg, 0, 255)).astype(np.uint8)
        out_b = np.rint(np.clip(cb, 0, 255)).astype(np.uint8)

    out = src.copy()
    out[..., 0] = out_b
    out[..., 1] = out_g
    out[..., 2] = out_r
    buf = out.tobytes()
    # .copy() forces QImage to own the pixels; buf is local and would go away.
    return QImage(buf, w, h, w * 4, _argb32_format()).copy()


def _fill_rule_odd_even():
    return Qt.FillRule.OddEvenFill


def _rings_in_pixels(geom, extent, ncols, nrows):
    """Convert a polygon geometry to lists of pixel-space QPointF rings."""
    px = extent.width() / float(ncols)
    py = extent.height() / float(nrows)
    x0, y1 = extent.xMinimum(), extent.yMaximum()
    rings = []
    for part in geom.asGeometryCollection():
        ag = part.constGet()
        if ag is None:
            continue
        try:
            curves = [ag.exteriorRing()]
            curves += [ag.interiorRing(i) for i in range(ag.numInteriorRings())]
        except AttributeError as exc:
            qct_log.debug("raster export", exc)
            continue
        for curve in curves:
            if curve is None:
                continue
            try:
                pts = curve.points()
            except AttributeError:                           # pragma: no cover
                pts = [curve.pointN(i) for i in range(curve.numPoints())]
            ring = [QPointF((p.x() - x0) / px, (y1 - p.y()) / py) for p in pts]
            if len(ring) >= 3:
                rings.append(ring)
    return rings


def clip_ring_pixels(geom, extent, ncols, nrows, log=None):
    """
    Largest exterior ring of the clip polygon, in DXF image pixel space.

    Image space has its origin at the top-left of the image, u increasing with
    the U vector and v increasing *against* the V vector, offset by half a
    pixel. A DXF IMAGE carries a single boundary polygon, so holes and extra
    parts cannot be expressed here -- the alpha mask covers those.
    """
    log = log or (lambda m: None)
    if geom is None or geom.isEmpty():
        return None
    px = extent.width() / float(ncols)
    py = extent.height() / float(nrows)
    x0, top = extent.xMinimum(), extent.yMaximum()

    best, best_area, holes, parts = None, -1.0, False, 0
    for part in geom.asGeometryCollection():
        ag = part.constGet()
        if ag is None:
            continue
        try:
            ext = ag.exteriorRing()
            if ag.numInteriorRings():
                holes = True
        except AttributeError as exc:
            qct_log.debug("raster export", exc)
            continue
        if ext is None:
            continue
        parts += 1
        try:
            area = abs(part.area())
        except Exception:
            area = 0.0
        if area > best_area:
            best_area, best = area, ext
    if best is None:
        return None
    if holes or parts > 1:
        log("  CAD clip boundary uses the largest ring only; "
            "holes and extra parts rely on the image alpha")

    try:
        pts = best.points()
    except AttributeError:                                   # pragma: no cover
        pts = [best.pointN(i) for i in range(best.numPoints())]
    ring = [((p.x() - x0) / px - 0.5, (top - p.y()) / py - 0.5) for p in pts]
    if len(ring) < 3:
        return None
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def apply_polygon_mask(img, geom, extent):
    """
    Knock everything outside the clip polygon out of the image alpha channel.

    Drawn with QPainterPath using the odd-even fill rule so interior rings
    become genuine holes.
    """
    if geom is None or geom.isEmpty():
        return img
    img = img.convertToFormat(_argb32_format())
    w, h = img.width(), img.height()
    rings = _rings_in_pixels(geom, extent, w, h)
    if not rings:
        return img

    path = QPainterPath()
    path.setFillRule(_fill_rule_odd_even())
    for ring in rings:
        path.addPolygon(QPolygonF(ring))
    path.closeSubpath()

    mask = QImage(w, h, _argb32_format())
    mask.fill(QColor(0, 0, 0, 0))
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QColor(255, 255, 255, 255))
    painter.setBrush(QColor(255, 255, 255, 255))
    painter.drawPath(path)
    painter.end()

    sptr = img.constBits()
    sptr.setsize(_image_nbytes(img))
    src = np.frombuffer(sptr, np.uint8).reshape(
        h, img.bytesPerLine() // 4, 4)[:, :w, :]
    mptr = mask.constBits()
    mptr.setsize(_image_nbytes(mask))
    msk = np.frombuffer(mptr, np.uint8).reshape(
        h, mask.bytesPerLine() // 4, 4)[:, :w, 3]

    out = src.copy()
    out[..., 3] = (out[..., 3].astype(np.uint16) *
                   msk.astype(np.uint16) // 255).astype(np.uint8)
    buf = out.tobytes()
    return QImage(buf, w, h, w * 4, _argb32_format()).copy()


def _cutline_source(geom, target_crs):
    """Write the clip polygon to an in-memory OGR datasource for gdal.Warp."""
    from osgeo import ogr, osr
    path = "/vsimem/qct_dxf_cutline.geojson"
    drv = ogr.GetDriverByName("GeoJSON")
    try:
        drv.DeleteDataSource(path)
    except Exception as exc:
        qct_log.debug("raster export", exc)
    ds = drv.CreateDataSource(path)
    srs = osr.SpatialReference()
    srs.ImportFromWkt(target_crs.toWkt())
    layer = ds.CreateLayer("cutline", srs, ogr.wkbPolygon)
    feat = ogr.Feature(layer.GetLayerDefn())
    feat.SetGeometry(ogr.CreateGeometryFromWkt(geom.asWkt()))
    layer.CreateFeature(feat)
    feat = None
    ds = None
    return path


def desaturate_geotiff(path, colour_mode, threshold=128, grey_method=None,
                       colorize_rgb=(0, 0, 0), strength=100, log=None):
    """
    Apply the same colour treatment to an already written GeoTIFF. Only
    meaningful for a 3+ band (RGB) raster -- single band data is left alone.
    """
    log = log or (lambda m: None)
    if colour_mode == RasterSpec.COLOUR:
        return path
    grey_method = grey_method or RasterSpec.LIGHTNESS
    from osgeo import gdal
    gdal.UseExceptions()
    src = gdal.Open(path, gdal.GA_Update)
    if src is None:
        return path
    if src.RasterCount < 3:
        log("  single-band raster: colour mode ignored")
        src = None
        return path
    r = src.GetRasterBand(1).ReadAsArray().astype(np.float32)
    g = src.GetRasterBand(2).ReadAsArray().astype(np.float32)
    b = src.GetRasterBand(3).ReadAsArray().astype(np.float32)

    if colour_mode == RasterSpec.THRESHOLD:
        grey = _grey_from(r, g, b, grey_method)
        v = np.where(grey >= float(threshold), 255, 0).astype(np.uint8)
        bands = (v, v, v)
    elif colour_mode == RasterSpec.GREY:
        v = np.rint(np.clip(_grey_from(r, g, b, grey_method), 0, 255))
        v = v.astype(np.uint8)
        bands = (v, v, v)
    else:                                   # BW / colorize
        lum = np.clip(_grey_from(r, g, b, RasterSpec.LIGHTNESS), 0, 255) / 255.0
        hue, sat = _rgb_to_hs(colorize_rgb)
        if sat <= 0.0:
            cr = cg = cb = lum * 255.0
        else:
            fr, fg, fb = _hsl_to_rgb(hue, sat, lum)
            cr, cg, cb = fr * 255.0, fg * 255.0, fb * 255.0
        k = max(0.0, min(100.0, float(strength))) / 100.0
        if k < 1.0:
            cr, cg, cb = r + (cr - r) * k, g + (cg - g) * k, b + (cb - b) * k
        bands = tuple(np.rint(np.clip(c, 0, 255)).astype(np.uint8)
                      for c in (cr, cg, cb))

    for i, band in enumerate(bands, start=1):
        src.GetRasterBand(i).WriteArray(band)
    src.FlushCache()
    src = None
    return path


def _flag(enum_owner, name):
    """Scoped-then-unscoped enum lookup (works under both PyQt5 and PyQt6)."""
    holder = getattr(enum_owner, "Flag", None)
    if holder is not None and hasattr(holder, name):
        return getattr(holder, name)
    return getattr(enum_owner, name)


def native_pixel_size(layer, target_crs, project=None):
    """Approximate ground pixel size of a raster in the target CRS."""
    project = project or QgsProject.instance()
    try:
        w = layer.rasterUnitsPerPixelX()
        h = layer.rasterUnitsPerPixelY()
    except Exception:
        return 0.0
    if layer.crs() == target_crs:
        return max(min(abs(w), abs(h)), 1e-9)
    try:
        ct = QgsCoordinateTransform(layer.crs(), target_crs, project)
        ext = ct.transformBoundingBox(layer.extent())
        if layer.width() and layer.height():
            return max(min(ext.width() / layer.width(),
                           ext.height() / layer.height()), 1e-9)
    except Exception as exc:
        qct_log.debug("raster export", exc)
    return max(min(abs(w), abs(h)), 1e-9)


def _size_for(box, pixel_size):
    ncols = int(round(box.width() / pixel_size))
    nrows = int(round(box.height() / pixel_size))
    ncols = max(1, min(ncols, MAX_DIM))
    nrows = max(1, min(nrows, MAX_DIM))
    return ncols, nrows


# --------------------------------------------------------------------------
#  Styled render
# --------------------------------------------------------------------------

def render_styled(spec, target_crs, box, out_path, project=None, log=None,
                  clip_geom=None, colour_mode=None):
    """Render the layer through its QGIS symbology. Returns (path, ncols, nrows, extent)."""
    project = project or QgsProject.instance()
    log = log or (lambda m: None)

    px = spec.pixel_size or native_pixel_size(spec.layer, target_crs, project)
    ncols, nrows = _size_for(box, px)

    ms = QgsMapSettings()
    ms.setLayers([spec.layer])
    ms.setDestinationCrs(target_crs)
    ms.setExtent(box)
    ms.setOutputSize(QSize(ncols, nrows))
    ms.setOutputDpi(96)
    ms.setBackgroundColor(QColor(255, 255, 255, 0))
    try:
        ms.setFlag(_flag(QgsMapSettings, "Antialiasing"), True)
        ms.setFlag(_flag(QgsMapSettings, "UseAdvancedEffects"), True)
        ms.setFlag(_flag(QgsMapSettings, "DrawLabeling"), False)
    except Exception as exc:                                        # pragma: no cover
        qct_log.debug("raster export", exc)
    try:
        ms.setTransformContext(project.transformContext())
    except Exception as exc:                                        # pragma: no cover
        qct_log.debug("raster export", exc)

    job = QgsMapRendererSequentialJob(ms)
    job.start()
    job.waitForFinished()
    img = job.renderedImage()
    if img is None or img.isNull():
        raise RuntimeError("render produced an empty image")

    mode = colour_mode or spec.colour_mode
    img = apply_colour_mode(img, mode, spec.mono_threshold, spec.grey_method,
                            spec.colorize_rgb, spec.colorize_strength)

    # setOutputSize may widen the extent to match the output aspect ratio --
    # georeference against what was actually drawn, not what we asked for.
    actual = ms.visibleExtent()

    fmt = spec.fmt
    if clip_geom is not None and not clip_geom.isEmpty():
        img = apply_polygon_mask(img, clip_geom, actual)
        if fmt == RasterSpec.FMT_JPG:
            # JPEG cannot carry the mask, and flattening it would paint the
            # area outside the polygon solid white over the drawing.
            log("  polygon clip needs an alpha channel: writing PNG not JPEG")
            fmt = RasterSpec.FMT_PNG
            out_path = os.path.splitext(out_path)[0] + ".png"

    if fmt == RasterSpec.FMT_JPG:
        # JPEG has no alpha channel, so composite onto white first.
        flat = QImage(img.size(), _rgb32_format())
        flat.fill(QColor(255, 255, 255))
        p = QPainter(flat)
        p.drawImage(0, 0, img)
        p.end()
        ok = flat.save(out_path, "JPG", spec.jpg_quality)
    else:
        ok = img.save(out_path, "PNG")
    if not ok:
        raise RuntimeError("could not write %s" % out_path)

    _write_world_file(out_path, actual, img.width(), img.height())
    return out_path, img.width(), img.height(), actual


# --------------------------------------------------------------------------
#  Source-data clip
# --------------------------------------------------------------------------

def clip_source(spec, target_crs, box, out_path, project=None, log=None,
                clip_geom=None, colour_mode=None):
    """gdal.Warp the original pixels into the crop box. Returns (path, ncols, nrows, extent)."""
    project = project or QgsProject.instance()
    log = log or (lambda m: None)

    px = spec.pixel_size or native_pixel_size(spec.layer, target_crs, project)
    ncols, nrows = _size_for(box, px)
    # Snap the box so that width/height are an exact whole number of pixels.
    exact = QgsRectangle(box.xMinimum(), box.yMinimum(),
                         box.xMinimum() + ncols * px,
                         box.yMinimum() + nrows * px)

    src = _gdal_source(spec.layer)
    if src:
        try:
            from osgeo import gdal
            gdal.UseExceptions()
            cutline = None
            if clip_geom is not None and not clip_geom.isEmpty():
                try:
                    cutline = _cutline_source(clip_geom, target_crs)
                except Exception as exc:
                    log("  cutline unavailable (%s): clipping to the box" % exc)
            extra = {}
            if cutline:
                extra = {"cutlineDSName": cutline, "dstAlpha": True}
            opts = gdal.WarpOptions(
                format="GTiff",
                dstSRS=target_crs.toWkt(),
                outputBounds=(exact.xMinimum(), exact.yMinimum(),
                              exact.xMaximum(), exact.yMaximum()),
                width=ncols, height=nrows,
                resampleAlg="cubic",
                creationOptions=["COMPRESS=DEFLATE", "TILED=YES",
                                 "BIGTIFF=IF_SAFER"],
                **extra
            )
            gdal.Warp(out_path, src, options=opts)
            if cutline:
                try:
                    gdal.Unlink(cutline)
                except Exception as exc:
                    qct_log.debug("raster export", exc)
            desaturate_geotiff(out_path, colour_mode or spec.colour_mode,
                               spec.mono_threshold, spec.grey_method,
                               spec.colorize_rgb, spec.colorize_strength, log)
            _write_world_file(out_path, exact, ncols, nrows)
            return out_path, ncols, nrows, exact
        except Exception as exc:
            log("  GDAL clip failed (%s); using QGIS raster writer" % exc)

    # Fallback: QGIS raster pipe writer (handles WMS/WCS/memory providers).
    provider = spec.layer.dataProvider()
    pipe = QgsRasterPipe()
    if not pipe.set(provider.clone()):
        raise RuntimeError("could not build raster pipe")
    projector = QgsRasterProjector()
    projector.setCrs(spec.layer.crs(), target_crs)
    pipe.insert(2, projector)
    writer = QgsRasterFileWriter(out_path)
    writer.setOutputFormat("GTiff")
    err = writer.writeRaster(pipe, ncols, nrows, exact, target_crs,
                             project.transformContext())
    if err != 0:
        raise RuntimeError("QgsRasterFileWriter error %s" % err)
    desaturate_geotiff(out_path, colour_mode or spec.colour_mode,
                       spec.mono_threshold, spec.grey_method,
                       spec.colorize_rgb, spec.colorize_strength, log)
    _write_world_file(out_path, exact, ncols, nrows)
    return out_path, ncols, nrows, exact


def _gdal_source(layer):
    """Best-effort GDAL-readable source string for a raster layer."""
    try:
        if layer.providerType() != "gdal":
            return None
    except Exception:
        return None
    uri = layer.source()
    if not uri:
        return None
    return uri


# --------------------------------------------------------------------------
#  World file + DXF attachment
# --------------------------------------------------------------------------

_WORLD_EXT = {".png": ".pgw", ".jpg": ".jgw", ".jpeg": ".jgw",
              ".tif": ".tfw", ".tiff": ".tfw"}

# Everything a previous export of the same layer may have left behind.
_SIDECAR_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff",
                 ".pgw", ".jgw", ".tfw", ".wld", ".aux.xml")


def new_image_session():
    """
    State shared by every raster in one export run.

    Names must be unique *within* a run but must overwrite whatever a previous
    run left behind -- those are two different requirements and conflating
    them is how you end up with two layers pointing at the same image.
    """
    return {"used": set(), "warned": False}


def _sidecar_paths(stem_path):
    paths = []
    for ext in _SIDECAR_EXTS:
        paths.append(stem_path + ext)
        paths.append(stem_path + ext + ".aux.xml")
    return paths


def _clear_sidecars(stem_path):
    """
    Delete a previous export of this stem, including its world file and any
    leftovers from a different output format. Returns False if anything could
    not be removed -- on Windows that means the file is open in CAD or QGIS.
    """
    ok = True
    for path in _sidecar_paths(stem_path):
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                ok = False
    return ok


def clear_image_folder(out_dir, base_name, log=None):
    """
    Remove images left by a previous export of the same drawing name.

    Re-exporting over an existing DXF replaces the drawing, so every image in
    its "<name>_images" folder belongs to the old drawing. Layers that were
    renamed or unticked would otherwise leave orphans behind. Only files with
    image or world-file extensions are touched; anything else is left alone.
    Returns the number of files that could not be removed (locked in CAD/QGIS).
    """
    log = log or (lambda m: None)
    img_dir = os.path.join(out_dir, base_name + "_images")
    if not os.path.isdir(img_dir):
        return 0
    removed = locked = 0
    for fname in os.listdir(img_dir):
        low = fname.lower()
        if not low.endswith(_SIDECAR_EXTS + tuple(e + ".aux.xml"
                                                  for e in _SIDECAR_EXTS)):
            continue
        try:
            os.remove(os.path.join(img_dir, fname))
            removed += 1
        except OSError:
            locked += 1
    if removed:
        log("Cleared %d old image file(s) from %s" % (removed, img_dir))
    if locked:
        log("  %d old image file(s) could not be removed -- probably open in "
            "CAD or QGIS. Close them and export again to clean up." % locked)
    try:
        os.rmdir(img_dir)          # only succeeds when empty
    except OSError:
        pass
    return locked


def reserve_image_stem(img_dir, base_stem, session, log=None):
    """
    Claim a file stem for this run, clearing any previous export of it.

    Falls back to a numbered name when the existing file is locked, rather
    than silently leaving the old image in place and reporting success.
    """
    log = log or (lambda m: None)
    used = session.setdefault("used", set())
    for attempt in range(1, 51):
        stem = base_stem if attempt == 1 else "%s_%d" % (base_stem, attempt)
        if stem.lower() in used:
            continue
        if _clear_sidecars(os.path.join(img_dir, stem)):
            used.add(stem.lower())
            return stem
        if not session.get("warned"):
            session["warned"] = True
            log("  '%s' could not be replaced -- it is probably open in CAD "
                "or QGIS. Writing to a new file instead so the drawing does "
                "not end up pointing at a stale image." % stem)
    raise RuntimeError("no free image file name for %r" % base_stem)


def _write_world_file(image_path, extent, ncols, nrows):
    base, ext = os.path.splitext(image_path)
    wext = _WORLD_EXT.get(ext.lower())
    if not wext:
        return
    px = extent.width() / float(ncols)
    py = extent.height() / float(nrows)
    try:
        with open(base + wext, "w", encoding="utf-8") as f:
            f.write("%.10f\n0.0\n0.0\n%.10f\n%.10f\n%.10f\n" % (
                px, -py,
                extent.xMinimum() + px / 2.0,
                extent.yMaximum() - py / 2.0))
    except OSError as exc:
        qct_log.debug("raster export", exc)


def export_raster_layer(doc, spec, target_crs, box, out_dir, base_name,
                        relative_paths=True, project=None, log=None,
                        clip_geom=None, session=None):
    """
    Produce the sidecar image(s) and attach them to the DXF.

    When spec.extra_bw is set, a second black & white copy is written and
    attached on its own DXF layer, so the drawing carries both and either can
    be frozen in CAD.

    Returns the list of image paths written.
    """
    log = log or (lambda m: None)
    session = session if session is not None else new_image_session()
    img_dir = os.path.join(out_dir, base_name + "_images")
    os.makedirs(img_dir, exist_ok=True)

    safe = "".join(c if (c.isalnum() or c in "-_") else "_"
                   for c in spec.layer.name())[:60] or "raster"

    jobs = [(spec.colour_mode, spec.dxf_layer, "")]
    if spec.extra_bw and spec.colour_mode not in (RasterSpec.BW,
                                                  RasterSpec.THRESHOLD):
        jobs.append((RasterSpec.BW,
                     spec.dxf_layer + (spec.bw_suffix or "_BW"), "_bw"))

    written = []
    for colour_mode, dxf_layer, name_suffix in jobs:
        if spec.mode == RasterSpec.MODE_SOURCE:
            ext = ".tif"
        else:
            ext = ".jpg" if spec.fmt == RasterSpec.FMT_JPG else ".png"

        stem = reserve_image_stem(img_dir, safe + name_suffix, session, log)
        out_path = os.path.join(img_dir, stem + ext)

        if spec.mode == RasterSpec.MODE_SOURCE:
            path, ncols, nrows, extent = clip_source(
                spec, target_crs, box, out_path, project, log,
                clip_geom=clip_geom, colour_mode=colour_mode)
        else:
            path, ncols, nrows, extent = render_styled(
                spec, target_crs, box, out_path, project, log,
                clip_geom=clip_geom, colour_mode=colour_mode)

        has_alpha = path.lower().endswith(".png")
        ring = None
        if clip_geom is not None and not clip_geom.isEmpty():
            ring = clip_ring_pixels(clip_geom, extent, ncols, nrows, log)

        dxf_path = path
        if relative_paths:
            rel = os.path.relpath(path, out_dir)
            # AutoCAD resolves these against the drawing folder.
            dxf_path = rel.replace(os.sep, "\\")

        doc.add_image(
            dxf_layer,
            dxf_path,
            (extent.xMinimum(), extent.yMinimum()),
            (ncols, nrows),
            extent.width() / float(ncols),
            extent.height() / float(nrows),
            brightness=spec.brightness,
            contrast=spec.contrast,
            fade=spec.fade,
            show_frame=spec.show_frame,
            transparency=spec.transparency,
            clip_pixels=ring,
            use_transparency=has_alpha,
        )
        log("  %s [%s, %s clip] -> %s on layer %s (%d x %d px, %.4g units/px)"
            % (spec.layer.name(), colour_mode,
               "polygon" if ring else "rectangle", os.path.basename(path),
               dxf_layer, ncols, nrows, extent.width() / float(ncols)))
        written.append(path)

    return written
