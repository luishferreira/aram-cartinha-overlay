"""Testes de especificação: coletor visual (VisualCollector) com o painel de QUATRO cartas.

Fontes das expectativas:
- pedido do coletor de quatro cartas (08/12/2026), itens 1-5;
- docs/debug-overlay.md, parágrafo "Painel de quatro cartas (08/12/2026)" e "Precisão das escolhas".

Regras cobertas:
1. layout lembrado na partida; troca -> evento "offer_layout" (novo e anterior); partida nova -> três.
2. escolha pela animação só vira carta se a oferta guardada (OCR) é do mesmo layout do detector e
   o slot existe nela; senão, rodada pendente de validação, sem carta.
3. referência salva: quatro cartas -> recorte x 240-1680; três -> x 430-1495; reabrir restaura
   nas posições do layout.
4. evento "match_mode" (gameMode, mapName, mapNumber, mapTerrain) uma vez por partida, só com API.
5. quadros antigos sem layout (tupla de 7 campos) são lidos como três cartas pelo laço de OCR.

Fixtures:
- tests/fixtures/four-card-offer/real-2026-12-07-four-cards.png: print REAL 1920x1080 PT-BR.
- tests/fixtures/visual-selection/v1-000.jpg: quadro REAL de três cartas (recolocado em 1080p).
- imagens de ruído, telas OCR, nomes (ids 9001+), payloads da API e processos do jogo: SINTÉTICOS.
Sem janelas Tk, sem rede, sem captura real (ImageGrab/capture/fetch_local substituídos).
"""
import json
from pathlib import Path
import tempfile
import threading
import shutil
import unittest
from unittest import mock
from unittest.mock import Mock

import numpy as np
from PIL import Image, ImageChops

from tools.live.offer_layouts import card_layout
from tools.live.offer_reader import read_offer
from tools.live.tracking import DebugTracker
from tools.live.visual_collector import VisualCollector

from tests.test_spec_four_card_offer import (FOUR_PNG, THREE_OPEN, selection_frame, synthetic_four_card_lines,
                                             synthetic_names, synthetic_screen, synthetic_three_card_lines)

ROOT = Path(__file__).resolve().parents[1]
TEST_TMP = ROOT / "data/test-tmp"

# Processos SINTÉTICOS do jogo: process_start diferente = outra partida.
SYNTHETIC_GAME = {"pid": 123, "process_start": 987654, "x": 0, "y": 0, "width": 1920, "height": 1080}
SYNTHETIC_OTHER_GAME = dict(SYNTHETIC_GAME, process_start=987999)

# Spec (item 3): recortes salvos (left, top, right, bottom). Topo/base não fazem parte do pedido;
# o pedido fixa só a faixa x. Altura conferida só pela largura (ver asserts).
FOUR_X = (240, 1680)
THREE_X = (430, 1495)


def four_image():
    with Image.open(FOUR_PNG) as image:
        return image.convert("RGB")


def synthetic_noise_image(seed=7):
    """Quadro SINTÉTICO 1920x1080 com textura (ruído), para recortes com descritor definido."""
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, (1080, 1920, 3), dtype=np.uint8), "RGB")


def synthetic_four_cards():
    """Cartas no formato do leitor de títulos (read_offer) sobre a tela OCR SINTÉTICA de quatro cartas."""
    reading = read_offer(synthetic_screen(synthetic_four_card_lines()), synthetic_names(), "four")
    assert reading.get("status") == "observed", reading
    return reading["cards"]


def synthetic_three_cards():
    """Idem para três cartas (formato antigo/atual)."""
    reading = read_offer(synthetic_screen(synthetic_three_card_lines()), synthetic_names(), "three")
    assert reading.get("status") == "observed", reading
    return reading["cards"]


def make_app(folder):
    app = Mock()
    app.local = app.run = Path(folder)
    app.tracker, app.lock = DebugTracker(), threading.RLock()
    app.catalog, app.names = [], synthetic_names()
    return app


def logged(app, kind):
    return [c.kwargs for c in app.log.call_args_list if c.args and c.args[0] == kind]


class StopAfter:
    """Substitui app.stop: encerra depois de `limit` esperas; on_wait roda a cada espera."""
    def __init__(self, limit, on_wait=None):
        self.limit, self.count, self.on_wait = limit, 0, on_wait

    def is_set(self):
        return self.count >= self.limit

    def wait(self, _=None):
        self.count += 1
        if self.on_wait:
            self.on_wait()


class CollectorCase(unittest.TestCase):
    def setUp(self):
        TEST_TMP.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self._folder.name)
        self.app = make_app(self.folder)
        self.collector = VisualCollector(self.app)
        self.collector.bind(SYNTHETIC_GAME)

    def tearDown(self):
        self._folder.cleanup()

    def preferred_layout(self):
        """Layout que a sonda confere primeiro (doc: 'O layout visto na partida é conferido primeiro')."""
        seen = []

        def fake_panel_layout(image, origin=None, prefer="three", arena=False):
            seen.append(prefer)
            return "absent", None
        self.app.host.foreground_game.return_value = SYNTHETIC_GAME
        self.app.host.tab_pressed.return_value = False
        stop = threading.Event()
        stop.set()
        self.app.stop = stop
        with mock.patch("tools.live.visual_collector.ImageGrab.grab", return_value=Image.new("RGB", (960, 390))), \
                mock.patch("tools.live.visual_collector.panel_layout", side_effect=fake_panel_layout):
            self.collector.light_frame(SYNTHETIC_GAME, 0.0)
        self.assertEqual(len(seen), 1, "a sonda deveria consultar o detector uma vez")
        return seen[0]

    def run_one_full_frame(self, image, game=SYNTHETIC_GAME):
        """Uma iteração de run() com quadro completo (ImageGrab substituído pela imagem dada)."""
        self.app.host.foreground_game.return_value = game
        self.app.host.tab_pressed.return_value = False
        self.app.host.cursor_position.return_value = None
        self.app.stop = StopAfter(1)
        self.collector.ocr_loop = lambda: None  # o laço de OCR não faz parte deste teste
        self.collector.full_until = float("inf")
        with mock.patch("tools.live.visual_collector.ImageGrab.grab", side_effect=lambda **kw: image.copy()):
            self.collector.run()
        self.assertEqual(logged(self.app, "visual_error"), [], "iteração do coletor falhou")


# --------------------------------------------------------------------------------------------
# Item 1: layout lembrado na partida
# --------------------------------------------------------------------------------------------
class LayoutIsRememberedPerMatchSpec(CollectorCase):
    def test_new_match_starts_with_three_cards(self):
        self.assertEqual(self.preferred_layout(), "three")

    def test_change_to_four_logs_offer_layout_with_new_and_previous(self):
        self.collector.note_layout("four")
        self.assertEqual(logged(self.app, "offer_layout"), [{"layout": "four", "previous": "three"}])

    def test_four_is_remembered_and_checked_first(self):
        self.collector.note_layout("four")
        self.assertEqual(self.preferred_layout(), "four")

    def test_same_layout_again_is_not_logged_again(self):
        self.collector.note_layout("four")
        self.collector.note_layout("four")
        self.assertEqual(len(logged(self.app, "offer_layout")), 1)

    def test_frame_without_layout_keeps_remembered_layout_silently(self):
        # Painel ausente não tem layout: não é troca.
        self.collector.note_layout("four")
        self.collector.note_layout(None)
        self.assertEqual(len(logged(self.app, "offer_layout")), 1)
        self.assertEqual(self.preferred_layout(), "four")

    def test_back_to_three_logs_previous_four(self):
        self.collector.note_layout("four")
        self.collector.note_layout("three")
        self.assertEqual(logged(self.app, "offer_layout")[-1], {"layout": "three", "previous": "four"})

    def test_rebinding_same_game_keeps_layout(self):
        self.collector.note_layout("four")
        self.collector.bind(SYNTHETIC_GAME)
        self.assertEqual(self.preferred_layout(), "four")

    def test_other_game_process_returns_to_three(self):
        self.collector.note_layout("four")
        self.collector.bind(SYNTHETIC_OTHER_GAME)
        self.app.host.foreground_game.return_value = SYNTHETIC_OTHER_GAME
        seen = []

        def fake_panel_layout(image, origin=None, prefer="three", arena=False):
            seen.append(prefer)
            return "absent", None
        stop = threading.Event()
        stop.set()
        self.app.stop = stop
        with mock.patch("tools.live.visual_collector.ImageGrab.grab", return_value=Image.new("RGB", (960, 390))), \
                mock.patch("tools.live.visual_collector.panel_layout", side_effect=fake_panel_layout):
            self.collector.light_frame(SYNTHETIC_OTHER_GAME, 0.0)
        self.assertEqual(seen, ["three"])


class LayoutChangeOnRealFramesSpec(CollectorCase):
    """Fluxo completo de run() com quadros reais: o detector decide o layout, o coletor registra."""

    def test_real_four_card_frame_logs_change_from_three(self):
        self.run_one_full_frame(four_image())
        self.assertEqual(logged(self.app, "offer_layout"), [{"layout": "four", "previous": "three"}])

    def test_real_three_card_frame_after_four_logs_change_back(self):
        self.run_one_full_frame(four_image())
        self.run_one_full_frame(selection_frame(THREE_OPEN[0]))
        self.assertEqual(logged(self.app, "offer_layout")[-1], {"layout": "three", "previous": "four"})

    def test_real_three_card_frame_in_new_match_logs_nothing(self):
        self.run_one_full_frame(selection_frame(THREE_OPEN[0]))
        self.assertEqual(logged(self.app, "offer_layout"), [])

    def test_four_cards_in_next_match_are_a_change_from_three_again(self):
        self.run_one_full_frame(four_image())
        self.run_one_full_frame(four_image(), game=SYNTHETIC_OTHER_GAME)
        self.assertEqual(logged(self.app, "offer_layout"),
                         [{"layout": "four", "previous": "three"}, {"layout": "four", "previous": "three"}])


# --------------------------------------------------------------------------------------------
# Item 2: escolha pela animação
# --------------------------------------------------------------------------------------------
class AnimationChoiceNeedsMatchingOfferSpec(CollectorCase):
    T = 100.0

    def prepare(self, cards, image, detector_layout):
        """Oferta lida pelo OCR (cards) + quadro estável da oferta + detector no layout dado."""
        self.collector.accept_offer({"status": "observed", "cards": cards}, image, self.T)
        self.collector.update_offer_context(image, self.T)
        self.collector.detector.update(image, self.T, "present", detector_layout)

    def choose(self, slot, image):
        self.collector.animation_choice(slot, image, self.T+.1)

    def assert_pending_without_card(self):
        self.assertEqual(self.collector.ledger.selected, [], "não pode registrar carta")
        self.assertTrue(self.app.tracker.validation_pending)
        self.assertTrue(any(not r.get("resolved") for r in self.collector.ledger.rounds))

    def test_four_card_offer_and_four_card_detector_selects_each_slot(self):
        for slot in range(4):
            with self.subTest(slot=slot):
                self.tearDown(); self.setUp()  # partida limpa por slot
                image = four_image()
                self.prepare(synthetic_four_cards(), image, "four")
                self.choose(slot, image)
                self.assertEqual([c["id"] for c in self.collector.ledger.selected], [9001+slot])
                self.assertEqual(self.collector.ledger.selected[0].get("evidence"), "selection_animation")

    def test_four_card_offer_with_three_card_detector_stays_pending(self):
        image = four_image()
        self.prepare(synthetic_four_cards(), image, "three")
        self.choose(0, image)
        self.assert_pending_without_card()

    def test_three_card_offer_with_four_card_detector_stays_pending(self):
        # Slot 0 existe na oferta, mas o layout difere: não pode virar a carta 9101.
        image = synthetic_noise_image()
        self.prepare(synthetic_three_cards(), image, "four")
        self.choose(0, image)
        self.assert_pending_without_card()

    def test_fourth_slot_missing_from_three_card_offer_stays_pending(self):
        image = synthetic_noise_image()
        self.prepare(synthetic_three_cards(), image, "four")
        self.choose(3, image)
        self.assert_pending_without_card()

    def test_slot_missing_from_partial_four_card_offer_stays_pending(self):
        # Oferta de quatro com só três cartas guardadas: slot 3 não existe nela.
        image = four_image()
        self.prepare(synthetic_four_cards()[:3], image, "four")
        self.choose(3, image)
        self.assert_pending_without_card()

    def test_three_card_offer_and_detector_still_select(self):
        # Comportamento anterior preservado (ids sintéticos, quadro de ruído sintético).
        for slot in range(3):
            with self.subTest(slot=slot):
                self.tearDown(); self.setUp()  # partida limpa por slot
                image = synthetic_noise_image()
                self.prepare(synthetic_three_cards(), image, "three")
                self.choose(slot, image)
                self.assertEqual([c["id"] for c in self.collector.ledger.selected], [9101+slot])


# --------------------------------------------------------------------------------------------
# Item 3: referência salva de cada oferta
# --------------------------------------------------------------------------------------------
class OfferReferenceCoversLayoutSpec(CollectorCase):
    def saved_reference(self, cards, image):
        self.collector.accept_offer({"status": "observed", "cards": cards}, image, 100.0)
        pngs = list((self.folder / "offers").rglob("*.png"))
        self.assertEqual(len(pngs), 1, "uma referência por oferta")
        with Image.open(pngs[0]) as saved:
            return saved.convert("RGB").copy()

    def test_four_card_reference_spans_x_240_to_1680(self):
        image = four_image()
        saved = self.saved_reference(synthetic_four_cards(), image)
        self.assertEqual(saved.width, FOUR_X[1]-FOUR_X[0])  # 1440
        top = 190  # topo do recorte antigo (430,190,...); o pedido muda só a faixa x
        expected = image.crop((FOUR_X[0], top, FOUR_X[1], top+saved.height))
        self.assertIsNone(ImageChops.difference(saved, expected).getbbox())

    def test_three_card_reference_keeps_x_430_to_1495(self):
        image = synthetic_noise_image()
        saved = self.saved_reference(synthetic_three_cards(), image)
        self.assertEqual(saved.width, THREE_X[1]-THREE_X[0])  # 1065
        top = 190
        expected = image.crop((THREE_X[0], top, THREE_X[1], top+saved.height))
        self.assertIsNone(ImageChops.difference(saved, expected).getbbox())


def icon_files(folder):
    result = {}
    for path in sorted(Path(folder).glob("*.png")):
        with Image.open(path) as image:
            result[path.name] = image.convert("RGB").copy()
    return result


class OfferReferenceIsRestoredOnReopenSpec(CollectorCase):
    """Reabrir (novo coletor, mesma partida) restaura as referências como foram aprendidas ao vivo."""

    def assert_restored_like_live(self, cards, image):
        self.collector.accept_offer({"status": "observed", "cards": cards}, image, 100.0)
        icons = self.folder / "icons"
        live = {}
        for sub in icons.iterdir():
            live.update(icon_files(sub))
        self.assertTrue(any(name.startswith("offer-") for name in live), "nada aprendido ao vivo")
        shutil.rmtree(icons)  # só a referência salva em offers/ sobrevive
        reopened = VisualCollector(self.app)
        reopened.bind(SYNTHETIC_GAME)
        restored = {}
        for sub in icons.iterdir():
            restored.update(icon_files(sub))
        self.assertEqual(sorted(restored), sorted(live))
        for name in live:
            with self.subTest(file=name):
                self.assertIsNone(ImageChops.difference(restored[name], live[name]).getbbox())

    def test_four_card_offer_restored_on_four_card_positions(self):
        self.assert_restored_like_live(synthetic_four_cards(), four_image())

    def test_every_four_card_id_is_restored(self):
        self.collector.accept_offer({"status": "observed", "cards": synthetic_four_cards()}, four_image(), 100.0)
        shutil.rmtree(self.folder / "icons")
        reopened = VisualCollector(self.app)
        reopened.bind(SYNTHETIC_GAME)
        names = [p.name for p in (self.folder / "icons").rglob("offer-*.png")]
        ids = {int(name.split("-")[1]) for name in names}
        self.assertEqual(ids, {9001, 9002, 9003, 9004})

    def test_three_card_offer_restored_on_three_card_positions(self):
        self.assert_restored_like_live(synthetic_three_cards(), synthetic_noise_image())


# --------------------------------------------------------------------------------------------
# Item 4: evento match_mode
# --------------------------------------------------------------------------------------------
SYNTHETIC_GAME_DATA = {"gameMode": "KIWI", "mapName": "Map12", "mapNumber": 12, "mapTerrain": "Default",
                       "gameTime": 30.0}
SYNTHETIC_PAYLOAD = {"gameData": SYNTHETIC_GAME_DATA, "activePlayer": {"level": 3}, "allPlayers": []}
MODE_FIELDS = {"gameMode": "KIWI", "mapName": "Map12", "mapNumber": 12, "mapTerrain": "Default"}


class MatchModeIsLoggedOncePerMatchSpec(CollectorCase):
    def run_ocr_loop(self, responses, waits=8):
        """Roda o laço de OCR com painel ausente; a API é consultada de novo a cada espera.

        responses: lista de respostas de fetch_local (Exception = API fora); a última se repete.
        """
        calls = []

        def fake_fetch():
            value = responses[min(len(calls), len(responses)-1)]
            calls.append(value)
            if isinstance(value, Exception):
                raise value
            return json.loads(json.dumps(value))

        def force_api():
            self.collector.api_at = 0

        self.collector.latest = (self.collector.key, 1, 0.0, None, "absent", False, None, None)
        self.app.stop = StopAfter(waits, force_api)
        with mock.patch("tools.live.visual_collector.fetch_local", side_effect=fake_fetch), \
                mock.patch("tools.live.visual_collector.capture") as capture:
            self.collector.ocr_loop()
        capture.assert_not_called()
        return calls

    def assert_mode_event(self, event):
        for field, value in MODE_FIELDS.items():
            with self.subTest(field=field):
                self.assertEqual(event.get(field), value)

    def test_api_available_logs_match_mode_with_four_fields(self):
        self.run_ocr_loop([SYNTHETIC_PAYLOAD])
        events = logged(self.app, "match_mode")
        self.assertEqual(len(events), 1)
        self.assert_mode_event(events[0])

    def test_repeated_api_readings_log_only_once(self):
        calls = self.run_ocr_loop([SYNTHETIC_PAYLOAD], waits=12)
        self.assertGreaterEqual(len(calls), 3, "o teste precisa de várias leituras da API")
        self.assertEqual(len(logged(self.app, "match_mode")), 1)

    def test_api_unavailable_logs_nothing(self):
        calls = self.run_ocr_loop([ConnectionError("synthetic: API fora")])
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(logged(self.app, "match_mode"), [])

    def test_logged_once_api_answers_later(self):
        calls = self.run_ocr_loop([ConnectionError("synthetic"), ConnectionError("synthetic"), SYNTHETIC_PAYLOAD])
        self.assertGreaterEqual(len(calls), 3, "a API deveria responder na terceira consulta")
        events = logged(self.app, "match_mode")
        self.assertEqual(len(events), 1)
        self.assert_mode_event(events[0])

    def test_new_match_logs_again(self):
        self.run_ocr_loop([SYNTHETIC_PAYLOAD])
        self.collector.bind(SYNTHETIC_OTHER_GAME)
        self.run_ocr_loop([SYNTHETIC_PAYLOAD])
        self.assertEqual(len(logged(self.app, "match_mode")), 2)


# --------------------------------------------------------------------------------------------
# Item 5: quadros antigos sem layout
# --------------------------------------------------------------------------------------------
class LegacyFramesAreReadAsThreeCardsSpec(CollectorCase):
    def run_ocr_on(self, frame_tail, screen):
        """Duas leituras OCR do mesmo quadro (o rastreador pede duas leituras iguais).

        frame_tail: campos depois de (key, sequence, sampled_at); 4 campos = quadro antigo sem layout.
        """
        import time
        image = synthetic_noise_image()
        collector = self.collector
        collector.latest = (collector.key, 1, time.monotonic(), image, *frame_tail)

        def next_frame(*args, **kwargs):
            collector.latest = (collector.key, collector.latest[1]+1, time.monotonic(), image, *frame_tail)
            return json.loads(json.dumps(screen))
        self.app.stop = StopAfter(2)
        with mock.patch("tools.live.visual_collector.fetch_local", side_effect=ConnectionError), \
                mock.patch("tools.live.visual_collector.capture", side_effect=next_frame) as capture:
            collector.ocr_loop()
        return capture

    def test_legacy_frame_title_layout_is_three(self):
        capture = self.run_ocr_on(("present", False, None), synthetic_screen(synthetic_three_card_lines()))
        self.assertGreaterEqual(capture.call_count, 1)
        for call in capture.call_args_list:
            with self.subTest(call=call):
                self.assertIn(call.kwargs.get("title_layout"), (None, "three"))

    def test_legacy_frame_reads_three_card_offer(self):
        self.run_ocr_on(("present", False, None), synthetic_screen(synthetic_three_card_lines()))
        offer = self.app.tracker.offer or []
        self.assertEqual([c["id"] for c in offer], [9101, 9102, 9103])
        self.assertEqual(card_layout(offer), "three")

    def test_frame_with_four_layout_reads_four_card_offer(self):
        # Contraprova: com o layout no quadro, o laço lê quatro cartas.
        capture = self.run_ocr_on(("present", False, None, "four"), synthetic_screen(synthetic_four_card_lines()))
        self.assertEqual({c.kwargs.get("title_layout") for c in capture.call_args_list}, {"four"})
        offer = self.app.tracker.offer or []
        self.assertEqual([c["id"] for c in offer], [9001, 9002, 9003, 9004])
        self.assertEqual(card_layout(offer), "four")


if __name__ == "__main__":
    unittest.main()
