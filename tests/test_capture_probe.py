"""Light probe capture: same decisions as a full frame, and full frames only when needed."""
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock, patch

# visual_evidence puts the pinned overlay dependencies (Pillow) on the path first.
from tools.live.visual_evidence import PROBE_BOX, panel_state, scoreboard_visible
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def probe(image):
    return image.crop(PROBE_BOX)


def recorded_frames():
    """Real captured offers/selections from the fixtures, placed as the collector tests do."""
    fixture = ROOT/'tests/fixtures/visual-selection'
    for case in json.loads((fixture/'cases.json').read_text()):
        for frame in case['frames']:
            image = Image.new('RGB', (1920, 1080))
            with Image.open(fixture/frame['path']) as crop:
                image.paste(crop, (420, 170))
            yield image
    fixture = ROOT/'tests/fixtures/yasuo-reroll'
    for frame in json.loads((fixture/'case.json').read_text())['frames']:
        image = Image.new('RGB', (1920, 1080))
        with Image.open(fixture/frame['path']) as crop:
            image.paste(crop.resize((1080, 660)), (420, 120))
        yield image


class ProbeEquivalenceTests(unittest.TestCase):
    def test_probe_matches_full_frame_on_recorded_offers(self):
        seen = set()
        for image in recorded_frames():
            full = panel_state(image)
            seen.add(full)
            self.assertEqual(panel_state(probe(image), PROBE_BOX[:2]), full)
            self.assertEqual(scoreboard_visible(probe(image), PROBE_BOX[:2]), scoreboard_visible(image))
        self.assertIn('present', seen)
        self.assertIn('absent', seen)

    def test_probe_matches_full_frame_on_synthetic_scoreboard(self):
        # Synthetic: the native scoreboard's dark background over the probed rows.
        image = Image.new('RGB', (1920, 1080), (200, 180, 150))
        image.paste((20, 40, 50), (560, 370, 1450, 640))
        self.assertTrue(scoreboard_visible(image))
        self.assertTrue(scoreboard_visible(probe(image), PROBE_BOX[:2]))

    def test_wrong_size_or_origin_is_never_trusted(self):
        image = Image.new('RGB', (1920, 1080))
        self.assertEqual(panel_state(probe(image), (0, 0)), 'uncalibrated')
        self.assertEqual(panel_state(image, PROBE_BOX[:2]), 'uncalibrated')
        self.assertFalse(scoreboard_visible(probe(image)))


class LightCaptureTests(unittest.TestCase):
    def collector(self):
        from tools.live.tracking import DebugTracker
        from tools.live.visual_collector import VisualCollector
        app = Mock()
        app.tracker, app.lock, app.offer_tags = DebugTracker(), threading.RLock(), [None]*3
        app.stop = threading.Event()
        app.host.foreground_game.return_value = {'pid':1, 'process_start':1, 'x':0, 'y':0,
                                                 'width':1920, 'height':1080}
        app.host.tab_pressed.return_value = False
        collector = VisualCollector(app)
        collector.bind = lambda game: setattr(collector, 'key', 'synthetic')
        return collector

    def test_quiet_screen_only_grabs_the_probe(self):
        collector = self.collector()
        # Synthetic map-like colour: neither the offer panel nor the dark scoreboard.
        quiet = Image.new('RGB', (1920, 1080), (120, 110, 95))
        self.assertEqual((panel_state(quiet), scoreboard_visible(quiet)), ('absent', False))
        with patch('tools.live.visual_collector.ImageGrab.grab', return_value=probe(quiet)) as grab,                 patch('tools.live.visual_collector.BACKGROUND_INTERVAL', .05):
            started = time.monotonic()
            self.assertFalse(collector.needs_full(started))
            self.assertTrue(collector.light_frame(collector.app.host.foreground_game(), started))
        left, top, right, bottom = grab.call_args.kwargs['bbox']
        self.assertEqual((right-left)*(bottom-top), (PROBE_BOX[2]-PROBE_BOX[0])*(PROBE_BOX[3]-PROBE_BOX[1]))
        self.assertLess((right-left)*(bottom-top), 1920*1080/5)
        frame = collector.latest
        self.assertEqual((frame[3], frame[4], frame[5]), (None, 'absent', False))
        self.assertEqual(collector.probe_count, 1)

    def test_offer_on_the_probe_switches_to_full_frames(self):
        collector = self.collector()
        offer = next(image for image in recorded_frames() if panel_state(image) == 'present')
        with patch('tools.live.visual_collector.ImageGrab.grab', return_value=probe(offer)):
            now = time.monotonic()
            self.assertFalse(collector.light_frame(collector.app.host.foreground_game(), now))
        self.assertTrue(collector.needs_full(time.monotonic()))
        self.assertIsNone(collector.latest)

    def test_tab_key_ends_the_wait_without_another_grab(self):
        collector = self.collector()
        quiet = Image.new('RGB', (1920, 1080), (120, 110, 95))
        collector.app.host.tab_pressed.side_effect = [False, True]
        with patch('tools.live.visual_collector.ImageGrab.grab', return_value=probe(quiet)) as grab:
            started = time.monotonic()
            self.assertTrue(collector.light_frame(collector.app.host.foreground_game(), started))
        self.assertLess(time.monotonic()-started, .3)
        self.assertEqual(grab.call_count, 1)

    def test_scoreboard_background_without_tab_is_the_shop_and_stays_on_the_probe(self):
        from tools.live import visual_collector as module
        collector = self.collector()
        # Synthetic: the shop's dark background over the whole probe, as in the live shop frame.
        dark = Image.new('RGB', (1920, 1080), (200, 180, 150))
        dark.paste((20, 40, 50), (400, 200, 1500, 800))
        self.assertEqual((panel_state(dark), scoreboard_visible(dark)), ('absent', True))
        with patch('tools.live.visual_collector.ImageGrab.grab', return_value=probe(dark)), \
             patch('tools.live.visual_collector.BACKGROUND_INTERVAL', .05):
            started = time.monotonic()
            self.assertTrue(collector.light_frame(collector.app.host.foreground_game(), started))
            self.assertFalse(collector.needs_full(time.monotonic()))
            # TAB held: the same background is the scoreboard and needs full frames.
            collector.tab_at = time.monotonic()
            self.assertTrue(collector.tab_held(time.monotonic()))
            self.assertFalse(collector.light_frame(collector.app.host.foreground_game(), time.monotonic()))
        self.assertTrue(collector.needs_full(time.monotonic()))
        self.assertFalse(collector.tab_held(collector.tab_at+module.TAB_GRACE+.01))

    def test_level_up_shortens_the_probe_interval_for_a_while(self):
        from tools.live import visual_collector as module
        collector = self.collector()
        self.assertEqual(collector.probe_interval(100), module.BACKGROUND_INTERVAL)
        collector.note_level({'activePlayer':{'level':3}}, 100)
        self.assertEqual(collector.probe_interval(100+module.LEVEL_BURST-1), module.LIGHT_INTERVAL)
        self.assertEqual(collector.probe_interval(100+module.LEVEL_BURST+1), module.BACKGROUND_INTERVAL)
        collector.note_level({'activePlayer':{'level':3}}, 200)
        self.assertEqual(collector.probe_interval(201), module.BACKGROUND_INTERVAL)
        collector.note_level({'activePlayer':{'level':4}}, 200)
        self.assertEqual(collector.probe_interval(201), module.LIGHT_INTERVAL)
        collector.note_level({}, 300)
        self.assertEqual(collector.probe_interval(301), module.BACKGROUND_INTERVAL)

    def test_visible_card_tags_or_an_armed_animation_keep_full_frames(self):
        collector = self.collector()
        now = time.monotonic()
        collector.app.offer_tags = [None, {'id':1}, None]
        self.assertTrue(collector.needs_full(now))
        collector.app.offer_tags = [None]*3
        collector.detector.baseline = [(0, 0)]*3
        self.assertTrue(collector.needs_full(now))


if __name__ == '__main__':
    unittest.main()
