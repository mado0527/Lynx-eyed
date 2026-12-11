from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from .calculations import calculate_crowd_rate

from django.db.models import F
from .models import CrowdPrediction, CrowdLog, LocationMaster, DeviceInfo, CameraInfo
from .prediction_chart import chart_series
from .average_forecast import hourly_averages
from .forecast_summary import summary_for
from .monitoring import camera_states, device_state
from .weekly_tendencies import SCHOOL_PERIODS, selected_tendency, weekday_time_grid
from django.http import JsonResponse
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from django.utils import timezone
import math


@never_cache
def prediction_graph(request):
    locations = list(LocationMaster.objects.order_by('location_id'))
    selected = next((row for row in locations if str(row.pk) == request.GET.get('location')), None)
    invalid_location = 'location' in request.GET and selected is None
    selected = selected or (locations[0] if locations else None)
    now = timezone.now()
    is_preview = False
    invalid_preview = False
    raw_preview_date = request.GET.get('preview_date')
    if raw_preview_date is not None:
        try:
            preview_date = date.fromisoformat(raw_preview_date)
            if preview_date >= timezone.localdate(now) or preview_date.isoformat() != raw_preview_date:
                raise ValueError
        except ValueError:
            invalid_preview = True
        else:
            is_preview = True
            now = timezone.make_aware(datetime.combine(preview_date, time.max), timezone.get_current_timezone())
    today = timezone.localdate(now)
    day_predictions = hourly_averages(selected, now, include_past=True) if selected else []
    day_predictions = [row for row in day_predictions if row.expected_count is not None]
    predictions = [row for row in day_predictions if row.predicted_at > now]
    actuals = []
    hourly_actuals = []
    saved_by_target = {}


    if selected:
        zone = timezone.get_current_timezone()
        start = timezone.make_aware(datetime.combine(today, time.min), zone)
        end = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min), zone)
        history = CrowdPrediction.objects.filter(
            location=selected, run__location=selected, predicted_at__gte=start,
            predicted_at__lte=now, run__generated_at__lt=F('predicted_at'),
        ).order_by('predicted_at', '-run__generated_at', '-pk').values_list(
            'predicted_at', 'expected_count', 'run__generated_at')
        for target, count, issued in history:
            if target not in saved_by_target:
                saved_by_target[target] = SimpleNamespace(
                    predicted_at=target, expected_count=float(count), issued_at=issued)
        sources = ('camera',) if is_preview else ('camera', 'dummy')
        records = CrowdLog.objects.filter(location=selected, source__in=sources, user_count__gte=0,
            recorded_at__gte=start, recorded_at__lt=end, recorded_at__lte=now).order_by('recorded_at', 'log_id')
        unique = {(row.source, row.recorded_at): row for row in records}
        actuals = [row for row in unique.values() if row.source == 'camera']
        buckets = {}
        for row in unique.values():
            hour = timezone.localtime(row.recorded_at, zone).replace(minute=0, second=0, microsecond=0)
            buckets.setdefault(hour, {}).setdefault(row.source, []).append(row.user_count)
        for hour, groups in buckets.items():
            source = 'camera' if 'camera' in groups else 'dummy'
            counts = groups[source]

            hourly_actuals.append(SimpleNamespace(recorded_at=hour,
                user_count=round(sum(counts) / len(counts), 1), sample_count=len(counts), source=source,
                period_end=hour + timedelta(hours=1), is_partial=hour + timedelta(hours=1) > now))

    reference_rows = [
        row for row in day_predictions
        if row.is_past and row.predicted_at not in saved_by_target
    ]
    chart_predictions = sorted([*saved_by_target.values(), *reference_rows, *predictions],
                               key=lambda row: row.predicted_at)
    times = ([timezone.localtime(row.predicted_at) for row in chart_predictions] +
             [row.recorded_at for row in hourly_actuals])
    start_hour = min((at.hour for at in times), default=9)
    end_hour = max((math.ceil(at.hour + at.minute / 60 + at.second / 3600 + at.microsecond / 3_600_000_000)
                    for at in times), default=18)
    end_hour = max(end_hour, start_hour + 1)
    max_count = max([40] + [row.expected_count for row in chart_predictions] + [row.user_count for row in hourly_actuals])
    step = max(10, math.ceil(max_count / 4 / 10) * 10)
    ceiling = step * 4
    def series(rows, timestamp, count):
        return chart_series(rows, timestamp, count, start_hour, end_hour, ceiling, max_gap_seconds=3600)

    forecast_points, forecast_path = series(chart_predictions, 'predicted_at', 'expected_count')
    actual_points, actual_path = series(hourly_actuals, 'recorded_at', 'user_count')
    label_stride = math.ceil((end_hour - start_hour) / 4)
    ticks = [{'left': (hour - start_hour) / (end_hour - start_hour) * 100,
              'label': f'{hour}:00', 'compact': hour in (start_hour, end_hour) or
              (index % label_stride == 0 and end_hour - hour >= label_stride)}
             for index, hour in enumerate(range(start_hour, end_hour + 1))]
    peak = max(predictions, key=lambda row: row.expected_count, default=None)
    return render(request, 'crowd_app/prediction.html', {
        'selected_location': selected, 'invalid_location': invalid_location,
        'today': today, 'now': now, 'forecast_points': forecast_points, 'forecast_path': forecast_path,
        'has_reference': bool(reference_rows),
        'is_preview': is_preview, 'invalid_preview': invalid_preview,
        'period_label': '表示日' if is_preview else '本日',
        'day_predictions': day_predictions, 'actual_points': actual_points, 'actual_path': actual_path,
        'actuals': actuals, 'hourly_actuals': hourly_actuals, 'includes_tests': any(row.source == 'dummy' for row in hourly_actuals),
        'ticks': ticks,
        'y_ticks': [step * index for index in range(4, -1, -1)], 'peak': peak,
        'predictions': predictions,
        'refresh_seconds': None if is_preview else 5,
        'camera_sample_count': predictions[0].camera_sample_count if predictions else 0,
        'last_camera_at': predictions[0].last_camera_at if predictions else None,
        'baseline_unverified': any(p.contains_dummy or p.contains_unknown for p in day_predictions),
    })


@never_cache
def weekly_graph(request):
    locations = list(LocationMaster.objects.order_by('location_id'))
    selected = next((row for row in locations if str(row.pk) == request.GET.get('location')), None)
    invalid_location = 'location' in request.GET and selected is None
    selected = selected or (locations[0] if locations else None)
    periods = [(28, '直近4週間'), (56, '直近8週間'), (84, '直近12週間')]
    raw_period = request.GET.get('period', '28')
    invalid_period = raw_period not in ('28', '56', '84')
    days = int(raw_period) if not invalid_period else 28
    now = timezone.now()
    today = timezone.localdate(now)
    start_date = today - timedelta(days=days - 1)
    if request.GET.get('format') == 'json':
        try:
            weekday = int(request.GET.get('weekday', '1'))
            slot = int(request.GET.get('slot', '0'))
            if weekday not in range(1, 6):
                raise ValueError
        except ValueError:
            return JsonResponse({'error': '選択内容が無効です。'}, status=400)
        timetable = SCHOOL_PERIODS
        options = [{'value': index, 'label': f'{label}（{begins:%H:%M}〜{ends:%H:%M}）'}
                   for index, (label, begins, ends) in enumerate(timetable)]
        if slot not in range(len(timetable)):
            return JsonResponse({'error': '時間帯の指定が無効です。'}, status=400)
        result = selected_tendency(selected, start_date, today, now, timetable, weekday, slot)
        return JsonResponse({'result': result, 'slots': options,
            'capacity': selected.capacity if selected else None,
            'start_date': start_date.isoformat(), 'end_date': today.isoformat(),
            'location': selected.name if selected else '場所未登録',
            'notice': ('場所の指定が無効です。登録済みの場所を表示しています。' if invalid_location else '') +
                      ('期間の指定が無効です。直近4週間を表示しています。' if invalid_period else '')})
    from_home = request.GET.get('from') == 'home'
    return render(request, 'crowd_app/weekly.html', {
        'back_page': 'home' if from_home else 'prediction',
        'back_label': 'トップへ戻る' if from_home else '混雑予測グラフへ戻る',
        **weekday_time_grid(selected, start_date, today, now, SCHOOL_PERIODS),
        'locations': locations, 'selected_location': selected, 'periods': periods,
        'period': days, 'start_date': start_date, 'end_date': today,
        'slot_options': [(index, label) for index, (label, _, _) in enumerate(SCHOOL_PERIODS)],
        'invalid_location': invalid_location, 'invalid_period': invalid_period,
    })


@never_cache
def home(request):
    locations = list(LocationMaster.objects.order_by('location_id'))
    selected = locations[0] if locations else None
    requested = request.GET.get('location')
    invalid_location = False
    if requested is not None:
        selected_match = next((item for item in locations if str(item.pk) == requested), None)
        if selected_match is None:
            invalid_location = True
        else:
            selected = selected_match
    latest = None
    occupancy = None
    history = []
    points = []
    ticks = []
    max_count = 1
    now = timezone.now()
    crowd_state = 'unknown'
    crowd_label = '未計測'
    is_previous_day = False
    if selected:
        logs = CrowdLog.objects.filter(location=selected)
        latest = logs.filter(recorded_at__lte=now).order_by('-recorded_at', '-log_id').first()
        today = timezone.localdate(now)
        zone = timezone.get_current_timezone()
        start = timezone.make_aware(datetime.combine(today, time.min), zone)
        end = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min), zone)
        history = list(logs.filter(recorded_at__gte=start, recorded_at__lt=end, recorded_at__lte=now)
                       .order_by('-recorded_at', '-log_id')[:5])
        history.reverse()
        if latest is not None:
            is_previous_day = timezone.localdate(latest.recorded_at) != today
            if not is_previous_day:
                occupancy = calculate_crowd_rate(latest.user_count, selected.capacity)
            if is_previous_day:
                crowd_label = '本日は未計測'
            elif occupancy is None:
                crowd_label = '混雑率は算出不可'
            elif occupancy < 31:
                crowd_state, crowd_label = 'low', '空いています'
            elif occupancy <= 75:
                crowd_state, crowd_label = 'moderate', 'やや混雑しています'
            else:
                crowd_state, crowd_label = 'high', '混雑しています'
        if history:
            max_count = max(1, max(row.user_count for row in history))
            slot_width = 560 / len(history)
            bar_width = min(112, slot_width * 0.8)
            for index, row in enumerate(history):
                x = 60 + slot_width * (index + 0.5)
                y = 240 - 190 * row.user_count / max_count
                points.append({
                    'x': round(x, 2), 'left': round(x - bar_width / 2, 2),
                    'slot_left': round(60 + slot_width * index, 2), 'slot_width': round(slot_width, 2),
                    'width': round(bar_width, 2), 'y': round(y, 2),
                    'height': round(240 - y, 2), 'record': row,
                    'show_label': len(history) <= 5 or index in (0, len(history) - 1),
                })
            ticks = [{'y': 240, 'value': 0}, {'y': 50, 'value': max_count}]
    forecasts = hourly_averages(selected, now) if selected else []
    return render(request, 'crowd_app/home.html', {
        'forecast_summary': summary_for(selected, timezone.localdate(now), forecasts),
        'summary_unverified': any(p.contains_dummy or p.contains_unknown for p in forecasts),
        'locations': locations, 'selected_location': selected,
        'latest': latest, 'occupancy': occupancy,
        'invalid_location': invalid_location,
        'history': history, 'chart_points': points, 'chart_ticks': ticks,
        'crowd_state': crowd_state, 'crowd_label': crowd_label,
        'is_previous_day': is_previous_day,
        'refresh_seconds': 2 if request.GET.get('realtime') == '1' else None,
    })


def information_page(request, page):
    pages = {
        'help': ('ヘルプ', '使い方ガイド', '混雑状況の確認', ''),
    }
    title, subtitle, panel_title, message = pages[page]
    return render(request, 'crowd_app/information.html', {
        'page': page, 'title': title, 'subtitle': subtitle,
        'panel_title': panel_title, 'message': message,
    })


@staff_member_required
def device_management(request):
    can_view_devices = request.user.has_perm('crowd_app.view_deviceinfo')
    can_view_cameras = request.user.has_perm('crowd_app.view_camerainfo')
    if not (can_view_devices or can_view_cameras):
        raise PermissionDenied
    selected = None
    if 'location' in request.GET:
        if not request.user.has_perm('crowd_app.view_locationmaster'):
            raise PermissionDenied
        selected = next((row for row in LocationMaster.objects.order_by('location_id')
                         if str(row.pk) == request.GET['location']), None)
        if selected is None:
            raise PermissionDenied
    cameras = CameraInfo.objects.select_related('location', 'report', 'device__report').order_by('camera_id') if can_view_cameras else CameraInfo.objects.none()
    if selected:
        cameras = cameras.filter(location=selected)
    devices = DeviceInfo.objects.filter(report__isnull=False).select_related('report').order_by('device_id') if can_view_devices else []
    now = timezone.now()
    for device in devices:
        device.state_code, device.state_label = device_state(device, now)
    return render(request, 'crowd_app/devices.html', {
        'can_view_devices': can_view_devices, 'can_view_cameras': can_view_cameras,
        'selected_location': selected,
        'can_access_dashboard': request.user.has_perms(('crowd_app.view_locationmaster', 'crowd_app.view_crowdlog')),
        'devices': devices,
        'cameras': camera_states(cameras, now),
    })
