"""Camera preview; DB writes require --save-db and an explicit --location-id."""
import argparse
import logging
import math
import os
from pathlib import Path
import sys
import socket
import time
import json
from datetime import datetime, timezone
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / '.camera-runtime' / 'config'
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault('YOLO_CONFIG_DIR', str(CONFIG_DIR))
sys.path.insert(0, str(ROOT))
from tools.camera_masking import load_mask, apply_mask, select_mask, comparison_image, ComparisonEvidence
from crowd_app.communication import COMMUNICATION_ERROR_MESSAGE, is_communication_error
from tools.camera_operations import CameraOperations, camera_identifier


def parse_args():
    parser = argparse.ArgumentParser(description='OpenCV / YOLO11n preview. Optional exclusion masks; DB save is opt-in.')
    parser.add_argument('--mask-config', type=Path, help='JSON exclusion rectangles in original frame pixels')
    parser.add_argument('--select-mask', type=Path, help='Interactively select rectangles and create a NEW JSON file; no DB writes')
    parser.add_argument('--confirm-mask-in-terminal', action='store_true', help='Confirm selected rectangles in PowerShell instead of using S in the image window')
    parser.add_argument('--compare-mask', action='store_true', help='Compare identical frame before/after masking; local evidence only, NEVER DB')
    parser.add_argument('--source', default=os.environ.get('LYNX_CAMERA_SOURCE'))
    parser.add_argument('--terminal-id', default=os.getenv('LYNX_TERMINAL_ID') or socket.gethostname(),
                        help='運用PCの識別子（default: this PC name; env: LYNX_TERMINAL_ID）')
    parser.add_argument('--log-camera-id', default=None,
                        help='カメラ識別子（未指定時は入力元から秘密を含めず生成; env: LYNX_CAMERA_ID）')
    parser.add_argument('--log-dir', type=Path, default=Path(os.getenv('LYNX_CAMERA_LOG_DIR', str(ROOT / '.camera-runtime' / 'logs'))),
                        help='ローカル運用ログの保存先（env: LYNX_CAMERA_LOG_DIR）')
    parser.add_argument('--log-backup-count', type=int, default=int(os.getenv('LYNX_CAMERA_LOG_BACKUP_COUNT', '14')),
                        help='日次ログの保存世代数（env: LYNX_CAMERA_LOG_BACKUP_COUNT）')
    parser.add_argument('--image', type=Path, help='Local demo image; process once, NEVER write DB')
    parser.add_argument('--capture-only', action='store_true', help='Verify frame acquisition without loading YOLO')
    parser.add_argument('--headless', action='store_true', help='Verify without opening a preview window')
    parser.add_argument('--live', action='store_true', help='Share the latest mosaic with the local Django /live/ page')
    parser.add_argument('--mosaic-columns', type=int, default=224, help='Maximum mosaic columns (8-256); fewer = stronger')
    parser.add_argument('--max-frames', type=int, default=0, help='Stop after N successful frames; 0 means continuous')
    parser.add_argument('--timeout', type=float, default=8, help='Stream open/read timeout in seconds')
    parser.add_argument('--conf', type=float, default=0.25, help='Person confidence threshold')
    parser.add_argument('--iou', type=float, default=0.7, help='NMS IoU threshold')
    parser.add_argument('--save-changes', action='store_true', help='Save first frame and count changes locally')
    parser.add_argument('--max-images', type=int, default=20, help='Maximum annotated images per run')
    parser.add_argument('--output-dir', type=Path, default=ROOT / '.camera-runtime' / 'captures')
    parser.add_argument('--save-db', action='store_true', help='Explicitly enable MySQL recording')
    parser.add_argument('--camera-id', help='Registered live camera to monitor with --save-db')
    parser.add_argument('--device-id', type=int, help='Registered operating PC for --camera-id')
    parser.add_argument('--location-id', type=int, help='Required DB destination when save-db is enabled')
    parser.add_argument('--interval', type=float, default=300, help='Seconds after a measurement before the next (DB or window mode)')
    parser.add_argument('--measurement-window', type=float, metavar='SECONDS',
                        help='Use the median of at least 3 fresh detections over this many seconds (default: single frame)')
    parser.add_argument('--max-records', type=int, default=0, help='Stop after N DB records, 0 means continuous')
    parser.add_argument('--imgsz', type=int, default=640)
    parser.add_argument('--device', default='cpu')
    parser.add_argument('--model', type=Path, default=ROOT / '.camera-runtime' / 'models' / 'yolo11n.pt')
    args = parser.parse_args()
    if not args.image and not args.source:
        parser.error('Specify --source or set LYNX_CAMERA_SOURCE to the configured camera input.')
    if args.live and (not args.location_id or args.location_id < 1 or args.save_changes):
        parser.error('--live requires a positive --location-id and does not save images.')
    if args.camera_id is not None or args.device_id is not None:
        if not (args.camera_id and args.device_id and args.location_id and args.save_db
                and args.source and args.source.lower().startswith(('http://', 'https://', 'rtsp://'))
                and not (args.image or args.compare_mask or args.select_mask or args.capture_only)):
            parser.error('Camera monitoring requires a live stream, --save-db, --camera-id, --device-id and --location-id.')
    if not 8 <= args.mosaic_columns <= 256:
        parser.error('--mosaic-columns must be between 8 and 256')
    if args.live and (args.select_mask or args.compare_mask or args.image):
        parser.error('--live requires a camera or video source in preview or measurement mode')
    if args.measurement_window is not None:
        if not math.isfinite(args.measurement_window) or args.measurement_window <= 0:
            parser.error('--measurement-window must be finite and positive')
        if args.image or args.capture_only or args.compare_mask or args.select_mask:
            parser.error('--measurement-window requires stream detection; use --mask-config to apply a mask')
    if args.confirm_mask_in_terminal and not args.select_mask:
        parser.error('--confirm-mask-in-terminal requires --select-mask')
    if args.image and args.save_db:
        parser.error('Demo images cannot be combined with --save-db')
    if (args.compare_mask or args.select_mask) and args.save_db:
        parser.error('Mask comparison/selection cannot be combined with --save-db')
    if args.compare_mask and (args.mask_config is None or args.capture_only or args.select_mask):
        parser.error('--compare-mask requires --mask-config and detection mode')
    if args.select_mask and (args.headless or args.mask_config):
        parser.error('--select-mask requires a GUI and cannot be combined with --mask-config')
    if not math.isfinite(args.interval) or args.interval <= 0 or args.max_records < 0:
        parser.error('interval must be positive; max-records must be nonnegative')
    if args.save_db and (args.location_id is None or args.location_id <= 0 or args.capture_only):
        parser.error('--save-db requires a positive --location-id and detection mode')
    if not args.save_db and args.max_records:
        parser.error('--max-records requires --save-db')
    if args.timeout <= 0 or args.max_frames < 0 or args.imgsz <= 0 or not 0 < args.conf <= 1 or not 0 < args.iou <= 1 or args.max_images < 1:
        parser.error('timeout/imgsz/max-images must be positive, max-frames nonnegative, conf/iou in (0, 1]')
    if args.log_backup_count < 0:
        parser.error('--log-backup-count must be nonnegative')
    return args


class ImageInput:
    """Unicode-safe local image input with the capture interface."""
    def __init__(self, path):
        import cv2
        import numpy as np
        self.frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)

    def isOpened(self):
        return self.frame is not None and self.frame.size > 0

    def read(self):
        return self.isOpened(), self.frame

    def release(self):
        pass


class ChangeSnapshots:
    def __init__(self, args):
        self.args = args
        self.previous = None
        self.saved = 0
        self.directory = args.output_dir / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])

    def consider(self, frame, result, count):
        import cv2
        import numpy as np
        changed = count != self.previous
        previous = self.previous
        self.previous = count
        if not changed or self.saved >= self.args.max_images:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        stem = f'{self.saved + 1:03d}_{previous if previous is not None else "start"}-to-{count}'
        # Keep boxes unobscured; count and settings are in an extra top border.
        image = cv2.copyMakeBorder(result.plot(), 45, 0, 0, 0, cv2.BORDER_CONSTANT, value=(25, 25, 25))
        status = 'DB ENABLED' if self.args.save_db else 'NO DB SAVE'
        cv2.putText(image, f'Persons: {count} | conf={self.args.conf} iou={self.args.iou} | {status}',
                    (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
        if not cv2.imwrite(str(self.directory / (stem + '.jpg')), image):
            raise OSError('Snapshot write failed')
        self.saved += 1
        # Preserve original pixels for identical-frame comparison, not video recording.
        np.savez_compressed(self.directory / (stem + '.npz'), frame=frame)
        metadata = {
            'captured_at': datetime.now().astimezone().isoformat(),
            'previous_count': previous, 'count': count, 'conf': self.args.conf,
            'iou': self.args.iou, 'imgsz': self.args.imgsz, 'masking': bool(getattr(self.args, 'mask_config', None)),
            'mask_config': str(getattr(self.args, 'mask_config', None)),
            'model': self.args.model.name,
            'boxes': result.boxes.xyxy.cpu().tolist(),
            'scores': result.boxes.conf.cpu().tolist(),
        }
        (self.directory / (stem + '.json')).write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        logging.info('Count change %s -> %d: snapshot %d/%d saved to %s',
                     previous, count, self.saved, self.args.max_images, self.directory)
        if self.saved == self.args.max_images:
            logging.info('Image limit reached; preview continues without further saves. Existing images retained.')


def run(args, operations=None):
    operations = operations or getattr(args, 'operations', None)
    if operations:
        operations.start()
    try:
        if getattr(args, 'live', False):
            from tools.live_camera import LivePublisher
            try:
                publisher = LivePublisher(args.mosaic_columns, location_id=args.location_id)
            except OSError:
                logging.error('Cannot start local live relay (port in use or unavailable). Camera not opened.')
                result = 1
            else:
                with publisher:
                    result = _run(args, publisher=publisher, operations=operations)
        else:
            result = _run(args, operations=operations)
        if operations:
            operations.stop('normal' if result == 0 else 'error')
        return result
    except KeyboardInterrupt:
        if operations:
            operations.stop('manual_interrupt')
        raise
    except Exception as exc:
        if operations:
            if is_communication_error(exc):
                operations.communication_error(type(exc).__name__)
            operations.stop('error')
        if not is_communication_error(exc):
            raise
        logging.error('%s (communication failed: %s). No zero-count fallback; stopping.',
                      COMMUNICATION_ERROR_MESSAGE, type(exc).__name__)
        return 1
    finally:
        if operations:
            operations.close()


def _run(args, publisher=None, operations=None):
    import cv2
    from tools.camera_window import LatestFrames, predict_people, run_windows, save_count
    compare = getattr(args, 'compare_mask', False)
    selection = getattr(args, 'select_mask', None)
    image_path = getattr(args, 'image', None)
    if (compare or selection or image_path) and args.save_db:
        raise ValueError('Mask comparison/selection/demo images never permit DB writes')
    if image_path and not Path(image_path).is_file():
        logging.error('Image file not found: %s. Specify the actual filename and extension (.png / .jpg). No DB writes.', image_path)
        return 1
    recorder = None
    monitor = None
    records = 0
    if args.save_db:
        sys.path.insert(0, str(ROOT))
        from tools.db_recording import CrowdRecorder
        recorder = CrowdRecorder(args.location_id)
        if getattr(args, 'camera_id', None):
            from crowd_app.monitoring import FrameReporter
            try:
                monitor = FrameReporter(args.camera_id, args.device_id, args.location_id)
            except ValueError as exc:
                logging.error('%s', exc)
                return 1
        logging.info('DB enabled: location_id=%d name=%s interval=%ss',
                     recorder.location.pk, recorder.location.name, args.interval)
    timeout_ms = int(args.timeout * 1000)
    logging.info('Opening input (DB writes %s)', 'enabled' if recorder else 'disabled')
    capture_options = [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms,
        cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms,
    ]
    try:
        capture = ImageInput(image_path) if image_path else cv2.VideoCapture(args.source, cv2.CAP_FFMPEG, capture_options)
    except Exception:
        if operations:
            operations.acquisition_failed('input_open_error')
        raise
    reconnect = publisher is not None and '://' in args.source

    def reopen():
        capture.release()
        try:
            return capture.open(args.source, cv2.CAP_FFMPEG, capture_options)
        except (cv2.error, OSError):
            return False

    status = 'DB ENABLED' if recorder else 'NO DB SAVE'
    window = f'Lynx-eyed | Person preview | {status} | Q / Esc to stop'
    reader = None
    try:
        try:
            opened = capture.isOpened()
        except Exception:
            if operations:
                operations.acquisition_failed('input_open_check_error')
            raise
        if not opened:
            if operations:
                operations.acquisition_failed('input_open_failed')
            if not reconnect:
                logging.error('%s: Input open failed. No count produced; nothing saved.', COMMUNICATION_ERROR_MESSAGE)
                return 1
        while True:
            try:
                ok, frame = capture.read() if opened else (False, None)
            except Exception as exc:
                if operations:
                    operations.acquisition_failed('initial_frame_read_error')
                if not reconnect or not isinstance(exc, (cv2.error, OSError)):
                    raise
                ok, frame = False, None
            if ok and frame is not None and frame.size:
                break
            if operations:
                operations.acquisition_failed('initial_frame_read_failed')
            if not reconnect:
                logging.error('%s: First frame acquisition failed. Nothing saved.', COMMUNICATION_ERROR_MESSAGE)
                return 1
            time.sleep(1)
            opened = reopen()
        if operations:
            operations.frame_acquired()
        logging.info('Frame acquired: %dx%d', frame.shape[1], frame.shape[0])
        if monitor:
            monitor.acquired(time.monotonic(), datetime.now(timezone.utc))
        if selection:
            if Path(selection).exists():
                logging.error('Mask file already exists: %s. Use a new filename; existing settings are retained.', selection)
                return 1
            logging.info('Drag exclusion regions; Enter/Space accepts each, Esc finishes. S confirms save; Esc cancels. No DB writes.')
            saved_mask = select_mask(frame, selection, confirm_in_terminal=getattr(args, 'confirm_mask_in_terminal', False))
            logging.info('Mask configuration %s: %s', 'saved' if saved_mask else 'cancelled', selection)
            return 0
        try:
            mask = load_mask(getattr(args, 'mask_config', None), frame.shape)
        except FileNotFoundError:
            logging.error('Mask file not found: %s. First use --select-mask with this image, then press S in the confirmation window to save.', getattr(args, 'mask_config', None))
            return 1
        except (ValueError, OSError) as exc:
            logging.error('Mask configuration rejected (%s). Verify file format, coordinates and input resolution; nothing saved.', type(exc).__name__)
            return 1
        mask_label = 'Masked' if mask['rectangles'] else 'No masking'
        logging.info('Exclusion rectangles=%d; coordinates are not automatically chosen', len(mask['rectangles']))
        measured_at = datetime.now(timezone.utc)
        window_seconds = getattr(args, 'measurement_window', None)
        if window_seconds or publisher or monitor:
            playback_fps = None
            if '://' not in args.source and Path(args.source).is_file():
                playback_fps = capture.get(cv2.CAP_PROP_FPS)
                if not math.isfinite(playback_fps) or playback_fps <= 0:
                    logging.error('Cannot pace this recording: missing frame rate.')
                    return 1
            reader = LatestFrames(capture, playback_fps, publisher)
            reader.operations = operations
            if reconnect:
                reader.reopen = reopen
            if monitor:
                reader.on_frame = monitor.acquired
            if not playback_fps:
                reader.thread.start()  # Drain the live stream even while YOLO loads.
        model = None
        if not args.capture_only:
            if not args.model.is_file():
                logging.error('Model is missing. Download the official yolo11n.pt to the documented local path.')
                return 1
            from ultralytics import YOLO
            model = YOLO(str(args.model), task='detect')
            if model.names.get(0) != 'person':
                logging.error('Model class 0 is not person; stopping.')
                return 1
        if not args.headless:
            cv2.namedWindow(window, cv2.WINDOW_NORMAL)
            cv2.resizeWindow(window, 960, 540)
        frames = 0
        last_log = 0
        snapshots = ChangeSnapshots(args) if args.save_changes and model is not None and not compare else None
        evidence = ComparisonEvidence(args, mask) if compare else None
        logging.info('Detection settings: confidence=%s NMS IoU=%s', args.conf, args.iou)
        if reader is not None and reader.playback_fps:
            reader.thread.start()
        if window_seconds:
            logging.info('Measurement window=%ss interval=%ss; minimum 3 valid frames | %s | %s',
                         args.measurement_window, args.interval, mask_label, status)
            return run_windows(args, reader, model, mask, recorder, snapshots, window, status)
        next_measurement = 0
        count = None
        while True:
            if model is None:
                preview = apply_mask(frame, mask)
                text = f'Capture OK | {mask_label} | NO DB SAVE'
            elif recorder is None or time.monotonic() >= next_measurement:
                masked = apply_mask(frame, mask)
                before = predict_people(model, frame.copy(), args) if compare else None
                result = predict_people(model, masked, args)
                count = len(result.boxes)
                if recorder is not None:
                    save_count(recorder, count, measured_at)
                    records += 1
                    next_measurement = time.monotonic() + args.interval
                preview = result.plot()
                if compare:
                    preview = comparison_image(before, result)
                    evidence.consider(frame, before, result, preview, measured_at)
                    if frames == 0 or time.monotonic() - last_log >= 2:
                        logging.info('Same-frame comparison: before=%d masked=%d; NO DB SAVE', len(before.boxes), count)
                if snapshots is not None:
                    snapshots.consider(frame, result, count)
                text = f'Persons: {count} | {mask_label} | {status}'
                if time.monotonic() - last_log >= 2 or frames == 0:
                    logging.info('Inference OK: persons=%d (%s)', count, 'DB saved' if recorder else 'not saved')
                    last_log = time.monotonic()
            else:
                preview = apply_mask(frame, mask)
                text = f'Last measured: {count} | Waiting for next measurement | {mask_label} | {status}'
            if not compare:
                cv2.rectangle(preview, (0, 0), (preview.shape[1], 42), (25, 25, 25), -1)
                cv2.putText(preview, text, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
            frames += 1
            if not args.headless:
                cv2.imshow(window, preview)
                key = cv2.waitKey(0 if image_path else 1) & 0xFF
                if key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                    break
            if image_path:
                break
            if args.max_frames and frames >= args.max_frames:
                break
            if args.max_records and records >= args.max_records:
                break
            if reader is not None:
                packet = reader.take(args.timeout)
                while reconnect and packet is None and not reader.ended:
                    packet = reader.take(args.timeout)
                if packet is None:
                    if reader.ended and reader.playback_fps:
                        break
                    logging.error('%s: No new camera frame; stopping.', COMMUNICATION_ERROR_MESSAGE)
                    return 1
                _, measured_at, frame = packet
                continue
            try:
                ok, frame = capture.read()
            except Exception:
                if operations:
                    operations.acquisition_failed('frame_read_error')
                raise
            if not ok or frame is None or not frame.size:
                if operations:
                    operations.acquisition_failed('frame_read_failed')
                logging.error('%s: Frame read failed; not treated as zero persons. Stopping without saving.', COMMUNICATION_ERROR_MESSAGE)
                return 1
            if operations:
                operations.frame_acquired()
            measured_at = datetime.now(timezone.utc)
        logging.info('Preview finished: %d frames; DB records=%d; snapshot images=%d', frames, records, snapshots.saved if snapshots else 0)
        if evidence:
            logging.info('Comparison evidence: %d/%d pairs at %s (NO DB SAVE)', evidence.saved, args.max_images, evidence.directory)
        return 0
    finally:
        if publisher:
            publisher.clear()
        if reader is not None and reader.thread.ident is not None:
            reader.close()
        capture.release()
        if not args.headless:
            cv2.destroyAllWindows()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        args = parse_args()
        operations = None if args.image else CameraOperations(
            args.log_dir, args.terminal_id, camera_identifier(args.source, args.log_camera_id or args.camera_id or os.getenv("LYNX_CAMERA_ID")), args.log_backup_count
        )
        if args.save_db:
            log_dir = args.log_dir
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / ('recording-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8] + '.log')
            handler = logging.FileHandler(log_path, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
            logging.getLogger().addHandler(handler)
            logging.info('Local recording log: %s', log_path)
        sys.exit(run(args, operations))
    except KeyboardInterrupt:
        logging.info('Stopped by Ctrl+C. Previously saved records are retained.')
    except Exception as exc:
        logging.error('Process failed (%s). No zero-count fallback; no further records saved.', type(exc).__name__)
        sys.exit(1)
