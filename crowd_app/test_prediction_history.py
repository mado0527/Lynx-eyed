from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.test import TestCase

from tools.save_predictions import save_predictions
from .models import CrowdLog, CrowdPrediction, LocationMaster, PredictionRun


class PredictionHistoryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 3, 9, 55, tzinfo=ZoneInfo('Asia/Tokyo'))
        self.place = LocationMaster.objects.create(name='232', capacity=40)
        self.other = LocationMaster.objects.create(name='別室', capacity=40)

    def history(self, hour, count, location=None):
        CrowdLog.objects.create(location=location or self.place, user_count=count, source='camera',
            recorded_at=(self.now - timedelta(days=7)).replace(hour=hour, minute=0))

    def save(self, at, key=None, place=None):
        with patch('django.utils.timezone.now', return_value=at):
            return save_predictions((place or self.place).pk, key)

    def test_readback_and_distinct_issues(self):
        self.history(10, 12)
        self.history(10, 99, self.other)
        self.save(self.now.replace(minute=30))
        key, created, count = self.save(self.now)
        self.assertEqual((key, created, count), ('20261203-0955', True, 1))
        row = CrowdPrediction.objects.get(run__run_key=key)
        self.assertEqual((row.location, row.run.generated_at, row.predicted_at, row.expected_count),
                         (self.place, self.now, self.now.replace(hour=10, minute=0), Decimal('12.0')))
        self.history(10, 13)
        self.assertEqual(self.save(self.now + timedelta(hours=1), key), (key, False, 1))
        row.refresh_from_db()
        self.assertEqual(row.expected_count, 12)
        self.assertEqual(CrowdPrediction.objects.count(), 2)
        self.save(self.now, key, self.other)
        self.assertEqual(CrowdPrediction.objects.get(location=self.other).expected_count, 99)
        with self.assertRaises(IntegrityError), transaction.atomic():
            CrowdPrediction.objects.create(run=row.run, location=self.place, predicted_at=row.predicted_at,
                                           expected_count=1)

    def test_boundary_fraction_zero_and_absence(self):
        for hour, value in [(9, 90), (10, 70), (11, 1), (11, 2), (13, 0)]:
            self.history(hour, value)
        boundary = self.now.replace(hour=10, minute=0)
        self.save(boundary)
        rows = CrowdPrediction.objects.order_by('predicted_at').values_list('predicted_at', 'expected_count')
        self.assertEqual(list(rows), [(boundary.replace(hour=11), Decimal('1.5')),
                                      (boundary.replace(hour=13), Decimal('0.0'))])
        self.assertEqual(self.save(boundary, 'empty', self.other), ('empty', True, 0))
        self.history(11, 5, self.other)
        self.assertEqual(self.save(boundary, 'empty', self.other), ('empty', False, 0))
        self.assertFalse(CrowdPrediction.objects.filter(location=self.other).exists())

    def test_failed_snapshot_rolls_back(self):
        self.history(10, 12)
        with patch.object(CrowdPrediction.objects, 'bulk_create', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.save(self.now)
        self.assertFalse(PredictionRun.objects.exists())
        self.assertTrue(self.save(self.now)[1])

    def test_camera_commit_creates_forecast_without_view_or_scheduler(self):
        from tools.db_recording import CrowdRecorder
        self.history(10, 12)
        recorder = CrowdRecorder(self.place.pk)
        with patch('django.utils.timezone.now', return_value=self.now):
            with self.captureOnCommitCallbacks(execute=True):
                record = recorder.save(0, self.now)
                self.assertFalse(PredictionRun.objects.exists())
        row = CrowdPrediction.objects.select_related('run').get()
        self.assertEqual((row.location_id, row.run.generated_at, row.predicted_at, row.expected_count),
                         (self.place.pk, self.now, self.now.replace(hour=10, minute=0), Decimal('12.0')))
        self.assertEqual(self.save(self.now, f'camera-log-{record.pk}')[1:], (False, 1))
