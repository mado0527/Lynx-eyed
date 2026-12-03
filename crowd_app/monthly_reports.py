import math
from datetime import date
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .management import management_required, month_bounds, monthly_camera_records, monthly_totals
from .models import LocationMaster, MonthlyReport


def chart_days(averages):
    measured = [v for v in averages if v is not None]
    rough_step = max(1, max(measured, default=0) / 4)
    unit = 10 ** math.floor(math.log10(rough_step))
    step = next(n * unit for n in (1, 2, 5, 10) if n * unit >= rough_step)
    ceiling = step * max(2, math.ceil(max(measured, default=0) / step))
    ticks = [dict(value=v, y=170 - 140 * v / ceiling) for v in range(0, ceiling + 1, step)]
    days = []
    previous = None
    for day, value in enumerate(averages, 1):
        x = 9 + (day - 1) * 87 / (len(averages) - 1)
        y = None if value is None else 170 - 140 * value / ceiling
        point = dict(day=day, x=x, y=y, value=value, previous=previous,
                     label=day in (1, 5, 10, 15, 20, 25, len(averages)))
        previous = None if y is None else dict(x=x, y=y)
        days.append(point)
    return days, ticks, len(measured)


@never_cache
@management_required
@require_http_methods(['GET', 'POST'])
def monthly_report(request):
    if not request.user.has_perm('crowd_app.view_monthlyreport'):
        raise PermissionDenied
    writing = request.method == 'POST'
    params = request.POST if writing else request.GET
    now = timezone.now()
    current = timezone.localdate(now).replace(day=1)
    locations = list(LocationMaster.objects.order_by('pk'))
    location_id = params.get('location')
    location = next((r for r in locations if str(r.pk) == location_id), None)
    if location is None and (writing or location_id is not None):
        return HttpResponseBadRequest('登録済みの場所を指定してください。')
    location = location or next(iter(locations), None)
    raw = params.get('month', '' if writing else current.isoformat()[:7])
    try:
        month = date.fromisoformat(raw + '-01')
        if raw != month.isoformat()[:7] or month.year < 1900 or month > current:
            raise ValueError
    except ValueError:
        return HttpResponseBadRequest('対象年月を確認してください。')
    start, end = month_bounds(month)
    reports = MonthlyReport.objects.filter(location=location, summary_month__gte=start, summary_month__lt=end)
    report = None
    no_data = False
    with transaction.atomic():
        if writing:
            LocationMaster.objects.select_for_update().get(pk=location.pk)
            now = timezone.now()
        records = monthly_camera_records(location, start, end, now)
        # Reuse a pre-migration report on explicit regeneration, keeping its primary key.
        report = reports.filter(report_month=month).first() or reports.order_by('-pk').first()
        permission = 'change' if report else 'add'
        can_create = request.user.has_perm(f'crowd_app.{permission}_monthlyreport')
        if writing:
            if not can_create:
                raise PermissionDenied
            totals = monthly_totals(records, month)
            if totals['sample_count']:
                if report is None:
                    report = MonthlyReport(location=location, total_creations=0)
                report.summary_month = start
                report.report_month = month
                report.generated_at = now
                report.generated_by = request.user
                report.avg_utilization = totals['average_rate']
                report.max_users = totals['max_count']
                report.daily_averages = [p['average'] for p in totals['daily_points']]
                report.total_creations += 1
                report.save()
                return redirect(reverse('monthly-report') + '?' + urlencode(dict(location=location.pk, month=raw)))
            no_data = True
        elif location and report is None:
            no_data = not records.exists()
    days, ticks, measured_days = chart_days(report.daily_averages) if report and report.daily_averages else ([], [], 0)
    return render(request, 'crowd_app/monthly_report.html', dict(
        locations=locations, selected=location, month=month, current=current, report=report,
        can_create=can_create, no_data=no_data, days=days, ticks=ticks, measured_days=measured_days))
