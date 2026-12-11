from datetime import datetime, time
from django.utils import timezone
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .live_frames import read_frame
from .models import CrowdLog, LocationMaster


@never_cache
@require_safe
def live_page(request):
    locations = list(LocationMaster.objects.order_by('pk'))
    key = request.GET.get('location')
    selected = next((loc for loc in locations if str(loc.pk) == key), None)
    if key is not None and selected is None:
        return HttpResponse('場所が見つかりません。', status=404)
    selected = selected or next(iter(locations), None)
    latest = None
    if selected:
        now = timezone.now()
        start = timezone.make_aware(datetime.combine(timezone.localdate(now), time.min))
        latest = CrowdLog.objects.filter(location=selected, recorded_at__range=(start, now),
                                         user_count__gte=0).order_by('-recorded_at', '-pk').first()
    return render(request, 'crowd_app/live.html', {'selected_location': selected, 'latest': latest})


@never_cache
@require_safe
def live_frame(request):
    key = request.GET.get('location', '')
    if not key.isascii() or not key.isdecimal() or len(key) > 10:
        return HttpResponse(status=404)
    location = get_object_or_404(LocationMaster.objects.only('pk'), pk=int(key))
    frame = read_frame(location.pk)
    headers = {'Cross-Origin-Resource-Policy': 'same-origin'}
    if frame is None:
        return HttpResponse(status=204, headers=headers)
    jpeg, remaining_ms = frame
    headers['X-Frame-TTL-Ms'] = str(remaining_ms)
    return HttpResponse(jpeg, content_type='image/jpeg', headers=headers)
