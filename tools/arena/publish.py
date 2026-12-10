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
                                        SCHEMA_VERSION)

RUNTIME = ROOT / 'data' / 'runtime-arena'
KEEP_DAYS = 14
MAX_ROWS_DROP = .10
MAX_AUGMENT_DROP = .10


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
    finally:
        connection.close()
    return {'generation': manifest['generation'], 'created_at': channel.created(manifest),
            'content': manifest.get('content_sha256'), 'rows': rows,
            'champions': {s: sorted(c) for s, c in champions.items()}, 'augments': augments,
            'patches': manifest.get('research_patches') or {}}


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


def gates(candidate, previous, first=False):
    missing = [s for s in SOURCES if not candidate['rows'].get(s)]
    result = [check('sources_present', not missing, {'missing': missing})]
    if previous is None:
        result.append(check('first_publication', first,
                            'no published pack to compare with' if first else
                            'no published Arena pack found; use --first only for the very first publication'))
        return result
    result.append(check('newer_than_published',
                        channel.moment(candidate['created_at']) > channel.moment(previous['created_at']),
                        {'candidate': candidate['created_at'], 'published': previous['created_at']}))
    old_patch, new_patch = newest_patch(previous['patches']), newest_patch(candidate['patches'])
    for source, before in sorted(previous['rows'].items()):
        after = candidate['rows'].get(source, 0)
        lost = sorted(set(previous['champions'].get(source, [])) - set(candidate['champions'].get(source, [])))
        # A source that moved to a newer patch restarts its samples (OP.GG lists only champions
        # with games in the version): fewer rows or champions then is expected, not a loss.
        # Recorded in the report; a source that vanished still fails ('sources_present').
        moved = (old_patch.get(source) is not None and new_patch.get(source) is not None
                 and new_patch[source] > old_patch[source])
        detail = {'published': before, 'candidate': after, **({'relaxed': 'source patch advanced'} if moved else {})}
        result.append(check(f'source_rows:{source}', moved or within(before - after, before, MAX_ROWS_DROP), detail))
        result.append(check(f'no_champion_lost:{source}', moved or not lost,
                            {'lost': lost, **({'relaxed': 'source patch advanced'} if moved else {})}))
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
    return result


def index_entry(manifest, zip_path):
    return {'generation': manifest['generation'], 'runtime_schema': SCHEMA_VERSION,
            'created_at': channel.created(manifest), 'url': channel.asset_url(manifest['generation']),
            'sha256': file_digest(zip_path), 'bytes': Path(zip_path).stat().st_size,
            'manifest_sha256': manifest['manifest_sha256']}


def merged_index(old, entry, now):
    # Retention counts from each pack's research date, as an instant (same rule as the app).
    cutoff = now - timedelta(days=KEEP_DAYS)
    packs = [p for p in (old or {}).get('packs', [])
             if isinstance(p, dict) and p.get('generation') != entry['generation']
             and channel.moment(p.get('created_at')) >= cutoff]
    packs = sorted([entry, *packs], key=lambda p: channel.moment(p['created_at']), reverse=True)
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


def previous_pack(index, folder, fetcher):
    packs = [p for p in (index or {}).get('packs', [])
             if isinstance(p, dict) and p.get('runtime_schema') == SCHEMA_VERSION]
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
        work=None):
    fetcher = fetcher or default_fetch
    folder = generation_folder(generation, runtime_root)
    manifest = load_generation(folder, verify_database=True)
    manifest['manifest_sha256'] = file_digest(folder / 'manifest.json')
    downloads = Path(work or Path(runtime_root) / 'downloads')
    zip_path = channel.zip_generation(folder, downloads / f'arena-data-{manifest["generation"]}.zip')
    report = {'generation': manifest['generation'], 'zip': str(zip_path), 'published': False}
    with tempfile.TemporaryDirectory() as scratch:
        # The zip, not the folder, is what ships: verify it the way the app does.
        _, packed = open_zip(zip_path.read_bytes(), Path(scratch) / 'candidate', manifest['manifest_sha256'])
        candidate = summary(folder, packed)
        index = published_index(fetcher)
        previous = previous_pack(index, Path(scratch) / 'previous', fetcher)
    report['candidate'] = {k: candidate[k] for k in ('created_at', 'rows', 'patches')}
    report['previous'] = previous and {k: previous[k] for k in ('generation', 'created_at', 'rows', 'patches')}
    report['checks'] = gates(candidate, previous, first)
    report['ok'] = all(c['ok'] for c in report['checks'])
    report['unchanged'] = bool(previous and previous['content'] == candidate['content'])
    if not (publish and report['ok']) or report['unchanged']:
        return report
    github = github or github_client()
    entry = index_entry(manifest, zip_path)
    new_index = merged_index(index, entry, now or datetime.now(timezone.utc))
    # The pack goes up before the index that names it, so the app never sees a dangling entry.
    github.upload(github.release(), zip_path, zip_path.name, 'application/zip')
    with tempfile.TemporaryDirectory() as scratch:
        index_path = Path(scratch) / channel.INDEX_NAME
        index_path.write_text(json.dumps(new_index, ensure_ascii=False, indent=2), encoding='utf-8')
        github.upload(github.release(), index_path, channel.INDEX_NAME, 'application/json')
    report['removed'] = github.prune(github.release(), {f'arena-data-{p["generation"]}.zip' for p in new_index['packs']})
    report['published'] = True
    report['index'] = new_index
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--generation', help='Arena runtime generation (default: the active one)')
    parser.add_argument('--runtime', type=Path, default=RUNTIME)
    parser.add_argument('--publish', action='store_true', help='Upload when every check passes')
    parser.add_argument('--first', action='store_true', help='Very first publication only')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    report = run(args.generation, args.runtime, args.publish, first=args.first)
    path = args.report or ROOT / 'data/local/arena-publish' / f'{report["generation"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    for item in report['checks']:
        print(('ok   ' if item['ok'] else 'FAIL ') + item['check'], flush=True)
    state = 'published' if report['published'] else 'unchanged' if report['unchanged'] else 'not published'
    print(f'{state} {report["generation"]} (report: {path})')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
