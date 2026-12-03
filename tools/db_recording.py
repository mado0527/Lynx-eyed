"""Explicitly enabled Django ORM integration for the camera process."""
import logging
import os
from pathlib import Path
import sys


class CrowdRecorder:
    def __init__(self, location_id):
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root))
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
        import django
        django.setup()
        from crowd_app.models import LocationMaster
        self.location = LocationMaster.objects.get(pk=location_id)

    def save(self, count, measured_at):
        from django.db import close_old_connections, connection, transaction
        from crowd_app.models import CrowdLog
        if not connection.in_atomic_block:
            close_old_connections()
        # create() invokes the existing model save() and shared rate calculation.
        record = CrowdLog.objects.create(
            location_id=self.location.pk, user_count=count, recorded_at=measured_at,
            source='camera',
        )
        transaction.on_commit(lambda: self._save_forecast(record.pk))
        return record

    def _save_forecast(self, log_id):
        from django.db import DatabaseError
        from tools.save_predictions import save_predictions

        run_key = f'camera-log-{log_id}'
        try:
            _, _, count = save_predictions(self.location.pk, run_key)
        except DatabaseError as exc:
            logging.error('Forecast save failed (%s): location_id=%s run=%s. Camera record retained.',
                          type(exc).__name__, self.location.pk, run_key)
            return
        logging.info('Forecast saved: location_id=%s run=%s targets=%s', self.location.pk, run_key, count)
