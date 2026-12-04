"""Specification tests: publishing app data without an app release (part 2 of the daily-data plan).

Expectations come from the task specification for tools/release/publish_data.py (dry run by
default, checks over the ZIP content, comparisons against the newest published pack, publish
order zip -> index -> prune, index format accepted by the app's select_pack, token never shown,
exit code 0/1) and from the revised spec: with nothing published to compare with, the
first_publication check passes only with the explicit --first (first=True); each asset is
replaced by uploading 'next-<name>' first, then removing the old one, then renaming. Everything is offline: the network is a fake fetcher, the GitHub API is a fake
object or a mocked urlopen, tokens are synthetic and every runtime/pack/zip is synthetic and
lives in a temporary directory. The project's data/runtime and the user folder are not touched.
"""
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
import re
import urllib.error
import urllib.parse
import zipfile

from tools.launcher.data_updates import select_pack
from tools.release import publish_data


REPO = 'luishferreira/aram-cartinha-overlay'
DOWNLOAD = f'https://github.com/{REPO}/releases/download/data-latest/'
INDEX_URL_SPEC = DOWNLOAD+'data-index.json'
G_PREV = 'c1'*12
G_OLD = 'c0'*12
G_CAND = 'd1'*12
G_OTHER = 'd2'*12
PREV_CREATED = '2026-12-01T03:00:00+00:00'
CAND_CREATED = '2026-12-04T03:00:00+00:00'
NOW = datetime(2026, 12, 4, 4, 0, tzinfo=timezone.utc)
SYNTHETIC_TOKEN = 'ghp_synthetic_token_7f3a9c1e5b'
DEFAULT_ROWS = {'aramkit': 100, 'blitz': 100, 'opgg': 100}
DEFAULT_DATES = {'aramkit': ['20261120'], 'blitz': ['2026-11-20'], 'opgg': None}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def synthetic_cards_db(source_rows):
    """Minimal cards.sqlite3 with the runtime tables that hold observations per source."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'synthetic.sqlite3'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE sources(id TEXT PRIMARY KEY, family TEXT NOT NULL, metadata_json TEXT NOT NULL)')
        db.execute('CREATE TABLE snapshots(id TEXT PRIMARY KEY, source TEXT NOT NULL REFERENCES sources(id), '
                   'metadata_json TEXT NOT NULL)')
        db.execute('CREATE TABLE observations(id TEXT PRIMARY KEY,snapshot_id TEXT REFERENCES snapshots(id),'
                   'entity_id TEXT,artifact TEXT,scope TEXT NOT NULL,champion_id TEXT,stage TEXT,patch TEXT,'
                   'stats_date TEXT,context_json TEXT NOT NULL,metrics_json TEXT NOT NULL,'
                   'flags_json TEXT NOT NULL,selector TEXT)')
        for source, count in source_rows.items():
            db.execute('INSERT INTO sources VALUES (?,?,?)', (source, source, '{}'))
            snapshot = f'{source}:synthetic'
            db.execute('INSERT INTO snapshots VALUES (?,?,?)', (snapshot, source, '{}'))
            db.executemany('INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           [(f'{source}:obs:{i}', snapshot, f'augment:game:{1000+i}', None, 'champion',
                             'champion:game:1', None, '16.23', None, '{}', '{}', '{}', None)
                            for i in range(count)])
        db.commit()
        db.close()
        return path.read_bytes()


def synthetic_pack_files(generation, created_at, *, champions=range(1, 21), sets=None, launcher=None,
                         augments_ptbr=None, augments_enus=None, source_rows=None, stats_dates=None,
                         version='overlay-data-pack-5'):
    """Synthetic pack: 20 champions, 2 item sets each (40), 20 cards in both locales,
    100 observations for each of aramkit/blitz/opgg, unless overridden."""
    champions = list(champions)
    sets = {c: 2 for c in champions} if sets is None else sets
    launcher = champions if launcher is None else launcher
    augments_ptbr = list(range(1001, 1021)) if augments_ptbr is None else augments_ptbr
    augments_enus = augments_ptbr if augments_enus is None else augments_enus
    source_rows = DEFAULT_ROWS if source_rows is None else source_rows
    stats_dates = DEFAULT_DATES if stats_dates is None else stats_dates
    item_sets = [{'associatedChampions': [c], 'associatedMaps': [12], 'title': f'synthetic {c} {n}',
                  'uid': f'synthetic-{c}-{n}', 'blocks': []}
                 for c, count in sets.items() for n in range(count)]
    files = {
        'cards.sqlite3': synthetic_cards_db(source_rows),
        'champions.json': json.dumps({'meta': {}, 'champions': [
            {'id': c, 'key': f'Synthetic{c}', 'name': f'Synthetic {c}'} for c in champions]}).encode(),
        'augments-ptbr.json': json.dumps({'meta': {}, 'data': [
            {'id': a, 'name': f'Carta sintética {a}'} for a in augments_ptbr]}).encode(),
        'augments-enus.json': json.dumps({'meta': {}, 'data': [
            {'id': a, 'name': f'Synthetic card {a}'} for a in augments_enus]}).encode(),
        'item-sets.json': json.dumps({'schema_version': 1, 'itemSets': item_sets}).encode(),
        'launcher.json': json.dumps({'schema_version': 1, 'champions': {
            str(c): {'synthetic': True} for c in launcher}}).encode(),
        'champion-portraits.zip': f'synthetic portraits {generation}'.encode(),
        'build-groups.json': json.dumps({'synthetic': generation}).encode(),
    }
    sources = {}
    for source in set(source_rows) | set(stats_dates):
        meta = {'patches': ['16.23']}
        if stats_dates.get(source) is not None:
            meta['stats_dates'] = stats_dates[source]
        sources[source] = meta
    manifest = {'schema_version': 1, 'kind': 'overlay-runtime-data', 'generation': generation,
                'version': version, 'files': {n: sha(d) for n, d in files.items()},
                'champions': len(champions),
                'source_metadata': {'created_at': created_at, 'sources': sources}}
    files['manifest.json'] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    return files


def synthetic_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def synthetic_entry(generation, created_at, payload, manifest_bytes, **overrides):
    entry = {'generation': generation, 'pack_version': 'overlay-data-pack-5',
             'min_app_version': '0.1.0-alpha.20', 'created_at': created_at,
             'url': f'{DOWNLOAD}data-{generation}.zip', 'sha256': sha(payload),
             'manifest_sha256': sha(manifest_bytes), 'bytes': len(payload)}
    entry.update(overrides)
    return entry


def synthetic_index(*entries):
    return {'schema_version': 1, 'kind': 'aram-cartinha-data-index', 'packs': list(entries)}


class FakeFetcher:
    """Offline stand-in for the download function: url -> bytes; unknown url -> HTTP 404."""

    def __init__(self, responses=None):
        self.responses = dict(responses or {})
        self.calls = []

    def __call__(self, url, limit):
        self.calls.append(url)
        if url not in self.responses:
            raise urllib.error.HTTPError(url, 404, 'Not Found (synthetic)', {}, None)
        return self.responses[url]


class FakeGitHub:
    """Records release/upload/prune calls; reads uploaded files at upload time."""

    def __init__(self):
        self.events = []
        self.uploaded = {}

    def release(self):
        self.events.append(('release',))
        return {'id': 7, 'assets': []}

    def upload(self, release, path, name, content_type):
        self.uploaded[name] = Path(path).read_bytes()
        self.events.append(('upload', name))
        return {'name': name}

    def prune(self, release, keep):
        self.events.append(('prune', frozenset(keep)))
        return []

    def writes(self):
        return [e for e in self.events if e[0] in ('upload', 'prune')]


class Sandbox(unittest.TestCase):
    """Temporary runtime folder; the user folder is redirected to a temporary path too."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        user = self.base/'user'
        user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(user.resolve())})
        env.start()
        self.addCleanup(env.stop)
        env_token = mock.patch.dict(os.environ)
        env_token.start()
        self.addCleanup(env_token.stop)
        os.environ.pop('GITHUB_TOKEN', None)
        self.runtime = self.base/'runtime'
        self.github = FakeGitHub()
        self.fetcher = FakeFetcher()

    def tearDown(self):
        self.temp.cleanup()

    def write_runtime(self, files, *, pointer_generation=None, pointer_hash=None, loose_files=None):
        """current.json + runs/<g>/ (loose) + downloads/data-<g>.zip (the ZIP is `files`)."""
        generation = pointer_generation or json.loads(files['manifest.json'])['generation']
        (self.runtime/'downloads').mkdir(parents=True, exist_ok=True)
        payload = synthetic_zip(files)
        (self.runtime/'downloads'/f'data-{generation}.zip').write_bytes(payload)
        loose = self.runtime/'runs'/generation
        loose.mkdir(parents=True, exist_ok=True)
        for name, data in (loose_files or files).items():
            (loose/name).write_bytes(data)
        (self.runtime/'current.json').write_text(json.dumps({
            'generation': generation,
            'manifest_sha256': pointer_hash or sha(files['manifest.json'])}))
        return payload

    def candidate(self, **kw):
        files = synthetic_pack_files(G_CAND, CAND_CREATED, **kw)
        payload = self.write_runtime(files)
        return files, payload

    def publish_previous(self, *packs):
        """packs: (generation, created_at, kwargs) -> served index + zips; returns the index."""
        entries = []
        for generation, created_at, kw in packs:
            files = synthetic_pack_files(generation, created_at, **kw)
            payload = synthetic_zip(files)
            entry = synthetic_entry(generation, created_at, payload, files['manifest.json'])
            self.fetcher.responses[entry['url']] = payload
            entries.append(entry)
        index = synthetic_index(*entries)
        self.fetcher.responses[INDEX_URL_SPEC] = json.dumps(index).encode()
        return index

    def run_tool(self, publish=False, first=False):
        return publish_data.run(self.runtime, publish=publish, fetcher=self.fetcher,
                                github=self.github, now=NOW, first=first)

    def assert_passes(self, report):
        failed = [c for c in report['checks'] if not c['ok']]
        self.assertTrue(report['ok'], failed)
        self.assertEqual(failed, [])

    def assert_fails_and_not_published(self, report):
        self.assertFalse(report['ok'])
        self.assertTrue(any(not c['ok'] for c in report['checks']))
        self.assertFalse(report['published'])
        self.assertEqual(self.github.writes(), [])

    def assert_never_published(self, action):
        """Integrity failure: either an error or a failed report; never an upload."""
        try:
            report = action()
        except Exception:
            pass
        else:
            self.assertFalse(report['ok'])
            self.assertFalse(report['published'])
        self.assertEqual(self.github.writes(), [])


# ---------------------------------------------------------------- input: the ZIP is what counts


class TestZipIsWhatIsChecked(Sandbox):
    def test_valid_first_publication_dry_run_passes(self):
        # Positive control: synthetic pack, no published index (404), explicit first -> every check ok.
        self.candidate()
        report = self.run_tool(first=True)
        self.assert_passes(report)
        self.assertEqual(report['generation'], G_CAND)

    def test_zip_manifest_not_matching_pointer_hash_is_error_and_nothing_published(self):
        files = synthetic_pack_files(G_CAND, CAND_CREATED)
        self.write_runtime(files, pointer_hash='0'*64)
        with self.assertRaises(Exception):
            publish_data.run(self.runtime, publish=True, fetcher=self.fetcher, github=self.github, now=NOW)
        self.assertEqual(self.github.writes(), [])

    def test_zip_of_other_generation_than_pointer_is_error_and_nothing_published(self):
        # downloads/data-<G_OTHER>.zip contains the G_CAND pack; pointer names G_OTHER with the
        # manifest hash of that content -> the ZIP does not match the pointer's generation.
        files = synthetic_pack_files(G_CAND, CAND_CREATED)
        self.write_runtime(files, pointer_generation=G_OTHER)
        with self.assertRaises(Exception):
            publish_data.run(self.runtime, publish=True, fetcher=self.fetcher, github=self.github, now=NOW)
        self.assertEqual(self.github.writes(), [])

    def test_zip_with_file_not_matching_manifest_is_error_and_nothing_published(self):
        files = synthetic_pack_files(G_CAND, CAND_CREATED)
        tampered = dict(files)
        tampered['item-sets.json'] = json.dumps({'itemSets': []}).encode()
        self.write_runtime(tampered, pointer_hash=sha(files['manifest.json']))
        with self.assertRaises(Exception):
            publish_data.run(self.runtime, publish=True, fetcher=self.fetcher, github=self.github, now=NOW)
        self.assertEqual(self.github.writes(), [])

    def test_checks_use_zip_content_not_loose_folder(self):
        # Loose runs/<g>/ is valid, but the ZIP holds a pack where champion 20 has no item set.
        broken = synthetic_pack_files(G_CAND, CAND_CREATED, sets={c: 2 for c in range(1, 20)})
        valid = synthetic_pack_files(G_CAND, CAND_CREATED)
        self.write_runtime(broken, loose_files=valid)
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_broken_loose_folder_does_not_matter_when_zip_is_valid(self):
        valid = synthetic_pack_files(G_CAND, CAND_CREATED)
        garbage = {name: b'synthetic garbage' for name in valid}
        self.write_runtime(valid, loose_files=garbage)
        self.assert_passes(self.run_tool(first=True))


# ---------------------------------------------------------------- dry run vs --publish


class TestDryRunIsDefault(Sandbox):
    def test_default_mode_publishes_nothing_even_when_all_checks_pass(self):
        self.candidate()
        report = publish_data.run(self.runtime, fetcher=self.fetcher, github=self.github, now=NOW, first=True)
        self.assert_passes(report)
        self.assertFalse(report['published'])
        self.assertEqual(self.github.events, [])

    def test_dry_run_never_builds_a_github_client(self):
        # Without github injected, a dry run must not even look for a token.
        self.candidate()
        with mock.patch.object(publish_data, 'GitHub') as client:
            report = publish_data.run(self.runtime, fetcher=self.fetcher, now=NOW, first=True)
        client.assert_not_called()
        self.assertFalse(report['published'])

    def test_publish_with_failed_check_keeps_published_state(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(sets={c: 2 for c in range(1, 20)})  # champion 20 without item set
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_publish_when_all_pass_publishes(self):
        self.candidate()
        report = self.run_tool(publish=True, first=True)
        self.assertTrue(report['ok'])
        self.assertTrue(report['published'])


# ---------------------------------------------------------------- checks that always run


class TestAlwaysChecks(Sandbox):
    # No published index (404) + explicit first, so only the check under test can fail.

    def test_pack_format_not_supported_by_app_fails(self):
        # overlay-data-pack-4 still loads as a pack, but the app only reads overlay-data-pack-5.
        self.candidate(version='overlay-data-pack-4')
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_champion_without_item_set_fails(self):
        sets = {c: 2 for c in range(1, 21)}
        sets[7] = 0  # champion 7 present, zero sets
        self.candidate(sets=sets)
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_launcher_missing_a_pack_champion_fails(self):
        self.candidate(launcher=list(range(1, 20)))  # pack 1..20, launcher 1..19
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_launcher_with_champion_outside_pack_fails(self):
        self.candidate(launcher=list(range(1, 22)))  # launcher has 21, pack does not
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_card_missing_in_enus_fails(self):
        self.candidate(augments_ptbr=list(range(1001, 1021)), augments_enus=list(range(1001, 1020)))
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_card_ids_differ_between_locales_fails(self):
        # Same count (20) but one different id in each locale.
        self.candidate(augments_ptbr=list(range(1001, 1021)),
                       augments_enus=list(range(1001, 1020))+[1999])
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))


# ---------------------------------------------------------------- comparisons vs published pack


class TestFirstPublicationNeedsExplicitFirst(Sandbox):
    """Revised spec item 1: no published pack to compare with -> first_publication passes only
    with first=True (--first); otherwise the run fails, nothing is published, exit 1."""

    def first_publication_check(self, report):
        named = [c for c in report['checks'] if c['check'] == 'first_publication']
        self.assertEqual(len(named), 1, report['checks'])
        return named[0]

    def test_index_404_without_first_fails_and_publishes_nothing(self):
        self.candidate()
        report = self.run_tool(publish=True)
        self.assert_fails_and_not_published(report)
        self.assertFalse(self.first_publication_check(report)['ok'])
        self.assertIn(INDEX_URL_SPEC, self.fetcher.calls)

    def test_index_404_without_first_dry_run_also_fails(self):
        self.candidate()
        report = self.run_tool()
        self.assertFalse(report['ok'])
        self.assertFalse(self.first_publication_check(report)['ok'])

    def test_index_404_without_first_fails_only_on_first_publication(self):
        # Everything else in the synthetic pack is valid: the only failed check is first_publication.
        self.candidate()
        report = self.run_tool()
        self.assertEqual([c['check'] for c in report['checks'] if not c['ok']], ['first_publication'])

    def test_index_404_with_first_passes_and_previous_is_empty(self):
        self.candidate()
        report = self.run_tool(first=True)
        self.assert_passes(report)
        self.assertTrue(self.first_publication_check(report)['ok'])
        self.assertFalse(report['previous'])

    def test_index_404_with_first_publishes_as_before(self):
        self.candidate()
        report = self.run_tool(publish=True, first=True)
        self.assertTrue(report['ok'], report['checks'])
        self.assertTrue(report['published'])
        writes = self.github.writes()
        self.assertEqual([w[:2] if w[0] == 'upload' else ('prune',) for w in writes],
                         [('upload', f'data-{G_CAND}.zip'), ('upload', 'data-index.json'), ('prune',)])

    def serve_index(self, index):
        self.fetcher.responses[INDEX_URL_SPEC] = json.dumps(index).encode()

    def test_empty_index_without_first_fails(self):
        # Index exists but lists no pack -> nothing to compare with.
        self.serve_index(synthetic_index())
        self.candidate()
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_empty_index_with_first_passes(self):
        self.serve_index(synthetic_index())
        self.candidate()
        self.assert_passes(self.run_tool(first=True))

    def unsupported_index(self):
        # Index whose only pack is in a format the app does not read (overlay-data-pack-4).
        files = synthetic_pack_files(G_PREV, PREV_CREATED, version='overlay-data-pack-4')
        payload = synthetic_zip(files)
        entry = synthetic_entry(G_PREV, PREV_CREATED, payload, files['manifest.json'],
                                pack_version='overlay-data-pack-4')
        self.fetcher.responses[entry['url']] = payload
        self.serve_index(synthetic_index(entry))

    def test_index_without_supported_pack_without_first_fails(self):
        self.unsupported_index()
        self.candidate()
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_index_without_supported_pack_with_first_passes(self):
        self.unsupported_index()
        self.candidate()
        self.assert_passes(self.run_tool(first=True))


class TestFirstDoesNotSkipComparisons(Sandbox):
    """Revised spec item 1: with a published pack, --first changes nothing."""

    def test_first_with_published_pack_and_valid_candidate_passes(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate()
        report = self.run_tool(first=True)
        self.assert_passes(report)
        self.assertEqual(report['previous']['generation'], G_PREV)

    def test_first_does_not_skip_lost_champion(self):
        # Same setup as TestComparisons.test_lost_champion_fails, now with first=True.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        sets = {c: 2 for c in range(1, 20)}
        sets[1] = 3
        sets[2] = 3
        self.candidate(champions=range(1, 20), sets=sets)
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_first_does_not_skip_newer_check(self):
        self.publish_previous((G_PREV, '2026-12-05T00:00:00+00:00', {}))
        self.candidate()
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))

    def test_first_does_not_skip_source_freshness(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(stats_dates={**DEFAULT_DATES, 'blitz': ['2026-11-19']})
        self.assert_fails_and_not_published(self.run_tool(publish=True, first=True))


class TestComparisons(Sandbox):
    def test_same_pack_but_newer_passes(self):
        # Positive control for every comparison: identical content, newer created_at.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate()
        report = self.run_tool()
        self.assert_passes(report)
        self.assertEqual(report['previous']['generation'], G_PREV)

    def test_candidate_with_same_created_at_fails(self):
        self.publish_previous((G_PREV, CAND_CREATED, {}))
        self.candidate()
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_candidate_older_than_published_fails(self):
        self.publish_previous((G_PREV, '2026-12-05T00:00:00+00:00', {}))
        self.candidate()
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_compares_against_newest_published_pack(self):
        # Index lists an old pack with 25 champions first and the newest (20 champions) second.
        # Candidate has 20 -> compared with the newest, nothing was lost.
        self.publish_previous((G_OLD, '2026-11-28T00:00:00+00:00',
                               {'champions': range(1, 26)}),
                              (G_PREV, PREV_CREATED, {}))
        self.candidate()
        report = self.run_tool()
        self.assert_passes(report)
        self.assertEqual(report['previous']['generation'], G_PREV)

    def test_lost_champion_fails(self):
        # Published 1..20; candidate 1..19 with 3 sets for champions 1 and 2 so the
        # set total stays 40 (19*2+2) and only the champion loss differs.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        sets = {c: 2 for c in range(1, 20)}
        sets[1] = 3
        sets[2] = 3
        self.candidate(champions=range(1, 20), sets=sets)
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_set_total_drop_of_exactly_5_percent_passes(self):
        # 40 -> 38: drop 2/40 = 5% (not more than 5%).
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        sets = {c: 2 for c in range(1, 21)}
        sets[1] = 1
        sets[2] = 1
        self.candidate(sets=sets)
        self.assert_passes(self.run_tool())

    def test_set_total_drop_above_5_percent_fails(self):
        # 40 -> 37: drop 3/40 = 7,5% > 5%.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        sets = {c: 2 for c in range(1, 21)}
        sets[1] = sets[2] = sets[3] = 1
        self.candidate(sets=sets)
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_missing_cards_up_to_10_percent_pass(self):
        # Published 20 cards; candidate lacks 2 -> 2/20 = 10% (not more than 10%).
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(augments_ptbr=list(range(1003, 1021)))
        self.assert_passes(self.run_tool())

    def test_missing_cards_above_10_percent_fail_even_with_new_cards(self):
        # Published 20; candidate lacks 3 (15% of published) but adds 5 new ones.
        # New cards do not offset missing ones: 3/20 = 15% > 10%.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(augments_ptbr=list(range(1004, 1021))+list(range(2001, 2006)))
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_published_source_that_vanishes_fails(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(source_rows={'aramkit': 100, 'blitz': 100},
                       stats_dates={'aramkit': ['20261120'], 'blitz': ['2026-11-20']})
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_new_source_in_candidate_passes(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(source_rows={**DEFAULT_ROWS, 'arammayhem': 50},
                       stats_dates={**DEFAULT_DATES, 'arammayhem': ['2026-11-23']})
        self.assert_passes(self.run_tool())

    def test_source_losing_exactly_10_percent_rows_passes(self):
        # aramkit 100 -> 90: 10% (not more than 10%).
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(source_rows={**DEFAULT_ROWS, 'aramkit': 90})
        self.assert_passes(self.run_tool())

    def test_source_losing_more_than_10_percent_rows_fails(self):
        # blitz 100 -> 89: 11% > 10%, even if other sources grow.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(source_rows={'aramkit': 150, 'blitz': 89, 'opgg': 150})
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_source_going_back_in_time_fails(self):
        # Published blitz latest 2026-11-20; candidate latest 2026-11-19.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(stats_dates={**DEFAULT_DATES, 'blitz': ['2026-11-19']})
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_freshness_uses_latest_date_of_each_side(self):
        # Published blitz [11-01, 11-20] -> latest 11-20; candidate [11-21, 10-01] unsorted ->
        # latest 11-21 (newer) -> passes.
        self.publish_previous((G_PREV, PREV_CREATED,
                               {'stats_dates': {**DEFAULT_DATES, 'blitz': ['2026-11-01', '2026-11-20']}}))
        self.candidate(stats_dates={**DEFAULT_DATES, 'blitz': ['2026-11-21', '2026-10-01']})
        self.assert_passes(self.run_tool())

    def test_latest_date_older_fails_even_if_it_has_more_dates(self):
        # Published latest 11-20; candidate [10-01, 11-19] -> latest 11-19 < 11-20.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(stats_dates={**DEFAULT_DATES, 'blitz': ['2026-10-01', '2026-11-19']})
        self.assert_fails_and_not_published(self.run_tool(publish=True))

    def test_same_latest_date_passes(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate()
        self.assert_passes(self.run_tool())

    def test_unknown_date_in_candidate_does_not_fail(self):
        # Published aramkit has a date; candidate aramkit has none -> undefined, not a failure.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(stats_dates={**DEFAULT_DATES, 'aramkit': None})
        self.assert_passes(self.run_tool())

    def test_unknown_date_in_published_does_not_fail(self):
        # Published opgg has no date (DEFAULT_DATES); candidate opgg gets one -> passes.
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(stats_dates={**DEFAULT_DATES, 'opgg': ['2026-11-22']})
        self.assert_passes(self.run_tool())


class TestPublishedPackVerification(Sandbox):
    def test_published_zip_not_matching_index_sha256_blocks(self):
        index = self.publish_previous((G_PREV, PREV_CREATED, {}))
        index['packs'][0]['sha256'] = 'f'*64
        self.fetcher.responses[INDEX_URL_SPEC] = json.dumps(index).encode()
        self.candidate()
        self.assert_never_published(lambda: self.run_tool(publish=True))

    def test_published_manifest_not_matching_index_blocks(self):
        index = self.publish_previous((G_PREV, PREV_CREATED, {}))
        index['packs'][0]['manifest_sha256'] = 'e'*64
        self.fetcher.responses[INDEX_URL_SPEC] = json.dumps(index).encode()
        self.candidate()
        self.assert_never_published(lambda: self.run_tool(publish=True))

    def test_published_pack_with_file_not_matching_manifest_blocks(self):
        files = synthetic_pack_files(G_PREV, PREV_CREATED)
        files['champions.json'] = json.dumps({'champions': []}).encode()  # tampered, manifest unchanged
        payload = synthetic_zip(files)
        entry = synthetic_entry(G_PREV, PREV_CREATED, payload, files['manifest.json'])
        self.fetcher.responses[entry['url']] = payload
        self.fetcher.responses[INDEX_URL_SPEC] = json.dumps(synthetic_index(entry)).encode()
        self.candidate()
        self.assert_never_published(lambda: self.run_tool(publish=True))


# ---------------------------------------------------------------- publishing


class TestPublishOrderAndIndex(Sandbox):
    def publish(self, first=True):
        files, payload = self.candidate()
        report = self.run_tool(publish=True, first=first)
        self.assertTrue(report['published'], report.get('checks'))
        return files, payload, json.loads(self.github.uploaded['data-index.json'])

    def test_zip_then_index_then_prune(self):
        self.publish()
        writes = self.github.writes()
        self.assertEqual([w[:2] if w[0] == 'upload' else ('prune',) for w in writes],
                         [('upload', f'data-{G_CAND}.zip'), ('upload', 'data-index.json'), ('prune',)])

    def test_uploaded_zip_is_the_runtime_zip(self):
        _, payload, _ = self.publish()
        self.assertEqual(self.github.uploaded[f'data-{G_CAND}.zip'], payload)

    def test_index_format_and_new_entry(self):
        files, payload, index = self.publish()
        self.assertEqual(index['schema_version'], 1)
        self.assertEqual(index['kind'], 'aram-cartinha-data-index')
        self.assertEqual(len(index['packs']), 1)
        entry = index['packs'][0]
        self.assertEqual(entry['generation'], G_CAND)
        self.assertEqual(entry['pack_version'], 'overlay-data-pack-5')
        self.assertEqual(entry['min_app_version'], '0.1.0-alpha.20')
        self.assertEqual(entry['created_at'], CAND_CREATED)
        self.assertEqual(entry['url'], f'https://github.com/{REPO}/releases/download/data-latest/data-{G_CAND}.zip')
        self.assertEqual(entry['sha256'], sha(payload))
        self.assertEqual(entry['bytes'], len(payload))
        self.assertEqual(entry['manifest_sha256'], sha(files['manifest.json']))

    def test_index_is_accepted_by_app_select_pack(self):
        _, _, index = self.publish()
        older = json.loads(synthetic_pack_files(G_PREV, PREV_CREATED)['manifest.json'])
        chosen = select_pack(index, older, app_version='0.1.0-alpha.20')
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen['generation'], G_CAND)

    def test_index_not_offered_to_app_older_than_alpha20(self):
        _, _, index = self.publish()
        older = json.loads(synthetic_pack_files(G_PREV, PREV_CREATED)['manifest.json'])
        self.assertIsNone(select_pack(index, older, app_version='0.1.0-alpha.19'))

    def test_prune_keeps_exactly_the_zips_in_the_index(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        _, _, index = self.publish(first=False)
        keep = [w[1] for w in self.github.writes() if w[0] == 'prune'][0]
        self.assertEqual(set(keep), {f'data-{p["generation"]}.zip' for p in index['packs']})
        self.assertIn(f'data-{G_CAND}.zip', keep)


class TestIndexRetention(Sandbox):
    def test_keeps_last_14_days_newest_first_and_drops_older(self):
        # NOW = 2026-12-04T04:00Z. Published: G_PREV 2026-12-01 (3 days, kept),
        # G_OLD 2026-11-04 (30 days, dropped). Expected: [G_CAND, G_PREV].
        self.publish_previous((G_OLD, '2026-11-04T00:00:00+00:00', {}),
                              (G_PREV, PREV_CREATED, {}))
        self.candidate()
        report = self.run_tool(publish=True)
        self.assertTrue(report['published'], report['checks'])
        index = json.loads(self.github.uploaded['data-index.json'])
        self.assertEqual([p['generation'] for p in index['packs']], [G_CAND, G_PREV])
        created = [p['created_at'] for p in index['packs']]
        self.assertEqual(created, sorted(created, reverse=True))

    def test_merged_index_does_not_duplicate_generation(self):
        files = synthetic_pack_files(G_CAND, CAND_CREATED)
        payload = synthetic_zip(files)
        entry = synthetic_entry(G_CAND, CAND_CREATED, payload, files['manifest.json'])
        old_prev = synthetic_entry(G_PREV, PREV_CREATED, b'synthetic', b'synthetic')
        old = synthetic_index(dict(entry), old_prev)
        merged = publish_data.merged_index(old, entry, NOW)
        generations = [p['generation'] for p in merged['packs']]
        self.assertEqual(generations, [G_CAND, G_PREV])

    def test_merged_index_without_previous_index(self):
        files = synthetic_pack_files(G_CAND, CAND_CREATED)
        payload = synthetic_zip(files)
        entry = synthetic_entry(G_CAND, CAND_CREATED, payload, files['manifest.json'])
        merged = publish_data.merged_index(None, entry, NOW)
        self.assertEqual([p['generation'] for p in merged['packs']], [G_CAND])
        self.assertEqual(merged['schema_version'], 1)
        self.assertEqual(merged['kind'], 'aram-cartinha-data-index')


# ---------------------------------------------------------------- GitHub client (mocked HTTP)


class FakeResponse:
    def __init__(self, value):
        self.body = b'' if value is None else json.dumps(value).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeApi:
    """Mocked urlopen for api/uploads.github.com with a stateful synthetic asset list.

    Records (method, url, headers) and, after every call, the asset names present, so tests
    can check the release is never left without an asset being replaced."""

    def __init__(self, release_exists=True, assets=(), fail_upload=False):
        self.release_exists = release_exists
        self.assets = [dict(a) for a in assets]
        self.fail_upload = fail_upload
        self.next_id = 1000
        self.calls = []
        self.bodies = []
        self.history = []

    def names(self):
        return [a['name'] for a in self.assets]

    def find(self, asset_id):
        return next(a for a in self.assets if a['id'] == asset_id)

    def __call__(self, request, timeout=None):
        try:
            return self.respond(request)
        finally:
            self.history.append((request.get_method(), request.full_url, list(self.names())))

    def respond(self, request):
        method, url = request.get_method(), request.full_url
        headers = {k.lower(): v for k, v in request.header_items()}
        self.calls.append((method, url, headers))
        self.bodies.append(request.data)
        parsed = urllib.parse.urlparse(url)
        public = [{'id': a['id'], 'name': a['name']} for a in self.assets]
        if method == 'GET' and parsed.path.endswith('/releases/tags/data-latest'):
            if not self.release_exists:
                raise urllib.error.HTTPError(url, 404, 'Not Found (synthetic)', {}, None)
            return FakeResponse({'id': 42, 'tag_name': 'data-latest', 'assets': public})
        if method == 'POST' and url.endswith(f'/repos/{REPO}/releases'):
            return FakeResponse({'id': 43, 'tag_name': 'data-latest', 'assets': []})
        if method == 'GET' and parsed.path.endswith('/assets'):
            return FakeResponse(public)
        if method == 'POST' and parsed.netloc == 'uploads.github.com':
            if self.fail_upload:
                raise urllib.error.HTTPError(url, 500, 'Upload failed (synthetic)', {}, None)
            name = urllib.parse.parse_qs(parsed.query)['name'][0]
            self.next_id += 1
            self.assets.append({'id': self.next_id, 'name': name, 'data': request.data})
            return FakeResponse({'id': self.next_id, 'name': name})
        match = re.fullmatch(r'.*/releases/assets/(\d+)', parsed.path)
        if method == 'DELETE' and match:
            self.assets.remove(self.find(int(match.group(1))))
            return FakeResponse(None)
        if method == 'PATCH' and match:
            asset = self.find(int(match.group(1)))
            asset['name'] = json.loads(request.data)['name']
            return FakeResponse({'id': asset['id'], 'name': asset['name']})
        raise AssertionError('unexpected synthetic API call '+method+' '+url)

    def content(self, name):
        found = [a for a in self.assets if a['name'] == name]
        assert len(found) == 1, (name, self.names())
        return found[0].get('data')


class TestGitHubClient(Sandbox):
    def test_token_from_github_token_env(self):
        os.environ['GITHUB_TOKEN'] = SYNTHETIC_TOKEN
        api = FakeApi()
        with mock.patch.object(publish_data.subprocess, 'run') as helper, \
                mock.patch('urllib.request.urlopen', api):
            client = publish_data.GitHub()
            client.release()
        helper.assert_not_called()
        self.assertIn(SYNTHETIC_TOKEN, api.calls[0][2]['authorization'])

    def test_token_from_git_credential_helper(self):
        credential = 'synthetic-credential-helper-secret'
        done = mock.Mock(stdout=f'protocol=https\nhost=github.com\nusername=x\npassword={credential}\n',
                         returncode=0)
        api = FakeApi()
        with mock.patch.object(publish_data.subprocess, 'run', return_value=done) as helper, \
                mock.patch('urllib.request.urlopen', api):
            client = publish_data.GitHub()
            client.release()
        args = helper.call_args[0][0]
        self.assertEqual(args[:3], ['git', 'credential', 'fill'])
        self.assertIn(credential, api.calls[0][2]['authorization'])

    def test_missing_release_is_created_as_prerelease_data_latest(self):
        os.environ['GITHUB_TOKEN'] = SYNTHETIC_TOKEN
        api = FakeApi(release_exists=False)
        with mock.patch('urllib.request.urlopen', api):
            publish_data.GitHub().release()
        posts = [(c, b) for c, b in zip(api.calls, api.bodies)
                 if c[0] == 'POST' and c[1] == f'https://api.github.com/repos/{REPO}/releases']
        self.assertEqual(len(posts), 1)
        body = json.loads(posts[0][1])
        self.assertEqual(body['tag_name'], 'data-latest')
        self.assertTrue(body['prerelease'])

    def test_prune_removes_only_pack_zips_out_of_index(self):
        os.environ['GITHUB_TOKEN'] = SYNTHETIC_TOKEN
        assets = [{'id': 1, 'name': f'data-{G_CAND}.zip'}, {'id': 2, 'name': f'data-{G_PREV}.zip'},
                  {'id': 3, 'name': f'data-{G_OLD}.zip'}, {'id': 4, 'name': 'data-index.json'}]
        api = FakeApi(assets=assets)
        with mock.patch('urllib.request.urlopen', api):
            client = publish_data.GitHub()
            client.prune({'id': 42, 'assets': assets}, {f'data-{G_CAND}.zip', f'data-{G_PREV}.zip'})
        deleted = [c[1] for c in api.calls if c[0] == 'DELETE']
        self.assertEqual(len(deleted), 1)
        self.assertTrue(deleted[0].endswith('/releases/assets/3'), deleted)


class TestAssetReplacementNeverLeavesReleaseWithoutIt(Sandbox):
    """Revised spec item 2: upload as 'next-<name>', then remove the old '<name>', then rename."""

    def setUp(self):
        super().setUp()
        os.environ['GITHUB_TOKEN'] = SYNTHETIC_TOKEN
        self.file = self.base/'synthetic-index.json'
        self.file.write_bytes(b'{"synthetic": "new"}')

    def upload(self, api):
        with mock.patch('urllib.request.urlopen', api):
            client = publish_data.GitHub()
            release = client.release()
            client.upload(release, self.file, 'data-index.json', 'application/json')

    def writes(self, api):
        return [(m, u) for m, u, _ in api.calls if m in ('POST', 'DELETE', 'PATCH')]

    def test_new_file_goes_up_as_next_name_before_old_is_removed(self):
        api = FakeApi(assets=[{'id': 5, 'name': 'data-index.json', 'data': b'old'}])
        self.upload(api)
        writes = self.writes(api)
        upload = next(i for i, (m, u) in enumerate(writes) if m == 'POST' and 'uploads.github.com' in u)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(writes[upload][1]).query)['name'],
                         ['next-data-index.json'])
        delete_old = next(i for i, (m, u) in enumerate(writes) if m == 'DELETE' and u.endswith('/releases/assets/5'))
        rename = next(i for i, (m, u) in enumerate(writes) if m == 'PATCH')
        self.assertLess(upload, delete_old)
        self.assertLess(delete_old, rename)

    def test_final_state_has_only_new_asset_under_final_name(self):
        api = FakeApi(assets=[{'id': 5, 'name': 'data-index.json', 'data': b'old'},
                              {'id': 6, 'name': f'data-{G_PREV}.zip', 'data': b'synthetic zip'}])
        self.upload(api)
        self.assertEqual(sorted(api.names()), sorted(['data-index.json', f'data-{G_PREV}.zip']))
        self.assertEqual(api.content('data-index.json'), b'{"synthetic": "new"}')
        self.assertNotIn('next-data-index.json', api.names())

    def test_old_asset_present_until_new_one_is_uploaded(self):
        # At every point before the new upload exists, the old asset is still there.
        api = FakeApi(assets=[{'id': 5, 'name': 'data-index.json', 'data': b'old'}])
        self.upload(api)
        for method, url, names in api.history:
            if 'next-data-index.json' in names:
                break
            self.assertIn('data-index.json', names, (method, url))
        # And afterwards one of the two names is always present.
        for method, url, names in api.history:
            self.assertTrue('data-index.json' in names or 'next-data-index.json' in names, (method, url, names))

    def test_failed_upload_keeps_old_asset(self):
        api = FakeApi(assets=[{'id': 5, 'name': 'data-index.json', 'data': b'old'}], fail_upload=True)
        with self.assertRaises(Exception):
            self.upload(api)
        self.assertEqual(api.names(), ['data-index.json'])
        self.assertEqual(api.content('data-index.json'), b'old')
        self.assertFalse(any(m == 'DELETE' and u.endswith('/releases/assets/5') for m, u, _ in api.calls))

    def test_upload_without_previous_asset_ends_with_final_name(self):
        api = FakeApi()
        self.upload(api)
        self.assertEqual(api.names(), ['data-index.json'])
        self.assertEqual(api.content('data-index.json'), b'{"synthetic": "new"}')


class TestPublishEndToEndWithAssetSwap(Sandbox):
    """Full --publish with the real client (HTTP mocked): order zip -> index -> prune still holds."""

    def test_publish_replaces_index_keeps_order_and_prunes_last(self):
        os.environ['GITHUB_TOKEN'] = SYNTHETIC_TOKEN
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        _, payload = self.candidate()
        api = FakeApi(assets=[{'id': 5, 'name': 'data-index.json', 'data': b'old index'},
                              {'id': 6, 'name': f'data-{G_PREV}.zip', 'data': b'synthetic prev'},
                              {'id': 7, 'name': f'data-{G_OLD}.zip', 'data': b'synthetic old'}])
        with mock.patch('urllib.request.urlopen', api):
            report = publish_data.run(self.runtime, publish=True, fetcher=self.fetcher, now=NOW)
        self.assertTrue(report['published'], report['checks'])
        # Final: candidate zip, previous zip (in the 14-day index), new index; G_OLD pruned; no next-*.
        self.assertEqual(sorted(api.names()),
                         sorted([f'data-{G_CAND}.zip', f'data-{G_PREV}.zip', 'data-index.json']))
        self.assertEqual(api.content(f'data-{G_CAND}.zip'), payload)
        index = json.loads(api.content('data-index.json'))
        self.assertEqual([p['generation'] for p in index['packs']], [G_CAND, G_PREV])
        # Order: zip gets its final name before the index starts; the prune delete comes after
        # the index has its final name.
        events = [(m, u, names) for m, u, names in api.history]
        zip_final = next(i for i, e in enumerate(events) if f'data-{G_CAND}.zip' in e[2])
        index_upload = next(i for i, e in enumerate(events) if 'next-data-index.json' in e[2])
        index_final = next(i for i, e in enumerate(events)
                           if i > index_upload and 'data-index.json' in e[2] and 'next-data-index.json' not in e[2])
        old_pruned = next(i for i, e in enumerate(events) if f'data-{G_OLD}.zip' not in e[2])
        self.assertLess(zip_final, index_upload)
        self.assertLess(index_final, old_pruned)


# ---------------------------------------------------------------- CLI: report, exit code, token


class TestCli(Sandbox):
    def main(self, *args, publish_with=None):
        """Run main() offline: run() keeps its logic but uses the fake fetcher/GitHub."""
        real_run = publish_data.run
        github = publish_with if publish_with is not None else self.github

        def offline_run(runtime, publish=False, *a, **kw):
            first = kw.get('first', a[3] if len(a) > 3 else False)
            return real_run(runtime, publish, fetcher=self.fetcher, github=github, now=NOW, first=first)

        out, err = io.StringIO(), io.StringIO()
        argv = ['publish_data', '--runtime', str(self.runtime), *args]
        with mock.patch.object(publish_data, 'run', offline_run), mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = publish_data.main()
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()+err.getvalue()

    def test_exit_0_and_report_when_all_pass(self):
        self.candidate()
        path = self.base/'report.json'
        code, _ = self.main('--first', '--report', str(path))
        self.assertEqual(code, 0)
        report = json.loads(path.read_text('utf8'))
        self.assertEqual(report['generation'], G_CAND)
        self.assertTrue(report['ok'])
        self.assertFalse(report['published'])
        self.assertIn('candidate', report)
        self.assertIn('previous', report)
        self.assertTrue(report['checks'])
        for item in report['checks']:
            self.assertIsInstance(item['ok'], bool)
            self.assertEqual(len(item), 3, item)  # name, ok, detail

    def test_exit_1_when_a_check_fails(self):
        self.candidate(launcher=list(range(1, 20)))
        code, _ = self.main('--first', '--report', str(self.base/'report.json'))
        self.assertEqual(code, 1)

    def test_exit_1_with_publish_and_failed_check_publishes_nothing(self):
        self.candidate(launcher=list(range(1, 20)))
        code, _ = self.main('--first', '--publish', '--report', str(self.base/'report.json'))
        self.assertEqual(code, 1)
        self.assertEqual(self.github.writes(), [])

    def test_exit_1_without_first_when_nothing_published(self):
        # Index 404 and no --first: nothing is published even with --publish.
        self.candidate()
        path = self.base/'report.json'
        code, _ = self.main('--publish', '--report', str(path))
        self.assertEqual(code, 1)
        self.assertEqual(self.github.writes(), [])
        report = json.loads(path.read_text('utf8'))
        self.assertFalse(report['published'])
        self.assertFalse(report['ok'])

    def test_first_flag_publishes_when_nothing_published(self):
        self.candidate()
        path = self.base/'report.json'
        code, _ = self.main('--first', '--publish', '--report', str(path))
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(path.read_text('utf8'))['published'])
        self.assertIn(('upload', 'data-index.json'), self.github.writes())

    def test_first_flag_with_published_pack_still_compares(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate(champions=range(1, 20), sets={c: 2 for c in range(1, 20)})
        code, _ = self.main('--first', '--publish', '--report', str(self.base/'report.json'))
        self.assertEqual(code, 1)
        self.assertEqual(self.github.writes(), [])

    def test_report_records_previous_summary(self):
        self.publish_previous((G_PREV, PREV_CREATED, {}))
        self.candidate()
        path = self.base/'report.json'
        self.main('--report', str(path))
        report = json.loads(path.read_text('utf8'))
        self.assertEqual(report['previous']['generation'], G_PREV)
        self.assertEqual(report['candidate']['generation'], G_CAND)

    def test_token_never_in_output_or_report(self):
        # Real GitHub client with a synthetic token, HTTP mocked; the token must not leak.
        os.environ['GITHUB_TOKEN'] = SYNTHETIC_TOKEN
        self.candidate()
        api = FakeApi()
        path = self.base/'report.json'
        real_run = publish_data.run

        def offline_run(runtime, publish=False, *a, **kw):
            first = kw.get('first', a[3] if len(a) > 3 else False)
            return real_run(runtime, publish, fetcher=self.fetcher, now=NOW, first=first)

        out = io.StringIO()
        argv = ['publish_data', '--runtime', str(self.runtime), '--first', '--publish', '--report', str(path)]
        with mock.patch.object(publish_data, 'run', offline_run), mock.patch.object(sys, 'argv', argv), \
                mock.patch('urllib.request.urlopen', api), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = publish_data.main()
        self.assertEqual(code, 0)
        self.assertTrue(any(SYNTHETIC_TOKEN in c[2].get('authorization', '') for c in api.calls))
        self.assertNotIn(SYNTHETIC_TOKEN, out.getvalue())
        text = path.read_text('utf8')
        self.assertNotIn(SYNTHETIC_TOKEN, text)
        self.assertTrue(json.loads(text)['published'])


if __name__ == '__main__':
    unittest.main()
