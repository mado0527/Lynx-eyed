"""Run from the project root with python -m tools.forecast_summary_worker."""
import os

import django


if __name__ == '__main__':
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    django.setup()
    from crowd_app.forecast_summary_worker import run

    print('混雑予測の要約ワーカーを起動しました。5秒ごとに生成依頼を確認します。終了は Ctrl+C。', flush=True)
    try:
        run()
    except KeyboardInterrupt:
        print('混雑予測の要約ワーカーを停止しました。', flush=True)
