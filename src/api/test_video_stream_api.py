#!/usr/bin/env python3
"""Integration tests for MJPEG video streaming endpoint."""

import os
import sys
import threading
import time
import unittest
import urllib.request
from http.server import HTTPServer

sys.path.insert(0, os.path.dirname(__file__))

from main import APIHandler


class TestVideoStreamAPI(unittest.TestCase):
    """Tests video streaming response contract."""

    @classmethod
    def setUpClass(cls):
        os.environ['API_HOST'] = 'localhost'
        os.environ['API_PORT'] = '0'  # S1-1: server binds an ephemeral port
        cls.server = HTTPServer(('localhost', 0), APIHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.5)
        cls.base = f'http://localhost:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_video_stream_content_type_and_frame_boundary(self):
        with urllib.request.urlopen(f'{self.base}/video/stream?frames=1', timeout=5) as response:
            content_type = response.headers.get('Content-Type', '')
            body = response.read()

        self.assertIn('multipart/x-mixed-replace', content_type)
        self.assertIn(b'--frame', body)
        self.assertIn(b'Content-Type: image/jpeg', body)

    def test_video_stats_endpoint(self):
        urllib.request.urlopen(f'{self.base}/video/stream?frames=1', timeout=5).read()
        with urllib.request.urlopen(f'{self.base}/video/stats', timeout=5) as response:
            payload = response.read().decode('utf-8')

        self.assertIn('"fps"', payload)
        self.assertIn('"frames_total"', payload)
        self.assertIn('"active"', payload)


if __name__ == '__main__':
    unittest.main()
