"""Arena adapters: raw intake responses -> source-faithful records.

Every number keeps its source, its metric name as published (ArenaSweats labels are kept
in the scope), its unit and its scope (patch/version, region, rank, collection date). Scope
fields a source does not state are recorded as unknown, never assumed. Nothing is averaged
across sources and no metric of one scope is combined with another: two responses that
would land in the same scope key are rejected.

Identity:
  - champions: `champion:game:<id>`; ArenaSweats slugs map to ids only through an exact
    normalized name match against the OP.GG catalog, restricted to champions with Arena
    data and to names that are unique there; otherwise `champion:arenasweats:<slug>`;
  - augments: `arena-augment:game:<id>` (the game's own id; Arena ids are not a numeric
    range, so the Arena set is "ids seen in Arena responses"). ArenaSweats names are checked
    against the OP.GG catalog name for the same id; a disagreement keeps the source id.

Raw bytes are checked against the SHA-256 in each receipt before they are read.
"""
import gzip
import html
import json
import re
from pathlib import Path

from tools.data.mayhem_data.common import digest, normalized_name, read

OPGG_SCOPE = {'region': 'global', 'tier': 'all',
              'augment_list': 'top 15 per rarity as published; absence means not listed, not unused'}
BLITZ_SCOPE = {'region': 'unknown (not stated by the source)', 'rank': 'unknown (not stated by the source)'}
RATIO, COUNT, PLACE, LABEL, TIER, RANK = 'ratio_0_1', 'count', 'placement', 'label', 'source_tier', 'rank_position'
UNKNOWN = 'unknown'


def champion_id(game_id):
    return f'champion:game:{int(game_id)}'


def augment_id(game_id):
    return f'arena-augment:game:{int(game_id)}'


def norm(name):
    return normalized_name(name or '')


class Intake:
    """Read-only view of one acquisition round; raw bytes are verified against their receipt."""

    def __init__(self, path):
        self.path = Path(path)
        self.manifest = read(self.path / 'manifest.json')

    def meta(self, name):
        return read(self.path / 'raw' / f'{name}.meta.json')

    def raw(self, name):
        payload = gzip.decompress((self.path / 'raw' / f'{name}.gz').read_bytes())
        if digest(payload) != self.meta(name).get('sha256'):
            raise ValueError(f'Raw bytes of {name} do not match the SHA-256 in its receipt')
        return payload

    def json(self, name):
        return json.loads(self.raw(name))

    def names(self, source, prefix):
        folder = self.path / 'raw' / source
        return sorted(f'{source}/{p.name[:-3]}' for p in folder.glob(f'{prefix}*.gz'))


class Collector:
    """Scopes and stats of one source; a second response for the same scope key is an error."""

    def __init__(self, source):
        self.source, self.scopes, self.stats, self.seen = source, {}, [], {}

    def scope(self, key, name, meta, patch, extra=None):
        if key in self.scopes:
            raise ValueError(f'{self.source}: two responses for scope {key} '
                             f'({self.scopes[key]["raw"]} and {name})')
        self.scopes[key] = {'source': self.source, 'raw': name, 'url': meta['url'], 'sha256': meta['sha256'],
                            'collected_at': meta['collected_at'], 'patch': patch, **(extra or {})}

    def add(self, champion, metric, value, unit, key, augment=None):
        self.stats.append({'source': self.source, 'champion_id': champion, 'augment_id': augment,
                           'metric': metric, 'value': value, 'unit': unit, 'scope_key': key})


# --- OP.GG ---------------------------------------------------------------------------

OPGG_CHAMPION_FILE = re.compile(r'^opgg/champion-(\d+)-(\d+\.\d+)\.json$')


def opgg_catalogs(intake):
    if not intake.names('opgg', 'meta-champions-'):
        raise ValueError('The round has no OP.GG catalog; the Arena pipeline needs it for identity')
    champions, augments = {}, {}
    for locale, field in (('en_US', 'name_en'), ('pt_BR', 'name_pt')):
        for row in intake.json(f'opgg/meta-champions-{locale}.json')['data']:
            entry = champions.setdefault(int(row['id']), {'game_id': int(row['id']), 'key': row['key']})
            entry[field] = row['name']
        for row in intake.json(f'opgg/meta-augments-{locale}.json')['data']:
            entry = augments.setdefault(int(row['id']), {'game_id': int(row['id']), 'rarity': row.get('rarity')})
            entry[field] = row['name']
    return champions, augments


def opgg_version(intake):
    version = (intake.manifest.get('opgg') or {}).get('version')
    if not version:
        raise ValueError('The round manifest has no OP.GG Arena version')
    return str(version)


def opgg_with_games(intake, version):
    listed = intake.json(f'opgg/arena-champions-{version}.json')['data']
    return sorted(int(r['id']) for r in listed
                  if not r.get('is_rip') and (r.get('average_stats') or {}).get('play'))


OPGG_AUGMENT_METRICS = (('win', COUNT), ('play', COUNT), ('total_place', COUNT),
                        ('first_place', COUNT), ('pick_rate', RATIO), ('win_rate', RATIO))
OPGG_CHAMPION_METRICS = (('win', COUNT), ('play', COUNT), ('total_place', COUNT), ('first_place', COUNT),
                         ('pick_rate', RATIO), ('ban_rate', RATIO), ('tier', TIER), ('rank', RANK))


def opgg_records(intake):
    """Only the version the round settled on; files of other versions are reported, not mixed."""
    version = opgg_version(intake)
    out, other_versions = Collector('opgg'), []
    for name in intake.names('opgg', 'champion-'):
        match = OPGG_CHAMPION_FILE.match(name)
        if not match:
            raise ValueError(f'Unexpected OP.GG file name: {name}')
        if match.group(2) != version:
            other_versions.append(name)
            continue
        data = intake.json(name)['data']
        summary = data['summary']
        if int(summary['id']) != int(match.group(1)):
            raise ValueError(f'{name} carries champion {summary["id"]}')
        champion = champion_id(summary['id'])
        key = f'opgg:{summary["id"]}:{version}'
        out.scope(key, name, intake.meta(name), version, {**OPGG_SCOPE, 'version': version})
        average = summary.get('average_stats') or {}
        for metric, unit in OPGG_CHAMPION_METRICS:
            if average.get(metric) is not None:
                out.add(champion, metric, average[metric], unit, key)
        for group in data.get('augment_group') or []:
            for row in group.get('augments') or []:
                out.seen.setdefault(int(row['id']), group.get('rarity'))
                for metric, unit in OPGG_AUGMENT_METRICS:
                    if row.get(metric) is not None:
                        out.add(champion, metric, row[metric], unit, key, augment_id(row['id']))
    out.other_versions = other_versions
    return out


# --- Blitz ---------------------------------------------------------------------------

BLITZ_METRICS = (('tier', TIER), ('avg_placement', PLACE), ('top_1_percent', RATIO), ('top_2_percent', RATIO),
                 ('top_4_percent', RATIO), ('pick_rate', RATIO), ('num_games', COUNT), ('num_duos', COUNT))
BLITZ_CHAMPION_EXTRA = (('ban_rate', RATIO), ('match_pick_rate', RATIO))


def blitz_records(intake):
    out = Collector('blitz')
    out.no_data = []
    for name in intake.names('blitz', 'champion-'):
        rows = intake.json(name).get('data') or []
        if not rows:
            out.no_data.append(name)
            continue
        if len(rows) > 1:
            raise ValueError(f'{name}: {len(rows)} rows, expected one')
        row = rows[0]
        champion = champion_id(row['champion_id'])
        patch = str(row['patch']) if row.get('patch') else None
        key = f'blitz:{row["champion_id"]}:{patch or UNKNOWN}'
        out.scope(key, name, intake.meta(name), patch, {**BLITZ_SCOPE, 'source_date': row.get('dt')})
        data = row['data']
        for metric, unit in BLITZ_METRICS + BLITZ_CHAMPION_EXTRA:
            if data.get(metric) is not None:
                out.add(champion, metric, data[metric], unit, key)
        for game_id, values in (data.get('augments') or {}).items():
            out.seen.setdefault(int(game_id), None)
            for metric, unit in BLITZ_METRICS:
                if values.get(metric) is not None:
                    out.add(champion, metric, values[metric], unit, key, augment_id(game_id))
    return out


# --- ArenaSweats ---------------------------------------------------------------------

ROW = re.compile(r'<tr data-kind="([a-z]+)" data-pick="augment-(\d+)">(.*?)</tr>', re.S)
ROW_NAME = re.compile(r'<th scope="row" data-v="([^"]*)"')
CELL = re.compile(r'<td data-v="([^"]*)"[^>]*>(.*?)</td>', re.S)
HERO = re.compile(r'<dl class="cp-band cp-band--hero">(.*?)</dl>', re.S)
HERO_STAT = re.compile(r'<div class="cp-band__stat[^"]*"( title="([^"]*)")?><dt>([^<]+)</dt><dd[^>]*>([^<]+)</dd>')
INDEX_ENTRY = re.compile(r'<a href="/pages/champions/([a-z0-9-]+)/">.*?<span class="cp-champ__name">([^<]+)</span>', re.S)
FILTER = re.compile(r'<select name="(season|region|rank)" data-default="([^"]+)">')
PATCH = re.compile(r'>Patch (\d+\.\d+)<')
TAG = re.compile(r'<[^>]+>')
SWEATS_CHAMPION = {'Top 3 %': ('top_3_percent', RATIO), 'Avg place': ('avg_place', PLACE),
                   'Pick %': ('pick_percent', RATIO), 'Ban %': ('ban_percent', RATIO),
                   'Games': ('games', COUNT), 'Win % (1st)': ('win_percent_1st', RATIO)}
SWEATS_AUGMENT_LABELS = {'tier': 'Tier', 'tier_rank': 'Tier (data-v)', 'pick': 'Pick %', 'games': 'Games'}


def number(text):
    text = text.strip().replace(',', '')
    if text.endswith('%'):
        return float(text[:-1]) / 100
    return float(text) if '.' in text else int(text)


def arenasweats_index(intake):
    page = intake.raw('arenasweats/champions-index.html').decode('utf-8', 'replace')
    return {slug: html.unescape(name).strip() for slug, name in INDEX_ENTRY.findall(page)}


def arenasweats_filters(page):
    """The page's own default filters; a missing one is recorded as unknown, never assumed."""
    found = dict(FILTER.findall(page))
    return {field: found.get(field, UNKNOWN) for field in ('season', 'region', 'rank')}


def unique_names(champion_catalog, arena_ids):
    """Exact normalized names of champions that have Arena data; a repeated name maps to nothing.

    The OP.GG catalog also lists variants of other modes with the same display name
    (e.g. id 60001 "Jade_Annie" named Annie), so only ids seen in Arena responses count.
    """
    groups = {}
    for gid in arena_ids:
        entry = champion_catalog.get(gid)
        if entry and entry.get('name_en'):
            groups.setdefault(norm(entry['name_en']), []).append(gid)
    return {name: ids[0] for name, ids in groups.items() if len(ids) == 1}


def alias_index(aliases, source):
    """Explicit decisions from data/config/arena/identity-aliases.json, keyed by (id, exact name)."""
    return {(str(a['external_id']), a['external_name']): a
            for a in (aliases or {}).get('augments', []) if a.get('source') == source}


def arenasweats_records(intake, champion_catalog, augment_catalog, arena_champion_ids, aliases=None):
    explicit = alias_index(aliases, 'arenasweats')
    by_name = unique_names(champion_catalog, arena_champion_ids)
    names = arenasweats_index(intake)
    out = Collector('arenasweats')
    out.identities, out.missing_metrics, out.index = [], [], names
    flagged = set()
    for name in intake.names('arenasweats', 'champion-'):
        slug = name.split('champion-', 1)[1][:-len('.html')]
        page = intake.raw(name).decode('utf-8', 'replace')
        display = names.get(slug)
        game_id = by_name.get(norm(display)) if display else None
        champion = champion_id(game_id) if game_id else f'champion:arenasweats:{slug}'
        out.identities.append({'source': 'arenasweats', 'kind': 'champion', 'external_id': slug,
                               'external_name': display, 'canonical_id': champion,
                               'status': 'matched' if game_id else 'unmatched'})
        patches = sorted(set(PATCH.findall(page)))
        patch = ','.join(patches) or None
        key = f'arenasweats:{slug}:{patch or UNKNOWN}'
        out.scope(key, name, intake.meta(name), patch,
                  {**arenasweats_filters(page),
                   'labels': {**{m: label for label, (m, _) in SWEATS_CHAMPION.items()}, **SWEATS_AUGMENT_LABELS}})
        hero = HERO.search(page)
        found = set()
        for _, title, label, value in HERO_STAT.findall(hero.group(1) if hero else ''):
            if label.strip() in SWEATS_CHAMPION and not title:   # titled stats use another population
                metric, unit = SWEATS_CHAMPION[label.strip()]
                out.add(champion, metric, number(value), unit, key)
                found.add(metric)
        missing = sorted({m for m, _ in SWEATS_CHAMPION.values()} - found)
        if missing:
            out.missing_metrics.append({'champion': slug, 'missing': missing})
        for kind, raw_id, body in ROW.findall(page):
            gid = int(raw_id)
            source_name = html.unescape(ROW_NAME.search(body).group(1))
            catalog_name = (augment_catalog.get(gid) or {}).get('name_en')
            alias = explicit.get((str(gid), source_name))
            if catalog_name is not None and norm(catalog_name) == norm(source_name):
                augment = augment_id(gid)
                out.seen.setdefault(gid, kind)
            elif alias and catalog_name is not None and alias['canonical_id'] == augment_id(gid)                     and alias.get('catalog_name') == catalog_name:
                augment = augment_id(gid)       # explicit user decision, recorded as such
                out.seen.setdefault(gid, kind)
                if gid not in flagged:
                    flagged.add(gid)
                    out.identities.append({'source': 'arenasweats', 'kind': 'augment', 'external_id': str(gid),
                                           'external_name': source_name, 'catalog_name': catalog_name,
                                           'canonical_id': augment, 'status': 'alias',
                                           'decided_by': alias['decided_by'], 'decided_at': alias['decided_at'],
                                           'evidence': alias['evidence']})
            else:
                augment = f'arena-augment:arenasweats:{gid}'
                if gid not in flagged:
                    flagged.add(gid)
                    out.identities.append({'source': 'arenasweats', 'kind': 'augment', 'external_id': str(gid),
                                           'external_name': source_name, 'catalog_name': catalog_name,
                                           'canonical_id': augment,
                                           'status': 'name_mismatch' if catalog_name else 'not_in_catalog'})
            cells = CELL.findall(body)
            if len(cells) < 3:
                raise ValueError(f'ArenaSweats {slug}: augment {gid} row has {len(cells)} cells')
            (tier_value, tier_html), (pick, _), (games, _) = cells[:3]
            out.add(champion, 'tier', TAG.sub('', tier_html).strip(), LABEL, key, augment)
            out.add(champion, 'tier_rank', int(tier_value), TIER, key, augment)
            out.add(champion, 'pick', float(pick), RATIO, key, augment)
            out.add(champion, 'games', int(games), COUNT, key, augment)
    return out


# --- Items (builds) --------------------------------------------------------------------
#
# Item ids are kept exactly as each source publishes them (`item:game:<id>`): Arena variants
# (22xxxx/44xxxx) are different items from Summoner's Rift ones and are never mapped to them.
# Names come from the OP.GG item catalog; groups (prismatic/boots/legendary) only from what a
# source publishes (OP.GG lists, ArenaSweats table kind), never from id ranges or prices.
# Every entry is a list of item ids in the source's order: one id for a single item, three for
# an OP.GG core combination. Lists the source truncates record their size in the scope, and an
# absent item means "not listed", not "unused".

OPGG_ITEM_LISTS = ('core_items', 'boots', 'prism_items', 'last_items', 'starter_items')
OPGG_ITEM_GROUPS = {'prism_items': 'prismatic', 'boots': 'boots'}
OPGG_ITEM_METRICS = (('win', COUNT), ('play', COUNT), ('total_place', COUNT), ('first_place', COUNT),
                     ('pick_rate', RATIO))
BLITZ_ITEM_METRICS = (('tier', TIER), ('tier_filtered', TIER), ('avg_placement', PLACE),
                      ('top_1_percent', RATIO), ('top_2_percent', RATIO), ('top_4_percent', RATIO),
                      ('pick_rate', RATIO), ('num_games', COUNT), ('num_duos', COUNT))
BLITZ_EMPTY_ITEM = '0'
ITEM_ROW = re.compile(r'<tr data-kind="([a-z]+)" data-pick="item-(\d+)">(.*?)</tr>', re.S)
WHEN = re.compile(r'cp-when--([a-z]+)')
BUILD = re.compile(r'<section[^>]*id="build"(.*?)</section>', re.S)
BUILD_CELL = re.compile(r'<a class="cp-glance__cell cp-glance__cell--([a-z]+)"(.*?)</a>', re.S)
JUMP_ITEM = re.compile(r'data-jump="item-(\d+)"')
SWEATS_ITEM_COLUMNS = (('tier_rank', TIER), ('top_3_percent', RATIO), ('win_percent_1st', RATIO),
                       ('avg_place', PLACE), ('pick_percent', RATIO), ('games', COUNT))
SWEATS_ITEM_LABELS = {'when': 'When', 'tier': 'Tier', 'tier_rank': 'Tier (data-v)', 'top_3_percent': 'Top 3 %',
                      'win_percent_1st': 'Win % (1st)', 'avg_place': 'Avg place', 'pick_percent': 'Pick %',
                      'games': 'Games', 'recommended': 'Recommended Build (position in the cell)'}
SWEATS_BUILD_CELLS = {'core': 'recommended:core', 'prismatic': 'recommended:prismatic',
                      'boots': 'recommended:boots'}


def item_id(game_id):
    return f'item:game:{int(game_id)}'


def opgg_item_catalog(intake):
    """{game id: {name_en, name_pt}} or None when the round has no item catalog."""
    if set(intake.names('opgg', 'meta-items-')) != {'opgg/meta-items-en_US.json', 'opgg/meta-items-pt_BR.json'}:
        return None     # both locales or none: a half catalog is treated as missing
    catalog = {}
    for locale, field in (('en_US', 'name_en'), ('pt_BR', 'name_pt')):
        for row in intake.json(f'opgg/meta-items-{locale}.json')['data']:
            catalog.setdefault(int(row['id']), {'game_id': int(row['id'])})[field] = row['name']
    return catalog


class ItemCollector:
    """Item rows of one source; identity is resolved later against the catalog."""

    def __init__(self, source):
        self.source, self.rows, self.groups, self.list_sizes = source, [], {}, {}

    def add(self, champion, scope_key, list_name, position, ids, metric, value, unit):
        self.rows.append({'source': self.source, 'champion_id': champion, 'scope_key': scope_key,
                          'list': list_name, 'position': position, 'game_ids': [int(i) for i in ids],
                          'metric': metric, 'value': value, 'unit': unit})

    def attest(self, game_id, group):
        self.groups.setdefault(int(game_id), set()).add(group)


def opgg_items(intake):
    version = opgg_version(intake)
    out = ItemCollector('opgg')
    for name in intake.names('opgg', 'champion-'):
        match = OPGG_CHAMPION_FILE.match(name)
        if not match or match.group(2) != version:
            continue
        data = intake.json(name)['data']
        cid = data['summary']['id']
        champion, key = champion_id(cid), f'opgg:{cid}:{version}'
        sizes = {}
        for list_name in OPGG_ITEM_LISTS:
            entries = data.get(list_name) or []
            sizes[list_name] = len(entries)
            for position, entry in enumerate(entries, 1):
                ids = entry.get('ids') or []
                if not ids:
                    raise ValueError(f'{name}: {list_name} entry {position} without item ids')
                if list_name in OPGG_ITEM_GROUPS and len(ids) == 1:
                    out.attest(ids[0], OPGG_ITEM_GROUPS[list_name])
                for metric, unit in OPGG_ITEM_METRICS:
                    if entry.get(metric) is not None:
                        out.add(champion, key, list_name, position, ids, metric, entry[metric], unit)
        out.list_sizes[key] = sizes
    return out


def blitz_items(intake):
    """Blitz publishes one unordered map item -> metrics, without groups."""
    out = ItemCollector('blitz')
    out.empty_item = 0
    for name in intake.names('blitz', 'champion-'):
        rows = intake.json(name).get('data') or []
        if len(rows) != 1:
            continue
        row = rows[0]
        patch = str(row['patch']) if row.get('patch') else None
        champion, key = champion_id(row['champion_id']), f'blitz:{row["champion_id"]}:{patch or UNKNOWN}'
        items = row['data'].get('items') or {}
        out.list_sizes[key] = {'items': len(items)}
        for game_id, values in items.items():
            if game_id == BLITZ_EMPTY_ITEM:
                out.empty_item += 1     # probably an empty slot; excluded by decision, counted
                continue
            for metric, unit in BLITZ_ITEM_METRICS:
                if values.get(metric) is not None:
                    out.add(champion, key, 'items', None, [game_id], metric, values[metric], unit)
    return out


def arenasweats_items(intake, champion_identities):
    """The page's item table (kind as published) and its recommended build, in page order.

    `champion_identities` maps slug -> canonical champion id, as resolved for the augments.
    """
    out = ItemCollector('arenasweats')
    out.names, out.labels = {}, SWEATS_ITEM_LABELS
    for name in intake.names('arenasweats', 'champion-'):
        slug = name.split('champion-', 1)[1][:-len('.html')]
        page = intake.raw(name).decode('utf-8', 'replace')
        patches = sorted(set(PATCH.findall(page)))
        key = f'arenasweats:{slug}:{",".join(patches) or UNKNOWN}'
        champion = champion_identities[slug]
        rows = ITEM_ROW.findall(page)
        out.list_sizes[key] = {'item-list': len(rows)}
        for position, (kind, raw_id, body) in enumerate(rows, 1):
            gid = int(raw_id)
            out.attest(gid, kind)
            out.names.setdefault(gid, set()).add(html.unescape(ROW_NAME.search(body).group(1)))
            when = WHEN.search(body)
            if when:
                out.add(champion, key, f'item-list:{kind}', position, [gid], 'when', when.group(1), LABEL)
            cells = CELL.findall(body)
            if len(cells) < len(SWEATS_ITEM_COLUMNS):
                raise ValueError(f'ArenaSweats {slug}: item {gid} row has {len(cells)} cells')
            cells = cells[-len(SWEATS_ITEM_COLUMNS):]
            out.add(champion, key, f'item-list:{kind}', position, [gid], 'tier',
                    TAG.sub('', cells[0][1]).strip(), LABEL)
            for (metric, unit), (raw, _) in zip(SWEATS_ITEM_COLUMNS, cells):
                out.add(champion, key, f'item-list:{kind}', position, [gid], metric,
                        int(raw) if unit in (TIER, COUNT) else float(raw), unit)
        build = BUILD.search(page)
        for cell, body in BUILD_CELL.findall(build.group(1) if build else ''):
            if cell in SWEATS_BUILD_CELLS:
                for position, raw_id in enumerate(JUMP_ITEM.findall(body), 1):
                    out.add(champion, key, SWEATS_BUILD_CELLS[cell], position, [raw_id],
                            'recommended', position, RANK)
    return out
