"""Testes de especificação da fase 4 da Arena: detecção de modo, painel (lógica pura) e costura
com o app (launcher e host do overlay), sem abrir janela.

Fonte das expectativas:
- docs/arena/design.md, "Divisão Mayhem x Arena" (filas: toda fila com gameMode CHERRY é Arena;
  detecção pela fila do LCU e pelo gameMode da API local) e "Painel de Arena (fase 4, sem OCR)"
  (uma fonte por vez, ArenaSweats -> Blitz -> OP.GG, 4 por raridade, escala própria de cada
  fonte, métricas da própria fonte, sem média nem score, carta não listada fica fora; na seleção
  não importa arsenais nem aplica atualização de dados).
- docs/architecture-decisions.md, "Arena no mesmo app".
- docs/arena/design.md, "Runtime (fase 3)" (leitor: open/verify_database, champion_cards).
- Pedido do coordenador (semântica de best_cards, read_snapshot, may_apply, note_live/arena_view).
- CLAUDE.md: nunca promediar entre fontes; indefinido fica indefinido; desconhecido não vira veto.

RESTRIÇÃO: nenhum teste cria tk.Tk() ou Toplevel. ArenaPanel e DebugApp são instanciados com
__new__ (sem __init__) só para exercitar métodos de lógica pura. Tudo sintético, sem rede e sem
cliente LoL real.
"""
import json
import shutil
import sqlite3
import threading
import unittest
from unittest import mock

from tools.arena import mode, panel
from tools.arena.runtime_reader import ArenaRuntime
from tests.test_spec_arena_pipeline import blitz_champion, opgg_champion, sweats_page, sweats_row
from tests.test_spec_arena_runtime import RuntimeCase

KIND_TO_OPGG = {'prismatic': 8, 'gold': 4, 'silver': 1}   # design.md: raridade OP.GG 1/4/8


# --------------------------------------------------------------------------------------------
# Runtime falso: mesma forma de ArenaRuntime.sources_for / champion_cards (design.md "Runtime").
# --------------------------------------------------------------------------------------------

def entry(value):
    return {'value': value, 'unit': 'synthetic', 'patch': 'synthetic', 'scope': 'synthetic',
            'scope_details': {}}


def card(name, kind, **sources):
    """Carta sintética; sources = {fonte: {métrica: valor}} (só as fontes que a listam).
    Raridade coerente nos dois campos (OP.GG e ArenaSweats) para não depender de qual vale."""
    return {'name_en': name, 'name_pt': name, 'opgg_rarity': KIND_TO_OPGG[kind], 'arenasweats_kind': kind,
            'sources': {s: {m: entry(v) for m, v in metrics.items()} for s, metrics in sources.items()}}


class FakeRuntime:
    def __init__(self, cards, covered=None):
        self.cards = cards          # {champion_id: {augment_id: card}}
        self.covered = covered      # {champion_id: [fontes]}; padrão: fontes presentes nas cartas

    def sources_for(self, champion):
        if self.covered is not None:
            return list(self.covered.get(champion, []))
        return sorted({s for c in self.cards.get(champion, {}).values() for s in c['sources']})

    def champion_cards(self, champion, source):
        return {gid: c for gid, c in self.cards.get(champion, {}).items() if source in c['sources']}


def rows_of(view):
    return [row for _, rows in view['groups'] for row in rows]


def ids_of(view):
    return [row['augment_id'] for row in rows_of(view)]


def group(view, index):
    return [row['augment_id'] for row in view['groups'][index][1]]


def row_text(row):
    return ' '.join(str(v) for k, v in row.items() if k != 'augment_id')


# Três cartas de ouro com ordens contraditórias entre as fontes (calculadas à mão):
#   ArenaSweats (tier_rank maior, depois pick maior): 103 (6; 0,30) > 101 (6; 0,10) > 102 (5; 0,90)
#   Blitz (tier menor, depois colocação média menor): 103 (1; 3,50) > 102 (1; 4,00) > 101 (2; 3,20)
#   OP.GG (win rate maior, depois jogos maior):      102 (0,60) > 103 (0,55; 300) > 101 (0,55; 100)
def contradicting_cards():
    return {
        101: card('Synthetic A', 'gold',
                  arenasweats={'tier': 'S+', 'tier_rank': 6, 'pick': 0.10, 'games': 100},
                  blitz={'tier': 2, 'avg_placement': 3.20, 'top_4_percent': 0.70, 'num_games': 100},
                  opgg={'win_rate': 0.55, 'play': 100, 'pick_rate': 0.10}),
        102: card('Synthetic B', 'gold',
                  arenasweats={'tier': 'S', 'tier_rank': 5, 'pick': 0.90, 'games': 900},
                  blitz={'tier': 1, 'avg_placement': 4.00, 'top_4_percent': 0.50, 'num_games': 900},
                  opgg={'win_rate': 0.60, 'play': 10, 'pick_rate': 0.90}),
        103: card('Synthetic C', 'gold',
                  arenasweats={'tier': 'S+', 'tier_rank': 6, 'pick': 0.30, 'games': 300},
                  blitz={'tier': 1, 'avg_placement': 3.50, 'top_4_percent': 0.60, 'num_games': 300},
                  opgg={'win_rate': 0.55, 'play': 300, 'pick_rate': 0.30}),
    }


GOLD = 1   # grupos na ordem do design: prismáticas, ouro, prata


# ============================================================================================
# tools.arena.mode
# ============================================================================================

def lcu_session(game_mode, queue_id=1740):
    return {'gameData': {'queue': {'id': queue_id, 'gameMode': game_mode}}}


def live_payload(game_mode):
    return {'gameData': {'gameMode': game_mode}, 'activePlayer': {}, 'allPlayers': []}


class EveryCherryQueueIsArena(unittest.TestCase):
    # design.md "Filas": 1740, 1700/1710, 1750, 1704 listadas; a regra é o gameMode, não o id
    def test_lcu_session_with_cherry_is_arena_for_any_queue(self):
        for queue_id in (1700, 1704, 1710, 1740, 1750, 9999):
            with self.subTest(queue=queue_id):
                self.assertTrue(mode.is_arena_gameflow(lcu_session('CHERRY', queue_id)))

    def test_live_payload_with_cherry_is_arena(self):
        self.assertTrue(mode.is_arena_live(live_payload('CHERRY')))


class NonCherryIsNotArena(unittest.TestCase):
    def test_kiwi_lcu_session_is_not_arena(self):
        self.assertFalse(mode.is_arena_gameflow(lcu_session('KIWI', 2400)))

    def test_kiwi_live_payload_is_not_arena(self):
        self.assertFalse(mode.is_arena_live(live_payload('KIWI')))

    def test_absent_lcu_session_is_not_arena(self):
        for session in (None, {}, {'gameData': {}}, {'gameData': None}, {'gameData': {'queue': {}}},
                        {'gameData': {'queue': {'id': 1740}}}):
            with self.subTest(session=session):
                self.assertFalse(mode.is_arena_gameflow(session))

    def test_absent_live_payload_is_not_arena(self):
        for payload in (None, {}, {'gameData': {}}, {'gameData': None}):
            with self.subTest(payload=payload):
                self.assertFalse(mode.is_arena_live(payload))


class MalformedIsNotArenaAndDoesNotRaise(unittest.TestCase):
    # pedido: "malformado não é Arena" -> False, não exceção
    def check(self, function, value):
        try:
            result = function(value)
        except Exception as error:   # noqa: BLE001 - o defeito é justamente levantar
            self.fail(f'levantou {type(error).__name__}: {error}')
        self.assertFalse(result)

    def test_malformed_lcu_session(self):
        for session in ({'gameData': 'CHERRY'}, {'gameData': ['CHERRY']}, {'gameData': {'queue': 'CHERRY'}},
                        {'gameData': {'queue': ['CHERRY']}}, {'gameData': {'queue': None}},
                        ['CHERRY'], 'CHERRY'):
            with self.subTest(session=session):
                self.check(mode.is_arena_gameflow, session)

    def test_malformed_live_payload(self):
        for payload in ({'gameData': 'CHERRY'}, {'gameData': ['CHERRY']}, ['CHERRY'], 'CHERRY'):
            with self.subTest(payload=payload):
                self.check(mode.is_arena_live, payload)


# ============================================================================================
# tools.arena.panel.best_cards (runtime falso)
# ============================================================================================

class OneSourceAtATime(unittest.TestCase):
    def test_view_names_the_requested_source(self):
        runtime = FakeRuntime({24: contradicting_cards()})
        for source in ('arenasweats', 'blitz', 'opgg'):
            with self.subTest(source=source):
                self.assertEqual(source, panel.best_cards(runtime, 24, source, 4)['source'])

    def test_unknown_source_is_an_error(self):
        runtime = FakeRuntime({24: contradicting_cards()})
        for source in ('metasrc', 'aramkit', '', None, 'OPGG'):
            with self.subTest(source=source):
                with self.assertRaises(Exception):
                    panel.best_cards(runtime, 24, source, 4)

    def test_other_sources_values_do_not_change_the_view(self):
        # invariante "sem misturar fontes": mudar as outras fontes não muda a lista desta
        def mutated(keep):
            cards = contradicting_cards()
            for c in cards.values():
                if keep != 'opgg':
                    c['sources']['opgg'] = {'win_rate': entry(0.01), 'play': entry(1)}
                if keep != 'blitz':
                    c['sources']['blitz'] = {'tier': entry(5), 'avg_placement': entry(8.0)}
                if keep != 'arenasweats':
                    c['sources']['arenasweats'] = {'tier_rank': entry(1), 'pick': entry(0.0)}
            return cards

        for source in ('arenasweats', 'blitz', 'opgg'):
            with self.subTest(source=source):
                self.assertEqual(panel.best_cards(FakeRuntime({24: contradicting_cards()}), 24, source, 4),
                                 panel.best_cards(FakeRuntime({24: mutated(source)}), 24, source, 4))


class EachSourceRankedByItsOwnScale(unittest.TestCase):
    def setUp(self):
        self.runtime = FakeRuntime({24: contradicting_cards()})

    def test_arenasweats_higher_tier_rank_first_then_pick(self):
        # tier_rank 6 (S+) antes de 5; empate em 6 -> pick 0,30 antes de 0,10
        self.assertEqual([103, 101, 102], group(panel.best_cards(self.runtime, 24, 'arenasweats', 4), GOLD))

    def test_blitz_lower_tier_first_then_lower_average_placement(self):
        # tier 1 antes de 2; empate em 1 -> colocação 3,50 antes de 4,00
        self.assertEqual([103, 102, 101], group(panel.best_cards(self.runtime, 24, 'blitz', 4), GOLD))

    def test_opgg_higher_win_rate_first_then_games(self):
        # 0,60 primeiro; empate em 0,55 -> 300 jogos antes de 100
        self.assertEqual([102, 103, 101], group(panel.best_cards(self.runtime, 24, 'opgg', 4), GOLD))

    def test_order_does_not_depend_on_input_order(self):
        cards = contradicting_cards()
        reversed_cards = dict(reversed(list(cards.items())))
        for source in ('arenasweats', 'blitz', 'opgg'):
            with self.subTest(source=source):
                self.assertEqual(panel.best_cards(FakeRuntime({24: cards}), 24, source, 4),
                                 panel.best_cards(FakeRuntime({24: reversed_cards}), 24, source, 4))


class RarityGroups(unittest.TestCase):
    def mixed(self):
        cards = {}
        # 6 de ouro (tier_rank 6..1), 2 prismáticas, 1 prata
        for i, rank in enumerate((6, 5, 4, 3, 2, 1)):
            cards[200 + i] = card(f'Synthetic gold {i}', 'gold', arenasweats={'tier_rank': rank, 'pick': 0.1})
        cards[300] = card('Synthetic prism 0', 'prismatic', arenasweats={'tier_rank': 3, 'pick': 0.1})
        cards[301] = card('Synthetic prism 1', 'prismatic', arenasweats={'tier_rank': 6, 'pick': 0.1})
        cards[400] = card('Synthetic silver', 'silver', arenasweats={'tier_rank': 2, 'pick': 0.1})
        return FakeRuntime({24: cards})

    def test_three_groups_prismatic_gold_silver_in_this_order(self):
        labels = [label.lower() for label, _ in panel.best_cards(self.mixed(), 24, 'arenasweats', 4)['groups']]
        self.assertEqual(3, len(labels))
        self.assertIn('prism', labels[0])
        self.assertIn('ouro', labels[1])
        self.assertIn('prata', labels[2])

    def test_each_card_goes_to_its_rarity(self):
        view = panel.best_cards(self.mixed(), 24, 'arenasweats', 10)
        self.assertEqual({300, 301}, set(group(view, 0)))
        self.assertEqual({200, 201, 202, 203, 204, 205}, set(group(view, 1)))
        self.assertEqual([400], group(view, 2))

    def test_at_most_per_rarity_cards_per_group_keeping_the_best(self):
        view = panel.best_cards(self.mixed(), 24, 'arenasweats', 4)
        self.assertEqual([200, 201, 202, 203], group(view, 1))   # tier_rank 6,5,4,3
        self.assertEqual([301, 300], group(view, 0))              # menos que 4: todas
        self.assertEqual([400], group(view, 2))

    def test_per_rarity_one(self):
        view = panel.best_cards(self.mixed(), 24, 'arenasweats', 1)
        self.assertEqual([[301], [200], [400]], [group(view, i) for i in range(3)])


class RowsShowTheSourceOwnMetrics(unittest.TestCase):
    # valores distintivos por fonte (nenhum se repete em outra fonte)
    def runtime(self):
        return FakeRuntime({24: {500: card(
            'Synthetic metrics', 'gold',
            arenasweats={'tier': 'S+', 'tier_rank': 6, 'pick': 0.25, 'games': 777},
            blitz={'tier': 3, 'avg_placement': 3.35, 'top_4_percent': 0.727, 'num_games': 888},
            opgg={'win_rate': 0.613, 'play': 444, 'pick_rate': 0.081})}})

    def only_row(self, source):
        rows = rows_of(panel.best_cards(self.runtime(), 24, source, 4))
        self.assertEqual(1, len(rows))
        return row_text(rows[0])

    def test_opgg_row_names_the_metric_win_rate(self):
        self.assertIn('win rate', self.only_row('opgg').lower())

    def test_opgg_row_shows_win_rate_and_games(self):
        text = self.only_row('opgg')
        self.assertIn('61,3', text)   # 0,613 em %, vírgula decimal
        self.assertIn('444', text)    # jogos

    def test_blitz_row_shows_placement_top4_and_games(self):
        text = self.only_row('blitz')
        self.assertIn('3,35', text)   # colocação média
        self.assertIn('72,7', text)   # top 4
        self.assertIn('888', text)    # jogos

    def test_arenasweats_row_shows_published_tier_pick_and_games(self):
        text = self.only_row('arenasweats')
        self.assertIn('S+', text)
        self.assertIn('25', text)     # pick 0,25
        self.assertIn('777', text)    # jogos

    def test_rows_do_not_show_other_sources_values(self):
        foreign = {'arenasweats': ('61,3', '72,7', '3,35', '888', '444', 'win rate'),
                   'blitz': ('61,3', '777', '444', 'win rate', 'S+'),
                   'opgg': ('72,7', '3,35', '777', '888', 'S+')}
        for source, values in foreign.items():
            text = self.only_row(source)
            for value in values:
                with self.subTest(source=source, value=value):
                    self.assertNotIn(value, text)

    def test_no_score_or_average_field_in_rows(self):
        for source in ('arenasweats', 'blitz', 'opgg'):
            for row in rows_of(panel.best_cards(self.runtime(), 24, source, 4)):
                with self.subTest(source=source):
                    self.assertFalse({k for k in row if any(w in k.lower() for w in ('score', 'mean', 'average'))},
                                     row)


class AbsencesStayOut(unittest.TestCase):
    def test_card_not_listed_by_source_is_out_of_that_list(self):
        cards = contradicting_cards()
        cards[150] = card('Synthetic Blitz only', 'gold', blitz={'tier': 1, 'avg_placement': 1.0})
        runtime = FakeRuntime({24: cards})
        self.assertIn(150, ids_of(panel.best_cards(runtime, 24, 'blitz', 4)))
        for source in ('arenasweats', 'opgg'):
            with self.subTest(source=source):
                self.assertNotIn(150, ids_of(panel.best_cards(runtime, 24, source, 4)))

    def test_card_returned_without_the_source_entry_is_not_shown(self):
        # runtime devolve uma carta sem entrada da fonte pedida: não vira linha "zero"
        stray = card('Synthetic stray', 'gold', blitz={'tier': 1, 'avg_placement': 1.0})

        class Leaky(FakeRuntime):
            def champion_cards(self, champion, source):
                return {**super().champion_cards(champion, source), 151: stray}

        self.assertNotIn(151, ids_of(panel.best_cards(Leaky({24: contradicting_cards()}), 24, 'opgg', 4)))

    def test_champion_not_covered_by_source(self):
        runtime = FakeRuntime({24: contradicting_cards()}, covered={24: ['blitz', 'opgg']})
        view = panel.best_cards(runtime, 24, 'arenasweats', 4)
        self.assertFalse(view['covered'])
        self.assertEqual([[], [], []], [rows for _, rows in view['groups']])

    def test_unknown_champion_is_not_covered(self):
        runtime = FakeRuntime({24: contradicting_cards()})
        for source in ('arenasweats', 'blitz', 'opgg'):
            with self.subTest(source=source):
                view = panel.best_cards(runtime, 99999, source, 4)
                self.assertFalse(view['covered'])
                self.assertEqual([], rows_of(view))

    def test_covered_source_reports_covered(self):
        view = panel.best_cards(FakeRuntime({24: contradicting_cards()}), 24, 'blitz', 4)
        self.assertTrue(view['covered'])


class PanelSourceCycle(unittest.TestCase):
    """design.md: clique troca ArenaSweats -> Blitz -> OP.GG (e volta). Sem Tk: __new__ sem __init__."""

    def test_cycle_order(self):
        from tools.arena.overlay import ArenaPanel
        obj = ArenaPanel.__new__(ArenaPanel)
        obj.source_index, obj.drawn, obj.log = 0, None, mock.Mock()
        seen = [obj.source]
        for _ in range(3):
            obj.cycle_source()
            seen.append(obj.source)
        self.assertEqual(['arenasweats', 'blitz', 'opgg', 'arenasweats'], seen)

    def test_panel_uses_four_per_rarity(self):
        # design.md: "4 por raridade"
        from tools.arena import overlay
        self.assertEqual(4, overlay.PER_RARITY)


# ============================================================================================
# Runtime real (rodada sintética -> pesquisa -> pacote)
# ============================================================================================

class PanelRuntimeCase(RuntimeCase):
    """Annie (1): as três fontes listam 11 e 12, todas prata (OP.GG rarity 1, ArenaSweats silver),
    com ordens contraditórias (à mão):
      ArenaSweats: 12 (tier_rank 6) > 11 (4)
      Blitz:       12 (tier 1)      > 11 (tier 2)
      OP.GG:       11 (0,60)        > 12 (0,40)
    Jax (24): Blitz lista 11 e 12; OP.GG e ArenaSweats só 11 (RuntimeCase).
    60001: nenhuma fonte tem dados."""

    def setUp(self):
        super().setUp()
        blitz = blitz_champion(1, '16.24', [11, 12])
        augments = blitz['data'][0]['data']['augments']
        augments['11'].update(tier=2, avg_placement=3.5)
        augments['12'].update(tier=1, avg_placement=4.0)
        self.round.files['blitz/champion-1.json'] = blitz
        opgg = opgg_champion(1, 100, [11, 12])
        for aug in opgg['data']['augment_group'][0]['augments']:
            aug['win_rate'] = 0.60 if aug['id'] == 11 else 0.40
        self.round.files['opgg/champion-1-16.23.json'] = opgg
        self.round.files['arenasweats/champion-annie.html'] = sweats_page([
            sweats_row(11, 'Blade Waltz', tier=4, kind='silver'),
            sweats_row(12, 'Typhoon', tier=6, kind='silver')])
        self.round.files['arenasweats/champion-jax.html'] = sweats_page([
            sweats_row(11, 'Blade Waltz', kind='silver')])

    def ready_reader(self):
        _, generation = self.ready()
        reader = self.open()
        self.assertIsNotNone(reader, 'pacote sintético íntegro deveria abrir')
        return reader, generation


class BestCardsOnRealRuntime(PanelRuntimeCase):
    def setUp(self):
        super().setUp()
        self.reader, _ = self.ready_reader()

    def test_each_source_ranks_annie_by_its_own_scale(self):
        expected = {'arenasweats': [12, 11], 'blitz': [12, 11], 'opgg': [11, 12]}
        for source, order in expected.items():
            with self.subTest(source=source):
                self.assertEqual(order, ids_of(panel.best_cards(self.reader, 1, source, 4)))

    def test_card_listed_only_by_blitz_appears_only_in_blitz(self):
        self.assertEqual({11, 12}, set(ids_of(panel.best_cards(self.reader, 24, 'blitz', 4))))
        for source in ('arenasweats', 'opgg'):
            with self.subTest(source=source):
                self.assertEqual([11], ids_of(panel.best_cards(self.reader, 24, source, 4)))

    def test_champion_without_data_is_not_covered(self):
        for champion in (60001, 99999):
            for source in ('arenasweats', 'blitz', 'opgg'):
                with self.subTest(champion=champion, source=source):
                    view = panel.best_cards(self.reader, champion, source, 4)
                    self.assertFalse(view['covered'])
                    self.assertEqual([], rows_of(view))


class ChampionCards(PanelRuntimeCase):
    def setUp(self):
        super().setUp()
        self.reader, _ = self.ready_reader()

    def test_every_card_the_source_lists(self):
        self.assertEqual({11, 12}, set(self.reader.champion_cards(24, 'blitz')))
        self.assertEqual({11}, set(self.reader.champion_cards(24, 'opgg')))
        self.assertEqual({11}, set(self.reader.champion_cards(24, 'arenasweats')))

    def test_listed_cards_carry_the_source_metrics(self):
        cards = self.reader.champion_cards(24, 'blitz')
        for gid in (11, 12):
            with self.subTest(card=gid):
                self.assertIn('tier', cards[gid]['sources']['blitz'])

    def test_unknown_champion_is_empty(self):
        for champion in (99999, None, 'x', -1):
            with self.subTest(champion=champion):
                self.assertEqual({}, self.reader.champion_cards(champion, 'blitz'))

    def test_champion_without_data_is_empty(self):
        self.assertEqual({}, self.reader.champion_cards(60001, 'blitz'))


class OpenWithoutDatabaseHash(PanelRuntimeCase):
    """design.md "Runtime": verify_database=False pula só o hash do banco; ponteiro, manifesto e
    identidade continuam conferidos. Cada caso danifica uma cópia da raiz do runtime."""

    def setUp(self):
        super().setUp()
        _, self.generation = self.ready()

    def copy_root(self, name):
        target = self.tmp / f'runtime-copy-{name}'
        shutil.copytree(self.runtime_root, target)
        return target

    def open_with(self, root, verify):
        reader = ArenaRuntime.open(root, verify_database=verify)
        if reader is not None:
            self.addCleanup(reader.close)
        return reader

    def edit_manifest_at(self, root, change):
        path = root / 'runs' / self.generation / 'manifest.json'
        manifest = json.loads(path.read_text('utf-8'))
        change(manifest)
        path.write_text(json.dumps(manifest), encoding='utf-8')

    def test_intact_pack_opens_both_ways(self):
        root = self.copy_root('intact')
        self.assertIsNotNone(self.open_with(root, False))
        self.assertIsNotNone(self.open_with(root, True))

    def test_altered_database_is_refused_only_when_verifying(self):
        root = self.copy_root('db')
        connection = sqlite3.connect(root / 'runs' / self.generation / 'arena-runtime.sqlite')
        try:
            connection.execute('CREATE TABLE synthetic_tamper (x)')
            connection.commit()
        finally:
            connection.close()
        self.assertIsNone(self.open_with(root, True))
        self.assertIsNotNone(self.open_with(root, False))

    def test_altered_manifest_is_refused_without_db_hash(self):
        root = self.copy_root('manifest')
        self.edit_manifest_at(root, lambda m: m.update(synthetic_extra='x'))
        self.assertIsNone(self.open_with(root, False))

    def test_altered_identity_is_refused_without_db_hash(self):
        root = self.copy_root('identity')
        self.edit_manifest_at(root, lambda m: m.update(research_run='synthetic-other-run'))
        self.assertIsNone(self.open_with(root, False))

    def test_invalid_pointer_is_refused_without_db_hash(self):
        root = self.copy_root('pointer')
        (root / 'current.json').write_text(json.dumps({'generation': 'zz'}), encoding='utf-8')
        self.assertIsNone(self.open_with(root, False))


# ============================================================================================
# Launcher (tools.launcher.state.read_snapshot) com LCU falso, sem Tk
# ============================================================================================

class FakeLcu:
    def __init__(self, queue_id, game_mode, phase='ChampSelect', champion_id=24):
        self.calls = []
        self.responses = {
            '/lol-gameflow/v1/gameflow-phase': phase,
            '/lol-gameflow/v1/session': {'gameData': {'queue': {'id': queue_id, 'gameMode': game_mode,
                                                                'mapId': 12}},
                                         'map': {'id': 12}},
            '/lol-champ-select/v1/session': {'localPlayerCellId': 0, 'benchEnabled': True,
                                             'benchChampions': [{'championId': 1}],
                                             'myTeam': [{'cellId': 0, 'championId': champion_id,
                                                         'spell1Id': 4, 'spell2Id': 32}]},
        }

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        if method != 'GET':
            raise AssertionError(f'cliente falso: escrita inesperada {method} {path}')
        return self.responses[path]


class LauncherSnapshotInArena(unittest.TestCase):
    def snapshot(self, queue_id, game_mode):
        from tools.launcher.state import read_snapshot
        client = FakeLcu(queue_id, game_mode)
        return read_snapshot(client), client

    def test_cherry_queue_is_arena(self):
        for queue_id in (1700, 1704, 1710, 1740, 1750):
            with self.subTest(queue=queue_id):
                self.assertEqual('arena', self.snapshot(queue_id, 'CHERRY')[0]['state'])

    def test_queue_2400_stays_select(self):
        self.assertEqual('select', self.snapshot(2400, 'KIWI')[0]['state'])

    def test_queue_2400_stays_select_even_if_reported_cherry(self):
        # pedido: "na seleção com fila CHERRY que não seja 2400" -> 2400 nunca vira arena
        self.assertEqual('select', self.snapshot(2400, 'CHERRY')[0]['state'])

    def test_other_non_cherry_queue_stays_other_queue(self):
        for queue_id, game_mode in ((450, 'ARAM'), (420, 'CLASSIC'), (1740, 'KIWI'), (1740, None)):
            with self.subTest(queue=queue_id, mode=game_mode):
                self.assertEqual('other_queue', self.snapshot(queue_id, game_mode)[0]['state'])

    def test_arena_snapshot_only_reads(self):
        _, client = self.snapshot(1740, 'CHERRY')
        self.assertTrue(all(method == 'GET' for method, _ in client.calls), client.calls)


class NoDataUpdateDuringArenaSelect(unittest.TestCase):
    def test_may_apply_is_false_in_arena(self):
        from tools.launcher.data_updates import may_apply
        self.assertFalse(may_apply('arena', False))

    def test_may_apply_is_false_in_arena_with_game_running(self):
        from tools.launcher.data_updates import may_apply
        self.assertFalse(may_apply('arena', True))


class NoItemSetImportInCherryQueue(unittest.TestCase):
    def test_champion_context_is_none_for_cherry(self):
        from tools.items.lcu import champion_context
        for queue_id in (1700, 1740, 1750):
            with self.subTest(queue=queue_id):
                client = FakeLcu(queue_id, 'CHERRY')
                self.assertIsNone(champion_context(client))
                self.assertTrue(all(method == 'GET' for method, _ in client.calls))

    def test_champion_context_still_works_for_mayhem(self):
        # controle: garante que o None acima não vem de um cliente falso quebrado
        from tools.items.lcu import champion_context
        context = champion_context(FakeLcu(2400, 'KIWI'))
        self.assertIsNotNone(context)
        self.assertEqual(24, context['champion_id'])


# ============================================================================================
# Host do overlay (DebugApp.note_live / arena_view) sem construir o app nem Tk
# ============================================================================================

RESOLVED = {'status': 'resolved', 'champion_id': 24, 'name': 'Jax'}
UNRESOLVED = {'status': 'ambiguous'}


class HostArenaState(unittest.TestCase):
    def setUp(self):
        from tools.live import debug_overlay
        self.module = debug_overlay
        self.app = debug_overlay.DebugApp.__new__(debug_overlay.DebugApp)
        self.app.lock = threading.RLock()
        self.app.arena = None
        self.app.arena_failed = False
        self.app.log = mock.Mock()

    def note(self, key, payload, champion, at=100.0):
        with mock.patch.object(self.module.time, 'monotonic', return_value=at):
            self.app.note_live(key, payload, champion)

    def test_cherry_payload_marks_arena_with_resolved_champion(self):
        self.note('match-1', live_payload('CHERRY'), RESOLVED)
        view = self.app.arena_view(101.0)
        self.assertIsNotNone(view)
        self.assertEqual(24, view['champion_id'])

    def test_cherry_payload_marks_arena_even_without_champion(self):
        # design.md: campeão não identificado -> painel de Arena ("Campeão não identificado."),
        # e o painel do Mayhem continua oculto
        self.note('match-1', live_payload('CHERRY'), UNRESOLVED)
        view = self.app.arena_view(101.0)
        self.assertIsNotNone(view)
        self.assertIsNone(view['champion_id'])

    def test_non_cherry_payload_clears(self):
        for other in ('KIWI', 'CLASSIC', 'ARAM'):
            with self.subTest(mode=other):
                self.note('match-1', live_payload('CHERRY'), RESOLVED, at=100.0)
                self.note('match-2', live_payload(other), RESOLVED, at=101.0)
                self.assertIsNone(self.app.arena_view(102.0))

    def test_state_still_valid_before_15_seconds(self):
        self.note('match-1', live_payload('CHERRY'), RESOLVED, at=100.0)
        self.assertIsNotNone(self.app.arena_view(114.0))

    def test_state_expires_after_15_seconds_without_reading(self):
        self.note('match-1', live_payload('CHERRY'), RESOLVED, at=100.0)
        self.assertIsNone(self.app.arena_view(116.0))

    def test_new_reading_renews_the_state(self):
        self.note('match-1', live_payload('CHERRY'), RESOLVED, at=100.0)
        self.note('match-1', live_payload('CHERRY'), RESOLVED, at=110.0)
        self.assertIsNotNone(self.app.arena_view(124.0))   # 14 s depois da última leitura

    def test_panel_failure_persists_within_the_same_match(self):
        # design.md: falha desliga o painel "até a próxima partida"
        self.note('match-1', live_payload('CHERRY'), RESOLVED)
        self.app.arena_failed = True
        self.note('match-1', live_payload('CHERRY'), RESOLVED, at=101.0)
        self.assertTrue(self.app.arena_failed)

    def test_panel_failure_is_reset_on_a_new_match(self):
        self.note('match-1', live_payload('CHERRY'), RESOLVED)
        self.app.arena_failed = True
        self.note('match-2', live_payload('CHERRY'), RESOLVED, at=101.0)
        self.assertFalse(self.app.arena_failed)


if __name__ == '__main__':
    unittest.main()
