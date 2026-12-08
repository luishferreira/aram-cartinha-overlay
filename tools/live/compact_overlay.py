"""Compact native presentation. All measurements target the calibrated 1080p layout."""
import math

from tools.live.source_cards import metric, fit_combo_text, count as count_text, percent as source_percent
from tools.recommendation.keitinha_score import tier_points, displayed, highest_score_slot
from tools.live.offer_layouts import FOUR, MAX_SLOTS, THREE, centers, known, slot_count
from tools.ui import theme
from tools.ui.theme import known_tier, tier_color

BG = theme.BG
EDGE = theme.OVERLAY_EDGE
TEXT = theme.TEXT
MUTED = theme.MUTED
POSITIVE = theme.POSITIVE
WARNING = theme.WARNING
NEGATIVE = theme.NEGATIVE
FONT = theme.TEXT_FONT
SIZE = theme.OVERLAY_SIZES
CENTERS = (592, 960, 1328)  # Three-card panel; offer_layouts.centers() covers both layouts.
# Panels that cover the card bodies (Notas) or sit below the cards (Comparar fontes): left edge
# and width per layout, spanning the native cards.
PANEL_SPAN = {THREE: (437, 1046), FOUR: (248, 1424)}
COMBO_Y = 808  # Native reroll buttons occupy the area below the cards, through y~800.
ITEM_ICON = 26
LINKED_SHOWN = 3
HEADER_WIDTH, HEADER_HEIGHT = 310, 78
# The combo strip has one fixed height for all three cards, so the strips stay aligned.
COMBO_LINE_HEIGHT, COMBO_ITEMS_HEIGHT = 36, 76
SOURCES = (("AK", "aramkit"), ("BL", "blitz"), ("OP", "opgg"), ("AM", "arammayhem_champion_tier"))
LOADING_TEXT = "lendo a carta"
ERROR_TEXT = "Dados locais não carregaram. Abra o launcher, aba Atualizações."
COMPARISON_GROUPS = ("Score", "Tier", "", "", "", "Vitória", "", "Popularidade", "", "Conjunto")
COMPARISON_LABELS = ("Keitinha", "ARAMKit", "Blitz", "OP.GG", "ARAM Mayhem¹", "ARAMKit", "ARAMGG²",
                     "ARAMKit", "Pick OP.GG³", "WR observado")
COMPARISON_NOTES = "¹ tier AM por raridade   ² ARAMGG global   ³ posição calculada pela popularidade"
BUILD_TABLE_HEAD = "Build\tCom a carta\tBuild\tΔ\tPartidas"
ITEM_TABLE_HEAD = "Slot\tUso\tWR\tΔ\tPartidas"
TABLE_HEADS = (BUILD_TABLE_HEAD, ITEM_TABLE_HEAD)
TABLE_TABS = (60, 145, 210, 255)
INCOMPLETE = "Incompleto"


def percent(value):
    """Rates with one decimal: the second decimal of a rate near 50% changes no decision."""
    return source_percent(value, 1)


def signed(delta):
    return f"{delta*100:+.1f}".replace(".", ",") if delta is not None else "—"


def header_state(card):
    """'loading' while read, 'error' when the local base failed, 'unread' when only this card failed."""
    if card is None:
        return "loading"
    if card.get("error"):
        return "unread" if "card_id" in card else "error"
    return "ready"


def tiers(card):
    sources = card.get("sources", {}) if card and not card.get("error") else {}
    return tuple(metric(sources.get(source), "tier") or "—" for _, source in SOURCES)


def header_tiers(card):
    """Tier letters for the header: dots while loading, '—' when a source has no tier here."""
    state = header_state(card)
    if state == "loading":
        return ("·",)*len(SOURCES)
    return ("",)*len(SOURCES) if state == "error" else tiers(card)


def score_text(card, coverage=False):
    """Score with one decimal, for the comparison panel."""
    score = (card or {}).get("keitinha_score", {}) if not (card or {}).get("error") else {}
    value = score.get("value")
    if value is None:
        return "—"
    text = f"{value:.1f}".replace(".", ",")
    if coverage:
        text += f' · {score["available_sources"]}/4 fontes'
    return text


def header_score(card):
    """Whole-number score shown in the header, rounded half up; None when undefined."""
    if header_state(card) != "ready":
        return None
    return displayed((card.get("keitinha_score") or {}).get("value"))


def score_caption(card):
    """Label under the header score; the coverage appears only when a source is missing."""
    state = header_state(card)
    if state == "loading":
        return LOADING_TEXT
    if state == "error":
        return "sem dados"
    if state == "unread":
        return "carta sem leitura"
    score = card.get("keitinha_score") or {}
    available = score.get("available_sources")
    if score.get("value") is not None and available is not None and available < 4:
        return f"Keitinha · {available}/4"
    return "Keitinha"


def header_score_text(card):
    state = header_state(card)
    if state == "loading":
        return "··"
    if state == "error":
        return "!"
    value = header_score(card)
    return "—" if value is None else str(value)


def pick_text(card):
    rank = card.get("opgg_popularity") if header_state(card) == "ready" else None
    return f'Pick #{rank["rank"]}/{rank["published_entries"]}' if rank else "Pick —"


def source_tag(source):
    return "AK" if source == "aramkit" else "GG"


def combo_summary(card):
    """One line for the strip: (chip, text, tone). Pairs show what is missing, never a WR."""
    if not card or card.get("error"):
        return None
    evidence = card.get("combo_evidence", {})
    observed, notes = evidence.get("observed", []), evidence.get("editorial", [])
    if observed:
        combo = observed[0]
        chip = ("par " if combo["kind"] == "observed_pair" else "trio ")+source_tag(combo["source"])
        if not combo["missing_members"]:
            return (chip, "Completo com "+" + ".join(combo["member_names"]), "ok")
        if combo["selected_members"] or not any(n["selected_members"] for n in notes):
            return (chip, "Falta "+" + ".join(combo["missing_names"]), "warn")
    if notes:
        note = notes[0]
        # Keep the actual source text rather than inventing a mechanical summary.
        text = "Outras citadas: "+" + ".join(note["other_names"]) if note["other_names"] else note["text"]
        return ("nota AM", text, "info")
    return None


def group_indicator(card, group):
    """Card WR inside the active build group minus that group's WR, as an arrow and points."""
    if not group or not card or card.get("error"):
        return None, MUTED
    effect = ((card.get("build_groups") or {}).get("card") or {}).get(group)
    if not effect:
        return f"{group} —", MUTED
    # Half up, like the score: the arrow follows the sign of the value shown.
    shown = math.copysign(math.floor(abs(effect["delta"])*1000+.5)/10, effect["delta"])
    value = f"{abs(shown):.1f}".replace(".", ",")
    if shown > 0:
        return f"{group} ▲{value}", POSITIVE
    if shown < 0:
        return f"{group} ▼{value}", NEGATIVE
    return f"{group} {value}", TEXT


def group_section(card):
    groups = (card or {}).get("build_groups") or {}
    if not groups.get("options"):
        return None
    lines = [BUILD_TABLE_HEAD]
    for option in groups["options"]:
        group = option["group"]
        base = groups["baselines"].get(group, {})
        effect = groups["card"].get(group)
        if effect:
            lines.append(f'{group}\t{percent(effect["win_rate"])}\t{percent(base.get("win_rate"))}\t'
                         f'{signed(effect["delta"])}\t{count_text(effect["sample_count"])}')
        else:
            lines.append(f"{group}\tamostra abaixo de 1.000")
    return ("WR por build · ARAMKit", "\n".join(lines))


def whole_percent(value):
    return f"{round(value*100)}%" if value is not None else "—"


def item_number(entity):
    return int(entity.rsplit(":", 1)[1])


def linked_item_cells(card, owned=()):
    """Up to three card-linked items: share of the card's games that built it and WR of card+item."""
    if not card or card.get("error"):
        return []
    owned = set(owned or ())
    cells = []
    for entry in card.get("linked_items", [])[:LINKED_SHOWN]:
        ident = item_number(entry["item_id"])
        cells.append((ident, whole_percent(metric(entry, "pick_rate")), "WR "+whole_percent(metric(entry, "win_rate")),
                      ident in owned))
    return cells


def slot_text(slot):
    return "qualquer" if slot == "all" else f"{slot}º item"


def linked_item_section(card, item_name=None):
    entries = (card or {}).get("linked_items", [])
    if not entries:
        return None
    lines = [ITEM_TABLE_HEAD]
    for entry in entries:
        ident = item_number(entry["item_id"])
        lines.append((item_name(ident) if item_name else None) or entry["name"])
        lines.append(f'{slot_text(entry["slot"])}\t{percent(metric(entry, "pick_rate"))}\t'
                     f'{percent(metric(entry, "win_rate"))}\t{signed(metric(entry, "synergy_delta"))}\t'
                     f'{count_text(metric(entry, "sample_count"))}')
    return ("Itens com esta carta · ARAMKit", "\n".join(lines))


def comparison_values(card):
    """Displayed text and comparable raw value for each comparison row of one card."""
    valid = header_state(card) == "ready"
    sources = card.get("sources", {}) if valid else {}
    kit, gg = sources.get("aramkit"), sources.get("aramgg")
    rank = card.get("opgg_popularity") if valid else None
    observed = card.get("combo_evidence", {}).get("observed", []) if valid else []
    complete = next((c for c in observed if not c["missing_members"]), None)
    combo = "—"
    if complete:
        combo = percent(metric(complete, "win_rate"))+" · "+source_tag(complete["source"])
    elif observed:
        combo = INCOMPLETE
    score = (card.get("keitinha_score") or {}).get("value") if valid else None

    def rate(value):
        return None if value is None else round(value*1000)

    tier_values = [(tier, tier_points(tier) if known_tier(tier) else None) for tier in tiers(card)]
    rank_value = -rank["rank"] if rank else None  # a lower position is more popular
    # The AM tier is ranked per rarity; it is shown but never compared across the offer.
    tier_values[3] = (tier_values[3][0], None)
    return [(score_text(card, coverage=True), None if score is None else round(score*10)), *tier_values,
            (percent(metric(kit, "win_rate")), rate(metric(kit, "win_rate"))),
            (percent(metric(gg, "win_rate")), rate(metric(gg, "win_rate"))),
            (percent(metric(kit, "pick_rate")), rate(metric(kit, "pick_rate"))),
            (f'#{rank["rank"]}/{rank["published_entries"]}' if rank else "—", rank_value),
            (combo, None)]  # complete sets may come from different sources: no best value


def comparison_keys():
    """One unique label per row, 'Group · Source', so rows never collide by source name."""
    keys, group = [], ""
    for name, label in zip(COMPARISON_GROUPS, COMPARISON_LABELS):
        group = name or group
        keys.append(f"{group} · {label}")
    return keys


def comparison_rows(cards):
    """Original source indicators per row; the score stays a separate line."""
    columns = [comparison_values(card) for card in cards]
    return [(key, [column[row][0] for column in columns]) for row, key in enumerate(comparison_keys())]


def comparison_best(cards):
    """Per row, the slot holding the single best displayed value of the same source, else None."""
    columns = [comparison_values(card) for card in cards]
    best = []
    for row in range(len(COMPARISON_LABELS)):
        values = [(column[row][1], slot) for slot, column in enumerate(columns) if column[row][1] is not None]
        if len(values) < 2:
            best.append(None)
            continue
        top = max(value for value, _ in values)
        leaders = [slot for value, slot in values if value == top]
        best.append(leaders[0] if len(leaders) == 1 else None)
    return best


def combo_sections(observed):
    """Group incomplete sets by size, source and chosen members, so one heading covers them."""
    order, missing = [], {}
    for combo in observed:
        pair = combo["kind"] == "observed_pair"
        source = "ARAMKit" if combo["source"] == "aramkit" else "ARAMGG"
        members = tuple(combo.get("member_names", []))
        if not combo.get("missing_names"):
            lines = ["Com: "+" + ".join(members)] if members else []
            lines.append("WR observado "+percent(metric(combo, "win_rate")))
            order.append((("Par" if pair else "Trio")+" completo · "+source, "\n".join(lines)))
            continue
        key = (pair, source, members)
        if key not in missing:
            missing[key] = []
            order.append(key)
        missing[key].append(combo["missing_names"])
    sections = []
    for entry in order:
        if entry not in missing:
            sections.append(entry)
            continue
        pair, source, members = entry
        names = missing[entry]
        lines = ["Com: "+" + ".join(members)] if members else []
        if all(len(group) == 1 for group in names):
            lines.append(("Falta: " if len(names) == 1 else "Falta uma de: ")+", ".join(g[0] for g in names))
        else:
            lines.extend("Falta: "+" + ".join(group) for group in names)
        sections.append((("Pares" if pair else "Trios")+" incompletos · "+source, "\n".join(lines)))
    return sections


def observation_sections(card, item_name=None):
    """Full eligible evidence, with editorial membership separate from requirements."""
    if card is None:
        return [("", "Carregando notas…")]
    if card.get("error"):
        return [("", "Base local indisponível")]
    evidence = card.get("combo_evidence", {})
    sections = []
    groups = group_section(card)
    if groups:
        sections.append(groups)
    items = linked_item_section(card, item_name)
    if items:
        sections.append(items)
    for note in evidence.get("editorial", []):
        lines = [note["text"]]
        if note.get("member_names"):
            lines.append("Já escolhidas e citadas: "+" + ".join(note["member_names"]))
        if note.get("other_names"):
            lines.append("Outras cartas citadas: "+" + ".join(note["other_names"]))
        sections.append(("Nota editorial · ARAM Mayhem (EN)", "\n\n".join(lines)))
    sections.extend(combo_sections(evidence.get("observed", [])))
    return sections or [("", "Sem observações salvas para esta carta neste campeão.")]


def group_note(group, source):
    """Why a build group is active when the player did not pick it."""
    if source in (True, "manual") or not group:
        return ""
    return f"{group} escolhido pelos itens" if source == "items" else f"{group}: build mais comum"


class CompactCards:
    def __init__(self, root, host, demo=False, log=lambda *a, **k: None, on_close=None):
        import tkinter as tk
        self.tk, self.root, self.host, self.demo, self.log = tk, root, host, demo, log
        self.number_font = theme.number_font(root)
        self.headers, self.combos, self.native = [], [], []
        # One entry per possible card (MAX_SLOTS); a three-card offer leaves the last one empty.
        self.content = [None]*MAX_SLOTS
        self.names = ["—"]*MAX_SLOTS
        self.cards = [None]*MAX_SLOTS
        self.strip_data = [False]*MAX_SLOTS
        self.strip_items = [False]*MAX_SLOTS
        self.layout = None
        self.marked = None  # slot with the highest Keitinha Score, set once per frame by prepare()
        self.details_open = False
        self.notes_open = False
        self.icons = None
        self.combo_layout = [None]*MAX_SLOTS
        self.detail_content = None
        self.notes_content = None
        number, label_size = self.number_font, SIZE["label"]
        for slot in range(MAX_SLOTS):
            window, frame, handle = self.window(HEADER_WIDTH, HEADER_HEIGHT, padding=8)
            frame.configure(pady=3)
            frame.columnconfigure(1, weight=1)
            box = tk.Frame(frame, bg=BG, width=84)
            box.grid(row=0, column=0, sticky="nsw")
            score = tk.Label(box, text="··", bg=BG, fg=MUTED, font=(number, SIZE["score"], "bold"),
                             padx=4, pady=0, anchor="w")
            score.pack(anchor="w")
            caption = tk.Label(box, text=LOADING_TEXT, bg=BG, fg=MUTED, font=(FONT, label_size), padx=4, pady=0)
            caption.pack(anchor="w")
            right = tk.Frame(frame, bg=BG)
            right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
            grades = tk.Frame(right, bg=BG)
            grades.pack(fill="x")
            letters = []
            for column, (sigla, _) in enumerate(SOURCES):
                grades.columnconfigure(column, weight=1, uniform="sources")
                tk.Label(grades, text=sigla, bg=BG, fg=MUTED, font=(FONT, label_size), pady=0).grid(row=0, column=column)
                letter = tk.Label(grades, text="·", bg=BG, fg=MUTED, font=(number, SIZE["tier"], "bold"), pady=0)
                letter.grid(row=1, column=column)
                letters.append(letter)
            bottom = tk.Frame(right, bg=BG)
            bottom.pack(fill="x", pady=(2, 0))
            pick = tk.Label(bottom, text="Pick —", bg=BG, fg=TEXT, font=(FONT, label_size), padx=0, pady=0)
            pick.pack(side="left")
            group = tk.Label(bottom, text="", bg=BG, fg=MUTED, font=(number, label_size+1, "bold"), padx=0, pady=0)
            group.pack(side="right")
            message = tk.Label(right, text=ERROR_TEXT, bg=BG, fg=NEGATIVE, font=(FONT, label_size),
                               wraplength=190, justify="left", anchor="w")
            self.headers.append((window, {"letters": letters, "pick": pick, "score": score, "caption": caption,
                                          "group": group, "grades": grades, "bottom": bottom,
                                          "message": message, "state": None}, handle))

            window, frame, handle = self.window(HEADER_WIDTH, COMBO_LINE_HEIGHT)
            frame.configure(pady=4)
            line = tk.Frame(frame, bg=BG)
            line.pack(fill="x")
            chip = tk.Label(line, text="", font=(FONT, label_size, "bold"), padx=4, pady=1)
            value = tk.Label(line, text="", bg=BG, fg=TEXT, font=(FONT, 10), anchor="w", padx=6, pady=0)
            # Card-linked items: icon, share of the card's games that built it (larger), then WR.
            items = tk.Frame(frame, bg=BG)
            cells = []
            for _ in range(LINKED_SHOWN):
                cell = tk.Frame(items, bg=BG)
                icon = tk.Label(cell, bg=BG, bd=0, highlightthickness=1, highlightbackground=EDGE)
                icon.pack(side="left")
                stack = tk.Frame(cell, bg=BG)
                stack.pack(side="left", padx=(4, 0))
                share = tk.Label(stack, text="", bg=BG, fg=TEXT, font=(number, 10, "bold"), anchor="w", padx=0, pady=0)
                share.pack(anchor="w")
                rate = tk.Label(stack, text="", bg=BG, fg=MUTED, font=(FONT, label_size), anchor="w", padx=0, pady=0)
                rate.pack(anchor="w")
                cells.append({"frame": cell, "icon": icon, "share": share, "rate": rate})
            self.combos.append((window, {"line": line, "chip": chip, "value": value, "items": items,
                                         "cells": cells}, handle))
            if demo:
                window, frame, handle = self.window(310, 500)
                frame.configure(bg="#0c2028")
                tk.Label(frame, text="SIMULAÇÃO", bg="#0c2028", fg=WARNING,
                         font=(FONT, label_size)).pack(pady=(30, 25))
                tk.Label(frame, text="✦", bg="#0c2028", fg=WARNING, font=(FONT, 48)).pack(pady=28)
                name = tk.Label(frame, bg="#0c2028", fg="#e6ddbe", font=("Georgia", 16, "bold"),
                                wraplength=275, justify="center")
                name.pack(pady=(28, 18))
                self.native.append((window, name, handle))

        self.control_width = 420 if demo else 300
        self.control, frame, self.control_handle = self.window(self.control_width, 32, interactive=True, padding=0)
        self.button = self.toggle_button(frame, "Fontes", self.toggle)
        self.button.pack(side="left", fill="both", expand=True)
        self.notes_button = self.toggle_button(frame, "Notas", self.toggle_notes)
        self.notes_button.pack(side="left", fill="both", expand=True, padx=(1, 0))
        if demo and on_close:
            tk.Button(frame, text="Fechar prévia ×", command=on_close, bg=theme.CONTROL, fg=TEXT,
                      activebackground=theme.BUTTON_ACTIVE_BG, activeforeground=TEXT, relief="flat", bd=0,
                      font=(FONT, label_size), cursor="hand2", takefocus=False).pack(side="right", fill="y", padx=(1, 0))
        self.paint_toggles()
        # Build group selector: only shown when the champion has more than one common group.
        self.group_bar, frame, self.group_handle = self.window(self.control_width, 28, interactive=True, padding=0)
        self.group_row = tk.Frame(frame, bg=BG)
        self.group_row.pack(fill="x")
        self.group_note = tk.Label(frame, text="", bg=BG, fg=MUTED, font=(FONT, label_size), anchor="w", padx=6, pady=1)
        self.group_buttons = {}
        self.group_content = None
        self.on_group = None
        for group in ("AD", "AP", "Tanque"):
            button = self.toggle_button(self.group_row, group, lambda g=group: self.on_group and self.on_group(g),
                                        height=1)
            self.group_buttons[group] = button

        self.details, frame, self.details_handle = self.window(1046, 260, interactive=True)
        frame.configure(pady=2)
        top = tk.Frame(frame, bg=BG)
        top.pack(fill="x", pady=(0, 2))
        tk.Label(top, text="Comparar fontes", bg=BG, fg=TEXT, pady=0,
                 font=(FONT, 10, "bold")).pack(side="left")
        tk.Button(top, text="Fechar ×", command=self.toggle, bg=BG, fg=MUTED, relief="flat", bd=0,
                  activebackground=BG, activeforeground=TEXT,
                  font=(FONT, label_size), cursor="hand2", takefocus=False, pady=0).pack(side="right")
        tk.Label(top, text=COMPARISON_NOTES, bg=BG, fg=MUTED, pady=0,
                 font=(FONT, label_size)).pack(side="right", padx=(0, 24))
        table = tk.Frame(frame, bg=BG)
        table.pack(fill="both", expand=True)
        table.columnconfigure(0, minsize=100)
        table.columnconfigure(1, minsize=130)
        self.detail_table = table
        self.detail_names, self.detail_cells = [], []
        for i in range(MAX_SLOTS):
            table.columnconfigure(i+2, weight=1, uniform="cards")
            name = tk.Label(table, text="—", bg=BG, fg=TEXT, font=(FONT, label_size, "bold"),
                            wraplength=245, justify="right", anchor="e", pady=0)
            name.grid(row=0, column=i+2, sticky="ew", pady=(0, 2), padx=(0, 24))
            self.detail_names.append(name)
        for row, (group, label) in enumerate(zip(COMPARISON_GROUPS, COMPARISON_LABELS), 1):
            gap = (2, 0) if group and row > 1 else (0, 0)
            tk.Label(table, text=group, bg=BG, fg=MUTED, font=(FONT, label_size, "bold"), anchor="w",
                     pady=0).grid(row=row, column=0, sticky="ew", pady=gap)
            tk.Label(table, text=label, bg=BG, fg=MUTED, font=(FONT, label_size), anchor="w",
                     pady=0).grid(row=row, column=1, sticky="ew", pady=gap)
            cells = []
            for column in range(2, 2+MAX_SLOTS):
                cell = tk.Label(table, text="—", bg=BG, fg=TEXT, font=(number, label_size+1), anchor="e", pady=0)
                cell.grid(row=row, column=column, sticky="ew", pady=gap, padx=(0, 24))
                cells.append(cell)
            self.detail_cells.append(cells)

        # Covers native card bodies only while expanded; rerolls and scores stay exposed.
        self.notes, frame, self.notes_handle = self.window(1046, 488, interactive=True)
        top = tk.Frame(frame, bg=BG)
        top.pack(fill="x", pady=(0, 8))
        tk.Label(top, text="Notas", bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(side="left")
        tk.Button(top, text="Fechar ×", command=self.toggle_notes, bg=BG, fg=MUTED, relief="flat", bd=0,
                  activebackground=BG, activeforeground=TEXT,
                  font=(FONT, label_size), cursor="hand2", takefocus=False).pack(side="right")
        columns = tk.Frame(frame, bg=BG)
        columns.pack(fill="both", expand=True)
        self.notes_table = columns
        self.notes_names, self.notes_texts, self.notes_columns = [], [], []
        for slot in range(MAX_SLOTS):
            columns.columnconfigure(slot, weight=1, uniform="notes")
            column = tk.Frame(columns, bg=BG)
            column.grid(row=0, column=slot, sticky="nsew", padx=(0 if slot == 0 else 12, 0))
            name = tk.Label(column, text="—", bg=BG, fg=TEXT, font=(FONT, 10, "bold"),
                            wraplength=310, justify="left", anchor="w")
            name.pack(fill="x", pady=(0, 8))
            body = tk.Frame(column, bg=BG)
            body.pack(fill="both", expand=True)
            scrollbar = tk.Scrollbar(body, orient="vertical", width=10, bd=0, highlightthickness=0)
            scrollbar.pack(side="right", fill="y")
            text = tk.Text(body, wrap="word", width=1, height=1, bg=BG, fg=TEXT, relief="flat",
                           bd=0, highlightthickness=0, font=(FONT, 10), padx=3, pady=3,
                           cursor="arrow", takefocus=False, yscrollcommand=scrollbar.set,
                           selectbackground=theme.SELECTED, spacing1=2, spacing3=4)
            text.pack(side="left", fill="both", expand=True)
            scrollbar.configure(command=text.yview)
            text.tag_configure("heading", foreground=WARNING, font=(FONT, label_size, "bold"), spacing1=12)
            text.tag_configure("row", tabs=TABLE_TABS, font=(number, 10))
            text.tag_configure("tablehead", tabs=TABLE_TABS, foreground=MUTED, font=(FONT, label_size))
            text.configure(state="disabled")
            self.notes_names.append(name)
            self.notes_texts.append(text)
            self.notes_columns.append(column)
        columns.rowconfigure(0, weight=1)
        self.set_layout(THREE)

    def set_layout(self, layout):
        """Show as many card columns in Comparar fontes and Notas as the native panel has cards."""
        layout = known(layout)
        if layout == self.layout:
            return
        count = slot_count(layout)
        for slot in range(MAX_SLOTS):
            shown = slot < count
            self.detail_table.columnconfigure(slot+2, weight=1 if shown else 0, uniform="cards" if shown else "")
            self.notes_table.columnconfigure(slot, weight=1 if shown else 0, uniform="notes" if shown else "")
            widgets = [self.detail_names[slot], self.notes_columns[slot]]+[row[slot] for row in self.detail_cells]
            for widget in widgets:
                widget.grid() if shown else widget.grid_remove()
            if not shown:
                self.hide_slot(slot)
        self.layout = layout
        self.detail_content = self.notes_content = None

    def shown_slots(self):
        return slot_count(self.layout)

    def toggle_button(self, parent, text, command, height=None):
        button = self.tk.Button(parent, text=text, command=command, bg=theme.TOGGLE_OFF_BG, fg=TEXT,
                                activebackground=theme.BUTTON_ACTIVE_BG, activeforeground=TEXT, relief="flat",
                                bd=0, font=(FONT, SIZE["label"]), cursor="hand2", takefocus=False)
        if height:
            button.configure(height=height)
        return button

    def paint(self, button, on):
        button.configure(bg=theme.TOGGLE_ON_BG if on else theme.TOGGLE_OFF_BG, fg=TEXT if on else MUTED,
                         font=(FONT, SIZE["label"], "bold" if on else "normal"))

    def paint_toggles(self):
        # Fixed labels: the fill shows which panel is open, so the buttons never change width.
        self.paint(self.button, self.details_open)
        self.paint(self.notes_button, self.notes_open)

    def window(self, width, height, interactive=False, padding=9):
        tk = self.tk
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.attributes("-alpha", theme.OVERLAY_ALPHA)
        window.configure(bg=EDGE)
        window.geometry(f"{width}x{height}+0+0")
        frame = tk.Frame(window, bg=BG, padx=padding, pady=6 if padding else 0)
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        window.update_idletasks()
        handle = self.host.make_overlay(window.winfo_id(), show=False, interactive=interactive)
        return window, frame, handle

    def show(self, window, x, y, width, height, interactive=False):
        geometry = f"{width}x{height}{x:+d}{y:+d}"
        if getattr(window, "_compact_geometry", None) != geometry:
            window.geometry(geometry)
            window._compact_geometry = geometry
        if window.state() == "withdrawn":
            window.deiconify()
            self.host.make_overlay(window.winfo_id(), interactive=interactive)

    def item_icons(self):
        if self.icons is None:
            try:
                from tools.app_paths import app_root
                from tools.launcher.portraits import Portraits
                self.icons = Portraits(app_root(), self.root)
            except Exception as error:
                self.icons = False
                self.log("item_icons_unavailable", error_type=type(error).__name__, detail=str(error))
        return self.icons or None

    def item_name(self, ident):
        icons = self.item_icons()
        return icons.item_name(ident) if icons else None

    def layout_combo(self, slot, summary, cells):
        _, widgets, _ = self.combos[slot]
        layout = (bool(summary), len(cells))
        if self.combo_layout[slot] == layout:
            return
        widgets["chip"].pack_forget()
        widgets["value"].pack_forget()
        widgets["items"].pack_forget()
        if summary:
            widgets["chip"].pack(side="left")
            widgets["value"].pack(side="left", fill="x", expand=True)
        if cells:
            widgets["items"].pack(fill="x", pady=(2, 0), side="bottom")
        for index, cell in enumerate(widgets["cells"]):
            if index < len(cells):
                cell["frame"].pack(side="left", padx=(0, 12))
            else:
                cell["frame"].pack_forget()
        self.combo_layout[slot] = layout

    def prepare(self, cards, layout=THREE):
        """Before drawing the slots of a frame: which strips have content, from all the cards.

        cards holds one entry per slot, None for a hidden slot, so every slot of the same frame
        gets the same strip height instead of reading the other slots from the previous frame.
        """
        self.set_layout(layout)
        for slot, card in enumerate(cards):
            self.strip_data[slot] = bool(combo_summary(card) or linked_item_cells(card))
            self.strip_items[slot] = bool(linked_item_cells(card))
        values = [(card.get("keitinha_score") or {}).get("value") if header_state(card) == "ready" else None
                  for card in cards]
        self.marked = highest_score_slot(values)

    def combo_height(self):
        """One height for every visible strip; items add a row when any card has them."""
        return COMBO_ITEMS_HEIGHT if any(self.strip_items) else COMBO_LINE_HEIGHT

    def measure(self, font, text):
        return int(self.root.tk.call("font", "measure", font, text))

    def clipped(self, label, text, lines=1, width=270):
        font = label.cget("font")
        return fit_combo_text([text], lambda value: self.measure(font, value), width, lines)

    def hide_slot(self, slot):
        self.cards[slot], self.names[slot] = None, "—"
        self.strip_data[slot] = self.strip_items[slot] = False
        if self.marked == slot:
            self.marked = None
        for collection in (self.headers, self.combos, self.native):
            if slot < len(collection) and collection[slot][0].state() != "withdrawn":
                collection[slot][0].withdraw()

    def paint_header(self, widgets, card, indicator, marked=False):
        state = header_state(card)
        if widgets["state"] != state:
            if state == "error":
                widgets["grades"].pack_forget()
                widgets["bottom"].pack_forget()
                widgets["message"].pack(fill="x")
            else:
                widgets["message"].pack_forget()
                widgets["grades"].pack(fill="x")
                widgets["bottom"].pack(fill="x", pady=(2, 0))
            widgets["state"] = state
        ready = state == "ready"
        score_color = NEGATIVE if state == "error" else TEXT if ready and header_score(card) is not None else MUTED
        widgets["score"].configure(text=header_score_text(card), bg=theme.MARK_BG if marked else BG,
                                   fg=theme.MARK_FG if marked else score_color)
        widgets["caption"].configure(text=score_caption(card), fg=MUTED)
        for label, tier in zip(widgets["letters"], header_tiers(card)):
            if known_tier(tier):
                label.configure(text=tier, fg=tier_color(tier), font=(self.number_font, SIZE["tier"], "bold"))
            else:
                # Loading dots and undefined tiers stay muted so they never read as a grade.
                label.configure(text=tier, fg=MUTED, font=(self.number_font, SIZE["tier"], "bold"))
        widgets["pick"].configure(text=pick_text(card) if ready else LOADING_TEXT if state == "loading" else "",
                                  fg=TEXT if ready else MUTED)
        widgets["group"].configure(text=indicator[0] or "", fg=indicator[1])

    def paint_strip(self, slot, summary, cells):
        _, widgets, _ = self.combos[slot]
        if summary:
            chip, value, tone = summary
            background, foreground = theme.PILL[tone]
            widgets["chip"].configure(text=chip, bg=background, fg=foreground)
            budget = HEADER_WIDTH-20-self.measure(widgets["chip"].cget("font"), chip)-8-12
            widgets["value"].configure(text=self.clipped(widgets["value"], value, 1, budget))
        icons = self.item_icons() if cells else None
        for cell, (ident, share, wr, mine) in zip(widgets["cells"], cells):
            if icons:
                photo = icons.item_photo(ident, ITEM_ICON)
                cell["icon"].configure(image=photo)
                cell["icon"].image = photo
            # A bought item keeps a mark besides the colour: outline plus a check before the share.
            cell["icon"].configure(highlightbackground=POSITIVE if mine else EDGE, highlightthickness=2 if mine else 1)
            cell["share"].configure(text=("✓ " if mine else "")+share, fg=POSITIVE if mine else TEXT)
            cell["rate"].configure(text=wr)
        self.layout_combo(slot, summary, cells)

    def render_slot(self, slot, name, card, game, owned=(), group=None):
        ox, oy = (game["x"], game["y"]) if game else (0, 0)
        x = ox+centers(self.layout)[slot]-HEADER_WIDTH//2
        self.cards[slot], self.names[slot] = card, name
        window, widgets, _ = self.headers[slot]
        summary = combo_summary(card)
        cells = tuple(linked_item_cells(card, owned))
        self.strip_data[slot], self.strip_items[slot] = bool(summary or cells), bool(cells)
        indicator = group_indicator(card, group)
        marked = self.marked == slot
        content = (header_state(card), header_score_text(card), score_caption(card), header_tiers(card),
                   pick_text(card), indicator, marked, summary, name, cells)
        if self.content[slot] != content:
            self.paint_header(widgets, card, indicator, marked)
            self.paint_strip(slot, summary, cells)
            if self.demo:
                self.native[slot][1].configure(text=name)
            self.content[slot] = content
        self.show(window, x, oy+108, HEADER_WIDTH, HEADER_HEIGHT)
        if any(self.strip_data) and not self.details_open and not self.notes_open:
            self.show(self.combos[slot][0], x, oy+COMBO_Y, HEADER_WIDTH, self.combo_height())
        elif self.combos[slot][0].state() != "withdrawn":
            self.combos[slot][0].withdraw()
        if self.demo:
            self.show(self.native[slot][0], x, oy+192, 310, 500)

    def toggle(self):
        self.details_open = not self.details_open
        self.notes_open = False
        self.paint_toggles()
        self.log("comparison_toggled", expanded=self.details_open, demo=self.demo)

    def toggle_notes(self):
        self.notes_open = not self.notes_open
        self.details_open = False
        self.paint_toggles()
        self.log("observations_toggled", expanded=self.notes_open, demo=self.demo)

    def write_notes(self, text, column):
        text.configure(state="normal")
        text.delete("1.0", "end")
        for heading, body in column:
            if heading:
                text.insert("end", heading+"\n", "heading")
            for line in body.split("\n"):
                tag = "tablehead" if line in TABLE_HEADS else "row" if "\t" in line else ()
                text.insert("end", line+"\n", tag)
            text.insert("end", "\n")
        text.configure(state="disabled")
        text.yview_moveto(0)

    def render_notes(self, game):
        if not self.notes_open:
            self.notes.withdraw()
            return
        count = self.shown_slots()
        sections = [observation_sections(card, self.item_name) if name != "—" else [("", "—")]
                    for name, card in zip(self.names[:count], self.cards[:count])]
        content = (tuple(self.names[:count]), tuple(tuple(column) for column in sections))
        if content != self.notes_content:
            previous = self.notes_content
            for slot, (name, text, column) in enumerate(zip(self.notes_names, self.notes_texts, sections)):
                if previous and (previous[0][slot], previous[1][slot]) == (content[0][slot], content[1][slot]):
                    continue
                name.configure(text=self.names[slot])
                self.write_notes(text, column)
            self.notes_content = content
        ox, oy = (game["x"], game["y"]) if game else (0, 0)
        left, width = PANEL_SPAN[self.layout]
        self.show(self.notes, ox+left, oy+204, width, 488, interactive=True)

    def render_groups(self, visible, options, active, manual, root_x, y):
        """manual: True when the player chose; 'items' or 'common' (or False) when automatic."""
        groups = tuple(o["group"] for o in options or ())
        if not visible or len(groups) < 2:
            self.group_bar.withdraw()
            return
        note = group_note(active, manual)
        content = (groups, active, note)
        if content != self.group_content:
            for button in self.group_buttons.values():
                button.pack_forget()
            for index, group in enumerate(groups):
                button = self.group_buttons[group]
                button.configure(text=group)
                self.paint(button, group == active)
                button.pack(side="left", fill="both", expand=True, padx=(1 if index else 0, 0))
            self.group_note.configure(text=note)
            if note:
                self.group_note.pack(fill="x")
            else:
                self.group_note.pack_forget()
            self.group_content = content
        self.show(self.group_bar, root_x, y, self.control_width, 46 if note else 28, interactive=True)

    def render_controls(self, visible, game, root_x, root_y, root_height):
        if not visible or not any(name != "—" for name in self.names):
            self.details_open = False
            self.notes_open = False
            self.paint_toggles()
            self.control.withdraw()
            self.details.withdraw()
            self.notes.withdraw()
            self.group_bar.withdraw()
            return
        self.show(self.control, root_x, root_y+root_height+5, self.control_width, 32, interactive=True)
        self.render_notes(game)
        if not self.details_open:
            self.details.withdraw()
            return
        count = self.shown_slots()
        rows = comparison_rows(self.cards[:count])
        best = comparison_best(self.cards[:count])
        content = (tuple(self.names[:count]), tuple(tuple(values) for _, values in rows), tuple(best))
        if content != self.detail_content:
            for label, name in zip(self.detail_names, self.names):
                label.configure(text=self.clipped(label, name, 1, 240))
            for row, (cells, (_, values)) in enumerate(zip(self.detail_cells, rows)):
                for slot, (cell, value) in enumerate(zip(cells, values)):
                    leader = best[row] == slot
                    color = WARNING if value == INCOMPLETE else tier_color(value) if 1 <= row <= 4 else \
                        TEXT if leader or best[row] is None else MUTED
                    cell.configure(text=value, fg=color, font=(self.number_font, SIZE["label"]+1, "bold" if leader else "normal"))
            self.detail_content = content
        ox, oy = (game["x"], game["y"]) if game else (0, 0)
        left, width = PANEL_SPAN[self.layout]
        self.show(self.details, ox+left, oy+816, width, 260, interactive=True)

    def metadata(self):
        return {"tag_hwnds": [int(w[2]) for w in self.headers],
                "combo_hwnds": [int(w[2]) for w in self.combos],
                "native_hwnds": [int(w[2]) for w in self.native],
                "control_hwnd": int(self.control_handle), "details_hwnd": int(self.details_handle),
                "notes_hwnd": int(self.notes_handle), "group_hwnd": int(self.group_handle)}
