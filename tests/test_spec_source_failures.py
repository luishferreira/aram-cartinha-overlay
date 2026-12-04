"""Testes de especificação: retry e falha por fonte do job diário de dados.

Expectativas derivadas do pedido (sistema de retry/falha por fonte, decisão do usuário de
04/12) e de docs/data/patch-workflow.md. Tudo offline: fixtures sintéticas, pastas
temporárias, coletores substituídos por mocks, nenhuma rede, nenhum dado local do projeto.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import socket
import tempfile
import unittest
from unittest import mock
import urllib.error

from tools.data import ci_state, daily
from tools.data.mayhem_data import fetch, retry

from tests.test_spec_ci_state import INCLUDED as CI_INCLUDED, write_files
from tests.test_spec_daily_job import arg_after, classify
from tests.test_spec_publish_data import (CAND_CREATED, DEFAULT_DATES, DEFAULT_ROWS, G_CAND, G_PREV,
                                          PREV_CREATED, Sandbox, synthetic_pack_files)

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

NAME = 'daily-20261204-0300'
CLOCK = lambda: datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)  # noqa: E731
LAST_GOOD = 'research/item-sources/last-good'
REFRESH = 'research/item-sources/patch-refresh'
RECORD = 'research/daily-sources.json'
SYNTHETIC_RELEASE = 'synthetic-release-7'


def http_error(code):
    return urllib.error.HTTPError('https://synthetic.invalid/x', code, f'synthetic {code}', {}, None)


class RequestsStyleError(Exception):
    """Erro sintético no formato de requests.HTTPError: status em .response.status_code."""

    def __init__(self, code):
        super().__init__(f'synthetic {code}')
        self.response = type('SyntheticResponse', (), {'status_code': code})()


def tree(folder):
    folder = Path(folder)
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob('*') if p.is_file()}


def put(root, files):
    for relative, data in files.items():
        path = Path(root)/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def read_json(path):
    return json.loads(Path(path).read_text('utf8'))


# ================================================================ 1. retry.py

class RetryCase(unittest.TestCase):
    def run_retrying(self, outcomes, **kw):
        """outcomes: lista de exceções (lançadas) ou valores (retornados), uma por tentativa."""
        calls, sleeps = [], []
        outcomes = list(outcomes)

        def action():
            calls.append(1)
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        kw.setdefault('log', lambda *a, **k: None)
        self.last_calls, self.last_sleeps = calls, sleeps
        result = retry.retrying(action, 'synthetic', sleep=sleeps.append, **kw)
        return result, calls, sleeps


class TestRetryingRepeatsTransientWithDelays(RetryCase):
    """Pedido: no máximo 3 tentativas, esperando 30 s e depois 120 s."""

    def test_success_on_third_attempt_after_30_and_120(self):
        result, calls, sleeps = self.run_retrying(
            [urllib.error.URLError('synthetic'), TimeoutError('synthetic'), 'ok'])
        self.assertEqual(result, 'ok')
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [30, 120])

    def test_success_on_second_attempt_waits_only_30(self):
        result, calls, sleeps = self.run_retrying([http_error(503), 'ok'])
        self.assertEqual((result, len(calls), sleeps), ('ok', 2, [30]))

    def test_first_attempt_success_does_not_sleep(self):
        result, calls, sleeps = self.run_retrying(['ok'])
        self.assertEqual((result, len(calls), sleeps), ('ok', 1, []))

    def test_last_attempt_reraises_original_error(self):
        last = urllib.error.URLError('synthetic last')
        with self.assertRaises(urllib.error.URLError) as caught:
            self.run_retrying([urllib.error.URLError('a'), urllib.error.URLError('b'), last])
        self.assertIs(caught.exception, last)

    def test_never_more_than_three_attempts(self):
        calls = []

        def action():
            calls.append(1)
            raise ConnectionError('synthetic')
        with self.assertRaises(ConnectionError):
            retry.retrying(action, 'synthetic', sleep=lambda s: None, log=lambda *a, **k: None)
        self.assertEqual(len(calls), 3)


class TestRetryingStopsOnBlocks(RetryCase):
    """Pedido: 4xx (bloqueio) e erro que não é de rede param na hora, sem esperar.
    A tabela de 4xx fica em TestRetryClassification; aqui só o caminho ponta a ponta."""

    def test_403_is_not_retried_and_does_not_sleep(self):
        error = http_error(403)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.run_retrying([error, 'never'])
        self.assertIs(caught.exception, error)
        self.assertEqual((len(self.last_calls), self.last_sleeps), (1, []))

    def test_format_error_is_not_retried(self):
        error = ValueError('synthetic changed format')
        with self.assertRaises(ValueError) as caught:
            self.run_retrying([error, 'never'])
        self.assertIs(caught.exception, error)
        self.assertEqual((len(self.last_calls), self.last_sleeps), (1, []))


class TestRetryingWithServerErrorOnly(RetryCase):
    """Pedido: chamadas pagas da ARAMGG usam server_error: timeout não é repetido, 5xx é."""

    def test_paid_timeout_not_retried_but_5xx_retried(self):
        with self.assertRaises(TimeoutError):
            self.run_retrying([TimeoutError('synthetic paid timeout'), 'never'], retry_on=retry.server_error)
        self.assertEqual((len(self.last_calls), self.last_sleeps), (1, []))
        result, calls, sleeps = self.run_retrying([http_error(545), 'ok'], retry_on=retry.server_error)
        self.assertEqual((result, len(calls), sleeps), ('ok', 2, [30]))


def classification_table():
    """(erro, transient esperado, server_error esperado).
    Pedido: rede/timeout/HTTP >= 500 são transitórios; 4xx e erros de formato não.
    server_error só para HTTP >= 500 (timeout/rede é falso). HTTPError é subclasse de URLError:
    o código HTTP tem de prevalecer sobre "erro de rede"."""
    rows = [(urllib.error.URLError('synthetic'), True, False),
            (TimeoutError('synthetic'), True, False),
            (ConnectionError('synthetic'), True, False),
            (socket.timeout('synthetic'), True, False),
            (ConnectionResetError('synthetic'), True, False),
            *[(http_error(code), True, True) for code in (500, 502, 503, 504, 545)],
            *[(http_error(code), False, False) for code in (400, 401, 403, 404, 408, 429)],
            (RequestsStyleError(502), True, True),
            (RequestsStyleError(545), True, True),
            (RequestsStyleError(403), False, False),
            (RequestsStyleError(429), False, False),
            (ValueError('synthetic'), False, False),
            (KeyError('synthetic'), False, False),
            (json.JSONDecodeError('x', 'y', 0), False, False)]
    if requests is not None:
        rows += [(requests.ConnectionError('synthetic'), True, False),
                 (requests.Timeout('synthetic'), True, False)]
        for code, expected in ((503, True), (545, True), (404, False), (429, False)):
            response = requests.Response()
            response.status_code = code
            rows.append((requests.HTTPError('synthetic', response=response), expected, expected))
    return rows


def describe(error):
    code = getattr(error, 'code', None) or getattr(getattr(error, 'response', None), 'status_code', None)
    return f'{type(error).__name__}{f" {code}" if code else ""}'


class TestRetryClassification(unittest.TestCase):
    def test_transient_table(self):
        for error, transient, _ in classification_table():
            with self.subTest(error=describe(error)):
                self.assertIs(bool(retry.transient(error)), transient)

    def test_server_error_table(self):
        for error, _, server in classification_table():
            with self.subTest(error=describe(error)):
                self.assertIs(bool(retry.server_error(error)), server)


# ================================================================ 2. fetch.py (isolamento por fonte)

SEED = {  # "último dado bom" sintético semeado na intake
    'research/aramkit-data/champions-synthetic.json': b'{"aramkit": "seed"}',
    'research/champion-snapshots/opgg-synthetic-1.json': b'{"opgg": "seed-1"}',
    'research/champion-snapshots/opgg-synthetic-2.json': b'{"opgg": "seed-2"}',
    'research/public-snapshots/opgg-synthetic-page.html': b'<html>seed</html>',
    'research/champion-snapshots/blitz-synthetic-1.json': b'{"blitz": "seed"}',
    'research/notes-synthetic.txt': b'not a source file',
}


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-source-failures-'))
        self.root = self.tmp/'root'
        self.workspace = self.root/'data'/'intake'/'synthetic-intake'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSourceFilesTable(unittest.TestCase):
    def test_source_files_only_of_that_source(self):
        with tempfile.TemporaryDirectory() as folder:
            put(folder, SEED)
            files = {p.relative_to(folder).as_posix() for p in fetch.source_files(Path(folder), 'opgg')}
            self.assertEqual(files, {'research/champion-snapshots/opgg-synthetic-1.json',
                                     'research/champion-snapshots/opgg-synthetic-2.json',
                                     'research/public-snapshots/opgg-synthetic-page.html'})


class TestBackupRestore(WorkspaceCase):
    """Pedido: falha devolve os arquivos da fonte exatamente ao estado anterior à tentativa."""

    def setUp(self):
        super().setUp()
        self.workspace.mkdir(parents=True)
        put(self.workspace, SEED)
        self.before = tree(self.workspace)

    def partial_attempt(self):
        put(self.workspace, {'research/champion-snapshots/opgg-synthetic-1.json': b'{"opgg": "partial"}',
                             'research/champion-snapshots/opgg-synthetic-new.json': b'{"opgg": "new"}'})
        (self.workspace/'research/champion-snapshots/opgg-synthetic-2.json').unlink()

    def test_restore_returns_exact_previous_state(self):
        backup = fetch.backup_source(self.workspace, 'opgg')
        self.partial_attempt()
        fetch.restore_source(self.workspace, 'opgg', backup)
        self.assertEqual(tree(self.workspace), self.before)

    def test_restore_does_not_touch_other_sources(self):
        backup = fetch.backup_source(self.workspace, 'opgg')
        self.partial_attempt()
        put(self.workspace, {'research/champion-snapshots/blitz-synthetic-1.json': b'{"blitz": "fresh"}'})
        fetch.restore_source(self.workspace, 'opgg', backup)
        self.assertEqual((self.workspace/'research/champion-snapshots/blitz-synthetic-1.json').read_bytes(),
                         b'{"blitz": "fresh"}')

    def test_leftover_finished_backup_is_restored_before_next_attempt(self):
        # Tentativa morta: backup completo ficou, arquivos parciais ficaram, nada restaurou.
        fetch.backup_source(self.workspace, 'opgg')
        self.partial_attempt()
        fetch.backup_source(self.workspace, 'opgg')
        research = {k: v for k, v in tree(self.workspace).items() if k.startswith('research/')}
        self.assertEqual(research, self.before)

    def test_leftover_backup_then_new_attempt_restores_to_original(self):
        fetch.backup_source(self.workspace, 'opgg')
        self.partial_attempt()
        backup = fetch.backup_source(self.workspace, 'opgg')
        put(self.workspace, {'research/champion-snapshots/opgg-synthetic-other.json': b'x'})
        fetch.restore_source(self.workspace, 'opgg', backup)
        self.assertEqual(tree(self.workspace), self.before)


class FetchCase(WorkspaceCase):
    SOURCES = ['aramkit', 'opgg', 'blitz']

    def seed(self, root, workspace):
        put(workspace, SEED)

    def run_fetch(self, behaviors, resume=False, isolate=True, sources=None):
        """behaviors[source]: callable(workspace) que escreve e retorna/levanta."""
        def aramkit(workspace, http):
            return behaviors['aramkit'](workspace)

        def rankings(workspace, http, source, champions):
            return behaviors[source](workspace)

        def arammayhem(workspace, http):
            return behaviors['arammayhem'](workspace)
        with mock.patch.object(fetch, 'seed_workspace', side_effect=self.seed), \
                mock.patch.object(fetch, 'champion_catalog', return_value=[]), \
                mock.patch.object(fetch, 'fetch_aramkit', side_effect=aramkit), \
                mock.patch.object(fetch, 'fetch_rankings', side_effect=rankings), \
                mock.patch.object(fetch, 'fetch_arammayhem', side_effect=arammayhem):
            return fetch.fetch_sources(self.root, self.workspace, sources or self.SOURCES,
                                       resume=resume, isolate=isolate)

    @staticmethod
    def writes(files, result=None, error=None):
        def behavior(workspace):
            put(workspace, files)
            if error is not None:
                raise error
            return result if result is not None else {'synthetic': True}
        return behavior

    def intake(self):
        return read_json(self.workspace/'intake.json')


OPGG_PARTIAL = {'research/champion-snapshots/opgg-synthetic-1.json': b'{"opgg": "partial"}',
                'research/champion-snapshots/opgg-synthetic-new.json': b'{"opgg": "new"}'}


class TestIsolatedFailureRestoresAndContinues(FetchCase):
    def behaviors(self, opgg_error=None):
        return {'aramkit': self.writes({'research/aramkit-data/champions-synthetic.json': b'{"aramkit": "fresh"}'},
                                       {'patch': '16.24'}),
                'opgg': self.writes(OPGG_PARTIAL, error=opgg_error or urllib.error.URLError('synthetic')),
                'blitz': self.writes({'research/champion-snapshots/blitz-synthetic-1.json': b'{"blitz": "fresh"}'})}

    def test_failed_source_files_back_to_seed(self):
        self.run_fetch(self.behaviors())
        snapshots = self.workspace/'research/champion-snapshots'
        self.assertFalse((snapshots/'opgg-synthetic-new.json').exists())
        self.assertEqual((snapshots/'opgg-synthetic-1.json').read_bytes(), SEED['research/champion-snapshots/opgg-synthetic-1.json'])
        self.assertEqual((snapshots/'opgg-synthetic-2.json').read_bytes(), SEED['research/champion-snapshots/opgg-synthetic-2.json'])

    def test_failure_recorded_in_intake(self):
        self.run_fetch(self.behaviors())
        intake = self.intake()
        self.assertIn('opgg', intake.get('failed', {}))
        self.assertNotIn('opgg', intake.get('completed', {}))

    def test_other_sources_continue_and_keep_fresh_data(self):
        self.run_fetch(self.behaviors())
        intake = self.intake()
        self.assertIn('aramkit', intake['completed'])
        self.assertIn('blitz', intake['completed'])
        self.assertEqual((self.workspace/'research/champion-snapshots/blitz-synthetic-1.json').read_bytes(),
                         b'{"blitz": "fresh"}')

    def test_status_partial(self):
        result = self.run_fetch(self.behaviors())
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(self.intake()['status'], 'partial')

    def test_block_403_also_isolated(self):
        # Um bloqueio não é repetido, mas a fonte isolada ainda volta ao último dado bom.
        self.run_fetch(self.behaviors(http_error(403)))
        self.assertIn('opgg', self.intake()['failed'])
        self.assertFalse((self.workspace/'research/champion-snapshots/opgg-synthetic-new.json').exists())


class TestFetchStatus(FetchCase):
    def test_complete_when_none_failed(self):
        ok = self.writes({})
        result = self.run_fetch({'aramkit': ok, 'opgg': ok, 'blitz': ok})
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(self.intake()['status'], 'complete')
        self.assertFalse(self.intake().get('failed'))

    def test_failed_when_none_completed(self):
        bad = self.writes({}, error=urllib.error.URLError('synthetic'))
        result = self.run_fetch({'aramkit': bad, 'opgg': bad, 'blitz': bad})
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.intake()['status'], 'failed')
        self.assertEqual(set(self.intake()['failed']), {'aramkit', 'opgg', 'blitz'})

    def test_all_failed_leaves_every_seed_intact(self):
        # Cada coletor escreve só os próprios arquivos (parciais) e falha.
        error = TimeoutError('synthetic')
        self.run_fetch({
            'aramkit': self.writes({'research/aramkit-data/champions-synthetic.json': b'partial',
                                    'research/aramkit-data/new-synthetic.json': b'partial'}, error=error),
            'opgg': self.writes(OPGG_PARTIAL, error=error),
            'blitz': self.writes({'research/champion-snapshots/blitz-synthetic-1.json': b'partial',
                                  'research/champion-snapshots/blitz-synthetic-new.json': b'partial'},
                                 error=error)})
        research = {k: v for k, v in tree(self.workspace).items() if k.startswith('research/')}
        self.assertEqual(research, SEED)


class TestWithoutIsolate(FetchCase):
    def test_failure_propagates(self):
        ok = self.writes({})
        bad = self.writes(OPGG_PARTIAL, error=ValueError('synthetic format'))
        with self.assertRaises(ValueError):
            self.run_fetch({'aramkit': ok, 'opgg': bad, 'blitz': ok}, isolate=False)


class TestInterruptDuringIsolatedSource(FetchCase):
    def test_interrupt_restores_then_propagates(self):
        ok = self.writes({})
        interrupted = self.writes(OPGG_PARTIAL, error=KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.run_fetch({'aramkit': ok, 'opgg': interrupted, 'blitz': ok})
        snapshots = self.workspace/'research/champion-snapshots'
        self.assertFalse((snapshots/'opgg-synthetic-new.json').exists())
        self.assertEqual((snapshots/'opgg-synthetic-1.json').read_bytes(),
                         SEED['research/champion-snapshots/opgg-synthetic-1.json'])


class TestKilledAttemptRestoredOnResume(FetchCase):
    def test_leftover_backup_restored_before_resumed_attempt(self):
        ok = self.writes({})
        first = self.run_fetch({'aramkit': ok, 'opgg': self.writes({}, error=urllib.error.URLError('x')),
                                'blitz': ok})
        self.assertEqual(first['status'], 'partial')
        # Processo morto no meio da próxima tentativa do opgg: backup completo + arquivos parciais.
        fetch.backup_source(self.workspace, 'opgg')
        put(self.workspace, OPGG_PARTIAL)
        seen = {}

        def opgg(workspace):
            snapshots = Path(workspace)/'research/champion-snapshots'
            seen['new_exists'] = (snapshots/'opgg-synthetic-new.json').exists()
            seen['first'] = (snapshots/'opgg-synthetic-1.json').read_bytes()
            return {'synthetic': True}
        result = self.run_fetch({'aramkit': ok, 'opgg': opgg, 'blitz': ok}, resume=True)
        self.assertEqual(seen, {'new_exists': False,
                                'first': SEED['research/champion-snapshots/opgg-synthetic-1.json']})
        self.assertEqual(result['status'], 'complete')


# ================================================================ 3. daily.py

class PlanCase(unittest.TestCase):
    """Intake sintética para plan_sources."""

    ALL_ITEMS_OK = {f'items:{s}': {'status': 'ok'} for s in ('arammayhem', 'opgg', 'lemonnation')}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-plan-'))
        self.workspace = self.tmp/NAME
        self.workspace.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, completed, aramkit_patch='16.24', blitz_patch='26.24', record=None):
        done = {}
        for source in completed:
            done[source] = {'patch': aramkit_patch} if source == 'aramkit' else {'synthetic': True}
        put(self.workspace, {'intake.json': {'completed': done}})
        if blitz_patch is not None:
            put(self.workspace, {'research/champion-snapshots/blitz-synthetic.json':
                                 {'payload': {'data': [{'patch': blitz_patch}]}}})
        if record is not None:
            put(self.workspace, {RECORD: record})

    def plan(self, steps):
        return daily.plan_sources(self.workspace, {'steps': steps}, NAME, CLOCK)

    def intake(self):
        return read_json(self.workspace/'intake.json')

    def record(self):
        return read_json(self.workspace/RECORD)

    def steps(self, aramgg='ok', **items):
        steps = {'aramgg': {'status': aramgg}, **self.ALL_ITEMS_OK}
        for name, status in items.items():
            steps[f'items:{name}'] = {'status': status}
        return steps


PUBLIC = ['aramkit', 'opgg', 'blitz', 'arammayhem']


class TestPlanNeedsAFreshSource(PlanCase):
    def test_no_public_and_no_aramgg_is_error(self):
        self.make([])
        with self.assertRaises(RuntimeError):
            self.plan(self.steps(aramgg='failed'))

    def test_aramgg_alone_is_enough(self):
        self.make([], blitz_patch=None)
        self.plan(self.steps(aramgg='ok'))  # não levanta

    def test_aramgg_degraded_is_not_fresh(self):
        self.make([], blitz_patch=None)
        with self.assertRaises(RuntimeError):
            self.plan(self.steps(aramgg='degraded'))


class TestPlanRecordUpdate(PlanCase):
    def test_fresh_sources_recorded_with_todays_labels(self):
        self.make(PUBLIC)
        self.plan(self.steps())
        record = self.record()
        for source in [*PUBLIC, 'aramgg', 'items:arammayhem', 'items:opgg', 'items:lemonnation']:
            with self.subTest(source=source):
                self.assertEqual(record[source]['run'], NAME)
                collected = datetime.fromisoformat(record[source]['collected_at'])
                self.assertIsNotNone(collected.tzinfo)  # spec decidida: ISO com fuso
                self.assertEqual(collected, CLOCK())
                self.assertEqual(record[source]['reference'], {'aramkit': '16.24', 'blitz': '26.24'})

    def test_fresh_source_does_not_inherit_old_label(self):
        # Blitz falhou hoje: o registro novo do ARAMKit só tem o rótulo dele, sem o 26.23 antigo.
        old = {'reference': {'aramkit': '16.23', 'blitz': '26.23'}, 'collected_at': 'synthetic-old', 'run': 'old'}
        self.make(['aramkit', 'opgg', 'arammayhem'], record={'aramkit': old, 'blitz': old})
        self.plan(self.steps())
        self.assertEqual(self.record()['aramkit']['reference'], {'aramkit': '16.24'})

    def test_non_fresh_record_kept_unchanged(self):
        old = {'reference': {'aramkit': '16.24'}, 'collected_at': 'synthetic-old', 'run': 'old-run'}
        self.make(['aramkit', 'blitz', 'arammayhem'], record={'opgg': old})
        self.plan(self.steps())
        self.assertEqual(self.record()['opgg'], old)

    def test_all_fresh_has_no_excluded_or_stale(self):
        self.make(PUBLIC)
        self.plan(self.steps())
        intake = self.intake()
        self.assertIn('excluded_sources', intake)
        self.assertIn('stale_sources', intake)
        self.assertFalse(intake['excluded_sources'])
        self.assertFalse(intake['stale_sources'])


class TestPlanPatchChange(PlanCase):
    def assert_excluded(self, source):
        intake = self.intake()
        self.assertIn(source, intake['excluded_sources'])
        self.assertNotIn(source, intake['stale_sources'])

    def assert_stale(self, source):
        intake = self.intake()
        self.assertIn(source, intake['stale_sources'])
        self.assertNotIn(source, intake['excluded_sources'])

    def test_aramkit_label_changed_excludes(self):
        # opgg coletado em 16.23; hoje ARAMKit 16.24 -> excluído.
        self.make(['aramkit', 'blitz', 'arammayhem'], record={'opgg': {'reference': {'aramkit': '16.23'}}})
        self.plan(self.steps())
        self.assert_excluded('opgg')

    def test_same_aramkit_label_is_stale(self):
        self.make(['aramkit', 'blitz', 'arammayhem'], record={'opgg': {'reference': {'aramkit': '16.24'}}})
        self.plan(self.steps())
        self.assert_stale('opgg')

    def test_aramkit_wins_over_blitz_when_known_both_sides(self):
        # ARAMKit igual (16.24) nos dois lados; Blitz mudou -> manda o ARAMKit: não exclui.
        self.make(['aramkit', 'blitz', 'arammayhem'],
                  record={'opgg': {'reference': {'aramkit': '16.24', 'blitz': '26.23'}}})
        self.plan(self.steps())
        self.assert_stale('opgg')

    def test_blitz_used_when_aramkit_unknown_on_one_side(self):
        # Antes só Blitz 26.23; hoje Blitz 26.24 -> ARAMKit não conhecido dos dois lados -> Blitz.
        self.make(['aramkit', 'blitz', 'arammayhem'], record={'opgg': {'reference': {'blitz': '26.23'}}})
        self.plan(self.steps())
        self.assert_excluded('opgg')

    def test_never_compares_labels_of_different_sources(self):
        # Antes só ARAMKit 16.23; hoje só Blitz 26.24 (ARAMKit falhou) -> desconhecido -> stale.
        self.make(['blitz', 'arammayhem'], record={'opgg': {'reference': {'aramkit': '16.23'}}})
        self.plan(self.steps())
        self.assert_stale('opgg')

    def test_no_previous_record_is_stale(self):
        self.make(['aramkit', 'blitz', 'arammayhem'])
        self.plan(self.steps())
        self.assert_stale('opgg')

    def test_aramgg_stale_after_patch_change_is_excluded(self):
        self.make(PUBLIC, record={'aramgg': {'reference': {'aramkit': '16.23'}}})
        self.plan(self.steps(aramgg='degraded'))
        self.assert_excluded('aramgg')

    def test_labels_only_from_fresh_sources(self):
        # Blitz falhou e o arquivo dele (último dado bom, 26.23) continua na intake; não é rótulo de hoje.
        # opgg foi coletado com Blitz 26.22 -> comparação só possível com Blitz de hoje, que não existe
        # -> desconhecido -> stale (com o 26.23 velho viraria "mudou" e excluiria).
        self.make(['aramkit', 'arammayhem'], blitz_patch='26.23',
                  record={'opgg': {'reference': {'blitz': '26.22'}}})
        self.plan(self.steps())
        self.assert_stale('opgg')

    def test_stale_blitz_label_not_recorded_for_fresh(self):
        self.make(['aramkit', 'arammayhem'], blitz_patch='26.23')
        self.plan(self.steps())
        self.assertEqual(self.record()['aramkit']['reference'], {'aramkit': '16.24'})


class TestPlanStops(PlanCase):
    def test_aramkit_excluded_is_error(self):
        # ARAMKit falhou; Blitz hoje 26.24, ARAMKit foi coletado com Blitz 26.23 -> excluído -> erro.
        self.make(['blitz', 'opgg', 'arammayhem'], record={'aramkit': {'reference': {'blitz': '26.23'}}})
        with self.assertRaises(RuntimeError):
            self.plan(self.steps())

    def test_aramkit_stale_without_change_is_not_error(self):
        self.make(['blitz', 'opgg', 'arammayhem'], record={'aramkit': {'reference': {'blitz': '26.24'}}})
        self.plan(self.steps())
        self.assertIn('aramkit', self.intake()['stale_sources'])

    def test_item_reference_stale_after_patch_change_is_error(self):
        self.make(PUBLIC, record={'items:opgg': {'reference': {'aramkit': '16.23'}}})
        with self.assertRaises(RuntimeError):
            self.plan(self.steps(opgg='degraded'))

    def test_item_reference_stale_without_change_is_not_error(self):
        self.make(PUBLIC, record={'items:opgg': {'reference': {'aramkit': '16.24'}}})
        self.plan(self.steps(opgg='degraded'))
        self.assertIn('items:opgg', self.intake()['stale_sources'])

    def test_item_reference_unknown_is_not_error(self):
        self.make(PUBLIC)
        self.plan(self.steps(opgg='degraded'))
        self.assertIn('items:opgg', self.intake()['stale_sources'])


class TestConditionalsMatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-conditionals-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def manifest(self, release):
        put(self.tmp, {'research/aramkit-data/manifest.json': [
            {'url': f'https://data.aramkit.com/data/{release}/champion-details/{i}.json'} for i in (1, 2)]})

    def test_no_pointer_matches(self):
        self.manifest(SYNTHETIC_RELEASE)
        self.assertTrue(daily.conditionals_match(self.tmp))

    def test_same_release_matches(self):
        self.manifest(SYNTHETIC_RELEASE)
        put(self.tmp, {'research/aramkit-data/conditionals-current.json': {'release': SYNTHETIC_RELEASE}})
        self.assertTrue(daily.conditionals_match(self.tmp))

    def test_other_release_does_not_match(self):
        self.manifest(SYNTHETIC_RELEASE)
        put(self.tmp, {'research/aramkit-data/conditionals-current.json': {'release': 'synthetic-release-6'}})
        self.assertFalse(daily.conditionals_match(self.tmp))


OPGG_OUTPUTS = {'normalized/opgg.json': b'{"opgg": "normalized"}',
                'opgg-coverage.json': b'{"coverage": 1}',
                'opgg/page-synthetic.html': b'<html>raw page</html>'}


class SourceRunner:
    """Executor falso. behaviors[step]: int ou callable(command, workspace) -> int."""

    def __init__(self, behaviors=None, conditional_release=None):
        self.behaviors = behaviors or {}
        self.conditional_release = conditional_release
        self.calls = []

    def __call__(self, command, log_path, stdin_text=None):
        step = classify(command)
        self.calls.append(step)
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text('synthetic', 'utf8')
        workspace = None
        if step == 'fetch':
            workspace = Path(arg_after(command, '--workspace'))
            if not (workspace/'intake.json').exists():
                put(workspace, {'intake.json': {'completed': {
                    'aramkit': {'patch': '16.24'}, 'opgg': {}, 'blitz': {}, 'arammayhem': {}}, 'status': 'complete'},
                    'research/aramkit-data/manifest.json': [
                        {'url': f'https://data.aramkit.com/data/{SYNTHETIC_RELEASE}/champion-details/1.json'}]})
                if self.conditional_release:
                    put(workspace, {'research/aramkit-data/conditionals-current.json':
                                    {'release': self.conditional_release}})
        behavior = self.behaviors.get(step)
        if isinstance(behavior, int):
            return behavior
        if callable(behavior):
            return behavior(command)
        if step == 'publish':
            report = Path(arg_after(command, '--report'))
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({'ok': True, 'published': False, 'generation': 'synthetic'}), 'utf8')
        return 0


class RunJobCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-run-job-'))
        self.intakes = self.tmp/'intake'
        self.records = self.tmp/'daily-data'/'runs'
        self.intakes.mkdir(parents=True)
        # seed_last_good olharia o projeto real: substituído por um seed sintético controlado.
        self.seeded = {}
        patcher = mock.patch.object(daily, 'seed_last_good', side_effect=self.fake_seed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_seed(self, workspace, *args, **kw):
        put(workspace, self.seeded)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @property
    def workspace(self):
        return self.intakes/NAME

    def run_job(self, runner):
        return daily.run_job(NAME, key='hx_live_0123456789abcdef', runner=runner, clock=CLOCK,
                             intakes=self.intakes, records=self.records, keep=7)


class TestRunJobAramggFailure(RunJobCase):
    def test_aramgg_failure_is_degraded_and_job_continues(self):
        runner = SourceRunner({'aramgg': 1})
        state = self.run_job(runner)
        self.assertEqual(state['steps']['aramgg']['status'], 'degraded')
        self.assertIn('build', runner.calls)
        self.assertIn('publish', runner.calls)
        self.assertNotEqual(state['status'], 'failed')

    def test_degraded_run_is_complete_listing_degraded_steps(self):
        # Spec decidida: status final 'complete', passos listados em 'degraded'.
        state = self.run_job(SourceRunner({'aramgg': 1}))
        self.assertEqual(state['status'], 'complete')
        self.assertIn('aramgg', state.get('degraded') or [])


class TestRunJobConditionals(RunJobCase):
    def test_same_release_failure_is_degraded(self):
        runner = SourceRunner({'conditionals': 1}, conditional_release=SYNTHETIC_RELEASE)
        state = self.run_job(runner)
        self.assertEqual(state['steps']['conditionals']['status'], 'degraded')
        self.assertIn('build', runner.calls)

    def test_other_release_failure_stops_job(self):
        runner = SourceRunner({'conditionals': 1}, conditional_release='synthetic-release-6')
        state = self.run_job(runner)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'conditionals')
        self.assertNotIn('build', runner.calls)


class TestRunJobItems(RunJobCase):
    def test_failure_with_last_good_copies_to_refresh_and_degrades(self):
        self.seeded = {f'{LAST_GOOD}/{k}': v for k, v in OPGG_OUTPUTS.items()}
        state = self.run_job(SourceRunner({'items:opgg': 1}))
        self.assertEqual(state['steps']['items:opgg']['status'], 'degraded')
        self.assertEqual(tree(self.workspace/REFRESH), OPGG_OUTPUTS)

    def test_success_copies_outputs_with_raw_pages_to_last_good(self):
        def refreshed(command):
            put(self.workspace/REFRESH, OPGG_OUTPUTS)
            return 0
        state = self.run_job(SourceRunner({'items:opgg': refreshed}))
        self.assertEqual(state['steps']['items:opgg']['status'], 'ok')
        self.assertEqual(tree(self.workspace/LAST_GOOD), OPGG_OUTPUTS)


class TestRunJobItemsDecided(RunJobCase):
    def test_failure_without_last_good_stops_job(self):
        # Spec decidida: items:<src> falha sem last-good -> job 'failed' nesse passo.
        runner = SourceRunner({'items:opgg': 1})
        state = self.run_job(runner)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'items:opgg')
        self.assertNotIn('build', runner.calls)

    def test_failure_without_last_good_is_retried_on_resume(self):
        self.run_job(SourceRunner({'items:opgg': 1}))
        second = SourceRunner()
        self.run_job(second)
        self.assertEqual(second.calls[0], 'items:opgg')

    def test_success_replaces_last_good_raw_pages(self):
        # Spec decidida: last-good substitui; páginas que não existem mais no refresh somem.
        self.seeded = {f'{LAST_GOOD}/{k}': v for k, v in OPGG_OUTPUTS.items()}
        self.seeded[f'{LAST_GOOD}/opgg/page-gone-synthetic.html'] = b'<html>old</html>'

        def refreshed(command):
            put(self.workspace/REFRESH, OPGG_OUTPUTS)
            return 0
        self.run_job(SourceRunner({'items:opgg': refreshed}))
        self.assertFalse((self.workspace/LAST_GOOD/'opgg/page-gone-synthetic.html').exists())


class TestRunJobResume(RunJobCase):
    def test_ok_and_degraded_steps_not_repeated(self):
        self.run_job(SourceRunner({'aramgg': 1, 'derive': 1}))
        second = SourceRunner()
        state = self.run_job(second)
        self.assertEqual(second.calls, ['derive', 'runtime', 'publish'])
        self.assertEqual(state['steps']['aramgg']['status'], 'degraded')


class TestSeedLastGood(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-seed-'))
        self.workspace = self.tmp/'intake'/NAME
        self.previous = self.tmp/'intake'/'daily-20261203-0300'
        self.project = self.tmp/'project'
        for folder in (self.workspace, self.previous, self.project):
            folder.mkdir(parents=True)
        # Depois do fetch a intake sempre tem research/ (seed); o job só semeia depois do fetch.
        (self.workspace/'research').mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def outputs(tag):
        return {k: v + tag.encode() for k, v in OPGG_OUTPUTS.items()}

    def put_outputs(self, root, folder, tag):
        put(root, {f'{folder}/{k}': v for k, v in self.outputs(tag).items()})

    def seed(self, previous=True):
        daily.seed_last_good(self.workspace, project=self.project,
                             previous=self.previous if previous else None)
        return tree(self.workspace/LAST_GOOD)

    def test_prefers_previous_last_good(self):
        self.put_outputs(self.previous, LAST_GOOD, 'prev')
        self.put_outputs(self.project, LAST_GOOD, 'proj')
        self.put_outputs(self.project, REFRESH, 'refresh')
        self.assertEqual(self.seed(), self.outputs('prev'))

    def test_then_project_last_good(self):
        self.put_outputs(self.project, LAST_GOOD, 'proj')
        self.put_outputs(self.project, REFRESH, 'refresh')
        self.assertEqual(self.seed(), self.outputs('proj'))

    def test_project_last_good_when_no_previous_given(self):
        self.put_outputs(self.project, LAST_GOOD, 'proj')
        self.put_outputs(self.project, REFRESH, 'refresh')
        self.assertEqual(self.seed(previous=False), self.outputs('proj'))

    def test_then_project_patch_refresh(self):
        self.put_outputs(self.project, REFRESH, 'refresh')
        self.assertEqual(self.seed(), self.outputs('refresh'))

    def test_does_not_overwrite_workspace(self):
        self.put_outputs(self.workspace, LAST_GOOD, 'own')
        self.put_outputs(self.previous, LAST_GOOD, 'prev')
        self.assertEqual(self.seed(), self.outputs('own'))

    def test_record_from_previous(self):
        put(self.previous, {RECORD: {'opgg': {'run': 'prev'}}})
        put(self.project, {RECORD: {'opgg': {'run': 'proj'}}})
        self.seed()
        self.assertEqual(read_json(self.workspace/RECORD), {'opgg': {'run': 'prev'}})

    def test_record_from_project_when_previous_has_none(self):
        put(self.project, {RECORD: {'opgg': {'run': 'proj'}}})
        self.seed()
        self.assertEqual(read_json(self.workspace/RECORD), {'opgg': {'run': 'proj'}})

    def test_record_copied_even_without_research_folder(self):
        shutil.rmtree(self.workspace/'research')
        put(self.previous, {RECORD: {'opgg': {'run': 'prev'}}})
        self.seed()
        self.assertEqual(read_json(self.workspace/RECORD), {'opgg': {'run': 'prev'}})

    def test_record_not_overwritten(self):
        put(self.workspace, {RECORD: {'opgg': {'run': 'own'}}})
        put(self.previous, {RECORD: {'opgg': {'run': 'prev'}}})
        self.seed()
        self.assertEqual(read_json(self.workspace/RECORD), {'opgg': {'run': 'own'}})


# ================================================================ 4. ci_state.py

class TestCiStateSourceFallbacks(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-ci-fallbacks-'))
        self.project = self.tmp/'project'
        self.intake = self.tmp/'intake'
        write_files(self.project, CI_INCLUDED)
        write_files(self.intake, CI_INCLUDED)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_last_good_and_record_included(self):
        put(self.project, {f'{LAST_GOOD}/{k}': v for k, v in OPGG_OUTPUTS.items()})
        put(self.project, {RECORD: {'opgg': {'run': 'synthetic'}}})
        keys = set(ci_state.state_files(self.project, project=self.project))
        for relative in OPGG_OUTPUTS:
            self.assertIn(f'{LAST_GOOD}/{relative}', keys)
        self.assertIn(RECORD, keys)

    def test_project_patch_refresh_maps_to_last_good(self):
        put(self.project, {f'{REFRESH}/{k}': v for k, v in OPGG_OUTPUTS.items()})
        result = ci_state.state_files(self.project, project=self.project)
        key = f'{LAST_GOOD}/normalized/opgg.json'
        self.assertIn(key, result)
        self.assertEqual(Path(result[key]).read_bytes(), OPGG_OUTPUTS['normalized/opgg.json'])

    def test_project_patch_refresh_maps_raw_pages_too(self):
        put(self.project, {f'{REFRESH}/{k}': v for k, v in OPGG_OUTPUTS.items()})
        result = ci_state.state_files(self.project, project=self.project)
        self.assertIn(f'{LAST_GOOD}/opgg/page-synthetic.html', result)

    def test_intake_never_maps_project_patch_refresh(self):
        put(self.project, {f'{REFRESH}/{k}': v for k, v in OPGG_OUTPUTS.items()})
        keys = set(ci_state.state_files(self.intake, project=self.project))
        self.assertFalse([k for k in keys if k.startswith(LAST_GOOD + '/')])

    def test_intake_takes_project_last_good_as_extra(self):
        # Spec decidida: o last-good já existente no projeto entra como os outros extras.
        put(self.project, {f'{LAST_GOOD}/{k}': v + b'project' for k, v in OPGG_OUTPUTS.items()})
        result = ci_state.state_files(self.intake, project=self.project)
        key = f'{LAST_GOOD}/normalized/opgg.json'
        self.assertIn(key, result)
        self.assertEqual(Path(result[key]).read_bytes(), OPGG_OUTPUTS['normalized/opgg.json'] + b'project')

    def test_intake_own_last_good_included(self):
        put(self.intake, {f'{LAST_GOOD}/{k}': v + b'intake' for k, v in OPGG_OUTPUTS.items()})
        result = ci_state.state_files(self.intake, project=self.project)
        key = f'{LAST_GOOD}/normalized/opgg.json'
        self.assertEqual(Path(result[key]).read_bytes(), OPGG_OUTPUTS['normalized/opgg.json'] + b'intake')


# ================================================================ 5. publicação

def with_source_metadata(files, **extra):
    manifest = json.loads(files['manifest.json'])
    manifest['source_metadata'].update(extra)
    files['manifest.json'] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    return files


class TestPublishExcludedAndStale(Sandbox):
    DETAIL = {'reason': 'stale_after_patch_change', 'synthetic': True}

    def candidate_with(self, **kw):
        extra = {k: kw.pop(k) for k in ('excluded_sources', 'stale_sources') if k in kw}
        files = with_source_metadata(synthetic_pack_files(G_CAND, CAND_CREATED, **kw), **extra)
        self.write_runtime(files)

    def named(self, report, name):
        return [c for c in report['checks'] if c['check'] == name]

    def test_excluded_source_gets_approved_check(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(source_rows={'aramkit': 100, 'blitz': 100},
                            stats_dates={'aramkit': ['20261120'], 'blitz': ['2026-11-20']},
                            excluded_sources={'opgg': self.DETAIL})
        report = self.run_tool()
        checks = self.named(report, 'source_excluded:opgg')
        self.assertEqual(len(checks), 1)
        self.assertTrue(checks[0]['ok'])

    def test_excluded_source_missing_rows_does_not_fail(self):
        # Sem exclusão, opgg sumindo reprova (test_published_source_that_vanishes_fails).
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(source_rows={'aramkit': 100, 'blitz': 100},
                            stats_dates={'aramkit': ['20261120'], 'blitz': ['2026-11-20']},
                            excluded_sources={'opgg': self.DETAIL})
        self.assert_passes(self.run_tool())

    def test_excluded_source_row_drop_ignored(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(source_rows={**DEFAULT_ROWS, 'blitz': 50}, excluded_sources={'blitz': self.DETAIL})
        self.assert_passes(self.run_tool())

    def test_excluded_source_older_date_ignored(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(stats_dates={**DEFAULT_DATES, 'blitz': ['2026-11-19']},
                            excluded_sources={'blitz': self.DETAIL})
        self.assert_passes(self.run_tool())

    def test_stale_source_gets_approved_check(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(stale_sources={'opgg': {'last_collected': 'synthetic'}})
        report = self.run_tool()
        checks = self.named(report, 'source_stale:opgg')
        self.assertEqual(len(checks), 1)
        self.assertTrue(checks[0]['ok'])
        self.assert_passes(report)

    def test_stale_source_row_drop_still_fails(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(source_rows={**DEFAULT_ROWS, 'blitz': 50},
                            stale_sources={'blitz': {'last_collected': 'synthetic'}})
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_stale_source_older_date_still_fails(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with(stats_dates={**DEFAULT_DATES, 'blitz': ['2026-11-19']},
                            stale_sources={'blitz': {'last_collected': 'synthetic'}})
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_no_declaration_no_source_checks(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate_with()
        report = self.run_tool()
        self.assertFalse([c for c in report['checks']
                          if c['check'].startswith(('source_excluded:', 'source_stale:'))])


if __name__ == '__main__':
    unittest.main()
