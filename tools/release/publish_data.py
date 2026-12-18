"""Publish a runtime data pack to the app without an app release (part 2 of the daily data plan).

Dry run by default: verifies the pack zip, compares it with the pack the app currently
receives (the published index) and reports every check. Only `--publish` uploads, to the
fixed `data-latest` release: the pack zip first, then the index that points to it, then
removal of packs older than the retention. The app (tools/launcher/data_updates.py)
downloads from that index. A failed check never publishes; the published pack stays.

Checks catch what an automatic daily run must not ship: a pack that is not newer, lost
champions, a champion without item sets, a large drop in item sets (the ARAMKit
'filtered' redefinition took 433 paths to 324), card names missing in a locale, a source
that vanished or lost many rows, and a source older than the one already published.
A source whose own patch label advanced restarts its samples (ARAMKit 16.23 -> 16.24 took
35,744 rows to 27,122 on 16/12/2026): its row drop is then expected and recorded as
`relaxed`, as on the Arena channel. Labels are compared only within the same source.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.launcher.data_updates import INDEX_URL, INDEX_LIMIT, PACK_LIMIT, extract  # noqa: E402
from tools.launcher.updates import REPOSITORY, fetch  # noqa: E402
from tools.live.data_paths import SUPPORTED_PACK_VERSIONS, file_hash, load_pack, pack_created  # noqa: E402

TAG = 'data-latest'
API = f'https://api.github.com/repos/{REPOSITORY}'
UPLOADS = f'https://uploads.github.com/repos/{REPOSITORY}'
# First app version that reads the index; a pack in this format needs at least it.
MIN_APP_VERSION = {'overlay-data-pack-5': '0.1.0-alpha.20'}
KEEP_DAYS = 14
MAX_SET_DROP = .05
MAX_SOURCE_ROWS_DROP = .10
MAX_AUGMENT_DROP = .10
# A source on a new patch may restart small, never near empty: below this share of the published
# rows the drop still blocks (a broken collection can still record the new label).
MIN_ROWS_ON_NEW_PATCH = .25


def read_json(path):
    return json.loads(Path(path).read_text('utf8'))


def summary(directory, manifest):
    """What the checks compare, read from the verified pack files."""
    directory = Path(directory)
    sets = {}
    for value in read_json(directory/'item-sets.json')['itemSets']:
        for champion in value['associatedChampions']:
            sets[str(champion)] = sets.get(str(champion), 0)+1
    database = sqlite3.connect(f'file:{directory/"cards.sqlite3"}?mode=ro', uri=True)
    try:
        rows = dict(database.execute('select s.source,count(*) from observations o '
                                     'join snapshots s on o.snapshot_id=s.id group by s.source'))
    finally:
        database.close()
    freshness, patches = {}, {}
    for source, meta in ((manifest.get('source_metadata') or {}).get('sources') or {}).items():
        dates = [str(d).replace('-', '') for d in meta.get('stats_dates') or []]
        freshness[source] = max(dates) if dates else None
        patches[source] = newest_patch(meta.get('patches'))
    return {'generation': manifest['generation'], 'version': manifest.get('version'),
            'created_at': pack_created(manifest),
            'champions': sorted(str(c['id']) for c in read_json(directory/'champions.json')['champions']),
            'launcher_champions': sorted(read_json(directory/'launcher.json')['champions']),
            'sets': sets, 'set_total': sum(sets.values()),
            'augments_ptbr': sorted(r['id'] for r in read_json(directory/'augments-ptbr.json')['data']),
            'augments_enus': sorted(r['id'] for r in read_json(directory/'augments-enus.json')['data']),
            'source_rows': rows, 'freshness': freshness, 'patches': patches,
            'excluded': dict((manifest.get('source_metadata') or {}).get('excluded_sources') or {}),
            'stale': dict((manifest.get('source_metadata') or {}).get('stale_sources') or {})}


def within(lost, total, limit):
    # Exact limits pass (5% of 40 is 2): compared in hundredths, never as a float ratio.
    return lost*100 <= round(limit*100)*total


def newest_patch(labels):
    """Newest `major.minor` label of one source as a tuple; None when unknown."""
    keys = [tuple(int(p) for p in str(label).split('.')) for label in labels or []
            if re.fullmatch(r'\d+\.\d+', str(label))]
    return max(keys) if keys else None


def patch_advanced(old, new):
    """A newer patch in the same numbering: same major and a higher minor, or the next major (a
    season turn). Any other jump (16.xx -> 26.xx) is not proof of a new patch."""
    if old is None or new is None:
        return False
    return (new[0] == old[0] and new[1] > old[1]) or new[0] == old[0]+1


def check(name, ok, detail):
    return {'check': name, 'ok': bool(ok), 'detail': detail}


def gates(candidate, previous, first=False):
    result = [check('format', candidate['version'] in SUPPORTED_PACK_VERSIONS, candidate['version'])]
    missing_sets = [c for c in candidate['champions'] if not candidate['sets'].get(c)]
    result.append(check('champions_have_item_sets', not missing_sets, {'missing': missing_sets}))
    result.append(check('launcher_covers_champions', candidate['launcher_champions'] == candidate['champions'],
                        {'champions': len(candidate['champions']), 'launcher': len(candidate['launcher_champions'])}))
    result.append(check('augment_names_both_locales', candidate['augments_ptbr'] == candidate['augments_enus'],
                        {'pt_br': len(candidate['augments_ptbr']), 'en_us': len(candidate['augments_enus'])}))
    if previous is None:
        # A missing index may be a failed upload, not a first run: skipping every comparison
        # needs the explicit --first, never a silent 404.
        result.append(check('first_publication', first,
                            'no published pack to compare with' if first else
                            'no published pack found; use --first only for the very first publication'))
        return result
    result.append(check('newer_than_published', candidate['created_at'] > previous['created_at'],
                        {'candidate': candidate['created_at'], 'published': previous['created_at']}))
    lost = sorted(set(previous['champions'])-set(candidate['champions']))
    result.append(check('no_champion_lost', not lost, {'lost': lost}))
    lost_sets = previous['set_total']-candidate['set_total']
    drop = lost_sets/previous['set_total'] if previous['set_total'] else 0
    result.append(check('item_sets_not_dropping', within(lost_sets, previous['set_total'], MAX_SET_DROP),
                        {'published': previous['set_total'], 'candidate': candidate['set_total'],
                         'drop': round(drop, 4), 'limit': MAX_SET_DROP}))
    # Absence from a catalog does not prove a card was removed; a large drop blocks for review.
    gone = sorted(set(previous['augments_ptbr'])-set(candidate['augments_ptbr']))
    share = len(gone)/len(previous['augments_ptbr']) if previous['augments_ptbr'] else 0
    result.append(check('augments_not_dropping', within(len(gone), len(previous['augments_ptbr']), MAX_AUGMENT_DROP),
                        {'missing': gone, 'share': round(share, 4), 'limit': MAX_AUGMENT_DROP}))
    excluded = candidate.get('excluded') or {}
    for source in sorted(excluded):
        # Declared by the daily job (stale after a patch change), not a silent loss: the app
        # shows the remaining sources and the score redistributes the weight.
        result.append(check(f'source_excluded:{source}', True, excluded[source]))
    for source, detail in sorted((candidate.get('stale') or {}).items()):
        # Kept its last good data, same patch: shown in the report, never hidden.
        result.append(check(f'source_stale:{source}', True, detail))
    for source, before in sorted(previous['source_rows'].items()):
        if source in excluded:
            continue
        after = candidate['source_rows'].get(source, 0)
        loss = (before-after)/before if before else 0
        old, new = (previous.get('patches') or {}).get(source), (candidate.get('patches') or {}).get(source)
        # Unknown stays unknown: only two known labels of the same source show a new patch.
        moved = (patch_advanced(old, new)
                 and before*round(MIN_ROWS_ON_NEW_PATCH*100) <= after*100)
        result.append(check(f'source_rows:{source}', moved or within(before-after, before, MAX_SOURCE_ROWS_DROP),
                            {'published': before, 'candidate': after, 'drop': round(loss, 4),
                             **({'relaxed': 'source patch advanced'} if moved else {})}))
    for source, before in sorted(previous['freshness'].items()):
        if source in excluded:
            continue
        after = candidate['freshness'].get(source)
        # Unknown stays unknown: only two known dates can show a source going back in time.
        ok = before is None or after is None or after >= before
        result.append(check(f'source_not_older:{source}', ok, {'published': before, 'candidate': after}))
    return result


def index_entry(manifest, zip_path, url):
    return {'generation': manifest['generation'], 'pack_version': manifest['version'],
            'min_app_version': MIN_APP_VERSION[manifest['version']], 'created_at': pack_created(manifest),
            'url': url, 'sha256': file_hash(zip_path), 'bytes': Path(zip_path).stat().st_size,
            'manifest_sha256': manifest['manifest_sha256']}


def merged_index(old, entry, now):
    """The new pack plus the published ones newer than the retention, newest first."""
    cutoff = (now-timedelta(days=KEEP_DAYS)).isoformat()
    packs = [p for p in (old or {}).get('packs', [])
             if p.get('generation') != entry['generation'] and str(p.get('created_at')) >= cutoff]
    packs = sorted([entry, *packs], key=lambda p: str(p['created_at']), reverse=True)
    return {'schema_version': 1, 'kind': 'aram-cartinha-data-index', 'published_at': now.isoformat(),
            'packs': packs}


def published_index(fetcher=fetch):
    try:
        return json.loads(fetcher(INDEX_URL, INDEX_LIMIT))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def open_pack(zip_bytes, folder, manifest_sha256=None):
    target = Path(folder)/'pack'
    extract(zip_bytes, target)
    manifest = load_pack(target, manifest_sha256, verify_files=True)
    manifest['manifest_sha256'] = file_hash(target/'manifest.json')
    return target, manifest


def previous_pack(index, folder, fetcher=fetch):
    """The newest published pack in a format this tool reads, verified like the app does."""
    packs = [p for p in (index or {}).get('packs', []) if p.get('pack_version') in SUPPORTED_PACK_VERSIONS]
    if not packs:
        return None
    entry = max(packs, key=lambda p: str(p['created_at']))
    payload = fetcher(entry['url'], PACK_LIMIT)
    if hashlib.sha256(payload).hexdigest() != entry['sha256']:
        raise ValueError('Published pack does not match its index')
    directory, manifest = open_pack(payload, folder, entry['manifest_sha256'])
    return summary(directory, manifest)


class GitHub:
    """Minimal release API. The token comes from GITHUB_TOKEN (Actions) or git's credential helper."""
    def __init__(self, repository=REPOSITORY, token=None):
        self.api = f'https://api.github.com/repos/{repository}'
        self.uploads = f'https://uploads.github.com/repos/{repository}'
        token = token or os.environ.get('GITHUB_TOKEN')
        if not token:
            out = subprocess.run(['git', 'credential', 'fill'], input='protocol=https\nhost=github.com\n\n',
                                 capture_output=True, text=True, check=True).stdout
            token = dict(line.split('=', 1) for line in out.splitlines() if '=' in line)['password']
        self.headers = {'Authorization': 'Bearer '+token, 'Accept': 'application/vnd.github+json',
                        'User-Agent': 'aram-cartinha-data-publisher'}

    def call(self, method, url, data=None, content_type='application/json'):
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={**self.headers, 'Content-Type': content_type})
        with urllib.request.urlopen(request, timeout=600) as response:
            body = response.read()
            return json.loads(body) if body else None

    def release(self):
        try:
            return self.call('GET', f'{self.api}/releases/tags/{TAG}')
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
        body = {'tag_name': TAG, 'name': 'Dados do app (atualização diária)', 'prerelease': True,
                'body': 'Pacotes de dados baixados automaticamente pelo app a partir da 0.1.0-beta.1. '
                        'Não é uma versão do app; não precisa baixar nada daqui.'}
        return self.call('POST', f'{self.api}/releases', json.dumps(body).encode())

    def upload(self, release, path, name, content_type):
        """Upload under a temporary name, then swap: the old asset stays until the new one is there."""
        staging = 'next-'+name
        for asset in release.get('assets', []):
            if asset['name'] == staging:
                self.call('DELETE', f'{self.api}/releases/assets/{asset["id"]}')
        uploaded = self.call('POST', f'{self.uploads}/releases/{release["id"]}/assets?name={staging}',
                             Path(path).read_bytes(), content_type)
        for asset in release.get('assets', []):
            if asset['name'] == name:
                self.call('DELETE', f'{self.api}/releases/assets/{asset["id"]}')
        return self.call('PATCH', f'{self.api}/releases/assets/{uploaded["id"]}', json.dumps({'name': name}).encode())

    def prune(self, release, keep):
        removed = []
        for asset in self.call('GET', f'{self.api}/releases/{release["id"]}/assets?per_page=100'):
            if re.fullmatch(r'data-[0-9a-f]{24}\.zip', asset['name']) and asset['name'] not in keep:
                self.call('DELETE', f'{self.api}/releases/assets/{asset["id"]}')
                removed.append(asset['name'])
        return removed


def run(runtime, publish=False, fetcher=fetch, github=None, now=None, first=False):
    runtime = Path(runtime)
    pointer = read_json(runtime/'current.json')
    zip_path = runtime/'downloads'/f'data-{pointer["generation"]}.zip'
    report = {'generation': pointer['generation'], 'zip': str(zip_path), 'published': False}
    with tempfile.TemporaryDirectory() as scratch:
        directory, manifest = open_pack(zip_path.read_bytes(), Path(scratch)/'candidate', pointer['manifest_sha256'])
        if manifest['generation'] != pointer['generation']:
            raise ValueError('Pack zip does not match the runtime pointer')
        candidate = summary(directory, manifest)
        index = published_index(fetcher)
        previous = previous_pack(index, Path(scratch)/'previous', fetcher)
    report['candidate'] = {k: candidate[k] for k in ('generation', 'created_at', 'set_total', 'source_rows', 'freshness',
                                                     'excluded', 'stale')}
    report['previous'] = previous and {k: previous[k] for k in ('generation', 'created_at', 'set_total',
                                                                'source_rows', 'freshness')}
    report['checks'] = gates(candidate, previous, first)
    report['ok'] = all(c['ok'] for c in report['checks'])
    if not (publish and report['ok']):
        return report
    github = github or GitHub()
    release = github.release()
    url = f'https://github.com/{REPOSITORY}/releases/download/{TAG}/{zip_path.name}'
    entry = index_entry(manifest, zip_path, url)
    new_index = merged_index(index, entry, now or datetime.now(timezone.utc))
    # The pack goes up before the index that names it, so the app never sees a dangling entry.
    github.upload(release, zip_path, zip_path.name, 'application/zip')
    with tempfile.TemporaryDirectory() as scratch:
        index_path = Path(scratch)/'data-index.json'
        index_path.write_text(json.dumps(new_index, ensure_ascii=False, indent=2), encoding='utf-8')
        github.upload(github.release(), index_path, 'data-index.json', 'application/json')
    report['removed'] = github.prune(github.release(), {f'data-{p["generation"]}.zip' for p in new_index['packs']})
    report['published'] = True
    report['index'] = new_index
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--runtime', type=Path, default=ROOT/'data/runtime',
                        help='Runtime folder with current.json, runs/ and downloads/ (default: the project\'s)')
    parser.add_argument('--publish', action='store_true', help='Upload when every check passes')
    parser.add_argument('--report', type=Path, help='Where to save the JSON report')
    parser.add_argument('--first', action='store_true',
                        help='Allow publishing with nothing published to compare with (first publication only)')
    args = parser.parse_args()
    report = run(args.runtime, args.publish, first=args.first)
    path = args.report or ROOT/'data/local/data-publish'/f'{report["generation"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    for item in report['checks']:
        print(('ok   ' if item['ok'] else 'FAIL ')+item['check'], flush=True)
    print(('published ' if report['published'] else 'not published ')+report['generation']+f' (report: {path})')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
