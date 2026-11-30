"""Coarse build groups (AD / AP / Tanque) and each card's observed WR inside them.

Grouping follows how similarly cards behave across ARAMKit archetypes in patch 26.23:
crit, lethality, bruiser, AD and on-hit pick largely the same cards (r 0.66-0.89),
AP differs strongly from them (r 0.25 vs crit) and tank resembles neither. Utility
(supports) has little data and joins AP. Everything is observational: a card's WR
inside a group is not a causal uplift.
"""
import json

VERSION = 'build-groups-1'
GROUPS = {'ad':'AD', 'crit':'AD', 'on_hit':'AD', 'lethality':'AD', 'bruiser':'AD',
          'ap':'AP', 'hybrid':'AP', 'utility':'AP', 'tank':'Tanque'}
ORDER = ('AD', 'AP', 'Tanque')
MIN_GROUP_SHARE = .10      # A group is offered when at least 10% of the champion's games use it.
MIN_CARD_SAMPLE = 1000     # Card-in-group WR below this sample is shown as missing.
MIN_ITEM_SAMPLE = 2000     # Items used to infer the player's group from purchases.


def value(metrics, key):
    entry = (metrics or {}).get(key)
    return entry.get('value') if isinstance(entry, dict) else None


def accumulate(target, key, sample, win_rate):
    if not sample or win_rate is None or not 0 <= win_rate <= 1:
        return
    total = target.setdefault(key, [0, 0.0])
    total[0] += sample
    total[1] += sample*win_rate


def compute(db):
    """Champion options, group baselines, per-card group WR and item→group shares, from research data."""
    archetypes = {}
    for row in db.execute('SELECT champion_id,augment_id,archetype,context_json FROM build_profiles '
                          'WHERE (augment_id IS NULL AND selection="unfiltered") OR selection="single_augment"'):
        group = GROUPS.get(row[2])
        if group is None:
            continue
        # archetype_metrics repeats on every profile of the archetype: keep one per archetype.
        archetypes[(row[0], row[1], row[2])] = json.loads(row[3]).get('archetype_metrics', {})
    shares, baselines, cards = {}, {}, {}
    for (champion, card, archetype), metrics in sorted(archetypes.items(), key=lambda item: str(item[0])):
        group = GROUPS[archetype]
        sample, win_rate = value(metrics, 'sample_count'), value(metrics, 'win_rate')
        if card is None:
            pick = value(metrics, 'pick_rate')
            if pick is not None:
                shares.setdefault(champion, {}).setdefault(group, 0.0)
                shares[champion][group] += pick
            accumulate(baselines.setdefault(champion, {}), group, sample, win_rate)
        else:
            accumulate(cards.setdefault(champion, {}).setdefault(card, {}), group, sample, win_rate)
    items = {}
    for row in db.execute('SELECT champion_id,archetype,metrics_json,item_set_json FROM build_profiles '
                          'WHERE augment_id IS NULL AND selection="unfiltered"'):
        group = GROUPS.get(row[1])
        sample = value(json.loads(row[2]), 'sample_count')
        if group is None or not sample:
            continue
        for item in set(json.loads(row[3])):
            counts = items.setdefault(row[0], {}).setdefault(item, {})
            counts[group] = counts.get(group, 0)+sample
    result = {}
    for champion in sorted(shares):
        options = [{'group':g, 'share':round(shares[champion][g], 4)} for g in ORDER
                   if shares[champion].get(g, 0) >= MIN_GROUP_SHARE]
        options.sort(key=lambda o: (-o['share'], ORDER.index(o['group'])))
        if not options:
            continue
        offered = {o['group'] for o in options}
        base = {g:{'win_rate':round(w/s, 4), 'sample_count':s}
                for g, (s, w) in baselines.get(champion, {}).items() if g in offered}
        effects = {}
        for card, groups in cards.get(champion, {}).items():
            entry = {}
            for g, (s, w) in groups.items():
                if g in base and s >= MIN_CARD_SAMPLE:
                    entry[g] = {'win_rate':round(w/s, 4), 'sample_count':s,
                                'delta':round(w/s-base[g]['win_rate'], 4)}
            if entry:
                effects[card] = entry
        weights = {}
        for item, counts in items.get(champion, {}).items():
            relevant = {g:c for g, c in counts.items() if g in offered}
            total = sum(relevant.values())
            if total >= MIN_ITEM_SAMPLE:
                weights[item] = {g:round(c/total, 3) for g, c in sorted(relevant.items())}
        result[champion] = {'options':options, 'baselines':base, 'cards':effects, 'items':weights}
    return {'version':VERSION, 'groups':GROUPS, 'min_group_share':MIN_GROUP_SHARE,
            'min_card_sample':MIN_CARD_SAMPLE, 'source':'aramkit_archetype_metrics',
            'scope':'observational; card WR inside a build group, not a causal uplift', 'champions':result}


def infer(champion_data, owned_items):
    """The group whose items the player already bought; None without evidence."""
    if not champion_data or not owned_items:
        return None
    totals = {}
    for ident in owned_items:
        for group, weight in champion_data['items'].get(f'item:game:{ident}', {}).items():
            totals[group] = totals.get(group, 0)+weight
    if not totals:
        return None
    best = max(totals.values())
    leaders = [g for g in ORDER if totals.get(g) == best]
    return leaders[0] if len(leaders) == 1 else None
