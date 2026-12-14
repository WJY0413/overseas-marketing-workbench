"""Exercise local port selection using throw-away listeners, never the real 8001."""
import errno
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import socket
import tempfile
from threading import Thread
from unittest import TestCase
from unittest.mock import Mock, patch

import desktop


class DesktopPorts(TestCase):
    def test_unrelated_occupant_and_legacy_workbench(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(self.server.document)

            def log_message(self, *args):
                pass

        with HTTPServer((desktop.HOST, 0), Handler) as other:
            port = other.server_port
            thread = Thread(target=other.serve_forever, daemon=True)
            thread.start()
            try:
                other.document = b'{"status":"ok"}'
                with socket.socket() as listener:
                    chosen = desktop.bind_local(listener, port)
                    self.assertNotEqual(chosen, port)
                    self.assertEqual(listener.getsockname(), ("127.0.0.1", chosen))
                other.document = b'{"info":{"title":"BD Email Workbench"}}'
                with socket.socket() as listener, self.assertRaises(desktop.AlreadyOpen):
                    desktop.bind_local(listener, port)
            finally:
                other.shutdown()
                thread.join()

    def test_windows_reservation_and_normal_port(self):
        for code in (10013, 10048):
            exc = OSError(errno.EACCES, "busy")
            exc.winerror = code
            listener = Mock()
            listener.bind.side_effect = [exc, None]
            listener.getsockname.return_value = (desktop.HOST, 53099)
            with patch.object(desktop, "legacy_workbench", return_value=False):
                self.assertEqual(desktop.bind_local(listener, 8001), 53099)
            listener.bind.assert_called_with(("127.0.0.1", 0))
        with socket.socket() as temp:
            temp.bind((desktop.HOST, 0))
            port = temp.getsockname()[1]
        with socket.socket() as listener:
            self.assertEqual(desktop.bind_local(listener, port), port)

    def test_file_lock_released_after_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            with desktop.single_instance(home):
                with self.assertRaises(desktop.AlreadyOpen), desktop.single_instance(home):
                    self.fail("second scheduler")
            with desktop.single_instance(home):
                self.assertFalse((home / "data").exists())

    def test_repeated_launch_stops_before_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            with desktop.single_instance(home), patch.object(desktop, "verify_program") as verify, \
                    patch.object(desktop, "bind_local") as bind, patch.object(desktop, "preload_windows") as preload:
                for _ in range(10):
                    with self.assertRaises(desktop.DuplicateInstance):
                        desktop.launch(home)
                verify.assert_not_called()
                bind.assert_not_called()
                preload.assert_not_called()
            with desktop.single_instance(home):
                self.assertFalse((home / "desktop.url.txt").exists())

    def test_legacy_warning_is_not_silenced(self):
        listener = Mock()
        listener.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
        with patch.object(desktop, "legacy_workbench", return_value=True):
            with self.assertRaises(desktop.AlreadyOpen) as raised:
                desktop.bind_local(listener, 8001)
            self.assertNotIsInstance(raised.exception, desktop.DuplicateInstance)
