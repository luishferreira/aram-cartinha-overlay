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
SCHEMA_VERSION = 2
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
    return {'intake': intake, 'champions': champions, 'augments': augments,
            'sources': {'opgg': opgg, 'blitz': blitz, 'arenasweats': sweats},
            'seen': {'opgg': opgg.seen, 'blitz': blitz.seen, 'arenasweats': sweats.seen},
            'scopes': {**opgg.scopes, **blitz.scopes, **sweats.scopes},
            'stats': opgg.stats + blitz.stats + sweats.stats, 'identities': identities,
            'extra_augments': extra_augments, 'aliases': aliases or {'augments': []},
            'expected': {'opgg_with_games': adapters.opgg_with_games(intake, version),
                         'blitz_with_data': sorted({int(s['champion_id'].rsplit(':', 1)[1]) for s in blitz.stats}),
                         'arenasweats_index': sorted(sweats.index)}}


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
        connection.commit()
        return {'champions': len(rows), 'augments': connection.execute('SELECT count(*) FROM augments').fetchone()[0],
                'champion_stats': len(champion_stats), 'augment_stats': len(augment_stats),
                'scopes': len(data['scopes'])}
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
                    'note': 'Source metrics as published; no cross-source averaging. Not used by the app yet.'}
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
        for table, key in (('champion_stats', 'champion_stats'), ('augment_stats', 'augment_stats')):
            count = connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            if count != manifest['counts'][key]:
                problems.append(f'{table}: {count} rows, manifest says {manifest["counts"][key]}')
        for table in ('champion_stats', 'augment_stats'):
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
