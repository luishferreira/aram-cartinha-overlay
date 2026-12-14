"""Testes de especificação: aceite manual de queda de uma fonte na publicação de Arena.

Fonte das expectativas:
- pedido do coordenador (accept_drop em publish.gates/run, daily.run/resume/main e workflow);
- docs/arena/design.md, "Publicação": queda >10% de linhas ou campeões perdidos bloqueia; patch
  da fonte avançando relaxa e registra `relaxed`; "Amostra recomeçada no mesmo patch: o gate
  bloqueia até um dispatch manual com `accept_drop`. Só quedas de linhas e de campeões daquela
  fonte passam, registradas como `relaxed` quando o check teria falhado."
- docs/arena/design.md, "Operação manual": `accept_drop: <fonte>` (CLI `--accept-drop`), vale para
  os pacotes daquela execução (schema 1 e 2), não persiste; o agendado nunca usa.

Resumos de pacote sintéticos (mesmo formato de publish.summary), steps falsos no job diário,
nenhuma rede e nenhuma publicação real.
"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools.arena import daily, publish

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github' / 'workflows' / 'arena-data-daily.yml'
SOURCES = ('opgg', 'blitz', 'arenasweats')
CHAMPS = [f'arena-champion:game:{i}' for i in range(1, 11)]


def synthetic_summary(schema=2, created='2026-12-11T11:00:00+00:00', patch='16.24'):
    items = None
    if schema >= 2:
        items = {'rows': {s: 100 for s in SOURCES},
                 'champions': {s: list(CHAMPS) for s in SOURCES},
                 'distinct': {s: 100 for s in SOURCES},
                 'outside_catalog': {}}
    return {'generation': 'synthetic-' + created[:10], 'created_at': created, 'schema': schema,
            'content': 'synthetic-content-' + created, 'rows': {s: 100 for s in SOURCES},
            'champions': {s: list(CHAMPS) for s in SOURCES},
            'augments': [f'arena-augment:game:{i}' for i in range(1, 21)],
            'patches': {s: {patch: {'synthetic': True}} for s in SOURCES}, 'items': items}


class GateCase(unittest.TestCase):
    def setUp(self):
        self.previous = synthetic_summary()
        self.candidate = synthetic_summary(created='2026-12-12T11:00:00+00:00')

    def gates(self, accept_drop=()):
        return publish.gates(self.candidate, self.previous, False, accept_drop)

    def by_name(self, checks, name):
        found = [c for c in checks if c['check'] == name]
        self.assertEqual(1, len(found), f'esperado um check {name!r}: {[c["check"] for c in checks]}')
        return found[0]

    def all_ok(self, checks):
        return all(c['ok'] for c in checks)


class BaselineSyntheticSummariesPass(GateCase):
    def test_identical_newer_candidate_passes(self):
        self.assertTrue(self.all_ok(self.gates()), self.gates())


# ---------------------------------------------------------------------------------------------
# accept_drop relaxa só linhas/campeões da fonte escolhida
# ---------------------------------------------------------------------------------------------

class AcceptDropRelaxesRowsOfChosenSource(GateCase):
    def setUp(self):
        super().setUp()
        self.candidate['rows']['blitz'] = 33   # mesmo patch, 67% das linhas sumiram (Blitz 12/12)

    def test_blocks_without_accept(self):
        self.assertFalse(self.by_name(self.gates(), 'source_rows:blitz')['ok'])

    def test_passes_with_accept(self):
        self.assertTrue(self.by_name(self.gates(('blitz',)), 'source_rows:blitz')['ok'])

    def test_records_relaxed(self):
        self.assertIn('relaxed', self.by_name(self.gates(('blitz',)), 'source_rows:blitz')['detail'])

    def test_whole_pack_passes(self):
        checks = self.gates(('blitz',))
        self.assertTrue(self.all_ok(checks), checks)


class AcceptDropRelaxesLostChampionsOfChosenSource(GateCase):
    def setUp(self):
        super().setUp()
        self.candidate['champions']['opgg'] = CHAMPS[:6]

    def test_blocks_without_accept(self):
        self.assertFalse(self.by_name(self.gates(), 'no_champion_lost:opgg')['ok'])

    def test_passes_and_records_relaxed(self):
        check = self.by_name(self.gates(('opgg',)), 'no_champion_lost:opgg')
        self.assertTrue(check['ok'])
        self.assertIn('relaxed', check['detail'])


class AcceptDropRelaxesItemRowsOfChosenSource(GateCase):
    def setUp(self):
        super().setUp()
        self.candidate['items']['rows']['arenasweats'] = 50

    def test_blocks_without_accept(self):
        self.assertFalse(self.by_name(self.gates(), 'item_rows:arenasweats')['ok'])

    def test_passes_and_records_relaxed(self):
        check = self.by_name(self.gates(('arenasweats',)), 'item_rows:arenasweats')
        self.assertTrue(check['ok'])
        self.assertIn('relaxed', check['detail'])


class AcceptDropRelaxesLostItemChampionsOfChosenSource(GateCase):
    def setUp(self):
        super().setUp()
        self.candidate['items']['champions']['blitz'] = CHAMPS[1:]

    def test_blocks_without_accept(self):
        self.assertFalse(self.by_name(self.gates(), 'no_champion_lost_items:blitz')['ok'])

    def test_passes_and_records_relaxed(self):
        check = self.by_name(self.gates(('blitz',)), 'no_champion_lost_items:blitz')
        self.assertTrue(check['ok'])
        self.assertIn('relaxed', check['detail'])


class RelaxedOnlyWhenCheckWouldHaveFailed(GateCase):
    DROP_CHECKS = ('source_rows', 'no_champion_lost', 'item_rows', 'no_champion_lost_items')

    def test_no_drop_records_no_relaxed(self):
        checks = self.gates(('blitz',))
        for name in self.DROP_CHECKS:
            self.assertNotIn('relaxed', self.by_name(checks, f'{name}:blitz')['detail'], name)

    def test_small_drop_within_limit_records_no_relaxed(self):
        self.candidate['rows']['blitz'] = 95           # 5% <= 10%: passaria sem aceite
        self.candidate['items']['rows']['blitz'] = 90  # 10% exato: passaria sem aceite
        checks = self.gates(('blitz',))
        for name in ('source_rows:blitz', 'item_rows:blitz'):
            check = self.by_name(checks, name)
            self.assertTrue(check['ok'])
            self.assertNotIn('relaxed', check['detail'], name)

    def test_only_failing_check_of_source_is_relaxed(self):
        self.candidate['rows']['blitz'] = 33   # só linhas caem; campeões e itens intactos
        checks = self.gates(('blitz',))
        self.assertIn('relaxed', self.by_name(checks, 'source_rows:blitz')['detail'])
        for name in ('no_champion_lost:blitz', 'item_rows:blitz', 'no_champion_lost_items:blitz'):
            self.assertNotIn('relaxed', self.by_name(checks, name)['detail'], name)


class AcceptDropDoesNotCoverOtherSources(GateCase):
    def test_other_source_row_drop_still_blocks(self):
        self.candidate['rows']['opgg'] = 33
        checks = self.gates(('blitz',))
        self.assertFalse(self.by_name(checks, 'source_rows:opgg')['ok'])
        self.assertFalse(self.all_ok(checks))

    def test_other_source_lost_champion_still_blocks(self):
        self.candidate['champions']['arenasweats'] = CHAMPS[:-1]
        self.assertFalse(self.by_name(self.gates(('blitz',)), 'no_champion_lost:arenasweats')['ok'])

    def test_other_source_item_drop_still_blocks(self):
        self.candidate['items']['rows']['opgg'] = 50
        self.assertFalse(self.by_name(self.gates(('blitz',)), 'item_rows:opgg')['ok'])

    def test_other_source_lost_item_champion_still_blocks(self):
        self.candidate['items']['champions']['opgg'] = CHAMPS[:-1]
        self.assertFalse(self.by_name(self.gates(('blitz',)), 'no_champion_lost_items:opgg')['ok'])

    def test_accepted_and_other_source_both_dropping_blocks(self):
        self.candidate['rows']['blitz'] = 33
        self.candidate['rows']['opgg'] = 33
        checks = self.gates(('blitz',))
        self.assertTrue(self.by_name(checks, 'source_rows:blitz')['ok'])
        self.assertFalse(self.all_ok(checks))


# ---------------------------------------------------------------------------------------------
# Checks que continuam valendo com accept_drop: mesmo resultado com e sem o aceite, e bloqueiam
# ---------------------------------------------------------------------------------------------

class OtherChecksStillHold(GateCase):
    def assert_still_blocks(self, name, source='blitz'):
        without = self.by_name(self.gates(), name)
        accepted_checks = self.gates((source,))
        accepted = self.by_name(accepted_checks, name)
        self.assertFalse(without['ok'], f'pré-condição: {name} deveria falhar sem aceite')
        self.assertFalse(accepted['ok'], f'{name} não pode ser relaxado por accept_drop')
        self.assertNotIn('relaxed', accepted['detail'] if isinstance(accepted['detail'], dict) else {})
        self.assertFalse(self.all_ok(accepted_checks))

    def test_sources_present(self):
        self.candidate['rows']['blitz'] = 0   # fonte sumiu (queda de 100%) -> ausência, não queda
        self.assert_still_blocks('sources_present')

    def test_item_sources_present(self):
        self.candidate['items']['rows']['blitz'] = 0
        self.assert_still_blocks('item_sources_present')

    def test_source_not_older(self):
        self.candidate['patches']['blitz'] = {'16.23': {'synthetic': True}}
        self.assert_still_blocks('source_not_older:blitz')

    def test_items_in_catalog(self):
        # 50 de 100 itens distintos fora do catálogo (> 10%)
        self.candidate['items']['outside_catalog'] = {'blitz': 50}
        self.assert_still_blocks('items_in_catalog:blitz')

    def test_augments_not_dropping(self):
        self.candidate['augments'] = self.previous['augments'][10:]   # 50% das cartas somem
        self.assert_still_blocks('augments_not_dropping')

    def test_newer_than_published(self):
        self.candidate['created_at'] = self.previous['created_at']
        self.assert_still_blocks('newer_than_published')


class FirstItemsUnchangedByAcceptDrop(GateCase):
    def setUp(self):
        super().setUp()
        self.previous = synthetic_summary(schema=1)   # nada de esquema 2 publicado ainda

    def test_first_items_recorded_with_accept(self):
        names = [c['check'] for c in self.gates(('blitz',))]
        self.assertIn('first_items', names)

    def test_first_items_same_result_with_and_without_accept(self):
        self.assertEqual(self.by_name(self.gates(), 'first_items'),
                         self.by_name(self.gates(('blitz',)), 'first_items'))


# ---------------------------------------------------------------------------------------------
# Sem accept_drop: comportamento anterior
# ---------------------------------------------------------------------------------------------

class WithoutAcceptDropPreviousBehaviour(GateCase):
    def test_more_than_ten_percent_rows_blocks(self):
        self.candidate['rows']['blitz'] = 89   # 11%
        self.assertFalse(self.all_ok(self.gates()))

    def test_exactly_ten_percent_rows_passes(self):
        self.candidate['rows']['blitz'] = 90   # 10% não é "mais de 10%"
        self.assertTrue(self.all_ok(self.gates()))

    def test_more_than_ten_percent_item_rows_blocks(self):
        self.candidate['items']['rows']['blitz'] = 89
        self.assertFalse(self.all_ok(self.gates()))

    def test_lost_champion_blocks(self):
        self.candidate['champions']['blitz'] = CHAMPS[:-1]
        self.assertFalse(self.all_ok(self.gates()))

    def test_patch_advance_relaxes_drop_with_reason(self):
        self.candidate['patches']['opgg'] = {'16.25': {'synthetic': True}}
        self.candidate['rows']['opgg'] = 30
        self.candidate['champions']['opgg'] = CHAMPS[:3]
        checks = self.gates()
        self.assertTrue(self.all_ok(checks), checks)
        for name in ('source_rows:opgg', 'no_champion_lost:opgg'):
            self.assertEqual('source patch advanced', self.by_name(checks, name)['detail'].get('relaxed'), name)

    def test_patch_advance_relaxes_only_that_source(self):
        self.candidate['patches']['opgg'] = {'16.25': {'synthetic': True}}
        self.candidate['rows']['blitz'] = 30
        self.assertFalse(self.by_name(self.gates(), 'source_rows:blitz')['ok'])

    def test_empty_accept_drop_equals_no_argument(self):
        self.candidate['rows']['blitz'] = 30
        self.assertEqual(publish.gates(self.candidate, self.previous, False),
                         publish.gates(self.candidate, self.previous, False, ()))


# ---------------------------------------------------------------------------------------------
# CLI do publish
# ---------------------------------------------------------------------------------------------

def fake_report():
    return {'generation': 'synthetic-gen', 'checks': [], 'published': False, 'unchanged': False, 'ok': True}


class PublishCliAcceptDrop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.report = Path(self._tmp.name) / 'synthetic-report.json'

    def call(self, *argv):
        with mock.patch.object(publish, 'run', return_value=fake_report()) as run, \
                mock.patch('builtins.print'):
            publish.main(['--report', str(self.report), *argv])
        return run.call_args

    def accepted(self, call):
        args, kwargs = call
        return set(kwargs.get('accept_drop', ()) or ())

    def test_flag_reaches_run(self):
        self.assertEqual({'blitz'}, self.accepted(self.call('--accept-drop', 'blitz')))

    def test_without_flag_nothing_accepted(self):
        self.assertEqual(set(), self.accepted(self.call()))

    def test_each_source_is_accepted_by_cli(self):
        for source in SOURCES:
            self.assertEqual({source}, self.accepted(self.call('--accept-drop', source)), source)

    def test_unknown_source_rejected(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.call('--accept-drop', 'synthetic-mayhem')


# ---------------------------------------------------------------------------------------------
# Job diário: repassa o aceite ao passo de publicação, sem persistir
# ---------------------------------------------------------------------------------------------

class SyntheticSteps:
    def __init__(self):
        self.publish_calls = []

    def acquire(self, round_name):
        return {s: {'status': 'complete', 'ok': True} for s in SOURCES}

    def research(self, round_name):
        return {'run_id': 'synthetic-run', 'ok': True, 'checks': [], 'schema_version': 3}

    def runtime(self, run_id, schema):
        return {'generation': f'{70 + schema:024x}'}

    def publish(self, generation, publish=False, first=False, **kwargs):
        self.publish_calls.append({'generation': generation, 'publish': publish, 'first': first, **kwargs})
        return {'checks': [], 'published': publish, 'ok': True, 'unchanged': False}

    def as_dict(self):
        return {'acquire': self.acquire, 'research': self.research, 'runtime': self.runtime,
                'publish': self.publish}


def accepted_of(call):
    return set(call.get('accept_drop', ()) or ())


class DailyCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.record = Path(self._tmp.name) / 'synthetic-record'

    def run_daily(self, steps, **kw):
        return daily.run('synthetic-daily-round', steps=steps.as_dict(), record_folder=self.record, **kw)


class DailyRunPassesAcceptDrop(DailyCase):
    def test_run_passes_accept_to_publish(self):
        steps = SyntheticSteps()
        self.run_daily(steps, publish_pack=True, accept_drop=('blitz',))
        self.assertEqual(1, len(steps.publish_calls))
        self.assertEqual({'blitz'}, accepted_of(steps.publish_calls[0]))

    def test_accept_covers_both_packs_of_the_run(self):
        # Pesquisa com itens (schema de pesquisa 3) -> pacotes schema 1 e 2; o aceite vale para os dois.
        steps = SyntheticSteps()
        self.run_daily(steps, publish_pack=True, accept_drop=('blitz',))
        covered = []
        for call in steps.publish_calls:
            generations = call['generation'] if isinstance(call['generation'], list) else [call['generation']]
            if 'blitz' in accepted_of(call):
                covered += generations
        self.assertEqual({f'{71:024x}', f'{72:024x}'}, set(covered))

    def test_run_without_accept_passes_none(self):
        steps = SyntheticSteps()
        self.run_daily(steps, publish_pack=True)
        self.assertEqual(set(), accepted_of(steps.publish_calls[0]))


class DailyResumePassesAcceptDrop(DailyCase):
    def test_resume_passes_accept_to_publish(self):
        self.run_daily(SyntheticSteps(), build_only=True)
        steps = SyntheticSteps()
        daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record,
                     accept_drop=('opgg',))
        self.assertEqual(1, len(steps.publish_calls))
        self.assertEqual({'opgg'}, accepted_of(steps.publish_calls[0]))

    def test_accept_given_at_build_does_not_persist_to_resume(self):
        # "Vale para os pacotes daquela execução e não persiste."
        self.run_daily(SyntheticSteps(), build_only=True, accept_drop=('blitz',))
        steps = SyntheticSteps()
        daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        self.assertEqual(set(), accepted_of(steps.publish_calls[0]))

    def test_accept_not_written_to_record(self):
        self.run_daily(SyntheticSteps(), build_only=True, accept_drop=('blitz',))
        daily.resume(publish_pack=True, publish_step=SyntheticSteps().publish, record_folder=self.record)
        steps = SyntheticSteps()
        # segunda retomada sem flag (ex.: agendado do dia seguinte com o mesmo registro)
        daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        for call in steps.publish_calls:
            self.assertEqual(set(), accepted_of(call))


class DailyCliAcceptDrop(unittest.TestCase):
    def call(self, *argv, target='resume'):
        record = {'ok': True}
        with mock.patch.object(daily, target, return_value=record) as fn, mock.patch('builtins.print'):
            daily.main(list(argv))
        args, kwargs = fn.call_args
        return set(kwargs.get('accept_drop', ()) or ())

    def test_resume_cli_passes_accept(self):
        self.assertEqual({'blitz'}, self.call('--resume', '--publish', '--accept-drop', 'blitz'))

    def test_resume_cli_without_flag(self):
        self.assertEqual(set(), self.call('--resume', '--publish'))

    def test_run_cli_passes_accept(self):
        self.assertEqual({'arenasweats'}, self.call('--publish', '--accept-drop', 'arenasweats', target='run'))

    def test_unknown_source_rejected(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.call('--resume', '--accept-drop', 'synthetic-mayhem')


# ---------------------------------------------------------------------------------------------
# Workflow: só dispatch manual passa a flag; agendado nunca
# ---------------------------------------------------------------------------------------------

def github_expression(expression, context):
    """Avaliador mínimo de expressões do GitHub Actions: ==, &&, ||, literais e contexto.
    && devolve o primeiro falsy (ou o último); || devolve o primeiro truthy (ou o último)."""
    import re
    tokens = re.findall(r"'[^']*'|==|&&|\|\||[A-Za-z_][\w.]*", expression)

    def value(token):
        if token.startswith("'"):
            return token[1:-1]
        if token in ('true', 'false'):
            return token == 'true'
        return context.get(token, '')

    # precedência: == > && > ||
    def parse_or(i):
        left, i = parse_and(i)
        while i < len(tokens) and tokens[i] == '||':
            right, i = parse_and(i + 1)
            left = left if left else right
        return left, i

    def parse_and(i):
        left, i = parse_eq(i)
        while i < len(tokens) and tokens[i] == '&&':
            right, i = parse_eq(i + 1)
            left = right if left else left
        return left, i

    def parse_eq(i):
        left = value(tokens[i]); i += 1
        while i < len(tokens) and tokens[i] == '==':
            right = value(tokens[i + 1]); i += 2
            left = str(left).lower() == str(right).lower()
        return left, i

    result, end = parse_or(0)
    assert end == len(tokens), expression
    return result


class WorkflowAcceptDrop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import yaml
        except ImportError:
            raise unittest.SkipTest('PyYAML ausente')
        cls.text = WORKFLOW.read_text('utf8')
        cls.flow = yaml.safe_load(cls.text)
        cls.on = cls.flow.get('on', cls.flow.get(True))

    def publish_step(self):
        steps = self.flow['jobs']['daily']['steps']
        found = [s for s in steps if '--resume' in s.get('run', '')]
        self.assertEqual(1, len(found))
        return found[0]

    def accept_value(self, event, inputs):
        expression = self.publish_step()['env']['ACCEPT_DROP']
        inner = expression.strip()
        self.assertTrue(inner.startswith('${{') and inner.endswith('}}'), expression)
        context = {'github.event_name': event, **{f'inputs.{k}': v for k, v in inputs.items()}}
        return github_expression(inner[3:-2], context)

    def test_dispatch_input_choices_and_default(self):
        spec = self.on['workflow_dispatch']['inputs']['accept_drop']
        self.assertEqual('none', spec['default'])
        self.assertEqual({'none', 'opgg', 'blitz', 'arenasweats'}, set(spec['options']))

    def test_schedule_never_accepts(self):
        # No agendado não há inputs; mesmo que viesse um valor, não pode ser usado.
        self.assertEqual('none', self.accept_value('schedule', {}))
        self.assertEqual('none', self.accept_value('schedule', {'accept_drop': 'blitz'}))

    def test_dispatch_default_is_none(self):
        self.assertEqual('none', self.accept_value('workflow_dispatch', {'accept_drop': 'none'}))

    def test_dispatch_passes_chosen_source(self):
        self.assertEqual('blitz', self.accept_value('workflow_dispatch', {'accept_drop': 'blitz'}))

    def test_flag_only_added_when_not_none(self):
        script = self.publish_step()['run']
        self.assertIn('--accept-drop', script)
        line = next(l for l in script.splitlines() if '--accept-drop' in l)
        self.assertIn('"$ACCEPT_DROP" != "none"', line)

    def test_build_only_step_never_gets_accept(self):
        for step in self.flow['jobs']['daily']['steps']:
            if '--build-only' in step.get('run', ''):
                self.assertNotIn('accept', step['run'].lower())
                self.assertNotIn('ACCEPT_DROP', json.dumps(step.get('env', {})))


if __name__ == '__main__':
    unittest.main()
