#! python3  # noqa: E265

"""
The *GeoServer Manager* submenu of the layer tree's context menu.

Two actions a cartographer repeats all day, put where the layer already is:
push this layer's symbology to GeoServer as the matching layer's style, and
apply the server's style to it. Both need the main dialog's connection and a
GeoServer layer to talk about. Without a connection the entries are disabled
and say why, next to an entry that opens the plugin; without a matching layer
the click explains itself in the message bar. Neither ever overwrites
silently: pushing confirms the target and the style name in the same small
form the Layers tab uses, and pulling asks which style when the layer has
several.

The hook is `QgsLayerTreeView.contextMenuAboutToShow`, connected in `initGui`
and disconnected in `unload()`. A hook left behind survives a plugin reload and
fires into the dead plugin, and plugin_reloader is how this repo is developed.
"""

from urllib.parse import parse_qs, unquote, urlparse

from qgis.core import Qgis, QgsDataSourceUri, QgsMapLayer
from qgis.PyQt.QtCore import QCoreApplication, Qt
from qgis.PyQt.QtWidgets import QApplication, QDialog

from geoserver_manager.__about__ import __title__
from geoserver_manager.gui.dlg_main import _UNSAFE_IN_NAMES, banner_html
from geoserver_manager.gui.dlg_resource_form import ResourceFormDialog
from geoserver_manager.gui.icons import icon
from geoserver_manager.toolbelt.log_handler import PlgLogger
from geoserver_manager.toolbelt.qgis_export import geoserver_name
from geoserver_manager.toolbelt.rest import Abandoned, PartlySaved
from geoserver_manager.toolbelt.sld import (
    apply_sld_to_layer,
    layer_to_sld,
    lost_in_sld,
    nothing_to_send,
)

# Not a QObject, so self.tr() is not available; the context is this class.
translate = QCoreApplication.translate

_STYLEABLE = (QgsMapLayer.LayerType.VectorLayer, QgsMapLayer.LayerType.RasterLayer)
# The paths LayerTabMixin._layer_uri puts after a workspace's own segment.
_SERVICES = ("ows", "gwc/service/wmts")


class LayerTreeMenu:
    """Adds the plugin's entries to the layer tree's context menu.

    :param dialog: a callable returning the main dialog, or None before the
        plugin has been opened. The connection lives on that dialog.
    :param open_dialog: what the "open GeoServer Manager" entry calls.
    """

    def __init__(self, iface, dialog, open_dialog=None):
        self.iface = iface
        self._dialog = dialog
        self._open_dialog = open_dialog
        self.log = PlgLogger().log
        self._view = iface.layerTreeView()
        self._view.contextMenuAboutToShow.connect(self._populate)

    def unload(self):
        """Take the hook out again; the plugin is going away."""
        try:
            self._view.contextMenuAboutToShow.disconnect(self._populate)
        except TypeError:
            pass  # already disconnected

    # -- The menu --------------------------------------------------------------

    def _connected_dialog(self):
        """The main dialog while it holds a live client, else None."""
        dlg = self._dialog()
        return dlg if dlg is not None and getattr(dlg, "gs", None) else None

    def _populate(self, menu):
        """Add the submenu for the clicked layer, if it is one a style can go on."""
        layer = self._view.currentLayer()
        if layer is None or layer.type() not in _STYLEABLE:
            return
        submenu = menu.addMenu(icon("plugin", menu.palette(), for_menu=True), __title__)
        # A disabled entry says why in its tooltip.
        submenu.setToolTipsVisible(True)
        push = submenu.addAction(
            icon("push-style", submenu.palette(), for_menu=True),
            translate("LayerTreeMenu", "Push style to GeoServer…"),
        )
        pull = submenu.addAction(
            icon("apply-style", submenu.palette(), for_menu=True),
            translate("LayerTreeMenu", "Apply style from GeoServer…"),
        )
        submenu.addSeparator()
        # Several layers selected, the clicked one among them: publish them all.
        selected = [
            candidate
            for candidate in self._view.selectedLayers()
            if candidate.type() in _STYLEABLE and not nothing_to_send(candidate)
        ]
        targets = selected if len(selected) > 1 and layer in selected else [layer]
        publish = submenu.addAction(
            icon("publish-layer", submenu.palette(), for_menu=True),
            (
                translate("LayerTreeMenu", "Publish to GeoServer…")
                if len(targets) == 1
                else translate(
                    "LayerTreeMenu",
                    "Publish %n layer(s) to GeoServer…",
                    None,
                    len(targets),
                )
            ),
        )
        if self._connected_dialog() is None:
            reason = translate(
                "LayerTreeMenu", "Not connected. Open GeoServer Manager first"
            )
            for action in (push, pull, publish):
                action.setEnabled(False)
                action.setToolTip(reason)
            submenu.addSeparator()
            connect = submenu.addAction(
                icon("plugin", submenu.palette(), for_menu=True),
                translate("LayerTreeMenu", "Open GeoServer Manager to connect…"),
            )
            if self._open_dialog is None:
                connect.setEnabled(False)
            else:
                connect.triggered.connect(lambda: self._open_dialog())
            return
        push.triggered.connect(lambda: self.push_style(layer))
        reason = nothing_to_send(layer)
        if reason:
            for action in (push, publish):
                action.setEnabled(False)
                action.setToolTip(reason)
        # QGIS reads no SLD into a raster: "Layer type 1 not supported".
        if layer.type() == QgsMapLayer.LayerType.VectorLayer:
            pull.triggered.connect(lambda: self.apply_style(layer))
        else:
            pull.setEnabled(False)
            pull.setToolTip(
                translate(
                    "LayerTreeMenu",
                    "QGIS cannot load an SLD into a raster layer, only into a "
                    "vector one",
                )
            )
        publish.triggered.connect(lambda: self.publish(*targets))

    # -- Which server layer is this? -------------------------------------------

    @staticmethod
    def server_layer_from_source(layer, base_url):
        """'workspace:name' when the layer was loaded from *this* GeoServer.

        A layer the plugin (or QGIS's browser) added carries the answer in its
        data source: the WFS `typename`, or the WMS/WMTS `layers` parameter,
        which a workspace's own service ({base}/{ws}/ows) names bare.
        Only trusted when the source's URL is under the configured one (same
        scheme and host, a path below its path), so a layer from another
        GeoServer, even one on the same host, does not name a target here. Pure.
        """
        source = layer.source()
        if layer.providerType().casefold() == "wfs":
            uri = QgsDataSourceUri(source)
            url, name = uri.param("url"), uri.param("typename")
        else:
            params = parse_qs(source, keep_blank_values=True)
            url = (params.get("url") or [""])[0]
            name = (params.get("layers") or [""])[0]
            base_path = urlparse(base_url).path.rstrip("/") + "/"
            path = urlparse(url).path
            workspace, _, service = path.removeprefix(base_path).partition("/")
            bare = name and ":" not in name
            if bare and path.startswith(base_path) and service in _SERVICES:
                name = f"{unquote(workspace)}:{name}"
        if ":" not in name or not url:
            return None
        source_url, server = urlparse(url), urlparse(base_url)
        same_server = (
            source_url.scheme.casefold() == server.scheme.casefold()
            and source_url.netloc.casefold() == server.netloc.casefold()
            # Two GeoServers behind one host differ by path: /geoserver, /gs2.
            and (source_url.path.rstrip("/") + "/").startswith(
                server.path.rstrip("/") + "/"
            )
        )
        return name if same_server else None

    @staticmethod
    def matching_server_layers(layer_name, server_layers):
        """The qualified server layers named like this project layer.

        Case-insensitive, and a "workspace:" prefix on either side is ignored.
        With no such name, those named as Publish names the layer: the same
        rule as LayerTabMixin._matching_project_layer, the other way round.
        Pure.
        """

        def named(wanted):
            return [
                name
                for name in server_layers
                if ":" in name and name.split(":")[-1].casefold() == wanted.casefold()
            ]

        return named(layer_name.split(":")[-1]) or named(geoserver_name(layer_name, ""))

    def _server_layers(self, dlg):
        """Every published layer's qualified name, in one GET.

        TODO(#1): the facade has no get_layers() and RestEndpoints no path for
        GeoServer's layer list (its layers() / layer() are GeoWebCache's), so
        this GETs /rest/layers.json.
        """
        base = dlg.gs.rest_service.rest_endpoints.base_url
        payload = dlg._raw_rest("get", f"{base}/layers.json").json()
        return [dlg._name_of(e) for e in dlg._unwrap(payload, "layers", "layer")]

    def _candidates(self, layer, dlg):
        """Qualified names this project layer may stand for; None if the
        server could not be asked (already reported)."""
        known = self.server_layer_from_source(layer, dlg.gs.url)
        if known:
            return [known]
        ok, names = self._read(
            dlg,
            lambda: self._server_layers(dlg),
            translate("LayerTreeMenu", "Could not list the layers of the server"),
        )
        if not ok:
            return None
        return self.matching_server_layers(layer.name(), names)

    def _target(self, layer, dlg, title):
        """The server layer to act on, asking when several match; None when
        there is none to act on (said in the message bar) or the user gave up."""
        candidates = self._candidates(layer, dlg)
        if candidates is None:
            return None
        if not candidates:
            self._say(
                translate(
                    "LayerTreeMenu",
                    "The server has no layer named '{}'. Publish it first, from the "
                    "Layers tab.",
                ).format(layer.name()),
                Qgis.MessageLevel.Warning,
            )
            return None
        if len(candidates) == 1:
            return candidates[0] if self._addressable(candidates[0]) else None
        form = ResourceFormDialog(
            title=title,
            description=translate(
                "LayerTreeMenu", "The server has several layers named '{}'."
            ).format(layer.name()),
            fields=[
                {
                    "key": "target",
                    "label": translate("LayerTreeMenu", "GeoServer layer"),
                    "type": "combo",
                    "options": candidates,
                    "default": candidates[0],
                    "required": True,
                }
            ],
            parent=self.iface.mainWindow(),
            ok_label=translate("LayerTreeMenu", "Continue"),
        )
        if form.exec() != QDialog.DialogCode.Accepted:
            return None
        target = form.get_values().get("target") or candidates[0]
        return target if self._addressable(target) else None

    def _addressable(self, target):
        """True unless the name cannot go into a REST path; then say so.

        The dialog's _addressable for this dispatch point (invariant 10):
        `requests` sends layers/ws:a#b.json as layers/ws:a, another layer.
        """
        if not any(c in target for c in _UNSAFE_IN_NAMES):
            return True
        self._say(
            translate(
                "LayerTreeMenu",
                "'{}' has a '/', '?', '#' or '%' in its name, so the plugin cannot "
                "address it safely. Rename it in GeoServer's web interface to manage "
                "it here.",
            ).format(target),
            Qgis.MessageLevel.Warning,
        )
        return False

    # -- Push --------------------------------------------------------------------

    def push_style(self, layer):
        """Upload the layer's symbology as the matching server layer's style."""
        dlg = self._connected_dialog()
        if dlg is None:
            return self._say_not_connected()
        title = translate(
            "LayerTreeMenu", "Push the style of '{}' to GeoServer"
        ).format(layer.name())
        target = self._target(layer, dlg, title)
        if target is None:
            return None
        workspace, name = target.split(":", 1)
        form = ResourceFormDialog(
            title=title,
            description=translate(
                "LayerTreeMenu",
                "The plugin exports the symbology of '{}' as SLD and uploads it to "
                "workspace '{}' as the style of layer '{}'. A style of that name there "
                "is replaced: that is how you push a change made in QGIS.",
            ).format(layer.name(), workspace, name),
            fields=[
                {
                    "key": "style",
                    "label": translate("LayerTreeMenu", "Style name"),
                    "type": "text",
                    "default": geoserver_name(name),
                    "required": True,
                },
                {
                    "key": "set_default",
                    "label": translate(
                        "LayerTreeMenu", "Make it the layer's default style"
                    ),
                    "type": "checkbox",
                    "default": True,
                },
            ],
            parent=self.iface.mainWindow(),
            ok_label=translate("LayerTreeMenu", "Upload"),
        )
        form.run(self._submit_style_push, dlg, layer, target)
        return None

    def _submit_style_push(self, form, dlg, layer, target):
        """Upload the layer's style under the name in the form."""
        workspace, name = target.split(":", 1)
        values = form.get_values()

        # The export reads a live QGIS layer: GUI thread, before any request.
        ok, export = self._run(
            dlg,
            lambda: (layer_to_sld(layer), lost_in_sld(layer)),
            translate("LayerTreeMenu", "Could not export the symbology of '{}'").format(
                layer.name()
            ),
            form=form,
        )
        if not ok:
            return None
        sld, lost = export
        style_name = geoserver_name(values["style"])
        ok, pushed = self._run(
            dlg,
            lambda: dlg._push_qgis_style(
                style_name, workspace, sld, name, values["set_default"]
            ),
            translate("LayerTreeMenu", "Failed to upload the style of '{}'").format(
                layer.name()
            ),
            form=form,
        )
        if ok and not pushed:
            # The style exists and the user chose to keep it (the dialog asked).
            self._say(
                translate("LayerTreeMenu", "Style '{}' left as it is.").format(
                    style_name
                ),
                Qgis.MessageLevel.Info,
            )
        elif ok:
            self._say(
                (
                    translate(
                        "LayerTreeMenu", "'{}' on GeoServer now uses the style of '{}'."
                    ).format(target, layer.name())
                    if values["set_default"]
                    else translate(
                        "LayerTreeMenu", "Style '{}' uploaded to workspace '{}'."
                    ).format(style_name, workspace)
                ),
                Qgis.MessageLevel.Success,
            )
            if lost:
                self._say(lost, Qgis.MessageLevel.Warning)
        return None

    # -- Pull --------------------------------------------------------------------

    @staticmethod
    def _layer_styles(dlg, workspace, name):
        """The server layer's styles, default first, as qualified-or-bare names."""
        default, others = dlg._layer_styles(workspace, name)
        return ([default] if default else []) + [n for n in others if n != default]

    @staticmethod
    def _sld_body(dlg, style):
        """The SLD of a style named 'workspace:style' or 'style' (global)."""
        workspace, _, name = style.rpartition(":")
        return dlg._sld_of(name, workspace or None)

    def apply_style(self, layer):
        """Load the matching server layer's style into this project layer."""
        dlg = self._connected_dialog()
        if dlg is None:
            return self._say_not_connected()
        title = translate("LayerTreeMenu", "Apply a GeoServer style to '{}'").format(
            layer.name()
        )
        target = self._target(layer, dlg, title)
        if target is None:
            return None
        workspace, name = target.split(":", 1)
        ok, styles = self._read(
            dlg,
            lambda: self._layer_styles(dlg, workspace, name),
            translate("LayerTreeMenu", "Failed to load the styles of '{}'").format(
                target
            ),
        )
        if not ok:
            return None
        if not styles:
            self._say(
                translate("LayerTreeMenu", "'{}' has no style on the server.").format(
                    target
                ),
                Qgis.MessageLevel.Warning,
            )
            return None
        style = styles[0]
        if len(styles) > 1:
            form = ResourceFormDialog(
                title=title,
                description=translate(
                    "LayerTreeMenu",
                    "'{}' has several styles on the server; the default comes first. "
                    "The style applies to this project only.",
                ).format(target),
                fields=[
                    {
                        "key": "style",
                        "label": translate("LayerTreeMenu", "Style"),
                        "type": "combo",
                        "options": styles,
                        "default": style,
                        "required": True,
                    }
                ],
                parent=self.iface.mainWindow(),
                ok_label=translate("LayerTreeMenu", "Apply"),
            )
            if form.exec() != QDialog.DialogCode.Accepted:
                return None
            style = form.get_values()["style"]

        ok, sld = self._read(
            dlg,
            lambda: self._sld_body(dlg, style),
            translate("LayerTreeMenu", "Failed to load style '{}'").format(style),
        )
        if not ok:
            return None
        ok, outcome = self._run(
            dlg,
            lambda: apply_sld_to_layer(layer, sld),
            translate("LayerTreeMenu", "Failed to apply '{}' to '{}'").format(
                style, layer.name()
            ),
        )
        if not ok:
            return None
        applied, message = outcome
        layer.triggerRepaint()
        if applied:
            self._say(
                translate(
                    "LayerTreeMenu", "'{}' now uses the GeoServer style '{}'."
                ).format(layer.name(), style),
                Qgis.MessageLevel.Success,
            )
        else:
            # QGIS reads less SLD than it writes; say what it could not take.
            self._say(
                translate("LayerTreeMenu", "QGIS could not apply '{}': {}").format(
                    style, message or translate("LayerTreeMenu", "no detail given")
                ),
                Qgis.MessageLevel.Warning,
            )
        return None

    # -- Publishing ---------------------------------------------------------------

    def publish(self, layer, *more):
        """Open the main dialog's Publish form with this layer as the source,
        or its batch form when there are more layers.

        The dialog comes up on the Layers tab first. The upload reports its
        progress, its Cancel and its outcome there, and that is where the new
        layer appears; a form over a hidden dialog would report into nothing.
        """
        dlg = self._connected_dialog()
        if dlg is None:
            return self._say_not_connected()
        dlg.bring_forward()
        loaders = [loader for _label, _icon, loader in dlg.TABS]
        dlg.navList.setCurrentRow(loaders.index("_load_layers"))
        if more:
            dlg._publish_layers([layer, *more])
        else:
            dlg._publish_layer(layer=layer)
        return None

    # -- Plumbing ----------------------------------------------------------------

    def _read(self, dlg, fn, failure_message):
        """_run for a server read: in the dialog's worker, behind its waiting
        box with Cancel, so a dead server cannot freeze QGIS."""
        return self._run(dlg, lambda: dlg._wait_for(fn), failure_message)

    def _run(self, dlg, fn, failure_message, form=None):
        """fn() under a wait cursor. (True, result), or (False, None) once the
        failure is in the message bar, or in the `form`, and in the QGIS log.

        Not the dialog's _run_action: its banners live in a window that may be
        hidden behind QGIS right now.
        """
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        dlg.box_parent = self.iface.mainWindow()  # `dlg` can be minimised
        try:
            return True, fn()
        except Abandoned as abandoned:
            # The user pressed Cancel: they know. A save goes on regardless.
            if abandoned.write:
                self._say(
                    translate(
                        "LayerTreeMenu",
                        "Stopped waiting. GeoServer can still apply the change.",
                    ),
                    Qgis.MessageLevel.Warning,
                )
            elif form is not None:  # nothing was sent: back to the form
                form.refuse(failure_message)
            return False, None
        except PartlySaved as partly:
            self._say(str(partly), Qgis.MessageLevel.Warning)
            self.log(str(partly), log_level=Qgis.MessageLevel.Warning)
            return False, None
        except Exception as error:  # noqa: BLE001 (anything, reported as text)
            text = f"{failure_message}: {dlg._error_text(error)}"
            if form is None:
                self._say(text, Qgis.MessageLevel.Critical)
            else:
                form.refuse(text)
            self.log(
                f"{failure_message}: {dlg._logged_error(error)}",
                log_level=Qgis.MessageLevel.Critical,
            )
            return False, None
        finally:
            dlg.box_parent = None
            QApplication.restoreOverrideCursor()

    def _say(self, text, level):
        # A warning or an error says what to do next: it stays until closed,
        # like the dialog's own banners. Only good news fades.
        fades = level in (Qgis.MessageLevel.Success, Qgis.MessageLevel.Info)
        self.iface.messageBar().pushMessage(
            __title__, banner_html(text), level, 8 if fades else 0
        )

    def _say_not_connected(self):
        self._say(
            translate(
                "LayerTreeMenu",
                "Not connected to GeoServer. Open GeoServer Manager and connect first.",
            ),
            Qgis.MessageLevel.Warning,
        )
        return None
