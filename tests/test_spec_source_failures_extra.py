"""Testes de especificação (continuação): fontes excluídas/stale no pipeline e no pacote,
retry das chamadas ARAMGG e limpeza do checkpoint MCP do arammayhem.

Expectativas derivadas do pedido do coordenador (lacunas do QA) e das docstrings de
tools/data/mayhem_data/retry.py e research/collect_aramgg_api.py. Fixtures sintéticas, pastas
temporárias, nada de rede, chave ARAMGG sintética. Um teste usa a base local (intake
data/intake/26.23-20261124) só para leitura, com skipUnless, e constrói em pasta temporária.
"""
import contextlib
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


if __name__ == '__main__':
    unittest.main()
