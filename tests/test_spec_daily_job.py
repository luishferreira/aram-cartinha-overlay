"""Testes de especificação do job diário de dados (tools/data/daily.py).

Expectativas derivadas do pedido (parte 3 do plano de dados diários) e de
docs/data/patch-workflow.md. Tudo offline: executor de passos sintético,
pastas temporárias, chave ARAMGG sintética. Nenhum coletor real roda.
"""
import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tools.data import daily

ROOT = Path(__file__).resolve().parents[1]
# Chave sintética no formato esperado (hx_live_ + hex). Não é uma chave real.
SYNTHETIC_KEY = 'hx_live_5e7a11c0ffee0123456789abcdef'
NAME = 'daily-20261204-0300'
CLOCK = lambda: datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)  # noqa: E731
SYNTHETIC_PATCH = '26.24'
SYNTHETIC_GENERATION = 'synthetic-generation-0001'
ITEM_SOURCES = ['arammayhem', 'opgg', 'lemonnation']
EXPECTED_ORDER = ['fetch', 'aramgg', 'conditionals', 'items:arammayhem', 'items:opgg',
                  'items:lemonnation', 'build', 'verify', 'derive', 'runtime', 'publish']


def arg_after(command, flag):
    command = [str(c) for c in command]
    if flag not in command:
        return None
    i = command.index(flag)
    return command[i + 1] if i + 1 < len(command) else None


def same_path(a, b):
    return Path(a).resolve() == Path(b).resolve()


def classify(command):
    """Identifica o passo pelo comando (sem depender de nomes internos do job)."""
    args = [str(c) for c in command]
    joined = ' '.join(args).replace('\\', '/')
    if 'collect_aramgg_api' in joined:
        return 'aramgg'
    if 'publish_data' in joined:
        return 'publish'
    if 'derive_patch_candidate' in joined:
        return 'derive'
    if 'refresh_item_references' in joined:
        found = [s for s in ITEM_SOURCES if s in args]
        return f'items:{found[0]}' if len(found) == 1 else 'items:?'
    if 'conditional' in joined:
        return 'conditionals'
    if 'pipeline.py' in joined:
        for token in ('fetch', 'build', 'verify'):
            if token in args:
                return token
    if 'runtime' in joined:
        return 'runtime'
    return 'unknown'


class SyntheticRunner:
    """Executor falso: registra chamadas, simula efeitos mínimos de fetch e publish.

    behaviors[step] pode ser um int (código de saída, sem efeitos) ou callable(command) -> int.
    """

    def __init__(self, behaviors=None, patch=SYNTHETIC_PATCH):
        self.behaviors = behaviors or {}
        self.patch = patch
        self.calls = []
        self.fetch_target_existed = []

    def steps(self):
        return [c['step'] for c in self.calls]

    def __call__(self, command, log_path, stdin_text=None):
        step = classify(command)
        self.calls.append({'step': step, 'command': [str(c) for c in command],
                           'log': Path(log_path), 'stdin': stdin_text})
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, 'a', encoding='utf8') as fh:
            fh.write(f'synthetic log for {step}\n')
        behavior = self.behaviors.get(step)
        if isinstance(behavior, int):
            return behavior
        if callable(behavior):
            return behavior(command)
        if step == 'fetch':
            workspace = Path(arg_after(command, '--workspace'))
            self.fetch_target_existed.append(workspace.exists())
            write_intake(workspace, self.patch)
        if step == 'publish':
            report = Path(arg_after(command, '--report'))
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({'ok': True, 'published': '--publish' in [str(c) for c in command],
                                          'generation': SYNTHETIC_GENERATION}), 'utf8')
        return 0


def write_intake(workspace, patch):
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    if not (workspace/'intake.json').exists():
        (workspace/'intake.json').write_text(json.dumps(
            {'completed': {'aramkit': {'patch': patch}}}), 'utf8')


class DailyJobCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-'))
        self.intakes = self.tmp/'intake'
        self.records = self.tmp/'daily-data'/'runs'
        self.intakes.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_job(self, runner, name=NAME, key=SYNTHETIC_KEY, publish=False, first=False, keep=7):
        return daily.run_job(name, key=key, publish=publish, first=first, runner=runner, clock=CLOCK,
                             intakes=self.intakes, records=self.records, keep=keep)

    def state(self, name=NAME):
        return json.loads((self.records/name/'daily.json').read_text('utf8'))

    def make_old_run(self, name, status, patch=None, published=False, intake=True, research=False):
        """Rodada diária anterior sintética (registro + intake)."""
        record = self.records/name
        record.mkdir(parents=True, exist_ok=True)
        state = {'status': status, 'steps': {}, 'published': published,
                 'baseline': str(ROOT/'data'/'pipeline')}
        if patch:
            state['patch'] = patch
        (record/'daily.json').write_text(json.dumps(state), 'utf8')
        if intake:
            ws = self.intakes/name
            ws.mkdir(parents=True, exist_ok=True)
            if patch:
                (ws/'intake.json').write_text(json.dumps({'completed': {'aramkit': {'patch': patch}}}), 'utf8')
            if research:
                (ws/'data'/'pipeline').mkdir(parents=True, exist_ok=True)
                (ws/'data'/'pipeline'/'current.json').write_text('{"run": "synthetic"}', 'utf8')


# ---------------------------------------------------------------- pastas e constantes

class TestDefaultLocations(unittest.TestCase):
    """Pedido: intake em data/intake/daily-YYYYMMDD-HHMM; registro em data/local/daily-data/runs/<nome>."""

    def test_default_intake_and_record_roots(self):
        self.assertTrue(same_path(daily.INTAKES, ROOT/'data'/'intake'))
        self.assertTrue(same_path(daily.RECORDS, ROOT/'data'/'local'/'daily-data'/'runs'))

    def test_keep_recent_is_seven(self):
        # Decisão do usuário: manter as últimas 7.
        self.assertEqual(daily.KEEP_RECENT, 7)


class TestRunUsesTwoNewFolders(DailyJobCase):
    """Pedido: o intake é criado pelo passo de coleta; o registro fica fora do intake."""

    def test_intake_does_not_exist_before_fetch(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        # pipeline.py fetch recusa pasta existente: o job não pode criá-la antes.
        self.assertEqual(runner.fetch_target_existed, [False])
        fetch = runner.calls[0]['command']
        self.assertTrue(same_path(arg_after(fetch, '--workspace'), self.intakes/NAME))

    def test_record_outside_intake_with_state_logs_and_report(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        record = self.records/NAME
        intake = self.intakes/NAME
        self.assertTrue((record/'daily.json').exists())
        self.assertFalse(record.resolve().is_relative_to(intake.resolve()))
        # Um log por passo, todos dentro do registro.
        logs = [c['log'] for c in runner.calls]
        self.assertEqual(len(set(map(str, logs))), len(EXPECTED_ORDER))
        for log in logs:
            self.assertTrue(log.resolve().is_relative_to(record.resolve()), log)
        # Relatório de publicação no registro.
        publish = [c for c in runner.calls if c['step'] == 'publish'][0]['command']
        self.assertTrue(same_path(arg_after(publish, '--report'), record/'publish.json'))


# ---------------------------------------------------------------- passos e comandos

class TestStepsInOrder(DailyJobCase):
    def test_steps_run_in_specified_order(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        steps = runner.steps()
        self.assertNotIn('unknown', steps)
        self.assertNotIn('items:?', steps)
        # Itens: um passo por fonte, em bloco entre condicionadas e build.
        self.assertEqual(steps[:3], EXPECTED_ORDER[:3])
        self.assertEqual(sorted(steps[3:6]), sorted(EXPECTED_ORDER[3:6]))
        self.assertEqual(steps[6:], EXPECTED_ORDER[6:])

    def test_fetch_public_sources_into_intake(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        fetch = runner.calls[0]['command']
        for source in ['aramkit', 'opgg', 'blitz', 'arammayhem']:
            self.assertIn(source, fetch)
        self.assertNotIn('aramgg', fetch)
        self.assertNotIn('--resume', fetch)  # intake novo

    def test_fetch_resumes_when_intake_exists(self):
        def fetch_then_fail(command):
            write_intake(arg_after(command, '--workspace'), SYNTHETIC_PATCH)
            return 1
        first = SyntheticRunner({'fetch': fetch_then_fail})
        self.run_job(first)
        second = SyntheticRunner()
        self.run_job(second)
        self.assertEqual(second.calls[0]['step'], 'fetch')
        self.assertIn('--resume', second.calls[0]['command'])

    def test_aramgg_command(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        cmd = [c for c in runner.calls if c['step'] == 'aramgg'][0]['command']
        self.assertTrue(any(a.replace('\\', '/').endswith('research/collect_aramgg_api.py') for a in cmd))
        self.assertIn('--key-stdin', cmd)
        self.assertIn('--sync-champions', cmd)
        self.assertTrue(same_path(arg_after(cmd, '--output'), self.intakes/NAME/'research'/'aramgg-api'))

    def test_intake_steps_target_the_intake(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        intake = str((self.intakes/NAME).resolve())
        for call in runner.calls:
            if call['step'] in ('conditionals', 'items:arammayhem', 'items:opgg', 'items:lemonnation', 'derive'):
                resolved = [str(Path(a).resolve()) for a in call['command'] if ('/' in a or '\\' in a)]
                self.assertIn(intake, resolved, call['step'])

    def test_build_and_verify_inside_intake(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        by_step = {c['step']: c['command'] for c in runner.calls}
        build = by_step['build']
        self.assertTrue(same_path(arg_after(build, '--output'), self.intakes/NAME/'data'/'pipeline'))
        self.assertTrue(same_path(arg_after(build, '--input-root'), self.intakes/NAME))
        self.assertIsNotNone(arg_after(build, '--baseline-output'))
        # --output vem antes do subcomando build.
        self.assertLess(build.index('--output'), build.index('build'))
        verify = by_step['verify']
        self.assertTrue(same_path(arg_after(verify, '--output'), self.intakes/NAME/'data'/'pipeline'))

    def test_publish_flags_only_when_requested(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        cmd = [c for c in runner.calls if c['step'] == 'publish'][0]['command']
        self.assertTrue(same_path(arg_after(cmd, '--runtime'), self.intakes/NAME/'data'/'runtime'))
        self.assertNotIn('--publish', cmd)
        self.assertNotIn('--first', cmd)

    def test_publish_and_first_forwarded(self):
        runner = SyntheticRunner()
        self.run_job(runner, publish=True, first=True)
        cmd = [c for c in runner.calls if c['step'] == 'publish'][0]['command']
        self.assertIn('--publish', cmd)
        self.assertIn('--first', cmd)

    def test_publish_without_first(self):
        runner = SyntheticRunner()
        self.run_job(runner, publish=True)
        cmd = [c for c in runner.calls if c['step'] == 'publish'][0]['command']
        self.assertIn('--publish', cmd)
        self.assertNotIn('--first', cmd)

    def test_no_command_targets_project_active_data(self):
        # Única referência permitida a data/ do projeto: a baseline (só leitura) do build.
        runner = SyntheticRunner()
        self.run_job(runner)
        project_data = (ROOT/'data').resolve()
        build = [c for c in runner.calls if c['step'] == 'build'][0]['command']
        allowed = Path(arg_after(build, '--baseline-output')).resolve()
        for call in runner.calls:
            for arg in call['command']:
                if '/' not in arg and '\\' not in arg:
                    continue
                path = Path(arg) if Path(arg).is_absolute() else ROOT/arg
                path = path.resolve()
                if path.is_relative_to(project_data):
                    self.assertEqual(path, allowed, f'{call["step"]}: {arg}')


class TestRunStepFromProjectRoot(unittest.TestCase):
    """Pedido: passos rodam como comandos a partir da raiz do projeto; saída no log do passo."""

    def test_run_step_cwd_is_root_and_stdin_forwarded(self):
        tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-step-'))
        try:
            log = tmp/'logs'/'synthetic.log'
            log.parent.mkdir(parents=True)
            code = daily.run_step(
                [sys.executable, '-c',
                 'import os,sys; print("CWD=" + os.getcwd()); print("IN=" + sys.stdin.read().strip())'],
                log, 'synthetic-stdin-text')
            self.assertEqual(code, 0)
            text = log.read_text('utf8', errors='replace')
            cwd = text.split('CWD=', 1)[1].splitlines()[0]
            self.assertTrue(same_path(cwd, ROOT))
            self.assertIn('IN=synthetic-stdin-text', text)
            self.assertNotIn(SYNTHETIC_KEY, text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_run_step_returns_nonzero_exit(self):
        tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-step-'))
        try:
            log = tmp/'logs'/'synthetic.log'
            log.parent.mkdir(parents=True)
            code = daily.run_step([sys.executable, '-c', 'import sys; sys.exit(3)'], log, '')
            self.assertEqual(code, 3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- chave ARAMGG

class TestAramggKeyHandling(DailyJobCase):
    def test_key_only_on_aramgg_stdin(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        for call in runner.calls:
            self.assertFalse(any(SYNTHETIC_KEY in a for a in call['command']), call['step'])
            if call['step'] == 'aramgg':
                self.assertIsNotNone(call['stdin'])
                self.assertEqual(call['stdin'].strip(), SYNTHETIC_KEY)
            else:
                self.assertFalse(call['stdin'], f'{call["step"]} recebeu entrada')

    def test_key_absent_from_state_and_logs(self):
        runner = SyntheticRunner()
        self.run_job(runner)
        for base in (self.records, self.intakes):
            for path in base.rglob('*'):
                if path.is_file():
                    self.assertNotIn(SYNTHETIC_KEY, path.read_text('utf8', errors='replace'), path)

    def test_key_absent_from_state_on_failure(self):
        runner = SyntheticRunner({'aramgg': 1})
        self.run_job(runner)
        for path in self.records.rglob('*'):
            if path.is_file():
                self.assertNotIn(SYNTHETIC_KEY, path.read_text('utf8', errors='replace'), path)

    def test_without_key_aramgg_does_not_run(self):
        runner = SyntheticRunner()
        stopped = False
        state = None
        try:
            state = self.run_job(runner, key=None)
        except SystemExit as exc:
            stopped = True
            msg = str(exc.code).lower()
            self.assertTrue('key' in msg or 'chave' in msg, msg)
        steps = runner.steps()
        self.assertNotIn('aramgg', steps)
        for later in EXPECTED_ORDER[2:]:
            self.assertNotIn(later, steps)
        if not stopped:
            self.assertNotEqual(state['status'], 'complete')

    def test_without_key_resume_continues_when_aramgg_ok(self):
        first = SyntheticRunner({'conditionals': 1})
        self.run_job(first)
        self.assertEqual(self.state()['status'], 'failed')
        second = SyntheticRunner()
        state = self.run_job(second, key=None)
        self.assertNotIn('aramgg', second.steps())
        self.assertEqual(second.steps()[0], 'conditionals')
        self.assertEqual(state['status'], 'complete')


# ---------------------------------------------------------------- baseline

class TestBaseline(DailyJobCase):
    def baseline_used(self, runner):
        build = [c for c in runner.calls if c['step'] == 'build'][0]['command']
        return arg_after(build, '--baseline-output')

    def test_project_research_when_no_published_daily(self):
        self.make_old_run('daily-20261201-0300', 'complete', patch='26.24', published=False, research=True)
        runner = SyntheticRunner()
        self.run_job(runner)
        self.assertTrue(same_path(self.baseline_used(runner), ROOT/'data'/'pipeline'))

    def test_newest_published_daily_that_still_exists(self):
        # 01 publicada e existente; 02 publicada mas intake apagado; 03 não publicada.
        self.make_old_run('daily-20261201-0300', 'complete', patch='26.24', published=True, research=True)
        self.make_old_run('daily-20261202-0300', 'complete', patch='26.24', published=True, intake=False)
        self.make_old_run('daily-20261203-0300', 'complete', patch='26.24', published=False, research=True)
        runner = SyntheticRunner()
        self.run_job(runner)
        self.assertTrue(same_path(self.baseline_used(runner),
                                  self.intakes/'daily-20261201-0300'/'data'/'pipeline'))

    def test_baseline_fixed_on_resume(self):
        runner = SyntheticRunner({'fetch': 1})
        self.run_job(runner)
        # Entre as tentativas, aparece uma rodada publicada: a baseline da rodada não muda.
        self.make_old_run('daily-20261203-0300', 'complete', patch='26.24', published=True, research=True)
        second = SyntheticRunner()
        self.run_job(second)
        self.assertTrue(same_path(self.baseline_used(second), ROOT/'data'/'pipeline'))


# ---------------------------------------------------------------- falha e retomada

class TestFailureAndResume(DailyJobCase):
    def test_failed_step_stops_job(self):
        runner = SyntheticRunner({'derive': 2})
        state = self.run_job(runner)
        self.assertEqual(runner.steps()[-1], 'derive')
        self.assertNotIn('runtime', runner.steps())
        self.assertNotIn('publish', runner.steps())
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'derive')
        saved = self.state()
        self.assertEqual(saved['status'], 'failed')
        self.assertEqual(saved.get('failed_step'), 'derive')

    def test_resume_skips_ok_steps(self):
        self.run_job(SyntheticRunner({'derive': 1}))
        second = SyntheticRunner()
        state = self.run_job(second)
        self.assertEqual(second.steps(), ['derive', 'runtime', 'publish'])
        self.assertEqual(state['status'], 'complete')

    def test_publish_checks_failed_is_final_state(self):
        def checks_fail(command):
            Path(arg_after(command, '--report')).write_text(json.dumps({'ok': False, 'published': False}), 'utf8')
            return 1
        state = self.run_job(SyntheticRunner({'publish': checks_fail}), publish=True)
        self.assertEqual(state['status'], 'checks_failed')
        self.assertEqual(self.state()['status'], 'checks_failed')

    def test_publish_command_error_without_report_is_failed(self):
        state = self.run_job(SyntheticRunner({'publish': 1}), publish=True)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state.get('failed_step'), 'publish')
        # Retomável: só a publicação roda de novo.
        second = SyntheticRunner()
        state = self.run_job(second, publish=True)
        self.assertEqual(second.steps(), ['publish'])
        self.assertEqual(state['status'], 'complete')

    def test_stale_failed_report_not_taken_as_current(self):
        self.run_job(SyntheticRunner({'publish': 1}), publish=True)
        # Sobra sintética de uma tentativa anterior com checks reprovados.
        (self.records/NAME/'publish.json').write_text(json.dumps({'ok': False, 'published': False}), 'utf8')
        state = self.run_job(SyntheticRunner({'publish': 1}), publish=True)
        # A tentativa atual falhou sem relatório (rede/API): retomável, não checks_failed.
        self.assertEqual(state['status'], 'failed')

    def test_stale_ok_report_not_taken_as_current(self):
        self.run_job(SyntheticRunner({'publish': 1}), publish=True)
        (self.records/NAME/'publish.json').write_text(
            json.dumps({'ok': True, 'published': True, 'generation': 'stale-synthetic'}), 'utf8')
        state = self.run_job(SyntheticRunner({'publish': 1}), publish=True)
        self.assertEqual(state['status'], 'failed')
        self.assertFalse(state.get('published'))


class TestCompleteState(DailyJobCase):
    def test_complete_records_published_generation_patch(self):
        state = self.run_job(SyntheticRunner(), publish=True)
        for s in (state, self.state()):
            self.assertEqual(s['status'], 'complete')
            self.assertIs(s.get('published'), True)
            self.assertEqual(s.get('generation'), SYNTHETIC_GENERATION)
            self.assertEqual(s.get('patch'), SYNTHETIC_PATCH)

    def test_complete_without_publish_is_not_published(self):
        state = self.run_job(SyntheticRunner())
        self.assertEqual(state['status'], 'complete')
        self.assertFalse(state.get('published'))


# ---------------------------------------------------------------- retenção

class TestRetention(DailyJobCase):
    """Mantém 7 mais recentes + completa mais recente de cada patch + atual + baseline."""

    def build_history(self):
        self.make_old_run('daily-20261118-0300', 'complete', patch='26.22')   # mais antiga de 26.22 -> apaga
        self.make_old_run('daily-20261119-0300', 'failed')                    # -> apaga
        self.make_old_run('daily-20261120-0300', 'complete', patch='26.22')   # completa mais recente de 26.22
        self.make_old_run('daily-20261121-0300', 'complete', patch='26.23')   # 26.23 tem a 25 -> apaga
        self.make_old_run('daily-20261122-0300', 'complete', patch='26.23', published=True,
                          research=True)                                      # baseline
        self.make_old_run('daily-20261123-0300', 'failed')                    # limítrofe: não afirmado
        for day in range(24, 30):
            status = 'complete' if day in (25, 26) else 'failed'
            patch = {25: '26.23', 26: '26.24'}.get(day)
            self.make_old_run(f'daily-202611{day}-0300', status, patch=patch)
        # Intakes manuais (fora do padrão) nunca são tocados.
        for manual in ('26.23-20261124', 'daily-manual', '26.22'):
            (self.intakes/manual).mkdir()
            (self.intakes/manual/'synthetic.txt').write_text('manual', 'utf8')

    def assert_gone(self, name):
        self.assertFalse((self.intakes/name).exists(), f'intake {name}')
        self.assertFalse((self.records/name).exists(), f'registro {name}')

    def assert_kept(self, name):
        self.assertTrue((self.records/name).exists(), f'registro {name}')

    def check(self):
        for name in ('daily-20261118-0300', 'daily-20261119-0300', 'daily-20261121-0300'):
            self.assert_gone(name)
        for name in ('daily-20261120-0300', 'daily-20261122-0300', NAME,
                     *[f'daily-202611{d}-0300' for d in range(24, 30)]):
            self.assert_kept(name)
        self.assertTrue((self.intakes/'daily-20261122-0300'/'data'/'pipeline'/'current.json').exists())
        self.assertTrue((self.intakes/NAME).exists())
        for manual in ('26.23-20261124', 'daily-manual', '26.22'):
            self.assertTrue((self.intakes/manual/'synthetic.txt').exists(), manual)

    def test_retention_after_complete_run(self):
        self.build_history()
        runner = SyntheticRunner()
        self.run_job(runner)
        build = [c for c in runner.calls if c['step'] == 'build'][0]['command']
        self.assertTrue(same_path(arg_after(build, '--baseline-output'),
                                  self.intakes/'daily-20261122-0300'/'data'/'pipeline'))
        self.check()

    def test_retention_after_failed_run(self):
        self.build_history()
        self.run_job(SyntheticRunner({'build': 1}))
        self.assertEqual(self.state()['status'], 'failed')
        self.check()

    def test_retention_after_checks_failed_run(self):
        self.build_history()

        def checks_fail(command):
            Path(arg_after(command, '--report')).write_text(json.dumps({'ok': False}), 'utf8')
            return 1
        self.run_job(SyntheticRunner({'publish': checks_fail}))
        self.assertEqual(self.state()['status'], 'checks_failed')
        self.check()

    def test_current_run_protected_even_if_older_than_recent_seven(self):
        for day in range(24, 32):
            self.make_old_run(f'daily-202611{day:02d}-0300' if day <= 30 else f'daily-202612{day - 30:02d}-0300',
                              'failed')
        old = 'daily-20261101-0300'
        self.run_job(SyntheticRunner(), name=old)
        self.assertTrue((self.records/old).exists())
        self.assertTrue((self.intakes/old).exists())
        # 9 rodadas no total, nenhuma completa além da atual, sem baseline diária: 1 sai.
        self.assertFalse((self.records/'daily-20261124-0300').exists())


# ---------------------------------------------------------------- CLI

class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-cli-'))
        self.state_dir = self.tmp/'daily-data'
        self.records = self.state_dir/'runs'
        self.intakes = self.tmp/'intake'
        self.records.mkdir(parents=True)
        self.intakes.mkdir(parents=True)
        patches = [mock.patch.object(daily, 'STATE', self.state_dir),
                   mock.patch.object(daily, 'RECORDS', self.records),
                   mock.patch.object(daily, 'INTAKES', self.intakes),
                   # daily_runs() tem RECORDS como default ligado na definição; isola no temporário.
                   mock.patch.object(daily, 'daily_runs',
                                     (lambda real: lambda records=None: real(records or self.records))(
                                         daily.daily_runs)),
                   mock.patch.object(daily, 'now_utc',
                                     lambda: datetime(2026, 12, 4, 3, 7, tzinfo=timezone.utc))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call_main(self, argv, stdin_text=''):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'argv', ['daily', *argv]), \
                mock.patch.object(sys, 'stdin', io.StringIO(stdin_text)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = daily.main()
            except SystemExit as exc:
                if isinstance(exc.code, str):
                    err.write(exc.code)
                    code = 1
                else:
                    code = exc.code or 0
        return code, out.getvalue(), err.getvalue()

    def fake_job(self, status='complete'):
        return mock.MagicMock(return_value={'status': status, 'published': False, 'generation': 'g',
                                            'patch': SYNTHETIC_PATCH, 'retention_removed': [],
                                            'steps': {}})

    @staticmethod
    def called_key(job):
        call = job.call_args
        return call.kwargs.get('key', call.args[1] if len(call.args) > 1 else None)

    @staticmethod
    def called_name(job):
        call = job.call_args
        return call.kwargs.get('name', call.args[0] if call.args else None)


class TestCli(CliCase):
    def test_key_from_stdin_reaches_job_and_not_output(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, out, err = self.call_main(['--aramgg-key-stdin'], SYNTHETIC_KEY + '\n')
        self.assertEqual(code, 0)
        self.assertEqual(self.called_key(job), SYNTHETIC_KEY)
        self.assertEqual(self.called_name(job), 'daily-20261204-0307')  # UTC
        self.assertNotIn(SYNTHETIC_KEY, out + err)

    def test_key_from_hidden_prompt(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job), \
                mock.patch('getpass.getpass', return_value=SYNTHETIC_KEY) as prompt:
            code, out, err = self.call_main(['--aramgg-key-prompt'])
        self.assertEqual(code, 0)
        self.assertTrue(prompt.called)
        self.assertEqual(self.called_key(job), SYNTHETIC_KEY)
        self.assertNotIn(SYNTHETIC_KEY, out + err)

    def test_invalid_key_aborts_without_showing_it(self):
        bad = 'synthetic-not-a-key-ZZZ999'
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, out, err = self.call_main(['--aramgg-key-stdin'], bad + '\n')
        self.assertNotEqual(code, 0)
        self.assertFalse(job.called)
        self.assertNotIn(bad, out + err)

    def test_missing_key_stops_with_message(self):
        runner = SyntheticRunner()
        real = daily.run_job

        def delegate(name, key=None, publish=False, first=False, **kw):
            return real(name, key=key, publish=publish, first=first, runner=runner, clock=CLOCK,
                        intakes=self.intakes, records=self.records, keep=7)
        with mock.patch.object(daily, 'run_job', side_effect=delegate):
            code, out, err = self.call_main([])
        self.assertNotEqual(code, 0)
        self.assertNotIn('aramgg', runner.steps())
        text = (out + err).lower()
        self.assertTrue('key' in text or 'chave' in text, text)

    def test_exit_nonzero_unless_complete(self):
        for status in ('failed', 'checks_failed'):
            with self.subTest(status=status):
                with mock.patch.object(daily, 'run_job', self.fake_job(status)):
                    code, _, _ = self.call_main(['--aramgg-key-stdin'], SYNTHETIC_KEY)
                self.assertNotEqual(code, 0)
                shutil.rmtree(self.records, ignore_errors=True)
                self.records.mkdir(parents=True)

    def test_publish_and_first_forwarded_to_job(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            self.call_main(['--aramgg-key-stdin', '--publish', '--first'], SYNTHETIC_KEY)
        call = job.call_args
        publish = call.kwargs.get('publish', call.args[2] if len(call.args) > 2 else None)
        first = call.kwargs.get('first', call.args[3] if len(call.args) > 3 else None)
        self.assertIs(publish, True)
        self.assertIs(first, True)

    def test_resume_picks_newest_unfinished(self):
        for name, status in [('daily-20261201-0300', 'failed'), ('daily-20261202-0300', 'running'),
                             ('daily-20261203-0300', 'complete'), ('daily-20261130-0300', 'failed')]:
            (self.records/name).mkdir()
            (self.records/name/'daily.json').write_text(
                json.dumps({'status': status, 'steps': {'aramgg': {'status': 'ok'}}}), 'utf8')
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code, _, _ = self.call_main(['--resume', '--aramgg-key-stdin'], SYNTHETIC_KEY)
        self.assertEqual(code, 0)
        self.assertEqual(self.called_name(job), 'daily-20261202-0300')

    def test_lock_blocks_second_execution(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock = self.state_dir/'lock'
        held = daily.acquire_lock(lock)
        try:
            job = self.fake_job()
            with mock.patch.object(daily, 'run_job', job):
                code, _, _ = self.call_main(['--aramgg-key-stdin'], SYNTHETIC_KEY)
            self.assertNotEqual(code, 0)
            self.assertFalse(job.called)
        finally:
            with contextlib.suppress(Exception):
                held.close()
            with contextlib.suppress(Exception):
                lock.unlink()

    def test_lock_released_after_run(self):
        job = self.fake_job()
        with mock.patch.object(daily, 'run_job', job):
            code1, _, _ = self.call_main(['--aramgg-key-stdin'], SYNTHETIC_KEY)
        with mock.patch.object(daily, 'now_utc', lambda: datetime(2026, 12, 4, 3, 8, tzinfo=timezone.utc)), \
                mock.patch.object(daily, 'run_job', job):
            code2, _, _ = self.call_main(['--aramgg-key-stdin'], SYNTHETIC_KEY)
        self.assertEqual((code1, code2), (0, 0))
        self.assertEqual(job.call_count, 2)


# ---------------------------------------------------------------- ambiente dos passos (parte 4)

SECRET_NAMES = ('ARAMGG_API_KEY', 'DATA_STATE_TOKEN', 'GITHUB_TOKEN', 'GH_TOKEN')
SYNTHETIC_SECRETS = {name: f'synthetic-{name.lower()}-value' for name in SECRET_NAMES}


class TestStepEnvironment(unittest.TestCase):
    """Pedido (parte 4): nenhum passo herda segredos; só publish_data recebe GITHUB_TOKEN."""

    def commands(self):
        tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-env-'))
        self.addCleanup(shutil.rmtree, tmp, True)
        workspace, base, record = tmp/'intake'/NAME, tmp/'base', tmp/'record'
        return {step: daily.step_command(step, workspace, base, True, False, record) for step in daily.STEPS}

    def env(self, command, **extra):
        values = {**SYNTHETIC_SECRETS, 'SYNTHETIC_KEEP_ME': 'kept', **extra}
        with mock.patch.dict(os.environ, values):
            return daily.step_environment(command)

    def test_non_publish_steps_inherit_no_secret(self):
        for step, command in self.commands().items():
            if classify(command) == 'publish':
                continue
            with self.subTest(step=step):
                env = self.env(command)
                for name in SECRET_NAMES:
                    self.assertNotIn(name, env)
                for value in SYNTHETIC_SECRETS.values():
                    self.assertNotIn(value, env.values())

    def test_publish_step_gets_only_github_token(self):
        publish = [c for c in self.commands().values() if classify(c) == 'publish']
        self.assertEqual(len(publish), 1)
        env = self.env(publish[0])
        self.assertEqual(env.get('GITHUB_TOKEN'), SYNTHETIC_SECRETS['GITHUB_TOKEN'])
        for name in ('ARAMGG_API_KEY', 'DATA_STATE_TOKEN', 'GH_TOKEN'):
            self.assertNotIn(name, env)

    def test_publish_step_without_github_token(self):
        publish = [c for c in self.commands().values() if classify(c) == 'publish'][0]
        values = {k: v for k, v in SYNTHETIC_SECRETS.items() if k != 'GITHUB_TOKEN'}
        clean = {k: v for k, v in os.environ.items() if k != 'GITHUB_TOKEN'}
        with mock.patch.dict(os.environ, {**clean, **values}, clear=True):
            env = daily.step_environment(publish)
        self.assertNotIn('GITHUB_TOKEN', env)
        for name in SECRET_NAMES:
            self.assertNotIn(name, env)

    def test_publish_module_command_directly(self):
        command = [sys.executable, '-m', 'tools.release.publish_data', '--runtime', 'synthetic']
        env = self.env(command)
        self.assertEqual(env.get('GITHUB_TOKEN'), SYNTHETIC_SECRETS['GITHUB_TOKEN'])
        self.assertNotIn('DATA_STATE_TOKEN', env)

    def test_other_variables_pass_with_utf8(self):
        for step, command in self.commands().items():
            with self.subTest(step=step):
                env = self.env(command, PYTHONIOENCODING='latin-1')
                self.assertEqual(env.get('SYNTHETIC_KEEP_ME'), 'kept')
                self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')
                self.assertEqual(env.get('PATH'), os.environ.get('PATH'))

    def test_run_step_child_does_not_see_secrets(self):
        tmp = Path(tempfile.mkdtemp(prefix='synthetic-daily-env-'))
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp/'synthetic.log'
        script = ('import os; print("SEEN=" + ",".join(n for n in %r if os.environ.get(n)))'
                  % (SECRET_NAMES,))
        with mock.patch.dict(os.environ, SYNTHETIC_SECRETS):
            code = daily.run_step([sys.executable, '-c', script], log, '')
        self.assertEqual(code, 0)
        text = log.read_text('utf8', errors='replace')
        seen = [line for line in text.splitlines() if line.startswith('SEEN=')]
        self.assertEqual(seen, ['SEEN='])
        for value in SYNTHETIC_SECRETS.values():
            self.assertNotIn(value, text)


if __name__ == '__main__':
    unittest.main()
