"""Arena runtime pack builder: the active research run -> the compact data the app reads.

    python -m tools.arena.runtime build [--run <research-run>]   # new generation, never activated
    python -m tools.arena.runtime verify [--generation <id>]     # default: current (checked against the pointer)
    python -m tools.arena.runtime activate <generation>          # point data/runtime-arena/current.json
    python -m tools.arena.runtime status

A generation is data/runtime-arena/runs/<generation>/ with arena-runtime.sqlite and
manifest.json. Generations are immutable; the id comes from the research run, its database
hash, this module's code and the schema. Every research value, scope, champion and card is
carried over unchanged (source, metric as published, unit, scope, patch); the pack only
replaces text keys with integer keys. Nothing is averaged across sources and no score is
computed (v1 shows raw evidence). Building and activating are separate steps; a research run
with errors or another schema is refused.

The app reads the pack through `tools.arena.runtime_reader`, which never imports this module.
"""
import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

from tools.data.mayhem_data.common import ROOT, atomic_json, dumps, file_digest, now, read
from . import pipeline
from .runtime_reader import (DATABASE, GENERATION, KIND, SCHEMA_VERSION, connect_ro, generation_id,
                             load_generation)

RUNTIME = ROOT / 'data' / 'runtime-arena'
RESEARCH_SCHEMA = 2

SCHEMA = """
CREATE TABLE sources (source_key INTEGER PRIMARY KEY, source TEXT UNIQUE NOT NULL);
CREATE TABLE metrics (metric_key INTEGER PRIMARY KEY, source_key INTEGER NOT NULL REFERENCES sources,
                      metric TEXT NOT NULL, unit TEXT NOT NULL, UNIQUE (source_key, metric, unit));
CREATE TABLE scopes (scope_key INTEGER PRIMARY KEY, scope_id TEXT UNIQUE NOT NULL,
                     source_key INTEGER NOT NULL REFERENCES sources, patch TEXT, details TEXT NOT NULL);
CREATE TABLE champions (champion_key INTEGER PRIMARY KEY, champion_id TEXT UNIQUE NOT NULL,
                        game_id INTEGER, key TEXT, name_en TEXT, name_pt TEXT);
CREATE TABLE augments (augment_key INTEGER PRIMARY KEY, augment_id TEXT UNIQUE NOT NULL, game_id INTEGER,
                       name_en TEXT, name_pt TEXT, opgg_rarity INTEGER, arenasweats_kind TEXT, sources TEXT);
CREATE TABLE champion_values (champion_key INTEGER NOT NULL, metric_key INTEGER NOT NULL,
                              scope_key INTEGER NOT NULL, value);
CREATE TABLE augment_values (champion_key INTEGER NOT NULL, augment_key INTEGER NOT NULL,
                             metric_key INTEGER NOT NULL, scope_key INTEGER NOT NULL, value);
CREATE INDEX augment_values_lookup ON augment_values (champion_key, augment_key);
CREATE INDEX champion_values_lookup ON champion_values (champion_key);
"""
AUGMENT_COLUMNS = 'augment_id, game_id, name_en, name_pt, opgg_rarity, arenasweats_kind, sources'
CHAMPION_COLUMNS = 'champion_id, game_id, key, name_en, name_pt'


def code_fingerprint():
    return file_digest(Path(__file__).resolve())


# --- content digests: the same logical rows read from research and from the pack ----------

def research_content(connection):
    values = [('champion', c, None, s, m, u, k, v) for s, c, m, v, u, k in connection.execute(
        'SELECT source, champion_id, metric, value, unit, scope_key FROM champion_stats')]
    values += [('augment', c, a, s, m, u, k, v) for s, c, a, m, v, u, k in connection.execute(
        'SELECT source, champion_id, augment_id, metric, value, unit, scope_key FROM augment_stats')]
    return {'values': values,
            'scopes': connection.execute('SELECT scope_key, source, patch, details FROM scopes').fetchall(),
            'champions': connection.execute(f'SELECT {CHAMPION_COLUMNS} FROM champions').fetchall(),
            'augments': connection.execute(f'SELECT {AUGMENT_COLUMNS} FROM augments').fetchall()}


def runtime_content(connection):
    base = ('FROM {t} v JOIN metrics m USING (metric_key) JOIN sources s ON s.source_key = m.source_key '
            'JOIN scopes k ON k.scope_key = v.scope_key JOIN champions c USING (champion_key)')
    values = [('champion', c, None, s, m, u, k, v) for c, s, m, u, k, v in connection.execute(
        'SELECT c.champion_id, s.source, m.metric, m.unit, k.scope_id, v.value ' + base.format(t='champion_values'))]
    values += [('augment', c, a, s, m, u, k, v) for c, a, s, m, u, k, v in connection.execute(
        'SELECT c.champion_id, g.augment_id, s.source, m.metric, m.unit, k.scope_id, v.value '
        + base.format(t='augment_values') + ' JOIN augments g USING (augment_key)')]
    # The pack lists every champion that has values; research champions are the catalogued subset.
    champions = [r for r in connection.execute(f'SELECT {CHAMPION_COLUMNS} FROM champions')
                 if r[1] is not None or r[2] is not None or r[3] is not None or r[4] is not None]
    return {'values': values,
            'scopes': connection.execute('SELECT k.scope_id, s.source, k.patch, k.details FROM scopes k '
                                         'JOIN sources s USING (source_key)').fetchall(),
            'champions': champions,
            'augments': connection.execute(f'SELECT {AUGMENT_COLUMNS} FROM augments').fetchall()}


def rows_digest(rows):
    """Order-independent digest; keeps SQLite types apart (1 vs 1.0 vs '1')."""
    hasher = hashlib.sha256()
    for row in sorted(json.dumps([type(x).__name__ for x in row] + list(row), ensure_ascii=False) for row in rows):
        hasher.update(row.encode('utf-8'))
        hasher.update(b'\n')
    return hasher.hexdigest()


def content_digests(content):
    return {name: rows_digest(rows) for name, rows in content.items()}


# --- build --------------------------------------------------------------------------------

def write_database(path, research):
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA)
        sources = sorted({r[0] for r in research.execute('SELECT DISTINCT source FROM scopes')})
        source_key = {s: i + 1 for i, s in enumerate(sources)}
        connection.executemany('INSERT INTO sources VALUES (?,?)', [(k, s) for s, k in source_key.items()])
        metric_rows = sorted(set(research.execute(
            'SELECT source, metric, unit FROM champion_stats UNION SELECT source, metric, unit FROM augment_stats')))
        metric_key = {m: i + 1 for i, m in enumerate(metric_rows)}
        connection.executemany('INSERT INTO metrics VALUES (?,?,?,?)',
                               [(k, source_key[s], m, u) for (s, m, u), k in metric_key.items()])
        scope_rows = research.execute('SELECT scope_key, source, patch, details FROM scopes ORDER BY scope_key').fetchall()
        scope_key = {r[0]: i + 1 for i, r in enumerate(scope_rows)}
        connection.executemany('INSERT INTO scopes VALUES (?,?,?,?,?)',
                               [(scope_key[k], k, source_key[s], p, d) for k, s, p, d in scope_rows])
        champion_ids = sorted({r[0] for r in research.execute(
            'SELECT champion_id FROM champions UNION SELECT champion_id FROM champion_stats '
            'UNION SELECT champion_id FROM augment_stats')})
        catalog = {r[0]: r[1:] for r in research.execute(f'SELECT {CHAMPION_COLUMNS} FROM champions')}
        champion_key = {c: i + 1 for i, c in enumerate(champion_ids)}
        connection.executemany(f'INSERT INTO champions (champion_key, {CHAMPION_COLUMNS}) VALUES (?,?,?,?,?,?)',
                               [(champion_key[c], c, *catalog.get(c, (None, None, None, None))) for c in champion_ids])
        augment_rows = research.execute(f'SELECT {AUGMENT_COLUMNS} FROM augments ORDER BY augment_id').fetchall()
        augment_key = {r[0]: i + 1 for i, r in enumerate(augment_rows)}
        connection.executemany(f'INSERT INTO augments (augment_key, {AUGMENT_COLUMNS}) VALUES (?,?,?,?,?,?,?,?)',
                               [(augment_key[r[0]], *r) for r in augment_rows])
        connection.executemany('INSERT INTO champion_values VALUES (?,?,?,?)', (
            (champion_key[c], metric_key[(s, m, u)], scope_key[k], v) for s, c, m, v, u, k in research.execute(
                'SELECT source, champion_id, metric, value, unit, scope_key FROM champion_stats '
                'ORDER BY champion_id, source, metric')))
        connection.executemany('INSERT INTO augment_values VALUES (?,?,?,?,?)', (
            (champion_key[c], augment_key[a], metric_key[(s, m, u)], scope_key[k], v)
            for s, c, a, m, v, u, k in research.execute(
                'SELECT source, champion_id, augment_id, metric, value, unit, scope_key FROM augment_stats '
                'ORDER BY champion_id, augment_id, source, metric')))
        connection.commit()
        counts = {t: connection.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in
                  ('sources', 'metrics', 'scopes', 'champions', 'augments', 'champion_values', 'augment_values')}
        connection.execute('VACUUM')
    finally:
        connection.close()
    return counts


def build(run_id=None, pipeline_root=None, runtime_root=None):
    research_path = pipeline.run_path(run_id, pipeline_root)
    research_manifest = read(research_path / 'manifest.json')
    if research_manifest.get('schema_version') != RESEARCH_SCHEMA:
        raise ValueError(f'Research run schema {research_manifest.get("schema_version")}; '
                         f'this builder reads schema {RESEARCH_SCHEMA}')
    check = pipeline.verify(research_manifest['run_id'], pipeline_root)
    if not check['ok']:
        raise ValueError(f'Research run {check["run_id"]} failed verification: {check["problems"]}')
    database = research_path / 'arena.sqlite'
    source_hash = file_digest(database)
    if source_hash != research_manifest['database_sha256']:
        raise ValueError('Research database differs from its manifest')
    identity = {'schema_version': SCHEMA_VERSION, 'research_run': research_manifest['run_id'],
                'research_database_sha256': source_hash, 'code': code_fingerprint()}
    generation = generation_id(identity)
    root = Path(runtime_root or RUNTIME)
    final = root / 'runs' / generation
    if final.exists():
        raise FileExistsError(f'Arena runtime generation {generation} already exists (immutable)')
    staging = root / 'runs' / f'.{generation}.building'
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        research = connect_ro(database)
        try:
            counts = write_database(staging / DATABASE, research)
            expected = content_digests(research_content(research))
        finally:
            research.close()
        packed = connect_ro(staging / DATABASE)
        try:
            actual = content_digests(runtime_content(packed))
        finally:
            packed.close()
        differs = sorted(name for name in expected if expected[name] != actual[name])
        if differs:
            raise ValueError(f'Runtime differs from the research run in: {differs}')
        if file_digest(database) != source_hash:
            raise ValueError('Research database changed during the runtime build')
        checks = research_manifest.get('checks', [])
        manifest = {'kind': KIND, 'generation': generation, **identity, 'built_at': now(),
                    'research_built_at': research_manifest.get('built_at'),
                    'research_intake_round': research_manifest.get('intake_round'),
                    'research_checks_warnings': [r for r in checks if r.get('level') == 'warning'],
                    'research_patches': next((r['detail'] for r in checks if r.get('check') == 'patches_by_source'), None),
                    'counts': counts, 'content_sha256': actual,
                    'database_sha256': file_digest(staging / DATABASE),
                    'database_bytes': (staging / DATABASE).stat().st_size,
                    'note': 'Raw per-source evidence; no cross-source averaging and no score.'}
        atomic_json(staging / 'manifest.json', manifest)
        staging.rename(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return manifest


# --- verify / activate / status -----------------------------------------------------------

def generation_path(generation, runtime_root=None):
    root = Path(runtime_root or RUNTIME)
    if not isinstance(generation, str) or not GENERATION.fullmatch(generation):
        raise ValueError(f'Invalid Arena runtime generation: {generation!r}')
    path = root / 'runs' / generation
    if not (path / 'manifest.json').exists():
        raise FileNotFoundError(f'Unknown Arena runtime generation: {generation}')
    return path


def research_comparison(manifest, pipeline_root=None):
    """Digests of the research run the pack names, or None when that run is not available here."""
    try:
        path = pipeline.run_path(manifest['research_run'], pipeline_root)
    except (FileNotFoundError, KeyError):
        return None
    database = path / 'arena.sqlite'
    if file_digest(database) != manifest.get('research_database_sha256'):
        return 'mismatch'
    connection = connect_ro(database)
    try:
        return content_digests(research_content(connection))
    finally:
        connection.close()


def verify(generation=None, runtime_root=None, pipeline_root=None):
    """Internal consistency, the pointer (when no generation is given) and, when the research run
    is available, the pack's content against it (catches a re-hashed manifest)."""
    root = Path(runtime_root or RUNTIME)
    expected_manifest = None
    if generation is None:
        pointer_path = root / 'current.json'
        if not pointer_path.exists():
            raise FileNotFoundError('No active Arena runtime (data/runtime-arena/current.json)')
        pointer = read(pointer_path)
        generation, expected_manifest = pointer.get('generation'), pointer.get('manifest_sha256')
    path = generation_path(generation, root)
    problems = []
    try:
        manifest = load_generation(path, expected_manifest)
    except (ValueError, KeyError, OSError) as error:
        return {'generation': generation, 'ok': False, 'problems': [str(error)]}
    connection = connect_ro(path / DATABASE)
    try:
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            problems.append('sqlite integrity_check failed')
        for table, count in manifest['counts'].items():
            found = connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            if found != count:
                problems.append(f'{table}: {found} rows, manifest says {count}')
        actual = content_digests(runtime_content(connection))
        if actual != manifest['content_sha256']:
            problems.append('content differs from the digests recorded at build time')
    finally:
        connection.close()
    research = research_comparison(manifest, pipeline_root)
    if research == 'mismatch':
        problems.append('the research run this pack names has a different database')
    elif research is not None and research != actual:
        problems.append('content differs from the research run: '
                        + ', '.join(sorted(k for k in research if research[k] != actual.get(k))))
    return {'generation': generation, 'ok': not problems, 'problems': problems,
            'compared_with_research': research is not None and research != 'mismatch'}


def activate(generation, runtime_root=None, pipeline_root=None):
    root = Path(runtime_root or RUNTIME)
    result = verify(generation, root, pipeline_root)
    if not result['ok']:
        raise ValueError(f'Arena runtime {generation} failed verification: {result["problems"]}')
    path = generation_path(generation, root)
    manifest = read(path / 'manifest.json')
    pointer = root / 'current.json'
    previous = read(pointer).get('generation') if pointer.exists() else None
    atomic_json(pointer, {'generation': generation, 'manifest_sha256': file_digest(path / 'manifest.json'),
                          'research_run': manifest['research_run'], 'activated_at': now(),
                          'previous_generation': previous})
    return {'generation': generation, 'previous_generation': previous}


def status(runtime_root=None):
    root = Path(runtime_root or RUNTIME)
    pointer = root / 'current.json'
    runs = sorted(p.name for p in (root / 'runs').glob('*') if p.is_dir() and GENERATION.fullmatch(p.name)) \
        if (root / 'runs').exists() else []
    return {'current': read(pointer) if pointer.exists() else None, 'generations': runs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    commands = parser.add_subparsers(dest='command', required=True)
    b = commands.add_parser('build')
    b.add_argument('--run')
    v = commands.add_parser('verify')
    v.add_argument('--generation')
    a = commands.add_parser('activate')
    a.add_argument('generation')
    commands.add_parser('status')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            manifest = build(args.run)
            print(dumps({k: manifest[k] for k in ('generation', 'research_run', 'counts', 'database_bytes')}))
        elif args.command == 'verify':
            result = verify(args.generation)
            print(dumps(result))
            return 0 if result['ok'] else 1
        elif args.command == 'activate':
            print(dumps(activate(args.generation)))
        else:
            print(dumps(status()))
    except (FileNotFoundError, FileExistsError, ValueError, KeyError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
