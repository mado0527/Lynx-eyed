"""Tests for camera operations state transitions and daily log rotation."""
import argparse
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.camera_operations import CameraOperations, camera_identifier


class CameraOperationsTests(unittest.TestCase):
    @staticmethod
    def _cv2_stub():
        return SimpleNamespace(
            CAP_FFMPEG=1, CAP_PROP_OPEN_TIMEOUT_MSEC=2, CAP_PROP_READ_TIMEOUT_MSEC=3,
            FONT_HERSHEY_SIMPLEX=0,
            rectangle=lambda *args, **kwargs: None,
            putText=lambda *args, **kwargs: None,
        )

    def test_camera_preview_success_failure_then_restart_records_one_recovery(self):
        class Frame:
            shape = (2, 3, 3)
            size = 18

            def copy(self):
                return self

        frame = Frame()
        cv2_stub = self._cv2_stub()
        args = argparse.Namespace(
            compare_mask=False, select_mask=None, image=None, save_db=False,
            source="http://user:secret@example.test/stream?token=hidden", timeout=1,
            capture_only=True, headless=True, max_frames=3, model=Path(__file__),
            mask_config=None, save_changes=False, output_dir=Path("."), max_images=1,
            conf=0.25, iou=0.7, imgsz=640, device="cpu", location_id=None,
            interval=300, max_records=0,
        )
        with tempfile.TemporaryDirectory() as directory:
            first_capture = SimpleNamespace(
                isOpened=lambda: True, read=unittest.mock.Mock(side_effect=[(True, frame), (False, None)]),
                release=unittest.mock.Mock(),
            )
            cv2_stub.VideoCapture = lambda *args, **kwargs: first_capture
            with patch.dict("sys.modules", {"cv2": cv2_stub}):
                from tools.camera_preview import run
                self.assertEqual(run(args, CameraOperations(Path(directory), "ops-pc", "c270")), 1)

                recovered_capture = SimpleNamespace(
                    isOpened=lambda: True, read=lambda: (True, frame), release=unittest.mock.Mock(),
                )
                cv2_stub.VideoCapture = lambda *args, **kwargs: recovered_capture
                args.max_frames = 1
                self.assertEqual(run(args, CameraOperations(Path(directory), "ops-pc", "c270")), 0)

            log = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8")
            self.assertEqual(log.count("event=video_acquisition_failed"), 1)
            self.assertEqual(log.count("event=communication_error"), 1)
            self.assertEqual(log.count("event=recovered"), 1)
            self.assertRegex(
                log.splitlines()[0],
                r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4} INFO event=",
            )
            self.assertNotIn("secret", log)
            self.assertNotIn("hidden", log)

    def test_read_timeout_is_not_logged_twice_as_communication_error(self):
        class Frame:
            shape = (2, 3, 3)
            size = 18

            def copy(self):
                return self

        capture = SimpleNamespace(
            isOpened=lambda: True,
            read=unittest.mock.Mock(side_effect=TimeoutError("secret token should not be logged")),
            release=lambda: None,
        )
        cv2_stub = self._cv2_stub()
        cv2_stub.VideoCapture = lambda *args, **kwargs: capture
        args = argparse.Namespace(
            compare_mask=False, select_mask=None, image=None, save_db=False,
            source="test-input", timeout=1, capture_only=True, headless=True,
            max_frames=0, model=Path(__file__), mask_config=None,
            save_changes=False, output_dir=Path("."), max_images=1,
            conf=0.25, iou=0.7, imgsz=640, device="cpu", location_id=None,
            interval=300, max_records=0,
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict("sys.modules", {"cv2": cv2_stub}):
            from tools.camera_preview import run
            self.assertEqual(run(args, CameraOperations(Path(directory), "ops-pc", "c270")), 1)
            log = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8")
            self.assertEqual(log.count("event=communication_error"), 1)
            self.assertNotIn("secret", log)

    def test_successful_zero_person_inference_is_logged_as_healthy_camera(self):
        class Frame:
            shape = (2, 3, 3)
            size = 18

            def copy(self):
                return self

        frame = Frame()
        capture = SimpleNamespace(isOpened=lambda: True, read=lambda: (True, frame), release=lambda: None)
        model = SimpleNamespace(
            names={0: "person"},
            predict=lambda *args, **kwargs: [SimpleNamespace(boxes=[], plot=lambda: frame)],
        )
        cv2_stub = self._cv2_stub()
        cv2_stub.VideoCapture = lambda *args, **kwargs: capture
        args = argparse.Namespace(
            compare_mask=False, select_mask=None, image=None, save_db=False,
            source="test-input", timeout=1, capture_only=False, headless=True,
            max_frames=1, model=Path(__file__), mask_config=None,
            save_changes=False, output_dir=Path("."), max_images=1,
            conf=0.25, iou=0.7, imgsz=640, device="cpu", location_id=None,
            interval=300, max_records=0,
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "sys.modules", {"cv2": cv2_stub, "ultralytics": SimpleNamespace(YOLO=lambda *args, **kwargs: model)}
        ):
            from tools.camera_preview import run
            self.assertEqual(run(args, CameraOperations(Path(directory), "ops-pc", "c270")), 0)
            log = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8")
            self.assertIn("event=initial_frame_acquired", log)
            self.assertNotIn("event=video_acquisition_failed", log)

    def test_keyboard_interrupt_is_recorded_as_manual_stop(self):
        class Frame:
            shape = (2, 3, 3)
            size = 18

            def copy(self):
                return self

        frame = Frame()
        capture = SimpleNamespace(
            isOpened=lambda: True,
            read=unittest.mock.Mock(side_effect=[(True, frame), KeyboardInterrupt]),
            release=lambda: None,
        )
        cv2_stub = self._cv2_stub()
        cv2_stub.VideoCapture = lambda *args, **kwargs: capture
        args = argparse.Namespace(
            compare_mask=False, select_mask=None, image=None, save_db=False,
            source="test-input", timeout=1, capture_only=True, headless=True,
            max_frames=0, model=Path(__file__), mask_config=None,
            save_changes=False, output_dir=Path("."), max_images=1,
            conf=0.25, iou=0.7, imgsz=640, device="cpu", location_id=None,
            interval=300, max_records=0,
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict("sys.modules", {"cv2": cv2_stub}):
            from tools.camera_preview import run
            with self.assertRaises(KeyboardInterrupt):
                run(args, CameraOperations(Path(directory), "ops-pc", "c270"))
            log = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8")
            self.assertIn("detail=manual_interrupt", log)

    def test_failure_is_once_and_recovery_survives_process_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            first = CameraOperations(Path(directory), "ops-pc", "c270", backup_count=3)
            first.start()
            first.frame_acquired()
            first.acquisition_failed("frame_read_failed")
            first.acquisition_failed("frame_read_failed")
            first.close()

            restarted = CameraOperations(Path(directory), "ops-pc", "c270", backup_count=3)
            restarted.start()
            restarted.frame_acquired()
            restarted.stop("normal")
            restarted.close()

            lines = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(sum("event=video_acquisition_failed" in line for line in lines), 1)
            self.assertEqual(sum("event=communication_error" in line for line in lines), 1)
            self.assertEqual(sum("event=recovered" in line for line in lines), 1)
            self.assertEqual(sum("event=initial_frame_acquired" in line for line in lines), 1)
            self.assertIn("terminal_id=ops-pc camera_id=c270", "\n".join(lines))
            self.assertIn("event=monitoring_stopped", lines[-1])

    def test_initial_failure_has_no_recovery_until_a_frame_arrives(self):
        class Frame:
            shape = (2, 3, 3)
            size = 18

            def copy(self):
                return self

        frame = Frame()
        cv2_stub = self._cv2_stub()
        args = argparse.Namespace(
            compare_mask=False, select_mask=None, image=None, save_db=False,
            source="test-input", timeout=1, capture_only=True, headless=True,
            max_frames=1, model=Path(__file__), mask_config=None,
            save_changes=False, output_dir=Path("."), max_images=1,
            conf=0.25, iou=0.7, imgsz=640, device="cpu", location_id=None,
            interval=300, max_records=0,
        )
        with tempfile.TemporaryDirectory() as directory:
            failed_capture = SimpleNamespace(
                isOpened=lambda: False, read=unittest.mock.Mock(), release=unittest.mock.Mock(),
            )
            cv2_stub.VideoCapture = lambda *args, **kwargs: failed_capture
            with patch.dict("sys.modules", {"cv2": cv2_stub}):
                from tools.camera_preview import run
                self.assertEqual(run(args, CameraOperations(Path(directory), "ops-pc", "stream-a1")), 1)
                failed_capture.read.assert_not_called()

                recovered_capture = SimpleNamespace(
                    isOpened=lambda: True, read=lambda: (True, frame), release=unittest.mock.Mock(),
                )
                cv2_stub.VideoCapture = lambda *args, **kwargs: recovered_capture
                self.assertEqual(run(args, CameraOperations(Path(directory), "ops-pc", "stream-a1")), 0)

            lines = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(sum("event=video_acquisition_failed" in line for line in lines), 1)
            self.assertEqual(sum("event=recovered" in line for line in lines), 1)
            self.assertEqual(sum("event=initial_frame_acquired" in line for line in lines), 0)

    def test_empty_frame_success_is_not_a_failure_and_manual_stop_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            ops = CameraOperations(Path(directory), "ops-pc", "c270", backup_count=1)
            ops.start()
            # Operations logging observes valid frame acquisition, independent of person count.
            ops.frame_acquired()
            ops.stop("manual_interrupt")
            ops.close()
            log = (Path(directory) / "camera-operations.log").read_text(encoding="utf-8")
            self.assertIn("event=initial_frame_acquired", log)
            self.assertIn("detail=manual_interrupt", log)
            self.assertNotIn("event=video_acquisition_failed", log)
            self.assertNotIn("event=recovered", log)

    def test_daily_rotation_and_backup_limit_can_be_forced_without_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            ops = CameraOperations(Path(directory), "ops-pc", "c270", backup_count=1)
            for days_ago in (3, 2, 1):
                ops.handler.rolloverAt = int(time.time()) - days_ago * 86400
                ops._event("rotation_probe")
            ops.handler.flush()
            rotated = list(Path(directory).glob("camera-operations.log.*"))
            ops.close()
            self.assertEqual(len(rotated), 1)
            self.assertTrue((Path(directory) / "camera-operations.log").exists())

    def test_camera_id_is_stable_and_does_not_reveal_url(self):
        source = "http://user:password@example.test:8080/stream?token=private"
        identifier = camera_identifier(source)
        self.assertEqual(identifier, camera_identifier(source))
        self.assertNotIn("password", identifier)
        self.assertNotIn("private", identifier)

    def test_shared_capture_repeated_failure_and_live_recovery(self):
        from tools.camera_window import LatestFrames
        frame = SimpleNamespace(size=18)
        with tempfile.TemporaryDirectory() as directory:
            ops = CameraOperations(Path(directory), 'pc', 'camera')
            capture = unittest.mock.Mock()
            reader = LatestFrames(capture)
            capture.read.side_effect = iter([(True, frame), (False, None), (False, None),
                                             (True, frame)])
            reader.operations = ops
            reader.on_frame = lambda *_: reader.stop.set() if capture.read.call_count == 4 else None
            try:
                reader._read()
            finally:
                ops.close()
            log = (Path(directory) / 'camera-operations.log').read_text(encoding='utf-8')
            for event in ('initial_frame_acquired', 'video_acquisition_failed', 'communication_error', 'recovered'):
                self.assertEqual(log.count('event=' + event), 1)


if __name__ == "__main__":
    unittest.main()
