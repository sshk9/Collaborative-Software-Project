"""Offline tests for config.py, metrics_common.py and both metric pilots.

Run from the Code metrics folder: python -m unittest -v test_metrics
Requires requests, radon and Git. No GitHub credentials or screening data needed.
"""
import datetime as dt
import importlib.util
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import metrics_common as common  # Also makes root-level config importable.
import config

HAS_RADON = importlib.util.find_spec('radon') is not None
if HAS_RADON:
    import complexity_pilot as cc
    import maintainability_pilot as mi


class ConfigurationTests(unittest.TestCase):
    def test_all_months(self):
        previous_end = None
        for n in range(-24, 24):
            start, end = config.month_bounds(n)
            if previous_end is not None:
                self.assertEqual(start, previous_end + dt.timedelta(days=1))
            day = start
            while day <= end:
                self.assertEqual(config.get_relative_month(day), n)
                day += dt.timedelta(days=1)
            previous_end = end
        self.assertEqual(config.month_bounds(-24)[0], config.PRE_START)
        self.assertEqual(config.month_bounds(-1)[1], config.PRE_END)
        self.assertEqual(config.month_bounds(0)[0], config.POST_START)
        self.assertEqual(previous_end, config.POST_END)

    def test_cutoff_and_timezone(self):
        for stamp, expected in [
            ('2022-11-29T23:59:59Z', -1),
            ('2022-11-30T00:00:00Z', 0),
            ('2022-11-30T00:30:00+01:00', -1),
            ('2023-02-28T00:00:00Z', 3),
            ('2024-02-29T00:00:00Z', 15),
            ('2024-11-29T23:59:59Z', 23),
        ]:
            with self.subTest(stamp=stamp):
                result = common.aligned_month(stamp)
                self.assertEqual(result['relative_month'], expected)
                self.assertEqual(result['period'], 'pre' if expected < 0 else 'post')
                self.assertEqual(result['month'], config.month_label(expected))
        for stamp in ('2020-11-29T23:59:59Z', '2024-11-30T00:00:00Z'):
            with self.assertRaises(ValueError):
                common.aligned_month(stamp)

    def test_regions(self):
        self.assertEqual(config.COUNTRY_TO_REGION['UK'], 'Western')
        self.assertEqual(config.COUNTRY_TO_REGION['Russia'], 'Eastern')
        self.assertNotIn('Brazil', config.COUNTRY_TO_REGION)
        self.assertEqual(config.RANDOM_SEED, 42)
        self.assertTrue(math.isnan(config.MISSING_METRIC_VALUE))


class SharedUtilityTests(unittest.TestCase):
    def test_manifest_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.csv'
            rows = [
                {'uid': 'abc', 'repo': 'Alice/one', 'period': 'pre', 'outcome': 'OK'},
                {'uid': 'abc', 'repo': 'Alice/one', 'period': 'post', 'outcome': 'OK'},
                {'uid': 'abc', 'repo': 'Alice/two', 'period': 'post', 'outcome': ''},
                {'uid': 'abc', 'repo': 'Alice/bad', 'period': 'post', 'outcome': 'FAIL'},
                {'uid': 'xyz', 'repo': 'Bob/one', 'period': 'pre', 'outcome': 'OK'},
            ]
            common.write_rows(path, rows, ['uid', 'repo', 'period', 'outcome'])
            self.assertEqual(common.read_csv(path), rows)
            mapping = common.build_manifest_map(path)
            self.assertEqual(mapping['abc'], {'Alice/one', 'Alice/two'})
            self.assertEqual(mapping['xyz'], {'Bob/one'})

    def test_changed_lines(self):
        self.assertEqual(common.changed_new_lines('a\nb\n', 'a\nc\n'), {2})
        self.assertEqual(common.changed_new_lines('', 'a\nb\n'), {1, 2})
        self.assertEqual(common.changed_new_lines('a\nb\n', 'a\n'), set())
        self.assertEqual(common.changed_new_lines('a\n', 'a\n'), set())

    def test_metadata_and_aggregation(self):
        a = common.monthly_metadata({'uid': 'a', 'country': 'UK', 'gender': 'feminine'}, '2022-11-30T00:00:00Z')
        b = common.monthly_metadata({'uid': 'b', 'country': 'India'}, '2022-11-30T00:00:00Z')
        later = common.monthly_metadata({'uid': 'a', 'country': 'UK', 'gender': 'feminine'}, '2023-01-30T00:00:00Z')
        self.assertEqual(a['region'], 'Western')
        self.assertEqual(a['group'], 'feminine')
        rows = [{**a, 'cc': 1}, {**a, 'cc': 4}, {**b, 'cc': 9}, {**later, 'cc': 2}]
        result = common.aggregate_monthly(rows, 'cc', 'n_functions', 'mean_cc')
        self.assertEqual([(r['uid'], r['relative_month'], r['n_functions'], r['mean_cc']) for r in result], [('a', 0, 2, 2.5), ('a', 2, 1, 2.0), ('b', 0, 1, 9.0)])
        self.assertEqual(common.aggregate_monthly([], 'cc', 'n_functions', 'mean_cc'), [])
        result = common.aggregate_monthly([{**a, 'mi': 60}, {**a, 'mi': 80}], 'mi', 'n_files', 'mean_mi')
        self.assertEqual(result[0]['mean_mi'], 70)
        self.assertEqual(result[0]['n_files'], 2)
        with self.assertRaises(ValueError):
            common.aggregate_monthly([{**a, 'cc': 1}, {**a, 'country': 'USA', 'cc': 2}], 'cc', 'n_functions', 'mean_cc')
        for row in ({'country': 'UK'}, {'uid': 'a', 'country': 'Brazil'}):
            with self.assertRaises(ValueError):
                common.monthly_metadata(row, '2022-11-30T00:00:00Z')

    @patch('metrics_common.api_get')
    def test_commit_pagination(self, api):
        def entry(i):
            return {
                'sha': str(i),
                'author': {'login': 'Alice'},
                'commit': {
                    'committer': {
                        'date': '2022-11-30T00:00:00Z'
                    }
                }
            }

        # Test normal pagination.
        api.side_effect = [
            [entry(i) for i in range(100)],
            [entry(100)]
        ]

        rows, truncated = common.commit_list(
            Mock(), 'Alice/one', 'Alice',
            '2022-11-30', '2024-11-29', 2
        )

        self.assertEqual(len(rows), 101)
        self.assertFalse(truncated)
        self.assertEqual(api.call_args.args[2]['author'], 'Alice')
        self.assertEqual(api.call_args.args[2]['page'], 2)

        # Test truncated pagination.
        api.side_effect = [
            [entry(i) for i in range(100)],
            [entry(100)]
        ]

        rows, truncated = common.commit_list(
            Mock(), 'Alice/one', 'Alice',
            '2022-11-30', '2024-11-29', 1
        )

        self.assertEqual(len(rows), 100)
        self.assertTrue(truncated)

        # Test unlimited pagination.
        api.side_effect = [
            [entry(i) for i in range(100)],
            [entry(100)]
        ]

        rows, truncated = common.commit_list(
            Mock(), 'Alice/one', 'Alice',
            '2022-11-30', '2024-11-29', 0
        )

        self.assertEqual(len(rows), 101)
        self.assertFalse(truncated)

        # Test author filtering and duplicate commits.
        wrong_author = entry(102)
        wrong_author['author'] = {'login': 'Bob'}

        api.side_effect = [
            [entry(0), entry(0), wrong_author]
        ]

        rows, truncated = common.commit_list(
            Mock(), 'Alice/one', 'Alice',
            '2022-11-30', '2024-11-29', 0
        )

        self.assertEqual(len(rows), 1)
        self.assertFalse(truncated)

        # Test unexpected API response.
        api.side_effect = None
        api.return_value = {'unexpected': True}

        with self.assertRaises(RuntimeError):
            common.commit_list(
                Mock(), 'Alice/one', 'Alice',
                '2022-11-30', '2024-11-29', 1
            )

    @patch('metrics_common.time.sleep')
    def test_api_retry(self, sleep):
        session = Mock()
        success = Mock(status_code=200)
        success.json.return_value = [{'sha': 'abc'}]
        session.get.side_effect = [Mock(status_code=503), success]
        self.assertEqual(common.api_get(session, 'https://example.invalid'), [{'sha': 'abc'}])
        self.assertEqual(session.get.call_count, 2)
        sleep.assert_called_once_with(1)


@unittest.skipUnless(shutil.which('git'), 'Git not installed')
class LocalGitTests(unittest.TestCase):
    def test_cache_filter_and_historical_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source'
            source.mkdir()
            def git(*args):
                return common.git(*args, cwd=source).strip()
            git('init')
            git('config', 'user.name', 'Test')
            git('config', 'user.email', 'test@example.invalid')
            (source / 'main.py').write_text('x = 1\n', encoding='utf-8')
            (source / 'docs').mkdir()
            (source / 'docs' / 'example.py').write_text('x = 2\n', encoding='utf-8')
            (source / 'readme.txt').write_text('text', encoding='utf-8')
            git('add', '.')
            git('commit', '-m', 'initial')
            first = git('rev-parse', 'HEAD')
            (source / 'main.py').write_text('x = 3\n', encoding='utf-8')
            git('commit', '-am', 'update')
            second = git('rev-parse', 'HEAD')
            bare = root / 'Alice__one.git'
            common.git('clone', '--bare', source, bare)
            self.assertEqual(common.ensure_repo('Alice/one', root, False), bare)
            self.assertEqual(common.tracked_python_files(bare, first), ['main.py'])
            self.assertEqual(common.tracked_python_files(bare, second), ['main.py'])
            self.assertEqual(common.source_at(bare, first, 'main.py'), 'x = 1\n')
            self.assertEqual(common.source_at(bare, second, 'main.py'), 'x = 3\n')
            self.assertIsNone(common.source_at(bare, second, 'absent.py'))
            with self.assertRaises(RuntimeError):
                common.ensure_repo('Other/missing', root, False)


@unittest.skipUnless(HAS_RADON, 'Install radon to run metric scoring and pipeline tests')
class MetricTests(unittest.TestCase):
    def test_complexity(self):
        simple = 'def f(x):\n    return x\n'
        branch = 'def f(x):\n    if x:\n        return 1\n    return 0\n'
        self.assertEqual(cc.scored_changed_functions('', simple), [('f', 1, 1)])
        self.assertEqual(cc.scored_changed_functions(simple, branch), [('f', 1, 2)])
        self.assertEqual(cc.scored_changed_functions(branch, branch), [])
        self.assertEqual(cc.scored_changed_functions('def f():\n    x = 1\n    return 0\n', 'def f():\n    return 0\n'), [])
        with self.assertRaises(SyntaxError):
            cc.scored_changed_functions('', 'def broken(:\n')

    def test_maintainability(self):
        from radon.metrics import mi_visit
        source = 'def f(x):\n    if x:\n        return 1\n    return 0\n'
        score = mi.scored_changed_file(source)
        self.assertTrue(0 <= score <= 100)
        self.assertAlmostEqual(score, mi_visit(source, multi=True))
        self.assertIsNone(mi.scored_changed_file('# comment only\n'))
        self.assertIsNone(mi.scored_changed_file(''))
        with self.assertRaises(SyntaxError):
            mi.scored_changed_file('def broken(:\n')

    def test_pipeline_deduplication_and_output(self):
        # Both entrypoints process the same fake history. GitHub is never contacted.
        versions = {'old': 'def f(x):\n    return x\n',
                    'new': 'def f(x):\n    if x:\n        return 1\n    return 0\n'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            passed, manifest = root / 'passed.csv', root / 'manifest.csv'
            common.write_rows(passed, [{'uid': 'abc', 'login': 'Alice', 'country': 'UK', 'gender': 'feminine'}], ['uid', 'login', 'country', 'gender'])
            common.write_rows(manifest, [{'uid': 'abc', 'repo': 'Alice/one', 'period': 'post'}], ['uid', 'repo', 'period'])
            def fake_commits(session, repo, username, start, end, max_pages):
                return ([('new', '2022-12-15T00:00:00Z'), ('old', '2022-11-30T00:00:00Z')] if start == '2022-11-30' else [], False)
            def fake_git(*args, **kwargs):
                if args[0] == 'cat-file': return ''
                if args[0] == 'rev-list': return 'new old' if args[-1] == 'new' else 'old'
                raise AssertionError(args)
            for module, count, metric, expected in [(cc, 'n_functions', 'mean_cc', 2), (mi, 'n_files', 'mean_mi', mi.scored_changed_file(versions['new']))]:
                with self.subTest(metric=metric):
                    prefix = root / metric
                    argv = [module.__file__, '--passed', str(passed), '--manifest', str(manifest), '--output', str(prefix)]
                    with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'GITHUB_TOKEN': 'offline-test'}), patch.object(module, 'ensure_repo', return_value=root), patch.object(module, 'commit_list', side_effect=fake_commits), patch.object(module, 'git', side_effect=fake_git), patch.object(module, 'tracked_python_files', return_value=['main.py']), patch.object(module, 'source_at', side_effect=lambda repo, sha, path: versions[sha]), patch.object(module.requests.Session, 'request', side_effect=AssertionError('Unexpected network call')):
                        module.main()
                    rows = common.read_csv(str(prefix) + '_monthly.csv')
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(set(rows[0]), set(config.COMMON_MONTHLY_COLUMNS) | {count, metric})
                    self.assertEqual(rows[0]['uid'], 'abc')
                    self.assertEqual(rows[0]['relative_month'], '0')
                    self.assertEqual(rows[0]['month'], '2022-11-30')
                    self.assertEqual(rows[0][count], '1')
                    self.assertAlmostEqual(float(rows[0][metric]), expected, places=4)
                    self.assertEqual(common.read_csv(str(prefix) + '_errors.csv'), [])


if __name__ == '__main__':
    unittest.main()
