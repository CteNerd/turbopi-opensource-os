"""S1-4 regression: an idle UI connection must not block other requests."""

import os
import socket
import sys
import threading
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))

import main as ui_main  # noqa: E402


class TestUIServerConcurrency(unittest.TestCase):
    def test_idle_connection_does_not_block_other_requests(self):
        server = ui_main.create_ui_server('localhost', 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        idle = socket.create_connection(('localhost', port), timeout=5)  # sends nothing
        try:
            with urllib.request.urlopen(f'http://localhost:{port}/', timeout=3) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            idle.close()
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_handler_has_a_socket_timeout(self):
        self.assertIsNotNone(ui_main.UIHandler.timeout)
        self.assertLessEqual(ui_main.UIHandler.timeout, 30)


if __name__ == '__main__':
    unittest.main()
