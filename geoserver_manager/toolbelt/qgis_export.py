#! python3  # noqa: E265

"""
Turning a QGIS layer into something GeoServer can ingest: a name it can carry,
a GeoPackage for a vector layer, a GeoTIFF for a raster.

`geoserver_name` imports nothing from QGIS, so the naming rules (the part that
is easy to get subtly wrong) are tested in an interpreter without QGIS, like
the CI unit job. The export functions take their copy of a live layer, so they
are called on the GUI thread (invariant 9 in docs/development/invariants.md).
"""

import re
import unicodedata

# It only parses a field's name, and expat refuses entity expansion.
import xml.etree.ElementTree as ElementTree  # nosec B405

# A published layer's name ends up in XML element positions (a WFS type name is
# an XML NCName) and in URLs, so only these characters are safe.
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
_RUNS = re.compile(r"_{2,}")


def geoserver_name(text, fallback="layer"):
    """A GeoServer-safe name derived from `text`, a QGIS layer name, usually.

    Accents are folded ("Rivière" → "Riviere"), anything else outside
    [A-Za-z0-9_.-] becomes an underscore, and runs of underscores collapse.
    Separators at either end go, so "  Roads (2024) " is "Roads_2024" rather
    than "_Roads_2024_", except a leading underscore the caller actually
    typed, which is kept. A name left starting with a digit gets one
    underscore in front: an NCName may start with an underscore, so the digit
    does not have to be thrown away. `fallback` stands for a name of which
    nothing is left, such as "道路".
    """
    text = text or ""
    folded = "".join(
        char
        for char in unicodedata.normalize("NFD", text)
        if unicodedata.category(char) != "Mn"
    )
    cleaned = _RUNS.sub("_", _UNSAFE.sub("_", folded)).strip("_-.")
    if not cleaned:
        return fallback
    if text.startswith("_"):
        cleaned = f"_{cleaned}"
    elif cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned


def wfs_refused_names(names):
    """The field names GeoServer cannot write as an XML element, as WFS does.

    One of them makes every GML answer of the layer an exception (measured on
    2.28.5 and 3.0.2): "Pop 2020", "2020", "100%", "km²". "é_accent" is fine.
    A parser, as its table of letters is GeoServer's; a regex's is wider.
    """

    def allowed(name):
        try:
            return ElementTree.fromstring(f"<{name}/>").tag == name  # nosec B314
        except ElementTree.ParseError:
            return False

    return [name for name in names if not allowed(name)]


def require_crs(layer):
    """Refuse, before any request, a layer GeoServer could not declare an SRS for.

    Raises ValueError with the sentence the forms show. Both publish paths
    call it first, so a vector and a raster without a CRS get the same answer.
    """
    if not layer.crs().isValid():
        from qgis.PyQt.QtCore import QCoreApplication

        raise ValueError(
            QCoreApplication.translate(
                "QgisExport", "'{}' has no CRS. Set one in its layer properties first."
            ).format(layer.name())
        )


def reprojection_target(layer):
    """The CRS to write the layer in for GeoServer, or None when its own will do.

    GeoServer declares a layer's SRS by EPSG code; a CRS without one (a custom
    or user-defined CRS, `USER:100001`) would be published as UNKNOWN and the
    layer would not render in any client. EPSG:4326 is the code every
    GeoServer knows. Vectors are reprojected on export
    (`export_to_geopackage(..., target_crs=…)`); a raster is uploaded as it
    is, so its caller refuses instead.
    """
    from qgis.core import QgsCoordinateReferenceSystem

    if layer.crs().authid().upper().startswith("EPSG:"):
        return None
    return QgsCoordinateReferenceSystem("EPSG:4326")


def _write(task, parent):
    """Run one of QGIS's writer tasks; return its reason when it cannot write.

    The task took its copy of the layer when it was built, and writes in a
    worker, so QGIS stays alive. After 0.3 s a box shows the progress and a
    Cancel, which raises Abandoned. The box is application-modal, and no input
    is taken while it is not on screen: nothing can change or remove the
    layer, or start a second export, before the file is written.
    """
    from qgis.core import QgsApplication
    from qgis.PyQt import sip
    from qgis.PyQt.QtCore import QCoreApplication, QEventLoop, Qt, QTimer
    from qgis.PyQt.QtWidgets import QProgressDialog

    from geoserver_manager.__about__ import __title__
    from geoserver_manager.toolbelt.rest import Abandoned

    outcome, loop = [], QEventLoop()
    no_input = QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents

    def ended(error=None, reason=""):
        # Asked here: QGIS deletes the task soon after.
        outcome.extend((task.isCanceled(), reason or error))
        loop.quit()

    def progress(percent):
        if sip.isdeleted(box):  # the plugin was unloaded
            task.cancel()
        elif not box.wasCanceled():
            box.setValue(int(percent))

    label = QCoreApplication.translate("QgisExport", "Exporting…")
    task.setDescription(label)  # else QGIS names the temporary file
    task.writeComplete.connect(lambda _path: ended())
    task.errorOccurred.connect(ended)
    QgsApplication.taskManager().addTask(task)
    QTimer.singleShot(300, loop.quit)
    loop.exec(no_input)
    if not outcome:
        box = QProgressDialog(parent)
        box.setWindowTitle(__title__)
        box.setLabelText(label)
        box.setWindowModality(Qt.WindowModality.ApplicationModal)
        box.setMinimumDuration(0)
        box.setAutoReset(False)  # else it goes at 100, before the file is closed
        box.canceled.connect(task.cancel)
        box.canceled.connect(loop.quit)
        task.progressChanged.connect(progress)
        box.show()
        loop.exec()
        if not outcome:  # cancelled: the writer stops in a moment
            loop.exec(no_input)
        if sip.isdeleted(box):  # its file was ready first: nobody can use it
            raise Abandoned
        box.hide()
        box.deleteLater()
    if not outcome or outcome[0]:
        raise Abandoned
    return outcome[1]


def export_to_geopackage(layer, path, table_name, target_crs=None, parent=None):
    """Write one QGIS vector layer into a single-table GeoPackage.

    GUI thread only. The table name becomes the published layer's name, because
    GeoServer configures a feature type per table when the file is uploaded.
    With `target_crs` the geometries are reprojected on the way and the table
    is written in that CRS. `parent` is the window the progress box belongs
    to. Raises RuntimeError with QGIS's own message when the write fails, and
    Abandoned on Cancel.
    """
    from qgis.core import (
        QgsCoordinateTransform,
        QgsCoordinateTransformContext,
        QgsVectorFileWriter,
        QgsVectorFileWriterTask,
    )

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = table_name
    options.actionOnExistingFile = (
        QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
    )
    if target_crs is not None and target_crs != layer.crs():
        options.ct = QgsCoordinateTransform(
            layer.crs(), target_crs, QgsCoordinateTransformContext()
        )
    failure = _write(QgsVectorFileWriterTask(layer, str(path), options), parent)
    if failure is not None and layer.fields().lookupField("fid") != -1:
        # GeoPackage's key is called "fid" too, and takes no text and no repeats
        # (a merge, a new feature). Under another name, the field stays as it is.
        options.layerOptions = ["FID=gsm_fid"]
        failure = _write(QgsVectorFileWriterTask(layer, str(path), options), parent)
    if failure is not None:
        from qgis.PyQt.QtCore import QCoreApplication

        raise RuntimeError(
            QCoreApplication.translate(
                "QgisExport", "QGIS could not write '{}' as a GeoPackage: {}"
            ).format(layer.name(), failure)
        )
    return path


def local_geotiff_path(layer):
    """The layer's own file when it is a plain local GeoTIFF, else None.

    Such a file is uploaded as it is: re-encoding costs time and, without the
    source's compression and overviews, often space. A subdataset, a remote
    /vsicurl/ file or a layer whose CRS was overridden in QGIS is not "the file
    as it is", so those go through export_to_geotiff. So does a file that QGIS
    places by another one beside it (.aux.xml, .tfw): GeoServer gets the .tif
    alone, and refused it with a bare 500 or published it somewhere else.
    """
    from pathlib import Path

    from qgis.core import QgsProviderRegistry

    if layer.providerType() != "gdal":
        return None
    parts = QgsProviderRegistry.instance().decodeUri("gdal", layer.source())
    # A subdataset or an open option stays inside "path" (NETCDF:"a.nc":var,
    # a.tif|option=…), so the suffix check turns those down as well.
    path = Path(str(parts.get("path") or layer.source()))
    if path.suffix.lower() not in (".tif", ".tiff") or not path.is_file():
        return None
    alone = QgsProviderRegistry.instance().createProvider(
        "gdal", f"{path}|option:GEOREF_SOURCES=INTERNAL"
    )
    if alone.crs() != layer.crs() or alone.extent() != layer.extent():
        return None
    return path


def export_to_geotiff(layer, path, parent=None):
    """Write a QGIS raster layer as a tiled, DEFLATE-compressed GeoTIFF.

    GUI thread only. The grid is the provider's own (no resampling), and the
    CRS is the layer's: a CRS override set in QGIS is written into the file,
    which is what an override means, without reprojecting the pixels
    (measured). `parent` is the window the progress box belongs to. Raises
    RuntimeError when QGIS cannot write it, and Abandoned on Cancel.
    """
    from qgis.core import (
        QgsCoordinateTransformContext,
        QgsRasterFileWriter,
        QgsRasterFileWriterTask,
        QgsRasterPipe,
    )
    from qgis.PyQt.QtCore import QCoreApplication

    provider = layer.dataProvider()
    pipe = QgsRasterPipe()
    if not pipe.set(provider.clone()):
        raise RuntimeError(
            QCoreApplication.translate(
                "QgisExport", "QGIS could not read '{}' for export."
            ).format(layer.name())
        )
    writer = QgsRasterFileWriter(str(path))
    writer.setOutputFormat("GTiff")
    # setCreateOptions is deprecated in favour of setCreationOptions, which
    # QGIS 3.40 does not have yet.
    set_options = getattr(writer, "setCreationOptions", None) or writer.setCreateOptions
    set_options(["COMPRESS=DEFLATE", "TILED=YES", "NUM_THREADS=ALL_CPUS"])
    task = QgsRasterFileWriterTask(
        writer,
        pipe,
        provider.xSize(),
        provider.ySize(),
        provider.extent(),
        layer.crs(),
        QgsCoordinateTransformContext(),
    )
    failure = _write(task, parent)
    if failure is not None:
        raise RuntimeError(
            QCoreApplication.translate(
                "QgisExport", "QGIS could not write '{}' as a GeoTIFF ({})."
            ).format(layer.name(), failure)
        )
    return path
