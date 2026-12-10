"""Spec tests: Arena card-screen detection (panel_layout(..., arena=True)).

Rules: docs/arena/design.md "Detecção da tela de cartas na Arena (10/12/2026)" and
docs/architecture-decisions.md "Arena no mesmo app" (Arena must not change Mayhem).
All frames are synthetic 1920x1080 images.
"""
import ast
import unittest
from pathlib import Path

from tools.live.offer_layouts import THREE
from tools.live.visual_evidence import PROBE_BOX, panel_layout  # adds data/local/overlay-deps to sys.path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]

BACKGROUND = (2, 20, 20)              # below [45,60,65]: dark card faces everywhere
ARENA_EDGES = ((444, 465), (799, 820), (1154, 1174))   # doc: Arena left borders
MAYHEM_EDGES = (440, 808, 1176)       # doc: Mayhem sample points
FACE_POINTS = [(x, y) for x in (590, 960, 1328) for y in (400, 620)]
# Top (y 260) must be above [100,85,70]; lower (y 500/650) above [50,50,50].
FRAMES = {
    "silver": {260: (199, 199, 199), 500: (93, 93, 93), 650: (63, 63, 63)},
    "gold": {260: (214, 176, 98), 500: (120, 100, 60), 650: (90, 76, 55)},
}


def synthetic_arena_frame(tier="silver", faces=BACKGROUND, borders=True):
    im = Image.new("RGB", (1920, 1080), BACKGROUND)
    draw = ImageDraw.Draw(im)
    if borders:
        for left, right in ARENA_EDGES:
            for y, color in FRAMES[tier].items():
                # 3-pixel-tall stripe across the whole measured border range only
                draw.rectangle((left, y-1, right, y+1), fill=color)
    for x, y in FACE_POINTS:
        draw.rectangle((x-3, y-3, x+3, y+3), fill=faces)
    return im


def synthetic_mayhem_frame():
    # Same pixels as the Mayhem silver regression in tests/test_visual_evidence.py.
    im = Image.new("RGB", (1920, 1080), BACKGROUND)
    for x in MAYHEM_EDGES:
        im.putpixel((x, 260), (199, 199, 199))
        im.putpixel((x, 500), (93, 93, 93))
        im.putpixel((x, 650), (63, 63, 63))
    return im


def probe(im, arena):
    return panel_layout(im.crop(PROBE_BOX), PROBE_BOX[:2], THREE, arena=arena)


class ArenaBordersDetectedOnlyInArenaMode(unittest.TestCase):
    def test_arena_frame_is_present_three_with_arena_true(self):
        for tier in FRAMES:
            with self.subTest(tier=tier):
                self.assertEqual(panel_layout(synthetic_arena_frame(tier), None, THREE, arena=True),
                                 ("present", THREE))

    def test_arena_frame_is_not_present_with_arena_false(self):
        # Mayhem points 440/1176 fall outside the Arena borders -> Mayhem rule unchanged.
        for tier in FRAMES:
            with self.subTest(tier=tier):
                state, _ = panel_layout(synthetic_arena_frame(tier), None, THREE, arena=False)
                self.assertNotEqual(state, "present")

    def test_arena_frame_not_present_with_default_arena_argument(self):
        state, _ = panel_layout(synthetic_arena_frame(), None, THREE)
        self.assertNotEqual(state, "present")


class MayhemRuleUnchangedAndFallback(unittest.TestCase):
    def test_mayhem_frame_present_with_arena_false(self):
        self.assertEqual(panel_layout(synthetic_mayhem_frame(), None, THREE, arena=False),
                         ("present", THREE))

    def test_mayhem_frame_still_present_with_arena_true(self):
        # doc: "Se ele não acha nada, a regra do Mayhem ainda é tentada."
        self.assertEqual(panel_layout(synthetic_mayhem_frame(), None, THREE, arena=True),
                         ("present", THREE))


class ProbeMatchesFullFrame(unittest.TestCase):
    def test_probe_equals_full_frame_in_both_modes(self):
        frames = {"arena_silver": synthetic_arena_frame("silver"),
                  "arena_gold": synthetic_arena_frame("gold"),
                  "mayhem": synthetic_mayhem_frame(),
                  "empty": synthetic_arena_frame(borders=False),
                  "bright_faces": synthetic_arena_frame(faces=(200, 200, 200))}
        for name, im in frames.items():
            for arena in (False, True):
                with self.subTest(frame=name, arena=arena):
                    self.assertEqual(probe(im, arena)[0],
                                     panel_layout(im, None, THREE, arena=arena)[0])

    def test_probe_arena_frame_present_with_arena_true(self):
        self.assertEqual(probe(synthetic_arena_frame(), True)[0], "present")


class NoCardsNeverPresentInArena(unittest.TestCase):
    def test_bright_faces_not_present(self):
        for tier in FRAMES:
            with self.subTest(tier=tier):
                im = synthetic_arena_frame(tier, faces=(200, 200, 200))
                self.assertNotEqual(panel_layout(im, None, THREE, arena=True)[0], "present")
                self.assertNotEqual(probe(im, True)[0], "present")

    def test_missing_borders_not_present(self):
        im = synthetic_arena_frame(borders=False)
        self.assertNotEqual(panel_layout(im, None, THREE, arena=True)[0], "present")
        self.assertNotEqual(probe(im, True)[0], "present")


def _tree(rel):
    return ast.parse((ROOT / rel).read_text(encoding="utf-8"))


def _imported_modules(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


class LiveModulesDoNotImportArena(unittest.TestCase):
    def test_no_tools_arena_import(self):
        for rel in ("tools/live/visual_evidence.py", "tools/live/visual_collector.py"):
            with self.subTest(module=rel):
                mods = list(_imported_modules(_tree(rel)))
                self.assertFalse([m for m in mods if m == "tools.arena" or m.startswith("tools.arena.")],
                                 mods)


class CollectorPassesArenaFlag(unittest.TestCase):
    def setUp(self):
        self.calls = [n for n in ast.walk(_tree("tools/live/visual_collector.py"))
                      if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", None)) == "panel_layout"]

    def test_every_panel_layout_call_passes_arena(self):
        self.assertTrue(self.calls)
        for call in self.calls:
            with self.subTest(line=call.lineno):
                self.assertIn("arena", [k.arg for k in call.keywords])

    def test_full_capture_and_probe_both_call_panel_layout(self):
        def origin_src(call):
            return ast.unparse(call.args[1]) if len(call.args) > 1 else \
                next((ast.unparse(k.value) for k in call.keywords if k.arg == "origin"), "None")
        origins = [origin_src(c) for c in self.calls]
        self.assertIn("None", origins)                          # full 1080p capture
        self.assertTrue(any("PROBE_BOX" in o for o in origins), origins)  # probe


if __name__ == "__main__":
    unittest.main()
