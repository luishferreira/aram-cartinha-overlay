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
    """Per offered card, one line per source in a fixed order: (source label, badge, detail).

    '—' says why there is no value: 'não listada' when the source covers the champion but does
    not list the card, 'sem dados do campeão' when the source does not cover the champion.
    Never a zero and never a verdict.
    """
    covered = set(runtime.sources_for(champion_id)) if champion_id is not None else set()
    cards = runtime.augments(champion_id, augment_ids) if covered else {}
    out = {}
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
