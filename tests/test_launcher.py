"""Launcher isolation tests. HTTP uses temporary loopback ports only."""
from contextlib import closing, contextmanager, ExitStack
from copy import deepcopy
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main
from salon.launcher import existing_dashboard, reserve_listener


@contextmanager
def local_http(payload=None, *, status=200, location=None, raw=None):
    """A small offline HTTP fixture with a record of all received paths."""
    received = []
    body = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if location:
                self.send_header("Location", location)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # A bounded-read client may deliberately close an oversized body.
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield server.server_address[1], received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temporary.name) / "salon data فارسی"
        self.data_dir.mkdir()
        self.database = self.data_dir / "salon.db"
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute("INSERT INTO settings VALUES (?,?)", ("instance_id", json.dumps("offline-instance-a")))
        self.bootstrap = {
            "settings": {"instance_id": "offline-instance-a", "timezone": "Asia/Tehran"},
            "services": [],
            "integrations": {"telegram": {"configured": False, "running": False},
                             "openai": {"configured": False}, "voice": {"configured": False}},
        }

    def tearDown(self):
        self.temporary.cleanup()

    def test_reserved_loopback_socket_excludes_a_second_listener(self):
        listener = reserve_listener(0)
        try:
            host, port = listener.getsockname()
            self.assertEqual(host, "127.0.0.1")
            self.assertGreater(port, 0)
            with self.assertRaises(OSError):
                unexpected = reserve_listener(port)
                unexpected.close()
        finally:
            listener.close()

    def test_bootstrap_identity_matches_read_only_database(self):
        original_bytes = self.database.read_bytes()
        original_connect = sqlite3.connect
        with local_http(self.bootstrap) as (port, received):
            with patch("salon.launcher.sqlite3.connect", wraps=original_connect) as connect:
                self.assertTrue(existing_dashboard(port, self.data_dir, offline=True, without_bot=True))
            self.assertEqual(received, ["/api/bootstrap"])
        self.assertTrue(connect.call_args.args[0].endswith("?mode=ro"))
        self.assertTrue(connect.call_args.kwargs["uri"])
        self.assertEqual(self.database.read_bytes(), original_bytes)

    def test_other_data_directory_instance_is_not_reused(self):
        payload = deepcopy(self.bootstrap)
        payload["settings"]["instance_id"] = "offline-instance-b"
        with local_http(payload) as (port, _):
            self.assertFalse(existing_dashboard(port, self.data_dir))

    def test_secured_bootstrap_without_business_data_can_be_recognized(self):
        payload = {'instance_id': 'offline-instance-a', 'auth': {'authenticated': False},
                   'runtime': {'offline': True, 'telegram_running': False}}
        with local_http(payload) as (port, _):
            self.assertTrue(existing_dashboard(port, self.data_dir, offline=True, without_bot=True))
        payload['runtime'] = {'offline': False, 'telegram_running': True}
        with local_http(payload) as (port, _):
            self.assertFalse(existing_dashboard(port, self.data_dir, offline=True))
            self.assertFalse(existing_dashboard(port, self.data_dir, without_bot=True))
        payload['runtime'] = {}
        with local_http(payload) as (port, _):
            self.assertFalse(existing_dashboard(port, self.data_dir))

    def test_missing_database_is_not_created_or_probed(self):
        missing = Path(self.temporary.name) / "missing-data"
        with local_http(self.bootstrap) as (port, received):
            self.assertFalse(existing_dashboard(port, missing))
            self.assertEqual(received, [])
        self.assertFalse(missing.exists())

    def test_unrelated_or_malformed_http_service_is_not_a_dashboard(self):
        payloads = [None, {"message": "unrelated local service"},
                    {"settings": {"instance_id": "offline-instance-a"}, "services": [], "integrations": {}}]
        for payload in payloads:
            with self.subTest(payload=payload), local_http(payload) as (port, _):
                self.assertFalse(existing_dashboard(port, self.data_dir))
        with local_http(raw=b"<html>not JSON</html>") as (port, _):
            self.assertFalse(existing_dashboard(port, self.data_dir))
        with local_http(raw=b"x" * (512 * 1024 + 1)) as (port, _):
            self.assertFalse(existing_dashboard(port, self.data_dir))

    def test_existing_instance_respects_offline_and_without_bot_constraints(self):
        payload = deepcopy(self.bootstrap)
        payload["integrations"]["telegram"].update(configured=True, running=True)
        with local_http(payload) as (port, _):
            self.assertTrue(existing_dashboard(port, self.data_dir))
            self.assertFalse(existing_dashboard(port, self.data_dir, offline=True))
            self.assertFalse(existing_dashboard(port, self.data_dir, without_bot=True))

    def test_probe_bypasses_proxy_environment(self):
        with local_http({"proxy": True}) as (proxy_port, proxy_received):
            proxy = f"http://127.0.0.1:{proxy_port}"
            environment = {key: proxy for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}
            environment.update(NO_PROXY="", no_proxy="")
            with local_http(self.bootstrap) as (port, received), patch.dict("os.environ", environment):
                self.assertTrue(existing_dashboard(port, self.data_dir))
                self.assertEqual(received, ["/api/bootstrap"])
            self.assertEqual(proxy_received, [])

    def test_probe_does_not_follow_http_redirects(self):
        with local_http(self.bootstrap) as (destination_port, destination_received):
            location = f"http://127.0.0.1:{destination_port}/redirect-destination"
            with local_http({}, status=302, location=location) as (port, received):
                self.assertFalse(existing_dashboard(port, self.data_dir))
                self.assertEqual(received, ["/api/bootstrap"])
            self.assertEqual(destination_received, [])

    @contextmanager
    def main_patches(self, arguments, *, reservation_error=None, known_instance=False, listener=None, app_error=None):
        # No real config loader, dashboard, bot, browser, or uvicorn server runs.
        config = SimpleNamespace(data_dir=self.data_dir, telegram_auto_start=True)
        with ExitStack() as stack:
            stack.enter_context(patch.object(main, "use_project_environment"))
            stack.enter_context(patch.object(main.sys, "argv", ["main.py", *arguments]))
            stack.enter_context(patch("salon.config.load_config", return_value=config))
            stack.enter_context(patch("builtins.print"))
            reserve = stack.enter_context(patch("salon.launcher.reserve_listener", side_effect=reservation_error, return_value=listener))
            probe = stack.enter_context(patch("salon.launcher.existing_dashboard", return_value=known_instance))
            create = stack.enter_context(patch("salon.api.create_app", side_effect=app_error))
            server = stack.enter_context(patch("uvicorn.Server"))
            uvicorn_config = stack.enter_context(patch("uvicorn.Config"))
            browser = stack.enter_context(patch.object(main.webbrowser, "open"))
            yield SimpleNamespace(config=config, reserve=reserve, probe=probe, create=create,
                                  server=server, uvicorn_config=uvicorn_config, browser=browser)

    def test_recognized_occupied_instance_never_creates_second_app_or_bot(self):
        for no_browser in (True, False):
            with self.subTest(no_browser=no_browser):
                arguments = ["--port", "28561"] + (["--no-browser"] if no_browser else [])
                with self.main_patches(arguments, reservation_error=OSError(errno.EADDRINUSE, "test occupied"), known_instance=True) as mocks:
                    self.assertIsNone(main.main())
                    mocks.create.assert_not_called()
                    mocks.server.assert_not_called()
                    mocks.uvicorn_config.assert_not_called()
                    mocks.probe.assert_called_once_with(28561, self.data_dir, offline=False, without_bot=False)
                    if no_browser:
                        mocks.browser.assert_not_called()
                    else:
                        mocks.browser.assert_called_once_with("http://127.0.0.1:28561")

    def test_windows_exclusive_access_conflict_can_reuse_verified_instance(self):
        with self.main_patches(["--no-browser"], reservation_error=OSError(errno.EACCES, "test exclusive conflict"), known_instance=True) as mocks:
            self.assertIsNone(main.main())
            mocks.probe.assert_called_once()
            mocks.create.assert_not_called()
            mocks.server.assert_not_called()

    def test_unidentified_occupied_port_exits_one_without_app_or_bot(self):
        with self.main_patches(["--no-browser"], reservation_error=OSError(errno.EADDRINUSE, "test occupied")) as mocks:
            with self.assertRaises(SystemExit) as caught:
                main.main()
            self.assertEqual(caught.exception.code, 1)
            mocks.create.assert_not_called()
            mocks.server.assert_not_called()
            mocks.browser.assert_not_called()

    def test_unrelated_socket_error_is_not_treated_as_existing_dashboard(self):
        with self.main_patches(["--no-browser"], reservation_error=OSError(errno.ENOBUFS, "test unavailable socket"), known_instance=True) as mocks:
            with self.assertRaises(SystemExit) as caught:
                main.main()
            self.assertEqual(caught.exception.code, 1)
            mocks.probe.assert_not_called()
            mocks.create.assert_not_called()
            mocks.server.assert_not_called()

    def test_reserved_listener_closes_when_app_creation_fails(self):
        listener = reserve_listener(0)
        port = listener.getsockname()[1]
        try:
            with self.main_patches(["--port", str(port), "--no-browser"], listener=listener,
                                   app_error=RuntimeError("synthetic app startup failure")) as mocks:
                with self.assertRaisesRegex(RuntimeError, "synthetic app startup failure"):
                    main.main()
                mocks.server.assert_not_called()
                mocks.browser.assert_not_called()
            self.assertEqual(listener.fileno(), -1)
        finally:
            listener.close()

    def test_reserved_listener_stays_open_through_server_run_then_closes(self):
        listener = reserve_listener(0)
        port = listener.getsockname()[1]
        try:
            with self.main_patches(["--port", str(port), "--no-browser", "--without-bot"], listener=listener) as mocks:
                def run(*, sockets):
                    self.assertEqual(sockets, [listener])
                    self.assertNotEqual(listener.fileno(), -1)
                mocks.server.return_value.run.side_effect = run
                main.main()
                mocks.create.assert_called_once_with(mocks.config, start_bot=False)
                mocks.server.return_value.run.assert_called_once_with(sockets=[listener])
                self.assertEqual(mocks.uvicorn_config.call_args.kwargs["workers"], 1)
                self.assertFalse(mocks.uvicorn_config.call_args.kwargs["reload"])
                mocks.browser.assert_not_called()
            self.assertEqual(listener.fileno(), -1)
        finally:
            listener.close()

    def test_keyboard_interrupt_shuts_down_without_leaking_reserved_socket(self):
        listener = reserve_listener(0)
        port = listener.getsockname()[1]
        try:
            with self.main_patches(["--port", str(port), "--no-browser"], listener=listener) as mocks:
                mocks.server.return_value.run.side_effect = KeyboardInterrupt()
                self.assertIsNone(main.main())
            self.assertEqual(listener.fileno(), -1)
        finally:
            listener.close()


if __name__ == "__main__":
    unittest.main()
