# -*- coding: utf-8 -*-
"""
QCT GIS2DXF Exporter -- help_dialog

Non-modal Help / About window. Content is kept here as HTML rather than in a
separate resource file so the plugin stays a flat, self-contained folder.

Author: Dat Vu
"""

import os

from qgis.PyQt.QtCore import QSettings, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
)

from . import qct_log

REPO_URL = "https://github.com/QCivilTools"
EMAIL = "datmast@gmail.com"


def plugin_version(plugin_dir):
    """Read the version out of metadata.txt so it is never duplicated in code."""
    path = os.path.join(plugin_dir, "metadata.txt")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("version="):
                    return line.split("=", 1)[1].strip()
    except OSError as exc:
        qct_log.debug("help window", exc)
    return "unknown"


_CSS = """
<style>
body   { font-family: sans-serif; font-size: 10pt; }
h2     { color: #1e5696; margin-bottom: 4px; }
h3     { color: #1e5696; margin-bottom: 2px; margin-top: 14px; }
code   { background: #eef2f7; padding: 1px 3px; }
th     { text-align: left; background: #eef2f7; padding: 3px 6px; }
td     { padding: 3px 6px; vertical-align: top; }
.note  { background: #fff6e0; padding: 6px 8px; border-left: 3px solid #e0a300; }
</style>
"""

USAGE_HTML = _CSS + """
<h2>Exporting a drawing</h2>
<ol>
<li><b>Layers tab</b> &mdash; tick the vector and raster layers to include.
    <i>Only visible layers</i> matches the current layer tree.</li>
<li><b>Crop box tab</b> &mdash; set the area to export. Nothing outside the box
    is written.</li>
<li>Choose an <b>output DXF</b> at the bottom and press <b>Export DXF</b>.</li>
</ol>
<p>The window is non-modal: pan and zoom the map while it is open.</p>

<h3>Crop box</h3>
<table width="100%">
<tr><th width="34%">Draw box on map</th>
    <td>Click-drag a rectangle on the canvas. Esc cancels. Your previous map
    tool is restored automatically.</td></tr>
<tr><th>Use canvas extent</th><td>The current view, reprojected to the output CRS.</td></tr>
<tr><th>Use checked layers extent</th><td>Union of every ticked layer.</td></tr>
<tr><th>Type coordinates</th><td>The X/Y min/max fields are always editable.</td></tr>
<tr><th>Draw polygon on map</th>
    <td>Click each vertex; right-click or double-click closes the ring.
    Backspace removes the last vertex, Esc abandons it. Vectors are clipped to
    the polygon and rasters are masked to it.</td></tr>
<tr><th>Use selected polygon</th>
    <td>Takes the selected feature(s) of the active polygon layer as the clip
    boundary &mdash; a designation, catchment or lot boundary, for instance.
    Several selected features are merged.</td></tr>
</table>
<p>Rasters are clipped two ways at once: a real polygonal clip boundary is
written into the drawing (so CAD clips the image itself, and you can still
adjust it there with IMAGECLIP), and the image alpha is masked to match. A
blue band previews the clip polygon. <b>Clear polygon</b> returns to a
plain rectangle. Interior rings are honoured, so a polygon with a hole leaves
a genuine hole.</p>
<p>A dashed red band previews the box. <b>Buffer</b> grows it on all sides.</p>

<h3>Vector layers</h3>
<table width="100%">
<tr><th width="34%">DXF layer</th><td>Name of the layer created in the drawing. Editable.</td></tr>
<tr><th>Colour</th><td><i>From symbology</i> writes each feature's symbol colour
    as a true colour (group 420). <i>Black</i> forces every entity black &mdash;
    usually what you want for a plot. <i>ByLayer</i> inherits.</td></tr>
<tr><th>Elevation</th><td><i>2D</i> flattens everything to Z=0. <i>Geometry Z</i>
    uses the vertex Z. Or pick a numeric field &mdash; this is how contours land
    on the right levels for surface building.</td></tr>
<tr><th>Label field</th><td>Writes the field value as TEXT on a companion
    <code>&lt;layer&gt;_TEXT</code> layer.</td></tr>
<tr><th>Point block</th>
    <td>Point layers only. Instead of a bare POINT, insert each feature as a
    <b>block with attributes</b> &mdash; the standard survey and civil handoff.
    Pick the marker shape (cross, circle, circle + cross, square, triangle,
    dot); the block is named <code>QCT_&lt;layer&gt;</code>. Every field
    becomes an ATTRIB, so CAD can pull the whole table back out with ATTEXT or
    Data Extraction, and Civil 3D can build points from it. Attributes are
    written invisible by default, so the values are carried without cluttering
    the plot &mdash; tick <i>Show block attributes</i> on the options tab to
    display them. Marker size and attribute text height are set there too.
    Field names become tags: upper-cased, spaces replaced, accents folded and
    duplicates numbered.</td></tr>
<tr><th>Split layer by field</th><td>Creates <code>LAYER_value</code> for each
    distinct attribute value instead of one layer.</td></tr>
</table>

<h3>What the geometry becomes</h3>
<table width="100%">
<tr><th width="34%">Point</th><td>POINT (marker style follows <code>$PDMODE</code>)</td></tr>
<tr><th>Line, constant Z</th><td>LWPOLYLINE with an elevation</td></tr>
<tr><th>Line, varying Z</th><td>True 3D POLYLINE</td></tr>
<tr><th>Polygon</th><td>Closed LWPOLYLINE per ring, plus an optional solid HATCH</td></tr>
</table>
<p>Curves are segmentized and multipart features are split into parts.</p>

<h3>Raster layers</h3>
<table width="100%">
<tr><th width="34%">Styled render</th>
    <td>Draws the layer through its current QGIS renderer. Use this for DEMs,
    hillshades, pseudocolour and stretched imagery &mdash; what you see in QGIS
    is what lands in CAD.</td></tr>
<tr><th>Source pixels</th>
    <td>A GDAL clip of the original raster to the crop box, as a GeoTIFF.
    Use for plain RGB orthos where you want untouched radiometry.</td></tr>
<tr><th>Colour</th>
    <td><i>Colour</i> leaves the styled colours alone.<br>
    <i>Greyscale</i> desaturates using whichever of the three QGIS methods you
    pick on the options tab.<br>
    <i>Black &amp; white (colorize)</i> is the same operation as the QGIS
    Hue/Saturation <b>Colorize</b> option with black at 100&nbsp;% strength:
    every pixel keeps its lightness and only takes the hue and saturation of
    the colorize colour. The full tonal range survives, which is what keeps an
    aerial readable under linework. Set the colorize colour to something other
    than black for a tint (sepia, blue), and drop the strength to blend back
    towards the original.<br>
    <i>Threshold (1-bit)</i> forces every pixel to pure black or white. Only
    worth using for scanned line drawings &mdash; on a photo it destroys all
    the mid-tones.</td></tr>
<tr><th>+ B&amp;W copy</th>
    <td>Writes a <i>second</i>, black &amp; white copy of the raster and
    attaches it on a companion <code>&lt;layer&gt;_BW</code> layer. The
    drawing then carries both versions and you freeze whichever you do not
    want &mdash; colour on screen, mono for the plot.</td></tr>
<tr><th>Pixel size</th>
    <td>Ground units per pixel. Defaults to the layer's native resolution.
    Larger values mean smaller files.</td></tr>
<tr><th>Format</th><td>PNG keeps alpha, so nodata stays transparent. JPEG is
    smaller but opaque.</td></tr>
</table>
<p class="note"><b>Rasters are attached, not embedded.</b> Each one is written
as a file in a <code>&lt;drawing&gt;_images</code> folder next to the DXF and
referenced from it, exactly like an AutoCAD image attachment. <b>Keep that
folder with the DXF when you send it out</b>, or CAD will show empty frames.
Brightness, contrast and fade are stored in the drawing, so they stay
adjustable in CAD afterwards.</p>
"""

TROUBLE_HTML = _CSS + """
<h2>Troubleshooting</h2>

<h3>CAD will not open the DXF</h3>
<p>Try <b>Maximum compatibility</b> on the options tab &mdash; it omits the
LAYOUT and paper-space objects and writes the leanest legal file.</p>
<p>To narrow it down, export once with all rasters unticked. If that opens,
the problem is in the image attachment; if it still fails, it is the drawing
scaffolding. In AutoCAD press <b>F2</b> to open the text window &mdash; the
error usually names a line number.</p>

<h3>Images show as empty frames</h3>
<p>The <code>_images</code> folder was not sent with the drawing, or it was
renamed. By default the paths written into the DXF are relative to the DXF, so
the two must travel together. Untick <i>relative image paths</i> to write
absolute paths instead (only useful on your own machine).</p>

<h3>A setting seems to have no effect after reinstalling</h3>
<p>Restart QGIS. Reinstalling a plugin does not always reload the modules
already held in memory, so the previous version can keep running. The plugin
now evicts its own modules on load, but a restart is the certain fix.</p>

<h3>The raster is still a rectangle after a polygon clip</h3>
<p>The drawing must tell AutoCAD to honour image transparency, otherwise a
masked PNG renders fully opaque and nothing looks clipped. That flag is now
written, along with a genuine polygonal clip boundary. If an older export is
open, re-export it.</p>
<p>A DXF image carries one boundary polygon, so if your clip polygon has holes
or several parts, the CAD boundary uses the largest ring and the rest is
handled by the image alpha. The log says when this happens.</p>

<h3>Black &amp; white looks flat or blown out</h3>
<p>You are probably on <i>Threshold (1-bit)</i>, which only ever writes pure
black or pure white and has no mid-tones to adjust. Switch to <i>Black &amp;
white (colorize)</i>, which preserves lightness. The threshold cut-off on the
options tab affects the 1-bit mode only.</p>

<h3>Polygon clip on a JPEG raster</h3>
<p>JPEG has no alpha channel, so a polygon-clipped raster is written as PNG
instead and the log says so. Otherwise the area outside the polygon would
plot as solid white over your drawing.</p>

<h3>Images sit on top of the linework</h3>
<p>Rasters are written first so they come earlier in the file, but DXF has no
draw-order table here. Select the images in CAD and send to back once.</p>

<h3>Everything landed at Z=0</h3>
<p>Set <b>Elevation</b> per layer on the Layers tab. It defaults to
<i>Geometry Z</i> only when the layer actually has Z values.</p>

<h3>Text is the wrong size</h3>
<p>Label height is in map units, not points. At 1:1 in metres, 2.5 means
2.5&nbsp;m tall.</p>

<h3>The export is enormous</h3>
<p>Raster pixel size is the usual cause. Halving the resolution quarters the
file. Greyscale and JPEG both help too. Sides are capped at 16384&nbsp;px.</p>

<h3>Nothing was exported</h3>
<p>Check that the crop box actually overlaps the data, and that the output CRS
is the one you meant &mdash; the box coordinates are in the output CRS, not the
layer CRS.</p>
"""


def about_html(version):
    return _CSS + """
<h2>QCT GIS2DXF Exporter</h2>
<p>Version <b>%s</b> &mdash; part of the QCivilTools (QCT) suite.</p>
<p>Exports any mix of QGIS vector and raster layers to a single AutoCAD R2000
(AC1015) DXF, clipped to a crop box, with rasters attached as image xrefs.</p>

<h3>Technical notes</h3>
<ul>
<li>The DXF is written directly rather than through QgsDxfExport, which cannot
emit raster IMAGE entities.</li>
<li>Files carry a full R2000 header, a complete DIMSTYLE record and the
CLASSES registrations AutoCAD requires, including
<code>ACAD_IMAGE_DICT</code>, <code>IMAGEDEF</code> and
<code>IMAGEDEF_REACTOR</code> for the image attachments.</li>
<li>Layer names are folded to ASCII and text is escaped as
<code>\\U+XXXX</code>, since AC1015 declares an ANSI code page.</li>
<li>No third-party Python packages are required.</li>
<li>Licensed under the GNU General Public License v2.0 or later.</li>
</ul>

<h3>Author</h3>
<p>Dat Vu &mdash; <a href="mailto:%s">%s</a><br>
<a href="%s">%s</a></p>
""" % (version, EMAIL, EMAIL, REPO_URL, REPO_URL)


class HelpDialog(QDialog):
    """Non-modal help window."""

    def __init__(self, plugin_dir, parent=None):
        super(HelpDialog, self).__init__(parent)
        self.setWindowTitle("QCT GIS2DXF Exporter — Help")
        self.setModal(False)
        self.setMinimumSize(380, 280)
        self.resize(720, 640)
        try:
            saved = QSettings().value("QCivilTools/Gis2Dxf/helpGeometry")
            if saved:
                self.restoreGeometry(saved)
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("help window", exc)

        icon_path = os.path.join(plugin_dir, "resources", "icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        version = plugin_version(plugin_dir)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        for title, html in (("Using the tool", USAGE_HTML),
                            ("Troubleshooting", TROUBLE_HTML),
                            ("About", about_html(version))):
            browser = QTextBrowser()
            browser.setOpenExternalLinks(True)
            browser.setHtml(html)
            tabs.addTab(browser, title)
        layout.addWidget(tabs, 1)

        row = QHBoxLayout()
        btn_repo = QPushButton("Open GitHub")
        btn_repo.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(REPO_URL)))
        row.addWidget(btn_repo)
        row.addStretch(1)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.close)
        row.addWidget(btn_close)
        layout.addLayout(row)

    def closeEvent(self, event):
        try:
            QSettings().setValue("QCivilTools/Gis2Dxf/helpGeometry",
                                 self.saveGeometry())
        except Exception as exc:                                    # pragma: no cover
            qct_log.debug("help window", exc)
        super(HelpDialog, self).closeEvent(event)
