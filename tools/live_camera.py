"""Publish only the newest mosaicked JPEG in RAM, independently of YOLO and viewers."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
from threading import Event, Lock, Thread
import time

import cv2

from crowd_app.live_frames import MAX_AGE, MAX_BYTES, RELAY_HOST, relay_port


def mosaic_jpeg(frame, columns):
    image = frame.copy()
    height, width = image.shape[:2]
    block = max(6, width / columns)
    grid = cv2.resize(image, (max(1, int(width / block)), max(1, int(height / block))),
                      interpolation=cv2.INTER_AREA)
    scale = min(1, 960 / max(width, height))
    preview = cv2.resize(grid, (max(1, round(width * scale)), max(1, round(height * scale))),
                         interpolation=cv2.INTER_NEAREST)
    ok, encoded = cv2.imencode('.jpg', preview, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok or not 0 < encoded.size <= MAX_BYTES:
        raise ValueError('Could not encode mosaic')
    return encoded.tobytes()


class FrameHandler(BaseHTTPRequestHandler):
    timeout = 1

    def do_GET(self):
        if (self.path != f'/frame/{self.server.publisher.location_id}' or self.headers.get('X-Lynx-Reader') != 'django'
                or self.headers.get('Host') != f'{RELAY_HOST}:{self.server.server_port}'):
            self.send_error(403)
            return
        current = self.server.publisher.latest()
        self.send_response(200 if current else 204)
        self.send_header('Cache-Control', 'no-store')
        if current:
            self.send_header('X-Lynx-Location', str(self.server.publisher.location_id))
            acquired, jpeg = current
            self.send_header('X-Lynx-Captured', str(acquired))
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(jpeg)))
        self.end_headers()
        if current:
            self.wfile.write(jpeg)

    def log_message(self, *args):
        pass  # Frame polling is not an operational event.


class LocalRelay(ThreadingHTTPServer):
    allow_reuse_address = False


class LivePublisher:
    def __init__(self, columns, location_id=1, port=None):
        self.location_id = location_id
        self.columns = columns
        self.lock = Lock()
        self.stop = Event()
        self.pending = self.processed = None
        self.generation = 0
        self.server = LocalRelay((RELAY_HOST, relay_port(location_id) if port is None else port), FrameHandler)
        self.server.publisher = self
        self.worker = Thread(target=self._encode, name='live-mosaic')
        self.listener = Thread(target=self.server.serve_forever, name='live-relay')

    def offer(self, acquired, frame):
        # Capture publishes a new array per read. Measurement masking copies its input.
        with self.lock:
            self.pending = (acquired, frame)

    def clear(self):
        with self.lock:
            self.generation += 1
            self.pending = self.processed = None

    def latest(self):
        with self.lock:
            if self.processed and time.monotonic() - self.processed[0] < MAX_AGE:
                return self.processed
        return None

    def _encode(self):
        failed = False
        while not self.stop.wait(0.2):
            with self.lock:
                packet, self.pending = self.pending, None
                generation = self.generation
            if packet is None:
                continue
            acquired, frame = packet
            try:
                result = (acquired, mosaic_jpeg(frame, self.columns))
                failed = False
            except Exception as exc:
                result = None
                if not failed:
                    logging.warning('Live mosaic unavailable (%s)', type(exc).__name__)
                failed = True
            with self.lock:
                if generation == self.generation:
                    self.processed = result

    def __enter__(self):
        self.worker.start()
        self.listener.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.clear()
        self.server.shutdown()
        self.server.server_close()
        self.listener.join()
        self.worker.join()
