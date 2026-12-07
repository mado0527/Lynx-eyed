import logging
import time
from datetime import timedelta
from http.client import HTTPException

from django.db import OperationalError, close_old_connections
from django.utils import timezone

from crowd_app.forecast_summary import generate
from crowd_app.models import ForecastSummary


logger = logging.getLogger(__name__)


def process_one():
    now = timezone.now()
    pending = ForecastSummary.objects.filter(target_date=timezone.localdate(now),
                                             result='', available_at__lte=now)
    job = pending.order_by('-available_at', 'pk').first()
    if job is None:
        return False
    # Atomic conditional UPDATE also protects against a second worker.
    lease = now + timedelta(minutes=3)
    if not pending.filter(pk=job.pk).update(available_at=lease):
        return False
    claimed = ForecastSummary.objects.filter(pk=job.pk, available_at=lease, result='')
    try:
        result = generate(job.choices)
    except ValueError:
        result = job.choices[0]
    except (OSError, HTTPException) as exc:
        logger.warning('Ollama unavailable (%s), retry in 10 minutes', type(exc).__name__)
        claimed.update(available_at=timezone.now() + timedelta(minutes=10))
        return False
    claimed.update(result=result)
    return True


def run():
    last_cleanup = None
    while True:
        close_old_connections()
        try:
            today = timezone.localdate()
            if today != last_cleanup:
                ForecastSummary.objects.filter(target_date__lt=today).delete()
                last_cleanup = today
            if process_one():
                continue
        except OperationalError:
            logger.exception('Summary database unavailable')
        time.sleep(5)
