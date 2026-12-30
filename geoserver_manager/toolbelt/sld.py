#! python3  # noqa: E265

"""
SLD helpers shared by the Styles and Layers tabs: what version a document is,
which content type and encoding GeoServer wants for it, and how to move a
style between a QGIS layer and an SLD string.

Nothing here imports `qgis` at module level, so `sld_version` and
`sld_content_type` (the part with the rules worth pinning) are testable in an
interpreter without QGIS, like the CI unit job. The functions that do touch a
QGIS layer import it when called, and must run on the GUI thread: they read and
write live layer objects (see invariant 9 in docs/development/invariants.md).
`icon_package` imports it only to word a refusal.
"""

import html
import io
import math
import re
import tempfile

# The document is the user's own, and expat refuses entity expansion.
import xml.etree.ElementTree as ElementTree  # nosec B405
import zipfile
from pathlib import Path
from urllib.parse import quote, urlparse
from urllib.request import url2pathname

# GeoServer chooses its SLD parser from the request's content type, not from the
# document. Send the wrong one and it stores the body under the wrong
# languageVersion: accepted, rendered, and mislabelled.
SLD_1_0 = "application/vnd.ogc.sld+xml"
SLD_1_1 = "application/vnd.ogc.se+xml"

_VERSION = re.compile(
    r"StyledLayerDescriptor[^>]*\bversion\s*=\s*[\"']([\d.]+)[\"']", re.IGNORECASE
)
# QGIS writes Symbology Encoding elements (se:PolygonSymbolizer, …) for SLD 1.1.
_SE_NAMESPACE = re.compile(r"xmlns:se\s*=|<\s*se:", re.IGNORECASE)
# An XML declaration up to its encoding's name, which a rewrite replaces.
_DECLARATION = re.compile(
    r"^(\ufeff?\s*<\?xml\b[^>]*?\bencoding\s*=\s*[\"'])([\w.:-]+)"
)
_RASTER = re.compile(r"<\s*(?:\w+:)?RasterSymbolizer\b")
# An OnlineResource href as three groups: up to its value, the quote, the value.
_HREF = re.compile(
    r"(<\s*(?:\w+:)?OnlineResource\b[^>]*?\b(?:\w+:)?href\s*=\s*)([\"'])(.*?)\2",
    re.DOTALL,
)
# A path from the root, or a URI of any scheme but "file:" without a slash.
_ABSOLUTE = re.compile(r"^(?:[/\\]|file:/|(?!file:)[A-Za-z][\w+.-]*:)", re.IGNORECASE)
# A URI scheme; two letters at least, so that C:/ stays a Windows path.
_SCHEME = re.compile(r"^[A-Za-z][\w+.-]+:")
_ROOTED = re.compile(r"^(?:[/\\]|[A-Za-z]:)")
_COMMENT = re.compile(r"<!--(.*?)-->", re.DOTALL)
_FONT_HREF = re.compile(r"(\bhref\s*=\s*[\"']ttf://)([^\"']*)")
# The images GeoServer unpacks from a style zip, lower-cased (2.28.5).
_ZIP_IMAGES = (".svg", ".png", ".jpg", ".bmp", ".gif")
# A Size that holds only an ogc:Literal, which QGIS reads as 0.
_LITERAL_SIZE = re.compile(
    r"<((?:\w+:)?Size)>\s*<((?:\w+:)?Literal)>\s*([^<]*?)\s*</\2>\s*</\1>"
)
# A number in pixels, of which QGIS reads nothing.
_PIXELS = re.compile(r"(?<=\d)px(?=\s*</(?:\w+:)?(?:Size|\w+Parameter)>)")
_MARK_NAME = re.compile(r"(?<=WellKnownName>)\s*([^<]*?)\s*(?=</)")
# QGIS's marker shapes that GeoServer draws right only as qgis://…: its own
# "arrow" and "cross" look different, and the others are unknown to it.
_MARKS = {
    name: f"qgis://{name.replace('_', '')}"
    for name in (
        "arrow cross cross_fill diagonal_half_square half_square left_half_triangle "
        "quarter_circle quarter_square right_half_triangle semi_circle third_circle"
    ).split()
}
# Those it draws under no name.
_UNKNOWN_MARKS = set(
    (
        "asterisk_fill decagon half_arc heart octagon parallelogram_left "
        "parallelogram_right quarter_arc rounded_square shield square_with_corners "
        "star_diamond third_arc trapezoid"
    ).split()
)
# A hatched brush, which QGIS writes as a mark without a size.
_BRUSHES = {
    "horline": "shape://horline",
    "line": "shape://vertline",
    "slash": "shape://slash",
    "backslash": "shape://backslash",
    "cross": "shape://plus",
    "x": "shape://times",
}
_MARKS_IN_QGIS = {
    **{mark: name for name, mark in _MARKS.items()},
    "shape://plus": "cross",
    "shape://times": "x",
}
# The mark a fill repeats, as QGIS writes it: name, size and rotation.
_QGIS_HATCH = re.compile(
    r"(<se:GraphicFill>\s*<se:Graphic>\s*<se:Mark>\s*<se:WellKnownName>)"
    r"(horline|line|slash|backslash|cross|x)"
    r"(</se:WellKnownName>.*?</se:Mark>)"
    r"(?:\s*<se:Size>([\d.]+)</se:Size>)?"
    r"(?:\s*<se:Rotation>\s*<ogc:Literal>(-?[\d.]+)</ogc:Literal>\s*</se:Rotation>)?",
    re.DOTALL,
)
# The same as GeoServer draws it, in SLD 1.0 or 1.1, and not turned.
_GEOSERVER_HATCH = re.compile(
    r"(<((?:\w+:)?)GraphicFill>\s*<\2Graphic>\s*<\2Mark>\s*<\2WellKnownName>)\s*"
    r"(?:shape://(horline|vertline|slash|backslash)"
    r"|wkt://LINESTRING\s*\(\s*(-?[\d.]+)\s+(-?[\d.]+)"
    r"\s*,\s*(-?[\d.]+)\s+(-?[\d.]+)\s*\))"
    r"\s*(</\2WellKnownName>.*?</\2Mark>)\s*"
    r"<\2Size>\s*([\d.]+)\s*</\2Size>(?!\s*<\2Rotation)",
    re.DOTALL,
)
_LABELS = re.compile(
    r"(<(?:\w+:)?TextSymbolizer\b.*?</(?:\w+:)?TextSymbolizer>)", re.DOTALL
)
# A colour and an icon, each with its opacity when it has one.
_COLOUR = re.compile(
    r'(<se:SvgParameter name="(fill|stroke)">[^<]*</se:SvgParameter>)'
    r'(?:\s*<se:SvgParameter name="\2-opacity">([\d.]+)</se:SvgParameter>)?'
)
_ICON = re.compile(
    r"(<se:ExternalGraphic>.*?)(?:<se:Opacity>([\d.]+)</se:Opacity>)?"
    r"(?=<se:Size>|</se:Graphic>)",
    re.DOTALL,
)
_SEE_THROUGH = re.compile(
    r"opacity[\"']?>\s*(?:<(?:\w+:)?Literal>\s*)?0?\.\d", re.IGNORECASE
)


def xml_problem(text):
    """Why `text` is not well-formed XML ("mismatched tag: line 8, column 5"),
    or "" when it is. For a style form's check, before GeoServer sees it."""
    try:
        ElementTree.fromstring(text.encode("utf-8"))  # nosec B314
    except ElementTree.ParseError as error:
        return str(error)
    return ""


def sld_outline(text):
    """(the root element's local name, whether a UserStyle is in it) of a
    well-formed document.

    GeoServer stores a style only from a StyledLayerDescriptor that holds a
    UserStyle: a parsed save refused any other root, and an SLD with none,
    with a 400 (measured on 2.28.5). A raw save, which keeps the text as
    written, stores either, and the layers using the style draw nothing.
    """
    root = ElementTree.fromstring(text.encode("utf-8"))  # nosec B314

    def local(tag):
        return str(tag).rpartition("}")[2]

    return local(root.tag), any(local(e.tag) == "UserStyle" for e in root.iter())


def sld_version(sld):
    """The SLD version of a document: "1.1.0" or "1.0.0".

    Reads the version attribute, and falls back to the Symbology Encoding
    namespace for documents that leave it out: an SE document is 1.1 whatever
    the root element says.
    """
    match = _VERSION.search(sld or "")
    if match:
        return "1.1.0" if match.group(1).startswith("1.1") else "1.0.0"
    return "1.1.0" if _SE_NAMESPACE.search(sld or "") else "1.0.0"


def sld_content_type(sld):
    """The content type GeoServer needs in order to parse this document."""
    return SLD_1_1 if sld_version(sld) == "1.1.0" else SLD_1_0


def style_text(data):
    """A style body as text: UTF-8, else the encoding its XML declaration names.

    GeoServer reads a style as UTF-8, whatever its declaration says. A file
    put in the data directory by hand is served byte for byte, and a Latin-1
    one is no valid UTF-8: it is decoded as it declares.
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    match = _DECLARATION.match(data[:200].decode("latin-1"))
    try:
        return data.decode(match.group(2) if match else "utf-8", errors="replace")
    except LookupError:  # an encoding Python does not know, or not a text one
        return data.decode("utf-8", errors="replace")


def utf8_sld(sld):
    """An SLD, text or bytes, as UTF-8 bytes under a declaration that says so.

    GeoServer reads an SLD body as UTF-8 whatever its declaration names
    (measured on 2.28.5): an ISO-8859-1 SLD 1.0 was stored with replacement
    characters, and an SLD 1.1 one, stored as sent, was read with them.
    """
    text = style_text(sld) if isinstance(sld, bytes) else sld
    match = _DECLARATION.match(text)
    if match and match.group(2).upper() not in ("UTF-8", "UTF8"):
        text = match.group(1) + "UTF-8" + text[match.end() :]
    return text.encode("utf-8")


def has_raster_symbolizer(sld):
    """Whether an SLD draws a raster: GetLegendGraphic then needs a raster layer."""
    return _RASTER.search(sld or "") is not None


def relative_hrefs(sld):
    """The files an SLD points to beside itself, once each, in order.

    GeoServer resolves a relative OnlineResource href (an ExternalGraphic's
    icon, a fill image) against the style's own folder on the server.
    """
    found = [match.group(3) for match in _HREF.finditer(sld or "")]
    found = [href for href in found if href and not _ABSOLUTE.match(href)]
    return list(dict.fromkeys(found))


def _href_path(href):
    """An href's path as text: its query dropped, XML entities decoded."""
    return html.unescape(href.partition("?")[0])


def _local_file(href):
    """The file on this machine an absolute href names, or None."""
    text = _href_path(href)
    if text[:5].lower() == "file:":
        text = url2pathname(urlparse(text).path)
    elif _SCHEME.match(text):
        return None
    path = Path(text)
    try:
        return path if path.is_absolute() and path.is_file() else None
    except OSError:  # a name too long for the file system is no file either
        return None


def local_icons(sld):
    """{href: file} of the icons an SLD draws from files on this machine.

    QGIS writes an SVG or image marker as its file's path, which GeoServer
    looks for in its own data directory (measured on 2.28.5: it drew the
    fallback square), and adds a fallback relative to QGIS's SVG folders,
    "gpsicons/plane.svg": the end of that same path.
    """
    hrefs = [match.group(3) for match in _HREF.finditer(sld or "")]
    found = {href: _local_file(href) for href in hrefs}
    found = {href: path for href, path in found.items() if path is not None}
    files = list(found.values())
    for href in hrefs:
        tail = _href_path(href).replace("\\", "/")
        if href in found or not tail or _SCHEME.match(tail) or _ROOTED.match(tail):
            continue
        for path in files:
            if path.as_posix().endswith(f"/{tail}"):
                found[href] = path
                break
    return found


def icon_package(sld, style_name):
    """(zip, SLD): the SLD zipped with the files its icons are drawn from on
    this machine, and the SLD in it as UTF-8 bytes; None when it names none.

    GeoServer unpacks the zip beside the style. Each href becomes its file's
    name there, after the style's ("roads_plane.svg"), so that two styles'
    icons of one name do not replace each other in the folder they share. A
    parametric SVG keeps its "?fill=…". GeoServer unpacks SVG, PNG, JPG, BMP
    and GIF files only (2.28.5), so a .jpeg goes as .jpg, and any other
    image is refused (RuntimeError) before a request. Measured on 2.28.5: a
    zip POST keeps an SLD 1.1 document as sent, recorded as 1.1.0; a zip PUT
    keeps the style's recorded format and version, so a replace sends the
    SLD again.
    """
    icons = local_icons(sld)
    if not icons:
        return None
    names, refused = {}, []
    for path in dict.fromkeys(icons.values()):
        suffix = path.suffix.lower()
        suffix = ".jpg" if suffix == ".jpeg" else suffix
        if suffix not in _ZIP_IMAGES:
            refused.append(str(path))
        stem = re.sub(r"[^A-Za-z0-9._-]", "_", f"{style_name}_{path.stem}")
        name, count = f"{stem}{suffix}", 1
        while name in names.values():
            count += 1
            name = f"{stem}_{count}{suffix}"
        names[path] = name
    if refused:
        from qgis.PyQt.QtCore import QCoreApplication

        raise RuntimeError(
            QCoreApplication.translate(
                "Sld",
                "GeoServer takes only SVG, PNG, JPEG, BMP and GIF icons with a "
                "style. Convert these to one of them: {}",
            ).format(", ".join(refused))
        )

    def packaged(match):
        href = match.group(3)
        if href not in icons:
            return match.group(0)
        _path, mark, query = href.partition("?")
        name = names[icons[href]]
        return f"{match.group(1)}{match.group(2)}{name}{mark}{query}{match.group(2)}"

    document = utf8_sld(_HREF.sub(packaged, sld))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("style.sld", document)
        for path, name in names.items():
            package.write(path, name)
    return buffer.getvalue(), document


def icons_for_qgis(sld, base_url, workspace_name=None):
    """The SLD of a style on the server, each icon's href made a URL there.

    QGIS keeps a relative href relative and draws a "?" for it, even beside
    the SLD it read (measured on 3.44). GeoServer serves a style's folder
    without a login at {base}/styles, or {base}/styles/{workspace}, and its
    SLD 1.0 rendition of a stored 1.1 style names the same files as
    file:{data directory}/…/styles/…, a path on the server. Any other path
    is on the server too, never a file of this machine: QGIS opened the file
    of that path here, and a push of the layer's style then uploaded it. It
    is looked for by its name beside the style. A URL is QGIS's to fetch.
    """
    styles = f"{base_url}/styles"
    folder = f"{styles}/{quote(workspace_name, safe='')}" if workspace_name else styles

    def fetchable(match):
        path, mark, query = match.group(3).partition("?")
        if path[:5].lower() == "file:" or _ROOTED.match(path):
            if path[:5].lower() == "file:":
                path = urlparse(path).path
            head, found, rest = path.replace("\\", "/").rpartition("/styles/")
            if found:
                owner = re.search(r"/workspaces/([^/]+)$", head)
                url = (
                    f"{styles}/{owner.group(1)}/{rest}" if owner else f"{styles}/{rest}"
                )
            else:
                url = f"{folder}/{rest.rpartition('/')[2]}"
        elif path and not _SCHEME.match(path):
            url = f"{folder}/{path}"
        else:
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}{url}{mark}{query}{match.group(2)}"

    return _HREF.sub(fetchable, sld or "")


def nothing_to_send(layer):
    """Why this layer has no data and no style of its own, or "".

    QGIS wrote a WMS, WMTS or XYZ layer as an empty RasterSymbolizer, and
    GeoServer then drew nothing (2.28.5). It crashed on a raster whose source
    is missing, which has no renderer (3.44).
    """
    from qgis.core import QgsRasterLayer
    from qgis.PyQt.QtCore import QCoreApplication

    if not isinstance(layer, QgsRasterLayer):
        return ""
    renderer = layer.renderer()
    if renderer is not None and renderer.type() != "singlebandcolordata":
        return ""
    return QCoreApplication.translate(
        "Sld",
        "'{}' is an image from a web service, or its source is missing. It has no "
        "data or style to send.",
    ).format(layer.name())


def styleable_project_layers(rasters=True):
    """The project's layers that can carry an SLD: its vector and raster ones.

    QGIS writes SLD for both, but reads it into a vector layer only: a raster
    answers "Layer type 1 not supported" (3.40 and 3.44), so an Apply asks
    for rasters=False. A mesh or point-cloud layer would just fail later with
    a worse message. The forms' layer pickers filter the same kinds.
    """
    from qgis.core import QgsMapLayer, QgsProject

    kinds = (QgsMapLayer.LayerType.VectorLayer,) + (
        (QgsMapLayer.LayerType.RasterLayer,) if rasters else ()
    )
    return [
        layer
        for layer in QgsProject.instance().mapLayers().values()
        if layer.type() in kinds and not nothing_to_send(layer)
    ]


def _answer(result):
    """(ok, message) of what saveSldStyle or loadSldStyle returned.

    Both return (str, bool) on 3.40 and 3.44; order and arity have moved
    between QGIS releases, so either way round is accepted.
    """
    ok, message = True, ""
    if isinstance(result, tuple):
        for item in result:
            if isinstance(item, bool):
                ok = item
            elif isinstance(item, str):
                message = item
    elif isinstance(result, bool):
        ok = result
    return ok, message


def _geoserver_hatch(match):
    """A hatched fill under the names GeoServer knows, for _QGIS_HATCH.

    GeoServer knows no "horline", and turns a mark inside its tile, so the
    lines no longer meet (2.28.5). A slanted line goes from corner to corner
    of its tile, which is as high as the lines are apart. It is one unit high
    itself: a larger one is painted three times over itself.
    """
    head, name, rest, size, rotation = match.groups()
    if size is None:  # a brush: a tile of 8 pixels, in a symbol in metres too
        width = '<se:SvgParameter name="stroke-width">1px</se:SvgParameter>'
        rest = rest.replace("</se:Stroke>", f"{width}</se:Stroke>")
        return f"{head}{_BRUSHES[name]}{rest}<se:Size>8px</se:Size>"
    if name != "horline":
        return match.group(0)  # a pattern of markers
    size, angle = float(size), float(rotation or 0) % 180
    if min(angle, 180 - angle) < 1:
        mark = "shape://horline"
    elif abs(angle - 90) < 1:
        mark = "shape://vertline"
    else:
        x = 0.5 / math.tan(math.radians(angle))
        mark = f"wkt://LINESTRING({-x:.4f} -0.5, {x:.4f} 0.5)"
        size /= abs(math.cos(math.radians(angle)))
    return f"{head}{mark}{rest}<se:Size>{size:.2f}</se:Size>"


def _qgis_hatch(match):
    """The way back: QGIS reads lines from a "horline" that is turned only, so
    horizontal ones are turned by 180 degrees."""
    head, prefix, shape, *ends, rest, size = match.groups()
    angles = {"horline": 180, "vertline": 90, "slash": 45, "backslash": 135}
    angle, size = angles.get(shape), float(size)
    if angle is None:
        x1, y1, x2, y2 = map(float, ends)
        angle = round(math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180, 1) or 180
    if angle not in (90, 180):
        size *= abs(math.cos(math.radians(angle)))
    return (
        f"{head}horline{rest}<{prefix}Size>{size:.2f}</{prefix}Size>"
        f'<{prefix}Rotation><ogc:Literal xmlns:ogc="http://www.opengis.net/ogc">'
        f"{angle:g}</ogc:Literal></{prefix}Rotation>"
    )


def _renamed(sld, names):
    """The SLD with its marks renamed as `names` says."""
    return _MARK_NAME.sub(lambda match: names.get(match.group(1), match.group(0)), sld)


def _faded(sld, opacity):
    """The SLD with the layer's opacity in each colour and icon, which QGIS
    leaves out. Not in the labels: QGIS draws them without it."""

    def colour(match):
        value = float(match[3] or 1) * opacity
        name = f"{match[2]}-opacity"
        return f'{match[1]}<se:SvgParameter name="{name}">{value:.3g}</se:SvgParameter>'

    def icon(match):
        value = float(match[2] or 1) * opacity
        return f"{match[1]}<se:Opacity>{value:.3g}</se:Opacity>"

    parts = _LABELS.split(sld)
    parts[::2] = [_ICON.sub(icon, _COLOUR.sub(colour, part)) for part in parts[::2]]
    return "".join(parts)


def _unfaded(sld):
    """The way back: the SLD, and the opacity for the layer. It is the highest one
    in the style, taken out of each colour: QGIS reads none for an icon."""
    text = _LABELS.sub("", sld)
    found = _COLOUR.findall(text) + _ICON.findall(text)
    opacity = max((float(own or 1) for *_rest, own in found), default=1)
    return (_faded(sld, 1 / opacity) if 0 < opacity < 1 else sld), opacity


def _symbol_layers(symbol):
    """(symbol, symbol layer) of every layer a symbol draws, those of the
    symbols inside a pattern or a marker line included."""
    for layer in symbol.symbolLayers() if symbol else ():
        yield symbol, layer
        yield from _symbol_layers(layer.subSymbol())


def lost_in_sld(layer):
    """What GeoServer draws otherwise than QGIS, as one warning, or "".

    Measured on QGIS 3.40 to 4.2: a size in map units goes out as pixels, or
    as metres when the whole symbol is in map units. A data-defined value goes
    out as the fixed one, but for a marker's rotation. A symbol's opacity goes
    out for a simple fill only. GUI thread only.
    """
    from qgis.core import (
        Qgis,
        QgsProject,
        QgsRenderContext,
        QgsSymbolLayer,
        QgsUnitTypes,
        QgsVectorLayer,
    )
    from qgis.PyQt.QtCore import QCoreApplication

    translate = QCoreApplication.translate
    if not isinstance(layer, QgsVectorLayer):
        return ""
    map_units = [Qgis.RenderUnit.MapUnits, Qgis.RenderUnit.MetersInMapUnits]
    metric = QgsProject.instance().crs().mapUnits() == Qgis.DistanceUnit.Meters
    written = map_units if metric else map_units[1:]
    encoded = [QgsUnitTypes.encodeUnit(unit) for unit in map_units]
    sizes = values = opacity = dense = False
    for symbol in layer.renderer().symbols(QgsRenderContext()):
        values |= symbol.dataDefinedProperties().hasActiveProperties()
        for owner, part in _symbol_layers(symbol):
            kind, properties = part.layerType(), part.dataDefinedProperties()
            active = {k for k in properties.propertyKeys() if properties.isActive(k)}
            if kind in ("SimpleMarker", "EllipseMarker"):
                active.discard(QgsSymbolLayer.Property.Angle)
            values |= bool(active)
            saved = part.properties()
            # usesMapUnits() counts the blank segments of every marker line (4.2).
            units = [saved[k] for k in saved if k.endswith("unit") and "blank" not in k]
            if symbol.outputUnit() not in written:
                sizes |= any(unit in encoded for unit in units)
            opacity |= owner.opacity() < 1 and kind != "SimpleFill"
            opacity |= layer.opacity() < 1 and kind == "SVGFill"
            dense |= saved.get("style", "").startswith("dense")
    if layer.labelsEnabled():
        labeling = layer.labeling()
        for provider in labeling.subProviders():
            settings = labeling.settings(provider)
            values |= settings.dataDefinedProperties().hasActiveProperties()
            sizes |= settings.format().sizeUnit() in map_units
    lost = [
        name
        for name, found in (
            (translate("Sld", "sizes in map units"), sizes),
            (translate("Sld", "data-defined values"), values),
            (translate("Sld", "symbol opacity"), opacity),
            (translate("Sld", "dense fill patterns"), dense),
        )
        if found
    ]
    if not lost:
        return ""
    return translate(
        "Sld", "GeoServer draws '{}' without a part of its QGIS style: {}."
    ).format(layer.name(), ", ".join(lost))


def layer_to_sld(layer):
    """One QGIS layer's symbology as an SLD string GeoServer draws. GUI thread
    only.

    Raises RuntimeError with QGIS's own reason when it cannot write it all:
    3.44 refuses the export ("Cannot export label expression … to SLD"),
    3.40 writes what it cannot as a "… not implemented yet" comment and
    reports a success, which drew nothing, or "Placeholder" for each label.
    4.2 writes a label expression as SLD functions under QGIS's own names.
    A marker shape GeoServer does not know is refused too: each GetMap of the
    layer failed with it (2.28.5 and 3.0.2). For what is left out, see
    lost_in_sld.
    """
    from qgis.PyQt.QtCore import QCoreApplication

    reason = nothing_to_send(layer)
    if reason:
        raise RuntimeError(reason)
    path = Path(tempfile.mkdtemp(prefix="gsm_sld_")) / "style.sld"
    try:
        ok, message = _answer(layer.saveSldStyle(str(path)))
        sld = path.read_text(encoding="utf-8") if path.exists() else ""
    finally:
        if path.exists():
            path.unlink()
        path.parent.rmdir()
    if not ok and message:
        raise RuntimeError(message)
    skipped = [text.strip() for text in _COMMENT.findall(sld)]
    skipped = [text for text in skipped if "not implemented yet" in text]
    if skipped:
        raise RuntimeError(
            QCoreApplication.translate(
                "Sld", "QGIS could not write all of it as SLD: {}."
            ).format("; ".join(dict.fromkeys(skipped)))
        )
    # A table, or a vector layer whose source is missing, has no UserStyle.
    if not ok or "UserStyle" not in sld:
        raise RuntimeError(
            QCoreApplication.translate(
                "Sld",
                "QGIS exported no SLD for '{}'. Its symbology probably has no SLD "
                "equivalent.",
            ).format(layer.name())
        )
    unknown = sorted(_UNKNOWN_MARKS.intersection(_MARK_NAME.findall(sld)))
    if unknown:
        raise RuntimeError(
            QCoreApplication.translate(
                "Sld",
                "GeoServer cannot draw these marker shapes: {}. Choose others in QGIS.",
            ).format(", ".join(unknown))
        )
    sld = _renamed(_QGIS_HATCH.sub(_geoserver_hatch, sld), _MARKS)
    if layer.opacity() < 1:
        sld = _faded(sld, layer.opacity())
    # GeoServer reads the href as a URI and refuses "ttf://DejaVu Sans" (a
    # 500); QGIS reads the encoded name back as it was.
    return _FONT_HREF.sub(
        lambda match: match.group(1) + match.group(2).replace(" ", "%20"), sld
    )


def apply_sld_to_layer(layer, sld):
    """Load an SLD string into a QGIS layer. Returns (ok, message).

    GUI thread only. QGIS's SLD *reader* covers less than its writer, so a
    server style can come back "not applied"; the message is QGIS's own and
    worth showing. A vector layer only: QGIS reads no SLD into a raster.
    QGIS reads a Size given as an ogc:Literal as 0 and draws nothing (the
    demo style burg, measured on 3.44), so such a Size goes as its number.
    It reads GeoServer's names of hatches and marks as circles, so they go
    under QGIS's own, and no number that ends in "px".
    """
    sld = _PIXELS.sub("", _LITERAL_SIZE.sub(r"<\1>\3</\1>", sld))
    sld = _renamed(_GEOSERVER_HATCH.sub(_qgis_hatch, sld), _MARKS_IN_QGIS)
    sld, opacity = _unfaded(sld)
    path = Path(tempfile.mkdtemp(prefix="gsm_sld_")) / "style.sld"
    try:
        # QGIS reads the file in the encoding its declaration names.
        path.write_bytes(utf8_sld(sld))
        ok, message = _answer(layer.loadSldStyle(str(path)))
    finally:
        if path.exists():
            path.unlink()
        path.parent.rmdir()
    if ok:
        if opacity < 1 or _SEE_THROUGH.search(_LABELS.sub("", sld)):
            layer.setOpacity(opacity)  # the style's: with both it fades twice
        layer.triggerRepaint()
    # QGIS names the temporary file, which is gone by now.
    return ok, message.replace(str(path), path.name)
