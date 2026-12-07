"""One scheduled forecast snapshot for one registered location."""
import argparse
import os
from datetime import timedelta
from decimal import Decimal

import django


def save_predictions(location_id, run_key=None):
    from django.db import transaction
    from django.utils import timezone
    from crowd_app.average_forecast import hourly_averages
    from crowd_app.models import CrowdPrediction, LocationMaster, PredictionRun

    with transaction.atomic():
        location = LocationMaster.objects.select_for_update().get(pk=location_id)
        generated_at = timezone.now()
        key = run_key or timezone.localtime(generated_at).strftime('%Y%m%d-%H%M')
        run, created = PredictionRun.objects.get_or_create(
            location=location, run_key=key, defaults={'generated_at': generated_at})
        if not created:
            return key, False, CrowdPrediction.objects.filter(run=run).count()
        rows = [CrowdPrediction(location=location, run=run, predicted_at=p.predicted_at,
                                expected_count=Decimal(str(p.expected_count)))
                for p in hourly_averages(location, generated_at)
                if p.predicted_at > generated_at and p.expected_count is not None]
        CrowdPrediction.objects.bulk_create(rows)
        return key, True, len(rows)


def main():
    parser = argparse.ArgumentParser(description='指定場所の、まだ始まっていない時間帯の予測を1回保存します。')
    parser.add_argument('--location-id', required=True, type=int)
    parser.add_argument('--run-id', help='再試行時は同じ識別子を指定。省略時は日本時間の年月日・時分。')
    parser.add_argument('--show', action='store_true', help='指定した生成回の保存結果を読み取ります。')
    args = parser.parse_args()
    if args.run_id is not None and (not args.run_id.strip() or len(args.run_id) > 100):
        parser.error('--run-id は1〜100文字で指定してください。')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    django.setup()
    from crowd_app.models import CrowdPrediction, LocationMaster, PredictionRun
    if args.show:
        from django.utils import timezone
        if not args.run_id:
            parser.error('--show には確認する --run-id が必要です。')
        run = PredictionRun.objects.filter(location_id=args.location_id, run_key=args.run_id).select_related('location').first()
        if run is None:
            parser.error('指定場所・生成回の履歴がありません。')
        print(f'場所={run.location.name} (ID={run.location_id}) 生成日時={timezone.localtime(run.generated_at).isoformat()}')
        rows = CrowdPrediction.objects.filter(run=run).order_by('predicted_at')
        for row in rows:
            start = timezone.localtime(row.predicted_at)
            print(f'{start.isoformat()} ～ {(start + timedelta(hours=1)).isoformat()}  {row.expected_count}人')
        print(f'予測={len(rows)}件')
        return
    try:
        key, created, count = save_predictions(args.location_id, args.run_id)
    except LocationMaster.DoesNotExist:
        parser.error('指定した場所IDは登録されていません。')
    status = '保存完了' if created else '保存済み'
    print(f'{status} 場所ID={args.location_id} 生成回={key} 予測={count}件')


if __name__ == '__main__':
    main()
