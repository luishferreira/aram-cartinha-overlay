"""Testes de especificação: leitura de ofertas de cartas na Arena.

Fonte das expectativas:
- pedido do coordenador (09/12/2026), itens 1-4 (índice de nomes, linhas por carta, host, coletor);
  decisão do usuário: a tela de cartas da Arena é idêntica à de três cartas do Mayhem;
- docs/arena/design.md: "Divisão Mayhem x Arena" (o Mayhem só lê ofertas em gameMode KIWI),
  "Identidade" (cartas `arena-augment:game:<id>`; nome divergente ou ID fora do catálogo fica
  `arena-augment:<fonte>:<id>`), "Runtime" (carta não listada = sem entrada, nunca zero);
- CLAUDE.md: sem correspondência aproximada ambígua; indefinido fica indefinido; nada combinado.

Restrição: nenhum Tk/Toplevel. ArenaPanel/DebugApp só por __new__ (sem __init__).
Tudo SINTÉTICO: pacotes montados com a rodada sintética de tests/test_spec_arena_pipeline.py em
pasta temporária; telas OCR, payloads da API, catálogos e IDs (11-13 Arena, 9101+ Mayhem) sintéticos.
Sem rede, sem captura real (capture/fetch_local substituídos).
"""
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
from unittest.mock import Mock

from tools.arena import panel
from tools.arena.overlay import offer_names
from tools.live.common import normalized
from tools.live.debug_overlay import DebugApp
from tools.live.offer_reader import read_offer
from tools.live.tracking import DebugTracker
from tools.live.visual_collector import VisualCollector

from PIL import Image   # depois de tools.*: o app põe as dependências locais no sys.path

from tests.test_spec_arena_pipeline import ROOT, sweats_page, sweats_row
from tests.test_spec_arena_runtime import RuntimeCase
from tests.test_spec_four_card_offer import synthetic_line, synthetic_screen

TEST_TMP = ROOT / 'data/test-tmp'
LABELS = ['ArenaSweats', 'Blitz', 'OP.GG']   # ordem fixa do pedido (item 2)
ABSENT = '—'
NOT_LISTED = 'não listada'
NO_CHAMPION = 'sem dados do campeão'


# =============================================================================================
# 1. Índice de nomes (tools.arena.overlay.offer_names)
# =============================================================================================

class OfferNamesCase(RuntimeCase):
    """Pacote sintético (RuntimeCase): Arena = cartas 11 e 12 (vistas nas respostas de Arena).
    11: EN 'Blade Waltz' / PT 'Valsa das Lâminas sintética'; 12: EN 'Typhoon' / PT 'Tufão sintético'.
    13 ('Quest: Steel Wings') só está no catálogo OP.GG, sem dado de Arena."""

    def index(self):
        self.ready()
        return offer_names(normalized, root=self.runtime_root)

    def pack_db(self):
        generation = self.pointer()['generation']
        path = self.gen_dir(generation) / 'arena-runtime.sqlite'
        connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        self.addCleanup(connection.close)
        return connection


class IndexComesFromArenaPackNames(OfferNamesCase):
    def test_pt_and_en_names_of_each_arena_card(self):
        index = self.index()
        # à mão: 2 cartas x (PT, EN) = 4 chaves, cada uma com um único id
        expected = {normalized('Blade Waltz'): {11}, normalized('Valsa das Lâminas sintética'): {11},
                    normalized('Typhoon'): {12}, normalized('Tufão sintético'): {12}}
        self.assertEqual(expected, {key: set(ids) for key, ids in index.items()})

    def test_each_key_keeps_the_name_it_came_from(self):
        index = self.index()
        self.assertEqual('Valsa das Lâminas sintética', index[normalized('Valsa das Lâminas sintética')][11])
        self.assertEqual('Typhoon', index[normalized('Typhoon')][12])

    def test_keys_use_the_given_normalization(self):
        self.ready()
        index = offer_names(lambda s: 'synthetic:' + s.upper(), root=self.runtime_root)
        self.assertIn('synthetic:BLADE WALTZ', index)
        self.assertIn('synthetic:TUFÃO SINTÉTICO', index)

    def test_catalog_card_without_arena_data_is_not_indexed(self):
        index = self.index()
        self.assertNotIn(normalized('Quest: Steel Wings'), index)
        self.assertNotIn(13, {gid for ids in index.values() for gid in ids})


class IndexWithoutPackIsNone(RuntimeCase):
    def test_missing_root_gives_none(self):
        self.assertIsNone(offer_names(normalized, root=self.tmp / 'synthetic-no-pack'))

    def test_root_without_active_generation_gives_none(self):
        self.research()
        self.pack()   # gerada mas não ativada: sem ponteiro
        self.assertIsNone(offer_names(normalized, root=self.runtime_root))


class UncertainIdentityNeverIndexed(OfferNamesCase):
    def uncertain_in_pack(self, augment_id):
        rows = list(self.pack_db().execute(
            'SELECT game_id FROM augments WHERE augment_id = ?', (augment_id,)))
        self.assertTrue(rows, f'pré-condição: {augment_id} deveria estar no pacote (design.md, Identidade)')
        return rows[0][0]

    def test_arenasweats_divergent_name_is_not_indexed(self):
        # Annie: ArenaSweats chama a carta 12 de outro nome -> arena-augment:arenasweats:12
        self.round.files['arenasweats/champion-annie.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon Synthetic Variant')])
        index = self.index()
        self.assertEqual(12, self.uncertain_in_pack('arena-augment:arenasweats:12'))
        self.assertNotIn(normalized('Typhoon Synthetic Variant'), index)
        # a carta 12 do jogo continua só com os nomes do catálogo
        self.assertEqual({'Typhoon'}, set(index[normalized('Typhoon')].values()))

    def test_arenasweats_id_outside_catalog_is_not_indexed(self):
        self.round.files['arenasweats/champion-annie.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon'), sweats_row(4242, 'Synthetic Unknown Card')])
        index = self.index()
        self.assertEqual(4242, self.uncertain_in_pack('arena-augment:arenasweats:4242'))
        self.assertNotIn(normalized('Synthetic Unknown Card'), index)
        self.assertNotIn(4242, {gid for ids in index.values() for gid in ids})


class SameNameArenaCardsStayTogether(OfferNamesCase):
    def setUp(self):
        super().setUp()
        # 11 e 12 com o mesmo nome PT (sintético); EN continua distinto (ArenaSweats casa pelo EN)
        for entry in self.round.files['opgg/meta-augments-pt_BR.json']['data']:
            if entry['id'] in (11, 12):
                entry['name'] = 'Valsa sintética'

    def test_both_ids_under_the_shared_name(self):
        index = self.index()
        self.assertEqual({11, 12}, set(index[normalized('Valsa sintética')]))

    def test_reader_does_not_choose_between_them(self):
        index = self.index()
        screen = synthetic_screen([
            synthetic_line([('Blade', 540, 436, 50), ('Waltz', 596, 436, 50)]),        # slot 0 -> 11
            synthetic_line([('Valsa', 900, 436, 50), ('sintética', 956, 436, 70)]),    # slot 1 -> 11 ou 12
            synthetic_line([('Typhoon', 1290, 436, 76)]),                              # slot 2 -> 12
        ])
        reading = read_offer(screen, index)
        self.assertNotEqual('observed', reading.get('status'))
        self.assertNotIn(1, [c['slot'] for c in reading.get('recognized_slots') or []])
        failed = {f['slot']: f for f in reading.get('failed_slots') or []}
        self.assertIn(1, failed)
        self.assertEqual(2, failed[1]['candidate_count'])


# =============================================================================================
# 2. Linhas de cada carta oferecida (tools.arena.panel.offer_rows)
# =============================================================================================

class SyntheticCoverageRuntime:
    """Runtime falso com a interface do leitor (design.md, Runtime): só cobertura, sem cartas listadas."""

    def __init__(self, covered):
        self.covered = covered

    def sources_for(self, champion):
        return list(self.covered.get(champion, []))

    def augments(self, champion, augment_ids):
        return {gid: {'name_en': f'Synthetic {gid}', 'name_pt': f'Sintética {gid}', 'opgg_rarity': 1,
                      'arenasweats_kind': 'silver', 'sources': {}} for gid in augment_ids}


def as_rows(rows):
    return [tuple(row) for row in rows]


class OfferRowsOnePerSourceFixedOrder(RuntimeCase):
    """Jax (24): carta 11 listada pelas três fontes; carta 12 só pela Blitz (RuntimeCase)."""

    def setUp(self):
        super().setUp()
        self.ready()
        self.reader = self.open()

    def test_one_row_per_source_in_fixed_order_and_nothing_else(self):
        result = panel.offer_rows(self.reader, 24, [11, 12])
        self.assertEqual({11, 12}, set(result))
        for gid, rows in result.items():
            with self.subTest(card=gid):
                self.assertEqual(LABELS, [row[0] for row in rows])   # 3 linhas: sem linha combinada

    def test_order_does_not_follow_the_offer_order(self):
        result = panel.offer_rows(self.reader, 24, [12, 11])
        for gid, rows in result.items():
            with self.subTest(card=gid):
                self.assertEqual(LABELS, [row[0] for row in rows])

    def test_covered_source_not_listing_the_card_says_not_listed(self):
        rows = as_rows(panel.offer_rows(self.reader, 24, [12])[12])
        # 12 no Jax: ArenaSweats e OP.GG cobrem o Jax mas não listam
        self.assertEqual(('ArenaSweats', ABSENT, NOT_LISTED), rows[0])
        self.assertEqual(('OP.GG', ABSENT, NOT_LISTED), rows[2])

    def test_listing_source_has_evidence_not_absence(self):
        rows = as_rows(panel.offer_rows(self.reader, 24, [12])[12])
        self.assertNotEqual(ABSENT, rows[1][1])
        self.assertNotIn(rows[1][2], (NOT_LISTED, NO_CHAMPION))
        for row in as_rows(panel.offer_rows(self.reader, 24, [11])[11]):
            with self.subTest(source=row[0]):
                self.assertNotIn(row[2], (NOT_LISTED, NO_CHAMPION))

    def test_champion_without_data_in_any_source(self):
        # 60001: variante sem dados de Arena em nenhuma fonte
        rows = as_rows(panel.offer_rows(self.reader, 60001, [11])[11])
        self.assertEqual([(label, ABSENT, NO_CHAMPION) for label in LABELS], rows)


class OfferRowsPartialCoverage(unittest.TestCase):
    def test_uncovered_source_says_no_champion_data_and_covered_says_not_listed(self):
        runtime = SyntheticCoverageRuntime({77: ['blitz']})
        rows = as_rows(panel.offer_rows(runtime, 77, [5001])[5001])
        self.assertEqual([('ArenaSweats', ABSENT, NO_CHAMPION), ('Blitz', ABSENT, NOT_LISTED),
                          ('OP.GG', ABSENT, NO_CHAMPION)], rows)

    def test_absence_is_never_zero(self):
        runtime = SyntheticCoverageRuntime({77: ['opgg', 'arenasweats']})
        for row in as_rows(panel.offer_rows(runtime, 77, [5001, 5002])[5002]):
            with self.subTest(source=row[0]):
                for cell in row[1:]:
                    self.assertNotRegex(str(cell), r'(?<![\d,.])0(?:[,.]0+)?\s*%?(?![\d,.])')


# =============================================================================================
# 3. Host (tools.live.debug_overlay.DebugApp via __new__)
# =============================================================================================

KEY = 'synthetic-match-a'
OTHER_KEY = 'synthetic-match-b'
CHERRY_PAYLOAD = {'gameData': {'gameMode': 'CHERRY'}, 'activePlayer': {}, 'allPlayers': []}
JAX = {'status': 'resolved', 'champion_id': 24, 'name': 'Jax'}


def synthetic_host():
    app = DebugApp.__new__(DebugApp)
    app.lock = threading.RLock()
    app.log = Mock()
    # estado inicial como em __init__ (sem oferta, sem partida de Arena, índice não carregado)
    app.arena = None
    app.arena_failed = False
    app.arena_offer = None
    app.arena_name_index = False
    return app


def observed(*pairs):
    """Leitura completa no formato de read_offer: pairs = (slot, id)."""
    return {'status': 'observed', 'source': 'native_title_regions', 'layout': '1920x1080-v1',
            'cards': [{'id': gid, 'slot': slot, 'catalog_name': f'Synthetic {gid}', 'ocr_text': f'Synthetic {gid}'}
                      for slot, gid in pairs]}


def partial(*pairs):
    """Leitura parcial no formato de read_offer (títulos incompletos)."""
    recognized = [{'id': gid, 'slot': slot, 'catalog_name': f'Synthetic {gid}', 'ocr_text': f'Synthetic {gid}'}
                  for slot, gid in pairs]
    missing = sorted({0, 1, 2} - {slot for slot, _ in pairs})
    return {'status': 'unobserved', 'reason': 'incomplete_or_ambiguous_titles',
            'recognized_slots': recognized,
            'failed_slots': [{'slot': s, 'candidate_count': 0, 'title_fragments': []} for s in missing]}


def at(t):
    return mock.patch('time.monotonic', return_value=t)


def offer_pairs(view):
    return {(c['slot'], c['id']) for c in view['offer']['cards']}


class HostCase(unittest.TestCase):
    def setUp(self):
        self.app = synthetic_host()
        with at(100.0):
            self.app.note_live(KEY, CHERRY_PAYLOAD, JAX)

    def note(self, t, reading, key=KEY):
        with at(t):
            with self.app.lock:
                self.app.note_arena_offer(key, reading, 'three')


class HostKeepsObservedOffer(HostCase):
    def test_observed_reading_is_kept_with_slot_and_id(self):
        self.note(100.0, observed((0, 11), (1, 12), (2, 13)))
        view = self.app.arena_view(100.5)
        self.assertEqual({(0, 11), (1, 12), (2, 13)}, offer_pairs(view))

    def test_unobserved_reading_without_current_offer_stores_nothing(self):
        self.note(100.0, partial((0, 11)))
        self.assertIsNone(self.app.arena_view(100.5)['offer'])


class HostPartialReading(HostCase):
    def setUp(self):
        super().setUp()
        self.note(100.0, observed((0, 11), (1, 12), (2, 13)))

    def test_agreeing_partial_keeps_offer_alive(self):
        # parcial em 101,0 renova; em 101,6 a oferta (sem renovação teria 1,6 s) continua
        self.note(101.0, partial((0, 11), (2, 13)))
        view = self.app.arena_view(101.6)
        self.assertIsNotNone(view['offer'])
        self.assertEqual({(0, 11), (1, 12), (2, 13)}, offer_pairs(view))

    def test_disagreeing_partial_changes_nothing(self):
        for label, reading in (('id diferente', partial((1, 99))),
                               ('carta certa no slot errado', partial((0, 12))),
                               ('uma certa e uma errada', partial((0, 11), (1, 99)))):
            with self.subTest(label):
                app = synthetic_host()
                with at(100.0):
                    app.note_live(KEY, CHERRY_PAYLOAD, JAX)
                    with app.lock:
                        app.note_arena_offer(KEY, observed((0, 11), (1, 12), (2, 13)), 'three')
                with at(101.0):
                    with app.lock:
                        app.note_arena_offer(KEY, reading, 'three')
                # a oferta continua a mesma ...
                self.assertEqual({(0, 11), (1, 12), (2, 13)}, offer_pairs(app.arena_view(100.5)))
                # ... e não foi renovada: em 101,6 tem 1,6 s desde a leitura completa
                self.assertIsNone(app.arena_view(101.6)['offer'])


class HostOfferFreshness(HostCase):
    def test_offer_under_one_and_a_half_seconds_is_shown(self):
        self.note(100.0, observed((0, 11), (1, 12), (2, 13)))
        self.assertIsNotNone(self.app.arena_view(101.49)['offer'])

    def test_offer_at_one_and_a_half_seconds_is_gone(self):
        self.note(100.0, observed((0, 11), (1, 12), (2, 13)))
        self.assertIsNone(self.app.arena_view(101.5)['offer'])

    def test_offer_of_another_match_is_not_shown(self):
        self.note(100.0, observed((0, 11), (1, 12), (2, 13)), key=OTHER_KEY)
        self.assertIsNone(self.app.arena_view(100.5)['offer'])


class HostArenaActive(HostCase):
    def check(self, t, key):
        with at(t):
            return self.app.arena_active(key)

    def test_same_key_under_fifteen_seconds(self):
        self.assertTrue(self.check(114.9, KEY))

    def test_same_key_at_fifteen_seconds_is_not_active(self):
        self.assertFalse(self.check(115.0, KEY))

    def test_other_key_is_not_active(self):
        self.assertFalse(self.check(100.5, OTHER_KEY))

    def test_without_arena_match_is_not_active(self):
        app = synthetic_host()
        with at(100.0):
            self.assertFalse(app.arena_active(KEY))


# =============================================================================================
# 4. Coletor (tools.live.visual_collector.VisualCollector)
# =============================================================================================

SYNTHETIC_GAME = {'pid': 123, 'process_start': 987654}
TITLES = ('Carta Sintetica Esquerda', 'Carta Sintetica Meio', 'Carta Sintetica Direita')
# Mesmos títulos nos dois índices, ids diferentes: mostra qual índice foi usado.
ARENA_IDS = (11, 12, 13)
MAYHEM_IDS = (9101, 9102, 9103)


def synthetic_index(ids):
    return {normalized(text): {gid: text} for text, gid in zip(TITLES, ids)}


def synthetic_three_card_screen():
    # Títulos centrados em 592/960/1328, y=436 (posições do painel de três cartas do Mayhem)
    return synthetic_screen([
        synthetic_line([('Carta', 500, 436, 50), ('Sintetica', 556, 436, 80), ('Esquerda', 642, 436, 42)]),
        synthetic_line([('Carta', 880, 436, 50), ('Sintetica', 936, 436, 80), ('Meio', 1022, 436, 18)]),
        synthetic_line([('Carta', 1228, 436, 50), ('Sintetica', 1284, 436, 80), ('Direita', 1370, 436, 30)]),
    ])


SYNTHETIC_CATALOG = [{'id': 24, 'key': 'Jax', 'name': 'Jax'}]


def synthetic_payload(game_mode):
    player = {'riotIdGameName': 'SyntheticPlayer', 'riotIdTagLine': 'SYN', 'level': 3}
    return {'gameData': {'gameMode': game_mode, 'gameTime': 120.0},
            'activePlayer': dict(player),
            'allPlayers': [dict(player, rawChampionName='game_character_displayname_Jax',
                                championName='Jax', items=[])]}


class StopAfter:
    def __init__(self, limit=3):
        self.limit, self.count = limit, 0

    def is_set(self):
        return self.count >= self.limit

    def wait(self, _=None):
        self.count += 1


class SyntheticPlainHost:
    """Host sem nenhum gancho de Arena (ferramentas/testes antigos)."""

    def __init__(self):
        self.log, self.persist, self.record_acquisition = Mock(), Mock(), Mock()


class CollectorCase(unittest.TestCase):
    def setUp(self):
        TEST_TMP.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=TEST_TMP, prefix='synthetic-arena-offers-')
        self.addCleanup(self._folder.cleanup)
        self.folder = Path(self._folder.name)

    def equip(self, app):
        app.stop, app.lock, app.tracker = StopAfter(), threading.RLock(), DebugTracker()
        app.catalog, app.names = SYNTHETIC_CATALOG, synthetic_index(MAYHEM_IDS)
        app.local = app.run = self.folder
        return app

    def arena_host(self):
        app = self.equip(synthetic_host())
        app.persist, app.record_acquisition = Mock(), Mock()
        app.note_arena_offer = Mock(wraps=app.note_arena_offer)
        return app

    def run_loop(self, app, payload=None, api_error=False, before=None):
        """Uma passada do ocr_loop com quadro de três cartas 'present' e a tela OCR sintética."""
        collector = VisualCollector(app)
        collector.bind(SYNTHETIC_GAME)
        if before:
            before(collector)
        self.mayhem_before = {'offer': copy.deepcopy(app.tracker.offer),
                              'offer_tags': copy.deepcopy(getattr(app, 'offer_tags', None)),
                              'ledger': json.dumps(collector.ledger.export(), sort_keys=True, default=str)}
        app.tracker.set_match = Mock(wraps=app.tracker.set_match)
        image = Image.new('RGB', (1920, 1080))
        collector.latest = (collector.key, 1, time.monotonic(), image, 'present', False, None)

        def next_frame(*args, **kwargs):
            collector.latest = (collector.key, collector.latest[1] + 1, time.monotonic(), image, 'present', False, None)
            return synthetic_three_card_screen()
        fetch = (mock.patch('tools.live.visual_collector.fetch_local', side_effect=ConnectionError) if api_error
                 else mock.patch('tools.live.visual_collector.fetch_local', return_value=copy.deepcopy(payload)))
        with fetch, mock.patch('tools.live.visual_collector.capture', side_effect=next_frame) as capture:
            collector.ocr_loop()
        self.capture = capture
        return collector

    def assert_mayhem_untouched(self, app, collector):
        self.assertEqual(self.mayhem_before['offer'], app.tracker.offer, 'tracker.offer recebeu dados da Arena')
        self.assertEqual(self.mayhem_before['offer_tags'], getattr(app, 'offer_tags', None),
                         'offer_tags recebeu dados da Arena')
        self.assertEqual(self.mayhem_before['ledger'],
                         json.dumps(collector.ledger.export(), sort_keys=True, default=str),
                         'ledger do Mayhem recebeu dados da Arena')
        with_champion = [c for c in app.tracker.set_match.call_args_list
                         if len(c.args) > 1 and c.args[1] is not None]
        self.assertEqual([], with_champion, 'tracker.set_match recebeu o campeão da partida de Arena')

    def arena_offers(self, app):
        return [c.args[1] for c in app.note_arena_offer.call_args_list]


class CherryMatchGoesToArena(CollectorCase):
    def test_offer_is_read_with_arena_index_and_noted(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=synthetic_index(ARENA_IDS)):
            self.run_loop(app, synthetic_payload('CHERRY'))
        observed_readings = [r for r in self.arena_offers(app) if r.get('status') == 'observed']
        self.assertTrue(observed_readings, 'a oferta da Arena deveria chegar a note_arena_offer')
        self.assertEqual([(0, 11), (1, 12), (2, 13)],
                         [(c['slot'], c['id']) for c in observed_readings[-1]['cards']])

    def test_offer_does_not_enter_mayhem(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=synthetic_index(ARENA_IDS)):
            collector = self.run_loop(app, synthetic_payload('CHERRY'))
        self.assertGreaterEqual(self.capture.call_count, 1, 'pré-condição: a tela foi lida')
        self.assert_mayhem_untouched(app, collector)

    def test_without_arena_pack_still_does_not_enter_mayhem(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=None):
            collector = self.run_loop(app, synthetic_payload('CHERRY'))
        self.assert_mayhem_untouched(app, collector)


class KnownArenaMatchWithApiDown(CollectorCase):
    def mark_arena(self, app):
        def before(collector):
            app.note_live(collector.key, CHERRY_PAYLOAD, JAX)   # agora: arena_active verdadeiro
            self.assertTrue(app.arena_active(collector.key), 'pré-condição: partida marcada como Arena')
        return before

    def test_api_failure_keeps_arena_path(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=synthetic_index(ARENA_IDS)):
            collector = self.run_loop(app, api_error=True, before=self.mark_arena(app))
        self.assert_mayhem_untouched(app, collector)

    def test_api_failure_reading_goes_to_arena_with_arena_ids(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=synthetic_index(ARENA_IDS)):
            self.run_loop(app, api_error=True, before=self.mark_arena(app))
        ids = [[c['id'] for c in r['cards']] for r in self.arena_offers(app) if r.get('status') == 'observed']
        self.assertTrue(ids)
        self.assertEqual([11, 12, 13], ids[-1])


class HostWithoutArenaHooksIsMayhem(CollectorCase):
    def mock_app(self):
        app = self.equip(Mock())
        return app

    def offer_ids(self, app):
        return [c['id'] for c in app.tracker.offer or []]

    def test_mock_app_with_api_down_reads_mayhem_offer(self):
        # Mock: arena_active(key) devolve um Mock (verdadeiro, mas não True) -> continua Mayhem
        app = self.mock_app()
        self.run_loop(app, api_error=True)
        self.assertEqual(list(MAYHEM_IDS), self.offer_ids(app))
        app.note_arena_offer.assert_not_called()

    def test_mock_app_with_kiwi_reads_mayhem_offer(self):
        app = self.mock_app()
        self.run_loop(app, synthetic_payload('KIWI'))
        self.assertEqual(list(MAYHEM_IDS), self.offer_ids(app))
        app.note_arena_offer.assert_not_called()

    def test_mock_app_with_cherry_keeps_mayhem_rule_only_kiwi(self):
        # design.md: o coletor do Mayhem só lê ofertas em gameMode KIWI
        app = self.mock_app()
        self.run_loop(app, synthetic_payload('CHERRY'))
        self.assertIsNone(app.tracker.offer)
        app.note_arena_offer.assert_not_called()

    def test_plain_host_with_api_down_reads_mayhem_offer(self):
        app = self.equip(SyntheticPlainHost())
        self.run_loop(app, api_error=True)
        self.assertEqual(list(MAYHEM_IDS), self.offer_ids(app))

    def test_plain_host_with_kiwi_reads_mayhem_offer(self):
        app = self.equip(SyntheticPlainHost())
        self.run_loop(app, synthetic_payload('KIWI'))
        self.assertEqual(list(MAYHEM_IDS), self.offer_ids(app))


class KiwiMatchUnchanged(CollectorCase):
    def test_kiwi_on_arena_capable_host_reads_mayhem_offer(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=synthetic_index(ARENA_IDS)):
            self.run_loop(app, synthetic_payload('KIWI'))
        self.assertEqual(list(MAYHEM_IDS), [c['id'] for c in app.tracker.offer or []])
        app.note_arena_offer.assert_not_called()

    def test_kiwi_does_not_mark_arena(self):
        app = self.arena_host()
        with mock.patch('tools.arena.overlay.offer_names', return_value=synthetic_index(ARENA_IDS)):
            collector = self.run_loop(app, synthetic_payload('KIWI'))
        self.assertFalse(app.arena_active(collector.key))
        self.assertIsNone(app.arena_view(time.monotonic()))

    def test_kiwi_champion_goes_to_mayhem_tracker(self):
        app = self.arena_host()
        self.run_loop(app, synthetic_payload('KIWI'))
        champions = [c.args[1] for c in app.tracker.set_match.call_args_list if len(c.args) > 1 and c.args[1]]
        self.assertTrue(champions, 'na partida KIWI o campeão segue para o tracker do Mayhem')
        self.assertEqual(24, champions[-1]['champion_id'])


if __name__ == '__main__':
    unittest.main()
