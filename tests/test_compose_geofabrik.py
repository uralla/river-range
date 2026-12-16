import json
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import compose_geofabrik as selection
import geofabrik as gf


class Compose(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.root = home / '261207'
        self.root.mkdir()
        self.masks = home / 'catalog/masks'
        self.masks.mkdir(parents=True)
        self.write(self.masks / 'plan.json', {'ids': [1, 2, 3]})
        self.write(self.masks.parent / 'source.json', {'static': {}})
        for k in (1, 2, 3):
            self.write(self.masks / f'{k}.geojson', {'id': k})

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data))

    def result(self, ident, key, version=1, stamp='2026-12-13T21:20:59Z', lake=None):
        folder = self.root / (ident * 20)
        parent = folder / 'basins' / str(key)
        out = parent / f'run-{version}'
        out.mkdir(parents=True)
        gpkg = out / 'candidate.gpkg'
        gpkg.write_bytes(b'fixture')
        receipt = {'plan_sha256': selection.sha(self.masks / 'plan.json'),
                   'sources': {'russia': {}}, 'osm': {'timestamp': stamp},
                   'masks': {str(key): selection.sha(self.masks / f'{key}.geojson')},
                   'lake_rules': [dict(basin=key, wikidata='Q1', mode='survey')] if lake else []}
        self.write(folder / 'inputs.json', receipt)
        self.write(parent / 'done.json', {'id': str(key), 'version': out.name, 'empty': False,
                    'sha256': selection.sha(gpkg),
                    'lakes': [dict(wikidata='Q1', status=lake)] if lake else []})
        return folder, gpkg

    def test_selects_two_independent_runs_in_requested_order(self):
        first, _ = self.result('a', 1)
        second, _ = self.result('b', 2)
        newest, _ = self.result('c', 1, 2)
        selected = selection.verified(self.root, self.masks, [2, 1])
        self.assertEqual([(folder, row['id']) for folder, row, _ in selected],
                         [(second, '2'), (newest, '1')])
        self.assertNotEqual(first, newest)

    def test_automatic_publish_uses_exact_checked_run(self):
        older, _ = self.result('a', 1)
        self.result('b', 1, stamp='2026-12-14T21:20:59Z')
        selected = selection.verified(self.root, self.masks, [1], ranked_run=older)
        self.assertEqual(selected[0][0], older)
        with self.assertRaisesRegex(ValueError, r'\[2\]'):
            selection.verified(self.root, self.masks, [2], ranked_run=older)

    def test_basin_publishes_only_after_ranking_succeeds(self):
        base = self.root / ('a' * 20)
        report = {}
        with patch.object(gf, 'trial', return_value=base) as trial, patch.object(gf, 'compose') as compose:
            gf.run_basin(self.root, self.masks, report, 1)
            trial.assert_called_once_with(self.root, self.masks, report, [1])
            compose.assert_called_once_with(self.root, self.masks, [1], update_current=True, ranked_run=base)
            compose.reset_mock()
            gf.run_basin(self.root, self.masks, report, 1, rank_only=True)
            compose.assert_not_called()
            trial.side_effect = ValueError('control failed')
            with self.assertRaisesRegex(ValueError, 'control failed'):
                gf.run_basin(self.root, self.masks, report, 1)
            compose.assert_not_called()

    def test_missing_or_changed_mask_blocks(self):
        self.result('a', 1)
        with self.assertRaisesRegex(ValueError, r'\[2\]'):
            selection.verified(self.root, self.masks, [1, 2])
        self.write(self.masks / '1.geojson', {'changed': True})
        with self.assertRaisesRegex(ValueError, r'\[1\]'):
            selection.verified(self.root, self.masks, [1])

    def test_corruption_blocks(self):
        _, gpkg = self.result('a', 1)
        gpkg.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'контрольная сумма'):
            selection.verified(self.root, self.masks, [1])

    def test_survey_must_pass_and_does_not_bypass_normal_controls(self):
        self.result('a', 1, lake='review')
        with self.assertRaises(ValueError):
            selection.verified(self.root, self.masks, [1], survey_only=True)
        self.result('b', 1, version=2, lake='connected')
        self.assertEqual(len(selection.verified(self.root, self.masks, [1], survey_only=True)), 1)
        with self.assertRaises(ValueError):
            selection.verified(self.root, self.masks, [1], [{'basin': 1, 'wikidata': 'Q2'}])

    def test_compose_uses_finished_files_without_fetch_or_ranking(self):
        a, _ = self.result('a', 1, lake='connected')
        b, _ = self.result('b', 2, lake='connected', stamp='2026-12-14T21:20:59Z')
        def build(base, entries, stamp, **kwargs):
            self.assertEqual([e['id'] for e in entries], ['1', '2'])
            self.assertEqual(kwargs['origins'], {'1': a, '2': b})
            self.assertEqual(stamp, '2026-12-13T21:20:59Z')
            self.assertTrue(kwargs['extra_meta']['survey_preview'])
            self.write(base / 'candidate.json', {'path': str(base / 'map')})
        with patch.object(gf.night, 'Manager') as manager, patch.object(
            gf.night, 'guard', return_value=nullcontext()
        ), patch.object(gf, 'acquire') as acquire, patch.object(
            gf.night, 'process'
        ) as process, patch.object(gf.night, 'build_map', side_effect=build):
            manager.return_value.root = gf.night.ROOT.parent
            gf.compose(self.root, self.masks, [1, 2], survey_preview=True)
        acquire.assert_not_called()
        process.assert_not_called()
        self.assertTrue((self.root / 'assembled.json').is_file())
        self.assertFalse((self.root / 'candidate.json').exists())

    def test_unrelated_live_catchment_preserved(self):
        work = self.root.parent
        live = work / 'releases/production'
        http = live / 'http'
        downloads = http / 'downloads' / 'ru-live'
        downloads.mkdir(parents=True)
        (work / 'current').symlink_to(live)
        (downloads / '2.gpkg').write_bytes(b'old ranked data')
        self.write(http / 'current.json', {
            'release': 'ru-live', 'basins': [{'id': '1'}, {'id': '2'}],
            'osm_snapshot': {'timestamp': '2026-12-13T21:20:59Z'}})
        entries, files, sources, old = selection.live_inputs(work, live, {'1', '3'})
        self.assertEqual(old, {'1', '2'})
        self.assertEqual([e['id'] for e in entries], ['2'])
        self.assertEqual(files['2'].read_bytes(), b'old ranked data')
        self.assertEqual(sources['2']['timestamp'], '2026-12-13T21:20:59Z')
        files['2'].unlink()
        with self.assertRaisesRegex(ValueError, 'покрытие не меняю'):
            selection.live_inputs(work, live, {'1', '3'})

    def test_switch_blocks_stale_or_smaller_release(self):
        import runpy
        m = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'deploy/production/switch-map.py'))
        work = self.root.parent / 'work'
        active = work / 'releases/production'
        (active / 'http').mkdir(parents=True)
        self.write(active / 'http/current.json', {'release': 'ru-live', 'basins': [{'id': '1'}, {'id': '2'}]})
        base = work / 'geofabrik/261207/assembled-yyyy'
        release = 'ru-20261215-050000-000000001'
        (base / release / 'http').mkdir(parents=True)
        self.write(base / 'publication.json', {'previous': str(work / 'other'), 'coverage': ['1','2']})
        with self.assertRaisesRegex(RuntimeError, 'уже сменилась'):
            m['assembled_target'](work, base, active, release)
        self.write(base / 'publication.json', {'previous': str(active), 'coverage': ['1','2']})
        self.write(base / release / 'http/current.json', {'production_update': True, 'basins': [{'id': '1'}]})
        with self.assertRaisesRegex(RuntimeError, 'уменьшает покрытие'):
            m['assembled_target'](work, base, active, release)
