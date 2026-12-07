from argparse import Namespace
from collections import deque
from datetime import datetime, timedelta, timezone
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from tools.camera_preview import parse_args
from tools.camera_window import LatestFrames, run_windows


class ScriptedStream:
    """Advance a simulated monotonic clock on reads, including periods with no frames."""
    epoch = datetime(2026, 11, 26, tzinfo=timezone.utc)
    playback_fps = 25

    def __init__(self, events, end):
        self.events = deque(events)
        self.end = end
        self.now = 10.0
        self.ended = False

    def take(self, timeout):
        until = self.now + timeout
        if self.events and self.events[0][0] <= until:
            acquired, count = self.events.popleft()
            self.now = max(self.now, acquired)
            if count is None:  # missed read
                return None
            frame = np.full((2, 2, 3), count, dtype=np.uint8)
            return acquired, self.epoch + timedelta(seconds=acquired), frame
        self.now = until
        self.ended = self.now >= self.end
        return None


class CameraWindowTests(unittest.TestCase):
    def measure(self, events, end=15.2, recorder=None, inference_seconds=0):
        reader = ScriptedStream(events, end)
        args = Namespace(measurement_window=5, interval=2, max_records=0, max_frames=0,
                         headless=True, conf=.35, iou=.6, imgsz=320, device='cpu')
        mask = {'width': 2, 'height': 2, 'rectangles': [[0, 0, 1, 1]]}
        model = MagicMock()

        def predict(frame, **settings):
            self.assertEqual(int(frame[0, 0, 0]), 0)  # configured mask on every prediction
            self.assertEqual(settings, dict(classes=[0], conf=.35, iou=.6, imgsz=320,
                                            device='cpu', verbose=False, save=False))
            reader.now += inference_seconds
            n = int(frame[1, 1, 0])
            if n == 255:
                raise RuntimeError('failed prediction')
            return [Namespace(boxes=range(n))]

        model.predict.side_effect = predict
        with patch('tools.camera_window.time.monotonic', side_effect=lambda: reader.now), self.assertLogs(level='INFO') as log:
            self.assertEqual(run_windows(args, reader, model, mask, recorder, None, '', 'test'), 0)
        return model.predict.call_count, '\n'.join(log.output)

    def test_spike_one_save_with_last_successful_acquisition_time(self):
        writer = MagicMock()
        attempts, log = self.measure([(9.9, 42), (10.1, 6), (10.5, 6), (11, 7),
                                      (12, 6), (13, 6), (14, None), (14.5, 255)], recorder=writer)
        self.assertEqual(attempts, 6)
        self.assertIn('valid=5 elapsed=5.00s min=6 median=6 max=7 adopted=6', log)
        writer.save.assert_called_once_with(6, ScriptedStream.epoch + timedelta(seconds=13))

    def test_zero_and_even_half_up_in_separate_windows(self):
        writer = MagicMock()
        attempts, log = self.measure([(10.2, 0), (11, 0), (12, 0), (16, 99),
                                      (17.2, 6), (18, 7), (19, 6), (20, 7)],
                                     end=22.2, recorder=writer)
        self.assertEqual(attempts, 7)
        self.assertEqual([c.args[0] for c in writer.save.call_args_list], [0, 7])
        self.assertIn('median=6.5 max=7 adopted=7', log)

    def test_missing_windows_do_not_write_and_next_window_recovers(self):
        writer = MagicMock()
        _, log = self.measure([(10.1, None), (17.2, 0), (18, 255), (19, 2),
                               (24.2, 4), (25, 4), (28, 4)], end=29.2, recorder=writer)
        self.assertIn('valid=0 elapsed=5.00s min=- median=- max=- adopted=missing', log)
        self.assertIn('valid=2 elapsed=5.00s min=0 median=1.0 max=2 adopted=missing', log)
        writer.save.assert_called_once_with(4, ScriptedStream.epoch + timedelta(seconds=28))

    def test_slow_inference_finishes_in_flight_without_starting_an_extra_prediction(self):
        attempts, log = self.measure([(10.1, 8), (12.4, 8), (14.7, 8), (15.1, 1)],
                                     end=18, inference_seconds=2)
        self.assertEqual(attempts, 3)
        self.assertIn('valid=3 elapsed=6.70s min=8 median=8 max=8 adopted=8', log)

    def test_latest_slot_overwrites_consumed_once_and_recovers_from_bad_read(self):
        ready, finish = Event(), Event()
        frames = iter([(False, None)] + [(True, np.full((1, 1), n)) for n in (1, 2, 3)])

        def read():
            item = next(frames, None)
            if item is not None:
                return item
            ready.set()  # all three frames have been published
            finish.wait(3)
            return False, None

        capture = MagicMock()
        capture.read.side_effect = read
        reader = LatestFrames(capture)
        reader.thread.start()
        try:
            self.assertTrue(ready.wait(3))
            _, acquired_at, frame = reader.take(0)
            self.assertIsNotNone(acquired_at.tzinfo)
            self.assertEqual(frame.item(), 3)
            self.assertIsNone(reader.take(0))
        finally:
            finish.set()
            reader.close()

    def test_window_is_opt_in(self):
        with patch('sys.argv', ['camera_preview.py', '--source', 'test.mjpeg']):
            self.assertIsNone(parse_args().measurement_window)
        with patch('sys.argv', ['camera_preview.py', '--source', 'test.mjpeg', '--measurement-window', '5']):
            args = parse_args()
            self.assertEqual(args.measurement_window, 5)
            self.assertFalse(args.save_db)
