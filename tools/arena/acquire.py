"""Arena acquisition: raw public responses into data/arena/intake/<round>/, apart from Mayhem.

Sources (user decision, 09/12/2026): Blitz, OP.GG and ArenaSweats; the routes are listed in
docs/arena/design.md ("Aquisição"). Sources are fixed here (SOURCES) during this acquisition
phase; data/config/arena/ arrives with the Arena pipeline. Requests go one at a time with a
pause, and redirects are checked against the host allowlist before they are followed.
Responses are kept byte for byte (gzip on disk, SHA-256 of the original bytes in the
receipt); nothing is parsed into conclusions here.

A block or quota (401/403/429) stops that source at once and is never worked around. Any
other failure of a source is recorded and the next source still runs; a single champion
failing is recorded and the others continue; a source failing many champions in a row is
stopped (circuit breaker). A rerun with the same round resumes, skips responses already on
disk and keeps the history of earlier attempts in the manifest.

    python -m tools.arena.acquire --round 2026-12-09
    python -m tools.arena.acquire --round test --sources opgg --limit 3
"""
import argparse
import gzip
import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tools.data.mayhem_data.common import ROOT, atomic_json, digest, now, read
from tools.data.mayhem_data.retry import retrying

SOURCES = ('opgg', 'blitz', 'arenasweats')
HOSTS = {'lol-api-champion.op.gg', 'data.v2.iesdev.com', 'arenasweats.lol'}
INTAKE = ROOT / 'data' / 'arena' / 'intake'
USER_AGENT = 'AramCartinhaOverlay/0.1 (private, non-commercial; Arena research)'
PAUSE = 1.2          # seconds between requests
BLOCKED = {401, 403, 429}
MAX_CONSECUTIVE_ERRORS = 5
KEPT_HEADERS = ('Date', 'Content-Type', 'Last-Modified', 'ETag', 'Cache-Control', 'Age')
ROUND_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
VERSION = re.compile(r'^\d+\.\d+$')

OPGG = 'https://lol-api-champion.op.gg/api'
BLITZ = 'https://data.v2.iesdev.com/api/v1/query_objects/prod/lol/arena_champion?champion_id={cid}'
SWEATS = 'https://arenasweats.lol'
SLUG = re.compile(r'href="/pages/champions/([a-z0-9-]+)/"')
SWEATS_PATCH = re.compile(r'>Patch (\d+\.\d+)<')


class SourceBlocked(Exception):
    """The source refused access (block or quota); stop it, never retry around it."""


class SourceFailing(Exception):
    """Too many consecutive failures; stop the source instead of hammering it."""


def safe_url(url):
    parsed = urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname not in HOSTS or parsed.username or parsed.password:
        raise ValueError(f'Unexpected origin for Arena acquisition: {url}')
    return url


class AllowlistRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl)           # refuse before the redirected request is made
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_opener():
    return build_opener(AllowlistRedirects()).open


def round_workspace(round_name, root=None):
    base = Path(root or INTAKE).resolve()
    if not ROUND_NAME.match(round_name or '') or '..' in round_name:
        raise ValueError(f'Invalid round name: {round_name!r}')
    workspace = (base / round_name).resolve()
    if workspace.parent != base:
        raise ValueError(f'Round must stay inside {base}')
    return workspace


class Fetcher:
    """Polite GET with on-disk resume. Each response is stored as <name>.gz + <name>.meta.json."""

    def __init__(self, workspace, pause=PAUSE, opener=None, sleep=time.sleep):
        self.workspace = Path(workspace)
        self.pause = pause
        self.opener = opener or default_opener()
        self.sleep = sleep
        self.last = 0.0
        self.downloaded = 0
        self.reused = 0

    def paths(self, name):
        base = self.workspace / 'raw' / name
        return base.with_name(base.name + '.gz'), base.with_name(base.name + '.meta.json')

    def get(self, url, name):
        safe_url(url)
        body_path, meta_path = self.paths(name)
        if body_path.exists() and meta_path.exists():
            meta = read(meta_path)
            payload = gzip.decompress(body_path.read_bytes())
            if meta.get('url') == url and digest(payload) == meta.get('sha256'):
                self.reused += 1
                return payload, meta

        def attempt():
            self.sleep(max(0.0, self.pause - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            request = Request(url, headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'identity'})
            with self.opener(request, timeout=45) as response:
                safe_url(response.url)
                headers = {k: response.headers.get(k) for k in KEPT_HEADERS if response.headers.get(k)}
                return response.read(), {'url': url, 'final_url': response.url, 'status': response.status,
                                         'collected_at': now(), 'headers': headers}
        try:
            payload, meta = retrying(attempt, urlparse(url).hostname, sleep=self.sleep)
        except HTTPError as error:
            if error.code in BLOCKED:
                raise SourceBlocked(f'{urlparse(url).hostname} answered HTTP {error.code}') from error
            raise
        meta.update(sha256=digest(payload), bytes=len(payload))
        body_path.parent.mkdir(parents=True, exist_ok=True)
        temp = body_path.with_name(body_path.name + '.download')
        temp.write_bytes(gzip.compress(payload, mtime=0))
        temp.replace(body_path)
        atomic_json(meta_path, meta)
        self.downloaded += 1
        return payload, meta


class Tally:
    """Per-source counters with a circuit breaker on consecutive failures."""

    def __init__(self, section, limit=MAX_CONSECUTIVE_ERRORS):
        self.section, self.limit, self.streak = section, limit, 0

    def run(self, key, call):
        try:
            outcome = call()
        except (SourceBlocked, SourceFailing):
            raise
        except Exception as error:   # one champion failing never hides the others
            self.section['errors'].append({'champion': key, 'error': str(error)[:300], 'at': now()})
            self.streak += 1
            if self.streak >= self.limit:
                raise SourceFailing(f'{self.streak} consecutive failures') from error
            return
        self.streak = 0
        self.section['no_data' if outcome == 'no_data' else 'ok'] += 1


def opgg_catalog(fetch, report):
    """Catalogs of champions, augments and items (en_US/pt_BR), Arena versions and list.

    Returns (version, catalog, with_games). The item catalog gives names only; item groups
    come from what the sources publish (docs/arena/design.md, "Builds de Arena").
    """
    catalog = {}
    for locale in ('en_US', 'pt_BR'):
        payload, _ = fetch.get(f'{OPGG}/meta/champions?hl={locale}', f'opgg/meta-champions-{locale}.json')
        if locale == 'en_US':
            catalog = {int(c['id']): {'id': int(c['id']), 'key': c['key'], 'name': c['name']}
                       for c in json.loads(payload)['data']}
        fetch.get(f'{OPGG}/meta/augments?hl={locale}', f'opgg/meta-augments-{locale}.json')
        try:
            # Item names only: a failure leaves the round without items, never without cards.
            # A block (401/403/429) still stops the whole source.
            fetch.get(f'{OPGG}/meta/items?hl={locale}', f'opgg/meta-items-{locale}.json')
        except SourceBlocked:
            raise
        except Exception as error:
            report['opgg'].setdefault('item_catalog_errors', []).append(f'{locale}: {str(error)[:200]}')
    if not catalog:
        raise ValueError('OP.GG champion catalog is empty')
    payload, _ = fetch.get(f'{OPGG}/global/champions/arena/versions', 'opgg/arena-versions.json')
    versions = json.loads(payload)['data']
    if not versions or not VERSION.match(str(versions[0])):
        raise ValueError(f'Unexpected OP.GG Arena versions: {versions!r}')
    version = str(versions[0])
    payload, _ = fetch.get(f'{OPGG}/global/champions/arena?tier=all&version={version}',
                           f'opgg/arena-champions-{version}.json')
    listed = json.loads(payload)['data']
    # The list also carries champions with no Arena games in this version.
    with_games = sorted(int(row['id']) for row in listed
                        if not row.get('is_rip') and (row.get('average_stats') or {}).get('play'))
    report['opgg'].update(versions=versions, version=version, catalog=len(catalog),
                          listed=len(listed), with_games=len(with_games))
    return version, catalog, with_games


def collect_opgg(fetch, champions, version, section):
    tally = Tally(section)
    for cid in champions:
        tally.run(cid, lambda cid=cid: fetch.get(
            f'{OPGG}/global/champions/arena/{cid}?tier=all&version={version}',
            f'opgg/champion-{cid}-{version}.json'))


def collect_blitz(fetch, champions, section):
    """Asked for every champion in the catalog, not only those with OP.GG games."""
    tally, patches = Tally(section), set()
    for cid in champions:
        def one(cid=cid):
            payload, _ = fetch.get(BLITZ.format(cid=cid), f'blitz/champion-{cid}.json')
            rows = json.loads(payload).get('data') or []
            patches.update(str(row.get('patch')) for row in rows if row.get('patch'))
            return 'ok' if rows else 'no_data'
        tally.run(cid, one)
    section['patches'] = sorted(patches)


def collect_arenasweats(fetch, section, limit=None):
    payload, _ = fetch.get(f'{SWEATS}/pages/champions/', 'arenasweats/champions-index.html')
    slugs = sorted(set(SLUG.findall(payload.decode('utf-8', 'replace'))))
    if not slugs:
        raise ValueError('ArenaSweats champion index has no champion links')
    fetch.get(f'{SWEATS}/pages/augments/', 'arenasweats/augments-index.html')
    section['index_slugs'] = len(slugs)
    tally, patches, unknown = Tally(section), set(), []
    for slug in slugs[:limit] if limit else slugs:
        def one(slug=slug):
            body, _ = fetch.get(f'{SWEATS}/pages/champions/{slug}/', f'arenasweats/champion-{slug}.html')
            found = SWEATS_PATCH.findall(body.decode('utf-8', 'replace'))
            patches.update(found)
            if not found:
                unknown.append(slug)
        tally.run(slug, one)
    section['patches'] = sorted(patches)
    section['patch_not_found'] = unknown


def run(round_name, sources=SOURCES, limit=None, root=None, fetcher=None):
    workspace = round_workspace(round_name, root)
    workspace.mkdir(parents=True, exist_ok=True)
    manifest_path = workspace / 'manifest.json'
    history = []
    if manifest_path.exists():
        previous = read(manifest_path)
        history = previous.pop('previous_attempts', [])
        history.append(previous)
    fetch = fetcher or Fetcher(workspace)
    report = {'round': round_name, 'started_at': now(), 'sources': list(sources),
              **{s: {'ok': 0, 'no_data': 0, 'errors': [], 'status': 'pending'} for s in SOURCES},
              'previous_attempts': history}

    def save():
        atomic_json(manifest_path, report)

    version, catalog, with_games = None, {}, []
    needs_catalog = any(s in sources for s in ('opgg', 'blitz'))
    if needs_catalog:
        try:
            version, catalog, with_games = opgg_catalog(fetch, report)
        except SourceBlocked as error:
            report['opgg'].update(status='blocked', reason=str(error))
        except Exception as error:
            report['opgg'].update(status='failed', reason=f'catalog: {str(error)[:300]}')
        report['catalog_champions'] = sorted(catalog)
    save()
    opgg_champions = with_games[:limit] if limit else with_games
    blitz_champions = sorted(catalog)[:limit] if limit else sorted(catalog)
    steps = {'opgg': lambda: collect_opgg(fetch, opgg_champions, version, report['opgg']),
             'blitz': lambda: collect_blitz(fetch, blitz_champions, report['blitz']),
             'arenasweats': lambda: collect_arenasweats(fetch, report['arenasweats'], limit)}
    for source in SOURCES:
        section = report[source]
        if section['status'] in ('blocked', 'failed'):
            continue                       # never overwrite a recorded block or failure
        if source not in sources:
            section['status'] = 'not_requested'
            continue
        if source in ('opgg', 'blitz') and not catalog:
            section.update(status='skipped', reason='depends on the OP.GG champion catalog, which is unavailable')
            continue
        section['status'] = 'running'
        save()
        try:
            steps[source]()
            section['status'] = 'complete' if not section['errors'] else 'partial'
        except SourceBlocked as error:
            section.update(status='blocked', reason=str(error))
        except Exception as error:         # one source failing never stops the others
            section.update(status='failed', reason=str(error)[:300])
        save()
    report.update(finished_at=now(), downloaded=fetch.downloaded, reused=fetch.reused)
    save()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--round', default=time.strftime('%Y-%m-%d'))
    parser.add_argument('--sources', default=','.join(SOURCES))
    parser.add_argument('--limit', type=int)
    args = parser.parse_args(argv)
    sources = [s for s in args.sources.split(',') if s]
    unknown = set(sources) - set(SOURCES)
    if unknown:
        parser.error(f'unknown sources: {", ".join(sorted(unknown))}')
    try:
        report = run(args.round, sources, args.limit)
    except ValueError as error:
        parser.error(str(error))
    for source in SOURCES:
        section = report[source]
        print(f"{source}: {section['status']} ok={section['ok']} no_data={section['no_data']} "
              f"errors={len(section['errors'])}" + (f" ({section['reason']})" if section.get('reason') else ''))
    print(f"downloaded={report['downloaded']} reused={report['reused']}")


if __name__ == '__main__':
    main()
