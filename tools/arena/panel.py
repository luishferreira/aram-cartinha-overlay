"""Arena panel view: the best cards of a champion, one source at a time.

Each source is ranked by its own published scale and shown with its own metrics; sources are
never mixed, averaged or scored together. Directions (observed in the 09/12/2026 run):
ArenaSweats tier_rank 6 = S+ (best) .. 1 = D. Blitz tier 1..5 with 1 read as best: from tier 2 to 5
average placement worsens (3.27 -> 3.88) and top 4 falls (74.0% -> 56.6%), but tier 1 (3.35, 72.7%)
places slightly worse than tier 2 and holds the most picked cards, so its criterion may include
popularity (to be confirmed); average placement (lower is better) breaks ties. OP.GG publishes no
card tier, only its top 15 per rarity with a win rate as published (its meaning in Arena is to be
confirmed).
A card a source does not list stays out of that source's list (undefined, not "bad").
Standard library only.
"""
RARITIES = (('prismatic', 'Prismáticas'), ('gold', 'Ouro'), ('silver', 'Prata'))
OPGG_RARITY = {8: 'prismatic', 4: 'gold', 1: 'silver'}
SOURCES = ('arenasweats', 'blitz', 'opgg')
SOURCE_LABELS = {'arenasweats': 'ArenaSweats', 'blitz': 'Blitz', 'opgg': 'OP.GG'}
SOURCE_NOTES = {'arenasweats': 'Master+', 'blitz': '',
                'opgg': 'Só as 15 mais jogadas por raridade.'}
VARIANT_NOTE = 'As fontes não separam as variantes de Arena.'


def rarity(card):
    return OPGG_RARITY.get(card.get('opgg_rarity')) or card.get('arenasweats_kind')


def value(metrics, name):
    entry = metrics.get(name)
    return entry.get('value') if entry else None


def percent(number):
    return '—' if number is None else f'{number * 100:.1f}%'.replace('.', ',')


def count(number):
    return '—' if number is None else f'{int(number):,}'.replace(',', '.')


def sort_key(source, metrics):
    """Smaller is better; a card without the ranking metric goes last."""
    if source == 'arenasweats':
        rank, pick = value(metrics, 'tier_rank'), value(metrics, 'pick')
        return (rank is None, -(rank or 0), -(pick or 0))
    if source == 'blitz':
        tier, place = value(metrics, 'tier'), value(metrics, 'avg_placement')
        return (tier is None, tier or 0, place if place is not None else 99)
    rate, play = value(metrics, 'win_rate'), value(metrics, 'play')
    return (rate is None, -(rate or 0), -(play or 0))


def describe(source, metrics):
    """(badge, detail) as the source publishes it."""
    if source == 'arenasweats':
        return (value(metrics, 'tier') or '—',
                f'pick {percent(value(metrics, "pick"))} · {count(value(metrics, "games"))} jogos')
    if source == 'blitz':
        tier, place = value(metrics, 'tier'), value(metrics, 'avg_placement')
        return (f'T{tier}' if tier is not None else '—',
                f'média {place:.2f}'.replace('.', ',') + f' · top 4 {percent(value(metrics, "top_4_percent"))}'
                f' · {count(value(metrics, "num_games"))} jogos' if place is not None else '—')
    return (percent(value(metrics, 'win_rate')),
            f'win rate · pick {percent(value(metrics, "pick_rate"))} · {count(value(metrics, "play"))} jogos')


def offer_rows(runtime, champion_id, augment_ids):
    """Per offered card or item, one line per source in a fixed order: (source label, badge, detail).
    Item offers ('item:<id>', see `item_offer_rows`) use the item lists of each source.

    '—' says why there is no value: 'não listada' when the source covers the champion but does
    not list the card, 'sem dados do campeão' when the source does not cover the champion.
    Never a zero and never a verdict.
    """
    items = [i for i in augment_ids if offered_item(i) is not None]
    augment_ids = [i for i in augment_ids if offered_item(i) is None]
    covered = set(runtime.sources_for(champion_id)) if champion_id is not None else set()
    cards = runtime.augments(champion_id, augment_ids) if covered and augment_ids else {}
    out = item_offer_rows(runtime, champion_id, items) if items else {}
    for gid in augment_ids:
        sources = (cards.get(gid) or {}).get('sources') or {}
        out[gid] = [(SOURCE_LABELS[s], *describe(s, sources[s])) if s in sources
                    else (SOURCE_LABELS[s], '—', 'não listada' if s in covered else 'sem dados do campeão')
                    for s in SOURCES]
    return out


def best_cards(runtime, champion_id, source, per_rarity=5, language='pt'):
    """{'source', 'label', 'note', 'covered', 'groups': [(rarity label, [rows])]} for one source."""
    if source not in SOURCES:
        raise ValueError(f'Unknown Arena source: {source}')
    covered = source in runtime.sources_for(champion_id)
    rows = {key: [] for key, _ in RARITIES}
    if covered:
        for gid, card in runtime.champion_cards(champion_id, source).items():
            metrics = card['sources'].get(source)
            group = rarity(card)
            if not metrics or group not in rows:
                continue
            badge, detail = describe(source, metrics)
            name = card.get('name_pt' if language == 'pt' else 'name_en') or card.get('name_en') or str(gid)
            rows[group].append({'augment_id': gid, 'name': name, 'badge': badge, 'detail': detail,
                                'key': sort_key(source, metrics)})
    groups = []
    for key, label in RARITIES:
        ordered = sorted(rows[key], key=lambda r: (r['key'], r['name']))[:per_rarity]
        groups.append((label, [{k: v for k, v in r.items() if k != 'key'} for r in ordered]))
    return {'source': source, 'label': SOURCE_LABELS[source], 'note': SOURCE_NOTES[source],
            'covered': covered, 'groups': groups}


# Items tab (docs/arena/design.md, "Painel (TAB)"): per source, in its own lists, groups and metrics.
ITEM_ROWS = 4
NO_ITEMS = 'Este pacote de dados ainda não tem builds.'
WHEN = {'early': 'cedo', 'late': 'tarde'}   # ArenaSweats "Early · Round 2 pick" / "Late · usually third or later"


def item_name(item, language='pt'):
    return item.get('name_pt' if language == 'pt' else 'name_en') or item.get('name_en') or str(item['game_id'])


def entry_names(entry, language='pt'):
    return ' + '.join(item_name(i, language) for i in entry['items'])


def ordered(entries, name):
    return sorted((e for e in entries if e['list'] == name),
                  key=lambda e: (e['position'] is None, e['position'] or 0))


def first_place(metrics):
    """OP.GG 1st place = first_place/play, the one derivation also used on the launcher."""
    first, play = value(metrics, 'first_place'), value(metrics, 'play')
    return first / play if first is not None and play else None


def opgg_row(entry, language):
    m = entry['metrics']
    return {'name': entry_names(entry, language), 'badge': percent(first_place(m)),
            'detail': f'1º lugar · pick {percent(value(m, "pick_rate"))} · {count(value(m, "play"))} jogos'}


def arenasweats_row(entry, language, with_when=True):
    m = entry['metrics']
    when = value(m, 'when') if with_when else None
    return {'name': entry_names(entry, language), 'badge': value(m, 'tier') or '—',
            'detail': (f'média {value(m, "avg_place"):.2f}'.replace('.', ',') if value(m, 'avg_place') is not None else 'média —')
            + f' · top 3 {percent(value(m, "top_3_percent"))} · {count(value(m, "games"))} jogos'
            + (f' · {WHEN.get(when, when)}' if when else '')}


def blitz_row(entry, language):
    m = entry['metrics']
    tier, place = value(m, 'tier'), value(m, 'avg_placement')
    return {'name': entry_names(entry, language), 'badge': f'T{tier}' if tier is not None else '—',
            'detail': (f'média {place:.2f}'.replace('.', ',') if place is not None else 'média —')
            + f' · top 4 {percent(value(m, "top_4_percent"))} · {count(value(m, "num_games"))} jogos'}


def opgg_items(entries, language, rows):
    cores = sorted(ordered(entries, 'core_items'), key=lambda e: -(value(e['metrics'], 'play') or 0))[:min(3, rows)]
    return [('Núcleos mais jogados', [opgg_row(e, language) for e in cores]),
            ('Botas', [opgg_row(e, language) for e in ordered(entries, 'boots')[:rows]]),
            ('Prismáticos', [opgg_row(e, language) for e in ordered(entries, 'prism_items')[:rows]])]


def arenasweats_items(entries, language, rows):
    core = ordered(entries, 'recommended:core')
    build = [{'name': ' + '.join(item_name(i, language) for e in core for i in e['items']),
              'badge': 'rec.', 'detail': 'build recomendada pelo ArenaSweats'}] if core else []
    return [('Build recomendada', build),
            ('Prismáticos', [arenasweats_row(e, language) for e in ordered(entries, 'item-list:prismatic')[:rows]]),
            ('Botas', [arenasweats_row(e, language) for e in ordered(entries, 'item-list:boots')[:rows]])]


def blitz_items(entries, language, rows):
    def key(e):
        tier, place = value(e['metrics'], 'tier'), value(e['metrics'], 'avg_placement')
        return (tier is None, tier or 0, place if place is not None else 99)
    groups = {'prismatic': [], 'boots': [], 'legendary': [], 'none': []}
    for entry in sorted(entries, key=key):
        kinds = {i['group'] for i in entry['items']}
        group = kinds.pop() if len(kinds) == 1 and kinds <= {'prismatic', 'boots', 'legendary'} else 'none'
        groups[group].append(blitz_row(entry, language))
    # "Sem grupo": neither OP.GG nor ArenaSweats attests the item, or they disagree; shown apart
    result = [('Prismáticos', groups['prismatic'][:rows]), ('Botas', groups['boots'][:rows]),
              ('Lendários', groups['legendary'][:rows])]
    return result + ([('Sem grupo', groups['none'][:2])] if groups['none'] else [])


ITEM_VIEWS = {'opgg': opgg_items, 'arenasweats': arenasweats_items, 'blitz': blitz_items}


def best_items(runtime, champion_id, source, rows=ITEM_ROWS, language='pt'):
    """{'source', 'label', 'has_items', 'covered', 'groups': [(title, [rows])]} for one source.

    Rows are {'name', 'badge', 'detail'} with the source's own metrics; an item a source does not
    list is absent, never zero. Generic anvil items (e.g. "Item Lendário de Mago") stay as published.
    """
    if source not in SOURCES:
        raise ValueError(f'Unknown Arena source: {source}')
    has_items = bool(getattr(runtime, 'has_items', False))
    entries = runtime.champion_items(champion_id, source) if has_items else []
    groups = ITEM_VIEWS[source](entries, language, rows) if entries else []
    return {'source': source, 'label': SOURCE_LABELS[source], 'has_items': has_items,
            'covered': any(rows for _, rows in groups), 'groups': groups}


# Item offers (prismatic and legendary picks on the card screen): one line per source, like cards.
ITEM_PREFIX = 'item:'
OPGG_SINGLE = ('prism_items', 'boots', 'last_items')   # OP.GG lists with one item per entry


def item_offer_id(game_id):
    return f'{ITEM_PREFIX}{int(game_id)}'


def offered_item(card_id):
    """Game id of an item offer id ('item:<id>'), None for a card (augment) id."""
    if isinstance(card_id, str) and card_id.startswith(ITEM_PREFIX):
        return int(card_id[len(ITEM_PREFIX):])
    return None


OPGG_LIST_LABELS = {'prism_items': 'prismát.', 'boots': 'botas', 'last_items': 'último'}


def item_tag(source, entry):
    """(badge, detail) of one single-item entry: the Items tab text (without ArenaSweats' band). OP.GG says which
    list the numbers come from, since each list has its own denominator."""
    if source == 'opgg':
        m = entry['metrics']
        return (percent(first_place(m)), f'1º · {OPGG_LIST_LABELS.get(entry["list"], entry["list"])}'
                f' · pick {percent(value(m, "pick_rate"))} · {count(value(m, "play"))} jogos')
    # The offer tag has no room for ArenaSweats' early/late band; the Items tab shows it.
    row = arenasweats_row(entry, 'pt', with_when=False) if source == 'arenasweats' else blitz_row(entry, 'pt')
    return row['badge'], row['detail']


def item_entry(source, entries, game_id):
    """The source's single-item entry for this item: OP.GG prismatics, boots, then last items;
    ArenaSweats its item lists; Blitz its list. None when the source does not list it."""
    def single(e):
        return len(e['items']) == 1 and e['items'][0]['game_id'] == game_id
    if source == 'opgg':
        for name in OPGG_SINGLE:
            found = [e for e in ordered(entries, name) if single(e)]
            if found:
                return found[0]
        return None
    lists = [e for e in entries if single(e) and (source != 'arenasweats' or e['list'].startswith('item-list:'))]
    return lists[0] if lists else None


def item_offer_rows(runtime, champion_id, item_ids):
    """{offer id: [(source label, badge, detail)]} for offered items; same '—' reasons as cards."""
    has_items = bool(getattr(runtime, 'has_items', False))
    entries = {s: runtime.champion_items(champion_id, s) for s in SOURCES} if has_items and champion_id is not None else {}
    out = {}
    for card_id in item_ids:
        gid, rows = offered_item(card_id), []
        for source in SOURCES:
            listed_entries = entries.get(source) or []
            entry = item_entry(source, listed_entries, gid) if listed_entries else None
            if entry:
                rows.append((SOURCE_LABELS[source], *item_tag(source, entry)))
            else:
                rows.append((SOURCE_LABELS[source], '—', 'não listado' if listed_entries
                             else 'sem dados do campeão' if has_items else 'pacote sem builds'))
        out[card_id] = rows
    return out
