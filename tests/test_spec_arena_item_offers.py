"""Testes de especificação: ofertas de itens na tela de cartas da Arena.

Fonte das expectativas:
- docs/arena/design.md, "Ofertas de itens na tela de cartas (11/12/2026)": índice com itens
  (só `item:game:`, PT-BR e inglês, ID de oferta 'item:<game id>', esquema 1 sem itens), colisões
  (nome de item que é o fim do nome de uma carta fica fora), etiqueta (uma linha por fonte; OP.GG
  prism_items -> boots -> last_items com o item sozinho, selo 1º lugar = first_place/play, detalhe
  identifica a lista; ArenaSweats só `item-list:*`, selo tier, sem faixa cedo/tarde; Blitz `items`,
  selo tier), '—' com motivo ("não listado", "sem dados do campeão", "pacote sem builds").
- docs/arena/design.md, "Painel (TAB)"/"Implementado em 10/12/2026": etiquetas de cartas não mudam.
- Pedido do coordenador (11/12/2026): ordem das linhas ArenaSweats, Blitz, OP.GG; selo Blitz T<tier>.
- CLAUDE.md: nunca misturar fontes; indefinido fica indefinido; nunca zero.

RESTRIÇÃO: nenhum tk.Tk()/Toplevel. Tudo SINTÉTICO: runtimes falsos, telas OCR sintéticas, e um
pacote real de esquemas 1 e 2 montado em pasta temporária a partir da rodada sintética de
tests/test_spec_arena_pipeline.py + itens de tests/test_spec_arena_items.py. Sem rede.
"""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from tools.arena import overlay, panel, pipeline, runtime, runtime_reader
from tools.arena.overlay import offer_names
from tools.arena.runtime_reader import ArenaRuntime
from tools.live.common import normalized
from tools.live.offer_reader import read_offer

from tests.test_spec_arena_items import (add_items, annie_item_rows, blitz_item, sweats_build,
                                        sweats_champion_page, sweats_item_row)
from tests.test_spec_arena_items_tab import ientry, item
from tests.test_spec_arena_panel import card
from tests.test_spec_arena_pipeline import SyntheticRound, sweats_row
from tests.test_spec_four_card_offer import synthetic_line, synthetic_screen

LABELS = ['ArenaSweats', 'Blitz', 'OP.GG']
DASH = '—'
NOT_LISTED = 'não listado'
NO_CHAMPION = 'sem dados do campeão'
NO_BUILDS = 'pacote sem builds'
CHAMPION = 24


# =============================================================================================
# Runtime sintético para offer_names (substitui ArenaRuntime.open)
# =============================================================================================

class SyntheticNamesRuntime:
    def __init__(self, augments, items, has_items=True):
        self._augments = augments      # [(game id, name_en, name_pt)]
        self._items = items            # [(game id, name_en, name_pt)]
        self.has_items = has_items
        self.closed = False

    def augment_names(self):
        return list(self._augments)

    def item_names(self):
        return list(self._items) if self.has_items else []

    def close(self):
        self.closed = True


SYNTHETIC_AUGMENTS = [
    (11, 'Synthetic Blade Waltz', 'Valsa das Lâminas sintética'),
    (12, 'Upgrade Synthetic Dawn Sword', 'Aprimorar Espada da Alvorada Florescente'),
]
SYNTHETIC_ITEMS = [
    (3001, 'Synthetic Regicide', 'Regicídio'),
    (3002, 'Synthetic Everfrost', 'Glacieterno'),
    (3003, 'Synthetic Death Dance', 'Dança da Morte'),
    (3004, 'Synthetic Dawnblossom', 'Espada da Alvorada Florescente'),   # fim do nome PT da carta 12
    (11, 'Synthetic Same Number Item', 'Item sintético de mesmo número'),  # mesmo número da carta 11
]


class NamesCase(unittest.TestCase):
    def index(self, augments=SYNTHETIC_AUGMENTS, items=SYNTHETIC_ITEMS, has_items=True):
        fake = SyntheticNamesRuntime(augments, items, has_items)
        with mock.patch.object(overlay.ArenaRuntime, 'open', return_value=fake):
            return offer_names(normalized, root=Path('synthetic-arena-root'))


class IndexIncludesItemsWithStringIds(NamesCase):
    def test_pt_and_en_item_names_map_to_item_offer_id(self):
        index = self.index()
        for gid, en, pt in SYNTHETIC_ITEMS[:3]:
            for name in (en, pt):
                with self.subTest(name=name):
                    self.assertEqual({f'item:{gid}': name}, index[normalized(name)])

    def test_cards_keep_integer_ids(self):
        index = self.index()
        self.assertEqual({11: 'Valsa das Lâminas sintética'}, index[normalized('Valsa das Lâminas sintética')])
        self.assertEqual({11: 'Synthetic Blade Waltz'}, index[normalized('Synthetic Blade Waltz')])

    def test_card_and_item_with_same_number_do_not_collide(self):
        # carta 11 -> id 11 (int); item 11 -> 'item:11' (str): chaves diferentes, cada uma com seu id
        index = self.index()
        self.assertEqual({'item:11'}, set(index[normalized('Item sintético de mesmo número')]))
        self.assertEqual({11}, set(index[normalized('Synthetic Blade Waltz')]))
        all_ids = [gid for ids in index.values() for gid in ids]
        self.assertIn(11, all_ids)
        self.assertIn('item:11', all_ids)

    def test_item_offer_id_helpers(self):
        self.assertEqual('item:3001', panel.item_offer_id(3001))
        self.assertEqual(3001, panel.offered_item('item:3001'))
        self.assertIsNone(panel.offered_item(3001))   # carta


class SchemaOneIndexHasNoItems(NamesCase):
    def test_no_item_ids_without_items(self):
        index = self.index(has_items=False)
        self.assertFalse([gid for ids in index.values() for gid in ids if isinstance(gid, str)])
        self.assertNotIn(normalized('Regicídio'), index)
        # cartas continuam
        self.assertIn(normalized('Valsa das Lâminas sintética'), index)


class ItemNameEndingACardNameIsLeftOut(NamesCase):
    def test_suffix_item_name_not_in_index(self):
        # normalized('Aprimorar Espada da Alvorada Florescente') termina em normalized('Espada da Alvorada Florescente')
        index = self.index()
        self.assertNotIn(normalized('Espada da Alvorada Florescente'), index)

    def test_card_name_still_indexed(self):
        index = self.index()
        self.assertEqual({12}, set(index[normalized('Aprimorar Espada da Alvorada Florescente')]))

    def test_item_with_own_name_still_indexed(self):
        index = self.index()
        self.assertEqual({'item:3001'}, set(index[normalized('Regicídio')]))

    def test_suffix_rule_also_for_english_names(self):
        # 'Upgrade Synthetic Dawn Sword' (carta) termina em 'Synthetic Dawn Sword' (item sintético)
        items = SYNTHETIC_ITEMS[:3] + [(3005, 'Synthetic Dawn Sword', 'Espada sintética própria')]
        index = self.index(items=items)
        self.assertNotIn(normalized('Synthetic Dawn Sword'), index)


# =============================================================================================
# Leitura OCR (read_offer como caixa-preta)
# =============================================================================================

def card_ids(reading):
    return [c['id'] for c in sorted(reading.get('cards') or [], key=lambda c: c['slot'])]


class ReadingItemOffers(NamesCase):
    def test_three_item_offer_reads_item_ids(self):
        screen = synthetic_screen([
            synthetic_line([('Regicídio', 540, 436, 100)]),                                    # slot 0
            synthetic_line([('Glacieterno', 900, 436, 120)]),                                  # slot 1
            synthetic_line([('Dança', 1250, 436, 60), ('da', 1316, 436, 22), ('Morte', 1344, 436, 64)]),  # slot 2
        ])
        reading = read_offer(screen, self.index())
        self.assertEqual('observed', reading.get('status'), reading)
        self.assertEqual(['item:3001', 'item:3002', 'item:3003'], card_ids(reading))

    def test_card_title_split_in_two_lines_reads_as_the_card(self):
        screen = synthetic_screen([
            synthetic_line([('Regicídio', 540, 436, 100)]),                                    # slot 0
            synthetic_line([('Aprimorar', 912, 417, 96)]),                                     # slot 1, linha 1
            synthetic_line([('Espada', 842, 444, 60), ('da', 908, 444, 22), ('Alvorada', 936, 444, 80),
                            ('Florescente', 1022, 444, 96)]),                                 # slot 1, linha 2
            synthetic_line([('Glacieterno', 1270, 436, 120)]),                                 # slot 2
        ])
        reading = read_offer(screen, self.index())
        self.assertEqual('observed', reading.get('status'), reading)
        self.assertEqual(['item:3001', 12, 'item:3002'], card_ids(reading))

    def test_mixed_card_and_item_offer(self):
        screen = synthetic_screen([
            synthetic_line([('Valsa', 520, 436, 50), ('das', 576, 436, 30), ('Lâminas', 612, 436, 70),
                            ('sintética', 688, 436, 60)]),                                    # slot 0 -> carta 11
            synthetic_line([('Glacieterno', 900, 436, 120)]),                                  # slot 1 -> item 3002
            synthetic_line([('Regicídio', 1280, 436, 100)]),                                   # slot 2 -> item 3001
        ])
        reading = read_offer(screen, self.index())
        self.assertEqual('observed', reading.get('status'), reading)
        self.assertEqual([11, 'item:3002', 'item:3001'], card_ids(reading))


# =============================================================================================
# Pacote real (esquemas 1 e 2) montado da rodada sintética: item_names e offer_names
# =============================================================================================

_HOLDER = None
PACK_ROOTS = {}


def setUpModule():
    global _HOLDER
    _HOLDER = tempfile.TemporaryDirectory(prefix='synthetic-arena-item-offers-', ignore_cleanup_errors=True)
    base = Path(_HOLDER.name)
    synthetic = SyntheticRound()
    add_items(synthetic)
    # itens fora do catálogo (como em test_spec_arena_items.ItemOutsideCatalogIsNamespacedBySource):
    # ficam item:blitz:999902 e item:arenasweats:999903 ('Synthetic Unknown Item'), nunca item:game:
    synthetic.files['blitz/champion-1.json']['data'][0]['data']['items']['999902'] = \
        blitz_item(3, 3, 4.0, 0.1, 0.2, 0.5, 0.01, 50, 50)
    synthetic.files['arenasweats/champion-annie.html'] = sweats_champion_page(
        [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon')],
        annie_item_rows() + [sweats_item_row(999903, 'Synthetic Unknown Item', 'legendary')],
        sweats_build([223153, 223078], [447113, 443090], [223111]), boots_tiles=[223111])
    synthetic.write(base / 'intake', 'synthetic-item-offers')
    with mock.patch('tools.arena.pipeline.now', return_value='2026-12-05T10:00:00+00:00'):
        manifest = pipeline.build('synthetic-item-offers', intake_root=base / 'intake',
                                  pipeline_root=base / 'pipeline', aliases_path=base / 'synthetic-no-aliases.json')
    if not manifest['ok']:
        raise AssertionError(f'pesquisa sintética deveria ser limpa: {manifest["checks"]}')
    for schema in (1, 2):
        root = base / f'runtime-{schema}'
        built = runtime.build(manifest['run_id'], pipeline_root=base / 'pipeline', runtime_root=root, schema=schema)
        folder = root / 'runs' / built['generation']
        (root / 'current.json').write_text(json.dumps({
            'generation': built['generation'],
            'manifest_sha256': runtime_reader.file_digest(folder / 'manifest.json')}), encoding='utf-8')
        PACK_ROOTS[schema] = (root, folder / 'arena-runtime.sqlite')


def tearDownModule():
    if _HOLDER is not None:
        _HOLDER.cleanup()


class PackCase(unittest.TestCase):
    def db_items(self, schema=2):
        connection = sqlite3.connect(f'{PACK_ROOTS[schema][1].as_uri()}?mode=ro', uri=True)
        try:
            return list(connection.execute('SELECT item_id, game_id, name_en, name_pt FROM items'))
        finally:
            connection.close()

    def reader(self, schema):
        reader = ArenaRuntime.open(PACK_ROOTS[schema][0])
        self.assertIsNotNone(reader, 'pré-condição: o pacote sintético abre')
        self.addCleanup(reader.close)
        return reader


class ItemNamesOnlyGameItems(PackCase):
    def test_schema_2_item_names_are_the_game_items(self):
        rows = self.db_items()
        self.assertTrue([r for r in rows if not r[0].startswith('item:game:')],
                        'pré-condição: o pacote sintético tem itens namespaced por fonte')
        expected = {(gid, en, pt) for item_id, gid, en, pt in rows if item_id.startswith('item:game:')}
        self.assertTrue(expected)
        self.assertEqual(expected, set(self.reader(2).item_names()))

    def test_schema_1_has_no_item_names(self):
        self.assertEqual([], list(self.reader(1).item_names()))


class OfferNamesFromRealPack(PackCase):
    def test_schema_2_index_has_game_items_as_item_ids(self):
        index = offer_names(normalized, root=PACK_ROOTS[2][0])
        self.assertIsNotNone(index)
        game = [(gid, en, pt) for item_id, gid, en, pt in self.db_items() if item_id.startswith('item:game:')]
        card_keys = [k for k, ids in index.items() if any(isinstance(i, int) for i in ids)]
        for gid, en, pt in game:
            for name in (en, pt):
                if not name:
                    continue
                key = normalized(name)
                if any(c.endswith(key) for c in card_keys):
                    continue   # regra de colisão (testada acima)
                with self.subTest(name=name):
                    self.assertIn(f'item:{gid}', index.get(key, {}))

    def test_schema_2_source_namespaced_items_not_indexed(self):
        # o pacote sintético guarda item:blitz:999902 e item:arenasweats:999903 (sem nome); nenhum
        # id de item do índice pode vir de fora de item:game:
        index = offer_names(normalized, root=PACK_ROOTS[2][0])
        rows = self.db_items()
        self.assertTrue([r for r in rows if not r[0].startswith('item:game:')], 'pré-condição')
        game_ids = {f'item:{gid}' for item_id, gid, _, _ in rows if item_id.startswith('item:game:')}
        item_ids = {gid for ids in index.values() for gid in ids if isinstance(gid, str)}
        self.assertTrue(item_ids)
        self.assertLessEqual(item_ids, game_ids)
        self.assertNotIn('item:999902', item_ids)
        self.assertNotIn('item:999903', item_ids)
        self.assertNotIn(normalized('Synthetic Unknown Item'), index)

    def test_schema_1_index_has_no_items(self):
        index = offer_names(normalized, root=PACK_ROOTS[1][0])
        self.assertIsNotNone(index)
        self.assertEqual([], [gid for ids in index.values() for gid in ids if not isinstance(gid, int)])


# =============================================================================================
# Etiquetas (panel.offer_rows / item_offer_rows)
# =============================================================================================

class SyntheticOfferRuntime:
    """Interface do leitor: has_items, sources_for, augments, champion_items (formato documentado)."""

    def __init__(self, items=None, cards=None, has_items=True, covered=None):
        self.items = items or {}       # {(champion, source): [entradas]}
        self.cards = cards or {}       # {champion: {augment id: card}}
        self.has_items = has_items
        self.covered = covered         # {champion: [fontes]} (cartas)
        self.manifest = {'generation': 'synthetic', 'schema_version': 2 if has_items else 1}

    def sources_for(self, champion):
        if self.covered is not None:
            return list(self.covered.get(champion, []))
        return sorted({s for c in self.cards.get(champion, {}).values() for s in c['sources']})

    def augments(self, champion, augment_ids):
        return {gid: self.cards[champion][gid] for gid in augment_ids if gid in self.cards.get(champion, {})}

    def champion_cards(self, champion, source):
        return {gid: c for gid, c in self.cards.get(champion, {}).items() if source in c['sources']}

    def champion_items(self, champion, source):
        if not self.has_items:
            return []
        return [dict(e) for e in self.items.get((champion, source), [])]


def opgg_entries():
    return [
        # 3001 em núcleo (3 itens), prism, boots e last: vale prism_items -> 25/200 = 12,5%
        ientry('core_items', 1, [item(3001), item(3002), item(3003)], play=1000, first_place=900, pick_rate=0.5),
        ientry('prism_items', 1, [item(3001, 'prismatic')], play=200, first_place=25, pick_rate=0.1),
        ientry('boots', 1, [item(3001, 'boots')], play=200, first_place=60, pick_rate=0.1),
        ientry('last_items', 1, [item(3001)], play=200, first_place=90, pick_rate=0.1),
        # 3002 em boots e last: vale boots -> 60/200 = 30%
        ientry('boots', 2, [item(3002, 'boots')], play=200, first_place=60, pick_rate=0.1),
        ientry('last_items', 2, [item(3002)], play=200, first_place=90, pick_rate=0.1),
        # 3003 só em last (além do núcleo): 45/250 = 18%
        ientry('last_items', 3, [item(3003)], play=250, first_place=45, pick_rate=0.1),
        # 3004 só no núcleo (3 itens) e 3005 só numa entrada de prismáticos com 2 itens: nunca sozinho
        ientry('core_items', 2, [item(3004), item(3010), item(3011)], play=500, first_place=250, pick_rate=0.3),
        ientry('prism_items', 2, [item(3005), item(3006)], play=300, first_place=150, pick_rate=0.2),
    ]


def sweats_entries():
    return [
        # 3001 na build recomendada e na lista de prismáticos: vale a lista (tier A)
        ientry('recommended:core', 1, [item(3001, 'prismatic')], recommended=1),
        ientry('item-list:prismatic', 4, [item(3001, 'prismatic')], tier='A', tier_rank=4, when='early',
               avg_place=3.85, top_3_percent=0.5, games=777),
        ientry('item-list:boots', 2, [item(3002, 'boots')], tier='S', tier_rank=5, when='late',
               avg_place=4.1, top_3_percent=0.4, games=555),
        # 3007 só em recommended:* -> não listado
        ientry('recommended:core', 2, [item(3007)], recommended=2),
        ientry('recommended:boots', 1, [item(3007, 'boots')], recommended=1),
    ]


def blitz_entries():
    return [
        ientry('items', None, [item(3001, 'prismatic')], tier=2, avg_placement=3.4, num_games=432,
               top_4_percent=0.6, pick_rate=0.01),
        ientry('items', None, [item(3008, 'legendary')], tier=1, avg_placement=3.1, num_games=321,
               top_4_percent=0.65, pick_rate=0.02),
    ]


def full_items():
    return {(CHAMPION, 'opgg'): opgg_entries(), (CHAMPION, 'arenasweats'): sweats_entries(),
            (CHAMPION, 'blitz'): blitz_entries()}


def rows_for(runtime, offer_id, champion=CHAMPION, offer=None):
    result = panel.offer_rows(runtime, champion, offer or [offer_id])
    return [tuple(r) for r in result[offer_id]]


def by_label(rows):
    return {r[0]: r for r in rows}


class ItemRowsOnePerSourceFixedOrder(unittest.TestCase):
    def test_three_rows_in_panel_order(self):
        runtime = SyntheticOfferRuntime(full_items())
        for gid in (3001, 3002, 3007, 3008, 9999):
            with self.subTest(item=gid):
                self.assertEqual(LABELS, [r[0] for r in rows_for(runtime, f'item:{gid}')])

    def test_result_keyed_by_offer_id(self):
        runtime = SyntheticOfferRuntime(full_items())
        result = panel.offer_rows(runtime, CHAMPION, ['item:3001', 'item:3002'])
        self.assertEqual({'item:3001', 'item:3002'}, set(result))

    def test_item_offer_rows_matches_offer_rows(self):
        runtime = SyntheticOfferRuntime(full_items())
        direct = panel.item_offer_rows(runtime, CHAMPION, ['item:3001'])
        self.assertEqual([tuple(r) for r in direct['item:3001']], rows_for(runtime, 'item:3001'))


class OpggItemBadge(unittest.TestCase):
    def setUp(self):
        self.runtime = SyntheticOfferRuntime(full_items())

    def opgg(self, gid):
        return by_label(rows_for(self.runtime, f'item:{gid}'))['OP.GG']

    def test_prism_items_wins_over_boots_and_last(self):
        badge = str(self.opgg(3001)[1])
        self.assertIn('12,5', badge)   # 25/200
        self.assertIn('%', badge)

    def test_combined_core_entry_is_ignored(self):
        self.assertNotIn('90', str(self.opgg(3001)[1]))   # 900/1000 do núcleo não vale

    def test_boots_wins_over_last(self):
        self.assertRegex(str(self.opgg(3002)[1]), r'(?<![\d,])30(?:,0)?\s*%')   # 60/200

    def test_last_items_used_when_only_there(self):
        self.assertRegex(str(self.opgg(3003)[1]), r'(?<![\d,])18(?:,0)?\s*%')   # 45/250

    def test_item_only_in_combined_entries_is_not_listed(self):
        for gid in (3004, 3005):
            with self.subTest(item=gid):
                self.assertEqual(('OP.GG', DASH, NOT_LISTED), self.opgg(gid))

    def test_detail_says_which_list(self):
        # mesmas métricas em listas diferentes: só a lista distingue os detalhes
        same = dict(play=200, first_place=50, pick_rate=0.1)
        runtime = SyntheticOfferRuntime({(CHAMPION, 'opgg'): [
            ientry('prism_items', 1, [item(4001, 'prismatic')], **same),
            ientry('boots', 1, [item(4002, 'boots')], **same),
            ientry('last_items', 1, [item(4003)], **same)]})
        details = [by_label(rows_for(runtime, f'item:{gid}'))['OP.GG'][2] for gid in (4001, 4002, 4003)]
        self.assertEqual(3, len(set(details)), details)


class ArenaSweatsItemBadge(unittest.TestCase):
    def setUp(self):
        self.runtime = SyntheticOfferRuntime(full_items())

    def sweats(self, gid):
        return by_label(rows_for(self.runtime, f'item:{gid}'))['ArenaSweats']

    def test_badge_is_tier_from_item_list(self):
        self.assertEqual('A', str(self.sweats(3001)[1]))
        self.assertEqual('S', str(self.sweats(3002)[1]))

    def test_recommended_only_is_not_listed(self):
        self.assertEqual(('ArenaSweats', DASH, NOT_LISTED), self.sweats(3007))

    def test_no_early_late_band(self):
        for gid in (3001, 3002):
            text = f'{self.sweats(gid)[1]} {self.sweats(gid)[2]}'.lower()
            for word in ('cedo', 'tarde', 'early', 'late'):
                with self.subTest(item=gid, word=word):
                    self.assertNotIn(word, text)


class BlitzItemBadge(unittest.TestCase):
    def test_badge_is_t_tier(self):
        runtime = SyntheticOfferRuntime(full_items())
        self.assertEqual('T2', str(by_label(rows_for(runtime, 'item:3001'))['Blitz'][1]))
        self.assertEqual('T1', str(by_label(rows_for(runtime, 'item:3008'))['Blitz'][1]))


class SourcesNeverMixed(unittest.TestCase):
    def test_item_listed_only_by_blitz(self):
        rows = by_label(rows_for(SyntheticOfferRuntime(full_items()), 'item:3008'))
        self.assertEqual(('ArenaSweats', DASH, NOT_LISTED), rows['ArenaSweats'])
        self.assertEqual(('OP.GG', DASH, NOT_LISTED), rows['OP.GG'])
        self.assertEqual('T1', str(rows['Blitz'][1]))

    def test_each_row_has_only_its_source_numbers(self):
        rows = by_label(rows_for(SyntheticOfferRuntime(full_items()), 'item:3001'))
        self.assertNotIn('12,5', f'{rows["Blitz"][1]} {rows["Blitz"][2]} {rows["ArenaSweats"][1]} {rows["ArenaSweats"][2]}')
        self.assertNotIn('432', f'{rows["OP.GG"][1]} {rows["OP.GG"][2]} {rows["ArenaSweats"][2]}')     # jogos Blitz
        self.assertNotIn('777', f'{rows["OP.GG"][1]} {rows["OP.GG"][2]} {rows["Blitz"][2]}')          # jogos ArenaSweats


class AbsenceReasons(unittest.TestCase):
    def test_source_without_items_for_champion(self):
        items = full_items()
        del items[(CHAMPION, 'opgg')]
        # OP.GG cobre o campeão nas cartas, mas não tem itens dele
        runtime = SyntheticOfferRuntime(items, covered={CHAMPION: ['opgg', 'blitz', 'arenasweats']})
        self.assertEqual(('OP.GG', DASH, NO_CHAMPION), by_label(rows_for(runtime, 'item:3001'))['OP.GG'])

    def test_champion_without_items_anywhere(self):
        runtime = SyntheticOfferRuntime(full_items())
        self.assertEqual([(label, DASH, NO_CHAMPION) for label in LABELS], rows_for(runtime, 'item:3001', champion=77))

    def test_pack_without_builds(self):
        runtime = SyntheticOfferRuntime(full_items(), has_items=False)
        self.assertEqual([(label, DASH, NO_BUILDS) for label in LABELS], rows_for(runtime, 'item:3001'))

    def test_absence_is_never_zero(self):
        runtime = SyntheticOfferRuntime(full_items())
        for gid in (3004, 3007, 9999):
            for row in rows_for(runtime, f'item:{gid}'):
                for cell in row[1:]:
                    with self.subTest(item=gid, source=row[0]):
                        self.assertNotRegex(str(cell), r'(?<![\d,.])0(?:[,.]0+)?\s*%?(?![\d,.])')


class MixedOfferAndCards(unittest.TestCase):
    def runtime(self, has_items=True):
        # carta 3001 só na OP.GG; item 3001 com dados nas três fontes (Blitz T2)
        cards = {CHAMPION: {3001: card('Synthetic Card 3001', 'gold', opgg={'win_rate': 0.55, 'play': 100,
                                                                            'pick_rate': 0.10})}}
        return SyntheticOfferRuntime(full_items(), cards=cards, has_items=has_items,
                                     covered={CHAMPION: ['opgg', 'blitz', 'arenasweats']})

    def test_card_and_item_with_same_number_get_own_rows(self):
        result = panel.offer_rows(self.runtime(), CHAMPION, [3001, 'item:3001'])
        card_rows = by_label([tuple(r) for r in result[3001]])
        item_rows = by_label([tuple(r) for r in result['item:3001']])
        self.assertIn('55', str(card_rows['OP.GG'][1]))
        self.assertEqual(('Blitz', DASH, 'não listada'), card_rows['Blitz'])
        self.assertEqual(('ArenaSweats', DASH, 'não listada'), card_rows['ArenaSweats'])
        self.assertEqual('T2', str(item_rows['Blitz'][1]))
        self.assertIn('12,5', str(item_rows['OP.GG'][1]))

    def test_card_rows_do_not_depend_on_items(self):
        with_items = panel.offer_rows(self.runtime(True), CHAMPION, [3001])[3001]
        without = panel.offer_rows(self.runtime(False), CHAMPION, [3001])[3001]
        self.assertEqual([tuple(r) for r in without], [tuple(r) for r in with_items])

    def test_card_rows_same_alone_or_with_item(self):
        alone = panel.offer_rows(self.runtime(), CHAMPION, [3001])[3001]
        mixed = panel.offer_rows(self.runtime(), CHAMPION, ['item:3002', 3001])[3001]
        self.assertEqual([tuple(r) for r in alone], [tuple(r) for r in mixed])


if __name__ == '__main__':
    unittest.main()
