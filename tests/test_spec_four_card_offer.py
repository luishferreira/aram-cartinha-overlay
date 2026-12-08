"""Testes de especificação: painel de QUATRO cartas do ARAM Mayhem (tools/live).

Fontes das expectativas:
- pedido do painel de quatro cartas (08/12/2026), itens 1-8;
- docs/debug-overlay.md, parágrafo "Painel de quatro cartas" e "Precisão das escolhas".

Geometria (spec, print real 1920x1080 de 07/12):
- quatro cartas: molduras x 248-568, 616-936, 984-1304, 1352-1672; centros 408/776/1144/1512.
- três cartas: centros 592/960/1328; bordas esquerdas x 440/808/1176.

Fixtures:
- tests/fixtures/four-card-offer/real-2026-12-07-four-cards.png: print REAL 1920x1080 PT-BR
  (Sobrecarga, Bola de Neve Sagrada, Valsa da Lâmina, A Maior Bola de Neve de Todas!).
- três cartas: quadros REAIS de tests/fixtures/visual-selection (recorte 1080x600 em 420,170) e
  tests/fixtures/yasuo-reroll (540x330 -> 1080x660 em 420,120), recolocados num quadro 1080p.
- telas OCR e nomes de cartas são SINTÉTICOS (ids 9001+), nomeados como tal.

A classe FourCardOverlayGuiSpec cria janelas Tk (minimiza o jogo do usuário). Ela só roda com
ARAM_CARTINHA_GUI_TESTS=1 e não deve ser executada sem autorização.
"""
import io
import json
import os
from pathlib import Path
import tempfile
import queue
import unittest
from unittest import mock

# visual_evidence põe data/local/overlay-deps no sys.path antes do Pillow.
from tools.live.visual_evidence import PROBE_BOX, AnimationDetector, IconBank, panel_layout, panel_state
from PIL import Image, ImageChops

from tools.live.card_tags import CardTags
from tools.live.common import normalized
from tools.live.offer_layouts import REFERENCE_BOX, card_layout
from tools.live.offer_reader import read_offer


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
FOUR_PNG = FIXTURES / "four-card-offer/real-2026-12-07-four-cards.png"

# Spec (item 1).
FOUR_CENTERS = (408, 776, 1144, 1512)
THREE_CENTERS = (592, 960, 1328)


def four_frame():
    with Image.open(FOUR_PNG) as image:
        return image.convert("RGB")


def selection_frame(name):
    """Quadro real de três cartas (visual-selection): recorte 1080x600 colado em (420,170)."""
    image = Image.new("RGB", (1920, 1080))
    with Image.open(FIXTURES / "visual-selection" / name) as crop:
        image.paste(crop, (420, 170))
    return image


def yasuo_frames():
    case = json.loads((FIXTURES / "yasuo-reroll/case.json").read_text(encoding="utf-8"))
    for frame in case["frames"]:
        image = Image.new("RGB", (1920, 1080))
        with Image.open(FIXTURES / "yasuo-reroll" / frame["path"]) as crop:
            image.paste(crop.resize((1080, 660)), (420, 120))
        yield frame["path"], image


def selection_cases():
    return json.loads((FIXTURES / "visual-selection/cases.json").read_text(encoding="utf-8"))


def probe(image):
    return image.crop(PROBE_BOX), PROBE_BOX[:2]


# Três cartas reais com o painel aberto (conferidos visualmente): prata, prismático com cursor.
THREE_OPEN = ("v1-000.jpg", "v2-000.jpg")
# Quadro real depois da escolha (painel fechado, cena do jogo).
CLOSED = "v1-084.jpg"


# --------------------------------------------------------------------------------------------
# Item 2: detector de painel
# --------------------------------------------------------------------------------------------
class FourCardPanelIsRecognizedSpec(unittest.TestCase):
    """Painel de 4 cartas: reconhecido no quadro inteiro e só na sonda, informado como "four"."""

    def test_real_four_card_frame_is_present_four_on_full_frame(self):
        self.assertEqual(panel_layout(four_frame()), ("present", "four"))

    def test_real_four_card_frame_is_present_four_on_probe_crop_only(self):
        # Sem captura extra: o mesmo recorte PROBE_BOX basta.
        crop, origin = probe(four_frame())
        self.assertEqual(panel_layout(crop, origin), ("present", "four"))

    def test_panel_state_reports_present_for_four_cards(self):
        image = four_frame()
        self.assertEqual(panel_state(image), "present")
        crop, origin = probe(image)
        self.assertEqual(panel_state(crop, origin), "present")

    def test_preference_does_not_change_four_card_result(self):
        image = four_frame()
        crop, origin = probe(image)
        for prefer in ("three", "four"):
            with self.subTest(prefer=prefer):
                self.assertEqual(panel_layout(image, prefer=prefer), ("present", "four"))
                self.assertEqual(panel_layout(crop, origin, prefer=prefer), ("present", "four"))


class ThreeCardPanelUnchangedSpec(unittest.TestCase):
    """Painel de 3 cartas continua reconhecido e é informado como "three"."""

    def test_real_open_three_card_frames_are_present_three(self):
        for name in THREE_OPEN:
            image = selection_frame(name)
            with self.subTest(frame=name, view="full"):
                self.assertEqual(panel_layout(image), ("present", "three"))
            crop, origin = probe(image)
            with self.subTest(frame=name, view="probe"):
                self.assertEqual(panel_layout(crop, origin), ("present", "three"))

    def test_preference_four_does_not_change_three_card_result(self):
        for name in THREE_OPEN:
            image = selection_frame(name)
            crop, origin = probe(image)
            with self.subTest(frame=name):
                self.assertEqual(panel_layout(image, prefer="four"), ("present", "three"))
                self.assertEqual(panel_layout(crop, origin, prefer="four"), ("present", "three"))


class NoPanelStaysAbsentSpec(unittest.TestCase):
    def test_synthetic_empty_frames_are_absent_without_layout(self):
        for color in ((0, 0, 0), (2, 20, 20)):
            image = Image.new("RGB", (1920, 1080), color)
            crop, origin = probe(image)
            for prefer in ("three", "four"):
                with self.subTest(color=color, prefer=prefer):
                    self.assertEqual(panel_layout(image, prefer=prefer), ("absent", None))
                    self.assertEqual(panel_layout(crop, origin, prefer=prefer), ("absent", None))

    def test_real_closed_panel_frame_is_not_present_and_has_no_layout(self):
        image = selection_frame(CLOSED)
        for prefer in ("three", "four"):
            state, layout = panel_layout(image, prefer=prefer)
            with self.subTest(prefer=prefer):
                self.assertNotEqual(state, "present")
                self.assertIsNone(layout)


class LayoutsAreNeverConfusedSpec(unittest.TestCase):
    """Invariante: nenhum quadro real de 3 cartas (oferta, reroll, escolha, fechado) vira "four"."""

    def assert_never_four(self, name, image):
        crop, origin = probe(image)
        for prefer in ("three", "four"):
            for view, args in (("full", (image, None)), ("probe", (crop, origin))):
                with self.subTest(frame=name, prefer=prefer, view=view):
                    self.assertNotEqual(panel_layout(*args, prefer=prefer)[1], "four")

    def test_visual_selection_frames_never_read_as_four(self):
        for case in selection_cases():
            for frame in case["frames"]:
                self.assert_never_four(frame["path"], selection_frame(frame["path"]))

    def test_yasuo_reroll_frames_never_read_as_four(self):
        for name, image in yasuo_frames():
            self.assert_never_four(name, image)

    def test_four_card_frame_never_read_as_three(self):
        image = four_frame()
        crop, origin = probe(image)
        for prefer in ("three", "four"):
            with self.subTest(prefer=prefer):
                self.assertNotEqual(panel_layout(image, prefer=prefer)[1], "three")
                self.assertNotEqual(panel_layout(crop, origin, prefer=prefer)[1], "three")


class PreferenceOnlyChangesOrderSpec(unittest.TestCase):
    """Invariante: prefer (layout visto antes) não muda o resultado de nenhum quadro real."""

    def test_prefer_three_and_four_agree_on_every_real_frame(self):
        frames = [(f["path"], selection_frame(f["path"])) for c in selection_cases() for f in c["frames"]]
        frames += list(yasuo_frames())
        frames.append(("four", four_frame()))
        for name, image in frames:
            crop, origin = probe(image)
            with self.subTest(frame=name, view="full"):
                self.assertEqual(panel_layout(image, prefer="three"), panel_layout(image, prefer="four"))
            with self.subTest(frame=name, view="probe"):
                self.assertEqual(panel_layout(crop, origin, prefer="three"),
                                 panel_layout(crop, origin, prefer="four"))


# --------------------------------------------------------------------------------------------
# Item 3: leitor de títulos
# --------------------------------------------------------------------------------------------
SYNTHETIC_NAMES_TEXT = {
    9001: "Sobrecarga",
    9002: "Bola de Neve Sagrada",
    9003: "Valsa da Lâmina",
    9004: "A Maior Bola de Neve de Todas!",
    9101: "Carta Sintetica Esquerda",
    9102: "Carta Sintetica Meio",
    9103: "Carta Sintetica Direita",
}


def synthetic_names():
    names = {}
    for ident, text in SYNTHETIC_NAMES_TEXT.items():
        names.setdefault(normalized(text), {})[ident] = text
    return names


def synthetic_line(words):
    """words: (texto, x, y, largura)."""
    return {"text": " ".join(w[0] for w in words),
            "words": [{"text": t, "x": x, "y": y, "width": w, "height": 18} for t, x, y, w in words]}


def synthetic_screen(lines):
    return {"status": "captured", "ocr_status": "recognized", "width": 1920, "height": 1080,
            "ocr_lines": lines}


def synthetic_four_card_lines():
    """Posições medidas no print real de 07/12 (títulos de uma linha y~436; duas linhas y~417/444)."""
    return [
        synthetic_line([("Sobrecarga", 354, 436, 104)]),                       # centro ~406
        synthetic_line([("Bola", 674, 436, 38), ("de", 718, 436, 22),
                        ("Neve", 746, 436, 46), ("Sagrada", 798, 436, 78)]),   # centro ~775
        synthetic_line([("Valsa", 1066, 436, 58), ("da", 1130, 436, 22),
                        ("Lâmina", 1158, 436, 62)]),                          # centro ~1143
        synthetic_line([("A", 1397, 417, 12), ("Maior", 1416, 417, 54), ("Bola", 1478, 417, 40),
                        ("de", 1524, 417, 22), ("Neve", 1552, 417, 48), ("de", 1606, 417, 21)]),
        synthetic_line([("Todas!", 1480, 444, 64)]),                           # 2a linha do 4o título
    ]


def synthetic_three_card_lines():
    # Títulos centrados em 592/960/1328, y=436 como no painel de três cartas.
    return [
        synthetic_line([("Carta", 500, 436, 50), ("Sintetica", 556, 436, 80), ("Esquerda", 642, 436, 42)]),
        synthetic_line([("Carta", 880, 436, 50), ("Sintetica", 936, 436, 80), ("Meio", 1022, 436, 18)]),
        synthetic_line([("Carta", 1228, 436, 50), ("Sintetica", 1284, 436, 80), ("Direita", 1370, 436, 30)]),
    ]


class FourCardTitlesAreReadSpec(unittest.TestCase):
    def setUp(self):
        self.names = synthetic_names()

    def test_four_titles_are_assigned_to_four_slots_in_order(self):
        result = read_offer(synthetic_screen(synthetic_four_card_lines()), self.names, "four")
        self.assertEqual(result.get("status"), "observed")
        self.assertEqual([(c["slot"], c["id"]) for c in result["cards"]],
                         [(0, 9001), (1, 9002), (2, 9003), (3, 9004)])

    def test_four_card_cards_carry_layout_four(self):
        result = read_offer(synthetic_screen(synthetic_four_card_lines()), self.names, "four")
        self.assertEqual([c.get("layout") for c in result.get("cards", [])], ["four"]*4)

    def test_two_line_title_is_read(self):
        # "A Maior Bola de Neve de" (y 417) + "Todas!" (y 444) = uma carta, slot 3.
        result = read_offer(synthetic_screen(synthetic_four_card_lines()), self.names, "four")
        slot3 = [c for c in result.get("cards", []) if c["slot"] == 3]
        self.assertEqual([c["id"] for c in slot3], [9004])

    def test_missing_fourth_title_is_not_published_as_complete(self):
        lines = synthetic_four_card_lines()[:3]  # sem as duas linhas do 4o título
        result = read_offer(synthetic_screen(lines), self.names, "four")
        self.assertNotEqual(result.get("status"), "observed")

    def test_partial_four_card_reading_keeps_recognized_slots_with_layout_four(self):
        lines = synthetic_four_card_lines()[:3]
        result = read_offer(synthetic_screen(lines), self.names, "four")
        recognized = result.get("recognized_slots", [])
        self.assertEqual([(c["slot"], c["id"], c.get("layout")) for c in recognized],
                         [(0, 9001, "four"), (1, 9002, "four"), (2, 9003, "four")])

    def test_duplicate_titles_in_four_card_offer_are_rejected(self):
        lines = synthetic_four_card_lines()
        # Slot 2 lê "Sobrecarga" também: duplicata -> oferta rejeitada.
        lines[2] = synthetic_line([("Sobrecarga", 1092, 436, 104)])
        result = read_offer(synthetic_screen(lines), self.names, "four")
        self.assertNotEqual(result.get("status"), "observed")

    def test_ambiguous_partial_title_is_not_matched_to_nearest_card(self):
        # "Bola de Neve" é trecho de dois nomes; não pode virar nenhum deles.
        lines = synthetic_four_card_lines()
        lines[1] = synthetic_line([("Bola", 704, 436, 38), ("de", 748, 436, 22), ("Neve", 776, 436, 46)])
        result = read_offer(synthetic_screen(lines), self.names, "four")
        self.assertNotEqual(result.get("status"), "observed")
        self.assertNotIn(1, [c["slot"] for c in result.get("recognized_slots", [])])


class ThreeCardTitlesUnchangedSpec(unittest.TestCase):
    def setUp(self):
        self.names = synthetic_names()
        self.screen = synthetic_screen(synthetic_three_card_lines())

    def test_three_layout_reads_three_slots(self):
        result = read_offer(self.screen, self.names, "three")
        self.assertEqual(result.get("status"), "observed")
        self.assertEqual([(c["slot"], c["id"]) for c in result["cards"]], [(0, 9101), (1, 9102), (2, 9103)])

    def test_three_card_cards_have_no_layout_key(self):
        result = read_offer(self.screen, self.names, "three")
        self.assertEqual([("layout" in c) for c in result.get("cards", [])], [False]*3)

    def test_default_layout_equals_explicit_three(self):
        self.assertEqual(read_offer(self.screen, self.names), read_offer(self.screen, self.names, "three"))

    def test_real_live_offer_fixture_has_no_layout_key(self):
        # Fixture real (live-offer-1920.json) com os próprios nomes, como dicionário sintético.
        fixture = json.loads((FIXTURES / "live-offer-1920.json").read_text(encoding="utf-8"))
        names = {}
        for ident, line in zip(fixture["expected_ids"], fixture["screen"]["ocr_lines"]):
            names.setdefault(normalized(line["text"]), {})[ident] = line["text"]
        result = read_offer(fixture["screen"], names, "three")
        self.assertEqual([c["id"] for c in result.get("cards", [])], fixture["expected_ids"])
        self.assertFalse(any("layout" in c for c in result["cards"]))


# --------------------------------------------------------------------------------------------
# Item 4: o layout chega ao OCR
# --------------------------------------------------------------------------------------------
class ProbeCapturePassesTitleLayoutSpec(unittest.TestCase):
    def run_capture(self, **kwargs):
        from tools.live import probe
        completed = mock.Mock(returncode=0, stdout="{}", stderr="")
        with mock.patch.object(probe, "run_system", return_value=completed) as run:
            probe.capture("synthetic-out.bmp", True, native_titles=True, **kwargs)
        return [str(part) for part in run.call_args[0][0]]

    @unittest.skipUnless(os.name == "nt", "capture só roda no Windows")
    def test_powershell_command_carries_four_layout(self):
        command = self.run_capture(title_layout="four")
        index = command.index("-TitleLayout")
        self.assertEqual(command[index+1], "four")

    @unittest.skipUnless(os.name == "nt", "capture só roda no Windows")
    def test_powershell_command_defaults_to_three(self):
        command = self.run_capture()
        index = command.index("-TitleLayout")
        self.assertEqual(command[index+1], "three")

    @unittest.skipUnless(os.name == "nt", "capture só roda no Windows")
    def test_session_receives_title_layout(self):
        from tools.live import probe
        session = mock.Mock()
        session.recognize.return_value = {"status": "captured"}
        probe.capture("synthetic-out.bmp", True, native_titles=True, input_image="synthetic-in.bmp",
                      session=session, title_layout="four")
        self.assertEqual(session.recognize.call_args.kwargs.get("title_layout"), "four")


class FakeOcrProcess:
    """Processo OCR sintético: registra o pedido e responde com o mesmo id."""

    class _Stream:
        def __init__(self, lines):
            self.lines = lines

        def __iter__(self):
            return iter(self.lines.get, None)

        def close(self):
            self.lines.put(None)

    def __init__(self, *args, **kwargs):
        self.requests = []
        self._lines = queue.Queue()
        self.stdin = self
        self.stdout = self._Stream(self._lines)
        self.stderr = io.StringIO("")
        self.returncode = None

    def write(self, text):
        request = json.loads(text)
        self.requests.append(request)
        self._lines.put(json.dumps({"id": request["id"], "screen": {"status": "captured"}})+"\n")

    def flush(self):
        pass

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0
        self._lines.put(None)

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        return self.returncode

    def close(self):
        pass


class OcrSessionSendsTitleLayoutSpec(unittest.TestCase):
    def recognize(self, **kwargs):
        from tools.live import ocr_session
        created = []

        def fake_popen(*args, **kw):
            created.append(FakeOcrProcess())
            return created[-1]

        with mock.patch.object(ocr_session, "popen", side_effect=fake_popen):
            session = ocr_session.OcrSession()
            try:
                session.recognize("synthetic-four.bmp", native_titles=True, **kwargs)
            finally:
                session.close()
        return created[0].requests[0]

    def test_worker_request_carries_four_layout(self):
        self.assertEqual(self.recognize(title_layout="four").get("title_layout"), "four")

    def test_worker_request_defaults_to_three(self):
        self.assertEqual(self.recognize().get("title_layout"), "three")

    def test_worker_request_keeps_three_when_asked(self):
        self.assertEqual(self.recognize(title_layout="three").get("title_layout"), "three")


# --------------------------------------------------------------------------------------------
# Item 5: marcações
# --------------------------------------------------------------------------------------------
def four_reading():
    return {"status": "observed",
            "cards": [{"id": 9001+s, "slot": s, "layout": "four"} for s in range(4)]}


def three_reading():
    # Formato antigo/atual de três cartas: sem chave "layout".
    return {"status": "observed", "cards": [{"id": 9101+s, "slot": s} for s in range(3)]}


class CardTagsOneEntryPerCardSpec(unittest.TestCase):
    def test_default_has_three_entries(self):
        self.assertEqual(len(CardTags().tags), 3)

    def test_three_layout_has_three_entries(self):
        self.assertEqual(len(CardTags("three").tags), 3)

    def test_four_layout_has_four_entries(self):
        self.assertEqual(len(CardTags("four").tags), 4)

    def test_four_card_panel_seen_switches_to_four_entries(self):
        tags = CardTags()
        tags.frame(four_frame(), "present", 1.0, layout="four")
        self.assertEqual(len(tags.tags), 4)

    def test_four_card_reading_publishes_four_tags(self):
        image = four_frame()
        tags = CardTags()
        tags.frame(image, "present", 1.0, layout="four")
        tags.publish(four_reading(), image, 1.0, image, "present", now=1.1)
        self.assertEqual([t and t["id"] for t in tags.tags], [9001, 9002, 9003, 9004])

    def test_read_offer_output_publishes_on_real_four_card_frame(self):
        # Integração: leitura sintética do OCR -> read_offer("four") -> marcações nas 4 cartas.
        image = four_frame()
        reading = read_offer(synthetic_screen(synthetic_four_card_lines()), synthetic_names(), "four")
        tags = CardTags()
        tags.frame(image, "present", 1.0, layout="four")
        tags.publish(reading, image, 1.0, image, "present", now=1.1)
        self.assertEqual([t and t["id"] for t in tags.tags], [9001, 9002, 9003, 9004])


class CardTagsLayoutSwitchDropsOldTagsSpec(unittest.TestCase):
    def test_three_to_four_leaves_no_old_tag(self):
        three = selection_frame(THREE_OPEN[0])
        tags = CardTags()
        tags.frame(three, "present", 1.0, layout="three")
        tags.publish(three_reading(), three, 1.0, three, "present", now=1.1)
        self.assertTrue(any(tags.tags), "pré-condição: marcações de três cartas publicadas")
        tags.frame(four_frame(), "present", 1.2, layout="four")
        self.assertEqual(tags.tags, [None]*4)

    def test_four_to_three_leaves_no_old_tag(self):
        four = four_frame()
        tags = CardTags("four")
        tags.frame(four, "present", 1.0, layout="four")
        tags.publish(four_reading(), four, 1.0, four, "present", now=1.1)
        self.assertTrue(any(tags.tags), "pré-condição: marcações de quatro cartas publicadas")
        three = selection_frame(THREE_OPEN[0])
        tags.frame(three, "present", 1.2, layout="three")
        self.assertEqual(tags.tags, [None]*3)


class CardTagsRejectReadingFromOtherLayoutSpec(unittest.TestCase):
    def test_three_card_reading_is_not_published_on_four_card_screen(self):
        four, three = four_frame(), selection_frame(THREE_OPEN[0])
        tags = CardTags()
        tags.frame(four, "present", 1.0, layout="four")
        published = tags.publish(three_reading(), three, 1.0, four, "present", now=1.1)
        self.assertEqual((published, tags.tags), ([], [None]*4))

    def test_four_card_reading_is_not_published_on_three_card_screen(self):
        four, three = four_frame(), selection_frame(THREE_OPEN[0])
        tags = CardTags()
        tags.frame(three, "present", 1.0, layout="three")
        published = tags.publish(four_reading(), four, 1.0, three, "present", now=1.1)
        self.assertEqual((published, tags.tags), ([], [None]*3))


# --------------------------------------------------------------------------------------------
# Item 6: detecção da escolha
# --------------------------------------------------------------------------------------------
def shifted_selection_frame(name, dx):
    """Quadro real de visual-selection deslocado dx px na horizontal (recorte colado em 420+dx)."""
    image = Image.new("RGB", (1920, 1080))
    with Image.open(FIXTURES / "visual-selection" / name) as crop:
        image.paste(crop, (420+dx, 170))
    return image


def run_selection(detector, frames, start=0.0, step=1/15):
    """Passa os quadros pelo detector como o coletor faria: painel e layout vindos de panel_layout.

    step=1/15 s, o mesmo espaçamento dos quadros reais de visual-selection."""
    hits = []
    for index, image in enumerate(frames):
        state, layout = panel_layout(image)
        slot = detector.update(image, start+index*step, state, layout)
        if slot is not None:
            hits.append(slot)
    return hits


def synthetic_selection(base, center):
    """Escolha SINTÉTICA montada com a animação REAL do vídeo 1 (carta escolhida no slot 0,
    centro 592; quadros v1-056 em diante, quando as outras cartas já somem), deslocada para que a
    carta escolhida caia em `center`. Antes dela, o painel `base` aberto por 1 s."""
    case = selection_cases()[0]
    assert case["expected_slot"] == 0
    names = [f["path"] for f in case["frames"]]
    animation = names[names.index("v1-056.jpg"):]
    dx = center-THREE_CENTERS[0]
    tail = [shifted_selection_frame(names[-1], dx)]*15
    return [base]*15 + [shifted_selection_frame(name, dx) for name in animation] + tail


class AnimationDetectorFourSlotsSpec(unittest.TestCase):
    def test_synthetic_flash_on_each_four_card_slot_selects_that_slot(self):
        base = four_frame()
        for slot, center in enumerate(FOUR_CENTERS):
            with self.subTest(slot=slot):
                self.assertEqual(run_selection(AnimationDetector(), synthetic_selection(base, center)), [slot])


class AnimationDetectorThreeUnchangedSpec(unittest.TestCase):
    def test_real_selection_videos_still_pick_expected_slot_with_layout(self):
        for case in selection_cases():
            frames = [selection_frame(f["path"]) for f in case["frames"]]
            detector = AnimationDetector()
            hits = []
            for frame, image in zip(case["frames"], frames):
                state, layout = panel_layout(image)
                slot = detector.update(image, frame["time"], state, layout)
                if slot is not None:
                    hits.append(slot)
            with self.subTest(video=case["source_video"]):
                self.assertEqual(hits, [case["expected_slot"]])

    def test_synthetic_flash_on_each_three_card_slot_selects_that_slot(self):
        # Controle do método sintético (animação real deslocada) no layout de três cartas.
        base = selection_frame(THREE_OPEN[0])
        for slot, center in enumerate(THREE_CENTERS):
            with self.subTest(slot=slot):
                self.assertEqual(run_selection(AnimationDetector(), synthetic_selection(base, center)), [slot])


class AnimationDetectorLayoutSwitchDisarmsSpec(unittest.TestCase):
    def test_flash_armed_on_three_cards_does_not_survive_switch_to_four(self):
        three = selection_frame(THREE_OPEN[0])
        animation = synthetic_selection(three, THREE_CENTERS[1])
        # Brilho já armado nas três cartas; antes do fechamento, aparece um painel de quatro cartas.
        frames = animation[:18] + [four_frame()] + animation[18:]
        self.assertEqual(run_selection(AnimationDetector(), frames), [])


# --------------------------------------------------------------------------------------------
# Item 7: registros antigos = três cartas
# --------------------------------------------------------------------------------------------
class LegacyRecordsAreThreeCardsSpec(unittest.TestCase):
    def test_cards_without_layout_are_three(self):
        self.assertEqual(card_layout([{"id": 1, "slot": 0}, {"id": 2, "slot": 1}, {"id": 3, "slot": 2}]), "three")

    def test_empty_or_missing_cards_are_three(self):
        for cards in ([], None):
            with self.subTest(cards=cards):
                self.assertEqual(card_layout(cards), "three")

    def test_cards_with_layout_four_are_four(self):
        self.assertEqual(card_layout([{"id": 9001+s, "slot": s, "layout": "four"} for s in range(4)]), "four")


def restored_bank_files(cards, crop):
    """Restaura um registro de oferta SINTÉTICO (json + png) num IconBank novo; devolve os arquivos."""
    with tempfile.TemporaryDirectory() as offers, tempfile.TemporaryDirectory() as bank_dir:
        (Path(offers) / "offer-1.json").write_text(json.dumps(cards), encoding="utf-8")
        crop.save(Path(offers) / "offer-1.png")
        IconBank(bank_dir).restore_offers(offers)
        result = {}
        for path in sorted(Path(bank_dir).glob("*.png")):
            with Image.open(path) as image:
                result[path.name] = image.convert("RGB").copy()
        return result


class LegacyOfferRestoreIsThreeCardsSpec(unittest.TestCase):
    """IconBank.restore_offers: registro sem "layout" restaura igual a um registro "three"."""

    @classmethod
    def setUpClass(cls):
        image = selection_frame(THREE_OPEN[0])
        crop = image.crop(REFERENCE_BOX["three"])
        legacy = [{"id": 9101+s, "slot": s} for s in range(3)]
        explicit = [dict(card, layout="three") for card in legacy]
        cls.legacy = restored_bank_files(legacy, crop)
        cls.explicit = restored_bank_files(explicit, crop)

    def test_legacy_record_restores_references(self):
        self.assertTrue(self.legacy, "registro antigo não restaurou nenhuma referência")

    def test_legacy_record_restores_same_references_as_three_card_record(self):
        self.assertEqual(sorted(self.legacy), sorted(self.explicit))
        for name in self.legacy:
            with self.subTest(file=name):
                self.assertIsNone(ImageChops.difference(self.legacy[name], self.explicit[name]).getbbox())


# --------------------------------------------------------------------------------------------
# Item 8: overlay compacto — CRIA JANELAS TK. Não executar sem autorização do usuário.
# --------------------------------------------------------------------------------------------
@unittest.skipUnless(os.environ.get("ARAM_CARTINHA_GUI_TESTS") == "1",
                     "GUI: cria janelas Tk (minimiza o LoL); rodar só com ARAM_CARTINHA_GUI_TESTS=1 e autorização")
class FourCardOverlayGuiSpec(unittest.TestCase):
    """GUI — marcações sobre os centros e Comparar fontes/Notas cobrindo as cartas (spec item 8)."""

    @classmethod
    def setUpClass(cls):
        import gc
        import tkinter as tk
        cls.root = tk.Tk()
        cls.root.withdraw()

        def destroy():
            cls.root.destroy()
            cls.root = None
            gc.collect()
        cls.addClassCleanup(destroy)

    def setUp(self):
        from tools.live.compact_overlay import CompactCards

        class Host:
            def make_overlay(self, window_id, **kwargs):
                return window_id

        self.app = CompactCards(self.root, Host())
        self.shown = {}

        def show(window, x, y, width, height, interactive=False):
            self.shown[str(window)] = (x, y, width, height)
            window.geometry(f"{width}x{height}")
        self.app.show = show

    def tearDown(self):
        for callback in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", callback)
        for child in self.root.winfo_children():
            child.destroy()
        self.app = None

    @staticmethod
    def card(value):
        return {"sources": {}, "opgg_popularity": {"rank": 215, "published_entries": 300},
                "keitinha_score": {"value": value, "available_sources": 3}, "combo_evidence": {}}

    def render(self, layout, count):
        cards = [self.card(70.0+slot) for slot in range(count)]
        self.app.prepare(cards, layout)
        for slot, card in enumerate(cards):
            self.app.render_slot(slot, f"Carta sintética {slot}", card, None)

    def header_center(self, slot):
        x, _, width, _ = self.shown[str(self.app.headers[slot][0])]
        return x+width/2

    def test_four_layout_headers_sit_on_four_card_centers(self):
        self.render("four", 4)
        for slot, center in enumerate(FOUR_CENTERS):
            with self.subTest(slot=slot):
                self.assertAlmostEqual(self.header_center(slot), center, delta=1)

    def test_three_layout_headers_sit_on_three_card_centers(self):
        self.render("three", 3)
        for slot, center in enumerate(THREE_CENTERS):
            with self.subTest(slot=slot):
                self.assertAlmostEqual(self.header_center(slot), center, delta=1)

    def test_four_layout_comparison_spans_four_cards(self):
        self.render("four", 4)
        self.app.toggle()  # abre Comparar fontes
        self.app.render_controls(True, None, 20, 300, 200)
        x, _, width, _ = self.shown[str(self.app.details)]
        self.assertEqual((x, width), (248, 1424))
        self.assertEqual([label.winfo_manager() for label in self.app.detail_names[:4]], ["grid"]*4)

    def test_four_layout_notes_span_four_cards(self):
        self.render("four", 4)
        self.app.toggle_notes()
        self.app.render_controls(True, None, 20, 300, 200)
        x, _, width, _ = self.shown[str(self.app.notes)]
        self.assertEqual((x, width), (248, 1424))
        self.assertEqual([column.winfo_manager() for column in self.app.notes_columns[:4]], ["grid"]*4)

    def test_three_layout_hides_fourth_column_and_keeps_old_span(self):
        self.render("three", 3)
        self.app.toggle()
        self.app.render_controls(True, None, 20, 300, 200)
        x, _, width, _ = self.shown[str(self.app.details)]
        self.assertEqual((x, width), (437, 1046))
        self.assertEqual(self.app.detail_names[3].winfo_manager(), "")
        self.app.toggle_notes()
        self.app.render_controls(True, None, 20, 300, 200)
        x, _, width, _ = self.shown[str(self.app.notes)]
        self.assertEqual((x, width), (437, 1046))
        self.assertEqual(self.app.notes_columns[3].winfo_manager(), "")

    def test_back_to_three_after_four_hides_fourth_column(self):
        self.render("four", 4)
        self.render("three", 3)
        self.app.set_layout("three")
        self.assertEqual(self.app.detail_names[3].winfo_manager(), "")
        self.assertEqual(self.app.notes_columns[3].winfo_manager(), "")


if __name__ == "__main__":
    unittest.main()
