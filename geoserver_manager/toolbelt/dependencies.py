#! python3  # noqa: E265

"""
Dependency management module.
Ensures geoservercloud and its deps are available in the QGIS Python env.

QGIS's Python often does not include system site-packages, so transitive
dependencies like xmltodict may be missing. We bundle all required WHL
files in extras/ and add them to sys.path at plugin startup.
"""

# standard
import importlib
import logging
import sys
import threading
import time
from functools import wraps
from types import SimpleNamespace

# PyQGIS
from qgis.core import Qgis
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QMessageBox

# project
from geoserver_manager.__about__ import DIR_PLUGIN_ROOT
from geoserver_manager.toolbelt.log_handler import PlgLogger

# All bundled WHLs. Order matters: deps first, then geoservercloud
#
# The geoservercloud wheel is the upstream one with its geoserver_acceptance_tests
# package removed (15.3 MB of test fixtures, none of it imported): 16 MB -> 49 KB.
# When bumping the version, strip the fresh wheel the same way, e.g.
#   zip -d geoservercloud-<v>-py3-none-any.whl 'geoserver_acceptance_tests/*'
# and drop the matching lines from its dist-info/RECORD.
EXTRAS_DIR = DIR_PLUGIN_ROOT / "extras"
BUNDLED_WHLS = [
    EXTRAS_DIR / "xmltodict-1.0.4-py3-none-any.whl",
    EXTRAS_DIR / "geoservercloud-0.8.14-py3-none-any.whl",
]
# The version the plugin is written against. Its raw-REST workarounds ride on
# library internals, so a different version in the QGIS profile is worth a
# loud warning even when the import works.
GSC_REQUIRED = "0.8.14"


def _report_resolved_version(logger) -> None:
    """Log which geoservercloud was imported, and warn if it is not the pin."""
    import importlib.metadata

    import geoservercloud

    try:
        version = importlib.metadata.version("geoservercloud")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    origin = getattr(geoservercloud, "__file__", "?")
    if version == GSC_REQUIRED:
        logger(
            f"geoservercloud {version} from {origin}", log_level=Qgis.MessageLevel.Info
        )
    else:
        logger(
            f"geoservercloud {version} from {origin}. The plugin is tested with "
            f"{GSC_REQUIRED}; workspace/datastore workarounds may misbehave.",
            log_level=Qgis.MessageLevel.Warning,
            push=True,
        )


def _add_whls_to_path(logger=None):
    """Add all bundled WHLs to sys.path if not already present."""
    for whl in BUNDLED_WHLS:
        whl_str = str(whl)
        if not whl.exists():
            if logger:
                logger(
                    f"Bundled WHL not found: {whl}",
                    log_level=Qgis.MessageLevel.Warning,
                )
            continue
        if whl_str not in sys.path:
            sys.path.insert(0, whl_str)
            if logger:
                logger(
                    f"Added to sys.path: {whl.name}",
                    log_level=Qgis.MessageLevel.Info,
                )


def _try_import(logger=None) -> bool:
    """Invalidate import caches and try importing geoservercloud."""
    importlib.invalidate_caches()
    try:
        import geoservercloud  # noqa: F401

        return True
    except Exception as e:
        if logger:
            import traceback

            tb = traceback.format_exc()
            logger(
                f"geoservercloud import error: {e}\nTraceback:\n{tb}",
                log_level=Qgis.MessageLevel.Warning,
            )
        return False


def widen_json_errors():
    """Let the library read a text answer when requests uses simplejson.

    TODO(#1): restservice catches json.JSONDecodeError only. With simplejson
    installed (OSGeo4W's qgis-full-free set has it) requests raises a subclass
    of simplejson's instead, and a 404's text answer escaped every read, so no
    Add form could tell a free name from a taken one. Measured on 2.28.5.
    """
    import json

    import requests
    from geoservercloud.services import restservice

    restservice.JSONDecodeError = (
        json.JSONDecodeError,
        requests.exceptions.JSONDecodeError,
    )


def quote_plus_signs():
    """Quote a plus sign in the paths the library requests.

    TODO(#1): its path builders take a name as it is (row 50), and GeoServer
    reads "+" in a path as a space. Deleting the coverage store "a+b" deleted
    "a b" (measured on 2.28.5). Other signs are quoted by `requests`, or
    refused by `_addressable`. GeoServer Cloud refuses every path with a "%"
    (400 on 3.0.2, 500 on 2.28.6), so a space goes there as the "+" it reads.
    """
    from geoservercloud.services.restclient import RestClient

    def quoted(send):
        send = getattr(send, "__wrapped__", send)  # a plugin reload runs this again

        @wraps(send)
        def send_quoted(client, path, *args, **kwargs):
            path = path.replace("+", "%2B")
            if getattr(client, "cloud", False):
                path = path.replace("%20", "+").replace(" ", "+")
            return send(client, path, *args, **kwargs)

        return send_quoted

    for verb in ("get", "post", "put", "delete"):
        setattr(RestClient, verb, quoted(getattr(RestClient, verb)))


def keep_connections():
    """Let the library's reads share their connections.

    TODO(#1): row 73. RestClient calls requests.get, which opens a connection
    for every request, and with HTTPS shakes hands each time. The adapters
    hold the connections, so the reads of 4 seconds share them. Then a new set
    starts: a server (Apache after 5 seconds) or a firewall can have dropped
    an idle connection. A write opens its own, so none meets a dropped one.
    """
    import requests
    from geoservercloud.services import restclient
    from urllib3.exceptions import ProtocolError

    kept, lock = {}, threading.Lock()

    def get(url, **kwargs):
        # A Session per read, as in requests.get: no cookie outlives its read.
        session = requests.Session()
        # Apart by verify: requests before 2.32 gave an unverified connection
        # to a verified read. time.time: a suspend stops the monotonic clock.
        verify, now = kwargs.get("verify"), time.time()
        with lock:
            made, adapters = kept.get(verify, (0, None))
            if abs(now - made) > 4:
                made, adapters = kept[verify] = (now, session.adapters)
        session.adapters = adapters
        try:
            return session.get(url, **kwargs)
        except requests.ConnectionError as error:
            # Dropped just as it was used again: read on a connection of its own.
            if not isinstance(error.args[0], ProtocolError):
                raise
            with requests.Session() as own:
                return own.get(url, **kwargs)

    restclient.requests = SimpleNamespace(**{**vars(requests), "get": get})


def ensure_dependencies() -> bool:
    """Ensure geoservercloud is installed and importable.

    Strategy:
    1. Direct import: already available, done.
    2. Add bundled WHLs (deps + geoservercloud) to sys.path.
    3. Show error dialog and return False.

    :return: True if dependency is available, False otherwise.
    """
    # The library logs every request payload at DEBUG: a PostGIS or WFS
    # store create with its plaintext password included. A DEBUG root handler
    # set up by anything else in QGIS would then write it to disk.
    logging.getLogger("geoservercloud").setLevel(logging.INFO)

    logger = PlgLogger().log

    # geoservercloud uses match statements, so it cannot import before 3.10
    if sys.version_info < (3, 10):
        version = f"{sys.version_info[0]}.{sys.version_info[1]}"
        logger(
            f"Python {version}: geoservercloud needs Python 3.10 or newer.",
            log_level=Qgis.MessageLevel.Critical,
        )
        QMessageBox.critical(
            None,
            QCoreApplication.translate(
                "Dependencies", "GeoServer Manager: Python too old"
            ),
            QCoreApplication.translate(
                "Dependencies",
                "<b>GeoServer Manager could not start.</b><br><br>It needs Python "
                "3.10 or newer. This QGIS runs Python {version}. Install a newer "
                "QGIS build.",
            ).format(version=version),
        )
        return False

    # 1. Already importable? (an install in the QGIS profile wins over the
    #    bundled wheel, say so, and which version it is)
    if _try_import():
        _report_resolved_version(logger)
        widen_json_errors()
        quote_plus_signs()
        keep_connections()
        return True

    logger(
        "'geoservercloud' not found. Loading bundled WHLs...",
        log_level=Qgis.MessageLevel.Warning,
    )

    # 2. Add all bundled WHLs to sys.path
    _add_whls_to_path(logger)

    if _try_import(logger):
        _report_resolved_version(logger)
        widen_json_errors()
        quote_plus_signs()
        keep_connections()
        return True

    # 3. All methods failed
    logger(
        "Could not import geoservercloud even after adding WHLs.",
        log_level=Qgis.MessageLevel.Critical,
    )
    error_msg = QCoreApplication.translate(
        "Dependencies",
        "<b>GeoServer Manager could not start.</b><br><br>The bundled "
        "<code>geoservercloud</code> library did not import. Reinstall the plugin. If "
        "that does not help, install the library into the Python of QGIS: run "
        "<code>pip install geoservercloud</code> in a terminal.<br><br>Details are in "
        "the QGIS log panel, GeoServer Manager tab.",
    )
    QMessageBox.critical(
        None,
        QCoreApplication.translate(
            "Dependencies", "GeoServer Manager: missing library"
        ),
        error_msg,
    )
    return False
