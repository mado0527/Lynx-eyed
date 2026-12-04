from http.client import HTTPConnection
from threading import Event
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from crowd_app import live_frames
from tools.live_camera import LivePublisher, mosaic_jpeg


class LiveCameraTests(unittest.TestCase):
    def test_full_image_pixelation_preserves_measurement_input(self):
        shape = (120, 160, 3)
        frame = np.random.default_rng(10).integers(0, 256, shape, dtype=np.uint8)
        original = frame.copy()
        jpeg = mosaic_jpeg(frame, 8)
        shown = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(frame, original)
        self.assertEqual(shown.shape, shape)
        self.assertLess(shown.std(), original.std() / 10)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)

    def test_relay_replaces_frames_expires_by_capture_time_and_recovers(self):
        frame = np.full((32, 64, 3), 40, np.uint8)
        with LivePublisher(16, port=0) as publisher, patch.object(live_frames, 'RELAY_PORT', publisher.server.server_port):
            self.assertIsNone(live_frames.read_frame(1))
            # A browser cannot fetch the private relay directly.
            conn = HTTPConnection('127.0.0.1', publisher.server.server_port, timeout=1)
            try:
                conn.request('GET', '/frame')
                self.assertEqual(conn.getresponse().status, 403)
            finally:
                conn.close()
            publisher.offer(time.monotonic(), frame)
            self.wait_for(publisher.latest)
            first = live_frames.read_frame(1)[0]
            # Even when a different location maps to this port it cannot read the frame.
            self.assertIsNone(live_frames.read_frame(10001))
            self.assertEqual(live_frames.read_frame(1)[0], first)
            with patch('tools.live_camera.mosaic_jpeg', side_effect=ValueError):
                publisher.offer(time.monotonic(), frame)
                self.wait_for(lambda: publisher.latest() is None)
                self.assertIsNone(live_frames.read_frame(1))
            publisher.offer(time.monotonic(), frame + 100)
            self.wait_for(publisher.latest)
            self.assertNotEqual(live_frames.read_frame(1)[0], first)
            with patch('time.monotonic', return_value=time.monotonic() + live_frames.MAX_AGE + 1):
                self.assertIsNone(live_frames.read_frame(1))

    def test_disconnect_during_encode_cannot_republish_old_frame(self):
        started, resume = Event(), Event()
        def slow_encode(*args):
            started.set()
            resume.wait(2)
            return b'old'
        with LivePublisher(16, port=0) as publisher, patch('tools.live_camera.mosaic_jpeg', side_effect=slow_encode):
            publisher.offer(time.monotonic(), object())
            self.assertTrue(started.wait(2))
            publisher.clear()
            resume.set()
            publisher.stop.set()
            publisher.worker.join(2)
            self.assertFalse(publisher.worker.is_alive())
            self.assertIsNone(publisher.latest())
