#! python3  # noqa E265

"""
Publishing up to the upload: which CRS is refused or reprojected, and the
GeoPackage written while QGIS goes on.

Usage from the repo root folder:

.. code-block:: bash

    QT_QPA_PLATFORM=offscreen python -m unittest tests.qgis.test_qgis_export
"""

import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsRasterFileWriterTask,
    QgsVectorFileWriterTask,
    QgsVectorLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import QApplication, QProgressDialog, QPushButton, QWidget
from qgis.testing import start_app, unittest

from geoserver_manager.toolbelt.qgis_export import (
    export_to_geopackage,
    reprojection_target,
    require_crs,
)
from geoserver_manager.toolbelt.rest import Abandoned

start_app()


def point_layer(crs="EPSG:4326", x=10.0, y=20.0):
    layer = QgsVectorLayer(f"Point?crs={crs}", "spot", "memory")
    feature = QgsFeature()
    feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
    layer.dataProvider().addFeatures([feature])
    return layer


def events_during(action):
    """How often QGIS's event loop turned while action() ran: 0 is a freeze."""
    turns = []
    timer = QTimer()
    timer.timeout.connect(lambda: turns.append(1))
    timer.start(0)
    action()
    timer.stop()
    return len(turns)


def on_the_box(test, act):
    """Make every export last until it is cancelled; act(box) once its box shows.
    Returns a list that gets an entry when a writer has closed its file."""
    closed = []

    def endless(task):
        steps = 0
        while not task.isCanceled() and steps < 1000:  # 10 s
            steps += 1
            task.setProgress(steps % 100)
            time.sleep(0.01)
        time.sleep(0.05)
        closed.append(task)
        return False

    for kind in (QgsVectorFileWriterTask, QgsRasterFileWriterTask):
        name = kind.__name__
        patcher = patch(f"qgis.core.{name}", type(name, (kind,), {"run": endless}))
        patcher.start()
        test.addCleanup(patcher.stop)

    def look():
        box = QApplication.activeModalWidget()
        if isinstance(box, QProgressDialog):
            timer.stop()
            act(box)

    timer = QTimer()
    timer.timeout.connect(look)
    timer.start(10)
    test.addCleanup(timer.stop)
    return closed


def press_cancel(box):
    box.findChild(QPushButton).click()


CUSTOM = QgsCoordinateReferenceSystem.fromProj(
    "+proj=tmerc +lat_0=0 +lon_0=9 +k=1 +x_0=500000 +y_0=0 +ellps=WGS84 +units=m +no_defs"
)


class TestRequireCrs(unittest.TestCase):
    def test_a_layer_without_a_crs_is_refused_by_name_one_with_passes(self):
        layer = QgsVectorLayer("Point", "orphan", "memory")
        layer.setCrs(QgsCoordinateReferenceSystem())  # a memory layer gets a default
        self.assertFalse(layer.crs().isValid())
        with self.assertRaises(ValueError) as caught:
            require_crs(layer)
        self.assertIn("orphan", str(caught.exception))
        self.assertIn("CRS", str(caught.exception))
        self.assertIsNone(require_crs(point_layer()))


class TestReprojectionTarget(unittest.TestCase):
    def test_an_epsg_crs_needs_nothing(self):
        self.assertIsNone(reprojection_target(point_layer("EPSG:2056")))

    def test_a_crs_without_an_epsg_code_goes_to_4326(self):
        layer = point_layer()
        layer.setCrs(CUSTOM)
        self.assertFalse(layer.crs().authid().startswith("EPSG:"))
        self.assertEqual(reprojection_target(layer).authid(), "EPSG:4326")


class TestExportToGeopackage(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="gsm_test_"))

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def written(self, path, table):
        layer = QgsVectorLayer(f"{path}|layername={table}", table, "ogr")
        self.assertTrue(layer.isValid())
        point = next(layer.getFeatures()).geometry().asPoint()
        return layer.crs().authid(), point

    def test_the_table_is_named_as_asked_and_keeps_the_crs_features_and_fields(self):
        layer = QgsVectorLayer(
            "Point?crs=EPSG:4326&field=kind:string", "towns  weird name", "memory"
        )
        for kind, x in (("city", 10.0), ("village", 11.0)):
            feature = QgsFeature(layer.fields())
            feature.setAttributes([kind])
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, 20.0)))
            layer.dataProvider().addFeature(feature)
        path = export_to_geopackage(layer, self.folder / "a.gpkg", "towns")
        authid, point = self.written(path, "towns")  # the asked-for table name
        self.assertEqual(authid, "EPSG:4326")
        self.assertAlmostEqual(point.x(), 10.0, places=6)
        written = QgsVectorLayer(f"{path}|layername=towns", "check", "ogr")
        self.assertEqual(written.featureCount(), 2)
        self.assertIn("kind", written.fields().names())

    def test_an_unwritable_path_is_a_runtime_error_with_qgis_words(self):
        layer = point_layer()
        layer.setName("towns")
        with self.assertRaises(RuntimeError) as caught:
            export_to_geopackage(layer, self.folder / "no" / "such" / "dir.gpkg", "t")
        self.assertIn("towns", str(caught.exception))

    def test_a_target_crs_reprojects_the_geometries_and_the_table(self):
        path = export_to_geopackage(
            point_layer(),
            self.folder / "b.gpkg",
            "spot",
            target_crs=QgsCoordinateReferenceSystem("EPSG:3857"),
        )
        authid, point = self.written(path, "spot")
        self.assertEqual(authid, "EPSG:3857")
        # lon 10, lat 20 in Web Mercator
        self.assertAlmostEqual(point.x(), 1113194.91, places=1)
        self.assertAlmostEqual(point.y(), 2273030.93, places=1)

    def with_fid(self, kind, values):
        """Export a layer whose field "fid" holds these values; read the table."""
        layer = QgsVectorLayer(f"Point?crs=EPSG:4326&field=fid:{kind}", "m", "memory")
        for value in values:
            feature = QgsFeature(layer.fields())
            feature.setAttributes([value])
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(10.0, 20.0)))
            layer.dataProvider().addFeature(feature)
        path = export_to_geopackage(layer, self.folder / f"{kind}.gpkg", "m")
        written = QgsVectorLayer(f"{path}|layername=m", "check", "ogr")
        return (
            written.fields().names(),
            [feature["fid"] for feature in written.getFeatures()],
        )

    def test_a_fid_that_cannot_be_the_key_stays_an_ordinary_field(self):
        """GeoPackage's key is called "fid" too: a layer whose own fid repeats
        (a merge, a split, a new feature) or holds text was refused."""
        for kind, values in (("integer", [1, 1, 2]), ("string", ["a", "a", "b"])):
            with self.subTest(kind=kind):
                self.assertEqual(
                    self.with_fid(kind, values), (["gsm_fid", "fid"], values)
                )

    def test_a_fid_that_can_be_the_key_is_the_key(self):
        # The published features keep the ids they have in QGIS.
        self.assertEqual(self.with_fid("integer", [2, 5, 17]), (["fid"], [2, 5, 17]))


class TestWhileItWrites(unittest.TestCase):
    """A long export froze QGIS until the file was written, with no way out."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="gsm_test_"))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def export(self, **kwargs):
        return export_to_geopackage(
            point_layer(), self.folder / "a.gpkg", "a", **kwargs
        )

    def test_qgis_goes_on(self):
        self.assertGreater(events_during(self.export), 0)

    def test_cancel_on_the_box_ends_it(self):
        seen = []

        def cancel(box):
            seen.append((box.labelText(), box.windowModality()))
            press_cancel(box)

        closed = on_the_box(self, cancel)
        with self.assertRaises(Abandoned):
            self.export()
        self.assertEqual(len(closed), 1)  # the caller removes the folder now
        # Modal for all of QGIS: nothing can change the layer meanwhile.
        self.assertEqual(seen, [("Exporting…", Qt.WindowModality.ApplicationModal)])
        self.assertIsNone(QApplication.activeModalWidget())

    def test_it_ends_when_the_plugin_is_unloaded(self):
        # The box goes with the dialog, and nobody can cancel any more.
        dialog = QWidget()
        on_the_box(self, lambda box: sip.delete(dialog))
        with self.assertRaises(Abandoned):
            self.export(parent=dialog)

    def test_a_file_that_is_ready_after_an_unload_is_not_used(self):
        """Its upload began in a dialog that was gone, and the file stayed."""
        dialog, unloaded = QWidget(), threading.Event()

        def unload(_box):
            sip.delete(dialog)
            unloaded.set()

        on_the_box(self, unload)
        with (
            patch("qgis.core.QgsVectorFileWriterTask.run", lambda _: unloaded.wait(5)),
            self.assertRaises(Abandoned),
        ):
            self.export(parent=dialog)


if __name__ == "__main__":
    unittest.main()
