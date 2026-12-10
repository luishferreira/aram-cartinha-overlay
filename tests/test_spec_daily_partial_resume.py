"""Testes de especificação: rodada de fontes escolhidas (--only lista) e retomada na nuvem.

Expectativas derivadas do pedido do coordenador, de docs/data/aramgg-api.md (parágrafos
"Rodada de fontes escolhidas" e "Retomada na nuvem") e da docstring de tools/data/daily.py.
Áreas: tools/data/daily.py (only_sources, run_job, main), tools/data/ci_state.py (pack_partial,
unpack_partial, latest_unfinished, StateRepository.save_partial, save, restore_partial) e
.github/workflows/data-daily.yml.

Tudo offline: executor de passos falso, pastas temporárias, seed_last_good substituído, chave
sintética, API do GitHub falsa (FakeGitHubAPI de tests/test_spec_ci_state.py).
"""
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import unittest
from unittest import mock

from tools.data import ci_state, daily

from tests.test_spec_ci_state import (INCLUDED, FakeGitHubAPI, add_manifest_entry, fake_repository,
                                      manifest_hashes, write_files)
from tests.test_spec_daily_job import CliCase, arg_after, classify

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT/'.github/workflows/data-daily.yml'
NAME = 'daily-20261204-0300'
OLDER = 'daily-20261201-0300'
RESTORED_NAME = 'daily-20261203-0300'   # estado publicado restaurado (sintético)
CLOCK = lambda: datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)  # noqa: E731
SYNTHETIC_KEY = 'hx_live_0123456789abcdef0123456789abcdef'
LAST_GOOD = 'research/item-sources/last-good'
REFRESH = 'research/item-sources/patch-refresh'
RECORD = 'research/daily-sources.json'
ARAMGG_POINTER = 'research/aramgg-api/current.json'
PUBLIC = ['aramkit', 'opgg', 'blitz', 'arammayhem']
ITEMS = ['items:arammayhem', 'items:opgg', 'items:lemonnation']
SELECTABLE = [*PUBLIC, 'aramgg', *ITEMS]
AFTER = ['build', 'verify', 'derive', 'runtime', 'publish']
PATCH_AK, PATCH_BZ = '16.24', '26.24'   # mesmos rótulos do registro: sem troca de patch
ERRORS = (Exception, SystemExit)

# Registro sintético das fontes (rodada publicada anterior), cada fonte com a própria data.
SYNTHETIC_SOURCE_RECORD = {
    source: {'collected_at': f'2026-11-{20 + i:02d}T03:00:00+00:00', 'run': f'daily-202611{20 + i:02d}-0300',
             'reference': {'aramkit': PATCH_AK, 'blitz': PATCH_BZ}}
    for i, source in enumerate(SELECTABLE)}


def put(root, files):
    for relative, data in files.items():
        path = Path(root)/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def read_json(path):
    return json.loads(Path(path).read_text('utf8'))


def tree(root):
    """{caminho relativo: bytes} de tudo sob root (para provar 'nada escrito')."""
    root = Path(root)
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def last_good_files():
    files = {}
    for source, names in daily.ITEM_OUTPUTS.items():
        for name in names:
            if name.endswith('.json'):
                files[f'{LAST_GOOD}/{name}'] = {'synthetic-last-good': f'{source}:{name}'}
            else:
                files[f'{LAST_GOOD}/{name}/page-synthetic.html'] = f'<html>{source}</html>'.encode()
    return files


def fetch_sources(command):
    """Fontes públicas listadas depois de --sources (até o próximo --flag)."""
    command = [str(c) for c in command]
    if '--sources' not in command:
        return []
    found = []
    for token in command[command.index('--sources') + 1:]:
        if token.startswith('--'):
            break
        found.append(token)
    return found


class ChosenRunner:
    """Executor falso. behaviors[step]: int ou callable(command) -> int.

    fetch: marca cada fonte listada como 'completed', ou 'failed' se estiver em failed_public
    (o comando ainda retorna 0, como no fetch com --isolate-sources)."""

    def __init__(self, behaviors=None, failed_public=(), new_snapshot=True):
        self.behaviors = behaviors or {}
        self.failed_public = set(failed_public)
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
            self.fetch(Path(arg_after(command, '--workspace')), fetch_sources(command))
        if step == 'aramgg' and self.new_snapshot:
            put(Path(arg_after(command, '--output')), {'current.json': {'release': 'new', 'snapshot': 'new-snapshot'}})
        if step.startswith('items:'):
            source = step.split(':', 1)[1]
            workspace = Path(arg_after(command, '--input-root'))
            for name in daily.ITEM_OUTPUTS[source]:
                if name.endswith('.json'):
                    put(workspace, {f'{REFRESH}/{name}': {'synthetic-fresh': name}})
                else:
                    put(workspace, {f'{REFRESH}/{name}/page-synthetic.html': b'<html>fresh</html>'})
        if step == 'publish':
            report = Path(arg_after(command, '--report'))
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({'ok': True, 'published': False, 'generation': 'synthetic'}), 'utf8')
        return 0

    def fetch(self, workspace, sources):
        marker = workspace/'intake.json'
        intake = read_json(marker) if marker.exists() else {'completed': {}, 'failed': {}}
        intake.setdefault('failed', {})
        for source in sources:
            if source in self.failed_public:
                intake['failed'][source] = {'error': 'SyntheticError: synthetic', 'at': '2026-12-04T03:01:00+00:00'}
            else:
                intake['failed'].pop(source, None)
                intake['completed'][source] = {'patch': PATCH_AK} if source == 'aramkit' else {}
        intake['status'] = ('complete' if not intake['failed'] else 'partial' if intake['completed'] else 'failed')
        put(workspace, {'intake.json': intake})
        if not (workspace/RECORD).exists():
            put(workspace, {
                RECORD: SYNTHETIC_SOURCE_RECORD,
                'research/aramkit-data/manifest.json': [
                    {'url': f'https://data.aramkit.com/data/{PATCH_AK}-synthetic1/champion-details/1.json'}],
                ARAMGG_POINTER: {'release': 'old', 'snapshot': 'old-snapshot'}})


class ChosenCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-chosen-'))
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

    def run_job(self, runner, only):
        return daily.run_job(NAME, key=SYNTHETIC_KEY, runner=runner, clock=CLOCK,
                             intakes=self.intakes, records=self.records, keep=7, only=only)

    def saved(self):
        return read_json(self.records/NAME/'daily.json')

    def stale(self):
        return read_json(self.workspace/'intake.json').get('stale_sources') or {}


# ================================================================ A. only_sources

class TestOnlySourcesParsing(unittest.TestCase):
    """Pedido A: lista ou texto com vírgulas; vazio/None = rodada completa; desconhecido = ValueError."""

    def test_empty_means_full_run(self):
        for value in (None, '', []):
            with self.subTest(value=value):
                self.assertIsNone(daily.only_sources(value))

    def test_every_selectable_name_accepted_with_reference(self):
        # Cada nome junto com aramkit (itens exigem aramkit/blitz na mesma lista).
        for name in SELECTABLE:
            with self.subTest(name=name):
                result = daily.only_sources(['aramkit', name])
                self.assertIn(name, result)

    def test_text_and_list_are_equivalent(self):
        self.assertEqual(daily.only_sources('opgg,items:opgg,blitz'),
                         daily.only_sources(['opgg', 'items:opgg', 'blitz']))

    def test_order_of_input_does_not_matter(self):
        # Invariante: a ordem informada não muda o conjunto escolhido.
        self.assertEqual(daily.only_sources('blitz,opgg,aramgg'), daily.only_sources('aramgg,opgg,blitz'))

    def test_normalizing_twice_gives_same_result(self):
        # Invariante: main normaliza e run_job/step_command/registro normalizam de novo.
        for value in ('aramkit', 'opgg,blitz', 'aramgg', 'aramkit,items:opgg', ','.join(SELECTABLE)):
            with self.subTest(value=value):
                once = daily.only_sources(value)
                self.assertEqual(daily.only_sources(once), once)

    def test_unknown_name_is_value_error(self):
        for value in ('opgg,synthetic-source', ['ugg'], 'items:ugg,aramkit'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    daily.only_sources(value)

    def test_conditionals_alone_not_accepted(self):
        with self.assertRaises(ValueError):
            daily.only_sources('conditionals')


class TestOnlyItemsNeedReference(unittest.TestCase):
    """Pedido A: items:* sem aramkit nem blitz é recusado (troca de patch não detectável)."""

    def test_items_alone_refused(self):
        for value in ('items:opgg', 'items:arammayhem,items:lemonnation', ['items:opgg', 'opgg', 'aramgg']):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    daily.only_sources(value)

    def test_items_with_aramkit_accepted(self):
        self.assertIn('items:opgg', daily.only_sources('items:opgg,aramkit'))

    def test_items_with_blitz_accepted(self):
        self.assertIn('items:lemonnation', daily.only_sources('items:lemonnation,blitz'))


# ================================================================ A. run_job com lista

ONLY = ['opgg', 'blitz', 'items:opgg']
NOT_CHOSEN = ['aramkit', 'arammayhem', 'aramgg', 'items:arammayhem', 'items:lemonnation']


class TestOnlyListCollectsOnlyChosen(ChosenCase):
    def test_fetch_lists_only_chosen_public_sources(self):
        runner = ChosenRunner()
        self.run_job(runner, ONLY)
        self.assertEqual(set(fetch_sources(runner.commands['fetch'])), {'opgg', 'blitz'})

    def test_unchosen_collectors_skipped_without_running(self):
        runner = ChosenRunner()
        state = self.run_job(runner, ONLY)
        # aramkit fora -> condicionais também ficam de fora.
        for step in ['aramgg', 'conditionals', 'items:arammayhem', 'items:lemonnation']:
            with self.subTest(step=step):
                self.assertNotIn(step, runner.calls)
                self.assertEqual(state['steps'][step]['status'], 'skipped')

    def test_chosen_item_collector_runs(self):
        runner = ChosenRunner()
        self.run_job(runner, ONLY)
        self.assertIn('items:opgg', runner.calls)

    def test_aramkit_brings_conditionals(self):
        runner = ChosenRunner()
        self.run_job(runner, ['aramkit'])
        self.assertIn('conditionals', runner.calls)

    def test_unchosen_items_copy_last_good_to_refresh(self):
        self.run_job(ChosenRunner(), ONLY)
        for source in ('arammayhem', 'lemonnation'):
            for relative, data in last_good_files().items():
                name = relative[len(LAST_GOOD) + 1:]
                if not any(name == n or name.startswith(n + '/') for n in daily.ITEM_OUTPUTS[source]):
                    continue
                with self.subTest(file=relative):
                    target = self.workspace/REFRESH/name
                    expected = data if isinstance(data, bytes) else json.dumps(data).encode()
                    self.assertTrue(target.exists())
                    self.assertEqual(target.read_bytes(), expected)

    def test_completes_and_runs_build_chain(self):
        runner = ChosenRunner()
        state = self.run_job(runner, ONLY)
        self.assertEqual([c for c in runner.calls if c in AFTER], AFTER)
        self.assertEqual(state['status'], 'complete')

    def test_unchosen_declared_stale_with_record_dates(self):
        self.run_job(ChosenRunner(), ONLY)
        stale = self.stale()
        for source in NOT_CHOSEN:
            with self.subTest(source=source):
                self.assertIn(source, stale)
                self.assertEqual(stale[source].get('last_collected'),
                                 SYNTHETIC_SOURCE_RECORD[source]['collected_at'])

    def test_chosen_not_declared_stale(self):
        self.run_job(ChosenRunner(), ONLY)
        stale = self.stale()
        for source in ONLY:
            with self.subTest(source=source):
                self.assertNotIn(source, stale)


class TestOnlyListChosenFailure(ChosenCase):
    """Pedido A: fonte escolhida que falha fica 'failed' (sem fallback); fora de --only, 'degraded'."""

    def test_chosen_item_reference_failure_is_failed(self):
        runner = ChosenRunner({'items:opgg': 1})
        state = self.run_job(runner, ONLY)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'items:opgg')
        self.assertEqual(state['steps']['items:opgg']['status'], 'failed')
        self.assertNotIn('build', runner.calls)

    def test_chosen_item_failure_does_not_fall_back_to_last_good(self):
        self.run_job(ChosenRunner({'items:opgg': 1}), ONLY)
        # Sem fallback: o last-good de OP.GG não vira a referência "renovada" da rodada.
        refreshed = self.workspace/REFRESH/'normalized/opgg.json'
        if refreshed.exists():
            self.assertNotEqual(read_json(refreshed), {'synthetic-last-good': 'opgg:normalized/opgg.json'})

    def test_chosen_aramgg_failure_in_list_is_failed(self):
        runner = ChosenRunner({'aramgg': 1})
        state = self.run_job(runner, ['aramgg', 'opgg', 'aramkit'])
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'aramgg')
        self.assertNotIn('build', runner.calls)

    def test_resume_retries_failed_chosen_item(self):
        self.run_job(ChosenRunner({'items:opgg': 1}), ONLY)
        second = ChosenRunner()
        state = self.run_job(second, ONLY)
        self.assertIn('items:opgg', second.calls)
        self.assertEqual(state['status'], 'complete')


class TestFullRunItemFailureStillDegraded(ChosenCase):
    def test_unchosen_item_failure_in_full_run_is_degraded(self):
        runner = ChosenRunner({'items:opgg': 1})
        state = self.run_job(runner, None)
        self.assertEqual(state['steps']['items:opgg']['status'], 'degraded')
        self.assertIn('build', runner.calls)


class TestChosenPublicFailsInsideFetch(ChosenCase):
    """Pedido A: fetch retorna 0 mas a fonte escolhida está em 'failed' na intake."""

    def test_fetch_step_failed(self):
        state = self.run_job(ChosenRunner(failed_public={'opgg'}), ONLY)
        self.assertEqual(state['steps']['fetch']['status'], 'failed')

    def test_failed_step_is_fetch(self):
        state = self.run_job(ChosenRunner(failed_public={'opgg'}), ONLY)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'fetch')

    def test_nothing_built(self):
        runner = ChosenRunner(failed_public={'opgg'})
        self.run_job(runner, ONLY)
        for step in AFTER:
            with self.subTest(step=step):
                self.assertNotIn(step, runner.calls)

    def test_resume_runs_fetch_again(self):
        self.run_job(ChosenRunner(failed_public={'opgg'}), ONLY)
        second = ChosenRunner()
        self.run_job(second, ONLY)
        self.assertIn('fetch', second.calls)

    def test_full_run_public_failure_goes_on(self):
        # Contraste (docstring): fora de --only a fonte fica com o último dado bom e a rodada segue.
        runner = ChosenRunner(failed_public={'opgg'})
        state = self.run_job(runner, None)
        self.assertNotEqual(state['steps']['fetch']['status'], 'failed')
        self.assertIn('build', runner.calls)


class TestOnlyListRecordedAndKept(ChosenCase):
    def test_list_recorded(self):
        self.run_job(ChosenRunner(), ONLY)
        recorded = self.saved().get('only')
        self.assertIsInstance(recorded, list)
        self.assertEqual(set(recorded), set(ONLY))

    def test_resume_without_only_keeps_list(self):
        self.run_job(ChosenRunner({'items:opgg': 1}), ONLY)
        second = ChosenRunner()
        state = self.run_job(second, None)
        for step in ['aramgg', 'conditionals', 'items:arammayhem', 'items:lemonnation']:
            with self.subTest(step=step):
                self.assertNotIn(step, second.calls)
        self.assertIn('items:opgg', second.calls)
        self.assertEqual(state['status'], 'complete')
        self.assertEqual(set(self.saved().get('only') or []), set(ONLY))


class TestLegacyOnlyString(ChosenCase):
    """Pedido A: registro antigo com only='aramgg' (texto) funciona como ['aramgg']."""

    def legacy_failed_run(self):
        self.run_job(ChosenRunner({'aramgg': 1}), ['aramgg'])
        record = self.records/NAME/'daily.json'
        state = read_json(record)
        state['only'] = 'aramgg'
        record.write_text(json.dumps(state), 'utf8')

    def test_legacy_resume_stays_aramgg_only(self):
        self.legacy_failed_run()
        second = ChosenRunner()
        state = self.run_job(second, None)
        self.assertIn('aramgg', second.calls)
        for step in ['conditionals', *ITEMS]:
            with self.subTest(step=step):
                self.assertNotIn(step, second.calls)
        self.assertEqual(state['status'], 'complete')

    def test_legacy_unchanged_shortcut(self):
        self.legacy_failed_run()
        second = ChosenRunner(new_snapshot=False)
        state = self.run_job(second, None)
        self.assertEqual(state['status'], 'unchanged')
        for step in AFTER:
            with self.subTest(step=step):
                self.assertNotIn(step, second.calls)


# ================================================================ A. main (chave e estado restaurado)

class TestMainOnlyKeyAndSeed(CliCase):
    def test_only_without_aramgg_needs_no_key(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, out, err = self.call_main(['--only', 'opgg,blitz'])
        self.assertEqual(code, 0, out + err)
        self.assertTrue(job.called)
        self.assertIsNone(self.called_key(job))

    def test_only_with_aramgg_still_needs_key(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, _, _ = self.call_main(['--only', 'aramgg,opgg'])
        self.assertNotEqual(code, 0)
        self.assertFalse(job.called)

    def test_only_forwarded_to_job(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            self.call_main(['--only', 'opgg,blitz'])
        only = job.call_args.kwargs.get('only')
        self.assertEqual(set(only or []), {'opgg', 'blitz'})

    def test_invalid_only_stops_before_job(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, _, _ = self.call_main(['--only', 'items:opgg'])
        self.assertNotEqual(code, 0)
        self.assertFalse(job.called)

    def test_only_publish_checks_restored_state(self):
        job, seed = self.fake_job(), mock.MagicMock(return_value='a1'*12)
        with mock.patch.object(daily, 'run_job', job), mock.patch.object(daily, 'check_only_seed', seed):
            code, _, _ = self.call_main(['--only', 'opgg,blitz', '--publish'])
        self.assertEqual(code, 0)
        self.assertTrue(seed.called)

    def test_only_publish_stops_when_restored_state_refused(self):
        job = self.fake_job()
        seed = mock.MagicMock(side_effect=SystemExit('synthetic: restored state is not the newest'))
        with mock.patch.object(daily, 'run_job', job), mock.patch.object(daily, 'check_only_seed', seed):
            code, _, _ = self.call_main(['--only', 'opgg,blitz', '--publish'])
        self.assertNotEqual(code, 0)
        self.assertFalse(job.called)

    def write_record(self, name, state):
        (self.records/name).mkdir(parents=True, exist_ok=True)
        (self.records/name/'daily.json').write_text(json.dumps(state), 'utf8')

    def test_resume_without_only_uses_recorded_list(self):
        self.write_record(NAME, {'status': 'failed', 'only': ['opgg', 'blitz'],
                                 'steps': {'aramgg': {'status': 'skipped'}}})
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, out, err = self.call_main(['--resume'])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(set(job.call_args.kwargs.get('only') or []), {'opgg', 'blitz'})
        self.assertIsNone(self.called_key(job))

    def test_resume_legacy_string_is_aramgg_list(self):
        self.write_record(NAME, {'status': 'failed', 'only': 'aramgg',
                                 'steps': {'aramgg': {'status': 'failed'}}})
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, _, _ = self.call_main(['--resume', '--aramgg-key-stdin'], SYNTHETIC_KEY)
        self.assertEqual(code, 0)
        self.assertEqual(list(job.call_args.kwargs.get('only') or []), ['aramgg'])


# ================================================================ B. ci_state: rodada parcial

RECORD_DIR = f'data/local/daily-data/runs/{NAME}'
INTAKE_DIR = f'data/intake/{NAME}'
SYNTHETIC_STEPS = {'fetch': {'status': 'ok'}, 'aramgg': {'status': 'ok'}, 'conditionals': {'status': 'ok'},
                   'items:opgg': {'status': 'ok'}, 'sources': {'status': 'ok'},
                   'build': {'status': 'ok'}, 'verify': {'status': 'ok'}, 'derive': {'status': 'ok'},
                   'runtime': {'status': 'ok'}, 'publish': {'status': 'failed'}}
INTAKE_KEPT = {
    f'{INTAKE_DIR}/intake.json': b'{"completed": {"opgg": {}}, "status": "complete"}',
    f'{INTAKE_DIR}/research/aramgg-api/raw/page-1.bin': bytes(range(256)),
    f'{INTAKE_DIR}/research/public-snapshots/opgg-synthetic.json': b'{"s": 1}\r\n',
    f'{INTAKE_DIR}/{REFRESH}/normalized/opgg.json': b'{"synthetic": "refresh"}',
    f'{RECORD_DIR}/fetch.log': b'synthetic log',
}
INTAKE_GENERATED = {
    f'{INTAKE_DIR}/data/pipeline/current.json': b'{"run": "synthetic"}',
    f'{INTAKE_DIR}/data/pipeline/runs/abc/mayhem.sqlite3': b'SQLite format 3\x00synthetic',
    f'{INTAKE_DIR}/data/runtime/manifest.json': b'{"runtime": "synthetic"}',
    f'{INTAKE_DIR}/data/item-sets/sets.json': b'{}',
    f'{INTAKE_DIR}/data/build-classification/x.json': b'{}',
    f'{INTAKE_DIR}/data/recommendation/x.json': b'{}',
}
OTHER_RUN = {
    f'data/intake/{OLDER}/intake.json': b'{"older": true}',
    f'data/local/daily-data/runs/{OLDER}/daily.json': b'{"status": "failed", "steps": {}}',
}
RESTORED_STATE = 'data/local/daily-data/restored-state.json'


def daily_record(status='failed', failed_step='publish', only=('opgg', 'blitz')):
    return {'status': status, 'failed_step': failed_step, 'only': list(only) if only else None,
            'steps': SYNTHETIC_STEPS}


class PartialCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-partial-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_source(self, status='failed', restored=RESTORED_NAME, record=None):
        root = self.tmp/'source'
        write_files(root, INTAKE_KEPT)
        write_files(root, INTAKE_GENERATED)
        write_files(root, OTHER_RUN)
        write_files(root, {f'{INTAKE_DIR}/data/config/rules.json': b'{"intake": "config"}'})
        put(root, {f'{RECORD_DIR}/daily.json': record or daily_record(status),
                   RESTORED_STATE: {'name': restored, 'runtime_generation': 'synthetic-gen'}})
        return root

    def packed(self, **kw):
        root = self.make_source(**kw)
        archive = self.tmp/'out'/'partial.tar.gz'
        archive.parent.mkdir(parents=True, exist_ok=True)
        manifest = ci_state.pack_partial(root, NAME, archive)
        return root, archive, manifest

    def make_target(self, restored=RESTORED_NAME):
        target = self.tmp/'target'
        write_files(target, {'data/config/rules.json': b'{"checkout": "config"}',
                             'data/config/sources.json': b'{"checkout": "sources"}'})
        put(target, {RESTORED_STATE: {'name': restored, 'runtime_generation': 'synthetic-gen'}})
        return target


class TestPackPartialAcceptance(PartialCase):
    def test_failed_and_running_accepted(self):
        for status in ('failed', 'running'):
            with self.subTest(status=status):
                shutil.rmtree(self.tmp/'source', ignore_errors=True)
                _, archive, _ = self.packed(status=status)
                self.assertTrue(archive.exists())

    def test_final_statuses_refused(self):
        for status in ('complete', 'checks_failed'):
            with self.subTest(status=status):
                root = self.make_source(status=status)
                with self.assertRaises(ERRORS):
                    ci_state.pack_partial(root, NAME, self.tmp/'out-refused.tar.gz')
                shutil.rmtree(root, ignore_errors=True)

    def test_non_daily_name_refused(self):
        root = self.make_source()
        for name in ('bootstrap-20261204-0300', 'daily-2026120-0300', 'manual'):
            with self.subTest(name=name):
                with self.assertRaises(ERRORS):
                    ci_state.pack_partial(root, name, self.tmp/'out-refused.tar.gz')


class TestPackPartialContent(PartialCase):
    def test_keeps_intake_and_record(self):
        root, _, manifest = self.packed()
        files = manifest_hashes(manifest)
        for relative in [*INTAKE_KEPT, f'{RECORD_DIR}/daily.json']:
            with self.subTest(file=relative):
                self.assertIn(relative, files)

    def test_excludes_generated_outputs(self):
        _, _, manifest = self.packed()
        files = manifest_hashes(manifest)
        for relative in INTAKE_GENERATED:
            with self.subTest(file=relative):
                self.assertNotIn(relative, files)

    def test_excludes_other_runs(self):
        _, _, manifest = self.packed()
        files = manifest_hashes(manifest)
        for relative in OTHER_RUN:
            self.assertNotIn(relative, files)

    def test_hash_of_each_file(self):
        root, _, manifest = self.packed()
        for relative, digest in manifest_hashes(manifest).items():
            with self.subTest(file=relative):
                self.assertEqual(digest, hashlib.sha256((root/relative).read_bytes()).hexdigest())

    def test_manifest_based_on_restored_state(self):
        _, _, manifest = self.packed()
        self.assertEqual(manifest.get('based_on'), RESTORED_NAME)

    def test_manifest_failed_step_and_only(self):
        _, _, manifest = self.packed()
        self.assertEqual(manifest.get('failed_step'), 'publish')
        self.assertEqual(manifest.get('only'), ['opgg', 'blitz'])

    def test_manifest_name(self):
        _, _, manifest = self.packed()
        self.assertEqual(manifest.get('name'), NAME)


def find_manifest(archive):
    """(nome do membro manifesto, manifesto, [(nome, bytes)] dos demais) de um arquivo parcial."""
    with tarfile.open(archive, 'r:gz') as tar:
        members = [(m.name, tar.extractfile(m).read()) for m in tar.getmembers() if m.isfile()]
    for name, data in members:
        try:
            value = json.loads(data)
        except ValueError:
            continue
        if isinstance(value, dict) and 'files' in value and 'based_on' in value:
            return name, value, [(n, d) for n, d in members if n != name]
    raise AssertionError('manifesto do parcial não encontrado no arquivo')


class TestUnpackPartialRoundTrip(PartialCase):
    def setUp(self):
        super().setUp()
        _, self.archive, _ = self.packed()
        self.target = self.make_target()
        ci_state.unpack_partial(self.archive, self.target)

    def test_files_restored_with_same_bytes(self):
        for relative, data in INTAKE_KEPT.items():
            with self.subTest(file=relative):
                self.assertEqual((self.target/relative).read_bytes(), data)

    def test_rebuilt_steps_removed_from_record(self):
        steps = read_json(self.target/RECORD_DIR/'daily.json')['steps']
        for step in AFTER:
            with self.subTest(step=step):
                self.assertNotIn(step, steps)

    def test_collector_steps_kept_in_record(self):
        steps = read_json(self.target/RECORD_DIR/'daily.json')['steps']
        for step in ('fetch', 'aramgg', 'conditionals', 'items:opgg'):
            with self.subTest(step=step):
                self.assertEqual(steps.get(step), {'status': 'ok'})

    def test_record_status_failed(self):
        self.assertEqual(read_json(self.target/RECORD_DIR/'daily.json')['status'], 'failed')

    def test_intake_config_replaced_by_checkout(self):
        self.assertEqual((self.target/INTAKE_DIR/'data/config/rules.json').read_bytes(),
                         b'{"checkout": "config"}')
        self.assertEqual((self.target/INTAKE_DIR/'data/config/sources.json').read_bytes(),
                         b'{"checkout": "sources"}')


class TestUnpackPartialRunningRecord(PartialCase):
    def test_running_record_becomes_failed(self):
        _, archive, _ = self.packed(status='running')
        target = self.make_target()
        ci_state.unpack_partial(archive, target)
        self.assertEqual(read_json(target/RECORD_DIR/'daily.json')['status'], 'failed')


class TestUnpackPartialRefuses(PartialCase):
    """Pedido B: recusa sem escrever nada parcialmente."""

    def setUp(self):
        super().setUp()
        _, archive, _ = self.packed()
        self.manifest_name, self.manifest, files = find_manifest(archive)
        # Um arquivo válido primeiro, para flagrar gravação parcial antes do membro ruim.
        self.files = sorted(files, key=lambda item: not item[0].endswith('intake.json'))
        self.target = self.make_target()
        self.before = tree(self.target)

    def build(self, manifest=None, files=None, extra_members=()):
        path = self.tmp/'crafted'/'partial.tar.gz'
        path.parent.mkdir(parents=True, exist_ok=True)
        manifest = self.manifest if manifest is None else manifest
        files = self.files if files is None else files
        with tarfile.open(path, 'w:gz') as tar:
            def add(name, data):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            if manifest is not False:
                add(self.manifest_name, json.dumps(manifest).encode())
            for name, data in files:
                add(name, data)
            for info in extra_members:
                tar.addfile(info)
        return path

    def assert_refused(self, archive, exceptions=ERRORS):
        with self.assertRaises(exceptions):
            ci_state.unpack_partial(archive, self.target)
        self.assertEqual(tree(self.target), self.before)

    def test_crafted_baseline_is_accepted(self):
        # Controle: o arquivo remontado sem alteração é aceito.
        ci_state.unpack_partial(self.build(), self.target)
        self.assertEqual((self.target/INTAKE_DIR/'intake.json').read_bytes(),
                         INTAKE_KEPT[f'{INTAKE_DIR}/intake.json'])

    def test_other_restored_state_is_system_exit(self):
        put(self.target, {RESTORED_STATE: {'name': 'daily-20261205-0300', 'runtime_generation': 'newer'}})
        self.before = tree(self.target)
        self.assert_refused(self.build(), SystemExit)

    def test_missing_manifest(self):
        self.assert_refused(self.build(manifest=False))

    def bad_path(self, path):
        manifest = json.loads(json.dumps(self.manifest))
        data = b'{"synthetic": "evil"}'
        add_manifest_entry(manifest, path, hashlib.sha256(data).hexdigest())
        self.assert_refused(self.build(manifest=manifest, files=[*self.files, (path, data)]))

    def test_path_outside_run_folders(self):
        self.bad_path('research/synthetic-evil.json')

    def test_path_in_other_run_intake(self):
        self.bad_path(f'data/intake/{OLDER}/intake.json')

    def test_path_in_other_run_record(self):
        self.bad_path(f'data/local/daily-data/runs/{OLDER}/daily.json')

    def test_restored_state_marker_path(self):
        self.bad_path(RESTORED_STATE)

    def test_dotdot_path(self):
        self.bad_path(f'{INTAKE_DIR}/../../../synthetic-evil.json')

    def test_dotdot_inside_folder(self):
        self.bad_path(f'{INTAKE_DIR}/research/../../{OLDER}/x.json')

    def test_absolute_path(self):
        self.bad_path('/tmp/synthetic-evil.json')

    def test_drive_path(self):
        self.bad_path('C:/synthetic-evil.json')

    def test_duplicated_member(self):
        self.assert_refused(self.build(files=[*self.files, self.files[0]]))

    def test_directory_member(self):
        info = tarfile.TarInfo(f'{INTAKE_DIR}/synthetic-dir')
        info.type = tarfile.DIRTYPE
        manifest = json.loads(json.dumps(self.manifest))
        add_manifest_entry(manifest, f'{INTAKE_DIR}/synthetic-dir', hashlib.sha256(b'').hexdigest())
        self.assert_refused(self.build(manifest=manifest, extra_members=[info]))

    def test_symlink_member(self):
        info = tarfile.TarInfo(f'{INTAKE_DIR}/synthetic-link')
        info.type = tarfile.SYMTYPE
        info.linkname = '../../../synthetic-target'
        manifest = json.loads(json.dumps(self.manifest))
        add_manifest_entry(manifest, f'{INTAKE_DIR}/synthetic-link', hashlib.sha256(b'').hexdigest())
        self.assert_refused(self.build(manifest=manifest, extra_members=[info]))

    def test_hash_mismatch(self):
        name, data = self.files[-1]
        files = [*self.files[:-1], (name, data + b'tampered')]
        self.assert_refused(self.build(files=files))


class TestLatestUnfinished(PartialCase):
    def records(self, runs):
        root = self.tmp/'root'
        for name, status in runs.items():
            put(root, {f'data/local/daily-data/runs/{name}/daily.json': {'status': status, 'steps': {}}})
        root.mkdir(exist_ok=True)
        return root

    def test_newest_failed(self):
        root = self.records({OLDER: 'complete', NAME: 'failed'})
        self.assertEqual(ci_state.latest_unfinished(root), NAME)

    def test_newest_running(self):
        root = self.records({OLDER: 'failed', NAME: 'running'})
        self.assertEqual(ci_state.latest_unfinished(root), NAME)

    def test_newest_final_hides_older_failure(self):
        for status in ('complete', 'checks_failed'):
            with self.subTest(status=status):
                shutil.rmtree(self.tmp/'root', ignore_errors=True)
                root = self.records({OLDER: 'failed', NAME: status})
                self.assertIsNone(ci_state.latest_unfinished(root))

    def test_no_records(self):
        root = self.tmp/'empty'
        root.mkdir()
        self.assertIsNone(ci_state.latest_unfinished(root))

    def test_non_daily_folder_ignored(self):
        root = self.records({OLDER: 'complete', 'zz-synthetic-not-daily': 'failed'})
        self.assertIsNone(ci_state.latest_unfinished(root))


# ================================================================ B. repositório de estado

class TestRepositoryPartials(PartialCase):
    def partial_tags(self, api):
        return sorted(r['tag_name'] for r in api.releases if r['tag_name'].startswith('partial-'))

    def test_save_partial_keeps_only_one(self):
        _, archive, manifest = self.packed()
        api = FakeGitHubAPI()
        api.add_release(f'partial-{OLDER}', assets=('partial.tar.gz',))
        api.add_release('partial-daily-20261202-0300', assets=('partial.tar.gz',))
        fake_repository(api).save_partial(archive, manifest)
        self.assertEqual(self.partial_tags(api), [f'partial-{NAME}'])

    def test_save_partial_replaces_same_name(self):
        _, archive, manifest = self.packed()
        api = FakeGitHubAPI()
        old = api.add_release(f'partial-{NAME}', assets=('partial.tar.gz',))
        fake_repository(api).save_partial(archive, manifest)
        partials = [r for r in api.releases if r['tag_name'] == f'partial-{NAME}']
        self.assertEqual(len(partials), 1)
        self.assertNotEqual(partials[0]['id'], old['id'])

    def test_save_partial_uploads_archive(self):
        _, archive, manifest = self.packed()
        api = FakeGitHubAPI()
        fake_repository(api).save_partial(archive, manifest)
        release = next(r for r in api.releases if r['tag_name'] == f'partial-{NAME}')
        self.assertEqual([a['name'] for a in release['assets']], ['partial.tar.gz'])
        self.assertEqual(api.blobs[release['assets'][0]['id']], archive.read_bytes())

    def test_save_partial_keeps_published_states(self):
        _, archive, manifest = self.packed()
        api = FakeGitHubAPI()
        api.add_release(f'state-{RESTORED_NAME}')
        fake_repository(api).save_partial(archive, manifest)
        self.assertIn(f'state-{RESTORED_NAME}', [r['tag_name'] for r in api.releases])

    def test_saving_published_state_deletes_partials(self):
        source = self.tmp/'published'
        write_files(source, INCLUDED)
        api = FakeGitHubAPI()
        api.add_release(f'partial-{OLDER}', assets=('partial.tar.gz',))
        ci_state.save(source, NAME, {'patch': '26.24'}, repository=fake_repository(api))
        self.assertEqual(self.partial_tags(api), [])
        self.assertIn(f'state-{NAME}', [r['tag_name'] for r in api.releases])

    def test_restore_partial_without_partial_stops(self):
        api = FakeGitHubAPI()
        api.add_release(f'state-{RESTORED_NAME}')
        target = self.make_target()
        with self.assertRaises(SystemExit):
            ci_state.restore_partial(target, repository=fake_repository(api))


# ================================================================ C. workflow

def workflow_text():
    return WORKFLOW.read_text('utf8')


def steps_blocks(text):
    """Blocos de texto de cada passo de jobs.daily.steps (itens '      - ')."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == 'steps:')
    blocks, current = [], None
    for line in lines[start + 1:]:
        if line.startswith('      - '):
            if current is not None:
                blocks.append('\n'.join(current))
            current = [line]
        elif current is not None and (line.startswith('        ') or not line.strip()):
            current.append(line)
        elif line.strip():
            break
    if current is not None:
        blocks.append('\n'.join(current))
    return blocks


def step_run(block):
    """Script do passo: valor de run: (linha única ou bloco |)."""
    lines = block.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip().lstrip('- ').strip()
        if stripped.startswith('run:'):
            value = stripped[len('run:'):].strip()
            if value in ('|', '>', '|-', '>-'):
                indent = len(line) - len(line.lstrip()) + 2
                return '\n'.join(l for l in lines[i + 1:] if l.startswith(' '*indent) or not l.strip())
            return value
    return None


def step_field(block, field):
    for line in block.splitlines():
        stripped = line.strip().lstrip('- ').strip()
        if stripped.startswith(field + ':'):
            return stripped[len(field) + 1:].strip()
    return None


def step_env(block):
    env, inside = {}, False
    for line in block.splitlines():
        if line.strip() == 'env:':
            inside = True
            continue
        if inside:
            if line.startswith('          ') and ':' in line:
                key, value = line.strip().split(':', 1)
                env[key.strip()] = value.strip()
            else:
                inside = False
    return env


def input_block(text, name):
    match = re.search(rf'^      {name}:\n((?:        .*\n|\s*\n)+)', text, re.M)
    return match.group(1) if match else ''


class WorkflowCase(unittest.TestCase):
    def setUp(self):
        self.text = workflow_text()
        self.blocks = steps_blocks(self.text)

    def index_of(self, predicate):
        found = [i for i, b in enumerate(self.blocks) if predicate(b)]
        self.assertTrue(found, 'passo não encontrado no workflow')
        return found[0]

    def daily_index(self):
        return self.index_of(lambda b: 'tools.data.daily' in (step_run(b) or ''))


class TestWorkflowOnlyInput(WorkflowCase):
    def test_only_input_is_string(self):
        self.assertRegex(input_block(self.text, 'only'), r'type:\s*string')

    def test_only_reaches_script_via_env(self):
        env = step_env(self.blocks[self.daily_index()])
        names = [k for k, v in env.items() if 'inputs.only' in v]
        self.assertEqual(len(names), 1, env)
        script = step_run(self.blocks[self.daily_index()])
        self.assertRegex(script, r'--only\s+"\$\{?' + names[0] + r'\}?"')

    def test_no_expression_inside_daily_script(self):
        script = step_run(self.blocks[self.daily_index()])
        self.assertNotIn('${{', script)

    def test_no_input_expression_in_any_script(self):
        for block in self.blocks:
            script = step_run(block) or ''
            with self.subTest(step=step_field(block, 'name')):
                self.assertNotRegex(script, r'\$\{\{[^}]*inputs\.')


class TestWorkflowResumeInput(WorkflowCase):
    def test_resume_input_is_boolean(self):
        self.assertRegex(input_block(self.text, 'resume'), r'type:\s*boolean')

    def restore_partial_index(self):
        return self.index_of(lambda b: 'ci_state restore-partial' in (step_run(b) or ''))

    def test_restore_partial_after_restore(self):
        restore = self.index_of(lambda b: re.search(r'ci_state restore(\s|$)', step_run(b) or '') is not None)
        self.assertLess(restore, self.restore_partial_index())

    def test_restore_partial_before_daily(self):
        self.assertLess(self.restore_partial_index(), self.daily_index())

    def test_restore_partial_gated_by_resume(self):
        condition = step_field(self.blocks[self.restore_partial_index()], 'if') or ''
        self.assertIn('inputs.resume', condition)

    def test_resume_passed_to_daily(self):
        block = self.blocks[self.daily_index()]
        env = step_env(block)
        names = [k for k, v in env.items() if 'inputs.resume' in v]
        self.assertEqual(len(names), 1, env)
        script = step_run(block)
        self.assertIn('--resume', script)
        self.assertRegex(script, r'"\$\{?' + names[0] + r'\}?"')


class TestWorkflowSavePartial(WorkflowCase):
    def save_partial_index(self):
        return self.index_of(lambda b: 'ci_state save-partial' in (step_run(b) or ''))

    def test_runs_save_partial_latest(self):
        self.assertRegex(step_run(self.blocks[self.save_partial_index()]), r'ci_state save-partial\s+--latest')

    def test_only_on_failure(self):
        self.assertIn('failure()', step_field(self.blocks[self.save_partial_index()], 'if') or '')

    def test_after_daily_step(self):
        self.assertLess(self.daily_index(), self.save_partial_index())


class TestWorkflowTimeouts(WorkflowCase):
    def test_collect_step_timeout_below_job(self):
        job = re.search(r'^    timeout-minutes:\s*(\d+)', self.text, re.M)
        self.assertIsNotNone(job, 'job sem timeout-minutes')
        step = step_field(self.blocks[self.daily_index()], 'timeout-minutes')
        self.assertIsNotNone(step, 'passo de coleta sem timeout-minutes')
        self.assertLess(int(step), int(job.group(1)))


if __name__ == '__main__':
    unittest.main()
