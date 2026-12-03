from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from crowd_app.models import CameraInfo, CameraReport, DeviceInfo, DeviceReport, LocationMaster
from crowd_app.monitoring import FrameReporter
from tools.device_reporter import report_once


class MonitoringTests(TestCase):
    def setUp(self):
        self.start = timezone.now()
        self.pc = DeviceInfo.objects.create(name='受信PC', checked_at=self.start, network_status=0)
        self.place = LocationMaster.objects.create(name='テスト場所', capacity=10)
        self.camera = CameraInfo.objects.create(pk='stream', device=self.pc, location=self.place,
            name='配信機', installed_at=self.start, status=0, camera_type=2)
        self.client.force_login(get_user_model().objects.create_superuser('observer'))
        clock = patch('django.utils.timezone.now', return_value=self.start)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def advance(self, seconds):
        self.clock.return_value = self.start + timedelta(seconds=seconds)

    def page(self):
        return self.client.get(reverse('devices'))

    @patch('tools.device_reporter.sample', return_value=dict(cpu=0, storage=None, drive='C:'))
    def test_cut_recovery_and_read_only(self, sample):
        self.assertContains(self.page(), '未確認')
        self.assertFalse(DeviceReport.objects.exists())
        report_once(self.pc.pk)
        reporter = FrameReporter(self.camera.pk, self.pc.pk, self.place.pk)
        self.assertContains(self.page(), '未確認')
        reporter.acquired(100, self.start)
        with self.assertNumQueries(0):
            reporter.acquired(101, self.start + timedelta(seconds=1))
        self.advance(30)
        report_once(self.pc.pk)
        page = self.page()
        for value in ('接続中', '正常', '>0%<', '未取得'):
            self.assertContains(page, value)
        self.advance(31)
        self.assertContains(self.page(), '不通')
        self.assertContains(self.client.get(reverse('management')), '不通')
        FrameReporter(self.camera.pk, self.pc.pk, self.place.pk).acquired(140, timezone.now())
        self.assertContains(self.page(), '正常')
        self.advance(61)
        for _ in range(2):
            self.assertContains(self.page(), '判定不能（運用PCの応答なし）')
        self.assertEqual(DeviceReport.objects.get().reported_at, self.start + timedelta(seconds=30))
        self.assertEqual(CameraReport.objects.get().frame_at, self.start + timedelta(seconds=31))
        self.assertEqual((DeviceInfo.objects.count(), CameraInfo.objects.count()), (1, 1))

    def test_registration_and_permission(self):
        with self.assertRaisesMessage(ValueError, '未登録'):
            report_once(self.pc.pk + 1)
        with self.assertRaisesMessage(ValueError, '組み合わせ'):
            FrameReporter(self.camera.pk, self.pc.pk, self.place.pk + 1)
        self.assertFalse(CameraReport.objects.exists())
        self.client.force_login(get_user_model().objects.create_user('staff', is_staff=True))
        self.assertEqual(self.page().status_code, 403)

    @patch('tools.device_reporter.sample', return_value=dict(cpu=None, storage=0, drive='C:'))
    def test_monitored_camera_with_no_first_frame(self, sample):
        FrameReporter(self.camera.pk, self.pc.pk, self.place.pk)
        self.advance(31)
        report_once(self.pc.pk)
        page = self.page()
        self.assertContains(page, '接続中')
        self.assertContains(page, 'status-unknown">未確認')
        self.assertContains(page, '>0%<')
        self.assertContains(page, '未取得')
        self.assertIsNone(CameraReport.objects.get().frame_at)

    def test_single_reader_reports_only_new_frames(self):
        from tools.camera_window import LatestFrames
        frame = Mock(size=10)
        capture = Mock()
        capture.read.side_effect = [(True, frame), (True, frame), (False, None)]
        reader = LatestFrames(capture, playback_fps=100)
        reader.on_frame = Mock()
        reader._read()
        self.assertEqual(reader.on_frame.call_count, 2)
