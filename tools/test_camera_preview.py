import argparse
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from tools.camera_preview import run, ChangeSnapshots
from tempfile import TemporaryDirectory
from crowd_app.communication import COMMUNICATION_ERROR_MESSAGE
from django.db.utils import OperationalError


class CameraPreviewTests(unittest.TestCase):
    def args(self, **changes):
        values = dict(source='test-input', timeout=1, capture_only=True,
                      headless=True, max_frames=1, model=Path(__file__),
                      conf=0.25, iou=0.7, imgsz=640, device='cpu', save_changes=False,
                      max_images=2, output_dir=Path('.camera-runtime/test'),
                      save_db=False, location_id=None, interval=300, max_records=0)
        return argparse.Namespace(**(values | changes))

    @patch('cv2.VideoCapture')
    def test_open_failure_is_error_and_releases_capture(self, factory):
        capture = factory.return_value
        capture.isOpened.return_value = False
        with self.assertLogs(level='ERROR') as logs:
            self.assertEqual(run(self.args()), 1)
        self.assertIn('nothing saved', logs.output[0])
        self.assertIn(COMMUNICATION_ERROR_MESSAGE, logs.output[0])
        capture.read.assert_not_called()
        capture.release.assert_called_once()

    @patch('cv2.VideoCapture')
    def test_read_failure_is_not_counted_as_zero(self, factory):
        capture = factory.return_value
        capture.isOpened.return_value = True
        capture.read.return_value = (False, None)
        with patch('ultralytics.YOLO') as model, self.assertLogs(level='ERROR') as logs:
            self.assertEqual(run(self.args(capture_only=False)), 1)
        model.assert_not_called()
        self.assertTrue(any(COMMUNICATION_ERROR_MESSAGE in line for line in logs.output))
        capture.release.assert_called_once()

    def test_database_connection_failure_is_reported_before_camera_start(self):
        with patch('tools.db_recording.CrowdRecorder', side_effect=OperationalError(2003, 'private credentials')), \
             patch('cv2.VideoCapture') as capture, self.assertLogs(level='ERROR') as logs:
            self.assertEqual(run(self.args(save_db=True, location_id=1)), 1)
        capture.assert_not_called()
        self.assertTrue(any(COMMUNICATION_ERROR_MESSAGE in line for line in logs.output))
        self.assertFalse(any('private credentials' in line for line in logs.output))

    @patch('cv2.VideoCapture')
    def test_stream_disconnect_does_not_save_zero_after_success(self, factory):
        frame = np.zeros((100, 160, 3), dtype=np.uint8)
        factory.return_value.isOpened.return_value = True
        factory.return_value.read.side_effect = [(True, frame), (False, None)]
        model = MagicMock()
        model.names = {0: 'person'}
        result = MagicMock()
        result.boxes = [object()]
        result.plot.return_value = frame.copy()
        model.predict.return_value = [result]
        with patch('ultralytics.YOLO', return_value=model), \
             patch('tools.db_recording.CrowdRecorder') as writer, self.assertLogs(level='ERROR') as logs:
            self.assertEqual(run(self.args(capture_only=False, save_db=True, location_id=1, max_frames=3)), 1)
            writer.return_value.save.assert_called_once()
            self.assertEqual(writer.return_value.save.call_args.args[0], 1)
        self.assertTrue(any(COMMUNICATION_ERROR_MESSAGE in line for line in logs.output))
        factory.return_value.release.assert_called_once()

    @patch('cv2.VideoCapture')
    def test_db_disconnect_during_save_is_reported_without_retry(self, factory):
        frame = np.zeros((100, 160, 3), dtype=np.uint8)
        factory.return_value.isOpened.return_value = True
        factory.return_value.read.return_value = (True, frame)
        model = MagicMock()
        model.names = {0: 'person'}
        result = MagicMock()
        result.boxes = [object()]
        model.predict.return_value = [result]
        with patch('ultralytics.YOLO', return_value=model), \
             patch('tools.db_recording.CrowdRecorder') as writer, self.assertLogs(level='ERROR') as logs:
            writer.return_value.save.side_effect = OperationalError(2013, 'connection lost')
            self.assertEqual(run(self.args(capture_only=False, save_db=True, location_id=1)), 1)
            writer.return_value.save.assert_called_once()
        self.assertTrue(any(COMMUNICATION_ERROR_MESSAGE in line for line in logs.output))
        factory.return_value.release.assert_called_once()

    @patch('cv2.VideoCapture')
    def test_inference_only_requests_person_and_does_not_save(self, factory):
        frame = np.zeros((100, 160, 3), dtype=np.uint8)
        capture = factory.return_value
        capture.isOpened.return_value = True
        capture.read.return_value = (True, frame)
        model = MagicMock()
        model.names = {0: 'person', 1: 'bicycle'}
        result = MagicMock()
        result.boxes = [object(), object()]
        result.plot.return_value = frame.copy()
        model.predict.return_value = [result]
        with patch('ultralytics.YOLO', return_value=model), self.assertLogs(level='INFO') as logs:
            self.assertEqual(run(self.args(capture_only=False)), 0)
        self.assertEqual(model.predict.call_args.kwargs['classes'], [0])
        self.assertFalse(model.predict.call_args.kwargs['save'])
        self.assertEqual(model.predict.call_args.kwargs['iou'], 0.7)
        self.assertTrue(any('persons=2 (not saved)' in line for line in logs.output))
        capture.release.assert_called_once()

    def test_change_snapshots_initial_change_and_limit(self):
        test_root = Path('.camera-runtime/test')
        test_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=test_root.resolve()) as directory:
            saver = ChangeSnapshots(self.args(output_dir=Path(directory)))
            frame = np.zeros((80, 120, 3), dtype=np.uint8)
            result = MagicMock()
            result.plot.return_value = frame.copy()
            result.boxes.xyxy.cpu.return_value.tolist.return_value = []
            result.boxes.conf.cpu.return_value.tolist.return_value = []
            for count in (6, 6, 7, 6, 7):
                saver.consider(frame, result, count)
            self.assertEqual(saver.saved, 2)
            self.assertEqual(len(list(saver.directory.glob('*.jpg'))), 2)
            self.assertEqual(len(list(saver.directory.glob('*.npz'))), 2)
            self.assertTrue((saver.directory / '002_6-to-7.jpg').exists())

    @patch('cv2.VideoCapture')
    def test_successful_zero_is_saved_when_explicitly_enabled(self, factory):
        frame = np.zeros((100, 160, 3), dtype=np.uint8)
        factory.return_value.isOpened.return_value = True
        factory.return_value.read.return_value = (True, frame)
        model = MagicMock()
        model.names = {0: 'person'}
        result = MagicMock()
        result.boxes = []
        result.plot.return_value = frame.copy()
        model.predict.return_value = [result]
        with patch('ultralytics.YOLO', return_value=model), patch('tools.db_recording.CrowdRecorder') as writer:
            self.assertEqual(run(self.args(capture_only=False, save_db=True, location_id=1)), 0)
            self.assertEqual(writer.return_value.save.call_args.args[0], 0)

    @patch('cv2.VideoCapture')
    def test_inference_failure_does_not_save(self, factory):
        frame = np.zeros((100, 160, 3), dtype=np.uint8)
        factory.return_value.isOpened.return_value = True
        factory.return_value.read.return_value = (True, frame)
        model = MagicMock()
        model.names = {0: 'person'}
        model.predict.side_effect = RuntimeError('Inference failure')
        with patch('ultralytics.YOLO', return_value=model), patch('tools.db_recording.CrowdRecorder') as writer:
            with self.assertRaises(RuntimeError):
                run(self.args(capture_only=False, save_db=True, location_id=1))
            writer.return_value.save.assert_not_called()

    @patch('cv2.VideoCapture')
    def test_interval_does_not_save_every_frame(self, factory):
        frame = np.zeros((100, 160, 3), dtype=np.uint8)
        factory.return_value.isOpened.return_value = True
        factory.return_value.read.return_value = (True, frame)
        model = MagicMock()
        model.names = {0: 'person'}
        result = MagicMock()
        result.boxes = [object()]
        result.plot.return_value = frame.copy()
        model.predict.return_value = [result]
        with patch('ultralytics.YOLO', return_value=model), patch('tools.db_recording.CrowdRecorder') as writer, patch('tools.camera_preview.time.monotonic', return_value=100):
            self.assertEqual(run(self.args(capture_only=False, save_db=True, location_id=1, max_frames=3)), 0)
            writer.return_value.save.assert_called_once()
            model.predict.assert_called_once()

    def test_live_uses_one_input_and_publishes_during_single_frame_inference(self):
        predicting, offered = Event(), Event()
        frame = np.full((48, 64, 3), 100, np.uint8)
        capture = MagicMock()
        reads = 0

        def read():
            nonlocal reads
            reads += 1
            if reads == 1:
                return True, frame.copy()
            if reads == 2 and predicting.wait(2):
                return True, frame.copy()
            return False, None

        def predict(image, **kwargs):
            self.assertTrue((image[:10, :10] == 0).all())
            predicting.set()
            self.assertTrue(offered.wait(2))
            result = MagicMock()
            result.boxes = [object()]
            result.plot.return_value = image.copy()
            return [result]

        capture.read.side_effect = read
        model = MagicMock()
        model.names = {0: 'person'}
        model.predict.side_effect = predict
        args = self.args(live=True, mosaic_columns=64, capture_only=False, save_db=True, location_id=1)
        mask = {'width': 64, 'height': 48, 'rectangles': [[0, 0, 10, 10]]}
        with patch('cv2.VideoCapture', return_value=capture) as open_camera, \
             patch('tools.camera_preview.load_mask', return_value=mask), \
             patch('ultralytics.YOLO', return_value=model), patch('tools.db_recording.CrowdRecorder') as writer, \
             patch('tools.live_camera.LivePublisher') as publisher:
            publisher.return_value.offer.side_effect = lambda *args: offered.set()
            self.assertEqual(run(args), 0)
            open_camera.assert_called_once()
            np.testing.assert_array_equal(publisher.return_value.offer.call_args.args[1], frame)
            writer.return_value.save.assert_called_once()
            model.predict.assert_called_once()
        capture.release.assert_called_once()


if __name__ == '__main__':
    unittest.main()
