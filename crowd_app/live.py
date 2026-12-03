from functools import wraps

from django.http import HttpResponse, HttpResponseForbidden
from django.http.request import split_domain_port
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .live_frames import read_frame


def local_view(view):
    @never_cache
    @require_safe
    @wraps(view)
    def restricted(request):
        host, _ = split_domain_port(request.get_host())
        peer = request.META.get('REMOTE_ADDR')
        forwarded = any(key == 'HTTP_FORWARDED' or key.startswith('HTTP_X_FORWARDED_')
                        for key in request.META)
        if (peer not in ('127.0.0.1', '::1') or host not in ('127.0.0.1', '[::1]', 'localhost')
                or forwarded):
            return HttpResponseForbidden('この映像は運用PCでのみ閲覧できます。')
        response = view(request)
        response['Cross-Origin-Resource-Policy'] = 'same-origin'
        return response
    return restricted


@local_view
def live_page(request):
    return render(request, 'crowd_app/live.html')


@local_view
def live_frame(request):
    frame = read_frame()
    if frame is None:
        return HttpResponse(status=204)
    jpeg, remaining_ms = frame
    return HttpResponse(jpeg, content_type='image/jpeg', headers={'X-Frame-TTL-Ms': str(remaining_ms)})
