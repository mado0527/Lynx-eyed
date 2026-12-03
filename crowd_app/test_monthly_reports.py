from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse

from .models import CrowdLog, LocationMaster, MonthlyReport


class MonthlyReportTests(TestCase):
    def test_chart_scale_and_measurement_days(self):
        averages = [10.3, None, 0, 3, 7, 2] + [None] * 24
        MonthlyReport.objects.create(location=self.place, summary_month=self.start, avg_utilization=22.9,
                                     max_users=16, report_month=self.start.date(), daily_averages=averages)
        page = self.client.get(self.url, self.params)
        self.assertContains(page, '11月の計測日数：5日／30日')
        self.assertContains(page, '<circle ', count=5)
        self.assertEqual([tick['value'] for tick in page.context['ticks']], [0, 5, 10, 15])

    def setUp(self):
        self.place = LocationMaster.objects.create(name='232', capacity=40)
        self.other = LocationMaster.objects.create(name='別室', capacity=40)
        self.start = datetime(2026, 11, 1, tzinfo=ZoneInfo('Asia/Tokyo'))
        self.end = self.start.replace(month=12)
        clock = patch('django.utils.timezone.now', return_value=self.end + timedelta(days=1))
        clock.start()
        self.addCleanup(clock.stop)
        self.user = get_user_model().objects.create_superuser('manager')
        self.client.force_login(self.user)
        self.url = reverse('monthly-report')
        self.params = dict(location=self.place.pk, month='2026-11')

    def record(self, count, at, source='camera', location=None):
        return CrowdLog.objects.create(location=location or self.place, recorded_at=at, user_count=count, source=source)

    def test_ts015_saved_snapshot_and_explicit_recreation(self):
        self.record(10, self.start)
        self.record(20, self.start + timedelta(hours=1))
        self.record(40, self.end)
        self.record(40, self.start - timedelta(microseconds=1))
        self.record(40, self.start, location=self.other)
        for source in ('dummy', 'unknown'):
            self.record(40, self.start, source)
        before = list(CrowdLog.objects.order_by('pk').values())
        self.place.capacity = 80
        self.place.save()
        self.assertContains(self.client.get(self.url, self.params), '未作成')
        self.assertFalse(MonthlyReport.objects.exists())
        response = self.client.post(self.url, self.params, follow=True)
        self.assertContains(response, '37.5%')
        self.assertContains(response, '20人')
        report = MonthlyReport.objects.get()
        self.assertEqual((report.location, report.summary_month, report.max_users, report.avg_utilization),
                         (self.place, self.start, 20, 37.5))
        self.assertEqual(report.daily_averages, [15] + [None] * 29)
        self.assertEqual(list(CrowdLog.objects.order_by('pk').values()), before)
        self.record(0, self.end - timedelta(microseconds=1))
        self.assertContains(self.client.get(self.url, self.params), '37.5%')
        report.refresh_from_db()
        self.assertEqual((report.total_creations, report.daily_averages[-1]), (1, None))
        updated = self.client.post(self.url, self.params, follow=True)
        self.assertEqual(MonthlyReport.objects.count(), 1)
        report.refresh_from_db()
        self.assertEqual((report.total_creations, report.avg_utilization, report.daily_averages[-1]), (2, 25, 0))
        self.assertContains(updated, '<circle ', count=2)
        self.assertNotContains(updated, '<line ')

    def test_ts016_and_current_month_cutoff(self):
        self.params['month'] = '2026-12'
        self.record(30, self.end + timedelta(days=1, seconds=1))
        self.record(10, self.end, 'dummy')
        self.assertContains(self.client.post(self.url, self.params), '対象月の計測データがありません')
        self.assertFalse(MonthlyReport.objects.exists())
        row = self.record(0, self.end + timedelta(days=1))
        CrowdLog.objects.filter(pk=row.pk).update(crowd_rate=None)
        response = self.client.post(self.url, self.params, follow=True)
        self.assertContains(response, '算出不可')
        self.assertContains(response, '<circle ', count=1)
        self.assertEqual(MonthlyReport.objects.get().max_users, 0)

    def test_permissions_and_csrf(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        staff = get_user_model().objects.create_user('staff', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        staff.user_permissions.add(*Permission.objects.filter(content_type__app_label='crowd_app',
            codename__in=['view_locationmaster', 'view_crowdlog', 'view_monthlyreport']))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, self.params).status_code, 403)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, self.params).status_code, 403)
        self.assertFalse(MonthlyReport.objects.exists())

    def test_legacy_recreation_and_database_uniqueness(self):
        legacy = MonthlyReport.objects.create(location=self.place, summary_month=self.start,
            avg_utilization=10, max_users=4)
        self.assertContains(self.client.get(self.url, self.params), '旧形式')
        self.record(6, self.start)
        self.record(8, self.start + timedelta(days=1))
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get(self.url, self.params)
        response = client.post(self.url, {**self.params, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value}, follow=True)
        self.assertContains(response, '<line ', count=1)
        legacy.refresh_from_db()
        self.assertEqual((legacy.max_users, legacy.report_month), (8, self.start.date()))
        with self.assertRaises(IntegrityError), transaction.atomic():
            MonthlyReport.objects.create(location=self.place, summary_month=self.start,
                report_month=self.start.date(), max_users=1)
