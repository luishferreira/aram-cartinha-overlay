"""Testes de especificação: referências de itens da OP.GG no refresh por patch do Mayhem.

Fonte das expectativas:
- pedido do coordenador (página do campeão sem tabela de itens no job diário);
- docs/data/patch-workflow.md (refresh_item_references): "Uma página da OP.GG do campeão sem
  nenhuma tabela de itens (Yorick desde 12/12/2026) conta como sem dado da OP.GG para ele e fica
  em `without_tables` na cobertura; mais de 5% dos campeões assim falha a etapa."
- CLAUDE.md: indefinido continua indefinido; desconhecido não vira dado (sem registro inventado).

Tudo sintético e sem rede: intake temporário (ROOT do módulo apontado para a pasta temporária,
para que o intake fique "dentro de data/intake"), arquivo de páginas pré-preservado no formato do
Archive (manifest + raw/<sha256(url)>.bin) e qualquer tentativa de download vira falha do teste.
"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools.data import refresh_item_references as rir
import audit_item_sources  # posto no sys.path por refresh_item_references
from tools.items.classification_cli import records_from_audit

PATCH = '16.24'


class SyntheticNetworkAttempt(AssertionError):
    pass


def no_network(*args, **kwargs):
    raise SyntheticNetworkAttempt('teste tentou acessar a rede')


def synthetic_component(mode, kind):
    marker = {'core': 'metaBuildItems', 'starting': 'metaStarterItems', 'boots': 'metaItem'}[kind]
    return {'mode': mode, 'data': [{'ids': [3003, 3089, 4645], marker: [], 'pick_rate': 12.5,
                                    'win_rate': 55.0, 'play': '1,234'}]}


def synthetic_page(components, patch=PATCH):
    """Página no formato Next.js flight que a OP.GG publica (como em test_patch_source_refresh)."""
    payload = list(components)
    if patch is not None:
        payload.append({'query': {'patch': patch, 'mode': 'aram_mayhem'}})
    flight = '0:' + json.dumps(payload) + '\n'
    return ('<html><body><script>self.__next_f.push(' + json.dumps([1, flight]) +
            ')</script></body></html>').encode('utf8')


def normal_page():
    return synthetic_page([synthetic_component('aram_mayhem', 'core'),
                           synthetic_component('aram_mayhem', 'starting'),
                           synthetic_component('aram_mayhem', 'boots')])


def no_table_page():
    # Página real do campeão: a query traz o patch, mas não há nenhuma tabela de itens.
    return synthetic_page([])


def other_mode_page():
    return synthetic_page([synthetic_component('aram', 'core'), synthetic_component('aram', 'starting')])


def challenge_page():
    # Desafio/erro: nem tabela, nem query com patch.
    return synthetic_page([], patch=None)


class SyntheticIntake:
    """Intake sintético em <tmp>/data/intake/synthetic-spec-round com N campeões."""

    def __init__(self, tmp, count):
        self.base = Path(tmp)
        self.root = self.base / 'data' / 'intake' / 'synthetic-spec-round'
        self.champions = [{'key': f'Synthchamp{i:03d}', 'id': 9000 + i, 'name': f'Synthchamp {i:03d}'}
                          for i in range(1, count + 1)]
        catalog = self.root / 'research/champion-snapshots/champion-catalog.json'
        catalog.parent.mkdir(parents=True)
        catalog.write_text(json.dumps({'champions': self.champions}), 'utf8')
        self.folder = self.root / 'research/item-sources/patch-refresh'
        self.archive = self.folder / 'opgg'
        self.pages = {self.url(c): normal_page() for c in self.champions}

    @staticmethod
    def url(champion):
        return f'https://op.gg/lol/modes/aram-mayhem/{champion["key"].lower()}/items'

    def set_page(self, index, raw):
        url = self.url(self.champions[index])
        self.pages[url] = raw
        return url

    def preserve(self):
        records = {}
        for url, raw in self.pages.items():
            key = hashlib.sha256(url.encode()).hexdigest()
            path = self.archive / 'raw' / (key + '.bin')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            records[url] = {'url': url, 'final_url': url, 'status': 200, 'content_type': 'text/html',
                            'collected_at': '2026-12-12T08:00:00+00:00',
                            'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
                            'file': f'raw/{key}.bin'}
        (self.archive / 'manifest.json').write_text(json.dumps(
            {'started_at': '2026-12-12T08:00:00+00:00', 'purpose': 'synthetic', 'records': records,
             'errors': []}), 'utf8')

    def collect(self):
        self.preserve()
        with mock.patch.object(rir, 'ROOT', self.base), \
                mock.patch.object(audit_item_sources, 'retrying', no_network), \
                mock.patch.object(audit_item_sources, 'urlopen', no_network), \
                mock.patch('builtins.print'):
            return rir.collect(self.root, 'opgg')


class ItemReferenceCase(unittest.TestCase):
    count = 20

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.intake = SyntheticIntake(self._tmp.name, self.count)


class Baseline(ItemReferenceCase):
    def test_all_pages_with_tables_complete_without_missing(self):
        report = self.intake.collect()
        self.assertTrue(report['complete'])
        self.assertEqual([], report['without_tables'])


class ChampionPageWithoutTablesIsNoData(ItemReferenceCase):
    # 1 de 20 = 5%, não é "mais de 5%" -> a etapa passa.
    def setUp(self):
        super().setUp()
        self.missing = self.intake.set_page(7, no_table_page())

    def test_step_does_not_fail(self):
        self.intake.collect()   # não deve levantar

    def test_champion_listed_in_without_tables(self):
        report = self.intake.collect()
        self.assertEqual([self.missing], report['without_tables'])

    def test_coverage_stays_complete(self):
        report = self.intake.collect()
        self.assertTrue(report['complete'])

    def test_coverage_file_records_without_tables(self):
        self.intake.collect()
        written = json.loads((self.intake.folder / 'opgg-coverage.json').read_text('utf8'))
        self.assertEqual([self.missing], written['without_tables'])
        self.assertTrue(written['complete'])


class OtherModeIsStillAnError(ItemReferenceCase):
    def test_page_with_other_mode_fails(self):
        self.intake.set_page(3, other_mode_page())
        with self.assertRaises(ValueError):
            self.intake.collect()

    def test_page_mixing_mayhem_and_other_mode_fails(self):
        self.intake.set_page(3, synthetic_page([synthetic_component('aram_mayhem', 'core'),
                                                synthetic_component('aram', 'starting')]))
        with self.assertRaises(ValueError):
            self.intake.collect()

    def test_page_with_tables_but_no_mode_fails(self):
        # Só a página SEM nenhuma tabela é "sem dado"; tabela sem modo publicado continua erro.
        self.intake.set_page(3, synthetic_page([synthetic_component(None, 'core')]))
        with self.assertRaises(ValueError):
            self.intake.collect()


class PageWithoutTableAndPatchIsAnError(ItemReferenceCase):
    def test_challenge_or_error_page_fails(self):
        self.intake.set_page(5, challenge_page())
        with self.assertRaises(ValueError):
            self.intake.collect()


class TooManyChampionsWithoutTablesFails(ItemReferenceCase):
    def test_two_of_twenty_fails(self):
        # 2/20 = 10% > 5%
        urls = [self.intake.set_page(i, no_table_page()) for i in (2, 11)]
        with self.assertRaises(ValueError) as raised:
            self.intake.collect()
        for url in urls:
            self.assertIn(url, str(raised.exception))

    def test_failure_writes_no_complete_coverage(self):
        for i in (2, 11):
            self.intake.set_page(i, no_table_page())
        with self.assertRaises(ValueError):
            self.intake.collect()
        coverage = self.intake.folder / 'opgg-coverage.json'
        if coverage.exists():
            self.assertFalse(json.loads(coverage.read_text('utf8')).get('complete'))


class FivePercentBoundaryWithForty(ItemReferenceCase):
    count = 40

    def test_exactly_five_percent_passes(self):
        # 2/40 = 5% -> não é "mais de 5%"
        urls = [self.intake.set_page(i, no_table_page()) for i in (0, 39)]
        report = self.intake.collect()
        self.assertTrue(report['complete'])
        self.assertEqual(sorted(urls), sorted(report['without_tables']))

    def test_just_above_five_percent_fails(self):
        # 3/40 = 7,5% > 5%
        urls = [self.intake.set_page(i, no_table_page()) for i in (0, 20, 39)]
        with self.assertRaises(ValueError) as raised:
            self.intake.collect()
        for url in urls:
            self.assertIn(url, str(raised.exception))


class SingleChampionWithoutTable(ItemReferenceCase):
    count = 1

    def test_one_of_one_fails(self):
        # 1/1 = 100% > 5%
        self.intake.set_page(0, no_table_page())
        with self.assertRaises(ValueError):
            self.intake.collect()


class ConsumersSkipPagesWithoutTables(ItemReferenceCase):
    def setUp(self):
        super().setUp()
        self.missing = self.intake.set_page(7, no_table_page())
        self.intake.collect()
        normalized = self.intake.folder / 'normalized'
        # Identidades do arammayhem (records_from_audit casa a chave nativa da OP.GG por elas).
        mayhem = [{'source': 'arammayhem', 'champion_id': c['id'], 'champion_key': c['key'].lower(),
                   'patch': '26.24', 'url': f'https://arammayhem.com/build/{c["key"].lower()}/',
                   'groups': {'core': []}} for c in self.intake.champions]
        (normalized / 'arammayhem.json').write_text(json.dumps({'records': mayhem}), 'utf8')
        (normalized / 'lemonnation.json').write_text(json.dumps({'records': []}), 'utf8')

    def records(self):
        records, _ = records_from_audit(self.intake.folder, self.intake.root)
        return [r for r in records if r['source'] == 'opgg']

    def test_no_record_for_page_without_tables(self):
        self.assertEqual([], [r for r in self.records() if r['url'] == self.missing])

    def test_other_champions_still_have_records(self):
        # 19 campeões com tabela core (1 opção cada) -> 19 registros, um por URL
        urls = {r['url'] for r in self.records()}
        self.assertEqual(set(self.intake.pages) - {self.missing}, urls)

    def test_missing_champion_gets_no_invented_identity(self):
        missing_id = self.intake.champions[7]['id']
        self.assertNotIn(missing_id, {r['champion_id'] for r in self.records()})


if __name__ == '__main__':
    unittest.main()
