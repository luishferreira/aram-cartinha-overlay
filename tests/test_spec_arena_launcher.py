"""Testes de especificação: aba "Arena" do launcher (funções puras + análise estática, sem Tk).

Regras:
- docs/architecture-decisions.md, "Arena no mesmo app", Ampliação de 10/12/2026 (janela do
  launcher importa só tools.arena.launcher, dentro da proteção da aba; falha não derruba).
- docs/arena/design.md, "Aba Arena no launcher (10/12/2026)": uma fonte por vez, ordens,
  tier 1 melhor, 1º lugar OP.GG = first_place/play (única derivação), win/total_place sem
  derivação, pick_rate da Blitz com o nome publicado.
- design.md "Fontes": cada métrica com nome e unidade originais; nada somado/promediado.
- Unidades (design.md): ratio_0_1 -> valores percentuais vêm como fração 0..1.
- Pedido do coordenador: mapeamento de colunas, formato pt-BR, detalhe, ValueError.
Nenhum teste cria janela Tk.
"""
import ast
from pathlib import Path
import re
import unittest

from tools.arena import launcher

ROOT = Path(__file__).resolve().parents[1]
DASH = '—'
# ordem das colunas de cells(): Tier, Média, Top, 1º lugar, Escolha/pick, Jogos
TIER, PLACE, TOP, FIRST, PICK, GAMES = range(6)


def m(**metrics):
    """Métricas no formato de champion_metrics: {métrica: {'value': v}}."""
    return {name: {'value': value} for name, value in metrics.items()}


def synthetic_full_champion():
    # um campeão com as três fontes e valores distintos em cada uma (detecta mistura)
    return {
        'arenasweats': m(avg_place=2.81, top_3_percent=0.668, win_percent_1st=0.241,
                         pick_percent=0.105, games=13232),
        'blitz': m(tier=2, avg_placement=3.456, top_4_percent=0.612, top_1_percent=0.173,
                   pick_rate=0.0064, num_games=1234567),
        'opgg': m(tier=1, rank=4, win=500, total_place=3000, first_place=167, play=1000,
                  pick_rate=0.093),
    }


def ids(rows):
    return [r['champion_id'] for r in rows]


def row_for(rows, gid):
    return next(r for r in rows if r['champion_id'] == gid)


class UnknownSourceTests(unittest.TestCase):
    def test_unknown_source_raises_value_error(self):
        champions = {1: ('Sintético', 'Synthetic', synthetic_full_champion())}
        with self.assertRaises(ValueError):
            launcher.champion_rows(champions, 'mobalytics')


class ConstantsTests(unittest.TestCase):
    def test_sources_are_the_three_in_order(self):
        self.assertEqual(('arenasweats', 'blitz', 'opgg'), tuple(launcher.SOURCES))

    def test_orders(self):
        self.assertEqual(('Ranking da fonte', 'Colocação média', 'Nome'), tuple(launcher.ORDERS))

    def test_top_header_per_source(self):
        self.assertEqual('Top 3', launcher.TOP_HEADER['arenasweats'])
        self.assertEqual('Top 4', launcher.TOP_HEADER['blitz'])

    def test_blitz_pick_header_keeps_published_name(self):
        self.assertEqual('pick_rate', launcher.PICK_HEADER['blitz'])
        self.assertEqual('Escolha', launcher.PICK_HEADER['arenasweats'])
        self.assertEqual('Escolha', launcher.PICK_HEADER['opgg'])


class ColumnsPerSourceTests(unittest.TestCase):
    """Mapeamento de colunas e formato pt-BR; mesmo campeão com as três fontes (sem mistura)."""

    def cells_of(self, source, metrics):
        champions = {7: ('Sintético', 'Synthetic', metrics)}
        rows = launcher.champion_rows(champions, source)
        return list(launcher.cells(source, row_for(rows, 7)))

    def test_arenasweats_columns(self):
        # sem tier; 2.81 -> '2,81'; 0.668 -> '66,8%'; 0.241 -> '24,1%'; 0.105 -> '10,5%'; 13232 -> '13.232'
        self.assertEqual([DASH, '2,81', '66,8%', '24,1%', '10,5%', '13.232'],
                         self.cells_of('arenasweats', synthetic_full_champion()))

    def test_blitz_columns(self):
        # tier 2 -> 'T2'; 3.456 -> '3,46'; 0.612 -> '61,2%'; 0.173 -> '17,3%'; 0.0064 -> '0,6%';
        # 1234567 -> '1.234.567'
        self.assertEqual(['T2', '3,46', '61,2%', '17,3%', '0,6%', '1.234.567'],
                         self.cells_of('blitz', synthetic_full_champion()))

    def test_opgg_columns(self):
        # média e top '—' (win/total_place não derivados); 1º = 167/1000 = 16,7%; 0.093 -> '9,3%';
        # play 1000 -> '1.000'
        self.assertEqual(['T1', DASH, DASH, '16,7%', '9,3%', '1.000'],
                         self.cells_of('opgg', synthetic_full_champion()))

    def test_opgg_first_place_with_zero_play_is_dash(self):
        metrics = {'opgg': m(tier=3, first_place=5, play=0, pick_rate=0.01)}
        self.assertEqual(DASH, self.cells_of('opgg', metrics)[FIRST])

    def test_opgg_first_place_without_play_is_dash(self):
        metrics = {'opgg': m(tier=3, first_place=5, pick_rate=0.01)}
        self.assertEqual(DASH, self.cells_of('opgg', metrics)[FIRST])

    def test_opgg_first_place_without_first_place_is_dash(self):
        metrics = {'opgg': m(tier=3, play=100, pick_rate=0.01)}
        self.assertEqual(DASH, self.cells_of('opgg', metrics)[FIRST])

    def test_opgg_place_and_top_never_derived_from_win_or_total_place(self):
        # mesmo com win/total_place/play presentes, nenhuma média ou top é calculada
        metrics = {'opgg': m(tier=2, win=40, total_place=350, play=100, first_place=10)}
        cells = self.cells_of('opgg', metrics)
        self.assertEqual((DASH, DASH), (cells[PLACE], cells[TOP]))

    def test_missing_metric_is_dash_not_zero(self):
        # Blitz sem top_1_percent e sem pick_rate -> '—', nunca '0,0%'
        metrics = {'blitz': m(tier=1, avg_placement=3.3, top_4_percent=0.6, num_games=10)}
        cells = self.cells_of('blitz', metrics)
        self.assertEqual((DASH, DASH), (cells[FIRST], cells[PICK]))

    def test_small_count_has_no_separator(self):
        metrics = {'arenasweats': m(games=999, top_3_percent=0.5)}
        self.assertEqual('999', self.cells_of('arenasweats', metrics)[GAMES])

    def test_champion_without_source_data_has_only_dashes(self):
        # só Blitz; na ArenaSweats e na OP.GG tudo '—' (nunca valores da Blitz nem zero)
        metrics = {'blitz': m(tier=1, avg_placement=3.3, top_4_percent=0.6, top_1_percent=0.2,
                              pick_rate=0.01, num_games=50)}
        for source in ('arenasweats', 'opgg'):
            with self.subTest(source=source):
                self.assertEqual([DASH] * 6, self.cells_of(source, metrics))


class NumbersTests(unittest.TestCase):
    def test_opgg_unpublished_metrics_are_none(self):
        values = launcher.numbers('opgg', synthetic_full_champion()['opgg'])
        self.assertIsNone(values['place'])
        self.assertIsNone(values['top'])

    def test_opgg_first_is_first_place_over_play(self):
        # 167 / 1000 = 0.167
        values = launcher.numbers('opgg', synthetic_full_champion()['opgg'])
        self.assertAlmostEqual(0.167, values['first'])

    def test_ranking_key_without_metric_sorts_after_with_metric(self):
        for source, metrics in (('arenasweats', m(top_3_percent=0.01)),
                                ('blitz', m(tier=5, avg_placement=7.9)),
                                ('opgg', m(tier=5, rank=999))):
            with self.subTest(source=source):
                with_data = launcher.ranking_key(source, launcher.numbers(source, metrics))
                without = launcher.ranking_key(source, launcher.numbers(source, {}))
                self.assertLess(with_data, without)


def synthetic_population():
    # 4 campeões; cada fonte com um sem dado (sempre no fim)
    return {
        1: ('Alfa', 'Alpha', {'arenasweats': m(top_3_percent=0.50),
                              'blitz': m(tier=2, avg_placement=3.00),
                              'opgg': m(tier=1, rank=5)}),
        2: ('Beta', 'Beta', {'arenasweats': m(top_3_percent=0.70),
                             'blitz': m(tier=1, avg_placement=3.60),
                             'opgg': m(tier=1, rank=2)}),
        3: ('Gama', 'Gamma', {'arenasweats': m(top_3_percent=0.60),
                              'blitz': m(tier=1, avg_placement=3.40),
                              'opgg': m(tier=3, rank=1)}),
        4: ('Delta', 'Delta', {}),
    }


class EveryChampionInEverySourceTests(unittest.TestCase):
    def test_all_champions_listed_for_every_source(self):
        champions = synthetic_population()
        for source in launcher.SOURCES:
            for order in launcher.ORDERS:
                with self.subTest(source=source, order=order):
                    rows = launcher.champion_rows(champions, source, order)
                    self.assertEqual(sorted(champions), sorted(ids(rows)))

    def test_champion_without_data_goes_last_in_source_ranking(self):
        champions = synthetic_population()
        for source in launcher.SOURCES:
            with self.subTest(source=source):
                rows = launcher.champion_rows(champions, source, 'Ranking da fonte')
                self.assertEqual(4, ids(rows)[-1])


class SourceRankingTests(unittest.TestCase):
    def test_arenasweats_by_top3_higher_first(self):
        # 0.70 (2) > 0.60 (3) > 0.50 (1); 4 sem dado
        rows = launcher.champion_rows(synthetic_population(), 'arenasweats', 'Ranking da fonte')
        self.assertEqual([2, 3, 1, 4], ids(rows))

    def test_arenasweats_tier_column_is_dash(self):
        rows = launcher.champion_rows(synthetic_population(), 'arenasweats')
        self.assertTrue(all(launcher.cells('arenasweats', r)[TIER] == DASH for r in rows))

    def test_blitz_by_tier_then_lower_average_placement(self):
        # T1: 3 (3,40) antes de 2 (3,60); depois T2: 1; 4 sem dado
        rows = launcher.champion_rows(synthetic_population(), 'blitz', 'Ranking da fonte')
        self.assertEqual([3, 2, 1, 4], ids(rows))

    def test_opgg_by_tier_then_lower_rank(self):
        # T1: 2 (rank 2) antes de 1 (rank 5); depois T3: 3 (rank 1 não supera o tier); 4 sem dado
        rows = launcher.champion_rows(synthetic_population(), 'opgg', 'Ranking da fonte')
        self.assertEqual([2, 1, 3, 4], ids(rows))

    def test_default_order_is_source_ranking(self):
        champions = synthetic_population()
        for source in launcher.SOURCES:
            with self.subTest(source=source):
                self.assertEqual(ids(launcher.champion_rows(champions, source, 'Ranking da fonte')),
                                 ids(launcher.champion_rows(champions, source)))


class AveragePlacementOrderTests(unittest.TestCase):
    def test_blitz_lower_placement_first_missing_last(self):
        # 3,00 (1) < 3,40 (3) < 3,60 (2); 4 sem valor
        rows = launcher.champion_rows(synthetic_population(), 'blitz', 'Colocação média')
        self.assertEqual([1, 3, 2, 4], ids(rows))

    def test_arenasweats_uses_its_own_avg_place(self):
        champions = {
            10: ('Um', 'One', {'arenasweats': m(avg_place=4.10), 'blitz': m(avg_placement=1.0)}),
            11: ('Dois', 'Two', {'arenasweats': m(avg_place=2.90), 'blitz': m(avg_placement=8.0)}),
            12: ('Tres', 'Three', {'blitz': m(avg_placement=0.5)}),
        }
        # só avg_place da ArenaSweats conta: 2,90 (11), 4,10 (10), sem valor (12)
        rows = launcher.champion_rows(champions, 'arenasweats', 'Colocação média')
        self.assertEqual([11, 10, 12], ids(rows))


class NameOrderTests(unittest.TestCase):
    def test_alphabetical_ignoring_accent_and_case(self):
        data = {'blitz': m(tier=1, avg_placement=3.5)}
        champions = {
            1: ('Zeta', 'Zeta', data),
            2: ('Élan', 'Élan', data),
            3: ('alfa', 'alfa', data),
            4: ('Beta', 'Beta', data),
        }
        # alfa, Beta, Élan (=elan), Zeta
        rows = launcher.champion_rows(champions, 'blitz', 'Nome')
        self.assertEqual([3, 4, 2, 1], ids(rows))


class SearchTests(unittest.TestCase):
    def champions(self):
        data = {'blitz': m(tier=1, avg_placement=3.5)}
        return {
            1: ('Nunu e Willump', 'Nunu & Willump', data),
            2: ('Síntesão', 'Synthone', data),
            3: ('Outro', 'Other', data),
        }

    def search(self, query):
        return sorted(ids(launcher.champion_rows(self.champions(), 'blitz', 'Nome', query)))

    def test_matches_pt_name(self):
        self.assertEqual([1], self.search('nunu e'))

    def test_matches_en_name(self):
        self.assertEqual([1], self.search('&'))
        self.assertEqual([2], self.search('synth'))

    def test_ignores_accent_and_case(self):
        self.assertEqual([2], self.search('SINTESAO'))

    def test_accented_query_matches_plain_name(self):
        self.assertEqual([3], self.search('ÓUTRO'))

    def test_no_match_returns_empty(self):
        self.assertEqual([], self.search('xyzsynthetic'))

    def test_empty_query_returns_all(self):
        self.assertEqual([1, 2, 3], self.search(''))


class DetailLinesTests(unittest.TestCase):
    LABELS = ['ArenaSweats', 'Blitz', 'OP.GG']

    def test_three_sources_in_fixed_order(self):
        detail = launcher.detail_lines(synthetic_full_champion())
        self.assertEqual(self.LABELS, [label for label, _ in detail])

    def test_three_sources_even_when_only_one_has_data(self):
        detail = launcher.detail_lines({'opgg': m(tier=1, play=10)})
        self.assertEqual(self.LABELS, [label for label, _ in detail])

    def test_source_without_data_has_single_no_data_line(self):
        detail = dict(launcher.detail_lines({'blitz': m(tier=1, avg_placement=3.3)}))
        for label in ('ArenaSweats', 'OP.GG'):
            with self.subTest(source=label):
                lines = detail[label]
                self.assertEqual(1, len(lines))
                text = ' '.join(str(part) for part in lines[0]).lower()
                self.assertIn('dados', text)

    def test_opgg_win_is_count_with_published_name(self):
        metrics = {'opgg': m(tier=1, win=1234, total_place=9876, play=5000, first_place=800)}
        lines = dict(launcher.detail_lines(metrics))['OP.GG']
        win = [(label, text) for label, text in lines if re.search(r'\bwin\b', label)]
        self.assertEqual(1, len(win), lines)
        label, text = win[0]
        self.assertEqual('1.234', text)

    def test_opgg_win_never_shown_as_rate(self):
        metrics = {'opgg': m(tier=1, win=1234, total_place=9876, play=5000, first_place=800)}
        lines = dict(launcher.detail_lines(metrics))['OP.GG']
        for label, text in lines:
            if re.search(r'\bwin\b', label):
                self.assertNotIn('%', text)
        # 1234/5000 = 24,7% não pode aparecer como taxa de win
        self.assertFalse(any('24,7%' in text for _, text in lines), lines)

    def test_opgg_total_place_not_shown(self):
        metrics = {'opgg': m(tier=1, win=1234, total_place=9876, play=5000, first_place=800)}
        lines = dict(launcher.detail_lines(metrics))['OP.GG']
        self.assertFalse(any('total_place' in label for label, _ in lines), lines)
        self.assertFalse(any('9.876' in text or '9876' in text for _, text in lines), lines)


class RealPackTests(unittest.TestCase):
    """Cobertura: todos os campeões (design.md: 173) e as três fontes, no pacote ativo."""

    @classmethod
    def setUpClass(cls):
        from tools.arena import overlay
        from tools.arena.runtime_reader import ArenaRuntime
        try:
            root = overlay.runtime_root()
            cls.runtime = ArenaRuntime.open(root, verify_database=False)
        except Exception as error:   # sem pacote local
            raise unittest.SkipTest(f'dados locais ausentes: {type(error).__name__}')
        cls.champions = launcher.champion_metrics(cls.runtime)

    @classmethod
    def tearDownClass(cls):
        runtime = getattr(cls, 'runtime', None)
        if runtime is not None:
            runtime.close()

    def test_173_champions(self):
        self.assertEqual(173, len(self.champions))

    def test_every_source_lists_every_champion(self):
        for source in launcher.SOURCES:
            with self.subTest(source=source):
                rows = launcher.champion_rows(self.champions, source)
                self.assertEqual(sorted(self.champions), sorted(ids(rows)))

    def test_each_source_has_data(self):
        for source in launcher.SOURCES:
            with self.subTest(source=source):
                covered = [gid for gid, (_, _, s) in self.champions.items() if s.get(source)]
                self.assertTrue(covered)

    def test_no_cell_is_zero_placeholder_for_missing_data(self):
        # sem dado da fonte -> todas as células '—'
        for source in launcher.SOURCES:
            rows = launcher.champion_rows(self.champions, source)
            for row in rows:
                gid = row['champion_id']
                if not self.champions[gid][2].get(source):
                    self.assertEqual([DASH] * 6, list(launcher.cells(source, row)))


class LauncherWindowGuardTests(unittest.TestCase):
    """window.py: import de tools.arena.launcher protegido (fora do topo, dentro de try)."""

    @classmethod
    def setUpClass(cls):
        path = ROOT / 'tools' / 'launcher' / 'window.py'
        cls.tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        cls.parents = {}
        for node in ast.walk(cls.tree):
            for child in ast.iter_child_nodes(node):
                cls.parents[child] = node

    def arena_import_nodes(self):
        found = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and (node.module or '').startswith('tools.arena'):
                found.append(node)
            elif isinstance(node, ast.Import) and any(a.name.startswith('tools.arena')
                                                      for a in node.names):
                found.append(node)
        return found

    def enclosing_try(self, node):
        child, parent = node, self.parents.get(node)
        while parent is not None:
            if isinstance(parent, ast.Try) and child in parent.body:
                return parent
            child, parent = parent, self.parents.get(parent)
        return None

    def test_window_imports_arena_launcher(self):
        self.assertTrue(self.arena_import_nodes())

    def test_arena_import_not_at_module_top(self):
        top = [n for n in self.tree.body if n in self.arena_import_nodes()]
        self.assertEqual([], top)

    def test_arena_import_inside_try_catching_exception(self):
        for node in self.arena_import_nodes():
            with self.subTest(line=node.lineno):
                guard = self.enclosing_try(node)
                self.assertIsNotNone(guard, 'import de Arena fora de try')
                names = set()
                for handler in guard.handlers:
                    if handler.type is None:
                        names.add('BaseException')
                    for t in (handler.type.elts if isinstance(handler.type, ast.Tuple)
                              else [handler.type] if handler.type is not None else []):
                        if isinstance(t, ast.Name):
                            names.add(t.id)
                self.assertTrue(names & {'Exception', 'BaseException'}, names)

    def test_tab_construction_inside_same_guard(self):
        # "falha ao montar a aba" também não derruba: ArenaTab(...) dentro do mesmo try
        imports = self.arena_import_nodes()
        guards = {id(self.enclosing_try(n)) for n in imports}
        calls = [n for n in ast.walk(self.tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == 'ArenaTab']
        self.assertTrue(calls)
        for call in calls:
            with self.subTest(line=call.lineno):
                guard = self.enclosing_try(call)
                self.assertIsNotNone(guard)
                self.assertIn(id(guard), guards)


if __name__ == '__main__':
    unittest.main()
