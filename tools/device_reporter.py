"""Report this Windows PC to an explicitly registered device."""
import argparse
import os
import time

import django
import psutil
from django.db import OperationalError, close_old_connections
from django.utils import timezone


def sample():
    drive = os.environ.get('SystemDrive', '')
    try:
        cpu = psutil.cpu_percent(interval=1)
    except (psutil.Error, OSError):
        cpu = None
    try:
        storage = psutil.disk_usage(drive + os.sep).percent if drive else None
    except (psutil.Error, OSError):
        storage = None
    return dict(cpu=cpu, drive=drive, storage=storage)


def report_once(device_id):
    from crowd_app.models import DeviceInfo, DeviceReport
    if not DeviceInfo.objects.filter(pk=device_id).exists():
        raise ValueError('未登録の端末IDです。端末情報の登録内容を確認してください。')
    values = sample()
    DeviceReport.objects.update_or_create(device_id=device_id,
        defaults={**values, 'reported_at': timezone.now()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device-id', required=True, type=int)
    args = parser.parse_args()
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    django.setup()
    from crowd_app.monitoring import REPORT_SECONDS

    print('運用PCの定期報告を開始します。終了は Ctrl+C。', flush=True)
    while True:
        start = time.monotonic()
        close_old_connections()
        try:
            report_once(args.device_id)
        except ValueError as exc:
            parser.error(str(exc))
        except OperationalError:
            print('DBへの定期報告に失敗しました。再試行します。', flush=True)
        time.sleep(max(0, REPORT_SECONDS - (time.monotonic() - start)))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('定期報告を停止しました。')
