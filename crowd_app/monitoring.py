"""Read-only status calculation and throttled reports from the capture process."""
import logging
from datetime import timedelta

from django.db import OperationalError, close_old_connections
from django.db.models import Q
from django.utils import timezone

from .models import CameraInfo, CameraReport


REPORT_SECONDS = 10
EXPIRY = timedelta(seconds=30)


def device_state(device, now):
    report = getattr(device, 'report', None)
    if report is None:
        return 'unknown', '未確認'
    if now - report.reported_at > EXPIRY:
        return 1, '応答なし'
    return 0, '接続中'


def camera_states(cameras, now):
    for camera in cameras:
        report = getattr(camera, 'report', None)
        code, label = device_state(camera.device, now)
        linked = report and (report.device_id, report.location_id) == (camera.device_id, camera.location_id)
        camera.frame_at = report.frame_at if linked else None
        if code == 1:
            state = 'unknown', '判定不能（運用PCの応答なし）'
        elif not linked:
            state = 'unknown', '未確認'
        elif code != 0:
            state = 'unknown', '判定不能（運用PCが未確認）'
        elif now - (report.frame_at or report.started_at) > EXPIRY:
            state = 2, '不通'
        elif report.frame_at:
            state = 0, '正常'
        else:
            state = 'unknown', '未確認'
        camera.state_code, camera.state_label = state
    return cameras


class FrameReporter:
    def __init__(self, camera_id, device_id, location_id):
        if not CameraInfo.objects.filter(pk=camera_id, device_id=device_id, location_id=location_id
                                         ).exclude(camera_type=3).exists():
            raise ValueError('登録済みカメラID・端末ID・場所IDの組み合わせとカメラ種類を確認してください。')
        self.binding = dict(camera_id=camera_id, device_id=device_id, location_id=location_id)
        report, created = CameraReport.objects.get_or_create(camera_id=camera_id, defaults={
            'device_id': device_id, 'location_id': location_id, 'started_at': timezone.now()})
        if not created and (report.device_id, report.location_id) != (device_id, location_id):
            CameraReport.objects.filter(pk=camera_id).update(device_id=device_id, location_id=location_id,
                                                             started_at=timezone.now(), frame_at=None)
        self.next_write = 0

    def acquired(self, monotonic_time, frame_at):
        if monotonic_time < self.next_write:
            return
        self.next_write = monotonic_time + REPORT_SECONDS
        try:
            close_old_connections()
            CameraReport.objects.filter(**self.binding).filter(
                Q(frame_at__lt=frame_at) | Q(frame_at__isnull=True)).update(frame_at=frame_at)
        except OperationalError:
            logging.warning('Camera heartbeat unavailable; retrying after %s seconds.', REPORT_SECONDS)
