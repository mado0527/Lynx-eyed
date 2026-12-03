"""Local, credential-safe operations logging for the camera receiver."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import socket
from logging.handlers import TimedRotatingFileHandler


def safe_identifier(value: str, *, fallback: str, limit: int = 64) -> str:
    """Keep identifiers single-line and bounded before writing them to logs."""
    text = re.sub(r"[^A-Za-z0-9_.:-]", "_", str(value).strip())[:limit]
    return text or fallback


def camera_identifier(source: str, explicit: str | None = None) -> str:
    """Return a stable camera ID without ever exposing a stream URL."""
    if explicit:
        return safe_identifier(explicit, fallback="camera")
    digest = hashlib.sha256(source.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"stream-{digest}"


def configure_operations_logger(log_dir: Path, backup_count: int) -> tuple[logging.Logger, TimedRotatingFileHandler]:
    """Configure the dedicated daily-rotating local operations log."""
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("lynx_camera_operations")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for old_handler in list(logger.handlers):
        logger.removeHandler(old_handler)
        old_handler.close()
    handler = TimedRotatingFileHandler(
        log_dir / "camera-operations.log", when="midnight", interval=1,
        backupCount=backup_count, encoding="utf-8", delay=True,
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z"
    ))
    logger.addHandler(handler)
    return logger, handler


class CameraOperations:
    """Emit state-transition events and persist outage state across restarts."""

    def __init__(self, log_dir: Path, terminal_id: str, camera_id: str, backup_count: int = 14):
        if backup_count < 0:
            raise ValueError("backup_count must be nonnegative")
        self.log_dir = Path(log_dir)
        self.terminal_id = safe_identifier(terminal_id, fallback=socket.gethostname())
        self.camera_id = safe_identifier(camera_id, fallback="camera")
        self.logger, self.handler = configure_operations_logger(self.log_dir, backup_count)
        key = hashlib.sha256(f"{self.terminal_id}\0{self.camera_id}".encode()).hexdigest()[:24]
        self.state_path = self.log_dir / f"camera-state-{key}.json"
        self.failed = self._load_failed_state()
        self.initial_frame_seen = False
        self.acquisition_error_logged = False
        self.closed = False

    def _event(self, event: str, *, camera: bool = True, detail: str | None = None) -> None:
        fields = [f"event={event}", f"terminal_id={self.terminal_id}"]
        if camera:
            fields.append(f"camera_id={self.camera_id}")
        if detail:
            fields.append(f"detail={safe_identifier(detail, fallback='unspecified', limit=80)}")
        self.logger.info(" ".join(fields))

    def _load_failed_state(self) -> bool:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state.get("status") == "failed"
        except (OSError, ValueError, AttributeError):
            return False

    def _save_state(self, status: str) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"status": status}, ensure_ascii=True), encoding="utf-8")
        os.replace(temporary, self.state_path)

    def start(self) -> None:
        self._event("monitoring_started")

    def frame_acquired(self) -> None:
        if self.failed:
            self._event("recovered", detail="new_frame_acquired")
            self.failed = False
            self.acquisition_error_logged = False
            self._save_state("healthy")
        elif not self.initial_frame_seen:
            self._event("initial_frame_acquired")
            self._save_state("healthy")
        self.initial_frame_seen = True

    def acquisition_failed(self, reason: str) -> None:
        if not self.failed:
            self._event("video_acquisition_failed", detail=reason)
            self._event("communication_error", detail=reason)
            self.failed = True
            self.acquisition_error_logged = True
            self._save_state("failed")

    def communication_error(self, reason: str, *, camera: bool = False) -> None:
        if self.acquisition_error_logged:
            self.acquisition_error_logged = False
            return
        self._event("communication_error", camera=camera, detail=reason)

    def stop(self, reason: str = "normal") -> None:
        self._event("monitoring_stopped", detail=reason)

    def close(self) -> None:
        if self.closed:
            return
        self.logger.removeHandler(self.handler)
        self.handler.close()
        self.closed = True
