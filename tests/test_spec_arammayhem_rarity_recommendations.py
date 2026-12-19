"""Testes de especificação: recomendações de cartas por raridade do arammayhem na coleta por patch.

Fonte das expectativas: docs/data/arammayhem.md, seção "Páginas de build e números antigos",
parágrafo "Recomendações por raridade" (18/12/2026):
- "a página mostra só o tier e a posição dentro da raridade ("S · #1"); a classificação "Overall"
  sumiu e fica `null`".
- "Uma carta que só o arammayhem lista, sem identidade de jogo [...] fica fora das recomendações e
  é registrada em `unresolved-recommendations.json`; nada é casado por aproximação."
- "Mais de 2% das recomendações sem identidade falha a etapa."
- "Um nome com mais de uma identidade de jogo possível continua sendo erro sempre."
Do pedido do coordenador: "Overall" presente fora do formato -> erro; a cobertura conta as
recomendações sem identidade; todo campeão precisa de pelo menos uma recomendação.

Tudo sintético e sem rede; reutiliza o intake de tests/test_spec_arammayhem_without_core.py.
"""
import json
import tempfile
import unittest

from tests.test_spec_arammayhem_older_numbers import synthetic_page
from tests.test_spec_arammayhem_without_core import SyntheticIntake

# Catálogo sintético da OP.GG: 10 cartas com nome único + um nome duplicado (dois IDs).
CARDS = [(f'Synthetic Card {i:02d}', 990000 + i) for i in range(1, 11)]
TWIN = 'Synthetic Twin Card'
TWIN_IDS = (990101, 990102)
ORPHAN = 'Synthetic Orphan Card'   # só o arammayhem lista: sem identidade de jogo


def slug(name):
    return name.lower().replace(' ', '-')


def card(name, rarity='S · #1', overall=None, pick='12.5'):
    overall_span = (f'<span data-recommendation-rank="overall">{overall}</span>'
                    if overall is not None else '')
    return (f'<a href="/augments/{slug(name)}/">'
            f'<div title="{name}">{name}</div>'
            f'<span data-recommendation-rank="rarity">{rarity}</span>'
            f'{overall_span}<span>Appearance rate: {pick}%</span></a>')


def page(cards):
    return synthetic_page().replace('</body>', ''.join(cards) + '</body>').encode('utf8')


class RarityIntake(SyntheticIntake):
    def __init__(self, tmp, count, per_page=5):
        super().__init__(tmp, count)
        catalog = [{'id': i, 'name': n} for n, i in CARDS] + [{'id': i, 'name': TWIN} for i in TWIN_IDS]
        self._write(self.root/'research/public-snapshots/opgg-augments-enus.json', {'data': catalog})
        rows = [{'slug': slug(n), 'augmentId': slug(n)} for n, _ in CARDS + [(TWIN, 0), (ORPHAN, 0)]]
        downloads = self.root/'data/sources/arammayhem'
        self._write(downloads/'synthetic-snapshot/latest/augments.json', {'rows': rows})
        self.pages = {self.url(c): page([card(n) for n, _ in CARDS[:per_page]]) for c in self.champions}

    def set_cards(self, index, cards):
        return self.set_page(index, page(cards))

    def recommendations(self):
        return json.loads((self.root/'research/external-pages-normalized.json').read_text('utf8'))

    def unresolved(self):
        return json.loads((self.folder/'unresolved-recommendations.json').read_text('utf8'))

    def coverage(self):
        return json.loads((self.folder/'arammayhem-coverage.json').read_text('utf8'))


class Case(unittest.TestCase):
    count = 4
    per_page = 5

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.intake = RarityIntake(self._tmp.name, self.count, self.per_page)

    def champion_id(self, index):
        return self.intake.champions[index]['id']


class RarityOnlyRecommendation(Case):
    # Campeão 0: Card 01 "S · #1", Card 02 "A+ · #4", sem "Overall".
    def setUp(self):
        super().setUp()
        self.intake.set_cards(0, [card(CARDS[0][0], 'S · #1'), card(CARDS[1][0], 'A+ · #4', pick='3.0')])
        self.intake.collect()
        rows = [r for r in self.intake.recommendations() if r['champion_id'] == self.champion_id(0)]
        self.rows = {r['augment_id']: r for r in rows}

    def test_recommendation_is_written(self):
        self.assertEqual({CARDS[0][1], CARDS[1][1]}, set(self.rows))

    def test_tier_and_position_inside_rarity(self):
        self.assertEqual(('S', 1), (self.rows[CARDS[0][1]]['tier_raw'], self.rows[CARDS[0][1]]['rank']))
        self.assertEqual(('A+', 4), (self.rows[CARDS[1][1]]['tier_raw'], self.rows[CARDS[1][1]]['rank']))

    def test_overall_is_null(self):
        for row in self.rows.values():
            self.assertEqual((None, None), (row['overall_tier_raw'], row['overall_rank']))

    def test_source_is_arammayhem(self):
        self.assertEqual({'arammayhem'}, {r['source'] for r in self.rows.values()})


class OverallStillPublished(Case):
    def test_overall_filled_when_present(self):
        self.intake.set_cards(1, [card(CARDS[2][0], 'B · #2', overall='Overall S · #3')])
        self.intake.collect()
        row = next(r for r in self.intake.recommendations() if r['champion_id'] == self.champion_id(1))
        self.assertEqual(('B', 2, 'S', 3),
                         (row['tier_raw'], row['rank'], row['overall_tier_raw'], row['overall_rank']))

    def test_overall_out_of_format_is_error(self):
        self.intake.set_cards(1, [card(CARDS[2][0], 'B · #2', overall='Overall: S (3rd)')])
        with self.assertRaises(ValueError):
            self.intake.collect()

    def test_overall_empty_text_is_error(self):
        # Span "overall" presente mas vazio também está fora do formato "Overall <tier> · #<n>".
        self.intake.set_cards(1, [card(CARDS[2][0], 'B · #2', overall='')])
        with self.assertRaises(ValueError):
            self.intake.collect()


class CardWithoutGameIdentity(Case):
    # 8 campeões x 7 cartas = 56 resolvidas + 1 órfã = 57; 1/57 = 1,75% <= 2% -> completa.
    count = 8
    per_page = 7

    def setUp(self):
        super().setUp()
        cards = [card(n) for n, _ in CARDS[:7]] + [card(ORPHAN, 'S · #2')]
        self.url = self.intake.set_cards(3, cards)
        self.report = self.intake.collect()

    def test_step_completes(self):
        self.assertTrue(self.report['complete'])

    def test_orphan_left_out_of_recommendations(self):
        names = {r['name'] for r in self.intake.recommendations()}
        self.assertNotIn(ORPHAN, names)

    def test_other_cards_of_same_champion_kept(self):
        ids = {r['augment_id'] for r in self.intake.recommendations()
               if r['champion_id'] == self.champion_id(3)}
        self.assertEqual({i for _, i in CARDS[:7]}, ids)

    def test_orphan_listed_in_unresolved_file(self):
        rows = self.intake.unresolved()
        self.assertEqual([(self.url, ORPHAN)], [(r['url'], r['name']) for r in rows])

    def test_unresolved_entry_has_reason(self):
        self.assertTrue(self.intake.unresolved()[0].get('reason'))

    def test_coverage_counts_unresolved(self):
        self.assertEqual(1, self.intake.coverage()['unresolved_recommendations'])

    def test_report_counts_unresolved(self):
        self.assertEqual(1, self.report['unresolved_recommendations'])


class NoUnresolvedBaseline(Case):
    def test_unresolved_file_empty_and_count_zero(self):
        report = self.intake.collect()
        self.assertEqual(([], 0), (self.intake.unresolved(), report['unresolved_recommendations']))


class UnresolvedTwoPercentBoundary(Case):
    # 10 campeões x 5 cartas = 50 recomendações listadas na página (contando as órfãs).
    count = 10
    per_page = 5

    def orphan_on(self, *indexes):
        # Troca a 5ª carta do campeão pela órfã: total listado continua 50.
        for i in indexes:
            self.intake.set_cards(i, [card(n) for n, _ in CARDS[:4]] + [card(ORPHAN, 'C · #5')])

    def test_exactly_two_percent_passes(self):
        # 1/50 = 2% -> não é "mais de 2%"
        self.orphan_on(6)
        self.assertTrue(self.intake.collect()['complete'])

    def test_above_two_percent_fails(self):
        # 2/50 = 4% > 2%
        self.orphan_on(2, 6)
        with self.assertRaises(ValueError):
            self.intake.collect()

    def test_just_above_two_percent_fails(self):
        # 49 listadas (campeão 0 com 4 cartas), 1 órfã: 1/49 = 2,04% > 2%
        self.intake.set_cards(0, [card(n) for n, _ in CARDS[:4]])
        self.orphan_on(6)
        with self.assertRaises(ValueError):
            self.intake.collect()

    def test_failure_does_not_publish_recommendations(self):
        self.orphan_on(2, 6)
        with self.assertRaises(ValueError):
            self.intake.collect()
        self.assertFalse((self.intake.root/'research/external-pages-normalized.json').exists())


class AmbiguousIdentityAlwaysError(Case):
    count = 4

    def test_name_with_two_game_ids_fails(self):
        self.intake.set_cards(2, [card(n) for n, _ in CARDS[:5]] + [card(TWIN, 'A · #3')])
        with self.assertRaises(ValueError) as raised:
            self.intake.collect()
        self.assertIn(TWIN, str(raised.exception))


class AmbiguousIdentityBelowTolerance(Case):
    # 20 campeões x 5 = 100 cartas + 1 ambígua = 101; 1/101 < 2%, mas ambíguo é erro sempre.
    count = 20

    def test_ambiguous_not_absorbed_by_tolerance(self):
        self.intake.set_cards(9, [card(n) for n, _ in CARDS[:5]] + [card(TWIN, 'A · #3')])
        with self.assertRaises(ValueError):
            self.intake.collect()


class EveryChampionNeedsARecommendation(Case):
    def test_champion_without_any_recommendation_fails(self):
        self.intake.set_cards(2, [])
        with self.assertRaises(ValueError):
            self.intake.collect()

    def test_all_champions_with_recommendations_pass(self):
        self.intake.collect()
        self.assertEqual({c['id'] for c in self.intake.champions},
                         {r['champion_id'] for r in self.intake.recommendations()})


if __name__ == '__main__':
    unittest.main()
