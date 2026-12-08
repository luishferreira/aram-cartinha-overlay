"""Geometry of the native offer panel at 1920x1080: three cards or four cards.

The four-card panel was measured on one real 1920x1080 screenshot (07/12): card frames at
x 248-568, 616-936, 984-1304 and 1352-1672, the same 368 px pitch as the three-card panel,
shifted half a card to the left. Hover and selection frames of that panel are not calibrated yet.
"""
THREE, FOUR = "three", "four"
LAYOUTS = (THREE, FOUR)
MAX_SLOTS = 4

CENTERS = {THREE: (592, 960, 1328), FOUR: (408, 776, 1144, 1512)}
# Left edge of the 240 px window the selection animation is measured in (y 270-640).
ANIMATION_LEFT = {THREE: (470, 840, 1210), FOUR: (286, 654, 1022, 1390)}
# A title word belongs to a slot when its centre lies in that x range (native titles, y 400-478).
TITLE_SLOTS = {THREE: ((430, 755), (795, 1125), (1165, 1495)),
               FOUR: ((252, 564), (620, 932), (988, 1300), (1356, 1668))}
# Saved crop of each offer (left, top, right, bottom); offer references are restored from it.
REFERENCE_BOX = {THREE: (430, 190, 1495, 725), FOUR: (240, 190, 1680, 725)}
# Frames kept before a selection, for the diagnostic event bundle.
BUFFER_BOX = {THREE: (420, 170, 1500, 770), FOUR: (230, 170, 1690, 770)}


def known(layout):
    return layout if layout in CENTERS else THREE


def centers(layout):
    return CENTERS[known(layout)]


def slot_count(layout):
    return len(centers(layout))


def card_layout(cards):
    """The layout a reading's cards were read in; older records without it are three-card."""
    for card in cards or ():
        if card and card.get("layout") in CENTERS:
            return card["layout"]
    return THREE
