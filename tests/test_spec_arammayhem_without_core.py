"""Testes de especificação: páginas de build do arammayhem sem "Core Builds" na coleta por patch.

Fonte das expectativas: docs/data/arammayhem.md, seção "Páginas de build e números antigos",
parágrafo de 17-18/12/2026:
- "Para esses campeões o grupo `core` fica vazio e é listado em `missing_groups`; a cobertura da
  coleta lista as páginas em `without_core`."
- "Não há núcleo do arammayhem para eles, e nada é preenchido no lugar."
- "Se mais de 25% dos campeões ficarem sem a seção, a etapa falha (provável mudança de layout)."
- "Os outros títulos continuam obrigatórios."
Mensagem citando URLs: pedido do coordenador (mesmo padrão do `without_tables` da OP.GG).

Tudo sintético e sem rede: intake temporário (ROOT do módulo apontado para a pasta temporária),
páginas pré-preservadas no formato do Archive (manifest + raw/<sha256(url)>.bin), items.json,
catálogo de augments, snapshot do arammayhem sintéticos e identidades substituídas por um dublê.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tools.data import refresh_item_references as rir
import audit_item_sources  # posto no sys.path por refresh_item_references
from tools.items.classification_cli import records_from_audit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'/'data'))
from mayhem_data import adapters as mayhem_adapters  # noqa: E402

from tests.test_spec_arammayhem_older_numbers import synthetic_page, ITEM_MAP  # noqa: E402

ITEMS_URL = 'https://arammayhem.com/data/v1/latest/items.json'
AUGMENT_NAME = 'Synthetic Augment'
AUGMENT_ID = 990001


class SyntheticNetworkAttempt(AssertionError):
    pass


def no_network(*args, **kwargs):
    raise SyntheticNetworkAttempt('teste tentou acessar a rede')


class SyntheticIdentities:
    def augment(self, native, name):
        return f'augment:arammayhem:{native}'


def synthetic_build_page(omit=()):
    """Página de build sintética + uma recomendação de augment (a coleta exige tier para todos)."""
    augment = ('<a href="/augments/synthetic-augment/">'
               f'<div title="{AUGMENT_NAME}">{AUGMENT_NAME}</div>'
               '<span data-recommendation-rank="rarity">S · #1</span>'
               '<span data-recommendation-rank="overall">Overall A · #3</span>'
               '<span>Appearance rate: 12.5%</span></a>')
    html = synthetic_page(omit=omit)
    return html.replace('</body>', augment + '</body>').encode('utf8')


class SyntheticIntake:
    """Intake sintético em <tmp>/data/intake/synthetic-spec-round com N campeões."""

    def __init__(self, tmp, count):
        self.base = Path(tmp)
        self.root = self.base/'data'/'intake'/'synthetic-spec-round'
        self.champions = [{'key': f'Synthchamp{i:03d}', 'id': 9000 + i, 'name': f'Synthchamp {i:03d}'}
                          for i in range(1, count + 1)]
        self._write(self.root/'research/champion-snapshots/champion-catalog.json',
                    {'champions': self.champions})
        self._write(self.root/'research/public-snapshots/opgg-augments-enus.json',
                    {'data': [{'id': AUGMENT_ID, 'name': AUGMENT_NAME}]})
        downloads = self.root/'data/sources/arammayhem'
        self._write(downloads/'current.json', {'snapshot': 'synthetic-snapshot'})
        self._write(downloads/'synthetic-snapshot/latest/augments.json',
                    {'rows': [{'slug': 'synthetic-augment', 'augmentId': 'synthetic-augment'}]})
        self.folder = self.root/'research/item-sources/patch-refresh'
        self.archive = self.folder/'arammayhem'
        items = {'rows': [{'itemId': native, 'gameItemId': game} for native, game in ITEM_MAP.items()]}
        self.extra = {ITEMS_URL: json.dumps(items).encode('utf8')}
        self.pages = {self.url(c): synthetic_build_page() for c in self.champions}

    @staticmethod
    def _write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), 'utf8')

    @staticmethod
    def url(champion):
        return f'https://arammayhem.com/build/{champion["key"].lower()}/'

    def set_page(self, index, raw):
        url = self.url(self.champions[index])
        self.pages[url] = raw
        return url

    def preserve(self):
        records = {}
        for url, raw in {**self.pages, **self.extra}.items():
            key = hashlib.sha256(url.encode()).hexdigest()
            path = self.archive/'raw'/(key + '.bin')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            records[url] = {'url': url, 'final_url': url, 'status': 200, 'content_type': 'text/html',
                            'collected_at': '2026-12-18T08:00:00+00:00',
                            'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
                            'file': f'raw/{key}.bin'}
        self._write(self.archive/'manifest.json',
                    {'started_at': '2026-12-18T08:00:00+00:00', 'purpose': 'synthetic',
                     'records': records, 'errors': []})

    def collect(self):
        self.preserve()
        with mock.patch.object(rir, 'ROOT', self.base), \
                mock.patch.object(audit_item_sources, 'retrying', no_network), \
                mock.patch.object(audit_item_sources, 'urlopen', no_network), \
                mock.patch.object(mayhem_adapters, 'identity_from_research',
                                  lambda root: SyntheticIdentities()), \
                mock.patch('builtins.print'):
            return rir.collect(self.root, 'arammayhem')


class WithoutCoreCase(unittest.TestCase):
    count = 8

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.intake = SyntheticIntake(self._tmp.name, self.count)

    def without_core(self, *indexes):
        return [self.intake.set_page(i, synthetic_build_page(omit=('Core Builds',))) for i in indexes]


class Baseline(WithoutCoreCase):
    def test_all_pages_with_core_have_empty_without_core(self):
        report = self.intake.collect()
        self.assertTrue(report['complete'])
        self.assertEqual([], report['without_core'])


class CoverageListsPagesWithoutCore(WithoutCoreCase):
    # 1/8 = 12,5% <= 25% -> passa
    def setUp(self):
        super().setUp()
        self.missing = self.without_core(5)

    def test_step_does_not_fail(self):
        self.intake.collect()   # não deve levantar

    def test_report_lists_without_core(self):
        self.assertEqual(self.missing, self.intake.collect()['without_core'])

    def test_coverage_file_lists_without_core(self):
        self.intake.collect()
        written = json.loads((self.intake.folder/'arammayhem-coverage.json').read_text('utf8'))
        self.assertEqual(self.missing, written['without_core'])
        self.assertTrue(written['complete'])

    def test_normalized_record_has_empty_core_and_missing_groups(self):
        self.intake.collect()
        rows = json.loads((self.intake.folder/'normalized/arammayhem.json').read_text('utf8'))['records']
        row = next(r for r in rows if r['url'] == self.missing[0])
        self.assertEqual(([], ['core']), (row['groups']['core'], row['missing_groups']))


class TwentyFivePercentBoundary(WithoutCoreCase):
    count = 8

    def test_exactly_twenty_five_percent_passes(self):
        # 2/8 = 25% -> não é "mais de 25%"
        urls = self.without_core(0, 7)
        report = self.intake.collect()
        self.assertTrue(report['complete'])
        self.assertEqual(sorted(urls), sorted(report['without_core']))

    def test_above_twenty_five_percent_fails_citing_urls(self):
        # 3/8 = 37,5% > 25%
        urls = self.without_core(0, 3, 7)
        with self.assertRaises(ValueError) as raised:
            self.intake.collect()
        for url in urls:
            self.assertIn(url, str(raised.exception))

    def test_failure_writes_no_complete_coverage(self):
        self.without_core(0, 3, 7)
        with self.assertRaises(ValueError):
            self.intake.collect()
        coverage = self.intake.folder/'arammayhem-coverage.json'
        if coverage.exists():
            self.assertFalse(json.loads(coverage.read_text('utf8')).get('complete'))


class SingleChampionWithoutCore(WithoutCoreCase):
    count = 1

    def test_one_of_one_fails(self):
        # 1/1 = 100% > 25%
        self.without_core(0)
        with self.assertRaises(ValueError):
            self.intake.collect()


class OtherHeadingsStillMandatoryInCollect(WithoutCoreCase):
    def test_missing_boots_fails_the_step(self):
        self.intake.set_page(2, synthetic_build_page(omit=('Boots',)))
        with self.assertRaises(Exception):
            self.intake.collect()


class ConsumerSkipsChampionWithoutCore(WithoutCoreCase):
    # 1/8 sem núcleo; cada página completa tem 2 opções em "Core Builds".
    def setUp(self):
        super().setUp()
        self.missing = self.without_core(4)[0]
        self.intake.collect()
        normalized = self.intake.folder/'normalized'
        (normalized/'opgg.json').write_text(json.dumps({'records': []}), 'utf8')
        (normalized/'lemonnation.json').write_text(json.dumps({'records': []}), 'utf8')

    def records(self):
        records, _ = records_from_audit(self.intake.folder, self.intake.root)
        return [r for r in records if r['source'] == 'arammayhem']

    def test_no_record_for_champion_without_core(self):
        self.assertEqual([], [r for r in self.records() if r['url'] == self.missing])

    def test_no_record_with_missing_champion_id(self):
        self.assertNotIn(self.intake.champions[4]['id'], {r['champion_id'] for r in self.records()})

    def test_other_champions_keep_their_core_options(self):
        # 7 campeões x 2 opções de núcleo = 14 registros
        records = self.records()
        self.assertEqual(14, len(records))
        self.assertEqual(set(self.intake.pages) - {self.missing}, {r['url'] for r in records})


if __name__ == '__main__':
    unittest.main()
