"""Offline paired single-frame / five-second median experiment. NEVER accesses DB."""
import argparse
import csv
from datetime import datetime
import hashlib
from importlib.metadata import version
import logging
import math
import os
from pathlib import Path
import statistics
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.camera_masking import apply_mask, load_mask


def write_csv(path, rows, fields):
    with Path(path).open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def load_truth(path):
    """Intervals are manually reviewed constant-person periods, not estimates."""
    intervals = []
    if path:
        for row in read_csv(path):
            if not row['actual_count'].strip():
                continue
            start, end = float(row['start_s']), float(row['end_s'])
            count = int(row['actual_count'])
            if not all(math.isfinite(v) for v in (start, end)) or not 0 <= start < end or count < 0:
                raise ValueError('Invalid ground-truth interval')
            intervals.append((start, end, count))
        intervals.sort()
        if any(a[1] > b[0] for a, b in zip(intervals, intervals[1:])):
            raise ValueError('Ground-truth intervals overlap')
    return intervals


def truth_for_window(start, end, intervals):
    cursor, counts = start, set()
    for begins, finishes, count in intervals:
        if finishes <= cursor:
            continue
        if begins > cursor + 1e-8:
            break
        counts.add(count)
        cursor = min(end, finishes)
        if cursor >= end - 1e-8:
            return (next(iter(counts)), 'stable') if len(counts) == 1 else (None, 'changing')
    return None, 'unreviewed'


def summarize(samples, window_s=5.0, min_success=3, min_span_s=2.0, intervals=()):
    windows = []
    for window_id in sorted({row['window_id'] for row in samples}):
        rows = [row for row in samples if row['window_id'] == window_id]
        valid = [row for row in rows if row['count'] is not None]
        counts = [row['count'] for row in valid]
        span = valid[-1]['frame_s'] - valid[0]['frame_s'] if valid else 0
        complete = all(row['window_complete'] for row in rows)
        first = next(row for row in rows if row['sample_index'] == 0)
        raw = statistics.median(counts) if counts else None
        status = ('partial_window' if not complete else 'too_few_successes' if len(valid) < min_success
                  else 'insufficient_time_span' if span + 1e-8 < min_span_s else 'ok')
        adopted = math.floor(raw + 0.5) if status == 'ok' else None
        start, end = window_id * window_s, (window_id + 1) * window_s
        actual, truth_status = truth_for_window(start, end, intervals)
        single = first['count'] if complete else None
        windows.append({
            'window_id': window_id, 'start_s': start, 'end_s': end,
            'single_count': single, 'single_status': first['status'] if complete else 'partial_window',
            'median_count': adopted, 'median_status': status, 'median_raw': raw,
            'success_count': len(valid), 'attempt_count': len(rows),
            'counts': ';'.join(str(row['count']) if row['count'] is not None else 'FAIL' for row in rows),
            'minimum': min(counts) if counts else None, 'maximum': max(counts) if counts else None,
            'count_stdev': statistics.pstdev(counts) if counts else None, 'success_span_s': span,
            'single_detection_ms': first['detection_ms'],
            'median_detection_ms': sum(row['detection_ms'] for row in rows),
            'decode_ms': sum(row['decode_ms'] for row in rows),
            'compute_over_window': sum(row['detection_ms'] + row['decode_ms'] for row in rows) > window_s * 1000,
            'actual_count': actual, 'truth_status': truth_status,
            'single_error': single - actual if single is not None and actual is not None else None,
            'median_error': adopted - actual if adopted is not None and actual is not None else None,
        })
    return windows


def average(values):
    return statistics.mean(values) if values else None


def metrics(windows):
    paired = [row for row in windows if row['single_count'] is not None and row['median_count'] is not None]
    reviewed = [row for row in paired if row['truth_status'] == 'stable']
    result = []
    for method in ('single', 'median'):
        errors = [row[method + '_error'] for row in reviewed]
        steps = [abs(b[method + '_count'] - a[method + '_count'])
                 for a, b in zip(paired, paired[1:]) if b['window_id'] == a['window_id'] + 1]
        residual_steps = [abs(b[method + '_error'] - a[method + '_error'])
                          for a, b in zip(reviewed, reviewed[1:]) if b['window_id'] == a['window_id'] + 1]
        timing = [row[method + '_detection_ms'] for row in paired]
        result.append({
            'method': method, 'all_windows': len(windows),
            'valid_windows': sum(row[method + '_count'] is not None for row in windows),
            'paired_windows': len(paired), 'reviewed_paired_windows': len(reviewed),
            'mae_people': average([abs(value) for value in errors]), 'bias_people': average(errors),
            'max_absolute_error': max(map(abs, errors), default=None),
            'mean_absolute_count_step': average(steps),
            'mean_absolute_error_step': average(residual_steps),
            'mean_detection_ms': average(timing),
            'max_detection_ms': max(timing, default=None),
        })
    return result


def collect_samples(args):
    """Decode sequentially; sample different frames at identical video timestamps.

    This is OFFLINE, not a paced stream. All inference calls finish; an over-budget
    call is measured, not forcibly cancelled. Inference failure never means zero.
    """
    import cv2
    from ultralytics import YOLO
    import torch

    if not args.video.is_file() or not args.model.is_file():
        raise ValueError('Local video/model file not found; no downloads are performed')
    capture = cv2.VideoCapture(str(args.video))
    samples = []
    try:
        if not capture.isOpened():
            raise ValueError('Video could not be opened')
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError('A valid video frame rate is required')
        expected_frames = capture.get(cv2.CAP_PROP_FRAME_COUNT) if hasattr(cv2, 'CAP_PROP_FRAME_COUNT') else 0
        ok, frame = capture.read()
        if not ok or frame is None:
            raise ValueError('First video frame could not be decoded')
        mask = load_mask(args.mask_config, frame.shape)
        model = YOLO(str(args.model), task='detect')
        if model.names.get(0) != 'person':
            raise ValueError('Class 0 must be person')

        def sync():
            if args.device != 'cpu' and torch.cuda.is_available():
                torch.cuda.synchronize()

        def predict(image):
            result = model.predict(apply_mask(image, mask), classes=[0], conf=args.conf, iou=args.iou,
                                   imgsz=args.imgsz, device=args.device, verbose=False, save=False)[0]
            sync()
            return len(result.boxes)

        for _ in range(args.warmup):
            predict(frame)
        # Replay the file from its beginning after warm-up using a fresh reader.
        capture.release()
        capture = cv2.VideoCapture(str(args.video))
        if not capture.isOpened():
            raise ValueError('Video could not be reopened after warm-up')
        frame_index, target_index, last_s = 0, 0, -1.0
        decode_ms = 0.0
        timestamp_source = None
        while True:
            began = time.perf_counter()
            ok, frame = capture.read()
            decode_ms += (time.perf_counter() - began) * 1000
            if not ok or frame is None:
                break
            # File timestamps, never wall-clock time or repeated copies of one frame.
            at = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if frame_index == 0:
                origin = at if math.isfinite(at) and at >= 0 else 0.0
            at -= origin
            if frame_index and (not math.isfinite(at) or at <= last_s):
                raise ValueError('Non-increasing video timestamps; re-encode the video to constant frame rate')
            if not math.isfinite(at) or at < 0:
                raise ValueError('Video timestamp is unavailable')
            timestamp_source = 'OpenCV CAP_PROP_POS_MSEC (normalised to first frame)'
            last_s = at
            if args.max_windows and at >= args.max_windows * args.window_seconds - 1e-8:
                frame_index += 1
                break
            target = target_index * args.sample_seconds
            if at + 1e-8 >= target:
                while target < at - args.sample_seconds + 1e-8:
                    samples.append(sample_row(target_index, args, None, None, 'frame_gap', 0, decode_ms))
                    decode_ms = 0.0
                    target_index += 1
                    target = target_index * args.sample_seconds
                began = time.perf_counter()
                if target_index % round(args.window_seconds / args.sample_seconds) == 0:
                    logging.info('Processing window at video %.1fs (OFFLINE, NO DB SAVE)', target)
                try:
                    sync()
                    count = predict(frame)
                    status = 'ok'
                except Exception as exc:
                    count, status = None, 'inference_failed:' + type(exc).__name__
                elapsed = (time.perf_counter() - began) * 1000
                samples.append(sample_row(target_index, args, at, count, status, elapsed, decode_ms))
                logging.info('sample=%d video_s=%.3f count=%s status=%s detection_ms=%.1f',
                             target_index, at, count, status, elapsed)
                decode_ms = 0.0
                target_index += 1
            frame_index += 1
            if args.max_windows and at + 1 / fps >= args.max_windows * args.window_seconds - 1e-6:
                break
        duration = last_s + 1 / fps
        if samples:
            samples[-1]['decode_ms'] += decode_ms
        for row in samples:
            row['window_complete'] = (row['window_id'] + 1) * args.window_seconds <= duration + 1e-6
        stopped_at_limit = bool(args.max_windows and duration >= args.max_windows * args.window_seconds - 1e-6)
        ended_early = bool(math.isfinite(expected_frames) and expected_frames > frame_index + 1 and not stopped_at_limit)
        if ended_early:
            logging.warning('Decode stopped before the advertised frame count. Remaining video is untested; no zero fallback.')
        return samples, {'fps': fps, 'decoded_frames': frame_index,
                         'decoded_duration_s': duration, 'timestamp_source': timestamp_source,
                         'decode_ended_early': ended_early}
    finally:
        capture.release()


def sample_row(index, args, at, count, status, elapsed, decoding):
    per_window = round(args.window_seconds / args.sample_seconds)
    return {'window_id': index // per_window, 'sample_index': index % per_window,
            'target_s': index * args.sample_seconds, 'frame_s': at,
            'count': count, 'status': status, 'detection_ms': elapsed,
            'decode_ms': decoding, 'window_complete': False}


def make_plot(windows, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    fig, axes = plt.subplots(3, 1, figsize=(12, 10), sharex=True, constrained_layout=True)
    xs = [row['start_s'] for row in windows]
    for method, label, color in (('single', 'Single frame', '#2563eb'), ('median', '5s median', '#15803d')):
        ys = [row[method + '_count'] if row[method + '_count'] is not None else math.nan for row in windows]
        axes[0].plot(xs, ys, '-o', label=label, color=color)
        axes[1].plot(xs, [abs(row[method + '_error']) if row[method + '_error'] is not None else math.nan
                         for row in windows], '-o', label=label, color=color)
        axes[2].plot(xs, [row[method + '_detection_ms'] for row in windows], '-o', label=label, color=color)
    if any(row['actual_count'] is not None for row in windows):
        axes[0].plot(xs, [row['actual_count'] if row['actual_count'] is not None else math.nan for row in windows],
                     '-s', color='#111827', label='Reviewed actual (constant within window)')
    axes[0].vlines(xs, [row['minimum'] if row['minimum'] is not None else math.nan for row in windows],
                   [row['maximum'] if row['maximum'] is not None else math.nan for row in windows],
                   colors='#64748b', linewidth=4, alpha=.4, label='Within-window min/max')
    highest = max([1] + [row[key] for row in windows for key in ('maximum', 'actual_count') if row[key] is not None])
    axes[0].set_ylim(0, math.ceil(highest * 1.15))
    axes[0].set_ylabel('People')
    axes[0].yaxis.set_major_locator(MaxNLocator(integer=True))
    axes[0].set_title('Same video / same model / offline / NO DB SAVE')
    axes[1].set_ylabel('Absolute error (people)')
    largest_error = max([0] + [abs(row[key]) for row in windows for key in ('single_error', 'median_error')
                              if row[key] is not None])
    axes[1].set_ylim(0, max(1, math.ceil(largest_error * 1.15)))
    axes[1].yaxis.set_major_locator(MaxNLocator(integer=True))
    if not any(row['actual_count'] is not None for row in windows):
        axes[1].text(.5, .5, 'No reviewed actual counts: accuracy NOT scored',
                     ha='center', va='center', transform=axes[1].transAxes)
    axes[2].set_ylabel('Detection compute (ms)')
    axes[2].set_ylim(bottom=0)
    axes[2].set_xlabel('Window start (video seconds); not live response latency')
    for axis in axes:
        axis.grid(alpha=.25)
        axis.legend(loc='best', fontsize=9)
    fig.savefig(output, dpi=160)
    plt.close(fig)


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--video', type=Path, help='Existing local video, never a live URL')
    source.add_argument('--rescore', type=Path, help='Existing result folder; recompute with reviewed truth, no YOLO')
    parser.add_argument('--truth', type=Path, help='CSV: start_s,end_s,actual_count,notes; blanks are unreviewed')
    parser.add_argument('--model', type=Path, default=ROOT / '.camera-runtime/models/yolo11n.pt')
    parser.add_argument('--mask-config', type=Path)
    parser.add_argument('--window-seconds', type=float, default=5)
    parser.add_argument('--sample-seconds', type=float, default=.5)
    parser.add_argument('--min-success', type=int, default=3)
    parser.add_argument('--min-span-seconds', type=float, default=2)
    parser.add_argument('--max-windows', type=int, default=0)
    parser.add_argument('--warmup', type=int, default=3)
    parser.add_argument('--conf', type=float, default=.25)
    parser.add_argument('--iou', type=float, default=.7)
    parser.add_argument('--imgsz', type=int, default=640)
    parser.add_argument('--device', default='cpu')
    parser.add_argument('--output-dir', type=Path, default=ROOT / '.camera-runtime/count-comparisons')
    parser.add_argument('--no-plot', action='store_true')
    args = parser.parse_args(argv)
    values = (args.window_seconds, args.sample_seconds, args.min_span_seconds, args.conf, args.iou)
    if not all(math.isfinite(value) for value in values):
        parser.error('All numeric settings must be finite')
    if not 0 < args.sample_seconds < args.window_seconds or not 0 <= args.min_span_seconds < args.window_seconds:
        parser.error('Sample/span settings are outside the window')
    count = args.window_seconds / args.sample_seconds
    if not math.isclose(count, round(count)) or not 1 <= args.min_success <= count:
        parser.error('Window must be divisible by sample interval; min-success must be feasible')
    if args.max_windows < 0 or args.warmup < 1 or args.imgsz <= 0 or not 0 < args.conf <= 1 or not 0 < args.iou <= 1:
        parser.error('Invalid inference settings')
    return args


def run(args):
    base = args.rescore if args.rescore else args.output_dir
    output = base / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=False)
    handler = logging.FileHandler(output / 'comparison.log', mode='x', encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logging.getLogger().addHandler(handler)
    try:
        return _run(args, output)
    except BaseException as exc:
        logging.error('Incomplete comparison (%s); not a completed accuracy result. NO DB SAVE.', type(exc).__name__)
        raise
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def _run(args, output):
    truth = load_truth(args.truth)
    if args.rescore:
        config = {row['key']: row['value'] for row in read_csv(args.rescore / 'run.csv')}
        args.window_seconds = float(config['window_seconds'])
        args.min_success = int(config['min_success'])
        args.min_span_seconds = float(config['min_span_seconds'])
        samples = read_csv(args.rescore / 'samples.csv')
        for row in samples:
            for key in ('window_id', 'sample_index'):
                row[key] = int(row[key])
            row['count'] = int(row['count']) if row['count'] else None
            row['frame_s'] = float(row['frame_s']) if row['frame_s'] else None
            for key in ('target_s', 'detection_ms', 'decode_ms'):
                row[key] = float(row[key])
            row['window_complete'] = row['window_complete'] == 'True'
        config['parent_run'] = str(args.rescore.resolve())
    else:
        os.environ.setdefault('YOLO_CONFIG_DIR', str(ROOT / '.camera-runtime/config'))
        samples, metadata = collect_samples(args)
        config = {**metadata, 'video_sha256': sha256(args.video), 'model_sha256': sha256(args.model),
                  'video': str(args.video.resolve()), 'model': str(args.model.resolve()),
                  'mask_sha256': sha256(args.mask_config) if args.mask_config else '',
                  'window_seconds': args.window_seconds, 'sample_seconds': args.sample_seconds,
                  'min_success': args.min_success, 'min_span_seconds': args.min_span_seconds,
                  'conf': args.conf, 'iou': args.iou, 'imgsz': args.imgsz, 'device': args.device,
                  'warmup': args.warmup, 'db_saved': False, 'mode': 'offline-video',
                  'python_version': sys.version.split()[0], 'opencv_version': version('opencv-python'),
                  'ultralytics_version': version('ultralytics'), 'torch_version': version('torch')}
    if not samples:
        raise ValueError('No sample frames were obtained')
    config['truth_sha256'] = sha256(args.truth) if args.truth else ''
    windows = summarize(samples, args.window_seconds, args.min_success, args.min_span_seconds, truth)
    stats = metrics(windows)
    write_csv(output / 'run.csv', [{'key': key, 'value': value} for key, value in config.items()], ['key', 'value'])
    write_csv(output / 'samples.csv', samples, list(samples[0]))
    write_csv(output / 'windows.csv', windows, list(windows[0]))
    write_csv(output / 'summary.csv', stats, list(stats[0]))
    write_csv(output / 'truth-template.csv', [{'start_s': row['start_s'], 'end_s': row['end_s'],
              'actual_count': '', 'notes': ''} for row in windows], ['start_s', 'end_s', 'actual_count', 'notes'])
    if not args.no_plot:
        make_plot(windows, output / 'comparison.png')
    for row in windows:
        logging.info('window=%d counts=[%s] successes=%d single=%s median=%s raw=%s range=%s..%s detection_ms=%.1f status=%s',
                     row['window_id'], row['counts'], row['success_count'], row['single_count'], row['median_count'],
                     row['median_raw'], row['minimum'], row['maximum'], row['median_detection_ms'], row['median_status'])
    for row in stats:
        logging.info('%s paired=%d reviewed=%d MAE=%s error_step=%s detection_ms=%s', row['method'],
                     row['paired_windows'], row['reviewed_paired_windows'], row['mae_people'],
                     row['mean_absolute_error_step'], row['mean_detection_ms'])
    logging.info('Results: %s (OFFLINE, NO DB SAVE)', output)
    return output


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        run(parse_args())
    except KeyboardInterrupt:
        logging.error('Stopped. An incomplete run is not a completed comparison; NO DB SAVE.')
        sys.exit(130)
    except Exception as exc:
        logging.error('Comparison failed (%s): %s; NO DB SAVE', type(exc).__name__, exc)
        sys.exit(1)
