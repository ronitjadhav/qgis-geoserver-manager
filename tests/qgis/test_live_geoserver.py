#! python3  # noqa E265

"""
Every tab against a real GeoServer: what the fakes of the other tests cannot show.

Runs only when GSM_LIVE_URL names a GeoServer with its demo data, and with a
PostGIS that GeoServer reaches as host "postgis" (database, user and password
"geoserver"). The docker sandbox is one; the weekly workflow starts another for
the latest 2.x and 3.x releases. Against the sandbox:

    GSM_LIVE_URL=http://localhost:8080/geoserver QT_QPA_PLATFORM=offscreen \
        python3 -m pytest tests/qgis/test_live_geoserver.py

The steps run in order and build on each other, all inside the workspace
`gsm_live`, which the last step deletes. A step goes through the handler a
click reaches, with its real form filled and saved, and reads the result back
from the server. Server-wide settings it changes are restored.
"""

import os
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import requests
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsSimpleMarkerSymbolLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QCoreApplication, QSize, Qt
from qgis.PyQt.QtGui import QImage
from qgis.PyQt.QtWidgets import QCheckBox, QDialog, QSpinBox
from qgis.testing import start_app, unittest

from geoserver_manager.gui import (
    dlg_resource_form,
    tab_coveragestores,
    tab_datastores,
    tab_gwc,
    tab_layergroups,
    tab_layers,
    tab_layers_publish,
    tab_server,
    tab_styles,
    tab_workspaces,
)
from geoserver_manager.toolbelt.dependencies import ensure_dependencies
from tests.qgis.sync_dialog import FakePrefs, SyncDialog
from tests.qgis.test_sld import drawn_by, hatched
from tests.qgis.test_tab_coveragestores import write_placed_raster

start_app()

URL = os.environ.get("GSM_LIVE_URL", "").rstrip("/")
# Where GeoServer finds the demo data's sf shapefiles and DEM: a catalog in
# a database (GeoServer Cloud's pgconfig) has them elsewhere.
SHAPES = os.environ.get("GSM_LIVE_SHAPES", "file:data/sf")
DEM = os.environ.get("GSM_LIVE_DEM", "file:data/sf/sfdem.tif")
# With such a catalog an upload stays with GeoServer Cloud's REST service: WMS
# and WFS cannot open it.
needs_shared_files = unittest.skipIf(DEM.startswith("file:///"), "no shared files")
AUTH = ("admin", "geoserver")
WS = "gsm_live"
LAYER = f"{WS}:archsites"
VIEW = f"{WS}:live_view"
GRIDSET = "gsm_live_26713"
RUN = int(time.time())
VIEW_SQL = (
    "SELECT g AS id, 'p' || g AS label,"
    " TIMESTAMP '2026-01-01' + g * INTERVAL '1 day' AS t, g * 100.0 AS z,"
    " ST_SetSRID(ST_MakePoint(7 + g * 0.1, 46 + g * 0.1), 4326) AS geom"
    " FROM generate_series(1, %n%) AS g"
)
SLD = """<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor version="1.0.0" xmlns="http://www.opengis.net/sld"
    xmlns:ogc="http://www.opengis.net/ogc">
  <NamedLayer>
    <Name>live_point</Name>
    <UserStyle>
      <FeatureTypeStyle>
        <Rule>
          <PointSymbolizer>
            <Graphic>
              <Mark>
                <WellKnownName>circle</WellKnownName>
                <Fill><CssParameter name="fill">{colour}</CssParameter></Fill>
              </Mark>
              <Size>6</Size>
            </Graphic>
          </PointSymbolizer>
        </Rule>
      </FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>
"""
TAB_MODULES = (
    tab_coveragestores,
    tab_datastores,
    tab_gwc,
    tab_layergroups,
    tab_layers,
    tab_layers_publish,
    tab_server,
    tab_styles,
    tab_workspaces,
)


def fill(form, values):
    """Type values into a form, in the order given (a type combo first)."""
    for key, value in values.items():
        widget = form.get_widget(key)
        if widget is None:
            raise KeyError(f"the form has no field '{key}'")
        if isinstance(widget, QCheckBox):
            widget.setChecked(value)
        elif isinstance(widget, QSpinBox):
            widget.setValue(value)
        else:
            form.set_values({key: value})


def box_layer(west, field="kind"):
    """A memory layer with one box in the western half of the world."""
    layer = QgsVectorLayer(
        f"Polygon?crs=EPSG:4326&field={field}:string", "Live boxes", "memory"
    )
    box = QgsFeature(layer.fields())
    box.setGeometry(QgsGeometry.fromRect(QgsRectangle(west, -80, west + 45, 80)))
    box.setAttributes(["a value"])  # GeoServer leaves an empty one out of the GML
    layer.dataProvider().addFeature(box)
    return layer


def relief_layer(west, folder):
    """A GeoTIFF of the world, 45 degrees a pixel, bright from `west` on."""
    from osgeo import gdal, osr

    gdal.UseExceptions()
    path = os.path.join(folder, f"relief{west}.tif")
    dataset = gdal.GetDriverByName("GTiff").Create(path, 8, 4, 1, gdal.GDT_Byte)
    dataset.SetGeoTransform((-180, 45, 0, 90, 0, -45))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    dataset.GetRasterBand(1).Fill(40)
    dataset.GetRasterBand(1).WriteRaster((west + 180) // 45, 0, 1, 4, b"\xfa" * 4)
    dataset = None  # writes the file
    return QgsRasterLayer(path, "Live relief")


class Forms:
    """What the forms showed when they opened, and why a Save was refused."""

    def __init__(self):
        self.shown = []
        self.refused = []


@contextmanager
def answering(*answers, refused=None):
    """Fill the forms a handler opens, one answer each, and press Save.

    An answer is a dict of values, a function of the form that returns one, or
    None to close the form without saving (a viewer). `refused` is the text
    the form must refuse its Save with, or open again with once GeoServer
    refused it; any refusal is a failure otherwise.
    """
    queue = list(answers)
    forms = Forms()

    class Answering(dlg_resource_form.ResourceFormDialog):
        def exec(inner):
            forms.shown.append(inner.get_values())
            if not inner._validation_label.isHidden():  # back after its save
                forms.refused.append(inner._validation_label.text())
            if not queue:
                raise AssertionError(
                    f"an unexpected form: {inner.windowTitle()} {forms.refused}"
                )
            answer = queue.pop(0)
            if answer is None:
                return QDialog.DialogCode.Rejected
            fill(inner, answer(inner) if callable(answer) else answer)
            inner._on_accept()
            if not inner.result():
                forms.refused.append(inner._validation_label.text())
            return inner.result()

    with ExitStack() as stack:
        for module in TAB_MODULES:
            stack.enter_context(patch.object(module, "ResourceFormDialog", Answering))
        yield forms
    if queue:
        raise AssertionError(f"{len(queue)} form(s) never opened")
    if refused is not None:
        if not any(refused in text for text in forms.refused):
            raise AssertionError(f"no refusal said {refused!r}: {forms.refused}")
    elif forms.refused:
        raise AssertionError(f"a form refused its Save: {forms.refused}")


@unittest.skipUnless(URL, "GSM_LIVE_URL names no GeoServer")
class TestLiveGeoServer(unittest.TestCase):
    """The steps share one dialog and one server, in the order of their numbers."""

    @classmethod
    def setUpClass(cls):
        assert ensure_dependencies()
        cls.dlg = SyncDialog()
        cls.dlg.plg_settings = FakePrefs(url=URL)
        cls.dlg._confirm_delete = lambda *args, **kwargs: True
        cls.banners = []
        cls.dlg.show_error_message = lambda text: cls.banners.append(("error", text))
        cls.dlg.show_warning_message = lambda text: cls.banners.append(
            ("warning", text)
        )
        cls.dlg.show_success_message = lambda text: cls.banners.append(("ok", text))
        cls.dlg.refresh_ui()
        cls.connecting = list(cls.banners)
        # A run that stopped half-way left its workspace behind.
        cls.rest("delete", f"workspaces/{WS}", params={"recurse": "true"}, accept=404)
        cls.drop_gridset()
        # Server-wide settings the steps change, put back at the end.
        cls.server = {
            path: cls.rest("get", path).json()
            for path in ("settings/contact.json", "logging.json")
        }

    @classmethod
    def tearDownClass(cls):
        for layer in cls.added_to_qgis:
            QgsProject.instance().removeMapLayer(layer.id())
        if cls.dlg.gs is not None:
            cls.rest(
                "delete", f"workspaces/{WS}", params={"recurse": "true"}, accept=404
            )
            # GeoServer keeps the files publish() sent.
            cls.rest("delete", f"resource/data/{WS}", accept=404)
            cls.drop_gridset()
            for path, settings in cls.server.items():
                cls.rest("put", path, json=settings)
        cls.dlg.close()

    added_to_qgis = []

    @classmethod
    def drop_gridset(cls):
        # GeoWebCache can answer a DELETE of a gridset it lacks with a 500
        if GRIDSET in cls.dlg._custom_gridset_names():
            cls.dlg._raw_rest("delete", cls.dlg._gridset_path(GRIDSET))

    @classmethod
    def rest(cls, method, path, accept=(), **kwargs):
        """A request of the test itself, beside the plugin: to look, or tidy up."""
        accept = (accept,) if isinstance(accept, int) else accept
        base = cls.dlg.gs.rest_service.rest_endpoints.base_url
        return cls.dlg._raw_rest(method, f"{base}/{path}", accept=accept, **kwargs)

    def get(self, path):
        return self.rest("get", path).json()

    def gone(self, path):
        return self.rest("get", path, accept=404).status_code == 404

    # Two lists no form shows, which a partial PUT emptied (2.28.5).
    INSPIRE = {
        "authorityURLs": {
            "AuthorityURL": [{"name": "live", "href": "https://example.org/live"}]
        },
        "identifiers": {"Identifier": [{"authority": "live", "identifier": "live-1"}]},
    }

    def inspire(self, path, root, name):
        """Give a layer or a layer group both lists; return them as stored."""
        self.rest("put", path, json={root: {"name": name, **self.INSPIRE}})
        stored = self.lists(path, root)
        self.assertTrue(all(stored.values()), stored)
        return stored

    def lists(self, path, root):
        document = self.get(path)[root]
        return {key: document.get(key) for key in self.INSPIRE}

    def setUp(self):
        self.banners.clear()

    def said(self, kind="ok"):
        """The banners of the step so far, failing on any error or warning."""
        trouble = [text for level, text in self.banners if level != "ok"]
        self.assertEqual(trouble, [], "the plugin reported a problem")
        return [text for level, text in self.banners if level == kind]

    def show_tab(self, label):
        """Open a tab and load it, as a click on its name does."""
        labels = [tab[0] for tab in self.dlg.TABS]
        self.dlg.navList.setCurrentRow(labels.index(label))
        self.dlg._reload_current_tab()
        self.said()
        return self.dlg._all_rows

    def row(self, label, name, workspace=WS):
        """The tab's row for one resource, as the table holds it."""
        rows = [
            row
            for row in self.show_tab(label)
            if row[0] == name and (workspace is None or row[1] == workspace)
        ]
        self.assertEqual(len(rows), 1, f"{name} in {label}: {rows}")
        self.dlg._complete_rows(rows)
        return rows[0]

    # -- Connection and reads ------------------------------------------------

    def test_01_connects(self):
        self.assertTrue(self.dlg.lbl_status.text().startswith("Connected"))
        # A new GeoServer series gets a warning: test it, then add it to
        # _TESTED_SERIES.
        self.assertEqual(self.connecting, [])

    def test_02_every_tab_loads(self):
        # Every GeoServer has styles and settings; the other tabs depend on
        # the catalog (GeoServer Cloud's demo caches no layer, a database
        # catalog starts empty). Later steps list what they create.
        filled = ("Styles", "Server")
        for label, _, _ in self.dlg.TABS:
            with self.subTest(tab=label):
                self.banners.clear()
                rows = self.show_tab(label)
                if label in filled:
                    self.assertGreater(len(rows), 0)

    # -- Workspace -----------------------------------------------------------

    def test_10_add_a_workspace(self):
        # A URI of its own per run: GeoServer Cloud keeps an old URI in its
        # index after a change and a delete, and refuses it for a new one.
        with answering({"name": WS, "uri": f"http://example.org/gsm_live/{RUN}"}):
            self.dlg._add_workspace()
        self.assertEqual(self.said(), [f"Workspace '{WS}' created."])
        self.assertEqual(self.get(f"workspaces/{WS}.json")["workspace"]["name"], WS)

    def test_11_edit_the_workspace(self):
        uri = f"http://example.org/gsm_live/{RUN}/edited"
        with answering({"uri": uri, "wms_own": True, "wms_title": "Live WMS"}):
            self.dlg._show_workspace_info(self.row("Workspaces", WS, workspace=None))
        saved = [text for level, text in self.banners if level == "ok"]
        self.assertEqual(saved, [f"Workspace '{WS}' saved."])
        if self.dlg.gs_cloud:
            # Cloud's WFS loses the workspace's layers until a catalog reload
            # (measured on Cloud 3.0.2), and the plugin says so.
            (warning,) = [text for level, text in self.banners if level == "warning"]
            self.assertIn("catalog reload", warning)
            self.banners.clear()
            with answering({"action": "reload"}):
                self.dlg._show_server_section(
                    self.row("Server", "Catalog", workspace=None)
                )
            self.assertEqual(len(self.said()), 1)
        else:
            self.said()
        self.assertEqual(self.get(f"namespaces/{WS}.json")["namespace"]["uri"], uri)
        wms = self.get(f"services/wms/workspaces/{WS}/settings.json")["wms"]
        self.assertEqual(wms["title"], "Live WMS")

    def test_12_a_workspace_deleted_meanwhile_is_refused_in_the_form(self):
        # GeoServer answers 200 to a missing workspace's service settings, and
        # writes them into the server-wide ones (2.28.5 and 3.0.2).
        name, path = f"{WS}_gone_{RUN}", "services/wms/settings.json"
        before = self.get(path)

        def put_back():
            self.rest("delete", f"workspaces/{name}", accept=404)
            if self.get(path) != before:
                self.rest("put", path, json=before)

        self.addCleanup(put_back)
        self.rest("post", "workspaces.json", json={"workspace": {"name": name}})
        row = self.row("Workspaces", name, workspace=None)

        def deleted_meanwhile(form):
            self.rest("delete", f"workspaces/{name}")
            return {"wms_own": True, "wms_title": "Live, gone"}

        with answering(deleted_meanwhile, refused="no longer on the server"):
            self.dlg._show_workspace_info(row)
        self.assertEqual(self.said(), [])
        self.assertEqual(self.get(path), before)

    # -- Datastores ----------------------------------------------------------

    def test_20_add_a_directory_store(self):
        with answering(
            {
                "type": "Directory of spatial files (shapefiles)",
                "workspace": WS,
                "name": "shapes",
                "file_url": SHAPES,
            }
        ):
            self.dlg._add_datastore()
        self.assertEqual(self.said(), ["Datastore 'shapes' created."])
        available = self.dlg._available_tables(WS, "shapes")
        self.assertIn("archsites", available)

    def test_21_add_a_postgis_store(self):
        with answering(
            {
                "type": "PostGIS",
                "workspace": WS,
                "name": "pg",
                "pg_host": "postgis",
                "pg_db": "geoserver",
                "pg_user": "geoserver",
                "pg_password": "geoserver",
            }
        ):
            self.dlg._add_datastore()
        # No "reaches nothing" warning: GeoServer connected to the database.
        self.assertEqual(self.said(), ["Datastore 'pg' created."])
        params = self.store_params("pg")
        self.assertTrue(params["passwd"].startswith("crypt1:"), "stored in clear")

    def store_params(self, name):
        store = self.get(f"workspaces/{WS}/datastores/{name}.json")["dataStore"]
        return {
            entry["@key"]: entry.get("$")
            for entry in store["connectionParameters"]["entry"]
        }

    def test_22_edit_the_postgis_store_keeps_what_the_form_does_not_show(self):
        # A parameter the PostGIS form does not model, set by another client.
        store = self.get(f"workspaces/{WS}/datastores/pg.json")
        store["dataStore"]["connectionParameters"]["entry"].append(
            {"@key": "max connections", "$": "7"}
        )
        self.rest("put", f"workspaces/{WS}/datastores/pg.json", json=store)
        with answering({"description": "edited live"}):
            self.dlg._show_datastore_info(self.row("Datastores", "pg"))
        # Still connects: the blank password field kept the stored one.
        self.assertEqual(self.said(), ["Datastore 'pg' saved."])
        self.assertEqual(self.store_params("pg")["max connections"], "7")
        detail = self.get(f"workspaces/{WS}/datastores/pg.json")["dataStore"]
        self.assertEqual(detail["description"], "edited live")

    def test_23_reset_the_directory_store(self):
        self.dlg._reset_datastore(self.row("Datastores", "shapes"))
        self.assertEqual(self.said(), ["'shapes' reset: GeoServer re-reads it."])

    def test_24_a_shapefile_that_is_not_there_is_said(self):
        # GeoServer names its table from the path, without opening the file.
        with answering(
            {
                "type": "Shapefile",
                "workspace": WS,
                "name": "no_file",
                "file_url": "file:data/nope/no_file.shp",
            }
        ):
            self.dlg._add_datastore()
        created = list(self.banners)
        self.banners.clear()
        self.dlg._reset_datastore(self.row("Datastores", "no_file"))
        for banners in (created, self.banners):
            self.assertEqual([level for level, _text in banners], ["ok", "warning"])
            self.assertIn(f"GeoServer cannot read '{WS}:no_file'", banners[1][1])
        self.rest("delete", f"workspaces/{WS}/datastores/no_file")

    # -- Layers --------------------------------------------------------------

    def test_30_publish_a_table(self):
        with answering(
            {
                "workspace": WS,
                "datastore": "shapes",
                "table": "archsites",
                "epsg": "26713",
                "title": "Live sites",
            }
        ):
            self.dlg._publish_layer()
        self.assertEqual(len(self.said()), 1)
        layer = self.get(f"layers/{LAYER}.json")["layer"]
        self.assertEqual(layer["type"], "VECTOR")
        feature_type = self.feature_type()
        self.assertEqual(feature_type["title"], "Live sites")
        self.assertEqual(feature_type["srs"], "EPSG:26713")
        # GeoServer computed the box from the data: Spearfish, not the world.
        box = feature_type["latLonBoundingBox"]
        self.assertTrue(-105 < box["minx"] < box["maxx"] < -103, box)

    def feature_type(self):
        path = f"workspaces/{WS}/datastores/shapes/featuretypes/archsites.json"
        return self.get(path)["featureType"]

    def test_31_edit_the_layer(self):
        before = self.feature_type()
        with answering(
            {
                "title": "Live sites, edited",
                "abstract": "From the live test",
                "keywords": ["live", "test"],
            }
        ):
            self.dlg._show_layer_info(self.row("Layers", "archsites"))
        self.assertEqual(len(self.said()), 1)
        after = self.feature_type()
        self.assertEqual(after["title"], "Live sites, edited")
        self.assertEqual(after["abstract"], "From the live test")
        self.assertEqual(sorted(after["keywords"]["string"]), ["live", "test"])
        # A partial PUT: what the form did not change is still there.
        self.assertEqual(after["latLonBoundingBox"], before["latLonBoundingBox"])
        self.assertEqual(after["attributes"], before["attributes"])

    def test_31b_a_filter_geoserver_cannot_read_is_refused_in_the_form(self):
        # GeoServer stores it with a 200, and the layer then answers nothing.
        with answering({"cql_filter": "this is not ((( cql"}, refused="CQL filter"):
            self.dlg._show_layer_info(self.row("Layers", "archsites"))
        self.assertEqual(self.said(), [])
        self.assertNotIn("cqlFilter", self.feature_type())
        with answering({"cql_filter": "cat < 3"}):
            self.dlg._show_layer_info(self.row("Layers", "archsites"))
        self.assertEqual(self.said(), ["Layer 'archsites' saved."])
        self.assertEqual(self.feature_type()["cqlFilter"], "cat < 3")
        self.banners.clear()
        with answering({"cql_filter": ""}):
            self.dlg._show_layer_info(self.row("Layers", "archsites"))
        self.assertEqual(self.said(), ["Layer 'archsites' saved."])
        self.assertFalse(
            self.feature_type().get("cqlFilter")
        )  # cleared, the key may stay

    def test_32_upload_a_style(self):
        with answering(
            {"name": "live_point", "workspace": WS, "sld": SLD.format(colour="#FF0000")}
        ):
            self.dlg._add_style()
        self.assertEqual(len(self.said()), 1)
        body = self.rest("get", f"workspaces/{WS}/styles/live_point.sld").text
        self.assertIn("#FF0000", body)

    def test_32b_a_broken_document_is_refused_before_the_form_closes(self):
        with answering(
            {"name": "live_broken", "workspace": WS, "sld": "<a>\n<Rule>\n</a>"},
            refused="well-formed",
        ):
            self.dlg._add_style()
        self.assertEqual(self.said(), [])
        self.assertTrue(self.gone(f"workspaces/{WS}/styles/live_broken.json"))

    def test_32c_a_document_geoserver_refuses_comes_back_in_the_form(self):
        # An SLD the form lets through, with a filter GeoServer's parser
        # cannot read: a 500 (2.28.5). The form opens again with the text,
        # which the user then gives up.
        sld = SLD.format(colour="#FF0000").replace(
            "<Rule>",
            "<Rule><ogc:Filter><ogc:PropertyIsEqualTo><ogc:Nope/>"
            "</ogc:PropertyIsEqualTo></ogc:Filter>",
        )
        with answering(
            {"name": "live_refused", "workspace": WS, "sld": sld},
            None,
            refused="live_refused",
        ) as forms:
            self.dlg._add_style()
        self.assertEqual(self.said(), [])
        self.assertEqual(forms.shown[1]["sld"], sld.strip())
        self.assertEqual(forms.shown[1]["name"], "live_refused")
        self.assertTrue(self.gone(f"workspaces/{WS}/styles/live_refused.json"))

    def test_32d_a_document_that_is_no_sld_stays_in_the_form(self):
        # GeoServer's parsed save refused it with a 400; a raw save would
        # store it, so the form refuses it before it closes.
        with answering(
            {"name": "live_no_sld", "workspace": WS, "sld": "<a/>"},
            refused="not an SLD",
        ):
            self.dlg._add_style()
        self.assertTrue(self.gone(f"workspaces/{WS}/styles/live_no_sld.json"))

    def test_33_set_the_layer_styles(self):
        kept = self.inspire(f"layers/{LAYER}.json", "layer", "archsites")
        with answering({"style": f"{WS}:live_point", "others": ["point"]}):
            self.dlg._set_layer_style(self.row("Layers", "archsites"))
        self.assertEqual(len(self.said()), 1)
        layer = self.get(f"layers/{LAYER}.json")["layer"]
        self.assertEqual(layer["defaultStyle"]["name"], f"{WS}:live_point")
        others = layer["styles"]["style"]
        others = others if isinstance(others, list) else [others]
        self.assertEqual([style["name"] for style in others], ["point"])
        self.assertEqual(self.lists(f"layers/{LAYER}.json", "layer"), kept)

    def test_34_what_uses_the_style(self):
        with answering(None) as forms:
            self.dlg._show_style_users(self.row("Styles", "live_point"))
        self.said()
        self.assertIn(f"{LAYER} (default style)", forms.shown[0]["users"])

    def test_35_edit_and_rename_the_style(self):
        # The author's comment stays, as GeoServer's own editor keeps it: a
        # parsed PUT stored GeoServer's re-encoding instead.
        body = SLD.format(colour="#0000FF").replace(
            "<NamedLayer>", "<!-- kept --><NamedLayer>"
        )
        # Metadata no form shows, which a PUT of the new name alone dropped.
        definition = f"workspaces/{WS}/styles/live_point.json"
        metadata = {"entry": [{"@key": "live", "$": "kept"}]}
        self.rest("put", definition, json={"style": {"metadata": metadata}})
        metadata = self.get(definition)["style"]["metadata"]
        self.assertTrue(metadata)
        with answering({"body": body, "name": "live_blue"}):
            self.dlg._show_style_info(self.row("Styles", "live_point"))
        self.assertEqual(len(self.said()), 1)
        self.assertTrue(self.gone(f"workspaces/{WS}/styles/live_point.json"))
        body = self.rest("get", f"workspaces/{WS}/styles/live_blue.sld").text
        self.assertIn("#0000FF", body)
        style = self.get(f"workspaces/{WS}/styles/live_blue.json")["style"]
        stored = self.rest(
            "get", f"resource/workspaces/{WS}/styles/{style['filename']}"
        )
        self.assertIn("<!-- kept -->", stored.text)
        self.assertEqual(style.get("metadata"), metadata)
        # The layer follows the rename.
        layer = self.get(f"layers/{LAYER}.json")["layer"]
        self.assertEqual(layer["defaultStyle"]["name"], f"{WS}:live_blue")

    def test_36_copy_the_style(self):
        with answering({"name": "live_copy"}):
            self.dlg._copy_style(self.row("Styles", "live_blue"))
        self.assertEqual(len(self.said()), 1)
        body = self.rest("get", f"workspaces/{WS}/styles/live_copy.sld").text
        self.assertIn("#0000FF", body)

    def test_36a_push_a_style_as_the_layers_default(self):
        kept = self.inspire(f"layers/{LAYER}.json", "layer", "archsites")
        sld = SLD.format(colour="#00FF00")
        self.assertTrue(
            self.dlg._push_qgis_style("live_pushed", WS, sld, "archsites", True)
        )
        layer = self.get(f"layers/{LAYER}.json")["layer"]
        self.assertEqual(layer["defaultStyle"]["name"], f"{WS}:live_pushed")
        self.assertEqual(self.lists(f"layers/{LAYER}.json", "layer"), kept)

    def push_from_qgis(self, name, layer, **values):
        """The Layers tab's Style from QGIS, from this layer; the map after it."""
        layer.setName(name)
        QgsProject.instance().addMapLayer(layer)
        self.added_to_qgis.append(layer)
        with answering(values) as forms:
            self.dlg._style_from_qgis(self.row("Layers", name))
        self.assertIs(forms.shown[0]["qgis_layer"], layer)
        self.assertEqual(len(self.said()), 1)
        answer = requests.get(
            f"{URL}/{WS}/wms",
            params={
                "service": "WMS",
                "version": "1.1.1",
                "request": "GetMap",
                "layers": f"{WS}:{name}",
                "styles": f"{WS}:{values['style']}",
                "srs": "EPSG:26713",
                "bbox": "589000,4913000,609000,4929000",
                "width": 250,
                "height": 200,
                "format": "image/png",
                "transparent": "true",
            },
            auth=AUTH,
            timeout=60,
        )
        self.assertEqual(answer.headers["content-type"], "image/png", answer.text)
        image = QImage.fromData(answer.content)
        return [
            image.pixelColor(x, y).alpha()
            for x in range(image.width())
            for y in range(image.height())
        ]

    def test_36b_push_a_hatch_with_the_layers_opacity(self):
        """GeoServer drew nothing of a hatch, and the layer's opacity was lost."""
        table = {"featureType": {"name": "restricted", "srs": "EPSG:26713"}}
        path = f"workspaces/{WS}/datastores/shapes/featuretypes.json"
        self.rest("post", path, json=table)
        symbol = hatched(45)
        symbol.symbolLayer(0).setLineWidth(1)
        drawn = self.push_from_qgis(
            "restricted", drawn_by(symbol, opacity=0.5), style="live_hatch"
        )
        self.assertAlmostEqual(max(drawn), 128, delta=3)
        share = sum(alpha > 0 for alpha in drawn) / len(drawn)
        self.assertGreater(share, 0.02)

    def test_36c_push_every_marker_shape_there_is(self):
        """One shape GeoServer does not know, and the whole map is an error."""
        symbol = QgsMarkerSymbol()
        for shape in Qgis.MarkerShape:
            marker = QgsSimpleMarkerSymbolLayer(shape, 4)
            try:
                tab_layers.layer_to_sld(drawn_by(QgsMarkerSymbol([marker.clone()])))
            except RuntimeError:
                continue  # refused by its name
            symbol.appendSymbolLayer(marker)
        self.assertGreater(symbol.symbolLayerCount(), 20)
        drawn = self.push_from_qgis(
            "archsites", drawn_by(symbol), style="live_marks", set_default=False
        )
        self.assertEqual(max(drawn), 255)

    def test_37_add_the_layer_to_qgis(self):
        for protocol in ("WFS", "WMS", "WMTS"):
            with self.subTest(protocol=protocol):
                layer = self.add_to_qgis("archsites", protocol)
                if protocol == "WFS":
                    self.assertGreater(layer.featureCount(), 0)

    def test_37b_a_wms_is_drawn_whatever_the_projects_crs_is(self):
        project = QgsProject.instance()
        self.addCleanup(project.setCrs, project.crs())
        # GeoServer lists EPSG:6933 in its capabilities, and cannot decode it.
        for own, images in (("EPSG:3857",) * 2, ("EPSG:6933", "EPSG:4326")):
            with self.subTest(crs=own):
                crs = QgsCoordinateReferenceSystem(own)
                project.setCrs(crs)
                layer = self.add_to_qgis("archsites", "WMS")
                self.assertEqual(layer.crs().authid(), images)
                self.assertTrue(self.draws(layer, crs))

    def draws(self, layer, crs):
        """Whether QGIS draws anything of the layer on a map in this CRS."""
        settings = QgsMapSettings()
        settings.setLayers([layer])
        settings.setDestinationCrs(crs)
        settings.setExtent(settings.layerExtentToOutputExtent(layer, layer.extent()))
        settings.setOutputSize(QSize(60, 60))
        settings.setBackgroundColor(Qt.GlobalColor.transparent)
        job = QgsMapRendererParallelJob(settings)
        job.start()
        while job.isActive():
            QCoreApplication.processEvents()
        image = job.renderedImage()
        points = [(x, y) for x in range(60) for y in range(60)]
        return any(image.pixelColor(*at).alpha() for at in points)

    def add_to_qgis(self, name, protocol):
        before = set(QgsProject.instance().mapLayers())
        with answering({"protocol": protocol}):
            self.dlg._add_layer_to_qgis(self.row("Layers", name))
        self.said()
        added = [
            layer
            for layer_id, layer in QgsProject.instance().mapLayers().items()
            if layer_id not in before
        ]
        self.added_to_qgis.extend(added)
        self.assertEqual(len(added), 1)
        self.assertTrue(added[0].isValid())
        return added[0]

    def features(self, **params):
        """The SQL view's features over WFS, or GeoServer's refusal."""
        answer = requests.get(
            f"{URL}/wfs",
            params=dict(
                service="WFS",
                version="2.0.0",
                request="GetFeature",
                typeNames=VIEW,
                outputFormat="application/json",
                **params,
            ),
            auth=AUTH,
            timeout=60,
        )
        if "json" not in answer.headers.get("content-type", ""):
            return answer.text
        return answer.json()["features"]

    def dated_features_are_served(self):
        """A parameter without a validator takes a date (the default refuses it)."""
        dated = self.features(viewparams="lbl:2026-01-01")
        self.assertIsInstance(dated, list, dated)
        self.assertEqual(len(dated), 5)

    def view(self):
        path = f"workspaces/{WS}/datastores/pg/featuretypes/live_view.json"
        return self.get(path)["featureType"]

    def test_38_publish_a_sql_view(self):
        with answering(
            {
                "source": "A SQL view of a database store",
                "workspace": WS,
                "datastore": "pg",
                "view_name": "live_view",
                "epsg": "4326",
                "sql": VIEW_SQL,
                "geometry_column": "geom",
                "geometry_type": "Point",
                "key_columns": ["id"],
                "parameters": [["n", "5", ""]],
            }
        ):
            self.dlg._publish_layer()
        self.assertEqual(self.said(), ["Layer 'live_view' published."])
        self.assertEqual(len(self.features()), 5)
        self.assertEqual(len(self.features(viewparams="n:3")), 3)
        # The default validator refuses what is not letters, digits or spaces.
        self.assertIsInstance(self.features(viewparams="n:3) AS g; --"), str)
        box = self.view()["latLonBoundingBox"]
        self.assertTrue(7 < box["minx"] < box["maxx"] < 8, box)

    def test_38b_add_the_new_layer_to_qgis(self):
        # Published after test_37 read the workspace's capabilities: QGIS kept
        # those and did not find it.
        for protocol in ("WFS", "WMS", "WMTS"):
            with self.subTest(protocol=protocol):
                self.add_to_qgis("live_view", protocol)

    def test_39_edit_the_sql_view(self):
        # As the web interface can leave it: another client's metadata entry,
        # a second geometry column and a parameter without a validator. The
        # edit must keep all three.
        feature_type = self.view()
        entries = feature_type["metadata"]["entry"]
        entries = entries if isinstance(entries, list) else [entries]
        [view] = [e["virtualTable"] for e in entries if "virtualTable" in e]
        sql = VIEW_SQL.replace("'p' ||", "'%lbl%' ||").replace(
            " FROM",
            ", ST_Buffer(ST_SetSRID(ST_MakePoint(7, 46), 4326), 0.1) AS geom2 FROM",
        )
        view.update(
            sql=sql,
            geometry=[
                {"name": "geom", "type": "Point", "srid": 4326},
                {"name": "geom2", "type": "Polygon", "srid": 4326},
            ],
            parameter=[view["parameter"], {"name": "lbl", "defaultValue": "p"}],
        )
        path = f"workspaces/{WS}/datastores/pg/featuretypes/live_view.json"
        self.rest(
            "put",
            path,
            json={
                "featureType": {
                    "metadata": {
                        "entry": entries + [{"@key": "cachingEnabled", "$": "true"}]
                    }
                }
            },
        )
        self.dated_features_are_served()
        new_sql = sql.replace("AS label,", "AS label, g * 10 AS extra,")
        with answering({"sql": new_sql}):
            self.dlg._show_layer_info(self.row("Layers", "live_view"))
        self.assertEqual(self.said(), ["Layer 'live_view' saved."])
        self.assertIn("extra", self.features()[0]["properties"])
        entries = self.view()["metadata"]["entry"]
        keys = [entry["@key"] for entry in entries]
        self.assertEqual(sorted(keys), ["JDBC_VIRTUAL_TABLE", "cachingEnabled"])
        [view] = [e["virtualTable"] for e in entries if "virtualTable" in e]
        self.assertEqual(sorted(g["name"] for g in view["geometry"]), ["geom", "geom2"])
        # Still no validator: a date passes, as before the edit.
        self.dated_features_are_served()

    def publish_from_qgis(self, layer):
        """Publish a layer of the project under its own name."""
        QgsProject.instance().addMapLayer(layer)
        self.added_to_qgis.append(layer)

        def pick(form):
            fill(form, {"source": "A layer from this QGIS project"})
            form.get_widget("qgis_layer").setLayer(layer)
            return {"workspace": WS, "name": layer.name(), "with_style": False}

        with answering(pick):
            self.dlg._publish_layer()
        self.assertEqual(len(self.said()), 1)

    def test_39a_publish_a_merged_layer(self):
        # Its "fid" repeats, and GeoPackage has a key of that name.
        layer = QgsVectorLayer(
            "Point?crs=EPSG:4326&field=fid:integer", "merged", "memory"
        )
        for fid in (1, 1, 2):
            feature = QgsFeature(layer.fields())
            feature.setAttributes([fid])
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(7.0, 46.0)))
            layer.dataProvider().addFeature(feature)
        self.publish_from_qgis(layer)
        path = f"workspaces/{WS}/datastores/merged/featuretypes/merged.json"
        attributes = self.get(path)["featureType"]["attributes"]["attribute"]
        self.assertEqual([each["name"] for each in attributes], ["geom", "fid"])

    def test_39b_a_sql_geoserver_cannot_run_is_put_back(self):
        # The refusal brings the form back with the typed query; the user
        # gives up (the second answer).
        with answering(
            {"sql": "SELECT nope FROM nowhere"}, None, refused="previous one"
        ) as forms:
            self.dlg._show_layer_info(self.row("Layers", "live_view"))
        self.assertEqual(self.said(), [])
        self.assertEqual(forms.shown[1]["sql"], "SELECT nope FROM nowhere")
        # The layer still reads, with the SQL it had.
        self.assertIn("extra", self.features()[0]["properties"])

    def capabilities(self):
        return requests.get(
            f"{URL}/{WS}/wms",
            params={"service": "WMS", "version": "1.3.0", "request": "GetCapabilities"},
            auth=AUTH,
            timeout=60,
        ).text

    def test_39c_serve_time_and_elevation(self):
        with answering(
            {
                "time_enabled": True,
                "time_attribute": "t",
                "time_default": "MAXIMUM",
                "elevation_enabled": True,
                "elevation_attribute": "z",
                "elevation_presentation": "DISCRETE_INTERVAL",
                "elevation_resolution": "100",
            }
        ):
            self.dlg._show_layer_info(self.row("Layers", "live_view"))
        self.assertEqual(self.said(), ["Layer 'live_view' saved."])
        capabilities = self.capabilities()
        self.assertIn('<Dimension name="time" default="2026-01-06', capabilities)
        self.assertIn(">100.0/500.0/100.0</Dimension>", capabilities)
        # The SQL view is still there, beside the dimensions.
        keys = sorted(e["@key"] for e in self.view()["metadata"]["entry"])
        self.assertEqual(
            keys, ["JDBC_VIRTUAL_TABLE", "cachingEnabled", "elevation", "time"]
        )

    def test_39d_a_reference_geoserver_cannot_read_is_refused_in_the_form(self):
        # GeoServer stores it with a 200, and the layer then leaves the
        # capabilities.
        for answer, refused in (
            (
                {"time_default": "NEAREST", "time_reference": "2026-01-03"},
                "cannot read the reference value '2026-01-03'",
            ),
            (
                {"time_default": "NEAREST", "time_reference": "2026-01-03T00:00:00Z"},
                None,
            ),
            ({"time_default": "BUILTIN"}, None),
        ):
            with self.subTest(answer=answer):
                self.banners.clear()
                with answering(answer, refused=refused):
                    self.dlg._show_layer_info(self.row("Layers", "live_view"))
                self.assertEqual(
                    self.said(), [] if refused else ["Layer 'live_view' saved."]
                )
                self.assertIn('<Dimension name="time"', self.capabilities())

    # -- Layer groups --------------------------------------------------------

    def test_40_create_a_layer_group(self):
        with answering(
            {
                "name": "live_group",
                "workspace": WS,
                "title": "Live group",
                "layers": [[LAYER, ""]],
            }
        ):
            self.dlg._add_layer_group()
        self.assertEqual(len(self.said()), 1)
        group = self.get(f"workspaces/{WS}/layergroups/live_group.json")["layerGroup"]
        self.assertEqual(group["title"], "Live group")
        # The members' box, in their CRS: not the world, not zero.
        box = group["bounds"]
        self.assertEqual(box["crs"]["$"], "EPSG:26713")
        self.assertTrue(589000 < box["minx"] < box["maxx"] < 609000, box)

    def test_41_edit_the_layer_group(self):
        path = f"workspaces/{WS}/layergroups/live_group.json"
        kept = self.inspire(path, "layerGroup", "live_group")
        with answering({"title": "Live group, edited"}):
            self.dlg._show_layer_group_info(self.row("Layer Groups", "live_group"))
        self.assertEqual(len(self.said()), 1)
        group = self.get(path)["layerGroup"]
        self.assertEqual(group["title"], "Live group, edited")
        self.assertEqual(self.lists(path, "layerGroup"), kept)

    # -- Tile cache ----------------------------------------------------------

    def gwc_xml(self):
        return self.dlg._raw_rest("get", self.dlg._gwc_layer_path(LAYER, "xml")).text

    def tile_answer(self, layer, image="png"):
        """GeoWebCache's answer for zoom 0's western tile."""
        answer = requests.get(
            f"{URL}/gwc/service/tms/1.0.0/{layer}@EPSG:4326@{image}/0/0/0.{image}",
            auth=AUTH,
            timeout=60,
        )
        answer.raise_for_status()
        return answer

    def tile(self, layer=LAYER):
        """Whether GeoWebCache served that tile from its cache."""
        return self.tile_answer(layer).headers.get("geowebcache-cache-result")

    def test_50_edit_the_cached_layer(self):
        with answering({"expire_cache": 60, "meta_width": 2}):
            self.dlg._show_gwc_layer_info(self.row("Tile Cache", LAYER))
        self.assertEqual(len(self.said()), 1)
        xml = self.gwc_xml()
        self.assertIn("<expireCache>60</expireCache>", xml)
        self.assertIn("<int>2</int>", xml)  # metaWidthHeight

    def test_50b_a_refused_cache_edit_is_corrected_in_its_form(self):
        # GeoWebCache answers an unfinished regular expression with a 500
        # (2.28.5). The rest of the form is not typed again.
        broken = (
            "<regexParameterFilter><key>CQL_FILTER</key><defaultValue/>"
            "<regex>name = '[a-z</regex></regexParameterFilter>"
        )
        with answering(
            lambda form: {
                "filters": form.get_values()["filters"] + broken,
                "expire_cache": 90,
            },
            lambda form: {
                "filters": form.get_values()["filters"].replace("[a-z", "[a-z]+'")
            },
            refused="HTTP 500",  # GeoServer Cloud 2.28.6 gives no reason with it
        ):
            self.dlg._show_gwc_layer_info(self.row("Tile Cache", LAYER))
        self.assertEqual(len(self.said()), 1)
        xml = self.gwc_xml()
        self.assertIn("[a-z]+", xml)
        self.assertIn("<expireCache>90</expireCache>", xml)

    def test_51_seed_the_layer(self):
        with answering(
            {
                "type": "seed",
                "gridset": "EPSG:4326",
                "format": "image/png",
                "zoom_stop": 1,
            },
            None,  # the task list it opens next
        ):
            self.dlg._seed_gwc_layer(self.row("Tile Cache", LAYER))
        self.said()
        path = self.dlg._seed_path(LAYER)
        deadline = time.monotonic() + 120
        while self.dlg._raw_rest("get", path).json()["long-array-array"]:
            self.assertLess(time.monotonic(), deadline, "the seed never ended")
            time.sleep(1)
        self.assertEqual(self.tile(), "HIT")

    def test_52_truncate_the_layer(self):
        self.dlg._truncate_gwc_layer(self.row("Tile Cache", LAYER))
        self.assertEqual(len(self.said()), 1)
        self.assertEqual(self.tile(), "MISS")

    def test_53_stop_and_start_caching_the_layer(self):
        self.dlg._remove_selected_gwc_layers([self.row("Tile Cache", LAYER)])
        self.assertEqual(len(self.said()), 1)
        self.assertNotIn(LAYER, self.dlg._gwc_layer_names())
        self.banners.clear()
        with answering({"layer": LAYER}):
            self.dlg._add_gwc_layer()
        self.assertEqual(len(self.said()), 1)
        self.assertIn(LAYER, self.dlg._gwc_layer_names())

    def test_54_add_a_gridset(self):
        for epsg in ("3035", "26713"):  # the north first, the east first
            self.drop_gridset()
            with answering(
                {"name": GRIDSET, "epsg": epsg, "levels": 10, "tile_size": 256}
            ):
                self.dlg._add_gridset()
            self.assertEqual(self.said(), [f"Gridset '{GRIDSET}' created."])
            self.banners.clear()
            crs = QgsCoordinateReferenceSystem(f"EPSG:{epsg}")
            self.assertTrue(self.dlg._gridset_fits(GRIDSET, crs), epsg)
        xml = self.dlg._raw_rest("get", self.dlg._gridset_path(GRIDSET)).text
        self.assertIn("<number>26713</number>", xml)
        resolutions = xml[xml.index("<resolutions>") : xml.index("</resolutions>")]
        self.assertEqual(resolutions.count("<double>"), 10)
        with answering(None) as forms:
            self.dlg._show_gridsets()
        self.said()
        self.assertEqual(forms.shown[0]["gridset"], GRIDSET)
        self.assertEqual(forms.shown[0]["srs"], "EPSG:26713")

    def cache_in(self, gridsets, **more):
        gridsets = [[name, None, None] for name in gridsets]
        with answering({"gridsets": gridsets, **more}):
            self.dlg._show_gwc_layer_info(self.row("Tile Cache", LAYER))
        self.said()
        self.banners.clear()

    def gone_gwc(self, name):
        path = self.dlg._gridset_path(name)
        return self.dlg._raw_rest("get", path, accept=(404,)).status_code == 404

    def test_55_a_gridset_in_use_is_not_deleted(self):
        self.cache_in([GRIDSET, "EPSG:4326", "EPSG:900913"])
        tile = requests.get(
            f"{URL}/gwc/service/wmts",
            params={
                "SERVICE": "WMTS",
                "REQUEST": "GetTile",
                "VERSION": "1.0.0",
                "LAYER": LAYER,
                "STYLE": "",
                "TILEMATRIXSET": GRIDSET,
                "TILEMATRIX": f"{GRIDSET}:0",
                "TILEROW": 0,
                "TILECOL": 0,
                "FORMAT": "image/png",
            },
            auth=AUTH,
            timeout=60,
        )
        self.assertEqual(tile.headers.get("content-type"), "image/png")
        self.dlg._delete_gridset(GRIDSET)
        (warning,) = [text for level, text in self.banners if level == "warning"]
        self.assertIn(LAYER, warning)
        # Deleted in use, it would turn the WMTS capabilities into a 400.
        self.assertFalse(self.gone_gwc(GRIDSET))

    def test_55b_a_wmts_asks_for_what_the_tile_cache_has(self):
        # PNG in EPSG:900913 gave a valid layer that drew nothing.
        self.cache_in([GRIDSET], formats=["image/jpeg"])
        layer = self.add_to_qgis("archsites", "WMTS")
        self.assertEqual(layer.crs().authid(), "EPSG:26713")
        self.assertTrue(self.draws(layer, layer.crs()))

    def test_56_an_unused_gridset_is_deleted(self):
        self.cache_in(["EPSG:4326", "EPSG:900913"], formats=["image/png", "image/jpeg"])
        self.dlg._delete_gridset(GRIDSET)
        self.assertEqual(self.said(), [f"Gridset '{GRIDSET}' deleted."])
        self.assertTrue(self.gone_gwc(GRIDSET))
        capabilities = requests.get(
            f"{URL}/gwc/service/wmts",
            params={"SERVICE": "WMTS", "REQUEST": "GetCapabilities"},
            auth=AUTH,
            timeout=60,
        )
        self.assertEqual(capabilities.status_code, 200)

    # -- Coverage stores -----------------------------------------------------

    def test_60_add_a_geotiff_store(self):
        with answering({"name": "dem", "workspace": WS, "url": DEM}):
            self.dlg._add_coverage_store()
        self.assertEqual(len(self.said()), 1)
        store = self.get(f"workspaces/{WS}/coveragestores/dem.json")["coverageStore"]
        self.assertEqual(store["type"], "GeoTIFF")

    def test_61_publish_its_coverage(self):
        with answering(
            {"native_name": "sfdem", "name": "dem_layer", "title": "Live DEM"}
        ):
            self.dlg._publish_coverage(self.row("Coverage Stores", "dem"))
        self.assertEqual(len(self.said()), 1)
        layer = self.get(f"layers/{WS}:dem_layer.json")["layer"]
        self.assertEqual(layer["type"], "RASTER")

    def test_61b_publish_a_raster_placed_by_the_file_beside_it(self):
        # GeoServer gets the .tif alone: without a position it answered 500.
        with tempfile.TemporaryDirectory(prefix="gsm_test_") as folder:
            path = write_placed_raster(Path(folder) / "placed.tif")
            self.publish_from_qgis(QgsRasterLayer(str(path), "placed", "gdal"))
        path = f"workspaces/{WS}/coveragestores/placed/coverages/placed.json"
        self.assertEqual(self.get(path)["coverage"]["srs"], "EPSG:4326")

    def test_62_read_the_coverage(self):
        with answering(None) as forms:
            self.dlg._show_coverages(self.row("Coverage Stores", "dem"))
        self.said()
        self.assertEqual(forms.shown[0]["srs"], "EPSG:26713")
        self.assertEqual(forms.shown[0]["title"], "Live DEM")

    def test_63_edit_the_coverage_store(self):
        with answering({"description": "edited live"}):
            self.dlg._show_coverage_store_info(self.row("Coverage Stores", "dem"))
        self.assertEqual(len(self.said()), 1)
        store = self.get(f"workspaces/{WS}/coveragestores/dem.json")["coverageStore"]
        self.assertEqual(store["description"], "edited live")
        self.assertEqual(store["url"], DEM)

    def add_coverage_store(self, name):
        store = {"name": name, "type": "GeoTIFF", "enabled": True, "url": DEM}
        store["workspace"] = {"name": WS}
        path = f"workspaces/{WS}/coveragestores.json"
        self.rest("post", path, json={"coverageStore": store})

    def test_63a_edit_and_delete_a_store_with_a_space(self):
        # GeoServer Cloud answers "%20" in a path with a 400 (3.0.2) or a 500.
        path = f"workspaces/{WS}/coveragestores/my dem.json"
        self.add_coverage_store("my dem")
        with answering({"description": "edited live"}):
            self.dlg._show_coverage_store_info(self.row("Coverage Stores", "my dem"))
        self.assertEqual(len(self.said()), 1)
        self.assertEqual(self.get(path)["coverageStore"]["description"], "edited live")
        self.banners.clear()
        self.dlg._delete_selected_coverage_stores(
            [self.row("Coverage Stores", "my dem")]
        )
        self.assertEqual(len(self.said()), 1)
        self.assertTrue(self.gone(path))

    def test_63b_a_plus_sign_deletes_its_own_store(self):
        # GeoServer reads "+" in a path as a space, so "a b" went instead.
        if self.dlg.gs_cloud:
            self.skipTest("GeoServer Cloud refuses a quoted sign in a path")
        for name in ("a b", "a+b"):
            self.add_coverage_store(name)
        self.dlg._delete_selected_coverage_stores([self.row("Coverage Stores", "a+b")])
        self.assertEqual(len(self.said()), 1)
        self.assertFalse(self.gone(f"workspaces/{WS}/coveragestores/a%20b.json"))
        self.assertTrue(self.gone(f"workspaces/{WS}/coveragestores/a%2Bb.json"))

    def test_64_reset_the_coverage_store(self):
        self.dlg._reset_coverage_store(self.row("Coverage Stores", "dem"))
        self.assertEqual(len(self.said()), 1)

    # -- Layers of the QGIS project ------------------------------------------

    def publish(self, layer, **answers):
        """Upload a layer of the project through the form of the Layers tab."""
        QgsProject.instance().addMapLayer(layer)
        self.added_to_qgis.append(layer)
        with answering({"workspace": WS, "with_style": False, **answers}):
            self.dlg._publish_layer(layer=layer)

    @needs_shared_files
    def test_65_replace_the_data_of_a_layer(self):
        """The old data must leave the tile cache: GeoServer keeps it there."""
        with tempfile.TemporaryDirectory() as folder:
            for title, old, new, path, image in (
                (
                    "Live boxes",
                    box_layer(-180),
                    box_layer(-90),
                    "datastores/{0}/featuretypes/{0}.json",
                    "png",
                ),
                (
                    "Live relief",
                    relief_layer(-180, folder),
                    relief_layer(-90, folder),
                    "coveragestores/{0}/coverages/{0}.json",
                    "jpeg",  # GeoServer Cloud caches a raster in no other format
                ),
            ):
                with self.subTest(title):
                    self.banners.clear()
                    name = title.replace(" ", "_")  # what the form suggests
                    self.publish(old)
                    tiles = [self.tile_answer(f"{WS}:{name}", image) for _ in range(2)]
                    self.publish(new, replace=True)
                    self.assertEqual(len(self.said()), 2)
                    tiles.append(self.tile_answer(f"{WS}:{name}", image))
                    self.assertEqual(
                        [
                            tile.headers["geowebcache-cache-result"]
                            for tile in tiles[1:]
                        ],
                        ["HIT", "MISS"],
                    )
                    self.assertNotEqual(tiles[2].content, tiles[0].content)
                    # GeoServer resets a raster's title: the form sent it again.
                    (resource,) = self.get(
                        f"workspaces/{WS}/{path.format(name)}"
                    ).values()
                    self.assertEqual(resource["title"], title)

    @needs_shared_files
    def test_66_a_field_name_wfs_cannot_write_is_named(self):
        for field, refused in (("Pop 2020", True), ("Pop_é", False)):
            with self.subTest(field):
                self.banners.clear()
                self.publish(box_layer(-90, field), name="fields", replace=True)
                warnings = [text for level, text in self.banners if level != "ok"]
                self.assertEqual([field in text for text in warnings], [True] * refused)
                answer = requests.get(
                    f"{URL}/wfs",
                    params={
                        "service": "WFS",
                        "version": "2.0.0",
                        "request": "GetFeature",
                        "typeNames": f"{WS}:fields",
                    },
                    auth=AUTH,
                    timeout=60,
                )
                self.assertEqual("ExceptionReport" in answer.text, refused, answer.text)

    @needs_shared_files
    def test_67_publish_two_layers_with_replace(self):
        """The one GeoServer has keeps its title, the new one brings its own."""
        path = f"workspaces/{WS}/datastores/{{0}}/featuretypes/{{0}}.json"
        self.rest(
            "put",
            path.format("Live_boxes"),
            json={"featureType": {"title": "Edited on the server"}},
        )
        layers = [box_layer(-180), box_layer(-90)]
        layers[1].setName("Live new boxes")
        QgsProject.instance().addMapLayers(layers)
        self.added_to_qgis.extend(layers)
        with answering({"workspace": WS, "with_style": False, "replace": True}):
            self.dlg._publish_layers(layers)
        self.assertIn("2 layer(s) published.", self.said())
        for name, title in (
            ("Live_boxes", "Edited on the server"),
            ("Live_new_boxes", "Live new boxes"),
        ):
            answer = self.get(path.format(name))["featureType"]
            self.assertEqual(answer["title"], title)

    # -- Server --------------------------------------------------------------

    def test_70_edit_the_contact(self):
        before = self.get("settings/contact.json")["contact"]
        with answering({"city": "Live City"}):
            self.dlg._show_server_section(self.row("Server", "Contact", workspace=None))
        self.assertEqual(self.said(), ["'Contact' saved."])
        after = self.get("settings/contact.json")["contact"]
        self.assertEqual(after["addressCity"], "Live City")
        # GeoServer replaces the contact on a PUT: the rest must have been sent.
        unchanged = {k: v for k, v in before.items() if k != "addressCity"}
        self.assertEqual({k: after.get(k) for k in unchanged}, unchanged)

    def test_71_edit_the_logging(self):
        before = self.get("logging.json")["logging"]
        with answering({"level": "VERBOSE_LOGGING"}):
            self.dlg._show_server_section(self.row("Server", "Logging", workspace=None))
        self.assertEqual(self.said(), ["'Logging' saved."])
        after = self.get("logging.json")["logging"]
        self.assertEqual(after, dict(before, level="VERBOSE_LOGGING"))

    # -- Deletes, in the order the references allow --------------------------

    def test_90_delete_the_layer_group(self):
        self.dlg._delete_selected_layer_groups([self.row("Layer Groups", "live_group")])
        self.assertEqual(len(self.said()), 1)
        self.assertTrue(self.gone(f"workspaces/{WS}/layergroups/live_group.json"))

    def test_91_delete_the_layers(self):
        rows = [
            self.row("Layers", "archsites"),
            self.row("Layers", "dem_layer"),
            self.row("Layers", "live_view"),
        ]
        self.dlg._delete_selected_layers(rows)
        self.assertEqual(len(self.said()), 1)
        self.assertTrue(self.gone(f"layers/{LAYER}.json"))
        self.assertTrue(self.gone(f"layers/{VIEW}.json"))
        self.assertTrue(self.gone(f"layers/{WS}:dem_layer.json"))

    def test_92_delete_the_styles(self):
        rows = [self.row("Styles", "live_blue"), self.row("Styles", "live_copy")]
        self.dlg._delete_selected_styles(rows)
        self.assertEqual(len(self.said()), 1)
        self.assertTrue(self.gone(f"workspaces/{WS}/styles/live_blue.json"))
        self.assertTrue(self.gone(f"workspaces/{WS}/styles/live_copy.json"))

    def test_93_delete_the_stores(self):
        self.dlg._delete_selected_coverage_stores([self.row("Coverage Stores", "dem")])
        self.assertEqual(len(self.said()), 1)
        self.banners.clear()
        rows = [self.row("Datastores", "pg"), self.row("Datastores", "shapes")]
        self.dlg._delete_selected_datastores(rows)
        self.assertEqual(len(self.said()), 1)
        for path in ("coveragestores/dem", "datastores/pg", "datastores/shapes"):
            self.assertTrue(self.gone(f"workspaces/{WS}/{path}.json"))

    def test_94_delete_the_workspace(self):
        self.dlg._delete_selected_workspaces(
            [self.row("Workspaces", WS, workspace=None)]
        )
        self.assertEqual(self.said(), [f"Workspace '{WS}' deleted."])
        self.assertTrue(self.gone(f"workspaces/{WS}.json"))
