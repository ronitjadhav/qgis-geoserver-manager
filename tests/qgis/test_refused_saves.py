#! python3  # noqa E265

"""
A save that GeoServer refuses, or that a cut connection stops, gives the form back.

`FORMS` holds every form that saves, with what its reads answer, what is typed
and the method that sends it. `TestEveryForm` reads the code too: a new form
that is not in the table, or that closes on Save without `run()`, fails there.

Usage from the repo root folder:

.. code-block:: bash

    QT_QPA_PLATFORM=offscreen python -m unittest tests.qgis.test_refused_saves
"""

import ast
import sys
import tempfile
from collections import namedtuple
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from qgis.core import QgsProject, QgsRasterLayer
from qgis.gui import QgsFileWidget
from qgis.PyQt import sip
from qgis.PyQt.QtWidgets import QCheckBox, QDialog
from qgis.testing import start_app, unittest

from geoserver_manager import gui
from geoserver_manager.gui import tab_layers_publish, tab_styles
from geoserver_manager.gui.dlg_resource_form import ResourceFormDialog
from geoserver_manager.gui.tab_coveragestores import MOSAIC_ZIP, QGIS_RASTER
from geoserver_manager.gui.tab_gwc import GwcTabMixin
from geoserver_manager.gui.tab_workspaces import OTHER_SERVICES
from geoserver_manager.toolbelt.rest import Abandoned, PartlySaved
from tests.qgis.sync_dialog import SyncDialog, refusal
from tests.qgis.test_sld import point_layer
from tests.qgis.test_tab_coveragestores import write_raster

start_app()

SLD = (
    '<StyledLayerDescriptor version="1.0.0"><NamedLayer><UserStyle>'
    "<Title>{}</Title></UserStyle></NamedLayer></StyledLayerDescriptor>"
)
GWC_XML = (
    "<GeoServerLayer><name>ne:roads</name><mimeFormats><string>image/png</string>"
    "</mimeFormats><gridSubsets><gridSubset><gridSetName>EPSG:4326</gridSetName>"
    "</gridSubset></gridSubsets></GeoServerLayer>"
)
STORE = {"name": "x", "type": "Shapefile", "workspace": {"name": "ne"}}
LAYER = {"name": "roads", "nativeName": "roads", "srs": "EPSG:4326", "title": "R"}
SQL, QGIS = tab_layers_publish._SOURCE_SQL, tab_layers_publish._SOURCE_QGIS

# opens: the method behind the button or the row. args: its arguments. read: what
# its reads answer. typed: what is typed before each of the two Saves. sent_by:
# the method that sends the save, or checks it before an upload.
Form = namedtuple("Form", "opens args read typed sent_by")


def twice(key, **others):
    """One value typed in a text field, another one before the second Save."""
    return [{**others, key: "typed_once"}, {key: "typed_twice"}]


FORMS = [
    Form("_add_workspace", (), None, twice("name"), "_save_workspace"),
    Form(
        "_show_workspace_info",
        (["ne"],),
        (
            {"name": "ne"},
            None,
            "",
            "http://ne",
            dict.fromkeys(OTHER_SERVICES, (None, {})),
            {},
        ),
        twice("wms_title", wms_own=True),
        "_save_workspace_and_wms",
    ),
    Form(
        "_add_datastore",
        (),
        ["ne"],
        twice("name", pg_host="h", pg_db="d", pg_user="u", pg_password="p"),
        "_create_datastore_from_values",
    ),
    Form(
        "_show_datastore_info",
        (["x", "ne", "Shapefile"],),
        {**STORE, "connectionParameters": {"entry": {"url": "file:x"}}},
        twice("description"),
        "_save_datastore_edit",
    ),
    Form(
        "_add_coverage_store",
        (),
        ["ne"],
        twice("url", name="dem"),
        "_create_coverage_store_from_values",
    ),
    Form(
        "_add_coverage_store",
        (),
        ["ne"],
        twice("name", type=MOSAIC_ZIP, zip="/mosaic.zip"),
        "_refuse_existing_store",
    ),
    Form(
        "_add_coverage_store",
        (),
        ["ne"],
        twice("title", type=QGIS_RASTER, name="dem"),
        "_publish_qgis_raster",
    ),
    Form(
        "_show_coverage_store_info",
        (["x", "ne"],),
        ({**STORE, "type": "GeoTIFF", "url": "file:x"}, []),
        twice("description"),
        "_save_coverage_store",
    ),
    Form("_publish_coverage", (["x", "ne"],), ["dem"], twice("title"), "_created"),
    Form(
        "_add_cascaded_store",
        (),
        ["ne"],
        twice("user", name="far", capabilities_url="http://far"),
        "_create_cascaded_store_from_values",
    ),
    Form(
        "_show_cascaded_store_info",
        (["far", "ne", "WMS"],),
        ({"name": "far", "capabilitiesURL": "http://far"}, []),
        twice("user"),
        "_put_cascaded_store",
    ),
    Form(
        "_publish_cascaded_layer",
        (["far", "ne", "WMS"],),
        ["topp:states"],
        twice("name"),
        "_create_cascaded_layer",
    ),
    Form(
        "_show_layer_info",
        (["roads", "ne", "VECTOR", "pg"],),
        LAYER,
        twice("abstract"),
        "_save_layer",
    ),
    Form(
        "_set_layer_style",
        (["roads", "ne", "VECTOR"],),
        (["line", "typed_once", "typed_twice"], ("line", [])),
        [{"others": [["typed_once"]]}, {"others": [["typed_twice"]]}],
        "_put_layer",
    ),
    Form(
        "_style_from_qgis",
        (["towns", "ne", "VECTOR"],),
        None,
        twice("style"),
        "_push_qgis_style",
    ),
    Form(
        "_add_layer_group",
        (),
        (["ne"], ["ne:roads"], [], ["line"]),
        twice("abstract", name="all", layers=[["ne:roads", ""]]),
        "_create_layer_group_from_values",
    ),
    Form(
        "_show_layer_group_info",
        (["all", "ne"],),
        ({"name": "all", "mode": "SINGLE"}, ["ne:roads"], [], ["line"]),
        twice("abstract", layers=[["ne:roads", ""]]),
        "_save_layer_group",
    ),
    Form(
        "_add_style",
        (),
        ["ne"],
        [
            {"name": "red", "sld": SLD.format("typed_once")},
            {"sld": SLD.format("typed_twice")},
        ],
        "_create_style_from_values",
    ),
    Form(
        "_add_style",
        (),
        ["ne"],
        twice("name", source=tab_styles._SOURCE_QGIS),
        "_create_style_from_values",
    ),
    Form(
        "_show_style_info",
        (["red", "ne"],),
        ({"filename": "red.sld"}, "sld", SLD.format("stored")),
        [{"body": SLD.format("typed_once")}, {"body": SLD.format("typed_twice")}],
        "_save_style_body",
    ),
    Form(
        "_copy_style",
        (["red", "ne"],),
        (["ne"], ({}, "sld", SLD.encode())),
        twice("name"),
        "_copy_style_to",
    ),
    Form(
        "_add_gwc_layer",
        (),
        (["ne:roads"], ["EPSG:4326", "EPSG:900913"]),
        [{"filters": "<typed_once/>"}, {"filters": "<typed_twice/>"}],
        "_create_gwc_layer_from_values",
    ),
    Form(
        "_show_gwc_layer_info",
        (["ne:roads"],),
        (GWC_XML, ["EPSG:4326", "EPSG:900913"]),
        [{"filters": "<typed_once/>"}, {"filters": "<typed_twice/>"}],
        "_save_gwc_layer",
    ),
    Form(
        "_seed_gwc_layer",
        (["ne:roads"],),
        (GwcTabMixin._gwc_form_values(GWC_XML), {"EPSG:4326": "EPSG:4326"}),
        [
            {"parameters": {"STYLES": "typed_once"}},
            {"parameters": {"STYLES": "typed_twice"}},
        ],
        "_raw_rest",
    ),
    Form("_add_gridset", (), None, twice("name", epsg="2056"), "_put_gridset"),
    Form(
        "_show_server_section",
        (["Contact"],),
        {},
        twice("city"),
        "_save_server_section",
    ),
    Form("_publish_layer", (), ["ne"], twice("title", epsg="4326"), "_publish_table"),
    Form(
        "_publish_layer",
        (),
        ["ne"],
        twice("sql", source=SQL, view_name="view", epsg="4326"),
        "_publish_sql_view",
    ),
    Form(
        "_publish_layer",
        (),
        ["ne"],
        twice("title", source=QGIS, name="towns"),
        "_publish_qgis_layer",
    ),
]

# These close on their button: one or two choices, and most send nothing. A batch
# reports each of its layers.
CHOICES = {
    "_target",
    "apply_style",
    "_apply_style_to_qgis",
    "_add_layer_to_qgis",
    "_reload_or_reset_catalog",
    "_publish_layers",
}
# In test_layer_tree: QGIS's own menu opens it.
ELSEWHERE = {"push_style"}


def fill(form, values):
    for key, value in values.items():
        widget = form.get_widget(key)
        if isinstance(widget, QCheckBox):
            widget.setChecked(value)
        elif isinstance(widget, QgsFileWidget):
            widget.setFilePath(value)
        else:
            form.set_values({key: value})


class TestEveryForm(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        raster = str(write_raster(Path(folder.name) / "dem.tif"))
        QgsProject.instance().addMapLayers(
            [point_layer("towns"), QgsRasterLayer(raster, "dem")]
        )
        self.addCleanup(QgsProject.instance().removeAllMapLayers)

    def save(self, form, *answers, saves=1, uploading=False):
        """Open the form, type and press Save `saves` times, then give up.

        :param answers: how each save ends: an error to raise, or None.
        :return: each showing of the form, and what each save sent.
        """
        dlg = SyncDialog()
        shown, sent, self.said = [], [], []
        dlg.show_error_message = dlg.show_warning_message = self.said.append
        dlg.show_success_message = lambda text: self.said.append("saved")
        dlg.log = lambda *args, **kwargs: None
        after = ("_load_", "_warn_if_", "_reload_", "_show_seed_", "_upload_file")
        for name in dir(type(dlg)):
            if name.startswith(after):
                setattr(dlg, name, lambda *args, **kwargs: None)
        # What the form reads to open; the real _fetch once it is given a form.
        fetch = dlg._fetch
        dlg._fetch = lambda *args, form=None, **kwargs: (
            fetch(*args, form=form, **kwargs) if form else read
        )
        read = form.read
        dlg._form_check = lambda check: None
        dlg._datastore_names = lambda workspace: ["pg"]
        dlg._available_tables = lambda *args: ["roads"]
        dlg._upload = object() if uploading else None
        dlg.gs = MagicMock()
        dlg.gs.create_coverage = lambda *args, **kwargs: (
            dlg._created(args, kwargs),
            201,
        )
        answers = list(answers)

        def send(*args, **kwargs):
            sent.append(
                repr([getattr(arg, "__dict__", arg) for arg in args]) + repr(kwargs)
            )
            answer = answers.pop(0)
            if answer is not None:
                raise answer
            # Two of them answer with a warning to show, the others with success.
            return None if form.sent_by.startswith("_save_workspace") else True

        setattr(dlg, form.sent_by, send)
        test = self

        class Typing(ResourceFormDialog):
            def exec(inner):
                now = SimpleNamespace(values=inner.get_values(), said=refusal(inner))
                shown.append(now)
                if len(shown) > saves:
                    return QDialog.DialogCode.Rejected
                fill(inner, form.typed[len(shown) - 1])
                now.left = inner.get_values()
                inner.setResult(QDialog.DialogCode.Rejected)
                inner._on_accept()
                test.assertTrue(inner.result(), refusal(inner))
                return inner.result()

        with ExitStack() as stack:
            for name, module in sorted(sys.modules.items()):
                if name.startswith("geoserver_manager.gui.tab_"):
                    stack.enter_context(
                        patch.object(module, "ResourceFormDialog", Typing)
                    )
            getattr(dlg, form.opens)(*form.args)
        sip.delete(dlg)  # its layer pickers listen to the project
        return shown, sent

    def test_a_refused_save_gives_the_form_back_with_the_reason(self):
        for form in FORMS:
            with self.subTest(form=form.opens, sent_by=form.sent_by):
                error = RuntimeError("HTTP 500: no space left on device")
                shown, sent = self.save(form, error)
                self.assertEqual(len(shown), 2, f"the form is gone: {self.said}")
                self.assertIn("typed_once", sent[0])
                self.assertEqual(shown[1].values, shown[0].left)
                self.assertIn("no space left on device", shown[1].said)
                self.assertEqual(self.said, [])  # the form would hide it

    def test_the_next_save_sends_what_the_form_holds_by_then(self):
        for form in FORMS:
            with self.subTest(form=form.opens, sent_by=form.sent_by):
                shown, sent = self.save(form, RuntimeError("no"), None, saves=2)
                self.assertEqual(len(shown), 2)  # it landed: the form is done
                self.assertIn("typed_twice", sent[1])
                self.assertNotIn("typed_once", sent[1])
                if form.sent_by != "_publish_qgis_layer":  # its task says so
                    self.assertEqual(self.said[:1], ["saved"][: len(self.said)])

    def test_a_wait_stopped_before_anything_is_sent_gives_the_form_back(self):
        for form in FORMS:
            with self.subTest(form=form.opens, sent_by=form.sent_by):
                shown, _sent = self.save(form, Abandoned())
                self.assertEqual(len(shown), 2)
                self.assertEqual(shown[1].values, shown[0].left)
                self.assertEqual(self.said, [])

    def test_a_save_that_lands_or_can_still_land_ends_the_form(self):
        for form in FORMS:
            for end in (None, PartlySaved("half of it"), Abandoned(write=True)):
                with self.subTest(form=form.opens, sent_by=form.sent_by, end=end):
                    shown, _sent = self.save(form, end)
                    self.assertEqual(len(shown), 1)

    def test_an_upload_that_has_to_wait_for_another_gives_the_form_back(self):
        uploads = (
            "_refuse_existing_store",
            "_publish_qgis_raster",
            "_publish_qgis_layer",
        )
        for form in FORMS:
            if form.sent_by in uploads:
                with self.subTest(sent_by=form.sent_by):
                    shown, sent = self.save(form, uploading=True)
                    self.assertEqual(sent, [])
                    self.assertEqual(shown[1].values, shown[0].left)
                    self.assertIn("already running", shown[1].said)

    def test_no_form_is_missing_in_the_table(self):
        saving, others = set(), set()
        for path in Path(gui.__file__).parent.glob("*.py"):
            for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(function, ast.FunctionDef):
                    continue
                code = ast.unparse(function)
                if "= ResourceFormDialog(" not in code:
                    continue
                if ".run(self." in code:
                    saving.add(function.name)
                elif "hide_save_button()" not in code:  # not a view
                    others.add(function.name)
        self.assertEqual(saving, {form.opens for form in FORMS} | ELSEWHERE)
        self.assertEqual(others, CHOICES)
