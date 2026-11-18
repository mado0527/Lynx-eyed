import argparse
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.compare_camera_counts import (
    collect_samples, load_truth, metrics, parse_args, run, sample_row, summarize, truth_for_window,
)


def samples(counts, window=0, complete=True, times=None):
    return [{'window_id': window, 'sample_index': i, 'target_s': window * 5 + i * .5,
             'frame_s': window * 5 + (times[i] if times is not None else i * .5),
             'count': count, 'status': 'ok' if count is not None else 'inference_failed:TestError',
             'detection_ms': 10, 'decode_ms': 1, 'window_complete': complete}
            for i, count in enumerate(counts)]


class CountComparisonTests(unittest.TestCase):
    def test_even_median_rounds_half_up_and_zero_is_a_success(self):
        row = summarize(samples([0, 1], times=[0, 4]), min_success=2)[0]
        self.assertEqual(row['single_count'], 0)
        self.assertEqual(row['median_count'], 1)
        self.assertEqual(row['median_raw'], .5)
        self.assertEqual(row['minimum'], 0)
        self.assertEqual(row['maximum'], 1)

    def test_failures_are_not_zero_and_first_failure_is_not_replaced(self):
        row = summarize(samples([None, 0, 0, 2, None], times=[0, .5, 1, 3, 4]))[0]
        self.assertIsNone(row['single_count'])
        self.assertEqual(row['median_count'], 0)
        self.assertEqual(row['success_count'], 3)
        self.assertEqual(row['median_detection_ms'], 50)
        self.assertEqual(metrics([row])[0]['paired_windows'], 0)

    def test_too_few_too_short_and_partial_windows_are_not_adopted(self):
        for values, kwargs, expected in (
            ([1, None, 1], {}, 'too_few_successes'),
            ([1, 1, 1], {}, 'insufficient_time_span'),
            ([1] * 10, {'complete': False}, 'partial_window'),
        ):
            with self.subTest(expected=expected):
                row = summarize(samples(values, **kwargs))[0]
                self.assertIsNone(row['median_count'])
                self.assertEqual(row['median_status'], expected)

    def test_common_pairing_for_accuracy_and_gaps_do_not_create_jitter_steps(self):
        rows = samples([10, 12, 12, 12, 12]) + samples([20, None], 1)
        rows += samples([14, 12, 12, 12, 12], 2)
        windows = summarize(rows, intervals=[(0, 15, 11)])
        stats = metrics(windows)
        self.assertEqual(stats[0]['paired_windows'], 2)
        self.assertEqual(stats[0]['valid_windows'], 3)
        self.assertEqual(stats[1]['valid_windows'], 2)
        self.assertEqual(stats[0]['mae_people'], 2)
        self.assertEqual(stats[1]['mae_people'], 1)
        self.assertIsNone(stats[0]['mean_absolute_count_step'])
        self.assertIsNone(stats[1]['mean_absolute_error_step'])

    def test_jitter_removes_actual_person_count_changes(self):
        rows = samples([10] * 10) + samples([20] * 10, 1)
        stats = metrics(summarize(rows, intervals=[(0, 5, 10), (5, 10, 20)]))
        self.assertEqual(stats[0]['mean_absolute_count_step'], 10)
        self.assertEqual(stats[0]['mean_absolute_error_step'], 0)
        self.assertEqual(stats[0]['mae_people'], 0)

    def test_missing_truth_is_blank_and_changing_truth_not_scored_as_stable(self):
        self.assertEqual(truth_for_window(0, 5, []), (None, 'unreviewed'))
        self.assertEqual(truth_for_window(0, 5, [(0, 2, 20), (2, 5, 21)]), (None, 'changing'))
        self.assertEqual(truth_for_window(0, 5, [(0, 2, 20), (2, 5, 20)]), (20, 'stable'))
        stats = metrics(summarize(samples([20] * 10)))
        self.assertIsNone(stats[0]['mae_people'])
        self.assertEqual(stats[0]['reviewed_paired_windows'], 0)

    def test_truth_validation_rejects_overlaps_negative_and_missing_coverage(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'truth.csv'
            path.write_text('start_s,end_s,actual_count\n0,5,\n5,10,0\n', encoding='utf-8')
            self.assertEqual(load_truth(path), [(5, 10, 0)])
            for text in ('0,5,2\n4,6,2', '0,5,-1', 'nan,5,2', '0,5,2.5'):
                path.write_text('start_s,end_s,actual_count\n' + text, encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_truth(path)

    def test_rescore_uses_saved_samples_without_loading_yolo_and_keeps_original(self):
        from tools.compare_camera_counts import write_csv
        with TemporaryDirectory() as directory:
            root = Path(directory)
            values = samples([20] * 10)
            write_csv(root / 'samples.csv', values, list(values[0]))
            write_csv(root / 'run.csv', [
                {'key': 'window_seconds', 'value': 5}, {'key': 'min_success', 'value': 3},
                {'key': 'min_span_seconds', 'value': 2},
            ], ['key', 'value'])
            truth = root / 'truth.csv'
            truth.write_text('start_s,end_s,actual_count\n0,5,21\n', encoding='utf-8')
            before = (root / 'samples.csv').read_bytes()
            with patch('tools.compare_camera_counts.collect_samples', side_effect=AssertionError('must not infer')):
                output = run(parse_args(['--rescore', str(root), '--truth', str(truth), '--no-plot']))
            self.assertEqual(before, (root / 'samples.csv').read_bytes())
            with (output / 'summary.csv').open(encoding='utf-8-sig') as stream:
                self.assertEqual(next(csv.DictReader(stream))['mae_people'], '1')

    def test_no_save_db_option_or_impossible_sampling_settings(self):
        for extra in (['--save-db'], ['--sample-seconds', '3'], ['--min-success', '11'],
                      ['--min-span-seconds', '5'], ['--conf', 'nan']):
            with self.subTest(extra=extra), patch('sys.stderr'), self.assertRaises(SystemExit):
                parse_args(['--video', 'unused.mp4', *extra])

    def test_sequential_decode_samples_new_frames_and_max_windows_is_complete(self):
        import numpy as np

        class Capture:
            def __init__(self):
                self.index = -1
                self.closed = False

            def isOpened(self):
                return True

            def read(self):
                self.index += 1
                return ((True, np.full((8, 8, 3), self.index, dtype=np.uint8))
                        if self.index < 60 else (False, None))

            def get(self, prop):
                return 4 if prop == 1 else self.index * 250

            def release(self):
                self.closed = True

        captures = []

        def factory(path):
            capture = Capture()
            captures.append(capture)
            return capture

        fake_cv = SimpleNamespace(VideoCapture=factory, CAP_PROP_FPS=1, CAP_PROP_POS_MSEC=2)
        model = SimpleNamespace(names={0: 'person'}, predict=lambda frame, **kwargs:
                                [SimpleNamespace(boxes=[None] * int(frame[0, 0, 0]))])
        fake_yolo = SimpleNamespace(YOLO=lambda *args, **kwargs: model)
        fake_torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
        with TemporaryDirectory() as directory:
            video = Path(directory) / 'fake.mp4'
            model_path = Path(directory) / 'fake.pt'
            video.touch()
            model_path.touch()
            args = parse_args(['--video', str(video), '--model', str(model_path), '--max-windows', '2'])
            with patch.dict('sys.modules', {'cv2': fake_cv, 'ultralytics': fake_yolo, 'torch': fake_torch}):
                values, metadata = collect_samples(args)
        self.assertEqual([row['count'] for row in values], list(range(0, 40, 2)))
        self.assertEqual(len(values), 20)
        self.assertTrue(all(row['window_complete'] for row in values))
        self.assertEqual(metadata['decoded_frames'], 40)
        self.assertTrue(all(capture.closed for capture in captures))


if __name__ == '__main__':
    unittest.main()
