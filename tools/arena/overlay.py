"""Arena windows: the champion's best cards on TAB, and per-card evidence over a card offer.

Same app and same visual language as the Mayhem overlay (tools/ui/theme.py tokens). The host
owns the Tk root and the window host (click-through, capture exclusion) and calls `update`
every tick; this module reads only the Arena runtime pack through `runtime_reader`. Clicking
the source name cycles the source (an ordinary click on our own window; no input is captured
or injected). Without a pack, the panel says there is no Arena data.

Card offers use the same screen and positions as Mayhem's three-card offer; the host's
collector reads the titles against `offer_names` (only Arena cards and, with a schema 2 pack, the
Arena items offered on the same cards) and passes the ids and slot centers here. Each card or
item gets one line per source, never a combined value.

It is also the shell's single entry to the Arena data channel (`runtime_root`,
`start_data_updates`, see tools/arena/channel.py), so the seam stays mode + overlay.
"""
from pathlib import Path

from tools.ui import theme
from . import panel
from .runtime_reader import ArenaRuntime

WIDTH = 330
PER_RARITY = 4
TAG_WIDTH = 350     # card centers are 355 px apart: the widest that never touches a neighbor
TAG_Y = 108          # same height as the Mayhem card headers


def checkout_root():
    """<app>/data/runtime-arena: the pack shipped with the installer (optional, see
    channel.bundle) or, in a source checkout, the one built and activated there."""
    from tools.app_paths import app_root
    return app_root() / 'data' / 'runtime-arena'


def runtime_root():
    """The newer valid one of the shipped pack and the downloaded pack (see tools/arena/channel.py)."""
    from .channel import active_root
    try:
        return active_root(checkout_root())
    except Exception:   # no user folder (e.g. LOCALAPPDATA missing): the shipped pack only
        return checkout_root()


def start_data_updates(stop, log):
    """Arena's own daily packs, in the background; separate from the Mayhem data channel."""
    from .channel import ArenaDataUpdates
    updates = ArenaDataUpdates(stop, checkout_root(), log=log)
    updates.start()
    return updates


def start_item_sets(stop, log):
    """Arena item sets in the client, in the background (see tools/arena/item_sets.py); separate
    from the Mayhem importer."""
    from .item_sets import start
    return start(stop, runtime_root, log)


def offer_names(normalize, root=None):
    """OCR name index of the Arena cards and items, {normalized name: {id: name}}, PT-BR and English
    names from the Arena pack; None without a pack. `normalize` is the reader's own normalization.
    Items are keyed 'item:<game id>'. An item name that ends a card name (e.g. "Aprimorar Espada da
    Alvorada Florescente") is left out, so a card title split over two lines still reads as the card.

    Built from the Arena set only, so a Mayhem variant with the same name is never read on an
    Arena offer. Two Arena ids with the same name stay together and the reader reports ambiguity.
    """
    runtime = ArenaRuntime.open(root or runtime_root(), verify_database=False)
    if runtime is None:
        return None
    try:
        cards = runtime.augment_names()
        # Item offers (prismatic and legendary picks) use the same cards; their ids are
        # 'item:<game id>' so an item never meets a card with the same number.
        items = [(panel.item_offer_id(gid), en, pt) for gid, en, pt in runtime.item_names()]
    finally:
        runtime.close()
    out = {}
    for gid, name_en, name_pt in cards:
        for name in (name_pt, name_en):
            if name and normalize(name):
                out.setdefault(normalize(name), {})[gid] = name
    card_names = set(out)
    for gid, name_en, name_pt in items:
        for name in (name_pt, name_en):
            key = normalize(name) if name else ''
            if key and not any(c != key and c.endswith(key) for c in card_names):
                out.setdefault(key, {})[gid] = name
    return out


class ArenaPanel:
    def __init__(self, root, host, log=lambda *a, **k: None, runtime=None):
        import tkinter as tk
        self.tk, self.root, self.host, self.log = tk, root, host, log
        self.runtime = runtime if runtime is not None else ArenaRuntime.open(runtime_root(), verify_database=False)
        self.source_index = 0
        self.tab = 'cards'      # 'cards' or 'items'; a click on the tab name switches
        self.drawn = None
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.attributes('-alpha', theme.OVERLAY_ALPHA)
        self.window.configure(bg=theme.OVERLAY_EDGE)
        self.frame = tk.Frame(self.window, bg=theme.BG, padx=theme.SPACE['md'], pady=theme.SPACE['sm'])
        self.frame.pack(fill='both', expand=True, padx=1, pady=1)
        self.window.update_idletasks()
        self.host.make_overlay(self.window.winfo_id(), show=False, interactive=True)
        self.tags, self.tag_drawn, self.offer_cache = [], [], (None, None)
        log('arena_panel_ready', runtime=bool(self.runtime),
            generation=(self.runtime.manifest.get('generation') if self.runtime else None))

    @property
    def source(self):
        return panel.SOURCES[self.source_index]

    def cycle_source(self, event=None):
        self.source_index = (self.source_index + 1) % len(panel.SOURCES)
        self.drawn = None
        self.log('arena_source', source=self.source)

    def show_tab(self, tab):
        if tab != self.tab:
            self.tab = tab
            self.drawn = None
            self.log('arena_tab', tab=tab)

    def tabs(self):
        row = self.tk.Frame(self.frame, bg=theme.BG)
        row.pack(fill='x', pady=(theme.SPACE['xs'], 0))
        for key, text in (('cards', 'Cartas'), ('items', 'Itens')):
            active = key == self.tab
            widget = self.tk.Label(row, text=text, fg=theme.TEXT if active else theme.MUTED, bg=theme.BG,
                                   font=(theme.TEXT_FONT, 10, 'bold' if active else 'normal'),
                                   padx=0, cursor='hand2')
            widget.pack(side='left', padx=(0, theme.SPACE['md']))
            widget.bind('<Button-1>', lambda event, key=key: self.show_tab(key))

    def rows(self, groups):
        for title, rows in groups:
            self.label(self.frame, title, theme.MUTED, 9, 'bold', pady=(theme.SPACE['sm'], 0))
            if not rows:
                self.label(self.frame, '—', theme.MUTED, 9)
            for row in rows:
                line = self.tk.Frame(self.frame, bg=theme.BG)
                line.pack(fill='x')
                color = theme.TIER.get(str(row['badge'])[:1], theme.TEXT)
                self.tk.Label(line, text=row['badge'], fg=color, bg=theme.BG, width=6, anchor='nw',
                              font=(theme.NUMBER_FONT, 10, 'bold')).pack(side='left', anchor='n')
                self.tk.Label(line, text=row['name'], fg=theme.TEXT, bg=theme.BG, anchor='w', justify='left',
                              wraplength=WIDTH - 2 * theme.SPACE['md'] - 52,
                              font=(theme.TEXT_FONT, 10)).pack(side='left')
                self.label(self.frame, row['detail'], theme.MUTED, 9, padx=(52, 0))

    def label(self, parent, text, color=theme.TEXT, size=10, weight='normal', font=theme.TEXT_FONT, **pack):
        widget = self.tk.Label(parent, text=text, fg=color, bg=theme.BG, font=(font, size, weight),
                               anchor='w', justify='left', wraplength=WIDTH - 2 * theme.SPACE['md'])
        widget.pack(fill='x', **pack)
        return widget

    def draw(self, champion_id, champion_name):
        for child in self.frame.winfo_children():
            child.destroy()
        header = self.tk.Frame(self.frame, bg=theme.BG)
        header.pack(fill='x')
        self.tk.Label(header, text=champion_name or 'Arena', fg=theme.TEXT, bg=theme.BG,
                      font=(theme.TEXT_FONT, 14, 'bold'), anchor='w').pack(side='left')
        if self.runtime is None:
            self.label(self.frame, 'Sem dados de Arena neste computador.', theme.MUTED, pady=(theme.SPACE['xs'], 0))
            return
        if champion_id is None:
            self.label(self.frame, 'Campeão não identificado.', theme.MUTED, pady=(theme.SPACE['xs'], 0))
            return
        button = self.tk.Label(header, text=f'{panel.SOURCE_LABELS[self.source]} ▸', fg=theme.FOCUS, bg=theme.CONTROL,
                               font=(theme.TEXT_FONT, 9, 'bold'), padx=theme.SPACE['sm'], cursor='hand2')
        button.pack(side='right')
        button.bind('<Button-1>', self.cycle_source)
        self.tabs()
        if self.tab == 'items':
            view = panel.best_items(self.runtime, champion_id, self.source, panel.ITEM_ROWS)
            if not view['has_items']:
                self.label(self.frame, panel.NO_ITEMS, theme.MUTED, pady=(theme.SPACE['sm'], 0))
            elif not view['covered']:
                self.label(self.frame, 'Esta fonte não tem itens deste campeão.', theme.MUTED, pady=(theme.SPACE['sm'], 0))
            else:
                self.rows(view['groups'])
            return
        view = panel.best_cards(self.runtime, champion_id, self.source, PER_RARITY)
        if view['note']:
            self.label(self.frame, view['note'], theme.MUTED, 9)
        if not view['covered']:
            self.label(self.frame, 'Esta fonte não tem dados deste campeão.', theme.MUTED, pady=(theme.SPACE['sm'], 0))
        else:
            self.rows(view['groups'])
        self.label(self.frame, panel.VARIANT_NOTE, theme.MUTED, 9, pady=(theme.SPACE['sm'], 0))

    def update(self, champion_id, champion_name, game, visible):
        """Show or hide; redraws only when the champion or source changes."""
        if not visible or not game:
            self.hide()
            return
        signature = (champion_id, self.source, self.tab, self.runtime is not None)
        if signature != self.drawn:
            self.drawn = signature   # set first: a failing draw is not retried every tick
            self.draw(champion_id, champion_name)
            self.window.update_idletasks()
            self.height = self.frame.winfo_reqheight() + 2
        height = getattr(self, 'height', 0) or 40
        geometry = f'{WIDTH}x{height}{game["x"] + 20:+d}{game["y"] + 120:+d}'
        if getattr(self.window, '_geometry', None) != geometry:
            self.window.geometry(geometry)
            self.window._geometry = geometry
        if self.window.state() == 'withdrawn':
            self.window.deiconify()
            self.host.make_overlay(self.window.winfo_id(), interactive=True)

    def hide(self):
        if self.window.state() != 'withdrawn':
            self.window.withdraw()

    def tag_window(self, slot):
        while len(self.tags) <= slot:
            window = self.tk.Toplevel(self.root)
            window.withdraw()
            window.overrideredirect(True)
            window.attributes('-topmost', True)
            window.attributes('-alpha', theme.OVERLAY_ALPHA)
            window.configure(bg=theme.OVERLAY_EDGE)
            frame = self.tk.Frame(window, bg=theme.BG, padx=theme.SPACE['sm'], pady=theme.SPACE['xs'])
            frame.pack(fill='both', expand=True, padx=1, pady=1)
            window.update_idletasks()
            self.host.make_overlay(window.winfo_id(), show=False)
            self.tags.append((window, frame))
            self.tag_drawn.append(None)
        return self.tags[slot]

    def draw_tag(self, frame, rows):
        for child in frame.winfo_children():
            child.destroy()
        for label, badge, detail in rows:
            line = self.tk.Frame(frame, bg=theme.BG)
            line.pack(fill='x')
            self.tk.Label(line, text=label, fg=theme.MUTED, bg=theme.BG, width=11, anchor='w',
                          font=(theme.TEXT_FONT, 9)).pack(side='left')
            color = theme.TIER.get(str(badge)[:1], theme.TEXT) if badge != '—' else theme.MUTED
            self.tk.Label(line, text=badge, fg=color, bg=theme.BG, width=5, anchor='w',
                          font=(theme.NUMBER_FONT, 10, 'bold')).pack(side='left')
            self.tk.Label(line, text=detail, fg=theme.MUTED, bg=theme.BG, anchor='w',
                          font=(theme.TEXT_FONT, 9)).pack(side='left')

    def update_offer(self, champion_id, cards, centers, game):
        """cards: [{'slot', 'id'}] of the offer on screen (or empty); centers: x of each slot at 1920."""
        if not cards or not game or self.runtime is None:
            self.hide_offer()
            return
        ids = tuple(c['id'] for c in cards)
        if self.offer_cache[0] != (champion_id, ids):   # SQL only when the offer changes
            self.offer_cache = ((champion_id, ids), panel.offer_rows(self.runtime, champion_id, list(ids)))
        rows = self.offer_cache[1]
        shown = set()
        for card in cards:
            slot = card['slot']
            if slot >= len(centers):
                continue
            window, frame = self.tag_window(slot)
            signature = (champion_id, card['id'])
            if self.tag_drawn[slot] != signature:
                self.draw_tag(frame, rows[card['id']])
                window.update_idletasks()
                self.tag_drawn[slot] = signature
                window._height = frame.winfo_reqheight() + 2
            x = game['x'] + centers[slot] - TAG_WIDTH // 2
            geometry = f'{TAG_WIDTH}x{window._height}{x:+d}{game["y"] + TAG_Y:+d}'
            if getattr(window, '_geometry', None) != geometry:
                window.geometry(geometry)
                window._geometry = geometry
            if window.state() == 'withdrawn':
                window.deiconify()
                self.host.make_overlay(window.winfo_id())
            shown.add(slot)
        for slot, (window, _) in enumerate(self.tags):
            if slot not in shown and window.state() != 'withdrawn':
                window.withdraw()

    def hide_offer(self):
        for window, _ in self.tags:
            if window.state() != 'withdrawn':
                window.withdraw()

    def close(self):
        if self.runtime:
            self.runtime.close()
        for window, _ in self.tags:
            window.destroy()
        self.window.destroy()
