"""What the QGIS suite needs first, under pytest and unittest alike.

The bundled wheels go on sys.path, and the project frees old dialogs.
"""

import sys

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QCoreApplication, QEvent
from qgis.testing import start_app

from geoserver_manager.toolbelt.dependencies import BUNDLED_WHLS

for _whl in BUNDLED_WHLS:
    if str(_whl) not in sys.path:
        sys.path.insert(0, str(_whl))

start_app()


def free_old_dialogs(*_layers):
    """Runs before a layer picker hears of a change of the project.

    The garbage collector can run in a worker thread. The dialog of an earlier
    test then loses its Python side, and its Qt side waits for an event loop,
    which no test runs. Its picker called a function that was gone, and that
    ended the process.
    """
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


QgsProject.instance().layersAdded.connect(free_old_dialogs)
QgsProject.instance().layersWillBeRemoved.connect(free_old_dialogs)
