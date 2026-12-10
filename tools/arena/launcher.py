"""Arena tab of the launcher: every champion with each source's own metrics, one source at a time.

The launcher window (tools/launcher/window.py) imports only this module (architecture decision
"Arena no mesmo app", launcher extension of 10/12/2026). Everything Arena stays here: the pack is
read through `runtime_reader`, only when the tab is opened, and a failure leaves just this tab
empty. The window passes `photo(champion_id, size)` for portraits; nothing else crosses the seam.

Sources are never mixed, averaged or scored together. Each keeps its own scale (see panel.py):
- ArenaSweats publishes no champion tier: its ranking is Top 3 % (higher is better), as published.
- Blitz tier 1..5 and OP.GG tier 1..5 read with 1 as best; for OP.GG this matches its own rank
  (tier 1 holds ranks 1-38 in the 09/12/2026 run). Blitz ties break by average placement.
- OP.GG `win` and `total_place` keep their published names and are not turned into rates (their
  meaning in Arena is to be confirmed). Its 1st place share is first_place / play, both counts of
  the same source and scope.
A metric a source does not publish shows '—'.
"""
import unicodedata

from tools.ui import theme
from . import panel
from .overlay import runtime_root
from .runtime_reader import ArenaRuntime

# OP.GG first in this tab (user request, 10/12/2026); the TAB panel keeps its own order.
SOURCES = ('opgg', 'arenasweats', 'blitz')
LABELS = panel.SOURCE_LABELS
ORDERS = ('Ranking da fonte', 'Colocação média', 'Nome')
# Sortable columns: clicking a header sorts by it, clicking again reverses. First click goes
# best-first: lower is better for tier and placement, higher for the rates and games.
SORTS = {'name': False, 'tier': False, 'place': False, 'top': True, 'first': True, 'pick': True, 'games': True}
ORDER_SORT = {'Ranking da fonte': None, 'Colocação média': 'place', 'Nome': 'name'}
# (key, header, width) of the champion table; header None means the source fills it in.
COLUMNS = (('tier', 'Tier', 52), ('place', 'Média', 62), ('top', None, 70), ('first', '1º lugar', 70),
           ('pick', 'Escolha', 66), ('games', 'Jogos', 80))
TOP_HEADER = {'arenasweats': 'Top 3', 'blitz': 'Top 4', 'opgg': 'Top'}   # OP.GG publishes no top share
# Blitz pick_rate is a per-player share (mean ~0,6%), the others look like presence per match
# (mean ~10%): same word, different scales, so Blitz keeps its published name.
PICK_HEADER = {'arenasweats': 'Escolha', 'blitz': 'pick_rate', 'opgg': 'Escolha'}
NOTES = {'arenasweats': 'Master+ · sem tier de campeão; ranking por Top 3.',
         'blitz': 'Tier 1 é o melhor.',
         'opgg': 'Tier 1 é o melhor. Colocação e win sem significado confirmado; não derivados.'}


def normalized(text):
    text = unicodedata.normalize('NFKD', str(text or ''))
    return ''.join(c for c in text if not unicodedata.combining(c)).casefold()


def ratio(part, whole):
    return part / whole if part is not None and whole else None


def place_text(value):
    return '—' if value is None else f'{value:.2f}'.replace('.', ',')


def numbers(source, metrics):
    """The source's metrics in the table's shape; None where the source does not publish it."""
    get = lambda name: panel.value(metrics, name)
    if source == 'arenasweats':
        return {'tier': None, 'place': get('avg_place'), 'top': get('top_3_percent'),
                'first': get('win_percent_1st'), 'pick': get('pick_percent'), 'games': get('games')}
    if source == 'blitz':
        return {'tier': get('tier'), 'place': get('avg_placement'), 'top': get('top_4_percent'),
                'first': get('top_1_percent'), 'pick': get('pick_rate'), 'games': get('num_games')}
    return {'tier': get('tier'), 'place': None, 'top': None, 'first': ratio(get('first_place'), get('play')),
            'pick': get('pick_rate'), 'games': get('play'), 'rank': get('rank')}


def ranking_key(source, values):
    """Smaller is better; a champion without the ranking metric goes last."""
    if source == 'arenasweats':
        top = values['top']
        return (top is None, -(top or 0), values['place'] if values['place'] is not None else 99)
    if source == 'blitz':
        tier, place = values['tier'], values['place']
        return (tier is None, tier or 0, place if place is not None else 99)
    tier, rank = values['tier'], values.get('rank')
    return (tier is None, tier or 0, rank if rank is not None else 999)


def champion_metrics(runtime):
    """{champion game id: (name_pt, name_en, {source: {metric: entry}})}, one pass over the pack."""
    out = {}
    for gid, name_en, name_pt, source, metric, value in runtime.connection.execute(
            'SELECT c.game_id, c.name_en, c.name_pt, s.source, m.metric, v.value FROM champion_values v '
            'JOIN champions c USING (champion_key) JOIN metrics m USING (metric_key) '
            'JOIN sources s ON s.source_key = m.source_key WHERE c.game_id IS NOT NULL'):
        entry = out.setdefault(int(gid), (name_pt or name_en or str(gid), name_en or '', {}))
        entry[2].setdefault(source, {})[metric] = {'value': value}
    return out


def champion_rows(champions, source, order=ORDERS[0], query='', descending=None):
    """Rows of the table for one source: every champion, in the chosen order.

    `order` is one of ORDERS or a column of SORTS; `descending` flips the column's best-first
    direction when given. A champion without the value (or without the source) always goes last,
    whatever the direction. Ties fall back to the source's ranking, then the name.
    """
    if source not in SOURCES:
        raise ValueError(f'Unknown Arena source: {source}')
    column = ORDER_SORT.get(order, order)
    if column is not None and column not in SORTS:
        raise ValueError(f'Unknown order: {order}')
    wanted = normalized(query).strip()
    rows = []
    for gid, (name, name_en, sources) in champions.items():
        if wanted and wanted not in normalized(name) and wanted not in normalized(name_en):
            continue
        values = numbers(source, sources.get(source) or {})
        covered = source in sources
        rows.append({'champion_id': gid, 'name': name, 'covered': covered, **values,
                     'rank_key': (not covered, ranking_key(source, values)), 'sort_name': normalized(name)})
    rows.sort(key=lambda r: (r['rank_key'], r['sort_name']))           # ranking, the base order
    if column == 'name':
        rows.sort(key=lambda r: r['sort_name'], reverse=bool(descending))
    elif column is not None:
        flip = SORTS[column] if descending is None else descending
        present = [r for r in rows if r[column] is not None]
        present.sort(key=lambda r: r[column], reverse=flip)            # stable: ties keep the ranking
        rows = present + [r for r in rows if r[column] is None]
    for row in rows:
        row.pop('rank_key'), row.pop('sort_name')
    return rows


def cells(source, row):
    """Display text of one row, in COLUMNS order."""
    tier = f'T{int(row["tier"])}' if row['tier'] is not None else '—'
    return (tier, place_text(row['place']), panel.percent(row['top']), panel.percent(row['first']),
            panel.percent(row['pick']), panel.count(row['games']))


def detail_lines(sources):
    """[(source label, [(metric label, text)])] for the detail column, every source, as published."""
    out = []
    for source in SOURCES:
        metrics = sources.get(source)
        if not metrics:
            out.append((LABELS[source], [('', 'Sem dados deste campeão.')]))
            continue
        v = numbers(source, metrics)
        lines = []
        if v['tier'] is not None:
            lines.append(('Tier', f'T{int(v["tier"])}' + (f' · #{int(v["rank"])}' if v.get('rank') else '')))
        if v['place'] is not None:
            lines.append(('Média', place_text(v['place'])))
        if v['top'] is not None:
            lines.append((TOP_HEADER[source], panel.percent(v['top'])))
        if source == 'blitz':
            lines.append(('Top 2', panel.percent(panel.value(metrics, 'top_2_percent'))))
        lines.append(('1º lugar', panel.percent(v['first'])))
        lines.append((PICK_HEADER[source], panel.percent(v['pick'])))
        ban = panel.value(metrics, 'ban_percent' if source == 'arenasweats' else 'ban_rate')
        lines.append(('Banimento', panel.percent(ban)))
        lines.append(('Jogos', panel.count(v['games'])))
        if source == 'opgg':
            lines.append(('win', panel.count(panel.value(metrics, 'win'))))
        out.append((LABELS[source], lines))
    return out


class ArenaTab:
    """The tab's widgets. `frame` is packed by the window; `show()` loads the pack the first time."""

    def __init__(self, parent, photo=None, log=lambda *a, **k: None):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk, self.photo, self.log = tk, ttk, photo, log
        self.champions, self.generation, self.loaded = {}, None, False
        self.selected = None
        self.frame = tk.Frame(parent, bg=theme.BG)
        self.source = tk.StringVar(value=LABELS[SOURCES[0]])
        self.sort, self.descending = None, None     # None: the source's ranking
        self.search = tk.StringVar()
        self.build()

    def text(self, parent, text, size=10, color=theme.TEXT, weight='normal', **kwargs):
        return self.tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color, anchor='w', justify='left',
                             font=(theme.TEXT_FONT, size, weight), **kwargs)

    def build(self):
        tk, ttk = self.tk, self.ttk
        left = tk.Frame(self.frame, bg=theme.SURFACE, padx=16, pady=14)
        left.pack(side='left', fill='both', expand=True, padx=(0, 14))
        right = tk.Frame(self.frame, bg=theme.SURFACE, padx=18, pady=16, width=340)
        right.pack(side='right', fill='both')
        right.pack_propagate(False)
        self.text(left, 'Campeões de Arena', 12).pack(fill='x')
        controls = tk.Frame(left, bg=theme.SURFACE)
        controls.pack(fill='x', pady=(12, 4))
        self.text(controls, 'Fonte', 9, theme.MUTED).pack(side='left', padx=(0, 6))
        for variable, values, width in ((self.source, [LABELS[s] for s in SOURCES], 13),):
            combo = ttk.Combobox(controls, textvariable=variable, values=values, state='readonly', width=width,
                                 style='Cartinha.TCombobox')
            combo.pack(side='left', padx=(0, 10))
            combo.bind('<<ComboboxSelected>>', lambda e: self.source_changed())
        box = tk.Frame(controls, bg=theme.CONTROL, highlightthickness=2, highlightbackground=theme.CONTROL,
                       highlightcolor=theme.FOCUS)
        box.pack(side='left', fill='x', expand=True)
        entry = tk.Entry(box, textvariable=self.search, bg=theme.CONTROL, fg=theme.TEXT, insertbackground=theme.TEXT,
                         relief='flat', font=(theme.TEXT_FONT, 10), width=14)
        entry.pack(fill='x', padx=8, pady=4)
        self.search.trace_add('write', lambda *a: self.refresh())
        self.note = self.text(left, '', 9, theme.MUTED)
        self.note.pack(fill='x', pady=(0, 8))
        table_frame = tk.Frame(left, bg=theme.SURFACE)
        table_frame.pack(fill='both', expand=True)
        self.table = ttk.Treeview(table_frame, columns=('name',) + tuple(k for k, _, _ in COLUMNS),
                                  show='tree headings', style='Cartinha.Treeview', selectmode='browse', height=7)
        self.table.heading('#0', text='')
        self.table.column('#0', width=44, minwidth=44, stretch=False)
        self.table.heading('name', text='Campeão', command=lambda: self.sort_by('name'))
        self.table.column('name', width=150, stretch=True, anchor='w')
        for key, header, width in COLUMNS:
            self.table.heading(key, text=header or '', command=lambda key=key: self.sort_by(key))
            self.table.column(key, width=width, stretch=False, anchor='w')
        scrollbar = ttk.Scrollbar(table_frame, orient='vertical', command=self.table.yview,
                                  style='Cartinha.Vertical.TScrollbar')
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.table.pack(fill='both', expand=True)
        self.table.bind('<<TreeviewSelect>>', self.choose)
        self.empty = self.text(left, '', 10, theme.MUTED)
        self.detail = tk.Frame(right, bg=theme.SURFACE)
        self.detail.pack(fill='both', expand=True)

    @property
    def source_key(self):
        return next(s for s in SOURCES if LABELS[s] == self.source.get())

    def show(self):
        """Called when the tab opens: (re)read the pack if a newer one became active."""
        try:
            root = runtime_root()
            runtime = ArenaRuntime.open(root, verify_database=False)
            if runtime is None:
                self.champions, self.generation = {}, None
            else:
                try:
                    generation = runtime.manifest.get('generation')
                    if generation != self.generation or not self.loaded:
                        self.champions, self.generation = champion_metrics(runtime), generation
                finally:
                    runtime.close()
            self.loaded = True
        except Exception as error:
            self.champions, self.generation, self.loaded = {}, None, False
            self.log('arena_tab_failed', error=f'{type(error).__name__}: {error}'[:300])
        self.refresh()

    def refresh(self):
        try:
            self.draw()
        except Exception as error:
            self.log('arena_tab_failed', error=f'{type(error).__name__}: {error}'[:300])

    def draw(self):
        source = self.source_key
        headers = {'name': 'Campeão', **{k: h for k, h, _ in COLUMNS}, 'top': TOP_HEADER[source],
                   'pick': PICK_HEADER[source]}
        for key, header in headers.items():
            if key == self.sort:
                best_first = SORTS[key] if self.descending is None else self.descending
                header += ' ▼' if best_first else ' ▲'
            self.table.heading(key, text=header)
        self.note.configure(text=NOTES[source])
        rows = champion_rows(self.champions, source, self.sort or ORDERS[0], self.search.get(), self.descending)
        self.table.delete(*self.table.get_children())
        for row in rows:
            image = self.portrait(row['champion_id'])
            self.table.insert('', 'end', iid=str(row['champion_id']), image=image,
                              values=(row['name'], *cells(source, row)))
        if not self.champions:
            self.empty.configure(text='Sem dados de Arena neste computador.')
        elif not rows:
            self.empty.configure(text='Nenhum resultado')
        if rows and self.champions:
            self.empty.pack_forget()
        else:
            self.empty.pack(fill='x', pady=12)
        ids = [r['champion_id'] for r in rows]
        if self.selected not in ids:
            self.selected = ids[0] if ids else None
        if self.selected is not None:
            self.table.selection_set(str(self.selected))
            self.table.see(str(self.selected))
        self.draw_detail()

    def portrait(self, champion_id):
        try:
            return self.photo(champion_id, 32) if self.photo else ''
        except Exception:      # a broken portrait archive costs the picture, never the row
            return ''

    def source_changed(self):
        """Another source has other columns: start again from its own ranking."""
        self.sort, self.descending = None, None
        self.refresh()

    def sort_by(self, column):
        """Header click: sort by the column best-first; the same header again reverses it."""
        if self.sort == column:
            current = SORTS[column] if self.descending is None else self.descending
            self.descending = not current
        else:
            self.sort, self.descending = column, None
        self.refresh()

    def choose(self, event=None):
        selection = self.table.selection()
        if selection and int(selection[0]) != self.selected:
            self.selected = int(selection[0])
            self.draw_detail()

    def draw_detail(self):
        for child in self.detail.winfo_children():
            child.destroy()
        champion = self.champions.get(self.selected)
        if champion is None:
            return
        self.text(self.detail, champion[0], 20).pack(fill='x', pady=(0, 10))
        for label, lines in detail_lines(champion[2]):
            self.text(self.detail, label, 10, theme.TEXT, 'bold').pack(fill='x', pady=(theme.SPACE['md'], 2))
            grid = self.tk.Frame(self.detail, bg=theme.SURFACE)
            grid.pack(fill='x')
            for index, (name, value) in enumerate(lines):     # two metrics per row
                row, column = divmod(index, 2)
                self.text(grid, name, 9, theme.MUTED, width=9).grid(row=row, column=2 * column, sticky='w')
                self.tk.Label(grid, text=value, bg=theme.SURFACE, fg=theme.TEXT, anchor='w', width=10,
                              font=(theme.NUMBER_FONT, 10)).grid(row=row, column=2 * column + 1, sticky='w')
        self.text(self.detail, 'Cada fonte com a própria escala; sem média entre elas.', 9, theme.MUTED,
                  wraplength=300).pack(fill='x', pady=(theme.SPACE['lg'], 0))
