"""Testes de especificação da aba "Itens" do painel TAB da Arena.

Fonte das expectativas:
- docs/arena/design.md, "Painel (TAB)" e o bloco "Implementado em 10/12/2026":
  OP.GG = 3 núcleos de maior `play`, botas e prismáticos na ordem da lista, selo = 1º lugar
  (`first_place/play`), detalhe com `pick_rate` e jogos; ArenaSweats = build recomendada (só
  `recommended:core`), prismáticos e botas na ordem da página, selo = tier, detalhe com média, top 3,
  jogos e fase ("cedo"/"tarde"); Blitz = por `tier` e colocação média, em prismáticos, botas e
  lendários, "Sem grupo" (até 2); até 4 linhas por grupo; esquema 1 -> "Este pacote de dados ainda
  não tem builds."
- docs/arena/design.md, "Builds de Arena": `win` e `total_place` sem derivação; ausência = "não
  listado"; grupo `conflict`/`unattested` na Blitz; listas `core_items`/`boots`/`prism_items`/
  `last_items`, `items`, `item-list:<kind>`, `recommended:core|prismatic|boots`.
- tools/arena/runtime_reader.py, docstring de `champion_items` (formato das entradas).
- CLAUDE.md: nunca misturar fontes; indefinido fica indefinido.
- Pedido do coordenador (títulos dos grupos, selo "T<tier>", '—' para ausência, abas do painel).

RESTRIÇÃO: nenhum teste cria tk.Tk() ou Toplevel. ArenaPanel é instanciado com __new__ e um
módulo tk falso (ou com tkinter.Toplevel/Frame trocados por mocks). Tudo sintético, sem rede.
"""
import re
import unittest
from unittest import mock

from tools.arena import panel
from tests.test_spec_arena_panel import FakeRuntime as SyntheticCardsRuntime, card, contradicting_cards, entry

CHAMPION = 24
DASH = '—'


# --------------------------------------------------------------------------------------------
# Runtime sintético no formato de ArenaRuntime.champion_items
# --------------------------------------------------------------------------------------------

def item(gid, group=None):
    # nomes com <id> delimitado para não confundir 1 com 12 ao procurar no texto
    return {'game_id': gid, 'item_id': f'item:game:{gid}', 'name_en': f'Synthetic item <{gid}>',
            'name_pt': f'Item sintético <{gid}>', 'group': group}


def ientry(list_name, position, items, **metrics):
    return {'list': list_name, 'position': position, 'items': items,
            'metrics': {m: entry(v) for m, v in metrics.items()}, 'lists': None}


class SyntheticItemsRuntime(SyntheticCardsRuntime):
    def __init__(self, items=None, has_items=True, cards=None):
        super().__init__(cards or {})
        self.items = items or {}          # {(champion, source): [entradas]}
        self.has_items = has_items
        self.manifest = {'generation': 'synthetic', 'schema_version': 2 if has_items else 1}
        self.calls = []

    def champion_items(self, champion, source):
        self.calls.append((champion, source))
        if not self.has_items:
            return []
        return [dict(e) for e in self.items.get((champion, source), [])]


def gids(row):
    return [int(x) for x in re.findall(r'<(\d+)>', row['name'])]


def titles(view):
    return [title for title, _ in view['groups']]


def group_rows(view, title):
    for name, rows in view['groups']:
        if name == title:
            return rows
    raise AssertionError(f'grupo {title!r} ausente: {titles(view)}')


def group_ids(view, title):
    return [gids(row)[0] for row in group_rows(view, title)]


def row_text(row):
    return f"{row['name']} {row['badge']} {row['detail']}"


# --------------------------------------------------------------------------------------------
# Dados sintéticos por fonte (ordens calculadas à mão nos comentários)
# --------------------------------------------------------------------------------------------

def opgg_entries():
    core = [  # (position, play) -> 3 de maior play: pos2 (300), pos5 (250), pos4 (200)
        (1, 100), (2, 300), (3, 50), (4, 200), (5, 250)]
    out = [ientry('core_items', pos, [item(1000 + pos * 10 + k) for k in (1, 2, 3)],
                  play=play, first_place=play // 10, pick_rate=0.05, win=play // 2, total_place=play * 4)
           for pos, play in core]
    # botas fora de ordem na entrada; na lista: 2001..2004 (posições 1..4)
    for pos in (3, 1, 2, 5, 4, 6):
        out.append(ientry('boots', pos, [item(2000 + pos, 'boots')], play=100, first_place=10, pick_rate=0.1))
    for pos in (6, 2, 4, 1, 5, 3):
        out.append(ientry('prism_items', pos, [item(3000 + pos, 'prismatic')], play=100, first_place=10,
                          pick_rate=0.1))
    out.append(ientry('last_items', 1, [item(4001)], play=999, first_place=99, pick_rate=0.9))
    return out


def blitz_entries():
    data = [  # (gid, grupo atestado, tier, colocação média)
        (5001, 'prismatic', 2, 3.0), (5002, 'prismatic', 1, 4.0), (5003, 'prismatic', 1, 3.5),
        (5004, 'prismatic', 3, 2.0), (5005, 'prismatic', 2, 3.9), (5006, 'prismatic', 4, 1.0),
        (5101, 'boots', 1, 4.2), (5102, 'boots', 1, 4.1),
        (5201, 'legendary', 2, 3.0), (5202, 'legendary', 1, 3.8),
        (5301, 'unattested', 1, 3.0), (5302, 'unattested', 2, 1.0), (5303, 'conflict', 1, 2.5)]
    return [ientry('items', None, [item(gid, group)], tier=tier, avg_placement=place, num_games=500,
                   top_4_percent=0.6, pick_rate=0.01)
            for gid, group, tier, place in reversed(data)]


def sweats_entries():
    out = []
    # build recomendada: posições 1..3 = 6003, 6001, 6002 (entrada fora de ordem)
    for pos, gid in ((3, 6002), (1, 6003), (2, 6001)):
        out.append(ientry('recommended:core', pos, [item(gid, 'legendary')], recommended=pos))
    out.append(ientry('recommended:prismatic', 1, [item(6901, 'prismatic')], recommended=1))
    out.append(ientry('recommended:boots', 1, [item(6902, 'boots')], recommended=1))
    # prismáticos na posição da página: 4, 7, 10, 12, 15 -> 6104, 6107, 6110, 6112
    for pos, when in ((10, 'late'), (4, 'early'), (15, 'late'), (7, 'late'), (12, 'early')):
        out.append(ientry('item-list:prismatic', pos, [item(6100 + pos, 'prismatic')], tier='A', tier_rank=4,
                          when=when, avg_place=3.85, top_3_percent=0.5, games=777))
    for pos in (20, 18):
        out.append(ientry('item-list:boots', pos, [item(6200 + pos, 'boots')], tier='S', tier_rank=5,
                          avg_place=4.1, top_3_percent=0.4, games=555))
    out.append(ientry('item-list:legendary', 30, [item(6330, 'legendary')], tier='S+', tier_rank=6,
                      avg_place=3.0, top_3_percent=0.6, games=999))
    return out


def full_runtime(**kw):
    return SyntheticItemsRuntime({(CHAMPION, 'opgg'): opgg_entries(), (CHAMPION, 'blitz'): blitz_entries(),
                                  (CHAMPION, 'arenasweats'): sweats_entries()}, **kw)


# ============================================================================================
# best_items: pacote sem itens / fonte sem cobertura
# ============================================================================================

class PackWithoutItemsHasNoBuilds(unittest.TestCase):
    # design.md "Com pacote de esquema 1: Este pacote de dados ainda não tem builds."
    def test_has_items_false_and_no_groups(self):
        runtime = full_runtime(has_items=False)
        for source in panel.SOURCES:
            with self.subTest(source=source):
                view = panel.best_items(runtime, CHAMPION, source)
                self.assertFalse(view['has_items'])
                self.assertEqual([], view['groups'])

    def test_view_names_the_source(self):
        for source in panel.SOURCES:
            with self.subTest(source=source):
                self.assertEqual(source, panel.best_items(full_runtime(), CHAMPION, source)['source'])


class SourceWithoutChampionItemsIsNotCovered(unittest.TestCase):
    def test_champion_absent_from_source_is_not_covered(self):
        runtime = SyntheticItemsRuntime({(CHAMPION, 'blitz'): blitz_entries()})
        for source in ('opgg', 'arenasweats'):
            with self.subTest(source=source):
                view = panel.best_items(runtime, CHAMPION, source)
                self.assertTrue(view['has_items'])
                self.assertFalse(view['covered'])
                self.assertEqual([], [r for _, rows in view['groups'] for r in rows])

    def test_unknown_champion_is_not_covered(self):
        for source in panel.SOURCES:
            with self.subTest(source=source):
                self.assertFalse(panel.best_items(full_runtime(), 99999, source)['covered'])

    def test_covered_source_reports_covered(self):
        for source in panel.SOURCES:
            with self.subTest(source=source):
                self.assertTrue(panel.best_items(full_runtime(), CHAMPION, source)['covered'])


class SourcesNeverMix(unittest.TestCase):
    def test_only_the_requested_source_is_read(self):
        runtime = full_runtime()
        for source in panel.SOURCES:
            runtime.calls.clear()
            panel.best_items(runtime, CHAMPION, source)
            with self.subTest(source=source):
                self.assertTrue(runtime.calls)
                self.assertEqual({source}, {s for _, s in runtime.calls})

    def test_other_sources_do_not_change_the_view(self):
        garbage = [ientry('items', None, [item(9999, 'prismatic')], tier=1, avg_placement=1.0)]
        for source in panel.SOURCES:
            other = {(CHAMPION, s): garbage for s in panel.SOURCES if s != source}
            mixed = SyntheticItemsRuntime({**other, (CHAMPION, source): full_runtime().items[(CHAMPION, source)]})
            with self.subTest(source=source):
                self.assertEqual(panel.best_items(full_runtime(), CHAMPION, source),
                                 panel.best_items(mixed, CHAMPION, source))


# ============================================================================================
# OP.GG
# ============================================================================================

class OpggGroups(unittest.TestCase):
    def setUp(self):
        self.view = panel.best_items(full_runtime(), CHAMPION, 'opgg')

    def test_group_titles_in_order(self):
        self.assertEqual(['Núcleos mais jogados', 'Botas', 'Prismáticos'], titles(self.view))

    def test_cores_are_the_three_most_played(self):
        # play: pos2 300 > pos5 250 > pos4 200
        rows = group_rows(self.view, 'Núcleos mais jogados')
        self.assertEqual([[1021, 1022, 1023], [1051, 1052, 1053], [1041, 1042, 1043]], [gids(r) for r in rows])

    def test_boots_in_list_position_order_up_to_four(self):
        self.assertEqual([2001, 2002, 2003, 2004], group_ids(self.view, 'Botas'))

    def test_prismatics_in_list_position_order_up_to_four(self):
        self.assertEqual([3001, 3002, 3003, 3004], group_ids(self.view, 'Prismáticos'))

    def test_last_items_are_not_shown(self):
        shown = {g for _, rows in self.view['groups'] for r in rows for g in gids(r)}
        self.assertNotIn(4001, shown)

    def test_core_detail_shows_games(self):
        self.assertIn('300', group_rows(self.view, 'Núcleos mais jogados')[0]['detail'])

    def test_uses_portuguese_names_by_default(self):
        name = group_rows(self.view, 'Botas')[0]['name']
        self.assertIn('Item sintético', name)
        self.assertNotIn('Synthetic item', name)


class OpggBadgeIsFirstPlace(unittest.TestCase):
    def badge(self, **metrics):
        runtime = SyntheticItemsRuntime({(CHAMPION, 'opgg'): [ientry('boots', 1, [item(2001, 'boots')], **metrics)]})
        return group_rows(panel.best_items(runtime, CHAMPION, 'opgg'), 'Botas')[0]

    def test_badge_is_first_place_over_play_in_percent_with_comma(self):
        badge = str(self.badge(play=200, first_place=25, pick_rate=0.1)['badge'])   # 25/200 = 12,5%
        self.assertIn('12,5', badge)
        self.assertIn('%', badge)

    def test_zero_play_gives_dash(self):
        self.assertEqual(DASH, self.badge(play=0, first_place=0, pick_rate=0.1)['badge'])

    def test_absent_play_gives_dash(self):
        self.assertEqual(DASH, self.badge(first_place=5, pick_rate=0.1)['badge'])

    def test_absent_first_place_gives_dash(self):
        self.assertEqual(DASH, self.badge(play=200, pick_rate=0.1)['badge'])

    def test_win_and_total_place_are_never_turned_into_rates(self):
        # first_place 30/200 = 15,0%; win 50/200 = 25% e total_place 700/200 = 3,5 não podem aparecer
        text = row_text(self.badge(play=200, first_place=30, win=50, total_place=700, pick_rate=0.1))
        for derived in ('25,0', '25%', '3,5'):
            with self.subTest(derived=derived):
                self.assertNotIn(derived, text)

    def test_absent_pick_rate_shows_dash_in_detail(self):
        self.assertIn(DASH, self.badge(play=200, first_place=30)['detail'])


# ============================================================================================
# ArenaSweats
# ============================================================================================

class ArenaSweatsGroups(unittest.TestCase):
    def setUp(self):
        self.view = panel.best_items(full_runtime(), CHAMPION, 'arenasweats')

    def test_group_titles_in_order(self):
        self.assertEqual(['Build recomendada', 'Prismáticos', 'Botas'], titles(self.view))

    def test_recommended_build_is_one_row_with_core_items_in_order(self):
        rows = group_rows(self.view, 'Build recomendada')
        self.assertEqual(1, len(rows))
        self.assertEqual([6003, 6001, 6002], gids(rows[0]))   # posições 1, 2, 3

    def test_recommended_build_uses_only_the_core_cell(self):
        row = group_rows(self.view, 'Build recomendada')[0]
        self.assertNotIn(6901, gids(row))
        self.assertNotIn(6902, gids(row))

    def test_prismatics_in_page_order_up_to_four(self):
        self.assertEqual([6104, 6107, 6110, 6112], group_ids(self.view, 'Prismáticos'))

    def test_boots_in_page_order(self):
        self.assertEqual([6218, 6220], group_ids(self.view, 'Botas'))

    def test_badge_is_published_tier(self):
        self.assertEqual('A', str(group_rows(self.view, 'Prismáticos')[0]['badge']))
        self.assertEqual('S', str(group_rows(self.view, 'Botas')[0]['badge']))

    def test_when_is_translated(self):
        rows = {gids(r)[0]: r['detail'] for r in group_rows(self.view, 'Prismáticos')}
        self.assertIn('cedo', rows[6104])     # early
        self.assertIn('tarde', rows[6107])    # late
        for detail in rows.values():
            self.assertNotIn('early', detail.lower())
            self.assertNotIn('late', detail.lower())

    def test_detail_shows_games(self):
        self.assertIn('777', group_rows(self.view, 'Prismáticos')[0]['detail'])

    def test_absent_average_place_shows_dash(self):
        runtime = SyntheticItemsRuntime({(CHAMPION, 'arenasweats'): [
            ientry('item-list:boots', 1, [item(6201, 'boots')], tier='B', top_3_percent=0.4, games=10)]})
        row = group_rows(panel.best_items(runtime, CHAMPION, 'arenasweats'), 'Botas')[0]
        self.assertIn(DASH, row['detail'])


# ============================================================================================
# Blitz
# ============================================================================================

class BlitzGroups(unittest.TestCase):
    def setUp(self):
        self.view = panel.best_items(full_runtime(), CHAMPION, 'blitz')

    def test_group_titles_in_order_with_ungrouped(self):
        self.assertEqual(['Prismáticos', 'Botas', 'Lendários', 'Sem grupo'], titles(self.view))

    def test_prismatics_by_tier_then_average_placement(self):
        # (1;3,5) 5003, (1;4,0) 5002, (2;3,0) 5001, (2;3,9) 5005 ... (3) 5004, (4) 5006 fora
        self.assertEqual([5003, 5002, 5001, 5005], group_ids(self.view, 'Prismáticos'))

    def test_boots_and_legendaries_by_attested_group(self):
        self.assertEqual([5102, 5101], group_ids(self.view, 'Botas'))
        self.assertEqual([5202, 5201], group_ids(self.view, 'Lendários'))

    def test_unattested_and_conflict_only_in_ungrouped_at_most_two(self):
        # 5303 (1;2,5), 5301 (1;3,0), 5302 (2) fora pelo limite de 2
        self.assertEqual([5303, 5301], group_ids(self.view, 'Sem grupo'))
        elsewhere = {g for t, rows in self.view['groups'] if t != 'Sem grupo' for r in rows for g in gids(r)}
        self.assertFalse(elsewhere & {5301, 5302, 5303})

    def test_no_ungrouped_title_without_ungrouped_items(self):
        entries = [e for e in blitz_entries() if e['items'][0]['group'] not in ('unattested', 'conflict')]
        view = panel.best_items(SyntheticItemsRuntime({(CHAMPION, 'blitz'): entries}), CHAMPION, 'blitz')
        self.assertNotIn('Sem grupo', titles(view))

    def test_badge_is_t_tier(self):
        self.assertEqual('T1', str(group_rows(self.view, 'Prismáticos')[0]['badge']))
        self.assertEqual('T2', str(group_rows(self.view, 'Prismáticos')[2]['badge']))


# ============================================================================================
# Limite de linhas
# ============================================================================================

class RowsLimit(unittest.TestCase):
    def test_default_is_four_per_group(self):
        for source in panel.SOURCES:
            with self.subTest(source=source):
                view = panel.best_items(full_runtime(), CHAMPION, source)
                for title, rows in view['groups']:
                    self.assertLessEqual(len(rows), 4, title)

    def test_rows_argument_caps_every_group(self):
        cases = {'opgg': {'Núcleos mais jogados': 2, 'Botas': 2, 'Prismáticos': 2},
                 'blitz': {'Prismáticos': 2, 'Botas': 2, 'Lendários': 2},
                 'arenasweats': {'Prismáticos': 2, 'Botas': 2}}
        for source, expected in cases.items():
            view = panel.best_items(full_runtime(), CHAMPION, source, rows=2)
            for title, count in expected.items():
                with self.subTest(source=source, group=title):
                    self.assertEqual(count, len(group_rows(view, title)))

    def test_opgg_never_more_than_three_cores(self):
        view = panel.best_items(full_runtime(), CHAMPION, 'opgg', rows=10)
        self.assertEqual(3, len(group_rows(view, 'Núcleos mais jogados')))


# ============================================================================================
# ArenaPanel (sem Tk real)
# ============================================================================================

class FakeWidget:
    def __init__(self, parent=None, **kw):
        self.kw, self.children, self.parent = kw, [], parent
        if parent is not None:
            parent.children.append(self)

    def pack(self, *a, **k):
        pass

    def bind(self, *a, **k):
        pass

    def configure(self, **kw):
        self.kw.update(kw)

    def destroy(self):
        if self.parent is not None and self in self.parent.children:
            self.parent.children.remove(self)

    def winfo_children(self):
        return list(self.children)

    def winfo_reqheight(self):
        return 100


class FakeTk:
    Frame = FakeWidget
    Label = FakeWidget


def texts(widget):
    out = [widget.kw['text']] if 'text' in widget.kw else []
    for child in widget.children:
        out.extend(texts(child))
    return out


def panel_runtime(**kw):
    runtime = full_runtime(**kw)
    runtime.cards = {CHAMPION: contradicting_cards()}
    return runtime


def make_panel(runtime):
    from tools.arena.overlay import ArenaPanel
    obj = ArenaPanel.__new__(ArenaPanel)
    obj.tk, obj.root, obj.host, obj.log = FakeTk, None, mock.Mock(), mock.Mock()
    obj.runtime, obj.source_index, obj.tab, obj.drawn = runtime, 0, 'cards', None
    obj.window = mock.MagicMock()
    obj.window.state.return_value = 'normal'
    obj.frame = FakeWidget()
    obj.tags, obj.tag_drawn, obj.offer_cache = [], [], (None, None)
    return obj


GAME = {'x': 0, 'y': 0}


class PanelStartsOnCards(unittest.TestCase):
    def test_init_starts_on_cards_tab(self):
        from tools.arena.overlay import ArenaPanel
        with mock.patch('tkinter.Toplevel'), mock.patch('tkinter.Frame'):
            obj = ArenaPanel(None, mock.Mock(), runtime=panel_runtime())
        self.assertEqual('cards', obj.tab)


class PanelTabSwitching(unittest.TestCase):
    def setUp(self):
        self.obj = make_panel(panel_runtime())
        self.obj.draw = mock.Mock()

    def tick(self):
        self.obj.update(CHAMPION, 'Jax', GAME, True)

    def test_show_items_changes_tab_and_redraws(self):
        self.tick()
        self.tick()
        self.assertEqual(1, self.obj.draw.call_count)
        self.obj.show_tab('items')
        self.assertEqual('items', self.obj.tab)
        self.tick()
        self.assertEqual(2, self.obj.draw.call_count)

    def test_back_to_cards_redraws(self):
        self.tick()
        self.obj.show_tab('items')
        self.tick()
        self.obj.show_tab('cards')
        self.tick()
        self.assertEqual('cards', self.obj.tab)
        self.assertEqual(3, self.obj.draw.call_count)

    def test_cycling_source_keeps_the_tab(self):
        self.obj.show_tab('items')
        for _ in range(len(panel.SOURCES)):
            self.obj.cycle_source()
            with self.subTest(source=self.obj.source):
                self.assertEqual('items', self.obj.tab)


class PanelDrawsEachTab(unittest.TestCase):
    def drawn(self, tab, runtime=None, source_index=0):
        obj = make_panel(runtime or panel_runtime())
        obj.source_index = source_index
        obj.show_tab(tab)
        obj.draw(CHAMPION, 'Jax')
        return ' | '.join(texts(obj.frame))

    def test_cards_tab_still_shows_cards(self):
        text = self.drawn('cards')
        self.assertIn('Synthetic A', text)
        self.assertNotIn('Item sintético', text)

    def test_items_tab_shows_items_not_cards(self):
        for index, source in enumerate(panel.SOURCES):
            with self.subTest(source=source):
                text = self.drawn('items', source_index=index)
                self.assertIn('Item sintético', text)
                self.assertNotIn('Synthetic A', text)

    def test_both_tab_names_are_shown(self):
        text = self.drawn('items')
        self.assertIn('Cartas', text)
        self.assertIn('Itens', text)

    def test_pack_without_items_shows_no_builds_message(self):
        self.assertIn('Este pacote de dados ainda não tem builds.', self.drawn('items', panel_runtime(has_items=False)))

    def test_source_without_champion_items_says_so(self):
        runtime = panel_runtime()
        runtime.items = {}
        text = self.drawn('items', runtime)
        self.assertIn('não tem itens', text)
        self.assertNotIn('Este pacote de dados ainda não tem builds.', text)


if __name__ == '__main__':
    unittest.main()
