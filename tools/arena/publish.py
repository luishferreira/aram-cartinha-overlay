"""Publish an Arena runtime generation to the app (Arena data channel, server side).

Dry run by default: zips the generation, verifies it like the app will, compares it with the
pack the app currently receives (the published Arena index) and reports every check. Only
`--publish` uploads, to this repository's fixed `arena-data-latest` release: the pack zip
first, then `arena-data-index.json` naming it, then removal of packs older than the
retention. Separate from the Mayhem channel (tools/release/publish_data.py, `data-latest`):
nothing here reads or writes Mayhem data. A failed check never publishes.

Checks catch what an automatic run must not ship: a pack that is not newer, a source that
vanished, lost champions or lost many rows, cards that disappeared, a source patch going
back in time. A pack whose content equals the published one is not published (nothing new).

The same research goes out as two packs in one index update: schema 1 (cards only, for apps
released before items) and schema 2 (cards + items). Each is compared with the newest published
pack of its own schema; a schema 2 pack with no schema 2 published yet is compared on cards with
the schema 1 pack, and its item gates are skipped once (recorded as `first_items`). Packs that
pass are published even if the other fails; the report is ok only when all pass.

A source can restart its samples without changing patch (Blitz on 12/12/2026: same 16.24, a
third of the games). `--accept-drop <source>` accepts the row and champion drop of that source
for one manual run, recorded in the check; presence, catalog and patch checks still hold.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import urllib.error

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.arena import channel  # noqa: E402
from tools.arena.runtime_reader import (DATABASE, connect_ro, file_digest, load_generation,  # noqa: E402
                                        SCHEMA_VERSIONS)

RUNTIME = ROOT / 'data' / 'runtime-arena'
KEEP_DAYS = 14
MAX_ROWS_DROP = .10
MAX_AUGMENT_DROP = .10
MAX_ITEMS_OUTSIDE_CATALOG = .10


def within(lost, total, limit):
    return lost * 100 <= round(limit * 100) * total


def check(name, ok, detail):
    return {'check': name, 'ok': bool(ok), 'detail': detail}


def summary(directory, manifest):
    """What the gates compare, read from the pack itself (not from its manifest's claims)."""
    connection = connect_ro(Path(directory) / DATABASE)
    try:
        rows = dict(connection.execute(
            'SELECT s.source, COUNT(*) FROM augment_values v JOIN metrics m USING (metric_key) '
            'JOIN sources s USING (source_key) GROUP BY s.source').fetchall())
        champions = {}
        for source, champion in connection.execute(
                'SELECT DISTINCT s.source, c.champion_id FROM augment_values v JOIN metrics m USING (metric_key) '
                'JOIN sources s USING (source_key) JOIN champions c USING (champion_key)'):
            champions.setdefault(source, []).append(champion)
        augments = [r[0] for r in connection.execute(
            "SELECT augment_id FROM augments WHERE augment_id LIKE 'arena-augment:game:%' ORDER BY augment_id")]
        items = item_summary(connection) if manifest.get('schema_version', 1) >= 2 else None
    finally:
        connection.close()
    return {'generation': manifest['generation'], 'created_at': channel.created(manifest),
            'schema': manifest.get('schema_version', 1),
            'content': manifest.get('content_sha256'), 'rows': rows,
            'champions': {s: sorted(c) for s, c in champions.items()}, 'augments': augments,
            'patches': manifest.get('research_patches') or {}, 'items': items}


def item_summary(connection):
    rows = dict(connection.execute(
        'SELECT s.source, COUNT(*) FROM item_values v JOIN item_entries e USING (entry_key) '
        'JOIN sources s ON s.source_key = e.source_key GROUP BY s.source').fetchall())
    champions, listed, outside = {}, {}, {}
    for source, champion in connection.execute(
            'SELECT DISTINCT s.source, c.champion_id FROM item_entries e JOIN sources s ON s.source_key = e.source_key '
            'JOIN champions c ON c.champion_key = e.champion_key'):
        champions.setdefault(source, []).append(champion)
    for source, item in connection.execute(
            'SELECT DISTINCT s.source, i.item_id FROM item_entry_items m JOIN item_entries e USING (entry_key) '
            'JOIN sources s ON s.source_key = e.source_key JOIN items i ON i.item_key = m.item_key'):
        listed[source] = listed.get(source, 0) + 1
        if not item.startswith('item:game:'):
            outside[source] = outside.get(source, 0) + 1
    return {'rows': rows, 'champions': {s: sorted(c) for s, c in champions.items()},
            'distinct': listed, 'outside_catalog': outside}


def newest_patch(patches):
    """Highest patch per source as a tuple, or None when unknown."""
    out = {}
    for source, by_patch in (patches or {}).items():
        keys = []
        for patch in by_patch or {}:
            if re.fullmatch(r'\d+\.\d+', str(patch)):
                keys.append(tuple(int(p) for p in str(patch).split('.')))
        out[source] = max(keys) if keys else None
    return out


SOURCES = ('opgg', 'blitz', 'arenasweats')


def gates(candidate, previous, first=False, accept_drop=()):
    missing = [s for s in SOURCES if not candidate['rows'].get(s)]
    result = [check('sources_present', not missing, {'missing': missing})]
    if previous is None:
        result.append(check('first_publication', first,
                            'no published pack to compare with' if first else
                            'no published Arena pack found; use --first only for the very first publication'))
        # Item presence and catalog gates compare nothing, so they hold on the very first publication too.
        return result + item_gates(candidate, None, first=first)
    # Newer research, or the same research in a richer schema (the first schema 2 next to schema 1).
    result.append(check('newer_than_published',
                        channel.rank(candidate, candidate.get('schema', 1))
                        > channel.rank(previous, previous.get('schema', 1)),
                        {'candidate': candidate['created_at'], 'published': previous['created_at'],
                         'candidate_schema': candidate.get('schema', 1), 'published_schema': previous.get('schema', 1)}))
    old_patch, new_patch = newest_patch(previous['patches']), newest_patch(candidate['patches'])
    for source, before in sorted(previous['rows'].items()):
        after = candidate['rows'].get(source, 0)
        lost = sorted(set(previous['champions'].get(source, [])) - set(candidate['champions'].get(source, [])))
        # A source that moved to a newer patch restarts its samples (OP.GG lists only champions
        # with games in the version): fewer rows or champions then is expected, not a loss.
        # Recorded in the report; a source that vanished still fails ('sources_present').
        result.append(drop_check(f'source_rows:{source}', within(before - after, before, MAX_ROWS_DROP),
                                 {'published': before, 'candidate': after}, source, old_patch, new_patch, accept_drop))
        result.append(drop_check(f'no_champion_lost:{source}', not lost, {'lost': lost},
                                 source, old_patch, new_patch, accept_drop))
    gone = sorted(set(previous['augments']) - set(candidate['augments']))
    # Absence from a source does not prove a card was removed; a large drop blocks for review.
    result.append(check('augments_not_dropping', within(len(gone), len(previous['augments']), MAX_AUGMENT_DROP),
                        {'missing': gone, 'published': len(previous['augments'])}))
    before, after = old_patch, new_patch
    for source in sorted(before):
        ok = before[source] is None or after.get(source) is None or after[source] >= before[source]
        result.append(check(f'source_not_older:{source}', ok,
                            {'published': before[source] and '.'.join(map(str, before[source])),
                             'candidate': after.get(source) and '.'.join(map(str, after[source]))}))
    return result + item_gates(candidate, previous, old_patch, new_patch, first, accept_drop)


def patch_advanced(old, new):
    """A newer patch in the same numbering: same major and a higher minor, or the next major (a
    season turn). Any other jump (16.xx -> 26.xx) is not proof of a new patch."""
    if old is None or new is None:
        return False
    return (new[0] == old[0] and new[1] > old[1]) or new[0] == old[0]+1


def drop_check(name, ok, detail, source, old_patch, new_patch, accept_drop):
    """A drop of this source is expected when its patch advanced (always recorded), or accepted by a
    manual --accept-drop (recorded only when the check would have failed without it)."""
    if patch_advanced(old_patch.get(source), new_patch.get(source)):
        return check(name, True, {**detail, 'relaxed': 'source patch advanced'})
    if not ok and source in accept_drop:
        return check(name, True, {**detail, 'relaxed': 'drop accepted (--accept-drop)'})
    return check(name, ok, detail)

def item_gates(candidate, previous, old_patch=None, new_patch=None, first=False, accept_drop=()):
    """Item gates of a schema 2 pack; none for a cards-only pack."""
    items = candidate.get('items')
    if items is None:
        return []
    missing = [s for s in SOURCES if not items['rows'].get(s)]
    result = [check('item_sources_present', not missing, {'missing': missing})]
    for source in SOURCES:
        total, outside = items['distinct'].get(source, 0), items['outside_catalog'].get(source, 0)
        result.append(check(f'items_in_catalog:{source}', within(outside, total, MAX_ITEMS_OUTSIDE_CATALOG),
                            {'items': total, 'outside_catalog': outside}))
    published = (previous or {}).get('items')
    if published is None:
        # No schema 2 pack to compare with: either the very first one or the last one left the index
        # (retention). Skipping the comparison needs the same explicit --first, never silently.
        result.append(check('first_items', first,
                            'no published pack with items to compare with; comparison skipped (--first)' if first
                            else 'no published pack with items to compare with; use --first to publish items '
                                 'without comparison'))
        return result
    old_patch, new_patch = old_patch or {}, new_patch or {}
    for source, before in sorted(published['rows'].items()):
        after = items['rows'].get(source, 0)
        lost = sorted(set(published['champions'].get(source, [])) - set(items['champions'].get(source, [])))
        result.append(drop_check(f'item_rows:{source}', within(before - after, before, MAX_ROWS_DROP),
                                 {'published': before, 'candidate': after}, source, old_patch, new_patch, accept_drop))
        result.append(drop_check(f'no_champion_lost_items:{source}', not lost, {'lost': lost},
                                 source, old_patch, new_patch, accept_drop))
    return result


def index_entry(manifest, zip_path):
    return {'generation': manifest['generation'], 'runtime_schema': manifest['schema_version'],
            'created_at': channel.created(manifest), 'url': channel.asset_url(manifest['generation']),
            'sha256': file_digest(zip_path), 'bytes': Path(zip_path).stat().st_size,
            'manifest_sha256': manifest['manifest_sha256']}


def merged_index(old, entry, now):
    # Retention counts from each pack's research date, as an instant (same rule as the app).
    entries = entry if isinstance(entry, list) else [entry]
    new = {e['generation'] for e in entries}
    cutoff = now - timedelta(days=KEEP_DAYS)
    packs = [p for p in (old or {}).get('packs', [])
             if isinstance(p, dict) and p.get('generation') not in new
             and channel.moment(p.get('created_at')) >= cutoff]
    packs = sorted([*entries, *packs], key=channel.rank, reverse=True)
    return {'schema_version': 1, 'kind': channel.INDEX_KIND, 'published_at': now.isoformat(), 'packs': packs}


def default_fetch(url, limit):
    from tools.launcher.updates import fetch
    return fetch(url, limit)


def published_index(fetcher):
    try:
        return json.loads(fetcher(channel.index_url(), channel.INDEX_LIMIT))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def open_zip(payload, folder, manifest_sha256):
    """Unpack and verify a pack zip exactly as the app does."""
    target = Path(folder) / 'pack'
    channel.extract(payload, target)
    manifest = json.loads((target / 'manifest.json').read_text('utf-8'))
    # load_generation insists on the folder being named after the generation.
    named = Path(folder) / manifest['generation']
    target.rename(named)
    manifest = load_generation(named, manifest_sha256, verify_database=True)
    manifest['manifest_sha256'] = file_digest(named / 'manifest.json')
    return named, manifest


def previous_pack(index, folder, fetcher, schema=1):
    """The newest published pack of this schema; for a schema with none yet, the newest older-schema
    pack (its cards are compared, its missing items mark the first publication with items)."""
    packs = [p for p in (index or {}).get('packs', [])
             if isinstance(p, dict) and p.get('runtime_schema') in SCHEMA_VERSIONS]
    same = [p for p in packs if p.get('runtime_schema') == schema]
    packs = same or [p for p in packs if p.get('runtime_schema') < schema]
    if not packs:
        return None
    entry = max(packs, key=lambda p: channel.moment(p.get('created_at')))
    payload = fetcher(entry['url'], channel.PACK_LIMIT)
    if hashlib.sha256(payload).hexdigest() != entry['sha256']:
        raise ValueError('Published Arena pack does not match its index')
    directory, manifest = open_zip(payload, folder, entry['manifest_sha256'])
    return summary(directory, manifest)


def github_client():
    from tools.release.publish_data import GitHub

    class ArenaRelease(GitHub):
        def release(self):
            try:
                return self.call('GET', f'{self.api}/releases/tags/{channel.TAG}')
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
            body = {'tag_name': channel.TAG, 'name': 'Dados de Arena do app (atualização diária)',
                    'prerelease': True,
                    'body': 'Pacotes de dados da Arena baixados automaticamente pelo app. '
                            'Não é uma versão do app; não precisa baixar nada daqui.'}
            return self.call('POST', f'{self.api}/releases', json.dumps(body).encode())

        def prune(self, release, keep):
            removed = []
            for asset in self.call('GET', f'{self.api}/releases/{release["id"]}/assets?per_page=100'):
                if re.fullmatch(r'arena-data-[0-9a-f]{24}\.zip', asset['name']) and asset['name'] not in keep:
                    self.call('DELETE', f'{self.api}/releases/assets/{asset["id"]}')
                    removed.append(asset['name'])
            return removed

    return ArenaRelease()


def generation_folder(generation, runtime_root):
    root = Path(runtime_root)
    if generation is None:
        generation = json.loads((root / 'current.json').read_text('utf-8'))['generation']
    if not channel.GENERATION.fullmatch(str(generation)):
        raise ValueError(f'Not an Arena runtime generation: {generation!r}')
    return root / 'runs' / generation


def run(generation=None, runtime_root=RUNTIME, publish=False, fetcher=None, github=None, now=None, first=False,
        work=None, accept_drop=()):
    """Check and publish one generation or a list (the schema 1 and 2 packs of one research run)."""
    fetcher = fetcher or default_fetch
    generations = generation if isinstance(generation, (list, tuple)) else [generation]
    downloads = Path(work or Path(runtime_root) / 'downloads')
    packs = []
    with tempfile.TemporaryDirectory() as scratch:
        index = published_index(fetcher)
        previous_by_schema = {}
        for number, name in enumerate(generations):
            folder = generation_folder(name, runtime_root)
            manifest = load_generation(folder, verify_database=True)
            manifest['manifest_sha256'] = file_digest(folder / 'manifest.json')
            zip_path = channel.zip_generation(folder, downloads / f'arena-data-{manifest["generation"]}.zip')
            # The zip, not the folder, is what ships: verify it the way the app does.
            _, packed = open_zip(zip_path.read_bytes(), Path(scratch) / f'candidate-{number}', manifest['manifest_sha256'])
            candidate = summary(folder, packed)
            schema = candidate['schema']
            if schema not in previous_by_schema:
                previous_by_schema[schema] = previous_pack(index, Path(scratch) / f'previous-{schema}', fetcher, schema)
            previous = previous_by_schema[schema]
            checks = gates(candidate, previous, first, accept_drop)
            packs.append({'generation': manifest['generation'], 'schema': schema, 'zip': str(zip_path),
                          'manifest': manifest, 'zip_path': zip_path,
                          'candidate': {k: candidate[k] for k in ('created_at', 'rows', 'patches')},
                          'previous': previous and {k: previous[k] for k in ('generation', 'created_at', 'rows', 'patches')},
                          'checks': checks, 'ok': all(c['ok'] for c in checks),
                          'unchanged': bool(previous and previous['schema'] == schema
                                            and previous['content'] == candidate['content'])})
    report = {'generation': packs[-1]['generation'], 'generations': [p['generation'] for p in packs],
              'zip': packs[-1]['zip'], 'published': False,
              'candidate': packs[-1]['candidate'], 'previous': packs[-1]['previous'],
              'checks': [{**c, 'pack': p['generation'], 'schema': p['schema']} for p in packs for c in p['checks']],
              'ok': all(p['ok'] for p in packs), 'unchanged': all(p['unchanged'] for p in packs),
              'packs': [{k: v for k, v in p.items() if k not in ('manifest', 'zip_path')} for p in packs]}
    ready = [p for p in packs if p['ok'] and not p['unchanged']]
    if not publish or not ready:
        return report
    github = github or github_client()
    entries = [index_entry(p['manifest'], p['zip_path']) for p in ready]
    new_index = merged_index(index, entries, now or datetime.now(timezone.utc))
    # Packs go up before the index that names them, so the app never sees a dangling entry; one
    # index update for all packs, so a cached index can never drop a pack published just before.
    for p in ready:
        github.upload(github.release(), p['zip_path'], p['zip_path'].name, 'application/zip')
    with tempfile.TemporaryDirectory() as scratch:
        index_path = Path(scratch) / channel.INDEX_NAME
        index_path.write_text(json.dumps(new_index, ensure_ascii=False, indent=2), encoding='utf-8')
        github.upload(github.release(), index_path, channel.INDEX_NAME, 'application/json')
    report['removed'] = github.prune(github.release(), {f'arena-data-{p["generation"]}.zip' for p in new_index['packs']})
    report['published'] = True
    report['published_generations'] = [p['generation'] for p in ready]
    report['index'] = new_index
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--generation', action='append',
                        help='Arena runtime generation; repeat for several (default: the active one)')
    parser.add_argument('--runtime', type=Path, default=RUNTIME)
    parser.add_argument('--publish', action='store_true', help='Upload when every check passes')
    parser.add_argument('--first', action='store_true', help='Very first publication only')
    parser.add_argument('--accept-drop', action='append', choices=SOURCES, default=[],
                        help='Accept a row/champion drop of this source once (manual run)')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    report = run(args.generation or None, args.runtime, args.publish, first=args.first,
                 accept_drop=tuple(args.accept_drop))
    path = args.report or ROOT / 'data/local/arena-publish' / f'{report["generation"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    for item in report['checks']:
        print(('ok   ' if item['ok'] else 'FAIL ') + f"schema {item['schema']} " + item['check'], flush=True)
    state = 'published' if report['published'] else 'unchanged' if report['unchanged'] else 'not published'
    print(f'{state} {report["generation"]} (report: {path})')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
