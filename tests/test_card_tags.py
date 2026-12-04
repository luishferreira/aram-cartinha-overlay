import copy
from pathlib import Path
import unittest

from tools.live.card_tags import CardTags, MISMATCH_HOLD, PANEL_HOLD
from tools.live.visual_evidence import PROBE_BOX, offer_occluded, panel_state, scoreboard_visible
from PIL import Image, ImageDraw, ImageOps

ROOT=Path(__file__).resolve().parents[1]
CARDS=[{"id":i,"catalog_name":str(i),"slot":s} for s,i in enumerate((1072,1373,1996))]


def changed_face(image, box=(437,235,747,478)):
    """Synthetic: a different but textured card face (inverted), unlike an all-black block."""
    image=image.copy()
    image.paste(ImageOps.invert(image.crop(box)),box[:2])
    return image


def hovered(image):
    """Synthetic: a hovered card's dark description box over the middle of the panel, placed
    where the live frame of 03/12 had it (side borders and top borders still visible)."""
    image=image.copy()
    ImageDraw.Draw(image).rectangle((610,378,1315,780),fill=(8,14,18),outline=(90,80,60),width=2)
    return image


class CardTagTests(unittest.TestCase):
    def setUp(self):
        self.image=Image.open(ROOT / "research/live-validation/20261030T224149.797765Z/20261030T224149.797765Z.png").convert("RGB")

    def test_partial_first_read_labels_only_known_positions(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        reading={"status":"unobserved","recognized_slots":CARDS[1:]}
        published=tags.publish(reading,self.image,10.1,self.image,"present",now=10.8)
        self.assertIsNone(tags.tags[0])
        self.assertEqual([c["slot"] for c in published],[1,2])
        self.assertEqual(tags.tags[1]["panel_seen_at"],10)
        self.assertEqual(tags.tags[1]["detected_at"],10.8)

    def test_changed_card_keeps_label_as_fallback_then_drops_it_without_confirmation(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        reading={"status":"observed","cards":CARDS}
        tags.publish(reading,self.image,10.1,self.image,"present",now=10.8)
        changed=self.image.copy()
        ImageDraw.Draw(changed).rectangle((437,400,747,478),fill="black")
        tags.frame(changed,"present",11)
        # A hover highlight or one odd frame no longer hides the label (no blinking).
        self.assertEqual(tags.tags[0]["id"],1072)
        self.assertTrue(tags.tags[0]["pending"])
        generation=tags.generations[0]
        # OCR from before the change is still rejected.
        tags.publish(reading,self.image,10.9,changed,"present",now=11.5)
        self.assertTrue(tags.tags[0]["pending"])
        tags.frame(changed,"present",11+MISMATCH_HOLD-.1)
        self.assertEqual(tags.tags[0]["id"],1072)
        tags.frame(changed,"present",11+MISMATCH_HOLD)
        self.assertIsNone(tags.tags[0])
        self.assertEqual(tags.generations[0],generation+1)
        self.assertEqual(tags.tags[1]["id"],1373)

    def test_reroll_read_by_ocr_replaces_the_label_at_once(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        tags.publish({"status":"observed","cards":CARDS},self.image,10.1,self.image,"present",now=10.2)
        changed=changed_face(self.image)
        tags.frame(changed,"present",10.5)
        rerolled=[{"id":2009,"catalog_name":"2009","slot":0}]
        published=tags.publish({"status":"unobserved","recognized_slots":rerolled},changed,10.6,changed,"present",now=10.9)
        self.assertEqual([c["id"] for c in published],[2009])
        self.assertEqual(tags.tags[0]["id"],2009)
        self.assertFalse(tags.tags[0]["pending"])

    def test_same_card_confirmed_after_hover_stops_being_pending(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        reading={"status":"observed","cards":CARDS}
        tags.publish(reading,self.image,10,self.image,"present",now=10.1)
        hovered=changed_face(self.image)
        tags.frame(hovered,"present",10.2)
        self.assertTrue(tags.tags[0]["pending"])
        self.assertEqual(tags.publish(reading,hovered,10.3,hovered,"present",now=10.5),[])
        self.assertFalse(tags.tags[0]["pending"])
        tags.frame(hovered,"present",10.2+MISMATCH_HOLD+1)
        self.assertEqual(tags.tags[0]["id"],1072)

    def test_panel_closure_and_old_frames_never_show_labels(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        reading={"status":"observed","cards":CARDS}
        self.assertEqual(tags.publish(reading,self.image,10,self.image,"present",now=15),[])
        tags.publish(reading,self.image,15,self.image,"present",now=15.5)
        tags.frame(self.image,"absent",16)
        self.assertEqual(tags.tags,[None,None,None])
        self.assertEqual(tags.publish(reading,self.image,15,self.image,"absent",now=16),[])

    def test_refresh_keeps_initial_detection_time_without_duplicate_event(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        reading={"status":"observed","cards":CARDS}
        tags.publish(reading,self.image,10,self.image,"present",now=11)
        self.assertEqual(tags.publish(reading,self.image,11.5,self.image,"present",now=12),[])
        self.assertEqual(tags.tags[0]["detected_at"],11)
        self.assertEqual(tags.tags[0]["observed_at"],12)

    def test_brief_reroll_uncertainty_preserves_unchanged_labels(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        tags.publish({"status":"observed","cards":CARDS},self.image,10,self.image,"present",now=10.1)
        tags.frame(self.image,"present",10.1)
        changed=self.image.copy()
        ImageDraw.Draw(changed).rectangle((805,235,1115,478),fill="black")
        tags.frame(changed,"unknown",10.12)
        tags.frame(changed,"absent",10.15)
        # A brief misclassified panel and a changing card keep every label on screen.
        self.assertEqual([t["id"] for t in tags.tags],[1072,1373,1996])
        self.assertTrue(tags.tags[1]["pending"])
        tags.frame(changed,"unknown",10.3)
        self.assertEqual(tags.tags[2]["id"],1996)

    def test_closed_panel_drops_labels_after_the_hold(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        tags.publish({"status":"observed","cards":CARDS},self.image,10,self.image,"present",now=10.1)
        tags.frame(self.image,"absent",10+PANEL_HOLD-.05)
        self.assertEqual(tags.tags[0]["id"],1072)
        tags.frame(self.image,"absent",10+PANEL_HOLD+.05)
        self.assertEqual(tags.tags,[None,None,None])
        self.assertFalse(tags.panel)

    def test_hover_box_keeps_the_panel_present_instead_of_the_scoreboard(self):
        box=hovered(self.image)
        self.assertEqual(panel_state(box),"present")
        self.assertTrue(offer_occluded(box))
        self.assertFalse(offer_occluded(self.image))
        # The collector only treats a frame as the scoreboard when the panel is not present.
        self.assertTrue(scoreboard_visible(box))
        # The probe cannot see the side borders: it must ask for a full frame, never 'absent'.
        self.assertNotEqual(panel_state(box.crop(PROBE_BOX),PROBE_BOX[:2]),"absent")

    def test_labels_survive_a_long_hover_and_the_hold_restarts_after_it(self):
        tags=CardTags();tags.frame(self.image,"present",10)
        tags.publish({"status":"observed","cards":CARDS},self.image,10,self.image,"present",now=10.1)
        box=hovered(self.image)
        for now in (10.5,12,14,16):
            tags.frame(box,"present",now,occluded=offer_occluded(box))
        self.assertEqual([t["id"] for t in tags.tags],[1072,1373,1996])
        self.assertTrue(tags.tags[1]["pending"])
        # A reroll under the box shows up as a difference once the box is gone.
        changed=changed_face(self.image,(805,235,1115,478))
        tags.frame(changed,"present",16.5)
        tags.frame(changed,"present",16.5+MISMATCH_HOLD-.1)
        self.assertEqual(tags.tags[1]["id"],1373)
        tags.frame(changed,"present",16.5+MISMATCH_HOLD)
        self.assertIsNone(tags.tags[1])
        self.assertEqual(tags.tags[0]["id"],1072)


if __name__ == "__main__":
    unittest.main()
