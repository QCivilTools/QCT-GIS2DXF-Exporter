# QCT GIS2DXF Exporter

Part of the **QCivilTools (QCT)** suite — <https://github.com/QCivilTools>

Export any mix of QGIS vector and raster layers to a single AutoCAD DXF,
clipped to a crop box, with the rasters attached as **image xrefs** rather than
traced or rasterised into geometry.

---

## What it produces

A single AC1015 (AutoCAD R2000) DXF plus a sidecar `<name>_images/` folder:

```
site_export.dxf
site_export_images/
    ortho.png        + ortho.pgw
    dem_hillshade.png + dem_hillshade.pgw
```

The DXF carries a proper `CLASSES` section and the
`ACAD_IMAGE_DICT` / `IMAGEDEF` / `IMAGEDEF_REACTOR` / `RASTERVARIABLES`
objects, so images open **in place, at the right scale and rotation** in
AutoCAD, Civil 3D and BricsCAD — no manual re-attach, no world-file fiddling.
Keep the `_images` folder next to the DXF when you send it out.

## Crop box

Four ways to set it, all on the **Crop box & options** tab:

| Method | Notes |
|---|---|
| **Draw box on map** | Click-drag a rectangle on the canvas; Esc cancels. The previous map tool is restored automatically. |
| **Use canvas extent** | Current view, reprojected to the output CRS. |
| **Use checked layers extent** | Union of every ticked layer. |
| **Type coordinates** | X/Y min/max fields are always editable. |
| **Draw polygon on map** | Click vertices, right-click or double-click to close. Backspace undoes, Esc cancels. |
| **Use selected polygon** | The selected feature(s) of the active polygon layer become the clip boundary. |

With a polygon clip active, vectors are intersected with it and rasters are
masked to it (interior rings become real holes). Each image also gets a genuine
polygonal clip boundary in the DXF, so CAD clips the raster itself and
`IMAGECLIP` can adjust it afterwards. A dashed red band previews the
box and a blue band the polygon. A buffer can be added in map
units. The dialog is **non-modal** — pan and zoom while it is open.

## Vectors

| Geometry | DXF entity |
|---|---|
| Point / MultiPoint | `POINT` (display controlled by `$PDMODE`), or an `INSERT` block with `ATTRIB`s |
| Line, constant Z | `LWPOLYLINE` with group 38 elevation |
| Line, varying Z | true 3D `POLYLINE` / `VERTEX` |
| Polygon | closed `LWPOLYLINE` per ring, optional solid `HATCH` |
| Label field | `TEXT` on a `<layer>_TEXT` layer |

- **Colour** — per feature from the layer's symbology, written as true colour
  (group 420) with the nearest ACI as the fallback; or forced black; or ByLayer.
- **Lineweight** — symbol width in mm snapped to the nearest legal AutoCAD
  lineweight.
- **Linetype** — Qt pen style mapped to `DASHED` / `DOTTED` / `DASHDOT` / `DIVIDE`.
- **Elevation** — 2D flat, geometry Z, or any numeric attribute field, plus a
  global offset. Contours exported with geometry Z land on the right levels for
  surface building in Civil 3D.
- **Point block** — point layers can be exported as a block reference per
  feature instead of a bare point, with every field carried as an attribute.
  Six marker shapes; the block is named `QCT_<layer>`. This is the usual
  survey/civil handoff: CAD pulls the table back out with `ATTEXT` or Data
  Extraction. Attributes are invisible by default so the values travel without
  cluttering the plot.
- **Split layer by field** — writes `PARCELS_<value>` layers, one per attribute
  value.
- Curved geometries are segmentized; multipart features are split into parts.

## Rasters

Two modes per layer:

- **Styled render** (default) — draws the layer through its current QGIS
  renderer. Use this for DEMs, hillshades, singleband pseudocolour, stretched
  imagery. What you see in QGIS is what lands in CAD. PNG keeps alpha so
  nodata stays transparent; JPEG is smaller.
- **Source pixels** — `gdal.Warp` clip of the original raster to the crop box
  and output CRS, written as a compressed GeoTIFF. Use for plain RGB orthos
  where you want untouched radiometry.

**Colour mode** per layer: *Colour*, *Greyscale*, *Black & white (colorize)*
or *Threshold (1-bit)*.

*Black & white (colorize)* is the same operation as the QGIS Hue/Saturation
**Colorize** option with black at 100% strength — each pixel keeps its
lightness and takes only the hue and saturation of the colorize colour, so the
full tonal range survives and an aerial stays readable under linework. The
colorize colour and strength are adjustable, so a sepia or blue tint works too.
*Threshold (1-bit)* is the hard black/white cut, useful only for scanned line
drawings. Conversion
runs on the raw ARGB buffer so nodata stays transparent — the QImage
greyscale formats would drop the alpha channel and turn nodata opaque black.

**+ B&W copy** attaches a *second*, black & white version of the raster on a
companion `<layer>_BW` layer, so the drawing carries both — colour on screen,
mono for the plot — and either can be frozen in CAD.

Pixel size defaults to the layer's native ground resolution and can be
overridden per layer. Brightness, contrast and fade are written into the
`IMAGE` entity, so they are adjustable in CAD afterwards.

Images are written first so they sit at the bottom of the entity list. DXF has
no draw-order table here — if your CAD stacks them over the linework, select
the images and send to back once.

## Install

Copy the `QCT_GIS2DXF` folder into your QGIS profile plugins directory:

```
%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\
```

Then enable **QCT GIS2DXF Exporter** in *Plugins → Manage and Install Plugins*.

## Suite integration

The tool registers on the shared **QCivilTools** top-level menu in the QGIS
menu bar and on the shared **QCivilTools** toolbar, alongside the rest of the
QCT suite — not under *Plugins → …*.

`qct_menu.py` handles this and is written to be dropped into any other QCT
plugin unchanged. Whichever QCT plugin loads first creates the menu and
toolbar; the others find and reuse them. Discovery matches on object name
first (`QCivilToolsMenu`) and then on visible title, so a QCT plugin built
before this helper existed is still recognised rather than spawning a
duplicate menu. Entries are kept alphabetical, and the menu and toolbar are
removed once the last QCT plugin unloads.

Requires QGIS 3.28+. No third-party Python packages — the DXF writer is
self-contained.

## Help

The **Help** button at the bottom of the export window opens a three-tab
reference: *Using the tool*, *Troubleshooting* (what to try when CAD refuses
the drawing, missing image frames, Z=0 exports, oversized files) and *About*.

## Notes and limits

- Crop box is an axis-aligned rectangle. Polygon-shaped crops are not yet
  supported.
- Symbology is exported as colour/lineweight/linetype on plain entities, not as
  blocks and pattern hatches. That is deliberate: it gives clean, editable CAD
  linework rather than thousands of anonymous blocks.
- Labels come from a single attribute field, not from the QGIS labelling
  engine's placement.
- Very large rasters are capped at 16384 px per side.
- Export runs on the main thread; QGIS will be busy during a large job. Use the
  Cancel button to stop early — whatever has been built so far is still written.

## License

GNU General Public License v2.0 or later. See `LICENSE`.

## Author

Dat Vu — <datmast@gmail.com>
