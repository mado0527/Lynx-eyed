import io
import json
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase

from .forecast_summary import EMPTY, summary_choices
from .forecast_summary_worker import process_one
from .models import CrowdLog, ForecastSummary, LocationMaster


class ForecastSummaryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 2, 12, tzinfo=ZoneInfo('Asia/Tokyo'))
        clock = patch('django.utils.timezone.now', return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.location = LocationMaster.objects.create(name='ラウンジ', capacity=40)

    def record(self, hour, count):
        return CrowdLog.objects.create(location=self.location, source='dummy', user_count=count,
                                       recorded_at=self.now.replace(hour=hour) - timedelta(days=7))

    def page(self, location=None):
        return self.client.get('/', {'location': (location or self.location).pk},
                               HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def test_refresh_and_change(self):
        self.record(9, 99)
        for hour, count in [(13, 12), (14, 20), (15, 15), (16, 10)]:
            last = self.record(hour, count)
        initial = '対象時間帯の予測では、14時台が20人で最も混み、16時台が10人で最も空く見込みです。'
        self.assertContains(self.page(), initial)
        self.assertNotContains(self.client.get('/prediction-graph/'), '混雑予測の要約')
        self.assertContains(self.page(), initial)
        job = ForecastSummary.objects.get()
        with patch('crowd_app.forecast_summary.urlopen') as post:
            def reply(*args, **kwargs):
                self.assertFalse(process_one())  # Another worker while generation is in progress
                return io.BytesIO(json.dumps(dict(done=True, response=job.choices[1])).encode())
            post.side_effect = reply
            self.assertTrue(process_one())
            self.assertContains(self.page(), job.choices[1])
            self.assertFalse(process_one())
            post.assert_called_once()
        last.user_count = 15
        last.save()
        changed = self.page()
        self.assertContains(changed, '13時台が12人で最も空く')
        self.assertNotContains(changed, job.choices[1])
        other = LocationMaster.objects.create(name='別館', capacity=30)
        self.assertContains(self.page(other), EMPTY)
        self.assertEqual(ForecastSummary.objects.count(), 2)

    def test_missing_zero_and_ties(self):
        self.record(9, 10)
        self.assertContains(self.page(), EMPTY)
        self.assertFalse(ForecastSummary.objects.exists())
        self.record(13, 0)
        self.assertContains(self.page(), '対象は13時台のみで、0人の見込み')
        self.record(14, 0)
        self.assertContains(self.page(), '全時間帯で同じ0人')
        choices = summary_choices([(13, 0), (14, 0), (15, 2.5), (16, 2.5)])
        self.assertIn('15時台・16時台が2.5人で最も混み、13時台・14時台が0人で最も空く', choices[0])

    def test_failure_fallback(self):
        self.record(13, 1)
        self.page()
        job = ForecastSummary.objects.get()
        for error in (ConnectionRefusedError(), TimeoutError()):
            with patch('crowd_app.forecast_summary.urlopen', side_effect=error):
                self.assertFalse(process_one())
                self.assertContains(self.page(), job.choices[0])
                self.assertGreater(ForecastSummary.objects.get().available_at, self.now)
                ForecastSummary.objects.update(available_at=self.now)
        for invalid in ('13時台は100人の見込みです。', job.choices[1] + '雨の影響です。'):
            body = json.dumps(dict(done=True, response=invalid)).encode()
            with patch('crowd_app.forecast_summary.urlopen', return_value=io.BytesIO(body)):
                self.assertTrue(process_one())
                self.assertEqual(ForecastSummary.objects.get().result, job.choices[0])
                ForecastSummary.objects.update(result='', available_at=self.now)
