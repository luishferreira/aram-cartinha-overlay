"""Testes de especificação: rodada "só ARAMGG" do job diário (tools/data/daily.py).

Expectativas derivadas de docs/data/aramgg-api.md (parágrafo "Rodada só ARAMGG"), da docstring
de tools/data/daily.py e do pedido do coordenador. Tudo offline: executor de passos falso,
pastas temporárias, seed_last_good substituído, chave sintética, índice publicado falso.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from tools.data import daily

from tests.test_spec_daily_job import arg_after, classify
from tests.test_spec_publish_data import INDEX_URL_SPEC, FakeFetcher

NAME = 'daily-20261204-0300'
CLOCK = lambda: datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)  # noqa: E731
SYNTHETIC_KEY = 'hx_live_0123456789abcdef0123456789abcdef'
LAST_GOOD = 'research/item-sources/last-good'
REFRESH = 'research/item-sources/patch-refresh'
RECORD = 'research/daily-sources.json'
ARAMGG_POINTER = 'research/aramgg-api/current.json'
PUBLIC = ['aramkit', 'opgg', 'blitz', 'arammayhem']
ITEMS = ['items:arammayhem', 'items:opgg', 'items:lemonnation']
SKIPPED = ['conditionals', *ITEMS]
AFTER = ['build', 'verify', 'derive', 'runtime', 'publish']

# Registro sintético das fontes (rodada publicada anterior), cada uma com a própria data.
SYNTHETIC_RECORD = {
    'aramkit': {'collected_at': '2026-12-01T03:00:00+00:00', 'run': 'daily-20261201-0300',
                'reference': {'aramkit': '16.24', 'blitz': '26.20'}},
    'blitz': {'collected_at': '2026-12-02T03:00:00+00:00', 'run': 'daily-20261202-0300',
              'reference': {'aramkit': '16.10', 'blitz': '26.24'}},
    'opgg': {'collected_at': '2026-11-30T03:00:00+00:00', 'run': 'daily-20261130-0300',
             'reference': {'aramkit': '16.24', 'blitz': '26.24'}},
    'arammayhem': {'collected_at': '2026-11-29T03:00:00+00:00', 'run': 'daily-20261129-0300',
                   'reference': {'aramkit': '16.24', 'blitz': '26.24'}},
    **{item: {'collected_at': f'2026-11-2{i}T03:00:00+00:00', 'run': f'daily-2026112{i}-0300',
              'reference': {'aramkit': '16.24', 'blitz': '26.24'}} for i, item in enumerate(ITEMS, 1)},
}


def put(root, files):
    for relative, data in files.items():
        path = Path(root)/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def read_json(path):
    return json.loads(Path(path).read_text('utf8'))


def last_good_files():
    """Saídas sintéticas de last-good para cada fonte de itens (nomes da tabela do job)."""
    files = {}
    for source, names in daily.ITEM_OUTPUTS.items():
        for name in names:
            if name.endswith('.json'):
                files[f'{LAST_GOOD}/{name}'] = {'synthetic': f'{source}:{name}'}
            else:  # pasta de páginas brutas
                files[f'{LAST_GOOD}/{name}/page-synthetic.html'] = f'<html>{source}</html>'.encode()
    return files


class OnlyRunner:
    """Executor falso. behaviors[step]: int ou callable(command) -> int."""

    def __init__(self, behaviors=None, new_snapshot=True):
        self.behaviors = behaviors or {}
        self.new_snapshot = new_snapshot
        self.calls = []
        self.commands = {}

    def __call__(self, command, log_path, stdin_text=None):
        step = classify(command)
        self.calls.append(step)
        self.commands[step] = [str(c) for c in command]
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text('synthetic', 'utf8')
        if step in self.behaviors:
            behavior = self.behaviors[step]
            return behavior if isinstance(behavior, int) else behavior(command)
        if step == 'fetch':
            workspace = Path(arg_after(command, '--workspace'))
            if not (workspace/'intake.json').exists():
                # Intake semeada, sem fonte pública coletada; dados do último pacote publicado.
                put(workspace, {
                    'intake.json': {'sources': [], 'completed': {}, 'status': 'complete'},
                    'research/aramkit-data/manifest.json': [
                        {'url': 'https://data.aramkit.com/data/16.24-synthetic1/champion-details/1.json'}],
                    ARAMGG_POINTER: {'release': 'old', 'snapshot': 'old-snapshot'},
                    RECORD: SYNTHETIC_RECORD})
        if step == 'aramgg' and self.new_snapshot:
            output = Path(arg_after(command, '--output'))
            put(output, {'current.json': {'release': 'new', 'snapshot': 'new-snapshot'}})
        if step == 'publish':
            report = Path(arg_after(command, '--report'))
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({'ok': True, 'published': False, 'generation': 'synthetic'}), 'utf8')
        return 0


class OnlyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-only-aramgg-'))
        self.intakes = self.tmp/'intake'
        self.records = self.tmp/'daily-data'/'runs'
        self.intakes.mkdir(parents=True)
        self.seeded = last_good_files()
        patcher = mock.patch.object(daily, 'seed_last_good', side_effect=self.fake_seed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_seed(self, workspace, *args, **kw):
        put(workspace, self.seeded)

    @property
    def workspace(self):
        return self.intakes/NAME

    def run_job(self, runner, only='aramgg'):
        return daily.run_job(NAME, key=SYNTHETIC_KEY, runner=runner, clock=CLOCK,
                             intakes=self.intakes, records=self.records, keep=7, only=only)

    def intake(self):
        return read_json(self.workspace/'intake.json')


class TestOnlyFetch(OnlyCase):
    def test_fetch_with_empty_sources(self):
        runner = OnlyRunner()
        self.run_job(runner)
        fetch = runner.commands['fetch']
        self.assertIn('--sources', fetch)
        after = arg_after(fetch, '--sources')
        self.assertTrue(after is None or after.startswith('--'), fetch)
        for source in PUBLIC:
            self.assertNotIn(source, fetch)


class TestOnlySkipsCollectors(OnlyCase):
    def test_conditionals_and_items_skipped(self):
        state = self.run_job(OnlyRunner())
        for step in SKIPPED:
            with self.subTest(step=step):
                self.assertEqual(state['steps'][step]['status'], 'skipped')

    def test_runner_not_called_for_skipped(self):
        runner = OnlyRunner()
        self.run_job(runner)
        for step in SKIPPED:
            with self.subTest(step=step):
                self.assertNotIn(step, runner.calls)

    def test_items_copy_last_good_to_refresh(self):
        self.run_job(OnlyRunner())
        for relative, data in last_good_files().items():
            target = self.workspace/relative.replace(LAST_GOOD, REFRESH, 1)
            with self.subTest(file=relative):
                self.assertTrue(target.exists())
                expected = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.assertEqual(target.read_bytes(), expected)

    def test_items_without_last_good_fail(self):
        self.seeded = {}
        runner = OnlyRunner()
        state = self.run_job(runner)
        self.assertEqual(state['status'], 'failed')
        self.assertIn(state.get('failed_step'), ITEMS)
        self.assertNotIn('build', runner.calls)


class TestOnlyNewSnapshot(OnlyCase):
    def test_continues_to_publish(self):
        runner = OnlyRunner()
        state = self.run_job(runner)
        self.assertEqual([c for c in runner.calls if c in AFTER], AFTER)
        self.assertEqual(state['status'], 'complete')
        self.assertEqual(state['steps']['sources']['status'], 'ok')

    def test_public_and_items_declared_stale(self):
        self.run_job(OnlyRunner())
        stale = self.intake().get('stale_sources') or {}
        for source in [*PUBLIC, *ITEMS]:
            with self.subTest(source=source):
                self.assertIn(source, stale)
        self.assertNotIn('aramgg', stale)

    def test_stale_dates_come_from_record(self):
        self.run_job(OnlyRunner())
        stale = self.intake()['stale_sources']
        for source in [*PUBLIC, *ITEMS]:
            with self.subTest(source=source):
                self.assertEqual(stale[source].get('last_collected'), SYNTHETIC_RECORD[source]['collected_at'])

    def test_nothing_excluded(self):
        self.run_job(OnlyRunner())
        self.assertFalse(self.intake().get('excluded_sources'))


class TestOnlySameSnapshot(OnlyCase):
    def test_unchanged_builds_nothing(self):
        runner = OnlyRunner(new_snapshot=False)
        state = self.run_job(runner)
        self.assertEqual(state['status'], 'unchanged')
        for step in AFTER:
            with self.subTest(step=step):
                self.assertNotIn(step, runner.calls)


class TestOnlyAramggFailure(OnlyCase):
    def test_failure_is_failed_not_degraded(self):
        runner = OnlyRunner({'aramgg': 1})
        state = self.run_job(runner)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'aramgg')
        self.assertNotEqual(state['steps']['aramgg']['status'], 'degraded')
        self.assertNotIn('build', runner.calls)

    def test_resume_runs_aramgg_again(self):
        self.run_job(OnlyRunner({'aramgg': 1}))
        second = OnlyRunner()
        self.run_job(second)
        self.assertIn('aramgg', second.calls)
        self.assertNotIn('fetch', second.calls)


class TestOnlyModeKeptOnResume(OnlyCase):
    def test_resume_without_only_stays_in_mode(self):
        self.run_job(OnlyRunner({'aramgg': 1}))
        second = OnlyRunner()
        state = self.run_job(second, only=None)
        for step in SKIPPED:
            with self.subTest(step=step):
                self.assertNotIn(step, second.calls)
        self.assertEqual(state['status'], 'complete')

    def test_resume_without_only_aramgg_failure_still_failed(self):
        self.run_job(OnlyRunner({'aramgg': 1}))
        state = self.run_job(OnlyRunner({'aramgg': 1}), only=None)
        self.assertEqual(state.get('failed_step'), 'aramgg')
        self.assertEqual(state['status'], 'failed')


class TestScheduledModeUnchanged(OnlyCase):
    def test_scheduled_aramgg_failure_is_degraded(self):
        def fetch(command):
            put(Path(arg_after(command, '--workspace')), {'intake.json': {
                'completed': {'aramkit': {'patch': '16.24'}, 'opgg': {}, 'blitz': {}, 'arammayhem': {}},
                'status': 'complete'}})
            return 0
        runner = OnlyRunner({'fetch': fetch, 'aramgg': 1})
        state = self.run_job(runner, only=None)
        self.assertEqual(state['steps']['aramgg']['status'], 'degraded')
        self.assertIn('build', runner.calls)

    def test_scheduled_fetch_lists_public_sources(self):
        def fetch(command):
            put(Path(arg_after(command, '--workspace')), {'intake.json': {
                'completed': {'aramkit': {'patch': '16.24'}, 'opgg': {}, 'blitz': {}, 'arammayhem': {}},
                'status': 'complete'}})
            return 0
        runner = OnlyRunner({'fetch': fetch})
        self.run_job(runner, only=None)
        for source in PUBLIC:
            self.assertIn(source, runner.commands['fetch'])


# ---------------------------------------------------------------- registro: reference da ARAMGG

class PlanCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-only-plan-'))
        self.workspace = self.tmp/NAME
        self.workspace.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, completed, steps):
        put(self.workspace, {'intake.json': {'completed': completed}, RECORD: SYNTHETIC_RECORD})
        daily.plan_sources(self.workspace, {'steps': steps}, NAME, CLOCK)
        return read_json(self.workspace/RECORD)['aramgg']


class TestAramggReferenceKeptSources(PlanCase):
    STEPS = {'aramgg': {'status': 'ok'}, **{i: {'status': 'skipped'} for i in ITEMS}}

    def test_kept_labels_each_from_its_own_source(self):
        # aramkit do registro do ARAMKit (16.24), blitz do registro do Blitz (26.24).
        entry = self.plan({}, self.STEPS)
        self.assertEqual(entry['reference'], {'aramkit': '16.24', 'blitz': '26.24'})

    def test_reference_from_kept_sources(self):
        entry = self.plan({}, self.STEPS)
        self.assertEqual(entry.get('reference_from'), 'kept_sources')

    def test_todays_labels_only_when_reference_fresh(self):
        steps = {'aramgg': {'status': 'ok'}, **{i: {'status': 'ok'} for i in ITEMS}}
        entry = self.plan({'aramkit': {'patch': '16.25'}}, steps)
        self.assertEqual(entry['reference'], {'aramkit': '16.25'})
        self.assertNotIn('reference_from', entry)


# ---------------------------------------------------------------- intake_patch

class TestIntakePatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-intake-patch-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def manifest(self, release):
        put(self.tmp, {'research/aramkit-data/manifest.json': [
            {'url': f'https://data.aramkit.com/data/{release}/champion-details/{i}.json'} for i in (1, 2)]})

    def test_completed_aramkit_patch(self):
        put(self.tmp, {'intake.json': {'completed': {'aramkit': {'patch': '16.24'}}}})
        self.manifest('16.20-synthetic')
        self.assertEqual(daily.intake_patch(self.tmp), '16.24')

    def test_seeded_release_label_when_not_completed(self):
        put(self.tmp, {'intake.json': {'completed': {}}})
        self.manifest('16.24-synthetic-abc')
        self.assertEqual(daily.intake_patch(self.tmp), '16.24')

    def test_none_when_nothing(self):
        put(self.tmp, {'intake.json': {'completed': {}}})
        self.assertIsNone(daily.intake_patch(self.tmp))


# ---------------------------------------------------------------- check_only_seed

class TestCheckOnlySeed(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-only-seed-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def restored(self, generation):
        put(self.tmp, {'data/local/daily-data/restored-state.json': {'runtime_generation': generation}})

    @staticmethod
    def index_fetcher(*generations):
        index = {'schema_version': 1, 'kind': 'aram-cartinha-data-index',
                 'packs': [{'generation': g} for g in generations]}
        return FakeFetcher({INDEX_URL_SPEC: json.dumps(index).encode()})

    def test_without_restored_state_stops(self):
        with self.assertRaises(SystemExit):
            daily.check_only_seed(self.tmp, self.index_fetcher('a1'*12))

    def test_older_restored_state_stops(self):
        self.restored('a0'*12)
        with self.assertRaises(SystemExit):
            daily.check_only_seed(self.tmp, self.index_fetcher('a1'*12, 'a0'*12))

    def test_newest_restored_state_returns_generation(self):
        self.restored('a1'*12)
        self.assertEqual(daily.check_only_seed(self.tmp, self.index_fetcher('a1'*12, 'a0'*12)), 'a1'*12)

    def test_missing_index_stops(self):
        self.restored('a1'*12)
        with self.assertRaises(SystemExit):
            daily.check_only_seed(self.tmp, FakeFetcher())


if __name__ == '__main__':
    unittest.main()
