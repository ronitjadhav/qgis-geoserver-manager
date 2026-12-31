#! python3  # noqa E265

"""
The QGIS half of the SLD helpers: exporting a layer's symbology, loading one
back, and listing what a project can style.

Usage from the repo root folder:

.. code-block:: bash

    QT_QPA_PLATFORM=offscreen python -m unittest tests.qgis.test_sld
"""

import io
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFillSymbol,
    QgsFontMarkerSymbolLayer,
    QgsGeometry,
    QgsLinePatternFillSymbolLayer,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRasterLayer,
    QgsRendererCategory,
    QgsSimpleMarkerSymbolLayerBase,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbolLayer,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.testing import start_app, unittest

from geoserver_manager.toolbelt import sld as sld_tools
from geoserver_manager.toolbelt.sld import (
    apply_sld_to_layer,
    icon_package,
    layer_to_sld,
    sld_version,
    styleable_project_layers,
)

# QGIS 4.2 writes a label expression as SLD functions; older ones refuse it.
WRITES_LABEL_EXPRESSIONS = Qgis.versionInt() >= 40200

start_app()


class Exporting:
    """A layer whose export answers as QGIS does, with `written` in the file."""

    def __init__(self, answer, written=""):
        self.answer, self.written = answer, written

    def saveSldStyle(self, path):  # noqa: N802
        if self.written:
            Path(path).write_text(self.written, encoding="utf-8")
        return self.answer

    def name(self):
        return "towns"


def raster_layer(folder):
    """A two-by-two grid GDAL reads, as a QGIS raster layer."""
    grid = Path(folder) / "dem.asc"
    grid.write_text(
        "ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\n1 2\n3 4\n"
    )
    return QgsRasterLayer(str(grid), "dem")


def image_layer(name="basemap"):
    """An XYZ layer, which is an image from a web service. Nothing is fetched."""
    return QgsRasterLayer(
        "type=xyz&url=http://localhost:9/{z}/{x}/{y}.png", name, "wms"
    )


def drawn_by(symbol, opacity=1.0):
    """A layer of the symbol's kind, drawn with it."""
    kinds = {QgsMarkerSymbol: "Point", QgsLineSymbol: "LineString"}
    kind = kinds.get(type(symbol), "Polygon")
    layer = QgsVectorLayer(f"{kind}?crs=EPSG:2056&field=n:double", "sites", "memory")
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    layer.setOpacity(opacity)
    return layer


def hatched(angle):
    """A fill of lines at this angle, 10 pixels (of 0.28 mm) apart."""
    lines = QgsLinePatternFillSymbolLayer()
    lines.setLineAngle(angle)
    lines.setDistance(2.8)
    symbol = QgsFillSymbol()
    symbol.changeSymbolLayer(0, lines)
    return symbol


def point_layer(name, colour="#3388ff"):
    """A two-feature point layer with a single-symbol renderer."""
    layer = QgsVectorLayer("Point?crs=EPSG:4326&field=kind:string", name, "memory")
    provider = layer.dataProvider()
    for kind, x, y in (("city", 1, 1), ("village", 2, 2)):
        feature = QgsFeature(layer.fields())
        feature.setAttributes([kind])
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        provider.addFeature(feature)
    layer.updateExtents()
    layer.setRenderer(
        QgsSingleSymbolRenderer(
            QgsMarkerSymbol.createSimple({"color": colour, "size": "3"})
        )
    )
    return layer


class TestApplyInAnotherEncoding(unittest.TestCase):
    def test_the_text_reaches_qgis_under_a_utf8_declaration(self):
        """QGIS reads the file in the encoding its declaration names. The text
        of an ISO-8859-1 style was written as UTF-8 under that declaration,
        so "Café" arrived as "CafÃ©"."""
        import xml.etree.ElementTree as ElementTree

        read = []

        class Layer:
            def loadSldStyle(self, path):  # noqa: N802
                read.append(ElementTree.parse(path).getroot().findtext("Title"))
                return True, ""

            def triggerRepaint(self):  # noqa: N802
                pass

        sld = (
            '<?xml version="1.0" encoding="ISO-8859-1"?>'
            "<StyledLayerDescriptor><Title>Caf\xe9</Title></StyledLayerDescriptor>"
        )
        self.assertEqual(apply_sld_to_layer(Layer(), sld), (True, ""))
        self.assertEqual(read, ["Caf\xe9"])


class TestLayerToSld(unittest.TestCase):
    def test_a_qgis_export_is_sld_1_1(self):
        """The fact the upload's content type hangs on."""
        sld = layer_to_sld(point_layer("towns"))
        self.assertEqual(sld_version(sld), "1.1.0")
        self.assertIn("StyledLayerDescriptor", sld)

    def test_a_layer_that_exports_nothing_is_refused_in_the_users_language(self):
        from qgis.PyQt.QtCore import QCoreApplication

        from tests.qgis.test_i18n import Spy

        class Mute:  # a renderer QGIS cannot write as SLD
            def saveSldStyle(self, path):  # noqa: N802
                return None

            def name(self):
                return "towns"

        spy = Spy(["Sld"])
        QCoreApplication.installTranslator(spy)
        self.addCleanup(QCoreApplication.removeTranslator, spy)
        with self.assertRaises(RuntimeError) as raised:
            layer_to_sld(Mute())
        self.assertTrue(str(raised.exception).startswith("[Sld] "), raised.exception)
        self.assertIn("'towns'", str(raised.exception))

    def test_the_symbology_is_actually_in_there(self):
        layer = point_layer("towns", colour="#ff0000")
        sld = layer_to_sld(layer)
        self.assertIn("ff0000", sld.lower())

    def test_categories_survive_the_export(self):
        layer = point_layer("towns")
        layer.setRenderer(
            QgsCategorizedSymbolRenderer(
                "kind",
                [
                    QgsRendererCategory(
                        "city",
                        QgsMarkerSymbol.createSimple({"color": "red"}),
                        "City",
                    ),
                    QgsRendererCategory(
                        "village",
                        QgsMarkerSymbol.createSimple({"color": "blue"}),
                        "Village",
                    ),
                ],
            )
        )
        sld = layer_to_sld(layer)
        self.assertIn("City", sld)
        self.assertIn("Village", sld)
        self.assertIn("kind", sld)  # the filter references the attribute


class TestWhatQgisCannotExport(unittest.TestCase):
    """QGIS 3.44 refuses the export with its reason; 3.40 writes what it
    cannot as a comment and reports a success (qgsrenderer.h:360-364,
    qgssymbollayer.h:427-428, qgsvectorlayerlabeling.cpp:291-294)."""

    def test_qgis_own_reason_is_the_error(self):
        # The fixed text blamed the symbology of a layer whose labels failed.
        reason = "Cannot export label expression upper(str1) || ' #' to SLD"
        with self.assertRaises(RuntimeError) as raised:
            layer_to_sld(Exporting((reason, False)))
        self.assertEqual(str(raised.exception), reason)

    def test_a_partial_export_is_refused_naming_what_was_left_out(self):
        written = (
            '<StyledLayerDescriptor version="1.1.0"><se:FeatureTypeStyle>'
            "<!--FeatureRenderer heatmapRenderer not implemented yet-->"
            "</se:FeatureTypeStyle><se:Label><!--SE Export for "
            'upper("str1") not implemented yet-->Placeholder</se:Label>'
            "<!--Parametric SVG--></StyledLayerDescriptor>"
        )
        with self.assertRaises(RuntimeError) as raised:
            layer_to_sld(Exporting(("Created default style file", True), written))
        said = str(raised.exception)
        self.assertIn("FeatureRenderer heatmapRenderer not implemented yet", said)
        self.assertIn('SE Export for upper("str1") not implemented yet', said)
        self.assertNotIn("Parametric SVG", said)

    @staticmethod
    def labelled(expression):
        layer = point_layer("towns")
        settings = QgsPalLayerSettings()
        settings.fieldName = expression
        settings.isExpression = True
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
        return layer

    @unittest.skipIf(WRITES_LABEL_EXPRESSIONS, "QGIS 4.2 writes it as SLD functions")
    def test_an_expression_label_is_refused_with_its_expression(self):
        # Refused by QGIS 3.44 and 4.0, written as a comment by 3.40.
        with self.assertRaises(RuntimeError) as raised:
            layer_to_sld(self.labelled("upper(\"kind\") || ' #'"))
        self.assertIn("upper", str(raised.exception))

    @unittest.skipUnless(WRITES_LABEL_EXPRESSIONS, "QGIS before 4.2 refuses it")
    def test_an_expression_label_is_written_as_sld_functions(self):
        sld = layer_to_sld(self.labelled("upper(\"kind\") || ' #'"))
        self.assertIn('<ogc:Function name="Concatenate">', sld)
        self.assertIn("<ogc:PropertyName>kind</ogc:PropertyName>", sld)

    @unittest.skipUnless(WRITES_LABEL_EXPRESSIONS, "QGIS before 4.2 refuses it")
    def test_a_label_with_no_sld_form_is_still_refused(self):
        with self.assertRaises(RuntimeError) as raised:
            layer_to_sld(self.labelled("round($area, 1)"))
        self.assertIn("$area", str(raised.exception))


class TestIconsAndFontsInTheExport(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="gsm_test_"))
        self.addCleanup(shutil.rmtree, self.folder)

    def test_a_font_with_a_space_in_its_name_is_encoded_and_reads_back(self):
        """GeoServer refused ttf://DejaVu Sans with a URISyntaxException (a
        500); ttf://DejaVu%20Sans draws the same letter (2.28.5)."""
        layer = point_layer("towns")
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, QgsFontMarkerSymbolLayer("DejaVu Sans", "A"))
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        sld = layer_to_sld(layer)
        self.assertIn("ttf://DejaVu%20Sans", sld)
        self.assertNotIn("ttf://DejaVu Sans", sld)
        target = point_layer("target")
        self.assertTrue(apply_sld_to_layer(target, sld)[0])
        font = target.renderer().symbol().symbolLayer(0)
        self.assertEqual(font.fontFamily(), "DejaVu Sans")

    def test_an_svg_marker_travels_with_its_style(self):
        """QGIS writes the SVG's path on this machine, which GeoServer cannot
        read: the zip carries the file, the href names it."""
        svg = self.folder / "my icons" / "anchor.svg"
        svg.parent.mkdir()
        svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
        layer = point_layer("towns")
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, QgsSvgMarkerSymbolLayer(str(svg)))
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        sld = layer_to_sld(layer)
        self.assertIn(str(svg), sld)
        package = zipfile.ZipFile(io.BytesIO(icon_package(sld, "towns")[0]))
        self.assertIn("towns_anchor.svg", package.namelist())
        inside = package.read("style.sld").decode("utf-8")
        self.assertNotIn(str(svg), inside)
        self.assertIn('xlink:href="towns_anchor.svg', inside)


class TestHatches(unittest.TestCase):
    """GeoServer drew nothing for the names QGIS gives a hatch: "horline" with
    a rotation, "slash", "backslash" (2.28.5 and 3.0.2)."""

    def test_lines_go_out_as_geoserver_draws_them(self):
        for angle, name, size in (
            (0, "shape://horline", 10),
            (90, "shape://vertline", 10),
            (45, "wkt://LINESTRING(-0.5000 -0.5, 0.5000 0.5)", 14.14),
            (-45, "wkt://LINESTRING(0.5000 -0.5, -0.5000 0.5)", 14.14),
            (30, "wkt://LINESTRING(-0.8660 -0.5, 0.8660 0.5)", 11.55),
            # No tile thousands of pixels wide for a line that is almost level.
            (179.99, "shape://horline", 10),
        ):
            with self.subTest(angle=angle):
                sld = layer_to_sld(drawn_by(hatched(angle)))
                self.assertIn(f"<se:WellKnownName>{name}</se:WellKnownName>", sld)
                self.assertIn(f"<se:Size>{size:.2f}</se:Size>", sld)
                self.assertNotIn("Rotation", sld)

    def test_a_brush_goes_out_with_the_size_of_its_tile(self):
        """In pixels: in a symbol in map units, a bare 8 is 8 metres."""
        for style, name in (
            ("horizontal", "horline"),
            ("vertical", "vertline"),
            ("b_diagonal", "slash"),
            ("f_diagonal", "backslash"),
            ("cross", "plus"),
            ("diagonal_x", "times"),
        ):
            with self.subTest(style):
                symbol = QgsFillSymbol.createSimple({"style": style})
                sld = layer_to_sld(drawn_by(symbol))
                self.assertIn(f">shape://{name}</se:WellKnownName>", sld)
                self.assertIn('name="stroke-width">1px</se:SvgParameter>', sld)
                self.assertIn("<se:Size>8px</se:Size>", sld)

    def test_qgis_reads_its_lines_back(self):
        """It read level lines, and every name GeoServer knows, as circles."""
        for angle in (0, 30, 45, 90, 135, 170):
            with self.subTest(angle=angle):
                self.check(layer_to_sld(drawn_by(hatched(angle))), angle, 10)
        brush = drawn_by(QgsFillSymbol.createSimple({"style": "horizontal"}))
        self.check(layer_to_sld(brush), 0, 8)

    def test_qgis_reads_the_lines_of_a_style_made_for_geoserver(self):
        for name, size, angle, distance in (
            ("shape://horline", "10", 0, 10),
            ("shape://vertline", "10px", 90, 10),
            ("shape://slash", "<Literal>10</Literal>", 45, 7.07),
            ("shape://backslash", "<Literal>10px</Literal>", 135, 7.07),
            # The direction is from one end to the other, wherever they are.
            ("wkt://LINESTRING(0 1, 1 0)", "10", 135, 7.07),
            ("wkt://LINESTRING(1 -0.5, 1 0.5)", "10", 90, 10),
            ("wkt://LINESTRING(0 0.5, 1 0.5)", "10", 0, 10),
            ("wkt://LINESTRING ( 0 1, 1 0 )", "10", 135, 7.07),
        ):
            for prefix in ("", "sld:"):
                with self.subTest(name, prefix=prefix):
                    text = (
                        '<StyledLayerDescriptor version="1.0.0"'
                        ' xmlns="http://www.opengis.net/sld">'
                        "<NamedLayer><Name>a</Name><UserStyle><FeatureTypeStyle>"
                        "<Rule><PolygonSymbolizer><Fill><GraphicFill><Graphic><Mark>"
                        f"<WellKnownName>{name}</WellKnownName><Stroke>"
                        '<CssParameter name="stroke">#ff0000</CssParameter></Stroke>'
                        f"</Mark><Size>{size}</Size></Graphic></GraphicFill></Fill>"
                        "</PolygonSymbolizer></Rule></FeatureTypeStyle></UserStyle>"
                        "</NamedLayer></StyledLayerDescriptor>"
                    )
                    text = re.sub(r"<(/?)(?=\w)", rf"<\1{prefix}", text)
                    if prefix:
                        text = text.replace("xmlns=", "xmlns:sld=")
                    self.check(text, angle, distance)

    def check(self, sld, angle, distance):
        """The SLD, applied, draws lines at this angle and distance."""
        layer = drawn_by(QgsFillSymbol.createSimple({}))
        ok, message = apply_sld_to_layer(layer, sld)
        self.assertTrue(ok, message)
        lines = layer.renderer().symbol().symbolLayer(0)
        self.assertEqual(lines.layerType(), "LinePatternFill")
        self.assertAlmostEqual(lines.lineAngle() % 180, angle, delta=0.1)
        self.assertAlmostEqual(lines.distance(), distance, delta=0.05)


class TestMarkerShapes(unittest.TestCase):
    # What GeoServer 2.28.5 and 3.0.2 draw as QGIS does.
    DRAWN = {
        *("arrowhead circle cross2 diamond equilateral_triangle").split(),
        *("filled_arrowhead hexagon line pentagon square star triangle").split(),
        *("qgis://arrow qgis://cross qgis://crossfill qgis://halfsquare").split(),
        *("qgis://diagonalhalfsquare qgis://quartersquare qgis://semicircle").split(),
        *("qgis://lefthalftriangle qgis://righthalftriangle").split(),
        *("qgis://quartercircle qgis://thirdcircle").split(),
    }

    def test_a_shape_is_sent_as_geoserver_draws_it_or_refused(self):
        """GeoServer drew "arrow" and "cross" as other shapes, and refused each
        map of a layer with "semi_circle" or "heart"."""
        sent, refused = set(), set()
        for shape in Qgis.MarkerShape:
            name = QgsSimpleMarkerSymbolLayerBase.encodeShape(shape)
            layer = drawn_by(QgsMarkerSymbol.createSimple({"name": name}))
            with self.subTest(name):
                try:
                    sld = layer_to_sld(layer)
                except RuntimeError as refusal:
                    self.assertIn(f": {name}.", str(refusal))
                    refused.add(name)
                    continue
                sent.update(re.findall(r"WellKnownName>([^<]+)</", sld))
                # Applied to a layer, it is the same shape again.
                target = point_layer("target")
                self.assertTrue(apply_sld_to_layer(target, sld)[0])
                read = target.renderer().symbol().symbolLayer(0).shape()
                self.assertEqual(QgsSimpleMarkerSymbolLayerBase.encodeShape(read), name)
        self.assertEqual(sent, self.DRAWN)
        self.assertEqual(len(refused), 14, refused)


class TestLayerOpacity(unittest.TestCase):
    """QGIS leaves the layer's opacity out of the SLD."""

    def test_it_goes_out_in_each_colour(self):
        symbol = QgsFillSymbol.createSimple({"color": "255,0,0,128"})
        sld = layer_to_sld(drawn_by(symbol, opacity=0.4))
        self.assertIn('name="fill-opacity">0.2</se:SvgParameter>', sld)
        self.assertIn('name="stroke-opacity">0.4</se:SvgParameter>', sld)
        self.assertNotIn("-opacity", layer_to_sld(drawn_by(hatched(0))))
        lines = layer_to_sld(drawn_by(hatched(0), opacity=0.4))
        self.assertIn('name="stroke-opacity">0.4</se:SvgParameter>', lines)

    def test_it_goes_out_on_an_icon(self):
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, QgsSvgMarkerSymbolLayer("gpsicons/plane.svg"))
        sld = layer_to_sld(drawn_by(symbol, opacity=0.4))
        self.assertRegex(sld, r"</se:Mark>\s*<se:Opacity>0.4</se:Opacity><se:Size>")

    def test_the_labels_keep_theirs_as_in_qgis(self):
        layer = point_layer("towns")
        settings = QgsPalLayerSettings()
        settings.fieldName = "kind"
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
        labels = re.compile(r"<se:TextSymbolizer.*</se:TextSymbolizer>", re.DOTALL)
        plain = labels.search(layer_to_sld(layer)).group(0)
        layer.setOpacity(0.4)
        sld = layer_to_sld(layer)
        self.assertEqual(labels.search(sld).group(0), plain)
        self.assertIn('name="fill-opacity">0.4</se:SvgParameter>', sld)

    def test_a_style_applied_back_gives_the_layer_its_opacity_again(self):
        """Not in the colours too: QGIS would fade it twice. And QGIS reads no
        opacity of an icon, which was opaque then."""
        see_through = QgsMarkerSymbol.createSimple({"color": "255,0,0,128"})
        icon = QgsMarkerSymbol()
        icon.changeSymbolLayer(0, QgsSvgMarkerSymbolLayer("gpsicons/plane.svg"))
        see_through.appendSymbolLayer(icon.symbolLayer(0).clone())
        for symbol in (see_through, icon):
            layer = drawn_by(symbol.clone(), opacity=0.4)
            sld = layer_to_sld(layer)
            # QGIS writes an image without the mark that stands in for an SVG.
            alone = re.sub("<se:Mark>.*?</se:Mark>", "", sld, flags=re.DOTALL)
            for text in (sld, alone):
                layer.setOpacity(1)  # as in another project
                self.assertTrue(apply_sld_to_layer(layer, text)[0])
                self.assertEqual(layer.opacity(), 0.4)
                self.assertEqual(layer.renderer().symbol().opacity(), 1)
        layer = drawn_by(see_through.clone(), opacity=0.4)
        apply_sld_to_layer(layer, layer_to_sld(layer))
        colour = layer.renderer().symbol().symbolLayer(0).color()
        self.assertAlmostEqual(colour.alphaF(), 0.5, delta=0.01)

    def test_a_style_with_an_opacity_of_its_own_is_not_faded_twice(self):
        symbol = QgsFillSymbol.createSimple({"color": "255,0,0,128"})
        sld = layer_to_sld(drawn_by(symbol))
        # GeoServer writes a number as an ogc:Literal, too.
        literal = re.sub(
            r'(-opacity">)([\d.]+)', r"\1<ogc:Literal>\2</ogc:Literal>", sld
        )
        self.assertIn("Literal", literal)
        layer = drawn_by(QgsFillSymbol.createSimple({}))
        for text in (sld, literal):
            layer.setOpacity(0.4)
            self.assertTrue(apply_sld_to_layer(layer, text)[0])
            self.assertEqual(layer.opacity(), 1)
            colour = layer.renderer().symbol().symbolLayer(0).fillColor()
            self.assertAlmostEqual(colour.alphaF(), 0.5, delta=0.01)
        # A style without one leaves the layer's as it is.
        plain = layer_to_sld(drawn_by(QgsFillSymbol.createSimple({})))
        layer.setOpacity(0.7)
        self.assertTrue(apply_sld_to_layer(layer, plain)[0])
        self.assertEqual(layer.opacity(), 0.7)


class TestWhatAnSldLeavesOut(unittest.TestCase):
    """Sizes in map units, data-defined values, a symbol's opacity and a dense
    brush went out as something else, or not at all, without a word."""

    def setUp(self):
        project = QgsProject.instance()
        self.addCleanup(project.setCrs, project.crs())
        project.setCrs(QgsCoordinateReferenceSystem("EPSG:2056"))

    def lost(self, layer):
        return sld_tools.lost_in_sld(layer)

    def test_a_style_an_sld_carries_is_no_warning(self):
        self.assertEqual(self.lost(point_layer("towns")), "")
        self.assertEqual(self.lost(drawn_by(hatched(45), opacity=0.4)), "")
        see_through = QgsFillSymbol.createSimple({})
        see_through.setOpacity(0.5)
        self.assertEqual(self.lost(drawn_by(see_through)), "")
        # QGIS 4.2 keeps the blank segments of each marker line in map units.
        line = QgsLineSymbol()
        line.changeSymbolLayer(0, QgsMarkerLineSymbolLayer())
        layer = drawn_by(line)
        self.assertEqual(self.lost(layer), "")
        markers = layer.renderer().symbol().symbolLayer(0)
        markers.setIntervalUnit(Qgis.RenderUnit.MapUnits)
        self.assertIn("sizes in map units", self.lost(layer))

    def test_sizes_in_map_units(self):
        symbol = QgsMarkerSymbol.createSimple({"size": "30"})
        symbol.setSizeUnit(Qgis.RenderUnit.MapUnits)
        said = self.lost(drawn_by(symbol))
        self.assertIn("'sites'", said)
        self.assertIn("sizes in map units", said)
        # With all of the symbol in them, QGIS writes the unit, as metres.
        symbol = QgsMarkerSymbol.createSimple({"size": "30"})
        symbol.setOutputUnit(Qgis.RenderUnit.MapUnits)
        layer = drawn_by(symbol)
        self.assertIn(
            'uom="http://www.opengeospatial.org/se/units/metre"', layer_to_sld(layer)
        )
        self.assertEqual(self.lost(layer), "")
        QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        self.assertIn("sizes in map units", self.lost(layer))

    def test_the_symbol_inside_a_pattern_counts(self):
        symbol = hatched(45)
        line = symbol.symbolLayer(0).subSymbol()
        line.setWidthUnit(Qgis.RenderUnit.MapUnits)
        self.assertIn("sizes in map units", self.lost(drawn_by(symbol)))

    def test_data_defined_values(self):
        symbol = QgsMarkerSymbol.createSimple({})
        part = symbol.symbolLayer(0)
        turned = QgsProperty.fromExpression('"n" * 10')
        part.setDataDefinedProperty(QgsSymbolLayer.Property.Angle, turned)
        # A marker's rotation is the one QGIS writes.
        self.assertEqual(self.lost(drawn_by(symbol.clone())), "")
        part.setDataDefinedProperty(QgsSymbolLayer.Property.Size, turned)
        self.assertIn("data-defined values", self.lost(drawn_by(symbol)))

    def test_labels_count_too(self):
        layer = point_layer("towns")
        settings = QgsPalLayerSettings()
        settings.fieldName = "kind"
        text = QgsTextFormat()
        text.setSizeUnit(Qgis.RenderUnit.MapUnits)
        settings.setFormat(text)
        settings.dataDefinedProperties().setProperty(
            QgsPalLayerSettings.Property.Color, QgsProperty.fromValue("#ff0000")
        )
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        self.assertEqual(self.lost(layer), "")  # not shown, so not sent
        layer.setLabelsEnabled(True)
        said = self.lost(layer)
        self.assertIn("sizes in map units, data-defined values", said)

    def test_opacity_and_dense_patterns(self):
        symbol = QgsMarkerSymbol.createSimple({})
        symbol.setOpacity(0.5)
        self.assertIn("symbol opacity", self.lost(drawn_by(symbol)))
        dense = QgsFillSymbol.createSimple({"style": "dense4"})
        self.assertIn("dense fill patterns", self.lost(drawn_by(dense)))

    def test_a_raster_is_none_of_its_business(self):
        folder = tempfile.mkdtemp(prefix="gsm_test_")
        self.addCleanup(shutil.rmtree, folder)
        self.assertEqual(self.lost(raster_layer(folder)), "")


class TestNothingToSend(unittest.TestCase):
    def test_an_image_is_refused(self):
        """QGIS wrote an empty RasterSymbolizer for it, and the layer on the
        server drew nothing from then on, under a success message."""
        with self.assertRaises(RuntimeError) as raised:
            layer_to_sld(image_layer("orthophoto"))
        self.assertIn("'orthophoto' is an image", str(raised.exception))

    def test_a_document_without_a_style_is_refused(self):
        """A table, or a vector layer whose source is missing."""
        table = QgsVectorLayer("NoGeometry?field=k:int", "owners", "memory")
        missing = QgsVectorLayer("/none/roads.gpkg", "roads", "ogr")
        for layer in (table, missing):
            with self.subTest(layer.name()), self.assertRaises(RuntimeError) as raised:
                layer_to_sld(layer)
            self.assertIn(f"no SLD for '{layer.name()}'", str(raised.exception))


class TestApplySldToLayer(unittest.TestCase):
    def test_a_style_exported_from_one_layer_lands_on_another(self):
        source = point_layer("source", colour="#ff0000")
        target = point_layer("target", colour="#0000ff")
        ok, message = apply_sld_to_layer(target, layer_to_sld(source))
        self.assertTrue(ok, message)
        colour = target.renderer().symbol().color().name()
        self.assertEqual(colour, "#ff0000")

    def test_a_size_given_as_a_literal_is_the_size_drawn(self):
        """QGIS read the demo style burg's <Size><ogc:Literal>20</ogc:Literal>
        </Size> as 0: Apply said "now uses the style" and drew nothing."""
        folder = Path(tempfile.mkdtemp(prefix="gsm_test_"))
        self.addCleanup(shutil.rmtree, folder)
        svg = folder / "burg02.svg"
        svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
        # burg as GeoServer serves it, then the same Size in an SE document.
        burg = (
            '<StyledLayerDescriptor version="1.0.0" xmlns="http://www.opengis.net/sld"'
            ' xmlns:ogc="http://www.opengis.net/ogc"'
            ' xmlns:xlink="http://www.w3.org/1999/xlink"><NamedLayer>'
            "<Name>redflag</Name><UserStyle><Name>burg</Name><FeatureTypeStyle>"
            "<Rule><PointSymbolizer><Graphic><ExternalGraphic>"
            f'<OnlineResource xlink:type="simple" xlink:href="{svg}" />'
            "<Format>image/svg+xml</Format></ExternalGraphic>"
            "<Size>\n  <ogc:Literal>20</ogc:Literal>\n</Size></Graphic>"
            "</PointSymbolizer></Rule></FeatureTypeStyle></UserStyle></NamedLayer>"
            "</StyledLayerDescriptor>"
        )
        se = (
            '<StyledLayerDescriptor version="1.1.0" xmlns="http://www.opengis.net/sld"'
            ' xmlns:se="http://www.opengis.net/se"'
            ' xmlns:ogc="http://www.opengis.net/ogc"'
            ' xmlns:xlink="http://www.w3.org/1999/xlink"><NamedLayer>'
            "<se:Name>f</se:Name><UserStyle><se:Name>f</se:Name>"
            "<se:FeatureTypeStyle><se:Rule><se:PointSymbolizer><se:Graphic>"
            f'<se:ExternalGraphic><se:OnlineResource xlink:href="{svg}"/>'
            "<se:Format>image/svg+xml</se:Format></se:ExternalGraphic>"
            "<se:Size><ogc:Literal>20</ogc:Literal></se:Size></se:Graphic>"
            "</se:PointSymbolizer></se:Rule></se:FeatureTypeStyle></UserStyle>"
            "</NamedLayer></StyledLayerDescriptor>"
        )
        for sld in (burg, se):
            with self.subTest(sld_version(sld)):
                layer = point_layer("towns")
                ok, message = apply_sld_to_layer(layer, sld)
                self.assertTrue(ok, message)
                self.assertEqual(layer.renderer().symbol().symbolLayer(0).size(), 20)

    def test_nonsense_is_reported_not_raised(self):
        layer = point_layer("towns")
        ok, message = apply_sld_to_layer(layer, "<not-a-style/>")
        self.assertFalse(ok)
        self.assertTrue(message)  # QGIS explains itself
        # It named the temporary file, deleted by the time it is read.
        self.assertNotIn(tempfile.gettempdir(), message)

    def test_neither_export_nor_apply_leaves_a_temporary_file(self):
        import glob

        # What these calls leave, not what the directory holds: another
        # process may have its own export folder there.
        before = set(glob.glob(f"{tempfile.gettempdir()}/gsm_sld_*"))
        apply_sld_to_layer(point_layer("towns"), layer_to_sld(point_layer("other")))
        after = set(glob.glob(f"{tempfile.gettempdir()}/gsm_sld_*"))
        self.assertEqual(after - before, set())


class TestStyleableProjectLayers(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()

    def tearDown(self):
        QgsProject.instance().removeAllMapLayers()

    def test_lists_the_vector_and_raster_layers(self):
        layer = point_layer("towns")
        QgsProject.instance().addMapLayer(layer)
        self.assertEqual(styleable_project_layers(), [layer])

    def test_an_empty_project_is_an_empty_list(self):
        self.assertEqual(styleable_project_layers(), [])

    def test_an_apply_is_offered_no_raster(self):
        """QGIS reads no SLD into a raster ("Layer type 1 not supported"),
        and writes one from it, which a push uploads."""
        folder = tempfile.mkdtemp(prefix="gsm_test_")
        self.addCleanup(shutil.rmtree, folder)
        vector, raster = point_layer("towns"), raster_layer(folder)
        self.assertTrue(raster.isValid())
        QgsProject.instance().addMapLayers([vector, raster])
        self.assertEqual(set(styleable_project_layers()), {vector, raster})
        self.assertEqual(styleable_project_layers(rasters=False), [vector])
        self.assertFalse(apply_sld_to_layer(raster, layer_to_sld(vector))[0])

    def test_a_raster_without_data_is_left_out(self):
        """An image from a web service, and a raster whose source is missing:
        QGIS crashed on writing the style of that one."""
        vector = point_layer("towns")
        missing = QgsRasterLayer("/none/dem.tif", "dem", "gdal")
        QgsProject.instance().addMapLayers([vector, image_layer(), missing])
        self.assertEqual(styleable_project_layers(), [vector])


# ############################################################################
# ##### GeoPackage export ########
# ################################


if __name__ == "__main__":
    unittest.main()
