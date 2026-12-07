"""Verified student guidance from the chart's future hourly values."""
import hashlib
import json
from urllib.request import Request, urlopen

from django.utils import timezone

from .models import ForecastSummary


EMPTY = '対象となる時間帯の予測データがありません'


def summary_choices(slots):
    counts = [count for hour, count in slots]

    def times(count):
        return '・'.join(f'{hour}時台' for hour, value in slots if value == count)

    high, low = max(counts), min(counts)
    high_text = str(high).removesuffix('.0')
    low_text = str(low).removesuffix('.0')
    if len(slots) == 1:
        body = f'対象は{times(high)}のみで、{high_text}人の見込みです。'
        alternative = f'予測があるのは{times(high)}のみです。利用人数は{high_text}人の見込みです。'
    elif high == low:
        body = f'対象の全時間帯で同じ{high_text}人の見込みです。'
        alternative = f'利用人数はどの対象時間帯も{high_text}人と予測されています。'
    else:
        body = (f'{times(high)}が{high_text}人で最も混み、'
                f'{times(low)}が{low_text}人で最も空く見込みです。')
        alternative = (f'予測では、最も空くのは{times(low)}の{low_text}人です。'
                       f'最も混むのは{times(high)}で、{high_text}人の見込みです。')
    return ['対象時間帯の予測では、' + body, alternative]


def summary_for(location, day, predictions):
    slots = sorted((timezone.localtime(p.predicted_at).hour, p.expected_count)
                   for p in predictions if p.expected_count is not None and not p.is_past)
    if not slots:
        return EMPTY
    choices = summary_choices(slots)
    identity = json.dumps([str(location.pk), day.isoformat(), slots, choices])
    key = hashlib.sha256(identity.encode()).hexdigest()
    job, _ = ForecastSummary.objects.get_or_create(
        fingerprint=key, defaults=dict(target_date=day, choices=choices, available_at=timezone.now()))
    return job.result if job.result in choices else choices[0]


def generate(choices):
    prompt = ('学生向けの混雑予測です。次の候補から読みやすい案内文を一つ選び、'
              '一字一句そのまま本文だけを回答してください。\n' + '\n'.join(choices))
    payload = dict(model='gemma3:4b', prompt=prompt, stream=False, keep_alive=0,
                   options=dict(temperature=0, num_predict=256))
    request = Request('http://127.0.0.1:11434/api/generate',
                      data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=45) as response:
        data = json.loads(response.read(65536))
    if not isinstance(data, dict) or data.get('done') is not True or not isinstance(data.get('response'), str):
        raise ValueError('Incomplete Ollama response')
    result = data['response'].strip()
    if result not in choices:
        raise ValueError('Unverified forecast text')
    return result
