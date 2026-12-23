#! python3  # noqa: E265

# PyQGIS
from qgis.core import Qgis, QgsMessageLog
from qgis.utils import iface

# project package
import geoserver_manager.toolbelt.preferences as plg_prefs_hdlr
from geoserver_manager.__about__ import __title__

# ############################################################################
# ########## Classes ###############
# ##################################


class PlgLogger:
    """Log to the QGIS message log, and optionally to the message bar."""

    @staticmethod
    def log(
        message: str,
        *,
        log_level: Qgis.MessageLevel = Qgis.MessageLevel.Info,
        push: bool = False,
    ):
        """Send a message to the QGIS log panel, and to the message bar with `push`.

        Without debug mode, only warnings, errors and pushed messages are kept.

        :param message: message to display
        :param log_level: any `Qgis.MessageLevel`, Info by default
        :param push: also show it in QGIS's message bar, above the map canvas.
            A warning or an error stays there until the user closes it.

        :Example:

        .. code-block:: python

            log(message="Plugin loaded", log_level=Qgis.MessageLevel.Info)
            log(
                message="Plugin failed to load",
                log_level=Qgis.MessageLevel.Critical,
                push=True,
            )
        """
        # Without debug mode and push, INFO, SUCCESS and TEST are dropped. The
        # settings (a QgsSettings read and the environment) are consulted for
        # those only: a warning or an error is kept whatever they say.
        droppable = not push and (
            log_level < Qgis.MessageLevel.Warning
            or log_level > Qgis.MessageLevel.Critical
        )
        if (
            droppable
            and not plg_prefs_hdlr.PlgOptionsManager.get_plg_settings().debug_mode
        ):
            return

        # send it to QGIS messages panel
        QgsMessageLog.logMessage(
            message=message, tag=__title__, notifyUser=push, level=log_level
        )

        # optionally, display message on QGIS Message bar (above the map canvas)
        if push and iface is not None:
            # A warning or an error says what to do next: it stays.
            stays = log_level in (
                Qgis.MessageLevel.Warning,
                Qgis.MessageLevel.Critical,
            )
            iface.messageBar().pushMessage(
                title=__title__,
                text=message,
                level=log_level,
                duration=0 if stays else (int(log_level) + 1) * 3,
            )
