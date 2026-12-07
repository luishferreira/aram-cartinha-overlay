"""Shared colour, type and spacing tokens in three layers: raw values, roles, components.

The launcher and the in-game overlay read this module, so a tier or state has the same colour
on both surfaces. Every text/background pair listed in TEXT_PAIRS must stay at
or above WCAG 4.5:1, and every boundary in BOUNDARY_PAIRS at or above 3:1.
"""

# Layer 1: raw values. Never referenced directly by widgets.
_NEAR_BLACK = '#0d1014'
_GRAY_900 = '#151a20'
_GRAY_850 = '#1d232b'
_GRAY_800 = '#252d37'
_GRAY_700 = '#2e3742'
_GRAY_500 = '#5a6472'
_GRAY_300 = '#9aa6b2'
_GRAY_50 = '#e8eef3'
_GOLD_400 = '#f2c14e'
_GREEN_400 = '#62d49b'
_BLUE_300 = '#8fb3ff'
_LILAC_300 = '#b9a3d9'
_SLATE_400 = '#808b98'
_CORAL_300 = '#ff8a7a'
_GREEN_950 = '#173a2a'
_GOLD_950 = '#3d3215'
_BLUE_900 = '#2b3b4d'

# Layer 2: roles.
BG = _NEAR_BLACK            # window ground
SURFACE = _GRAY_900         # panels
RAISED = _GRAY_850          # cards inside panels
CONTROL = _GRAY_800         # inputs and secondary buttons
DIVIDER = _GRAY_700         # decorative separators only
BORDER = _GRAY_500          # boundaries that must be seen (3:1 on BG)
TEXT = _GRAY_50
MUTED = _GRAY_300
POSITIVE = _GREEN_400
WARNING = _GOLD_400
NEGATIVE = _CORAL_300
FOCUS = _BLUE_300
SELECTED = _BLUE_900
TIER = {'S': _GOLD_400, 'A': _GREEN_400, 'B': _BLUE_300, 'C': _LILAC_300, 'D': _SLATE_400}

# Layer 3: components.
TAB_ACTIVE_FG = TEXT
TAB_IDLE_FG = MUTED
TAB_INDICATOR = TEXT
BUTTON_BG = CONTROL
BUTTON_FG = TEXT
BUTTON_ACTIVE_BG = _GRAY_700
PRIMARY_BG = TEXT
PRIMARY_FG = BG
DISABLED_BG = CONTROL      # keeps the button's shape visible on a panel
DISABLED_FG = MUTED
PILL = {'ok': (_GREEN_950, POSITIVE), 'warn': (_GOLD_950, WARNING), 'neutral': (CONTROL, TEXT),
        'info': (_BLUE_900, FOCUS)}
CARD_SELF = TEXT            # the player's own champion
CARD_BROWSED = FOCUS        # the champion being looked at
CARD_BETTER = POSITIVE      # ranks above the player's own champion in the chosen source
CARD_IDLE = DIVIDER
TOGGLE_ON_BG = SELECTED       # an open panel or the active build group
TOGGLE_OFF_BG = CONTROL
MARK_BG = WARNING             # score of the card with the highest Keitinha Score in the offer
MARK_FG = BG
OVERLAY_EDGE = BORDER
OVERLAY_ALPHA = .92

# Spacing: a 4 px scale.
SPACE = {'xs': 4, 'sm': 8, 'md': 12, 'lg': 16, 'xl': 24}

# Type. Bahnschrift ships with Windows 10 and 11; Segoe UI is the fallback.
TEXT_FONT = 'Segoe UI'
NUMBER_FONT = 'Bahnschrift'
MIN_POINT_SIZE = 9
# Overlay type scale: score, tier letter, data, label.
OVERLAY_SIZES = {'score': 23, 'tier': 14, 'data': 11, 'label': 9}

TEXT_PAIRS = [(fg, bg) for bg in (BG, SURFACE, RAISED) for fg in (TEXT, MUTED, POSITIVE, WARNING, NEGATIVE, *TIER.values())]
TEXT_PAIRS += [(BUTTON_FG, BUTTON_BG), (PRIMARY_FG, PRIMARY_BG), (DISABLED_FG, DISABLED_BG), (TEXT, SELECTED),
               (MUTED, CONTROL), (MARK_FG, MARK_BG),
               *[(fg, bg) for bg, fg in PILL.values()]]
BOUNDARY_PAIRS = [(BORDER, BG), (OVERLAY_EDGE, BG), (FOCUS, BG), (FOCUS, SURFACE), (CARD_SELF, SURFACE), (CARD_BROWSED, SURFACE),
                  (CARD_BETTER, SURFACE)]


def known_tier(tier):
    """True for S, A, B, C or D with at most one + or - after it; anything else stays undefined."""
    value = str(tier or '')
    return len(value) in (1, 2) and value[0] in TIER and value[1:] in ('', '+', '-')


def tier_color(tier):
    """Colour for a tier label such as 'S', 'A+' or 'B-'; unknown tiers read as muted text."""
    return TIER[str(tier)[0]] if known_tier(tier) else MUTED


def number_font(root):
    """Bahnschrift when the system has it, otherwise the text font."""
    import tkinter.font
    return NUMBER_FONT if NUMBER_FONT in tkinter.font.families(root) else TEXT_FONT


def contrast(foreground, background):
    """WCAG 2 contrast ratio between two #rrggbb colours."""
    def luminance(value):
        channels = [int(value[i:i+2], 16)/255 for i in (1, 3, 5)]
        channels = [c/12.92 if c <= .03928 else ((c+.055)/1.055)**2.4 for c in channels]
        return .2126*channels[0]+.7152*channels[1]+.0722*channels[2]
    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high+.05)/(low+.05)
