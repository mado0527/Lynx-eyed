"""Latest-frame capture and live measurement windows for the camera preview."""
import logging
import math
from datetime import datetime, timezone
from statistics import median
from threading import Condition, Event, Thread
import time

import cv2

from tools.camera_masking import apply_mask


class LatestFrames:
    """One reader owns capture.read(); consuming a frame empties the single slot."""

    def __init__(self, capture, playback_fps=None, publisher=None):
        self.capture = capture
        self.publisher = publisher
        self.on_frame = None
        self.operations = None
        self.reopen = None
        self.playback_fps = playback_fps
        self.condition = Condition()
        self.stop = Event()
        self.packet = None
        self.ended = False
        self.thread = Thread(target=self._read, name='camera-reader')

    def _read(self):
        next_frame = time.monotonic()
        read_failed = False
        try:
            while not self.stop.is_set():
                if self.playback_fps:
                    if self.stop.wait(max(0, next_frame - time.monotonic())):
                        break
                    next_frame += 1 / self.playback_fps
                try:
                    ok, frame = self.capture.read()
                except (cv2.error, OSError):
                    ok, frame = False, None
                acquired = time.monotonic()
                if not ok or frame is None or not frame.size:
                    if self.publisher and not read_failed:
                        self.publisher.clear()
                    if self.playback_fps:
                        break
                    if self.operations and not read_failed:
                        self.operations.acquisition_failed('frame_read_failed')
                    if not read_failed:
                        logging.warning('Frame acquisition failed; retrying. No sample produced.')
                    read_failed = True
                    if self.reopen:
                        with self.condition:
                            self.packet = None
                        if not self.stop.wait(1):
                            self.reopen()
                    else:
                        self.stop.wait(0.05)
                    continue
                read_failed = False
                if self.operations:
                    self.operations.frame_acquired()
                packet = (acquired, datetime.now(timezone.utc), frame)
                if self.on_frame:
                    self.on_frame(acquired, packet[1])
                if self.publisher:
                    self.publisher.offer(acquired, frame)
                with self.condition:
                    self.packet = packet
                    self.condition.notify()
        finally:
            if self.publisher:
                self.publisher.clear()
            with self.condition:
                self.ended = True
                self.condition.notify()

    def take(self, timeout):
        with self.condition:
            self.condition.wait_for(lambda: self.packet is not None or self.ended, timeout)
            packet, self.packet = self.packet, None
            return packet

    def close(self):
        self.stop.set()
        self.thread.join()  # Never release the FFmpeg capture during a native read.


def predict_people(model, frame, args):
    return model.predict(frame, classes=[0], conf=args.conf, iou=args.iou, imgsz=args.imgsz,
                         device=args.device, verbose=False, save=False)[0]


def save_count(recorder, count, measured_at):
    saved = recorder.save(count, measured_at)
    logging.info('DB saved: log_id=%d location_id=%d people=%d rate=%s measured_at=%s',
                 saved.pk, saved.location_id, count, saved.crowd_rate, saved.recorded_at.isoformat())


def finish_window(counts, elapsed, last_valid_at, recorder, complete=True):
    raw = median(counts) if counts else None
    adopted = math.floor(raw + 0.5) if complete and len(counts) >= 3 else None
    logging.info('Measurement: valid=%d elapsed=%.2fs min=%s median=%s max=%s adopted=%s',
                 len(counts), elapsed, min(counts, default='-'), raw if counts else '-',
                 max(counts, default='-'), adopted if adopted is not None else 'missing')
    if adopted is not None and recorder is not None:
        save_count(recorder, adopted, last_valid_at)
    return adopted


def run_windows(args, reader, model, mask, recorder, snapshots, window, status):
    start = time.monotonic()
    deadline = start + args.measurement_window
    counts = []
    last_valid_at = None
    last_count = None
    records = frames = 0
    while True:
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            last_count = finish_window(counts, now - start, last_valid_at, recorder)
            if last_count is not None and recorder is not None:
                records += 1
                if args.max_records and records >= args.max_records:
                    return 0
            # Match the single-frame recorder: wait from completion (including the save).
            start = time.monotonic() + args.interval
            deadline = None
        if deadline is None and now >= start:
            start = now
            deadline = start + args.measurement_window
            counts = []
            last_valid_at = None

        next_boundary = start if deadline is None else deadline
        packet = reader.take(min(0.1, max(0, next_boundary - time.monotonic())))
        if packet is None and reader.ended:
            if deadline is not None:
                now = time.monotonic()
                finish_window(counts, now - start, last_valid_at, recorder, complete=now >= deadline)
            if reader.playback_fps:
                return 0
            logging.error('Camera stopped delivering frames; stopping without a zero-count fallback.')
            return 1
        if packet is not None:
            acquired, recorded_at, frame = packet
            measuring = deadline is not None and start <= acquired < deadline and time.monotonic() < deadline
            if measuring or not args.headless:
                preview = apply_mask(frame, mask)
            if measuring:
                try:
                    result = predict_people(model, preview, args)
                    count = len(result.boxes)
                except Exception as exc:
                    logging.warning('Inference failed (%s); frame excluded.', type(exc).__name__)
                else:
                    counts.append(count)
                    last_valid_at = recorded_at
                    if snapshots:
                        snapshots.consider(frame, result, count)
                    if not args.headless:
                        preview = result.plot()
            if not args.headless:
                phase = f'Measuring: {len(counts)} valid' if deadline is not None else 'Waiting'
                last = last_count if last_count is not None else '-'
                text = f'{phase} | Last adopted: {last} | {status}'
                cv2.rectangle(preview, (0, 0), (preview.shape[1], 42), (25, 25, 25), -1)
                cv2.putText(preview, text, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
                cv2.imshow(window, preview)
            frames += 1
        stop = args.max_frames and frames >= args.max_frames
        if not args.headless:
            key = cv2.waitKey(1) & 0xff
            stop = stop or key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1
        if stop:
            if deadline is not None:
                now = time.monotonic()
                finish_window(counts, now - start, last_valid_at, recorder, complete=now >= deadline)
            return 0
