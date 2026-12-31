#! python3  # noqa E265
"""ensure_dependencies on a Python the bundled library cannot run on."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests
from qgis.testing import start_app, unittest

from geoserver_manager.toolbelt import dependencies

start_app()


class TestOldPython(unittest.TestCase):
    def test_python_3_9_says_so_instead_of_suggesting_pip(self):
        """geoservercloud does not import on 3.9, so pip install cannot help."""
        shown = []
        old = (3, 9, 18, "final", 0)
        with patch.object(dependencies.sys, "version_info", old):
            with patch.object(
                dependencies.QMessageBox,
                "critical",
                lambda parent, title, text: shown.append(text),
            ):
                with patch.object(
                    dependencies,
                    "_try_import",
                    lambda logger=None: self.fail("tried to import"),
                ):
                    self.assertFalse(dependencies.ensure_dependencies())
        self.assertEqual(len(shown), 1)
        self.assertIn("3.10", shown[0])
        self.assertIn("Python 3.9", shown[0])
        self.assertNotIn("pip", shown[0])


class TestRequestsWithSimplejson(unittest.TestCase):
    def test_a_text_answer_keeps_its_status(self):
        """With simplejson installed, requests' JSONDecodeError is simplejson's,
        not json's, and the library's `except` missed it: a 404 raised."""
        from geoservercloud.services.restservice import RestService

        class LikeSimplejsons(requests.exceptions.InvalidJSONError, ValueError):
            pass

        def refuse(response, **kwargs):
            raise LikeSimplejsons("Expecting value")

        response = requests.Response()
        response.status_code = 404
        response._content = b"No such workspace: 'x' found"
        with patch.object(requests.exceptions, "JSONDecodeError", LikeSimplejsons):
            with patch.object(requests.Response, "json", refuse):
                dependencies.widen_json_errors()
                self.assertEqual(
                    RestService.deserialize_response(response, None),
                    ("No such workspace: 'x' found", 404),
                )
        dependencies.widen_json_errors()  # back to the real class


class TestNamesInPaths(unittest.TestCase):
    def setUp(self):
        self.assertTrue(dependencies.ensure_dependencies())
        from geoservercloud import GeoServerCloud

        self.gs = GeoServerCloud("http://localhost/geoserver", "admin", "secret")
        self.sent = sent = []

        def send(session, request, **kwargs):
            sent.append(request.url)
            response = requests.Response()
            response.status_code, response._content = 200, b""
            return response

        patcher = patch.object(requests.Session, "send", send)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_plus_sign_in_a_name_is_quoted(self):
        """GeoServer reads "+" in a path as a space: deleting the coverage
        store "a+b" deleted "a b"."""
        self.gs.delete_coverage_store("ws", "a+b")
        self.gs.delete_feature_type("ws", "a%2Bb", "roads+paths")
        self.assertIn("/coveragestores/a%2Bb.json", self.sent[0])
        self.assertIn("/datastores/a%2Bb/featuretypes/roads%2Bpaths.json", self.sent[1])

    def test_a_space_goes_as_a_plus_sign_to_geoserver_cloud(self):
        """Its firewall refuses every path with a "%", so nothing with a space
        in its name opened. GeoServer keeps the correct "%20"."""
        dependencies.quote_plus_signs()  # again, as a plugin reload does
        for cloud, space in ((False, "%20"), (True, "+")):
            self.gs.rest_service.rest_client.cloud = cloud
            self.gs.delete_feature_type("ws", "my store", "my%20roads")
            self.assertIn(
                f"/datastores/my{space}store/featuretypes/my{space}roads.json",
                self.sent[-1],
            )


class TestKeptConnections(unittest.TestCase):
    def setUp(self):
        self.assertTrue(dependencies.ensure_dependencies())
        from geoservercloud.services.restclient import RestClient

        self.seen = seen = []  # (connection, cookie) of each request

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):  # noqa: N802
                known = self.client_address in [connection for connection, _ in seen]
                seen.append((self.client_address, self.headers.get("Cookie")))
                if known and self.path == "/dropped":
                    self.close_connection = True
                    return
                self.send_response(200)
                self.send_header("Set-Cookie", "user=admin")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_PUT = do_GET

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.client = RestClient(f"http://127.0.0.1:{server.server_port}", ("u", "p"))

    def test_reads_share_a_connection_for_four_seconds(self):
        """Every read opened one, and with HTTPS shook hands for it."""
        now = time.time
        for method, later in (("get", 0), ("get", 1), ("put", 1), ("get", 9)):
            with patch("time.time", lambda later=later: now() + later):
                getattr(self.client, method)("/rest")
        first, second, write, late = [connection for connection, _ in self.seen]
        self.assertEqual(first, second)
        self.assertNotEqual(first, write, "a write opens its own")
        self.assertNotEqual(first, late, "a server can have dropped it by then")
        self.assertEqual({cookie for _, cookie in self.seen}, {None})

    def test_a_connection_dropped_meanwhile_fails_no_read(self):
        self.client.get("/rest")
        self.assertEqual(self.client.get("/dropped").status_code, 200)
        self.assertEqual(len({connection for connection, _ in self.seen}), 2)


if __name__ == "__main__":
    unittest.main()
