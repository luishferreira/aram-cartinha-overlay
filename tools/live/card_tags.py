"""Display-only first readings; never promote partial OCR to an acquired card."""
import time

from tools.live.visual_evidence import descriptor

CENTERS = (592, 960, 1328)
# A label stays as the fallback while the card is re-read: hover highlights, animations and
# single misclassified frames used to hide it until the next OCR, making the overlay blink.
PANEL_HOLD = .6        # The panel must look closed this long before every label is removed.
MISMATCH_HOLD = 2.0    # A changed card face without an OCR confirmation is dropped after this.


def features(image, slot):
    x = CENTERS[slot]
    return (descriptor(image.crop((x-77,235,x+77,390))),
            descriptor(image.crop((x-155,400,x+155,478))))


def compatible(reference, current):
    return all(a is not None and b is not None and float((a*b).sum()) >= threshold
               for a,b,threshold in zip(reference,current,(.88,.90)))


class CardTags:
    def __init__(self):
        self.tags = [None]*3
        self.references = [None]*3
        self.generations = [0]*3
        self.starts = [0.0]*3
        self.panel = False
        self.last_present = 0
        self.mismatch_since = [None]*3

    def clear(self, slot, now):
        self.tags[slot] = self.references[slot] = None
        self.mismatch_since[slot] = None
        self.generations[slot] += 1
        self.starts[slot] = now

    def frame(self, image, panel, now, occluded=False):
        # A reroll can make the global panel classifier uncertain for a moment, and a hovered
        # card looks different from its OCR frame. Neither removes a label at once: a new OCR
        # reading replaces it (publish), and only a lasting change or a closed panel drops it.
        # While a hovered card's description box hides the faces (occluded), a difference is
        # expected and never times out; the hold starts again once the box is gone.
        if panel == "present":
            self.last_present = now
        visible = panel == "present" or (self.panel and now-self.last_present <= PANEL_HOLD)
        if visible and not self.panel:
            self.starts = [now]*3
        for slot in range(3):
            if self.tags[slot] is None:
                continue
            if not visible:
                self.clear(slot, now)
            elif compatible(self.references[slot], features(image, slot)):
                self.mismatch_since[slot] = None
                self.tags[slot]["pending"] = False
            else:
                if self.mismatch_since[slot] is None and not occluded:
                    self.mismatch_since[slot] = now
                self.tags[slot]["pending"] = True
                if not occluded and now-self.mismatch_since[slot] >= MISMATCH_HOLD:
                    self.clear(slot, now)
        self.panel = visible

    def publish(self, reading, source_image, sampled_at, current_image, panel, now=None):
        now = time.monotonic() if now is None else now
        if panel != "present" or now-sampled_at > 4:
            return []
        cards = reading.get("cards",[]) if reading.get("status")=="observed" else reading.get("recognized_slots",[])
        published = []
        for card in cards:
            slot = card["slot"]
            ref = features(source_image,slot)
            if not compatible(ref,features(current_image,slot)):
                continue
            previous = self.tags[slot]
            changed = previous is None or previous["id"] != card["id"]
            if changed:
                if previous is not None:
                    self.generations[slot] += 1
                self.tags[slot] = {**card, "generation":self.generations[slot],
                                   "detected_at":now, "panel_seen_at":self.starts[slot] or sampled_at,
                                   "sampled_at":sampled_at}
                published.append(dict(self.tags[slot]))
            self.tags[slot]["observed_at"] = now
            self.tags[slot]["pending"] = False
            self.references[slot] = ref
            self.mismatch_since[slot] = None
        return published
