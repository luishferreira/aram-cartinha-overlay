"""Testes de especificação (continuação): fontes excluídas/stale no pipeline e no pacote,
retry das chamadas ARAMGG e limpeza do checkpoint MCP do arammayhem.

Expectativas derivadas do pedido do coordenador (lacunas do QA) e das docstrings de
tools/data/mayhem_data/retry.py e research/collect_aramgg_api.py. Fixtures sintéticas, pastas
temporárias, nada de rede, chave ARAMGG sintética. Um teste usa a base local (intake
data/intake/26.23-20261124) só para leitura, com skipUnless, e constrói em pasta temporária.
"""
import contextlib
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.error

from tools.data import daily
from tools.data.mayhem_data import fetch
from tools.data.mayhem_data import pipeline
from tools.release import data_pack

ROOT = Path(__file__).resolve().parents[1]
LOCAL_INTAKE = ROOT/'data'/'intake'/'26.23-20261124'
SYNTHETIC_KEY = 'hx_live_00c0ffee5e7a11deadbeef0123456789'
EXCLUDED = {'opgg': {'reason': 'stale_after_patch_change', 'synthetic': True}}
STALE = {'blitz': {'last_collected': 'synthetic', 'run': 'synthetic-run'}}


def put(root, files):
    for relative, data in files.items():
        path = Path(root)/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def read_json(path):
    return json.loads(Path(path).read_text('utf8'))


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-source-extra-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ================================================================ 1. pipeline.build com intake partial

class SyntheticPipelineCase(TempCase):
    """build() com carregador e validação substituídos: só observa o que chega à validação."""

    SOURCES = ['blitz', 'opgg', 'aramkit', 'arammayhem', 'aramgg']

    def setUp(self):
        super().setUp()
        self.root = self.tmp/'synthetic-root'
        put(self.root, {
            'data/config/pipeline.json': read_json(ROOT/'data/config/pipeline.json'),
            'data/config/rules.json': {'rules': []}})
        self.captured = {}

    def intake(self, status='partial', **extra):
        put(self.root, {'intake.json': {'status': status, 'sources': self.SOURCES[:4],
                                        'completed': {}, **extra}})

    def run_build(self):
        batches = [SimpleNamespace(source=s, metadata={}, artifacts={}, catalog=[], notes=[],
                                   observations=[], relations=[]) for s in self.SOURCES]
        identity = SimpleNamespace(champions={}, mapping_evidence=[])

        def fake_validate(batches, expected, rules, ids, primary):
            self.captured.update(batches=[b.source for b in batches], primary=list(primary))
            return {'publishable': False, 'issues': []}
        load = mock.MagicMock(return_value=(identity, batches))
        with mock.patch.object(pipeline, 'load_all', load), \
                mock.patch.object(pipeline, 'entity_universe', return_value=set()), \
                mock.patch.object(pipeline, 'validate', side_effect=fake_validate):
            try:
                pipeline.build(root=self.root, output=self.tmp/'synthetic-output')
            except ValueError:
                pass  # validação sintética recusa de propósito
        return load


class TestPipelineExcludedSources(SyntheticPipelineCase):
    def test_excluded_source_left_out_of_batches(self):
        self.intake(excluded_sources=EXCLUDED)
        self.run_build()
        self.assertNotIn('opgg', self.captured['batches'])
        self.assertIn('aramkit', self.captured['batches'])

    def test_excluded_source_not_required_as_primary(self):
        self.intake(excluded_sources=EXCLUDED)
        self.run_build()
        self.assertNotIn('opgg', self.captured['primary'])
        self.assertIn('aramkit', self.captured['primary'])

    def test_stale_source_stays_in_batches(self):
        self.intake(stale_sources=STALE)
        self.run_build()
        self.assertIn('blitz', self.captured['batches'])
        self.assertIn('blitz', self.captured['primary'])


class TestPipelineIntakeStatus(SyntheticPipelineCase):
    def test_partial_accepted(self):
        self.intake('partial')
        load = self.run_build()
        self.assertTrue(load.called)

    def test_complete_accepted(self):
        self.intake('complete')
        load = self.run_build()
        self.assertTrue(load.called)

    def test_failed_rejected(self):
        self.intake('failed')
        with mock.patch.object(pipeline, 'load_all') as load, self.assertRaises(ValueError):
            pipeline.build(root=self.root, output=self.tmp/'synthetic-output')
        self.assertFalse(load.called)

    def test_pending_rejected(self):
        self.intake('pending')
        with mock.patch.object(pipeline, 'load_all') as load, self.assertRaises(ValueError):
            pipeline.build(root=self.root, output=self.tmp/'synthetic-output')
        self.assertFalse(load.called)


@unittest.skipUnless((LOCAL_INTAKE/'intake.json').exists() and (LOCAL_INTAKE/'data/config/pipeline.json').exists(),
                     'dados locais ausentes')
class TestPipelineManifestWithLocalBase(TempCase):
    """Base local real (só leitura), construída em pasta temporária. Declarações injetadas na
    leitura de intake.json; a intake local não é alterada."""

    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp(prefix='synthetic-local-build-'))
        cls.plain = cls.build_with(cls.shared/'plain', {})
        cls.stale = cls.build_with(cls.shared/'stale', {'stale_sources': STALE})
        # arammayhem: fonte pública não-ARAMKit, excluível pela regra de troca de patch.
        cls.excluded = cls.build_with(cls.shared/'excluded',
                                      {'excluded_sources': {'arammayhem': EXCLUDED['opgg']}})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.shared, ignore_errors=True)

    @staticmethod
    def build_with(output, extra):
        """(run, manifest) ou a exceção da construção, para cada teste reportar a sua."""
        real_read = pipeline.read
        intake_path = (LOCAL_INTAKE/'intake.json').resolve()

        def read(path):
            value = real_read(path)
            if Path(path).resolve() == intake_path:
                value = {**value, 'status': 'partial', **extra}
            return value
        try:
            with mock.patch.object(pipeline, 'read', side_effect=read),                     contextlib.redirect_stdout(io.StringIO()):
                pipeline.build(root=LOCAL_INTAKE, output=output)
        except Exception as error:  # noqa: BLE001
            return error
        run = json.loads((output/'current.json').read_text('utf8'))['run']
        return run, json.loads((output/'runs'/run/'manifest.json').read_text('utf8'))

    def result(self, name):
        value = getattr(self, name)
        if isinstance(value, Exception):
            self.fail(f'build {name} falhou: {type(value).__name__}: {value}')
        return value

    def test_build_succeeds_with_excluded_source(self):
        self.result('excluded')

    def test_manifest_records_excluded(self):
        _, manifest = self.result('excluded')
        self.assertEqual(manifest.get('excluded_sources'), {'arammayhem': EXCLUDED['opgg']})

    def test_excluded_source_absent_from_manifest_sources(self):
        _, manifest = self.result('excluded')
        self.assertNotIn('arammayhem', manifest['sources'])

    def test_manifest_records_stale(self):
        _, manifest = self.result('stale')
        self.assertEqual(manifest.get('stale_sources'), STALE)

    def test_stale_source_kept_in_manifest_sources(self):
        _, manifest = self.result('stale')
        self.assertIn('blitz', manifest['sources'])

    def test_stale_declaration_changes_run_id(self):
        self.assertNotEqual(self.result('plain')[0], self.result('stale')[0])

    def test_excluded_declaration_changes_run_id(self):
        self.assertNotEqual(self.result('plain')[0], self.result('excluded')[0])

    def test_no_declarations_no_keys(self):
        _, manifest = self.result('plain')
        self.assertNotIn('excluded_sources', manifest)
        self.assertNotIn('stale_sources', manifest)


# ================================================================ 2. data_pack: source_metadata

class TestDataPackSourceMetadata(TempCase):
    """data_pack.build com exportadores pesados substituídos: só a montagem do manifesto é real."""

    RUN = 'ab'*12

    def build(self, **declared):
        root = self.tmp/'synthetic-root'
        folder = root/'data/pipeline/runs'/self.RUN
        folder.mkdir(parents=True)
        db = sqlite3.connect(folder/'mayhem.sqlite3')
        db.execute('CREATE TABLE synthetic(x)')
        db.commit()
        db.close()
        digest = hashlib.sha256((folder/'mayhem.sqlite3').read_bytes()).hexdigest()
        put(root, {
            'data/pipeline/current.json': {'run': self.RUN},
            f'data/pipeline/runs/{self.RUN}/manifest.json': {
                'run': self.RUN, 'created_at': '2026-12-04T03:00:00+00:00',
                'sources': {'aramkit': {'synthetic': True}}, 'outputs': {'mayhem.sqlite3': digest},
                **declared},
            'research/champion-snapshots/champion-catalog.json': {'champions': [{'id': 1}]},
            'research/public-snapshots/opgg-augments-ptbr.json': {'data': []},
            'research/public-snapshots/opgg-augments-enus.json': {'data': []}})

        def compile_db(source, destination):
            sqlite3.connect(destination).close()
            return {}

        def archive(root, destination):
            Path(destination).write_bytes(b'synthetic portraits')
        with mock.patch.object(data_pack, 'load_export',
                               return_value=({'generation': 'synthetic', 'itemSets': []}, {'generation': 'synthetic'})), \
                mock.patch.object(data_pack, 'compile_database', side_effect=compile_db), \
                mock.patch.object(data_pack, 'compare', return_value={}), \
                mock.patch('tools.release.launcher_data.compile_launcher', return_value={}), \
                mock.patch('tools.recommendation.build_groups.compute', return_value={}), \
                mock.patch('tools.release.launcher_assets.archive', side_effect=archive):
            data_pack.build(root)
        generation = read_json(root/'data/runtime/current.json')['generation']
        return read_json(root/'data/runtime/runs'/generation/'manifest.json')['source_metadata']

    def test_declarations_reach_source_metadata(self):
        metadata = self.build(excluded_sources=EXCLUDED, stale_sources=STALE)
        self.assertEqual(metadata.get('excluded_sources'), EXCLUDED)
        self.assertEqual(metadata.get('stale_sources'), STALE)

    def test_absent_when_not_declared(self):
        metadata = self.build()
        self.assertNotIn('excluded_sources', metadata)
        self.assertNotIn('stale_sources', metadata)


# ================================================================ 3. collect_aramgg_api: retry

def load_collector():
    spec = importlib.util.spec_from_file_location('synthetic_collect_aramgg_api',
                                                  ROOT/'research'/'collect_aramgg_api.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, payload, headers=None):
        self.payload = payload
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.payload


class FakeOpener:
    """URL -> lista de resultados (exceção ou bytes) consumidos em ordem; depois, padrão."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    def open(self, request, timeout=None):
        url = request.full_url
        path = url.split('/api/v1/en/', 1)[1]
        self.calls.append(path)
        queue = self.script.get(path)
        if queue:
            outcome = queue.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return FakeResponse(outcome)
        if path == 'config.json':
            return FakeResponse(json.dumps({'dataVersion': '1.0', 'gamePatch': 'synthetic'}).encode())
        if path.startswith('docs/'):
            return FakeResponse(b'synthetic docs')
        return FakeResponse(b'{"data": []}', {'x-credits-remaining': '1000'})

    def count(self, path):
        return self.calls.count(path)


def http_error(code):
    return urllib.error.HTTPError('https://synthetic.invalid', code, f'synthetic {code}', {}, None)


class CollectorCase(TempCase):
    PAID = 'augments.json'   # custo 1 na lista de diagnóstico
    PUBLIC = 'config.json'

    def run_collector(self, script):
        module = load_collector()
        opener = FakeOpener(script)
        self.sleeps = []
        real = module.retrying

        def retrying(action, label, **kw):
            return real(action, label, sleep=self.sleeps.append, log=lambda *a, **k: None, **kw)
        argv = ['collect_aramgg_api.py', '--key-stdin', '--output', str(self.tmp/'synthetic-aramgg')]
        out, err = io.StringIO(), io.StringIO()
        error = None
        with mock.patch.object(module, 'build_opener', return_value=opener), \
                mock.patch.object(module, 'retrying', side_effect=retrying), \
                mock.patch.object(module.time, 'sleep'), \
                mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(sys, 'stdin', io.StringIO(SYNTHETIC_KEY + '\n')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                module.main()
            except BaseException as exc:  # noqa: BLE001 - classificado pelo teste
                error = exc
        self.output = out.getvalue() + err.getvalue()
        return opener, error


class TestAramggPaidRetry(CollectorCase):
    def test_paid_5xx_retried(self):
        opener, error = self.run_collector({self.PAID: [http_error(503)]})
        self.assertIsNone(error)
        self.assertEqual(opener.count(self.PAID), 2)

    def test_paid_545_retried(self):
        opener, error = self.run_collector({self.PAID: [http_error(545)]})
        self.assertIsNone(error)
        self.assertEqual(opener.count(self.PAID), 2)

    def test_paid_timeout_not_retried(self):
        opener, error = self.run_collector({self.PAID: [TimeoutError('synthetic')]})
        self.assertIsNotNone(error)
        self.assertEqual(opener.count(self.PAID), 1)

    def test_paid_network_error_not_retried(self):
        opener, error = self.run_collector({self.PAID: [urllib.error.URLError('synthetic')]})
        self.assertIsNotNone(error)
        self.assertEqual(opener.count(self.PAID), 1)

    def test_paid_401_stops(self):
        opener, error = self.run_collector({self.PAID: [http_error(401)]})
        self.assertIsNotNone(error)
        self.assertEqual(opener.count(self.PAID), 1)

    def test_paid_429_stops(self):
        opener, error = self.run_collector({self.PAID: [http_error(429)]})
        self.assertIsNotNone(error)
        self.assertEqual(opener.count(self.PAID), 1)

    def test_paid_no_more_than_three_attempts(self):
        opener, error = self.run_collector({self.PAID: [http_error(503)]*5})
        self.assertIsNotNone(error)
        self.assertEqual(opener.count(self.PAID), 3)


class TestAramggPublicRetry(CollectorCase):
    def test_public_network_error_retried(self):
        opener, error = self.run_collector({self.PUBLIC: [urllib.error.URLError('synthetic')]})
        self.assertIsNone(error)
        self.assertGreaterEqual(opener.count(self.PUBLIC), 2)
        self.assertEqual(self.sleeps[:1], [30])

    def test_public_timeout_retried(self):
        opener, error = self.run_collector({self.PUBLIC: [TimeoutError('synthetic')]})
        self.assertIsNone(error)
        self.assertEqual(self.sleeps[:1], [30])

    def test_public_5xx_retried(self):
        opener, error = self.run_collector({self.PUBLIC: [http_error(502)]})
        self.assertIsNone(error)
        self.assertEqual(self.sleeps[:1], [30])

    def test_public_404_not_retried(self):
        opener, error = self.run_collector({self.PUBLIC: [http_error(404)]})
        self.assertIsNotNone(error)
        self.assertEqual(opener.count(self.PUBLIC), 1)


class TestAramggKeyNeverShown(CollectorCase):
    """CLAUDE.md: a chave ARAMGG nunca aparece em logs ou mensagens."""

    def test_key_absent_from_output_on_success(self):
        self.run_collector({})
        self.assertNotIn(SYNTHETIC_KEY, self.output)

    def test_key_absent_from_error_on_401(self):
        _, error = self.run_collector({self.PAID: [http_error(401)]})
        self.assertNotIn(SYNTHETIC_KEY, self.output)
        self.assertNotIn(SYNTHETIC_KEY, str(error))

    def test_key_not_persisted(self):
        self.run_collector({})
        for path in (self.tmp/'synthetic-aramgg').rglob('*'):
            if path.is_file():
                self.assertNotIn(SYNTHETIC_KEY.encode(), path.read_bytes(), path)


# ================================================================ 4. fetch_sources: checkpoint MCP do arammayhem

class TestArammayhemCheckpointCleanup(TempCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp/'root'
        self.workspace = self.root/'data'/'intake'/'synthetic-intake'
        self.seen = []

    def run_fetch(self, arammayhem, resume=False):
        def wrapped(workspace, http):
            self.seen.append({'http': http, 'mcp_at_start': 'mcp' in http.checkpoint})
            return arammayhem(workspace, http)
        with mock.patch.object(fetch, 'seed_workspace'), \
                mock.patch.object(fetch, 'champion_catalog', return_value=[]), \
                mock.patch.object(fetch, 'fetch_aramkit', return_value={'patch': 'synthetic'}), \
                mock.patch.object(fetch, 'fetch_arammayhem', side_effect=wrapped):
            return fetch.fetch_sources(self.root, self.workspace, ['aramkit', 'arammayhem'],
                                       resume=resume, isolate=True)

    @staticmethod
    def partial_mcp(error):
        def behavior(workspace, http):
            http.checkpoint['mcp'] = {'synthetic': 'partial session'}
            Path(http.path).write_text(json.dumps(http.checkpoint), 'utf8')
            raise error
        return behavior

    def saved_checkpoint(self):
        path = Path(self.seen[-1]['http'].path)
        return json.loads(path.read_text('utf8')) if path.exists() else {}

    def test_failure_removes_mcp_entry(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.run_fetch(self.partial_mcp(urllib.error.URLError('synthetic')))
        self.assertNotIn('mcp', self.saved_checkpoint())

    def test_interrupt_removes_mcp_entry(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            self.run_fetch(self.partial_mcp(KeyboardInterrupt()))
        self.assertNotIn('mcp', self.saved_checkpoint())

    def test_resume_after_failure_starts_clean(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.run_fetch(self.partial_mcp(urllib.error.URLError('synthetic')))
            self.run_fetch(lambda workspace, http: {'synthetic': True}, resume=True)
        self.assertFalse(self.seen[-1]['mcp_at_start'])

    def test_resume_after_interrupt_starts_clean(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                self.run_fetch(self.partial_mcp(KeyboardInterrupt()))
            self.run_fetch(lambda workspace, http: {'synthetic': True}, resume=True)
        self.assertFalse(self.seen[-1]['mcp_at_start'])



# ================================================================ 5. ARAMGG --sync-champions: falhas por campeão
# Spec: docs/data/aramgg-api.md (parágrafo "Falhas") e docstring de research/collect_aramgg_api.py.

RELEASE = '1.0'


def champion_path(cid):
    return f'data/champion-augments/{cid}.json'


class SyncOpener:
    """Opener falso para a sincronização. failing: {cid: exceção persistente (toda tentativa)}.
    once: {cid: [exceções consumidas em ordem]}. headers: {cid: cabeçalhos da resposta}."""

    def __init__(self, champions, failing=None, once=None, headers=None):
        self.champions = list(champions)
        self.failing = failing or {}
        self.once = {k: list(v) for k, v in (once or {}).items()}
        self.headers = headers or {}
        self.calls = []

    def open(self, request, timeout=None):
        path = request.full_url.split('/api/v1/en/', 1)[1]
        self.calls.append(path)
        if path == 'config.json':
            return FakeResponse(json.dumps({'dataVersion': RELEASE, 'gamePatch': 'synthetic'}).encode())
        if path.startswith('docs/'):
            return FakeResponse(b'synthetic docs')
        if path == 'champions.json':
            return FakeResponse(json.dumps({'data': [{'id': c} for c in self.champions]}).encode(),
                                {'x-credits-remaining': '1000'})
        if path.startswith('data/champion-augments/'):
            cid = int(path.rsplit('/', 1)[1].split('.')[0])
            if cid in self.failing:
                raise self.failing[cid]
            if self.once.get(cid):
                raise self.once[cid].pop(0)
            return FakeResponse(json.dumps({'data': {'synthetic_champion': cid}}).encode(),
                                self.headers.get(cid, {'x-credits-remaining': '1000'}))
        return FakeResponse(b'{"data": []}', {'x-credits-remaining': '1000'})

    def count(self, cid):
        return self.calls.count(champion_path(cid))

    def requested(self, cid):
        return self.count(cid) > 0


class SyncCase(TempCase):
    CHAMPIONS = [1, 2, 3, 4, 5, 6]   # sem o 11, que a lista de diagnóstico já baixa

    @property
    def output(self):
        return self.tmp/'synthetic-aramgg'

    @property
    def folder(self):
        return self.output/RELEASE

    def run_sync(self, opener):
        module = load_collector()
        real = module.retrying

        def retrying(action, label, **kw):
            return real(action, label, sleep=lambda s: None, log=lambda *a, **k: None, **kw)
        argv = ['collect_aramgg_api.py', '--key-stdin', '--sync-champions', '--output', str(self.output)]
        out, err = io.StringIO(), io.StringIO()
        error = None
        with mock.patch.object(module, 'build_opener', return_value=opener), \
                mock.patch.object(module, 'retrying', side_effect=retrying), \
                mock.patch.object(module.time, 'sleep'), \
                mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(sys, 'stdin', io.StringIO(SYNTHETIC_KEY + '\n')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                module.main()
            except BaseException as exc:  # noqa: BLE001
                error = exc
        self.text = out.getvalue() + err.getvalue()
        return error

    def assert_failed_exit(self, error):
        self.assertIsNotNone(error, 'a coleta deveria terminar com falha')
        if isinstance(error, SystemExit):
            self.assertNotIn(error.code, (0, None))

    def manifest(self):
        return read_json(self.folder/'manifest.json')


class TestSyncSkipsPersistent5xx(SyncCase):
    def run_with_one_failing(self):
        opener = SyncOpener(self.CHAMPIONS, failing={3: http_error(503)})
        return opener, self.run_sync(opener)

    def test_other_champions_collected(self):
        opener, _ = self.run_with_one_failing()
        for cid in (4, 5, 6):
            with self.subTest(cid=cid):
                self.assertTrue((self.folder/'champions'/f'{cid}.json').exists())

    def test_failing_champion_tried_three_times(self):
        opener, _ = self.run_with_one_failing()
        self.assertEqual(opener.count(3), 3)

    def test_run_fails_at_end(self):
        _, error = self.run_with_one_failing()
        self.assert_failed_exit(error)

    def test_current_json_not_created(self):
        self.run_with_one_failing()
        self.assertFalse((self.output/'current.json').exists())

    def test_current_json_not_changed(self):
        put(self.output, {'current.json': {'release': '0.9', 'snapshot': '0.9', 'synthetic': True}})
        before = (self.output/'current.json').read_bytes()
        self.run_with_one_failing()
        self.assertEqual((self.output/'current.json').read_bytes(), before)

    def test_sync_complete_not_recorded(self):
        self.run_with_one_failing()
        self.assertNotIn('champion_sync_complete', self.manifest())

    def test_saved_files_kept_in_manifest(self):
        self.run_with_one_failing()
        files = self.manifest()['files']
        for cid in (1, 2, 4, 5, 6):
            with self.subTest(cid=cid):
                self.assertIn(f'champions/{cid}.json', files)
        self.assertNotIn('champions/3.json', files)

    def test_key_never_shown_or_saved(self):
        self.run_with_one_failing()
        self.assertNotIn(SYNTHETIC_KEY, self.text)
        for path in self.output.rglob('*'):
            if path.is_file():
                self.assertNotIn(SYNTHETIC_KEY.encode(), path.read_bytes(), path)


class TestSyncResumeSameRelease(SyncCase):
    def test_second_run_fetches_only_missing(self):
        self.run_sync(SyncOpener(self.CHAMPIONS, failing={3: http_error(503)}))
        second = SyncOpener(self.CHAMPIONS)
        error = self.run_sync(second)
        self.assertEqual(second.count(3), 1)
        for cid in (1, 2, 4, 5, 6):
            with self.subTest(cid=cid):
                self.assertEqual(second.count(cid), 0)
        self.assertIsNone(error)

    def test_second_complete_run_publishes(self):
        self.run_sync(SyncOpener(self.CHAMPIONS, failing={3: http_error(503)}))
        self.run_sync(SyncOpener(self.CHAMPIONS))
        self.assertTrue((self.output/'current.json').exists())
        self.assertTrue(self.manifest().get('champion_sync_complete'))


class TestSyncCircuitBreaker(SyncCase):
    def test_three_in_a_row_stops(self):
        opener = SyncOpener(self.CHAMPIONS, failing={c: http_error(503) for c in (2, 3, 4)})
        error = self.run_sync(opener)
        self.assert_failed_exit(error)
        self.assertFalse(opener.requested(5))
        self.assertFalse(opener.requested(6))

    def test_two_in_a_row_does_not_stop(self):
        opener = SyncOpener(self.CHAMPIONS, failing={c: http_error(503) for c in (2, 3)})
        self.run_sync(opener)
        self.assertTrue(opener.requested(6))

    def test_success_resets_the_streak(self):
        # 1,2 falham; 3 ok; 4,5 falham; 6 ok: nunca 3 seguidos -> todos requisitados.
        opener = SyncOpener(self.CHAMPIONS, failing={c: http_error(503) for c in (1, 2, 4, 5)})
        error = self.run_sync(opener)
        self.assertTrue(opener.requested(6))
        self.assert_failed_exit(error)  # houve pulados: falha no fim

    # Ids 101..122: longe do 11, que a lista de diagnóstico já pede fora da sincronização.
    MANY = list(range(101, 123))

    def test_ten_in_total_stops(self):
        failing = {c: http_error(503) for c in range(101, 121, 2)}   # 101,103,...,119: 10, nunca 3 seguidas
        opener = SyncOpener(self.MANY, failing=failing)
        error = self.run_sync(opener)
        self.assert_failed_exit(error)
        self.assertTrue(opener.requested(119))
        self.assertFalse(opener.requested(120))
        self.assertFalse(opener.requested(121))

    def test_nine_in_total_does_not_stop(self):
        failing = {c: http_error(503) for c in range(101, 119, 2)}   # 9 falhas
        opener = SyncOpener(self.MANY, failing=failing)
        self.run_sync(opener)
        self.assertTrue(opener.requested(122))


class TestSyncStopsAtOnce(SyncCase):
    def assert_stops_at(self, error_for_3=None, headers=None):
        opener = SyncOpener(self.CHAMPIONS, failing={3: error_for_3} if error_for_3 else None,
                            headers=headers)
        error = self.run_sync(opener)
        self.assert_failed_exit(error)
        self.assertFalse(opener.requested(4), 'não deveria pular e seguir')
        self.assertFalse((self.output/'current.json').exists())
        self.assertNotIn(SYNTHETIC_KEY, self.text)
        self.assertNotIn(SYNTHETIC_KEY, str(error))
        return opener

    def test_401_stops(self):
        opener = self.assert_stops_at(http_error(401))
        self.assertEqual(opener.count(3), 1)

    def test_403_stops(self):
        opener = self.assert_stops_at(http_error(403))
        self.assertEqual(opener.count(3), 1)

    def test_429_stops(self):
        opener = self.assert_stops_at(http_error(429))
        self.assertEqual(opener.count(3), 1)

    def test_timeout_stops(self):
        opener = self.assert_stops_at(TimeoutError('synthetic'))
        self.assertEqual(opener.count(3), 1)

    def test_network_error_stops(self):
        opener = self.assert_stops_at(urllib.error.URLError('synthetic'))
        self.assertEqual(opener.count(3), 1)

    def test_insufficient_credits_stops(self):
        # Resposta do campeão 2 informa 0 crédito restante: o 3 (custo 1) não pode ser pedido.
        opener = SyncOpener(self.CHAMPIONS, headers={2: {'x-credits-remaining': '0'}})
        error = self.run_sync(opener)
        self.assert_failed_exit(error)
        self.assertFalse(opener.requested(3))
        self.assertFalse(opener.requested(4))


class TestSyncTransient5xxRecovers(SyncCase):
    def test_5xx_then_success_is_not_skipped(self):
        opener = SyncOpener(self.CHAMPIONS, once={3: [http_error(503)]})
        error = self.run_sync(opener)
        self.assertIsNone(error)
        self.assertEqual(opener.count(3), 2)
        self.assertTrue((self.output/'current.json').exists())


# ================================================================ 6. daily.snapshot_collected / plan_sources

class AramggStaleCase(TempCase):
    NAME = 'daily-20261204-0300'
    CLOCK = staticmethod(lambda: datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc))
    RECHECKED = '2026-11-30T05:00:00+00:00'

    def setUp(self):
        super().setUp()
        self.workspace = self.tmp/self.NAME
        put(self.workspace, {'intake.json': {'completed': {
            'aramkit': {'patch': '16.24'}, 'opgg': {}, 'blitz': {}, 'arammayhem': {}}}})

    def snapshot(self, pointer=True, manifest=True, rechecked=True, rewritten=False):
        if pointer:
            put(self.workspace, {'research/aramgg-api/current.json':
                                 {'release': '9.9', 'snapshot': '9.9', 'champion_sync_complete': True}})
        if manifest:
            files = {'champions/1.json': {'collected_at': '2026-11-29T05:00:00+00:00'}}
            if rewritten:  # regravado por tentativa posterior: collected_at mais novo
                files['champions/2.json'] = {'collected_at': '2026-12-03T05:00:00+00:00'}
            value = {'release': '9.9', 'files': files}
            if rechecked:
                value['release_rechecked_at'] = self.RECHECKED
            put(self.workspace, {'research/aramgg-api/9.9/manifest.json': value})

    def plan(self, record=None):
        if record is not None:
            put(self.workspace, {'research/daily-sources.json': record})
        steps = {'aramgg': {'status': 'degraded'},
                 **{f'items:{s}': {'status': 'ok'} for s in ('arammayhem', 'opgg', 'lemonnation')}}
        daily.plan_sources(self.workspace, {'steps': steps}, self.NAME, self.CLOCK)
        return read_json(self.workspace/'intake.json')['stale_sources']['aramgg']


class TestAramggStaleFromSnapshot(AramggStaleCase):
    def test_last_collected_from_release_rechecked_at(self):
        self.snapshot()
        detail = self.plan()
        self.assertEqual(detail.get('last_collected'), self.RECHECKED)

    def test_release_and_origin_declared(self):
        self.snapshot()
        detail = self.plan()
        self.assertEqual(detail.get('release'), '9.9')
        self.assertEqual(detail.get('last_collected_from'), 'source_files')

    def test_rewritten_files_do_not_move_date(self):
        self.snapshot(rewritten=True)
        self.assertEqual(self.plan().get('last_collected'), self.RECHECKED)

    def test_without_rechecked_is_unknown(self):
        self.snapshot(rechecked=False)
        detail = self.plan()
        self.assertIsNone(detail.get('last_collected'))
        self.assertNotIn('last_collected_from', detail)

    def test_without_pointer_is_unknown(self):
        self.snapshot(pointer=False)
        detail = self.plan()
        self.assertIsNone(detail.get('last_collected'))
        self.assertNotIn('last_collected_from', detail)

    def test_without_manifest_is_unknown(self):
        self.snapshot(manifest=False)
        detail = self.plan()
        self.assertIsNone(detail.get('last_collected'))
        self.assertNotIn('last_collected_from', detail)

    def test_previous_record_wins(self):
        self.snapshot()
        record = {'aramgg': {'collected_at': '2026-12-01T03:00:00+00:00', 'run': 'daily-20261201-0300',
                             'reference': {'aramkit': '16.24'}}}
        detail = self.plan(record)
        self.assertEqual(detail.get('last_collected'), '2026-12-01T03:00:00+00:00')
        self.assertNotEqual(detail.get('last_collected_from'), 'source_files')


class TestSnapshotCollectedOtherSources(AramggStaleCase):
    def test_other_sources_have_no_fallback(self):
        self.snapshot()
        put(self.workspace, {'research/opgg-synthetic/manifest.json': {'release_rechecked_at': self.RECHECKED}})
        for source in ('aramkit', 'opgg', 'blitz', 'arammayhem', 'items:opgg'):
            with self.subTest(source=source):
                self.assertIsNone(daily.snapshot_collected(self.workspace, source))

    def test_aramgg_without_files_is_none(self):
        self.assertIsNone(daily.snapshot_collected(self.workspace, 'aramgg'))


if __name__ == '__main__':
    unittest.main()
