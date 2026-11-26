from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase

from .models import CrowdLog, LocationMaster


class AsyncPageTests(TestCase):
    def setUp(self):
        self.location = LocationMaster.objects.create(name='232', capacity=41)
        self.zone = ZoneInfo('Asia/Tokyo')
        clock = patch('crowd_app.views.timezone.now',
                      return_value=datetime(2026, 11, 13, 17, tzinfo=self.zone))
        clock.start()
        self.addCleanup(clock.stop)

    def test_dynamic_pages_keep_server_values_without_full_page_refresh(self):
        for path, fragment in (('/', 'home-occupancy'),
                               ('/prediction-graph/', 'prediction-chart')):
            response = self.client.get(path, {'location': self.location.pk},
                                       HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertContains(response, f'data-live-fragment="{fragment}"')
            self.assertContains(response, 'data-live-interval="5"')
            self.assertContains(response, '/static/crowd_app/page-live.js')
            self.assertNotContains(response, 'http-equiv="refresh"')
            self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(CrowdLog.objects.count(), 0)

    def test_updated_measurement_includes_zero_and_reading_never_writes(self):
        missing = self.client.get('/', {'location': self.location.pk})
        self.assertIsNone(missing.context['latest'])
        row = CrowdLog.objects.create(location=self.location, source='camera', user_count=0,
            recorded_at=datetime(2026, 11, 13, 16, tzinfo=self.zone))
        before = list(CrowdLog.objects.values())
        home = self.client.get('/', {'location': self.location.pk},
                               HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(home.context['latest'].pk, row.pk)
        self.assertEqual(home.context['occupancy'], 0)
        prediction = self.client.get('/prediction-graph/', {'location': self.location.pk},
                                     HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        actual = next(value for value in prediction.context['hourly_actuals']
                      if value.recorded_at.hour == 16)
        self.assertEqual(actual.source, 'camera')
        self.assertEqual(actual.user_count, 0)
        self.assertEqual(list(CrowdLog.objects.values()), before)

    def test_preview_is_static_and_legacy_home_interval_is_preserved(self):
        preview = self.client.get('/prediction-graph/',
            {'location': self.location.pk, 'preview_date': '2026-11-10'})
        self.assertContains(preview, 'data-live-interval="0"')
        realtime = self.client.get('/', {'location': self.location.pk, 'realtime': '1'})
        self.assertContains(realtime, 'data-live-interval="2"')
        self.assertNotContains(realtime, 'http-equiv="refresh"')

    def test_home_refresh_tracks_measurement_time_when_count_stays_the_same(self):
        first_time = datetime(2026, 11, 13, 10, tzinfo=self.zone)
        next_time = first_time.replace(minute=5)
        params = {'location': self.location.pk}
        ajax = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
        first = CrowdLog.objects.create(location=self.location, recorded_at=first_time,
                                        user_count=8, source='camera')
        other = LocationMaster.objects.create(name='別の場所', capacity=41)
        CrowdLog.objects.create(location=other, recorded_at=next_time, user_count=12)

        for response in (self.client.get('/', params), self.client.get('/', params, **ajax)):
            self.assertContains(response, '>2026/11/13 10:00:00</time>（日本時間）')
            self.assertEqual(response.context['history'], [first])
            self.assertContains(response, 'class="trend-bar"', count=1)

        second = CrowdLog.objects.create(location=self.location, recorded_at=next_time,
                                         user_count=8, source='camera')
        response = self.client.get('/', params, **ajax)
        self.assertContains(response, '>2026/11/13 10:05:00</time>（日本時間）')
        self.assertEqual(response.context['history'], [first, second])
        self.assertContains(response, 'class="trend-bar"', count=2)

    def test_midnight_hides_previous_values_and_new_camera_zero_restores_display(self):
        CrowdLog.objects.create(location=self.location, source='camera', user_count=20,
            recorded_at=datetime(2026, 11, 13, 23, 59, 50, tzinfo=self.zone))
        with patch('crowd_app.views.timezone.now', return_value=datetime(2026, 11, 13, 23, 59, 55, tzinfo=self.zone)):
            before = self.client.get('/', {'location': self.location.pk}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertContains(before, '48.8')
        self.assertContains(before, '20人')
        unchanged = list(CrowdLog.objects.values())
        with patch('crowd_app.views.timezone.now', return_value=datetime(2026, 11, 14, 0, 0, tzinfo=self.zone)):
            after = self.client.get('/', {'location': self.location.pk}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertContains(after, 'data-live-fragment="home-occupancy"')
        self.assertContains(after, 'crowd-state-unknown')
        self.assertContains(after, '本日は未計測')
        self.assertIsNone(after.context['occupancy'])
        self.assertNotContains(after, '48.8')
        self.assertNotContains(after, 'class="percentage"')
        self.assertNotContains(after, 'class="people"')
        self.assertEqual(list(CrowdLog.objects.values()), unchanged)
        CrowdLog.objects.create(location=self.location, source='camera', user_count=0,
            recorded_at=datetime(2026, 11, 14, 0, 0, 5, tzinfo=self.zone))
        with patch('crowd_app.views.timezone.now', return_value=datetime(2026, 11, 14, 0, 0, 6, tzinfo=self.zone)):
            measured = self.client.get('/', {'location': self.location.pk}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(measured.context['occupancy'], 0)
        self.assertContains(measured, 'class="percentage"')
        self.assertContains(measured, 'class="people"')
        self.assertContains(measured, '0人')
        self.assertNotContains(measured, '本日は未計測')
