"""Part 0 probe: can a cloud runner reach every data source the daily job would use?

Makes a handful of the same requests the collectors make (same URLs, headers and pacing),
saves no response bodies and publishes nothing. HTTP 403/429 or a changed format is
recorded as a finding; it is never retried or worked around. The ARAMGG credential, when
given, is read from stdin only, sent only in the Authorization header to its API and
never printed or written.
"""
import argparse
import importlib
import json
import platform
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'tools/data'))

AGENT = 'MayhemResearch/0.2'
PACE = 1.25          # Same spacing as the collectors (1.2-1.25 s between requests).
SAMPLE = (11, 'masteryi')
ARAMGG = 'https://data.dtodo.cn/api/v1/en/'

# Requests a full daily collection makes per source; the estimate is their sum times PACE
# (pacing dominates: measured latencies are a few hundred ms). A source the probe could not
# reach still counts, since the daily job would try it.
CHAMPIONS = 173
FULL_REQUESTS = {'aramkit': CHAMPIONS+5, 'blitz': CHAMPIONS+1, 'opgg': 2*CHAMPIONS+2,
                 'arammayhem': 2*CHAMPIONS+40, 'lemonnation': 66, 'aramgg': CHAMPIONS+6,
                 'riot': 2, 'ddragon': 3}

MODULES = ['mayhem_data.pipeline', 'mayhem_data.fetch', 'mayhem_data.adapters', 'mayhem_data.validation',
           'mayhem_data.aramgg', 'mayhem_data.query', 'patches', 'refresh_item_references',
           'collect_aramkit_conditionals', 'derive_patch_candidate', 'sync_arammayhem',
           'tools.release.data_pack', 'tools.items.static_sets', 'tools.items.classification_cli']


class Probe:
    def __init__(self, secret=None):
        self.last = 0
        self.results = []
        self.secret = secret.encode() if secret else None

    def request(self, source, url, check, data=None, headers=None):
        time.sleep(max(0, PACE-(time.monotonic()-self.last)))
        self.last = time.monotonic()
        row = {'source': source, 'url': url, 'method': 'POST' if data else 'GET'}
        started = time.monotonic()
        try:
            request = Request(url, data=data, headers={'User-Agent': AGENT, 'Accept-Encoding': 'identity',
                                                       **(headers or {})})
            with urlopen(request, timeout=45) as response:
                payload = response.read()
                row.update(status=response.status, bytes=len(payload),
                           content_type=response.headers.get('Content-Type'),
                           credits={h: response.headers.get(h) for h in
                                    ('x-credits-cost', 'x-credits-remaining', 'x-credits-daily')
                                    if response.headers.get(h) is not None} or None)
        except HTTPError as error:
            row.update(status=error.code, outcome='blocked' if error.code in (401, 403, 429) else 'http_error')
            payload = None
        except (URLError, TimeoutError, OSError) as error:
            row.update(status=None, outcome='network_error', detail=type(error).__name__)
            payload = None
        row['ms'] = round((time.monotonic()-started)*1000)
        # Raw bytes of every response, before any format check, so an echo in a page that
        # is not JSON stops the probe too. HTTP error bodies are never read.
        if payload is not None and self.secret and self.secret in payload:
            raise SystemExit('Credential reflected in a response; stopping without saving anything.')
        if payload is not None:
            try:
                detail = check(payload)
                row.update(outcome='ok', **({'detail': detail} if detail else {}))
            except Exception as error:  # A changed format is a finding, not a crash.
                row.update(outcome='format_changed', detail=f'{type(error).__name__}: {error}'[:200])
        self.results.append(row)
        print(f"{source:11} {row['outcome']:15} {row['status']} {row['ms']:>6} ms  {url}", flush=True)
        return payload if row['outcome'] == 'ok' else None


def as_json(payload):
    json.loads(payload)  # Only the format is checked; no response body goes into the report.


def has(*markers):
    def check(payload):
        text = payload.decode('utf-8', 'replace')
        missing = [m for m in markers if m not in text]
        if missing:
            raise ValueError('missing '+', '.join(missing))
    return check


def probe_sources(probe, key=None):
    cid, slug = SAMPLE
    probe.request('riot', 'https://www.leagueoflegends.com/pt-br/news/tags/patch-notes/', has('patch'))
    probe.request('ddragon', 'https://ddragon.leagueoflegends.com/api/versions.json',
                  lambda p: {'latest': json.loads(p)[0]})

    home = probe.request('aramkit', 'https://aramkit.com/en-US', lambda p: None)
    release = None
    if home:
        match = re.search(r'version:"([\d.]+)",dataPath:"(data/[\w.\-]+)",resourcePath:"(resources/[\w.\-]+)"',
                          home.decode('utf-8', 'replace'))
        if match:
            release = match.groups()
        else:
            probe.results[-1].update(outcome='format_changed', detail='release config literal not found')
    if release:
        probe.results[-1]['detail'] = {'patch': release[0], 'data_path': release[1]}
        base = f'https://data.aramkit.com/{release[1]}/stats/all/'
        probe.request('aramkit', f'https://data.aramkit.com/{release[2]}/en-US/resources/champions.json', as_json)
        probe.request('aramkit', base+'augment-rankings.json', as_json)
        probe.request('aramkit', base+f'champion-details/{cid}.json', as_json)

    sample = probe.request('blitz', f'https://data.v2.iesdev.com/api/v1/query_objects/prod/lol/aram_mayhem_champion?champion_id={cid}',
                           lambda p: {'patch': json.loads(p)['data'][0]['patch']})
    if sample:
        patch = json.loads(sample)['data'][0]['patch']
        probe.request('blitz', f'https://utils.iesdev.com/static/json/lol/mayham/{patch}/augments_en_us', as_json)

    probe.request('opgg', f'https://lol-api-champion.op.gg/api/contents/stats/champions/{cid}/aram-augments', as_json)
    probe.request('opgg', 'https://lol-api-champion.op.gg/api/meta/aram-augments?hl=pt_BR', as_json)
    probe.request('opgg', f'https://op.gg/lol/modes/aram-mayhem/{slug}/items', has('<html'))

    probe.request('arammayhem', 'https://arammayhem.com/data/v1/index.json', lambda p: {'release': json.loads(p).get('releaseId')})
    probe.request('arammayhem', 'https://arammayhem.com/data/v1/latest/items.json', as_json)
    probe.request('arammayhem', f'https://arammayhem.com/build/{slug}/', has('<html'))
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                       'params': {'protocolVersion': '2025-03-26', 'capabilities': {},
                                  'clientInfo': {'name': 'mayhem-local-data', 'version': '1'}}}).encode()
    probe.request('arammayhem', 'https://arammayhem.com/mcp', has('jsonrpc'), data=body,
                  headers={'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'})

    probe.request('lemonnation', 'https://lemonnation.gg/builds/ashe?build=build-1', has('<html'))

    config = probe.request('aramgg', ARAMGG+'config.json',
                           lambda p: {k: json.loads(p).get(k) for k in ('dataVersion', 'gamePatch')})
    if key and config:
        probe.request('aramgg', ARAMGG+f'data/champion-augments/{cid}.json', as_json,
                      headers={'Authorization': 'Bearer '+key})


def linux_imports():
    failures = {}
    for name in MODULES:
        try:
            importlib.import_module(name)
        except Exception as error:
            failures[name] = f'{type(error).__name__}: {error}'[:200]
    return {'checked': len(MODULES), 'failures': failures}


def summarize(results):
    sources = {}
    for row in results:
        sources.setdefault(row['source'], []).append(row['outcome'])
    verdict = {s: 'ok' if all(o == 'ok' for o in outs) else
               'blocked' if 'blocked' in outs else 'failed' for s, outs in sources.items()}
    seconds = sum(FULL_REQUESTS.get(s, 0)*PACE for s in sources)
    return verdict, round(seconds/60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--aramgg-key-stdin', action='store_true')
    args = parser.parse_args()
    key = None
    if args.aramgg_key_stdin:
        key = sys.stdin.readline().strip()
        if not re.fullmatch(r'hx_live_[a-fA-F0-9]+', key):
            raise SystemExit('ARAMGG credential on stdin has an unexpected format; nothing was displayed.')
    probe = Probe(key)
    started = datetime.now(timezone.utc)
    probe_sources(probe, key)
    verdict, minutes = summarize(probe.results)
    report = {'started_at': started.isoformat(), 'platform': platform.platform(),
              'python': platform.python_version(), 'aramgg_credited_request': bool(key),
              'sources': verdict, 'estimated_full_collection_minutes': minutes,
              'imports': linux_imports(), 'requests': probe.results}
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'sources': verdict, 'estimated_full_collection_minutes': minutes,
                      'import_failures': report['imports']['failures']}, indent=2), flush=True)
    return 0 if all(v == 'ok' for v in verdict.values()) and not report['imports']['failures'] else 1


if __name__ == '__main__':
    sys.exit(main())
