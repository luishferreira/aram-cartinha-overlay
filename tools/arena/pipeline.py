"""Arena research pipeline: one intake round -> one immutable run, apart from Mayhem.

    python -m tools.arena.pipeline build --round 2026-12-09   # new run, never activated
    python -m tools.arena.pipeline verify [--run <id>]        # re-check a run (default: current)
    python -m tools.arena.pipeline activate <run-id>          # point data/arena/pipeline/current.json
    python -m tools.arena.pipeline status

A run is data/arena/pipeline/runs/<run-id>/ with arena.sqlite and manifest.json. Runs are
never rewritten or deleted; building the same inputs again gives the same id and is refused.
Building and activating are separate steps. Values keep source, metric name as published,
unit and scope; nothing is averaged across sources (docs/arena/design.md).
"""
import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

from tools.data.mayhem_data.common import ROOT, atomic_json, digest, dumps, file_digest, now, read
from . import adapters
from .acquire import INTAKE, round_workspace

PIPELINE = ROOT / 'data' / 'arena' / 'pipeline'
ALIASES = ROOT / 'data' / 'config' / 'arena' / 'identity-aliases.json'
SCHEMA_VERSION = 3   # 3: items (builds) as published; card tables unchanged since 2
SOURCES = ('opgg', 'blitz', 'arenasweats')
BOUNDS = {adapters.RATIO: (0.0, 1.0), adapters.PLACE: (1.0, 8.0), adapters.COUNT: (0, None)}

SCHEMA = """
CREATE TABLE champions (champion_id TEXT PRIMARY KEY, game_id INTEGER, key TEXT, name_en TEXT, name_pt TEXT);
CREATE TABLE augments (augment_id TEXT PRIMARY KEY, game_id INTEGER, name_en TEXT, name_pt TEXT,
                       opgg_rarity INTEGER, arenasweats_kind TEXT, sources TEXT);
CREATE TABLE scopes (scope_key TEXT PRIMARY KEY, source TEXT NOT NULL, patch TEXT, details TEXT NOT NULL);
CREATE TABLE champion_stats (source TEXT NOT NULL, champion_id TEXT NOT NULL, metric TEXT NOT NULL,
                             value, unit TEXT NOT NULL, scope_key TEXT NOT NULL REFERENCES scopes);
CREATE TABLE augment_stats (source TEXT NOT NULL, champion_id TEXT NOT NULL, augment_id TEXT NOT NULL,
                            metric TEXT NOT NULL, value, unit TEXT NOT NULL,
                            scope_key TEXT NOT NULL REFERENCES scopes);
CREATE TABLE identities (source TEXT, kind TEXT, external_id TEXT, external_name TEXT,
                         catalog_name TEXT, canonical_id TEXT, status TEXT,
                         decided_by TEXT, decided_at TEXT, evidence TEXT);
CREATE TABLE items (item_id TEXT PRIMARY KEY, game_id INTEGER, name_en TEXT, name_pt TEXT,
                    opgg_group TEXT, arenasweats_group TEXT, item_group TEXT NOT NULL, sources TEXT);
CREATE TABLE item_scopes (scope_key TEXT PRIMARY KEY REFERENCES scopes, details TEXT NOT NULL);
CREATE TABLE item_entries (entry_id INTEGER PRIMARY KEY, source TEXT NOT NULL, champion_id TEXT NOT NULL,
                           list TEXT NOT NULL, position INTEGER, scope_key TEXT NOT NULL REFERENCES scopes);
CREATE TABLE item_entry_items (entry_id INTEGER NOT NULL REFERENCES item_entries, slot INTEGER NOT NULL,
                               item_id TEXT NOT NULL REFERENCES items, PRIMARY KEY (entry_id, slot));
CREATE TABLE item_stats (entry_id INTEGER NOT NULL REFERENCES item_entries, metric TEXT NOT NULL, value,
                         unit TEXT NOT NULL);
CREATE INDEX item_entries_lookup ON item_entries (champion_id, source, list);
CREATE INDEX item_entry_items_lookup ON item_entry_items (item_id);
CREATE INDEX item_stats_lookup ON item_stats (entry_id);
CREATE INDEX augment_stats_lookup ON augment_stats (champion_id, augment_id, source);
CREATE INDEX champion_stats_lookup ON champion_stats (champion_id, source);
"""


def load_aliases(path):
    """Explicit identity decisions; a missing file means none."""
    path = Path(path)
    if not path.exists():
        return {'augments': []}
    data = read(path)
    seen = set()
    for entry in data.get('augments', []):
        missing = {'source', 'external_id', 'external_name', 'canonical_id', 'catalog_name',
                   'evidence', 'decided_by', 'decided_at'} - set(entry)
        if missing:
            raise ValueError(f'Arena alias without {sorted(missing)}: {entry}')
        key = (entry['source'], str(entry['external_id']), entry['external_name'])
        if key in seen:
            raise ValueError(f'Duplicate Arena alias for {key}')
        seen.add(key)
    return data


def collect(intake_path, aliases=None):
    intake = adapters.Intake(intake_path)
    champions, augments = adapters.opgg_catalogs(intake)
    version = adapters.opgg_version(intake)
    opgg, blitz = adapters.opgg_records(intake), adapters.blitz_records(intake)
    arena_ids = {int(s['champion_id'].rsplit(':', 1)[1]) for s in opgg.stats + blitz.stats}
    sweats = adapters.arenasweats_records(intake, champions, augments, arena_ids, aliases)
    identities = list(sweats.identities)
    extra_augments = {i['canonical_id']: i for i in identities
                      if i['kind'] == 'augment' and i['status'] not in ('matched', 'alias')}
    # Blitz and OP.GG publish no names; an id outside the catalog is uncertain and stays namespaced.
    for collector in (opgg, blitz):
        unknown = set()
        for row in collector.stats:
            gid = int(row['augment_id'].rsplit(':', 1)[1]) if row['augment_id'] else None
            if gid is not None and gid not in augments:
                row['augment_id'] = f'arena-augment:{collector.source}:{gid}'
                unknown.add(gid)
        for g in sorted(unknown):
            item = {'source': collector.source, 'kind': 'augment', 'external_id': str(g), 'external_name': None,
                    'catalog_name': None, 'canonical_id': f'arena-augment:{collector.source}:{g}',
                    'status': 'not_in_catalog'}
            identities.append(item)
            extra_augments[item['canonical_id']] = item
    scopes = {**opgg.scopes, **blitz.scopes, **sweats.scopes}
    items = collect_items(intake, sweats, identities, scopes)
    return {'intake': intake, 'champions': champions, 'augments': augments, 'items': items,
            'sources': {'opgg': opgg, 'blitz': blitz, 'arenasweats': sweats},
            'seen': {'opgg': opgg.seen, 'blitz': blitz.seen, 'arenasweats': sweats.seen},
            'scopes': scopes,
            'stats': opgg.stats + blitz.stats + sweats.stats, 'identities': identities,
            'extra_augments': extra_augments, 'aliases': aliases or {'augments': []},
            'expected': {'opgg_with_games': adapters.opgg_with_games(intake, version),
                         'blitz_with_data': sorted({int(s['champion_id'].rsplit(':', 1)[1]) for s in blitz.stats}),
                         'arenasweats_index': sorted(sweats.index)}}


def item_groups(attested):
    """One group when the sources that publish one agree; otherwise 'conflict' or 'unattested'."""
    groups = set().union(*attested) if attested else set()
    return groups.pop() if len(groups) == 1 else ('conflict' if groups else 'unattested')


def collect_items(intake, sweats, identities, scopes):
    """Item rows of the three sources, identities resolved against the OP.GG item catalog.

    Without an item catalog in the round (rounds before 10/12/2026) no item is read: ids
    without names or identity checks would only add uncertain rows.
    """
    catalog = adapters.opgg_item_catalog(intake)
    if catalog is None:
        return {'skipped': 'round without opgg/meta-items; items not read'}
    slugs = {i['external_id']: i['canonical_id'] for i in sweats.identities if i['kind'] == 'champion'}
    try:
        sources = {'opgg': adapters.opgg_items(intake), 'blitz': adapters.blitz_items(intake),
                   'arenasweats': adapters.arenasweats_items(intake, slugs)}
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        # Items are not used by the cards; a change in an item table must not stop the cards.
        return {'skipped': f'items not read: {type(error).__name__}: {error}'[:300]}
    canonical, flagged = {}, set()
    def flag(source, gid, status, external_name=None):
        cid = f'item:{source}:{gid}'
        if (source, gid) not in flagged:
            flagged.add((source, gid))
            identities.append({'source': source, 'kind': 'item', 'external_id': str(gid),
                               'external_name': external_name,
                               'catalog_name': (catalog.get(gid) or {}).get('name_en'),
                               'canonical_id': cid, 'status': status})
        return cid
    for source, collector in sources.items():
        names = getattr(collector, 'names', {})
        for gid in {g for row in collector.rows for g in row['game_ids']} | set(collector.groups):
            entry = catalog.get(gid)
            if entry is None:
                canonical[source, gid] = flag(source, gid, 'not_in_catalog', ', '.join(sorted(names.get(gid, ()))) or None)
            elif names.get(gid) and not any(adapters.norm(n) == adapters.norm(entry.get('name_en'))
                                            for n in names[gid]):
                canonical[source, gid] = flag(source, gid, 'name_mismatch', ', '.join(sorted(names[gid])))
            else:
                canonical[source, gid] = adapters.item_id(gid)
    rows, item_scopes = [], {}
    for source, collector in sources.items():
        for row in collector.rows:
            rows.append({**row, 'items': [canonical[source, g] for g in row['game_ids']]})
        for key, sizes in collector.list_sizes.items():
            if key not in scopes:
                raise ValueError(f'{source}: item lists for unknown scope {key}')
            item_scopes[key] = {'list_sizes': sizes, 'labels': getattr(collector, 'labels', None),
                                'note': 'lists as published; absence means not listed, not unused'}
    table = {}
    for (source, gid), cid in canonical.items():
        entry = table.setdefault(cid, {'game_id': gid, 'sources': set(), 'opgg': set(), 'arenasweats': set()})
        entry['sources'].add(source)
        if source in ('opgg', 'arenasweats'):
            entry[source] |= sources[source].groups.get(gid, set())
    for cid, entry in table.items():
        names = catalog.get(entry['game_id']) or {} if cid.startswith('item:game:') else {}
        entry.update(name_en=names.get('name_en'), name_pt=names.get('name_pt'),
                     group=item_groups([g for g in (entry['opgg'], entry['arenasweats']) if g]))
    return {'rows': rows, 'table': table, 'scopes': item_scopes,
            'blitz_item_0_champions': sources['blitz'].empty_item, 'catalog_size': len(catalog)}


def checks(data):
    """Validation rows. An 'error' blocks activation; a 'warning' is recorded and shown."""
    stats, scopes, sources = data['stats'], data['scopes'], data['sources']
    manifest = data['intake'].manifest
    results = []
    def add(check, failed, detail, level='error'):
        results.append({'check': check, 'level': level if failed else 'ok', 'detail': detail})

    for source in SOURCES:
        section = manifest.get(source) or {}
        add(f'acquisition:{source}', section.get('status') != 'complete',
            {'status': section.get('status'), 'reason': section.get('reason'),
             'errors': len(section.get('errors') or [])})
    expected = data['expected']
    opgg_ids = {adapters.champion_id(g) for g in expected['opgg_with_games']}
    blitz_ids = {adapters.champion_id(g) for g in expected['blitz_with_data']}
    sweats_matched = {i['canonical_id'] for i in data['identities']
                      if i['source'] == 'arenasweats' and i['kind'] == 'champion' and i['status'] == 'matched'}
    union = opgg_ids | blitz_ids | sweats_matched
    add('champion_lists_agree', not (opgg_ids == blitz_ids == sweats_matched) or
        len(expected['arenasweats_index']) != len(sweats_matched),
        {'opgg_with_games': len(opgg_ids), 'blitz_with_data': len(blitz_ids),
         'arenasweats_index': len(expected['arenasweats_index']), 'arenasweats_matched': len(sweats_matched),
         'only_some': sorted(union - (opgg_ids & blitz_ids & sweats_matched))[:20]}, level='warning')
    for source in SOURCES:
        with_champion = {s['champion_id'] for s in stats if s['source'] == source and s['augment_id'] is None}
        with_augments = {s['champion_id'] for s in stats if s['source'] == source and s['augment_id']}
        missing = sorted(union - with_champion)
        no_augments = sorted(union - with_augments)
        add(f'coverage:{source}', bool(missing or no_augments),
            {'expected': len(union), 'champion_stats': len(with_champion & union),
             'augment_stats': len(with_augments & union), 'missing': missing[:20],
             'without_augments': no_augments[:20]})
    add('arenasweats_champion_metrics', bool(sources['arenasweats'].missing_metrics),
        {'pages_missing_metrics': sources['arenasweats'].missing_metrics[:20]})
    add('opgg_single_version', bool(sources['opgg'].other_versions),
        {'used': adapters.opgg_version(data['intake']), 'ignored_files': sources['opgg'].other_versions[:20]},
        level='warning')
    bad = [s for s in stats if s['unit'] in BOUNDS and not in_bounds(s['value'], BOUNDS[s['unit']])]
    add('value_bounds', bool(bad), {'out_of_bounds': len(bad), 'sample': bad[:5]})
    no_patch = sorted(k for k, s in scopes.items() if not s.get('patch'))
    add('scope_patch', bool(no_patch), {'without_patch': no_patch[:20], 'count': len(no_patch)}, level='warning')
    loose = [i for i in data['identities'] if i['status'] not in ('matched', 'alias')]
    applied = [i for i in data['identities'] if i['status'] == 'alias']
    used = {(i['source'], i['external_id'], i['external_name']) for i in applied}
    unused = [a for a in data['aliases'].get('augments', [])
              if (a['source'], str(a['external_id']), a['external_name']) not in used]
    add('identity_aliases', bool(unused), {'applied': applied, 'unused': unused}, level='warning')
    add('identity', bool(loose), {'unresolved': len(loose), 'items': loose[:20]}, level='warning')
    items = data.get('items')
    skipped = items.get('skipped') if items else 'no items'
    add('items_read', bool(skipped), {'reason': skipped} if skipped else
        {'catalog_items': items['catalog_size'], 'items': len(items['table'])}, level='warning')
    if not skipped:
        results.append({'check': 'blitz_item_0', 'level': 'ok',
                        'detail': {'champions_with_item_0': items['blitz_item_0_champions'],
                                   'reason': 'Blitz item 0, probably an empty slot; excluded by decision'}})
        for source in SOURCES:
            with_items = {r['champion_id'] for r in items['rows'] if r['source'] == source}
            missing = sorted(union - with_items)
            add(f'item_coverage:{source}', bool(missing),
                {'expected': len(union), 'with_items': len(with_items & union), 'missing': missing[:20]},
                level='warning')
        groups = {}
        for entry in items['table'].values():
            groups[entry['group']] = groups.get(entry['group'], 0) + 1
        conflicts = sorted(cid for cid, e in items['table'].items() if e['group'] == 'conflict')
        add('item_groups', bool(conflicts), {'groups': groups, 'conflicts': conflicts[:20]}, level='warning')
        bad_items = [r for r in items['rows'] if r['unit'] in BOUNDS and not in_bounds(r['value'], BOUNDS[r['unit']])]
        add('item_value_bounds', bool(bad_items), {'out_of_bounds': len(bad_items), 'sample': bad_items[:5]})
    patches = {}
    for s in scopes.values():
        bucket = patches.setdefault(s['source'], {})
        bucket[s.get('patch') or 'unknown'] = bucket.get(s.get('patch') or 'unknown', 0) + 1
    results.append({'check': 'patches_by_source', 'level': 'ok', 'detail': patches})
    return results


def in_bounds(value, bounds):
    low, high = bounds
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value != value:
        return False
    return (low is None or value >= low) and (high is None or value <= high)


def write_database(path, data):
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA)
        used_champions = {s['champion_id'] for s in data['stats']}
        rows = []
        for gid, c in sorted(data['champions'].items()):
            if adapters.champion_id(gid) in used_champions:
                rows.append((adapters.champion_id(gid), gid, c.get('key'), c.get('name_en'), c.get('name_pt')))
        connection.executemany('INSERT INTO champions VALUES (?,?,?,?,?)', rows)
        augment_rows = {}
        for source, seen in data['seen'].items():
            for gid, kind in seen.items():
                entry = augment_rows.setdefault(gid, {'sources': set(), 'kind': None})
                entry['sources'].add(source)
                if source == 'arenasweats':
                    entry['kind'] = kind
        catalog = data['augments']
        connection.executemany('INSERT INTO augments VALUES (?,?,?,?,?,?,?)', [
            (adapters.augment_id(gid), gid, (catalog.get(gid) or {}).get('name_en'),
             (catalog.get(gid) or {}).get('name_pt'), (catalog.get(gid) or {}).get('rarity'),
             entry['kind'], ','.join(sorted(entry['sources'])))
            for gid, entry in sorted(augment_rows.items()) if gid in catalog])
        connection.executemany('INSERT INTO augments VALUES (?,?,?,?,?,?,?)', [
            (aid, int(item['external_id']), item.get('external_name'), None, None, None, item['source'])
            for aid, item in sorted(data['extra_augments'].items())])
        connection.executemany('INSERT INTO scopes VALUES (?,?,?,?)', [
            (key, s['source'], s.get('patch'), dumps(s)) for key, s in sorted(data['scopes'].items())])
        champion_stats = [s for s in data['stats'] if s['augment_id'] is None]
        augment_stats = [s for s in data['stats'] if s['augment_id'] is not None]
        connection.executemany('INSERT INTO champion_stats VALUES (?,?,?,?,?,?)', [
            (s['source'], s['champion_id'], s['metric'], s['value'], s['unit'], s['scope_key'])
            for s in champion_stats])
        connection.executemany('INSERT INTO augment_stats VALUES (?,?,?,?,?,?,?)', [
            (s['source'], s['champion_id'], s['augment_id'], s['metric'], s['value'], s['unit'], s['scope_key'])
            for s in augment_stats])
        connection.executemany('INSERT INTO identities VALUES (?,?,?,?,?,?,?,?,?,?)', [
            (i['source'], i['kind'], i['external_id'], i.get('external_name'), i.get('catalog_name'),
             i['canonical_id'], i['status'], i.get('decided_by'), i.get('decided_at'), i.get('evidence'))
            for i in data['identities']])
        items = data.get('items') or {}
        if items.get('skipped'):
            items = {}
        connection.executemany('INSERT INTO items VALUES (?,?,?,?,?,?,?,?)', [
            (cid, e['game_id'], e.get('name_en'), e.get('name_pt'), ','.join(sorted(e['opgg'])) or None,
             ','.join(sorted(e['arenasweats'])) or None, e['group'], ','.join(sorted(e['sources'])))
            for cid, e in sorted(items.get('table', {}).items())])
        connection.executemany('INSERT INTO item_scopes VALUES (?,?)',
                               [(k, dumps(v)) for k, v in sorted(items.get('scopes', {}).items())])
        entries, members, values = {}, [], []
        for r in items.get('rows', []):
            key = (r['source'], r['champion_id'], r['list'], r['position'], tuple(r['items']), r['scope_key'])
            if key not in entries:
                entries[key] = len(entries) + 1
                members.extend((entries[key], slot, item) for slot, item in enumerate(r['items'], 1))
            values.append((entries[key], r['metric'], r['value'], r['unit']))
        connection.executemany('INSERT INTO item_entries VALUES (?,?,?,?,?,?)',
                               [(eid, k[0], k[1], k[2], k[3], k[5]) for k, eid in entries.items()])
        connection.executemany('INSERT INTO item_entry_items VALUES (?,?,?)', members)
        connection.executemany('INSERT INTO item_stats VALUES (?,?,?,?)', values)
        connection.commit()
        return {'champions': len(rows), 'augments': connection.execute('SELECT count(*) FROM augments').fetchone()[0],
                'champion_stats': len(champion_stats), 'augment_stats': len(augment_stats),
                'scopes': len(data['scopes']), 'items': len(items.get('table', {})),
                'item_entries': len(entries), 'item_stats': len(values)}
    finally:
        connection.close()


def input_fingerprint(intake_path):
    raw = Path(intake_path) / 'raw'
    receipts = sorted(raw.rglob('*.meta.json'))
    return digest([[str(p.relative_to(raw)).replace('\\', '/'), read(p)['sha256']] for p in receipts])


def code_fingerprint():
    # Only the files that shape a research run; the runtime pack, reader and overlay do not.
    here = Path(__file__).resolve().parent
    files = [here / 'adapters.py', here / 'pipeline.py', ROOT / 'tools' / 'data' / 'mayhem_data' / 'common.py']
    return digest([[p.name, file_digest(p)] for p in files])


def build(round_name, intake_root=None, pipeline_root=None, aliases_path=None):
    intake_path = round_workspace(round_name, intake_root or INTAKE)
    if not (intake_path / 'manifest.json').exists():
        raise FileNotFoundError(f'No intake round at {intake_path}')
    root = Path(pipeline_root or PIPELINE)
    aliases = load_aliases(aliases_path or ALIASES)
    inputs, code, config = input_fingerprint(intake_path), code_fingerprint(), digest(aliases)
    run_id = f'{round_name}-{digest([inputs, code, SCHEMA_VERSION, config])[:12]}'
    final = root / 'runs' / run_id
    if final.exists():
        raise FileExistsError(f'Run {run_id} already exists (runs are immutable)')
    data = collect(intake_path, aliases)
    results = checks(data)
    staging = root / 'runs' / f'.{run_id}.building'
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        counts = write_database(staging / 'arena.sqlite', data)
        manifest = {'run_id': run_id, 'schema_version': SCHEMA_VERSION, 'built_at': now(),
                    'intake_round': round_name, 'intake_manifest': data['intake'].manifest.get('round'),
                    'input_fingerprint': inputs, 'code_fingerprint': code, 'aliases_fingerprint': config,
                    'counts': counts,
                    'checks': results, 'ok': not any(r['level'] == 'error' for r in results),
                    'database_sha256': file_digest(staging / 'arena.sqlite'),
                    'note': 'Source metrics as published; no cross-source averaging. Items not used by the app yet.'}
        atomic_json(staging / 'manifest.json', manifest)
        staging.rename(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return manifest


def run_path(run_id=None, pipeline_root=None):
    root = Path(pipeline_root or PIPELINE)
    if run_id is None:
        pointer = root / 'current.json'
        if not pointer.exists():
            raise FileNotFoundError('No active Arena run (data/arena/pipeline/current.json)')
        run_id = read(pointer)['run_id']
    path = (root / 'runs' / run_id).resolve()
    if path.parent != (root / 'runs').resolve() or not (path / 'manifest.json').exists():
        raise FileNotFoundError(f'Unknown Arena run: {run_id}')
    return path


def verify(run_id=None, pipeline_root=None):
    path = run_path(run_id, pipeline_root)
    manifest = read(path / 'manifest.json')
    problems = []
    if file_digest(path / 'arena.sqlite') != manifest['database_sha256']:
        problems.append('database hash differs from the manifest')
    connection = sqlite3.connect((path / 'arena.sqlite').resolve().as_uri() + '?mode=ro', uri=True)
    try:
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            problems.append('sqlite integrity_check failed')
        tables = ('champion_stats', 'augment_stats') + (('item_stats',) if manifest.get('schema_version', 0) >= 3 else ())
        for table in tables:
            count = connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            if count != manifest['counts'][table]:
                problems.append(f'{table}: {count} rows, manifest says {manifest["counts"][table]}')
        for table in ('champion_stats', 'augment_stats'):   # item entries are checked below
            orphan = connection.execute(f'SELECT count(*) FROM {table} WHERE scope_key NOT IN '
                                        '(SELECT scope_key FROM scopes)').fetchone()[0]
            if orphan:
                problems.append(f'{orphan} {table} rows without scope')
        unknown_champions = connection.execute('SELECT count(DISTINCT champion_id) FROM ('
            'SELECT champion_id FROM champion_stats UNION SELECT champion_id FROM augment_stats) '
            'WHERE champion_id NOT IN (SELECT champion_id FROM champions) AND champion_id NOT IN '
            "(SELECT canonical_id FROM identities WHERE kind = 'champion')").fetchone()[0]
        unknown_augments = connection.execute('SELECT count(DISTINCT augment_id) FROM augment_stats '
            'WHERE augment_id NOT IN (SELECT augment_id FROM augments)').fetchone()[0]
        if 'item_stats' in tables:
            for table in ('items', 'item_entries'):
                count = connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                if count != manifest['counts'][table]:
                    problems.append(f'{table}: {count} rows, manifest says {manifest["counts"][table]}')
            checks_sql = {
                'item ids missing from the items table':
                    'SELECT count(DISTINCT item_id) FROM item_entry_items WHERE item_id NOT IN (SELECT item_id FROM items)',
                'item entries without scope':
                    'SELECT count(*) FROM item_entries WHERE scope_key NOT IN (SELECT scope_key FROM scopes)',
                'item stats without entry':
                    'SELECT count(*) FROM item_stats WHERE entry_id NOT IN (SELECT entry_id FROM item_entries)',
                'item entries without items':
                    'SELECT count(*) FROM item_entries WHERE entry_id NOT IN (SELECT entry_id FROM item_entry_items)',
                'source-namespaced items not reported as identities':
                    "SELECT count(*) FROM items WHERE item_id NOT LIKE 'item:game:%' AND item_id NOT IN "
                    "(SELECT canonical_id FROM identities WHERE kind = 'item')"}
            for label, sql in checks_sql.items():
                count = connection.execute(sql).fetchone()[0]
                if count:
                    problems.append(f'{count} {label}')
            unknown_champions += connection.execute('SELECT count(DISTINCT champion_id) FROM item_entries '
                'WHERE champion_id NOT IN (SELECT champion_id FROM champions) AND champion_id NOT IN '
                "(SELECT canonical_id FROM identities WHERE kind = 'champion')").fetchone()[0]
        if unknown_champions:
            problems.append(f'{unknown_champions} champion ids neither catalogued nor reported as identities')
        if unknown_augments:
            problems.append(f'{unknown_augments} augment ids missing from the augments table')
    finally:
        connection.close()
    if not manifest.get('ok'):
        problems.append('build checks reported errors')
    return {'run_id': manifest['run_id'], 'ok': not problems, 'problems': problems}


def activate(run_id, pipeline_root=None):
    root = Path(pipeline_root or PIPELINE)
    result = verify(run_id, root)
    if not result['ok']:
        raise ValueError(f'Run {run_id} failed verification: {result["problems"]}')
    pointer = root / 'current.json'
    previous = read(pointer)['run_id'] if pointer.exists() else None
    atomic_json(pointer, {'run_id': run_id, 'activated_at': now(), 'previous_run_id': previous})
    return {'run_id': run_id, 'previous_run_id': previous}


def status(pipeline_root=None):
    root = Path(pipeline_root or PIPELINE)
    pointer = root / 'current.json'
    runs = sorted(p.name for p in (root / 'runs').glob('*') if p.is_dir() and not p.name.startswith('.')) \
        if (root / 'runs').exists() else []
    return {'current': read(pointer) if pointer.exists() else None, 'runs': runs}


def summary(manifest):
    lines = [f"run {manifest['run_id']} ok={manifest['ok']}", f"counts {manifest['counts']}"]
    for r in manifest['checks']:
        lines.append(f"  {r['level']:7} {r['check']}: {dumps(r['detail'])[:300]}")
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    b = sub.add_parser('build'); b.add_argument('--round', required=True)
    v = sub.add_parser('verify'); v.add_argument('--run')
    a = sub.add_parser('activate'); a.add_argument('run_id')
    sub.add_parser('status')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            print(summary(build(args.round)))
        elif args.command == 'verify':
            result = verify(args.run)
            print(dumps(result))
            return 0 if result['ok'] else 1
        elif args.command == 'activate':
            print(dumps(activate(args.run_id)))
        else:
            print(dumps(status()))
    except (FileNotFoundError, FileExistsError, ValueError, KeyError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
