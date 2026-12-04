"""Specification tests: daily data packs without an app release (part 1 of the daily-data plan).

Expectations come from the task specification (index format, pack choice, verified download,
staging in the user folder, swap only outside champion select/match, active pack choice,
"Dados de DD/MM · <patch>" line) and from the revised spec: a download whose manifest
created_at differs from the index is rejected; a pack that fails to load after the swap is
rolled back (previous download, else bundled), everything reloads from it, and that
generation is not offered again in the session. Everything is offline: the network is a fake fetcher, the
app root and the user folder are temporary directories (ARAM_CARTINHA_USER_DIR), and every
pack/zip is synthetic.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest import mock
import zipfile

from tools.launcher import data_updates
from tools.launcher.data_updates import (ASSET_PREFIX, CHECK_INTERVAL, FIRST_CHECK, INDEX_URL,
                                         PACK_LIMIT, RETRY_INTERVAL, DataUpdateService, activate,
                                         describe, extract, league_game_running, may_apply,
                                         rollback, select_pack, stage)
from tools.live.data_paths import active_pack, load_pack, resource, store_root
from tools.version import APP_VERSION


REPO_DOWNLOAD = 'https://github.com/luishferreira/aram-cartinha-overlay/releases/download/'
G_BUNDLED = 'b0'*12
G1 = 'a1'*12
G2 = 'a2'*12
G3 = 'a3'*12
REQUIRED_PACK5 = ('cards.sqlite3', 'champions.json', 'augments-ptbr.json', 'augments-enus.json',
                  'item-sets.json', 'launcher.json', 'champion-portraits.zip', 'build-groups.json')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def synthetic_pack_files(generation, created_at, version='overlay-data-pack-5', sources=None,
                         manifest_generation=None):
    """Synthetic pack: dummy file contents tagged with the generation, plus a manifest."""
    files = {name: f'synthetic {generation} {name}'.encode() for name in REQUIRED_PACK5}
    if sources is None:
        sources = {'aramkit': {'patches': ['16.23']}}
    manifest = {'schema_version': 1, 'kind': 'overlay-runtime-data',
                'generation': manifest_generation or generation, 'version': version,
                'files': {name: sha(data) for name, data in files.items()},
                'source_metadata': {'created_at': created_at, 'sources': sources}}
    files['manifest.json'] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    return files


def synthetic_zip(files, extra=()):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        for name, data in extra:
            archive.writestr(name, data)
    return buffer.getvalue()


def synthetic_entry(generation, created_at, payload, manifest_bytes, **overrides):
    entry = {'generation': generation, 'pack_version': 'overlay-data-pack-5',
             'min_app_version': '0.1.0-alpha.1', 'created_at': created_at,
             'url': f'{REPO_DOWNLOAD}data-latest/data-{generation}.zip',
             'sha256': sha(payload), 'manifest_sha256': sha(manifest_bytes), 'bytes': len(payload)}
    entry.update(overrides)
    return entry


def synthetic_release(generation, created_at, **kw):
    """(entry, zip bytes) for a valid synthetic pack."""
    files = synthetic_pack_files(generation, created_at, **kw)
    payload = synthetic_zip(files)
    return synthetic_entry(generation, created_at, payload, files['manifest.json']), payload


def synthetic_index(*entries):
    return {'schema_version': 1, 'kind': 'aram-cartinha-data-index', 'packs': list(entries)}


class FakeFetcher:
    """Offline stand-in for the GitHub fetcher: url -> bytes, records every request."""

    def __init__(self, responses=None, fail=False):
        self.responses = dict(responses or {})
        self.fail = fail
        self.calls = []

    def __call__(self, url, limit):
        self.calls.append(url)
        if self.fail:
            raise OSError('synthetic network failure')
        if url not in self.responses:
            raise OSError('synthetic 404 '+url)
        data = self.responses[url]
        if len(data) > limit:
            raise ValueError('synthetic size limit')
        return data


class Sandbox(unittest.TestCase):
    """Temporary app root with a bundled synthetic pack and an isolated user folder."""

    bundled_created = '2026-11-20T12:00:00+00:00'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.root = base/'app'
        self.user = base/'user'
        self.user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.user.resolve()),
                                           'ARAM_CARTINHA_DATA_UPDATES': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.write_bundled(G_BUNDLED, self.bundled_created)
        self.store = store_root(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def write_bundled(self, generation, created_at):
        files = synthetic_pack_files(generation, created_at)
        folder = self.root/'data/runtime/runs'/generation
        folder.mkdir(parents=True)
        for name, data in files.items():
            (folder/name).write_bytes(data)
        (self.root/'data/runtime/current.json').write_text(json.dumps(
            {'generation': generation, 'manifest_sha256': sha(files['manifest.json'])}))

    def active_generation(self):
        pack = active_pack(self.root)
        return pack[1]['generation'] if pack else None

    def stage_release(self, generation, created_at, **kw):
        entry, payload = synthetic_release(generation, created_at, **kw)
        self.store.mkdir(parents=True, exist_ok=True)
        stage(entry, self.store, FakeFetcher({entry['url']: payload}))
        return entry

    def install(self, generation, created_at):
        self.stage_release(generation, created_at)
        activate(self.store)


# ---------------------------------------------------------------- pack choice (index)

class IndexFormatIsChecked(unittest.TestCase):
    def assert_refused(self, index):
        # Spec: "Índice de outro schema/kind é recusado" (refusal may be an error or no pack).
        try:
            result = select_pack(index, None)
        except ValueError:
            result = None
        self.assertIsNone(result)

    def test_other_schema_version_is_refused(self):
        entry, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        index = synthetic_index(entry)
        index['schema_version'] = 2
        self.assert_refused(index)

    def test_other_kind_is_refused(self):
        entry, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        index = synthetic_index(entry)
        index['kind'] = 'aram-cartinha-app-index'
        self.assert_refused(index)


class OnlyReadableFormatsAreChosen(unittest.TestCase):
    def test_unsupported_pack_version_is_ignored(self):
        entry, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        entry['pack_version'] = 'overlay-data-pack-6'
        self.assertIsNone(select_pack(synthetic_index(entry), None))

    def test_supported_pack_is_chosen_over_newer_unsupported(self):
        # G2 newer but unreadable format -> G1 is the newest valid one.
        old, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        new, _ = synthetic_release(G2, '2026-12-02T00:00:00+00:00')
        new['pack_version'] = 'overlay-data-pack-6'
        self.assertEqual(select_pack(synthetic_index(old, new), None)['generation'], G1)


class MinAppVersionIsRespected(unittest.TestCase):
    def choose(self, min_version):
        entry, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00', )
        entry['min_app_version'] = min_version
        return select_pack(synthetic_index(entry), None, app_version='0.1.0-alpha.19')

    def test_pack_requiring_newer_app_is_ignored(self):
        self.assertIsNone(self.choose('0.1.0-alpha.20'))
        self.assertIsNone(self.choose('0.2.0'))

    def test_pack_requiring_same_app_version_is_accepted(self):
        self.assertIsNotNone(self.choose('0.1.0-alpha.19'))

    def test_version_comparison_is_numeric_not_textual(self):
        # alpha.3 < alpha.19 numerically (textually '3' > '19').
        self.assertIsNotNone(self.choose('0.1.0-alpha.3'))


class OnlyNewerDifferentGenerationIsChosen(unittest.TestCase):
    active = {'generation': G_BUNDLED, 'version': 'overlay-data-pack-5',
              'source_metadata': {'created_at': '2026-11-20T12:00:00+00:00'}}

    def test_older_pack_is_ignored(self):
        entry, _ = synthetic_release(G1, '2026-11-19T12:00:00+00:00')
        self.assertIsNone(select_pack(synthetic_index(entry), self.active))

    def test_same_creation_time_is_not_newer(self):
        entry, _ = synthetic_release(G1, '2026-11-20T12:00:00+00:00')
        self.assertIsNone(select_pack(synthetic_index(entry), self.active))

    def test_same_generation_is_ignored_even_if_index_says_newer(self):
        entry, _ = synthetic_release(G_BUNDLED, '2026-12-01T00:00:00+00:00')
        self.assertIsNone(select_pack(synthetic_index(entry), self.active))

    def test_newest_of_valid_candidates_wins(self):
        # created_at: G1 21/11, G3 23/11, G2 22/11 -> G3, regardless of list order.
        a, _ = synthetic_release(G1, '2026-11-21T00:00:00+00:00')
        b, _ = synthetic_release(G3, '2026-11-23T00:00:00+00:00')
        c, _ = synthetic_release(G2, '2026-11-22T00:00:00+00:00')
        self.assertEqual(select_pack(synthetic_index(a, b, c), self.active)['generation'], G3)


class OnlyOfficialReleaseUrlsAreAccepted(unittest.TestCase):
    def choose_with_url(self, url):
        entry, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        entry['url'] = url
        return select_pack(synthetic_index(entry), None)

    def test_expected_release_url_is_accepted(self):
        self.assertIsNotNone(self.choose_with_url(f'{REPO_DOWNLOAD}data-latest/data-{G1}.zip'))

    def test_other_host_is_ignored(self):
        self.assertIsNone(self.choose_with_url(
            f'https://example.com/luishferreira/aram-cartinha-overlay/releases/download/data-latest/data-{G1}.zip'))
        self.assertIsNone(self.choose_with_url(
            f'https://objects.githubusercontent.com/luishferreira/aram-cartinha-overlay/releases/download/data-latest/data-{G1}.zip'))

    def test_plain_http_is_ignored(self):
        self.assertIsNone(self.choose_with_url(
            f'http://github.com/luishferreira/aram-cartinha-overlay/releases/download/data-latest/data-{G1}.zip'))

    def test_other_repository_is_ignored(self):
        self.assertIsNone(self.choose_with_url(
            f'https://github.com/someone-else/aram-cartinha-overlay/releases/download/data-latest/data-{G1}.zip'))

    def test_other_file_name_is_ignored(self):
        self.assertIsNone(self.choose_with_url(f'{REPO_DOWNLOAD}data-latest/data-{G2}.zip'))
        self.assertIsNone(self.choose_with_url(f'{REPO_DOWNLOAD}data-latest/pack.zip'))
        self.assertIsNone(self.choose_with_url(f'{REPO_DOWNLOAD}data-latest/data-{G1}.exe'))


class OversizedPackIsIgnored(unittest.TestCase):
    def test_pack_above_size_limit_is_ignored(self):
        entry, _ = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        entry['bytes'] = PACK_LIMIT+1
        self.assertIsNone(select_pack(synthetic_index(entry), None))


# ---------------------------------------------------------------- download and verification

class ArchiveMayOnlyHoldFlatFiles(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # Target folder does not exist yet (extract creates it; a pre-existing folder would
        # make every rejection test pass for the wrong reason).
        self.folder = Path(self.temp.name)/'out'
        self.files = synthetic_pack_files(G1, '2026-12-01T00:00:00+00:00')

    def tearDown(self):
        self.temp.cleanup()

    def test_flat_pack_extracts(self):
        extract(synthetic_zip(self.files), self.folder)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), sorted(self.files))

    def assert_rejected(self, payload):
        with self.assertRaises(Exception):
            extract(payload, self.folder)
        # Nothing escapes the target folder.
        self.assertFalse((Path(self.temp.name)/'evil.json').exists())

    def test_subfolder_is_rejected(self):
        self.assert_rejected(synthetic_zip(self.files, [('sub/evil.json', b'{}')]))

    def test_parent_traversal_is_rejected(self):
        self.assert_rejected(synthetic_zip(self.files, [('../evil.json', b'{}')]))

    def test_absolute_path_is_rejected(self):
        self.assert_rejected(synthetic_zip(self.files, [('/evil.json', b'{}')]))
        self.assert_rejected(synthetic_zip(self.files, [('C:/evil.json', b'{}')]))

    def test_missing_manifest_is_rejected(self):
        files = dict(self.files)
        del files['manifest.json']
        self.assert_rejected(synthetic_zip(files))


class FailedDownloadLeavesActivePackUntouched(Sandbox):
    created = '2026-12-01T00:00:00+00:00'

    def attempt(self, entry, payload):
        self.store.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(Exception):
            stage(entry, self.store, FakeFetcher({entry['url']: payload}))
        self.assertFalse(DataUpdateService(self.root, demo=True).staged())
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_zip_hash_mismatch(self):
        entry, payload = synthetic_release(G1, self.created)
        entry['sha256'] = '0'*64
        self.attempt(entry, payload)

    def test_zip_size_mismatch(self):
        entry, payload = synthetic_release(G1, self.created)
        entry['bytes'] = len(payload)+1
        self.attempt(entry, payload)

    def test_manifest_hash_differs_from_index(self):
        entry, payload = synthetic_release(G1, self.created)
        entry['manifest_sha256'] = '0'*64
        self.attempt(entry, payload)

    def test_manifest_generation_differs_from_index(self):
        files = synthetic_pack_files(G1, self.created, manifest_generation=G2)
        payload = synthetic_zip(files)
        self.attempt(synthetic_entry(G1, self.created, payload, files['manifest.json']), payload)

    def test_file_not_matching_manifest(self):
        files = synthetic_pack_files(G1, self.created)
        files['cards.sqlite3'] = b'tampered synthetic'
        payload = synthetic_zip(files)
        self.attempt(synthetic_entry(G1, self.created, payload, files['manifest.json']), payload)

    def test_archive_with_subfolder(self):
        files = synthetic_pack_files(G1, self.created)
        payload = synthetic_zip(files, [('sub/evil.json', b'{}')])
        self.attempt(synthetic_entry(G1, self.created, payload, files['manifest.json']), payload)

    def test_archive_without_manifest(self):
        files = synthetic_pack_files(G1, self.created)
        manifest = files.pop('manifest.json')
        payload = synthetic_zip(files)
        self.attempt(synthetic_entry(G1, self.created, payload, manifest), payload)


class DownloadIsStagedNotActivated(Sandbox):
    def test_verified_pack_lands_in_user_folder_as_staged(self):
        self.stage_release(G1, '2026-12-01T00:00:00+00:00')
        folder = self.user/'data-packs/runs'/G1
        self.assertTrue((folder/'manifest.json').exists())
        self.assertEqual(load_pack(folder)['generation'], G1)
        self.assertTrue(DataUpdateService(self.root, demo=True).staged())
        # Staged only: the app keeps the bundled pack until it switches.
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_nothing_written_to_app_runtime(self):
        before = sorted(p.relative_to(self.root) for p in self.root.rglob('*'))
        self.install(G1, '2026-12-01T00:00:00+00:00')
        after = sorted(p.relative_to(self.root) for p in self.root.rglob('*'))
        self.assertEqual(before, after)


class ActivationKeepsPreviousAndDropsOlder(Sandbox):
    def test_activate_makes_staged_current(self):
        self.stage_release(G1, '2026-12-01T00:00:00+00:00')
        activate(self.store)
        self.assertEqual(self.active_generation(), G1)
        self.assertFalse(DataUpdateService(self.root, demo=True).staged())

    def test_previous_kept_and_older_removed(self):
        # G1 -> G2 -> G3: keep G3 (current) and G2 (previous), drop G1.
        self.install(G1, '2026-12-01T00:00:00+00:00')
        self.install(G2, '2026-12-02T00:00:00+00:00')
        self.assertTrue((self.store/'runs'/G1).exists())
        self.install(G3, '2026-12-03T00:00:00+00:00')
        runs = sorted(p.name for p in (self.store/'runs').iterdir())
        self.assertEqual(runs, sorted([G2, G3]))
        self.assertEqual(self.active_generation(), G3)


# ---------------------------------------------------------------- active pack choice

class NewestValidPackIsActive(Sandbox):
    def test_newer_download_wins_over_bundled(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')
        self.assertEqual(self.active_generation(), G1)

    def test_newer_bundled_wins_over_old_download(self):
        # Download 21/11, then the app is updated with bundled data from 25/11.
        self.install(G1, '2026-11-21T00:00:00+00:00')
        self.assertEqual(self.active_generation(), G1)
        import shutil
        shutil.rmtree(self.root/'data/runtime')
        self.write_bundled(G2, '2026-11-25T00:00:00+00:00')
        self.assertEqual(self.active_generation(), G2)

    def test_corrupted_download_falls_back_to_bundled(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')
        (self.store/'runs'/G1/'cards.sqlite3').write_bytes(b'corrupted synthetic')
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_missing_download_folder_falls_back_to_bundled(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')
        import shutil
        shutil.rmtree(self.store/'runs'/G1)
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_unsupported_format_download_is_not_used(self):
        # Index claims pack-5 but the manifest is pack-4: either refused at staging or ignored.
        try:
            entry, payload = synthetic_release(G1, '2026-12-01T00:00:00+00:00', version='overlay-data-pack-4')
            self.store.mkdir(parents=True, exist_ok=True)
            stage(entry, self.store, FakeFetcher({entry['url']: payload}))
            activate(self.store)
        except Exception:
            pass
        self.assertEqual(self.active_generation(), G_BUNDLED)


class SourceCheckoutNeedsOptIn(Sandbox):
    def test_downloads_ignored_without_flag_in_source_checkout(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')
        with mock.patch.dict(os.environ):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            self.assertEqual(self.active_generation(), G_BUNDLED)
        self.assertEqual(self.active_generation(), G1)

    def test_installed_app_always_uses_downloads(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')
        with mock.patch.dict(os.environ), mock.patch('sys.frozen', True, create=True):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            self.assertEqual(self.active_generation(), G1)


class ResourcesFollowSwapWithoutRestart(Sandbox):
    def test_resource_paths_move_to_new_pack(self):
        # Same process: before the swap the bundled file, after it the downloaded one.
        for name in ('champions.json', 'augments-ptbr.json', 'launcher.json', 'champion-portraits.zip'):
            before = resource(self.root, name, 'synthetic-fallback')
            self.assertEqual(before.read_bytes(), f'synthetic {G_BUNDLED} {name}'.encode())
        service = DataUpdateService(self.root, fetcher=self.fetcher_for(G1), game_running=lambda: False)
        self.assertTrue(service.check())
        service.game_process = False  # what the background loop records from game_running()
        self.assertTrue(service.apply_if_idle('connected'))
        for name in ('champions.json', 'augments-ptbr.json', 'launcher.json', 'champion-portraits.zip'):
            after = resource(self.root, name, 'synthetic-fallback')
            self.assertEqual(after.read_bytes(), f'synthetic {G1} {name}'.encode())

    def fetcher_for(self, generation):
        entry, payload = synthetic_release(generation, '2026-12-01T00:00:00+00:00')
        return FakeFetcher({INDEX_URL: json.dumps(synthetic_index(entry)).encode(),
                            entry['url']: payload})


# ---------------------------------------------------------------- when the swap may happen

class SwapOnlyOutsideSelectAndMatch(unittest.TestCase):
    def test_idle_states_allow_swap(self):
        self.assertTrue(may_apply('connected', False))
        self.assertTrue(may_apply('offline', False))

    def test_busy_or_unknown_states_block_swap(self):
        for state in ('select', 'game', 'transition', 'connecting', 'unavailable', 'other_queue'):
            with self.subTest(state=state):
                self.assertFalse(may_apply(state, False))

    def test_running_match_blocks_swap(self):
        self.assertFalse(may_apply('connected', True))
        self.assertFalse(may_apply('offline', True))


class MatchProcessDetection(unittest.TestCase):
    class Result:
        def __init__(self, returncode, stdout):
            self.returncode, self.stdout, self.stderr = returncode, stdout, ''

    def test_unknown_process_state_counts_as_running(self):
        with mock.patch('tools.system_process.run', return_value=self.Result(1, '')):
            self.assertTrue(league_game_running())

    def test_running_match_detected(self):
        out = '"League of Legends.exe","1234","Console","1","1.000.000 K"\n'
        with mock.patch('tools.system_process.run', return_value=self.Result(0, out)):
            self.assertTrue(league_game_running())

    def test_no_match_process(self):
        out = 'INFO: No tasks are running which match the specified criteria.\n'
        with mock.patch('tools.system_process.run', return_value=self.Result(0, out)):
            self.assertFalse(league_game_running())


class ServiceSwapsOnlyWhenIdle(Sandbox):
    def setUp(self):
        super().setUp()
        entry, payload = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        self.fetcher = FakeFetcher({INDEX_URL: json.dumps(synthetic_index(entry)).encode(),
                                    entry['url']: payload})
        self.service = DataUpdateService(self.root, fetcher=self.fetcher, game_running=lambda: False)
        self.assertTrue(self.service.check())
        self.assertTrue(self.service.staged())

    def test_check_stages_without_switching(self):
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_unknown_match_process_blocks_swap(self):
        # Fresh service: the match process was never checked -> unknown -> no swap.
        fresh = DataUpdateService(self.root, fetcher=self.fetcher, game_running=lambda: False)
        self.assertFalse(fresh.apply_if_idle('connected'))
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_busy_states_do_not_switch(self):
        self.service.game_process = False
        for state in ('select', 'game', 'transition', 'connecting', 'unavailable', 'other_queue'):
            with self.subTest(state=state):
                self.assertFalse(self.service.apply_if_idle(state))
                self.assertEqual(self.active_generation(), G_BUNDLED)
                self.assertTrue(self.service.staged())

    def test_match_running_does_not_switch(self):
        self.service.game_process = True
        self.assertFalse(self.service.apply_if_idle('connected'))
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_connected_switches(self):
        self.service.game_process = False
        self.assertTrue(self.service.apply_if_idle('connected'))
        self.assertEqual(self.active_generation(), G1)

    def test_offline_switches(self):
        self.service.game_process = False
        self.assertTrue(self.service.apply_if_idle('offline'))
        self.assertEqual(self.active_generation(), G1)


class ServiceDownloadsOnlyFromRepositoryReleases(Sandbox):
    def test_foreign_url_in_index_is_never_fetched(self):
        entry, payload = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        entry['url'] = f'https://example.com/data-{G1}.zip'
        fetcher = FakeFetcher({INDEX_URL: json.dumps(synthetic_index(entry)).encode(),
                               entry['url']: payload})
        DataUpdateService(self.root, fetcher=fetcher, game_running=lambda: False).check()
        self.assertEqual(fetcher.calls, [INDEX_URL])
        self.assertFalse(DataUpdateService(self.root, demo=True).staged())

    def test_index_url_is_fixed_release(self):
        self.assertEqual(INDEX_URL, REPO_DOWNLOAD+'data-latest/data-index.json')

    def test_index_of_other_kind_stages_nothing(self):
        entry, payload = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        index = synthetic_index(entry)
        index['kind'] = 'synthetic-other'
        fetcher = FakeFetcher({INDEX_URL: json.dumps(index).encode(), entry['url']: payload})
        DataUpdateService(self.root, fetcher=fetcher, game_running=lambda: False).check()
        self.assertFalse(DataUpdateService(self.root, demo=True).staged())
        self.assertEqual(self.active_generation(), G_BUNDLED)


# ---------------------------------------------------------------- background schedule

class BackgroundSchedule(Sandbox):
    def test_intervals(self):
        self.assertTrue(0 < FIRST_CHECK <= 60)          # "alguns segundos depois"
        self.assertEqual(CHECK_INTERVAL, 3*3600)        # ~3 h
        self.assertEqual(RETRY_INTERVAL, 30*60)         # ~30 min after failure

    def run_loop(self, fetcher):
        service = DataUpdateService(self.root, fetcher=fetcher, game_running=lambda: False)
        delays = []

        def fake_wait(delay):
            delays.append(delay)
            return len(delays) > 2  # stop on the third wait

        service.stop = mock.Mock()
        service.stop.wait.side_effect = fake_wait
        service.stop.is_set.return_value = False
        service.run()
        return delays

    def test_failure_retries_sooner(self):
        # first check after FIRST_CHECK, fails -> RETRY, fails again -> RETRY
        self.assertEqual(self.run_loop(FakeFetcher(fail=True))[:3],
                         [FIRST_CHECK, RETRY_INTERVAL, RETRY_INTERVAL])

    def test_success_waits_regular_interval(self):
        fetcher = FakeFetcher({INDEX_URL: json.dumps(synthetic_index()).encode()})
        self.assertEqual(self.run_loop(fetcher)[:3], [FIRST_CHECK, CHECK_INTERVAL, CHECK_INTERVAL])


class DemoDownloadsNothing(Sandbox):
    def test_demo_start_does_not_fetch(self):
        entry, payload = synthetic_release(G1, '2026-12-01T00:00:00+00:00')
        fetcher = FakeFetcher({INDEX_URL: json.dumps(synthetic_index(entry)).encode(),
                               entry['url']: payload})
        with mock.patch.object(data_updates, 'FIRST_CHECK', 0):
            service = DataUpdateService(self.root, demo=True, fetcher=fetcher, game_running=lambda: False)
            service.start()
            time.sleep(0.5)
            service.stop.set()
        self.assertEqual(fetcher.calls, [])
        self.assertFalse(service.staged())


# ---------------------------------------------------------------- "Dados de DD/MM · patch"

class DataLineDescribesActivePack(unittest.TestCase):
    def manifest(self, sources, created='2026-11-25T12:00:00+00:00'):
        return json.loads(synthetic_pack_files(G1, created, sources=sources)['manifest.json'])

    def test_date_and_aramkit_patch(self):
        self.assertEqual(describe(self.manifest({'aramkit': {'patches': ['16.23']}})),
                         'Dados de 25/11 · 16.23')

    def test_patch_kept_as_published_no_16_to_26_conversion(self):
        self.assertEqual(describe(self.manifest({'aramkit': {'patches': ['16.23']}})).split(' · ')[1],
                         '16.23')
        self.assertEqual(describe(self.manifest({'aramkit': {'patches': ['26.23']}})),
                         'Dados de 25/11 · 26.23')

    def test_patch_comes_from_aramkit_only(self):
        self.assertEqual(describe(self.manifest({'aramkit': {'patches': ['16.23']},
                                                 'blitz': {'patches': ['26.24']},
                                                 'opgg': {'patches': ['26.24']}})),
                         'Dados de 25/11 · 16.23')

    def test_no_patch_when_aramkit_absent(self):
        self.assertEqual(describe(self.manifest({'blitz': {'patches': ['26.24']}})), 'Dados de 25/11')

    def test_no_patch_when_aramkit_has_no_patch(self):
        self.assertEqual(describe(self.manifest({'aramkit': {'patches': []}})), 'Dados de 25/11')

    def test_no_patch_when_ambiguous(self):
        self.assertEqual(describe(self.manifest({'aramkit': {'patches': ['16.22', '16.23']}})),
                         'Dados de 25/11')

    def test_no_manifest_gives_no_line(self):
        self.assertIsNone(describe(None))


# ---------------------------------------------------------------- revised spec: created_at must match

class CreatedAtMustMatchIndex(Sandbox):
    """Index announces 02/12 but the manifest inside the zip says 01/12 -> rejected on download."""

    announced = '2026-12-02T00:00:00+00:00'
    inside = '2026-12-01T00:00:00+00:00'

    def mismatched(self):
        files = synthetic_pack_files(G1, self.inside)
        payload = synthetic_zip(files)
        return synthetic_entry(G1, self.announced, payload, files['manifest.json']), payload

    def user_files(self):
        return [p for p in self.user.rglob('*') if p.is_file()]

    def test_stage_rejects_and_leaves_nothing_in_user_folder(self):
        entry, payload = self.mismatched()
        self.store.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(Exception):
            stage(entry, self.store, FakeFetcher({entry['url']: payload}))
        self.assertEqual(self.user_files(), [])
        self.assertFalse(DataUpdateService(self.root, demo=True).staged())
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_service_check_stages_nothing(self):
        entry, payload = self.mismatched()
        fetcher = FakeFetcher({INDEX_URL: json.dumps(synthetic_index(entry)).encode(), entry['url']: payload})
        service = DataUpdateService(self.root, fetcher=fetcher, game_running=lambda: False)
        service.check()
        self.assertFalse(service.staged())
        self.assertEqual(self.user_files(), [])
        service.game_process = False
        self.assertFalse(service.apply_if_idle('connected'))
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_matching_created_at_is_staged(self):
        # Control: same pack, index announces the manifest's own created_at.
        files = synthetic_pack_files(G1, self.inside)
        payload = synthetic_zip(files)
        entry = synthetic_entry(G1, self.inside, payload, files['manifest.json'])
        self.store.mkdir(parents=True, exist_ok=True)
        stage(entry, self.store, FakeFetcher({entry['url']: payload}))
        self.assertTrue(DataUpdateService(self.root, demo=True).staged())


# ---------------------------------------------------------------- revised spec: rollback

class SyntheticLoadError(Exception):
    pass


class RollbackAfterFailedLoad(Sandbox):
    created1 = '2026-12-01T00:00:00+00:00'
    created2 = '2026-12-02T00:00:00+00:00'

    def service_offering(self, *releases):
        """Service whose fetcher serves an index with the given (generation, created_at)."""
        responses, entries = {}, []
        for generation, created in releases:
            entry, payload = synthetic_release(generation, created)
            responses[entry['url']] = payload
            entries.append(entry)
        responses[INDEX_URL] = json.dumps(synthetic_index(*entries)).encode()
        self.fetcher = FakeFetcher(responses)
        service = DataUpdateService(self.root, fetcher=self.fetcher, game_running=lambda: False)
        service.game_process = False
        return service

    def apply(self, service):
        self.assertTrue(service.check())
        self.assertTrue(service.staged())
        self.assertTrue(service.apply_if_idle('connected'))

    def test_without_previous_download_returns_to_bundled(self):
        service = self.service_offering((G1, self.created1))
        self.apply(service)
        self.assertEqual(self.active_generation(), G1)
        service.reject_active(SyntheticLoadError('synthetic'))
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_with_previous_download_returns_to_it(self):
        self.install(G1, self.created1)
        service = self.service_offering((G2, self.created2))
        self.apply(service)
        self.assertEqual(self.active_generation(), G2)
        service.reject_active(SyntheticLoadError('synthetic'))
        self.assertEqual(self.active_generation(), G1)

    def test_rollback_function_previous_download(self):
        self.install(G1, self.created1)
        self.install(G2, self.created2)
        rollback(self.store)
        self.assertEqual(self.active_generation(), G1)

    def test_rollback_function_without_previous_goes_to_bundled(self):
        self.install(G1, self.created1)
        rollback(self.store)
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_state_becomes_error_with_exception_type(self):
        service = self.service_offering((G1, self.created1))
        self.apply(service)
        service.reject_active(SyntheticLoadError('synthetic'))
        snapshot = service.snapshot()
        self.assertEqual(snapshot['state'], 'error')
        self.assertEqual(snapshot['error_type'], 'SyntheticLoadError')

    def test_rejected_generation_not_offered_again_in_session(self):
        service = self.service_offering((G1, self.created1))
        self.apply(service)
        service.reject_active(SyntheticLoadError('synthetic'))
        service.check()
        self.assertFalse(service.staged())
        self.assertFalse(service.apply_if_idle('connected'))
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_other_generation_still_offered_after_rejection(self):
        # G1 (02/12) rejected; G2 (01/12) is still newer than bundled (20/11) and valid.
        service = self.service_offering((G1, self.created2), (G2, self.created1))
        self.apply(service)
        self.assertEqual(self.active_generation(), G1)
        service.reject_active(SyntheticLoadError('synthetic'))
        self.assertTrue(service.check())
        self.assertTrue(service.staged())
        self.assertTrue(service.apply_if_idle('connected'))
        self.assertEqual(self.active_generation(), G2)


# ---------------------------------------------------------------- launcher integration (no Tk)

class LauncherTickSwitchesAndReloads(Sandbox):
    """Launcher.tick called on a stand-in object: no Tk root/window is created. Only the data
    update step is under test; the rest of tick runs against mocks."""

    def setUp(self):
        super().setUp()
        from tools.launcher.window import Launcher
        self.Launcher = Launcher
        self.events = []
        self.fail = set()

    def offer(self, generation, created):
        entry, payload = synthetic_release(generation, created)
        fetcher = FakeFetcher({INDEX_URL: json.dumps(synthetic_index(entry)).encode(), entry['url']: payload})
        service = DataUpdateService(self.root, fetcher=fetcher, game_running=lambda: False)
        service.game_process = False
        self.assertTrue(service.check())
        return service

    def fake_launcher(self, service):
        fake = mock.MagicMock()
        fake.stop.is_set.return_value = False
        fake.install_ready = False
        fake.demo = False
        fake.root = self.root
        fake.data_updates = service
        fake.service.snapshot.return_value = {'state': 'connected', 'phase': 'Lobby'}
        fake.updates.snapshot.return_value = {'state': 'idle', 'message': ''}
        fake.manifest = {'generation': 'synthetic'}
        fake.overlay_active = True
        fake.in_game = False
        fake.previous_phase = None

        def reload_data():
            generation = self.active_generation()
            self.events.append(('reload', generation))
            if ('reload', generation) in self.fail:
                raise SyntheticLoadError('launcher')

        def on_data():
            generation = self.active_generation()
            self.events.append(('overlay', generation))
            if ('overlay', generation) in self.fail:
                raise SyntheticLoadError('overlay')

        fake.reload_data.side_effect = reload_data
        fake.on_data = on_data
        return fake

    def tick(self, fake):
        self.Launcher.tick(fake)

    def test_switch_reloads_launcher_then_notifies_overlay(self):
        fake = self.fake_launcher(self.offer(G1, '2026-12-01T00:00:00+00:00'))
        self.tick(fake)
        self.assertEqual(self.events, [('reload', G1), ('overlay', G1)])

    def test_no_reload_when_nothing_staged(self):
        service = DataUpdateService(self.root, fetcher=FakeFetcher(), game_running=lambda: False)
        service.game_process = False
        fake = self.fake_launcher(service)
        self.tick(fake)
        self.assertEqual(self.events, [])

    def assert_everything_back_on(self, generation, service):
        self.assertEqual(self.active_generation(), generation)
        reloads = [g for kind, g in self.events if kind == 'reload']
        overlays = [g for kind, g in self.events if kind == 'overlay']
        # Last load of launcher and overlay both from the rolled-back pack.
        self.assertEqual(reloads[-1], generation)
        self.assertEqual(overlays[-1], generation)
        self.assertGreater(self.events.index(('overlay', generation)), self.events.index(('reload', generation)))
        self.assertEqual(service.snapshot()['state'], 'error')
        self.assertEqual(service.snapshot()['error_type'], 'SyntheticLoadError')

    def test_launcher_failing_to_load_rolls_back_to_bundled(self):
        service = self.offer(G1, '2026-12-01T00:00:00+00:00')
        fake = self.fake_launcher(service)
        self.fail.add(('reload', G1))
        self.tick(fake)
        self.assert_everything_back_on(G_BUNDLED, service)
        self.assertNotIn(('overlay', G1), self.events)  # overlay never told to use the rejected pack

    def test_overlay_failing_to_load_rolls_back_and_launcher_reloads_too(self):
        service = self.offer(G1, '2026-12-01T00:00:00+00:00')
        fake = self.fake_launcher(service)
        self.fail.add(('overlay', G1))
        self.tick(fake)
        self.assert_everything_back_on(G_BUNDLED, service)

    def test_failure_rolls_back_to_previous_download(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')
        service = self.offer(G2, '2026-12-02T00:00:00+00:00')
        fake = self.fake_launcher(service)
        self.fail.add(('reload', G2))
        self.tick(fake)
        self.assert_everything_back_on(G1, service)

    def test_rejected_pack_not_applied_again_in_later_ticks(self):
        service = self.offer(G1, '2026-12-01T00:00:00+00:00')
        fake = self.fake_launcher(service)
        self.fail.add(('reload', G1))
        self.tick(fake)
        self.events.clear()
        service.check()
        self.tick(fake)
        self.assertEqual(self.events, [])
        self.assertEqual(self.active_generation(), G_BUNDLED)


class LauncherReloadDataReadsActivePack(Sandbox):
    def test_reload_rereads_data_export_and_data_line(self):
        from tools.launcher import window
        # Created 12:00 UTC so the DD/MM is the same in any Brazilian time zone.
        self.install(G1, '2026-12-01T12:00:00+00:00')
        fake = mock.MagicMock()
        fake.root = self.root
        fake.show_data_label = lambda: window.Launcher.show_data_label(fake)
        export = ({'generation': 'synthetic-sets'}, {'generation': 'synthetic-sets'})
        with mock.patch.object(window, 'ChampionData') as data, \
                mock.patch.object(window, 'load_export', return_value=export) as load:
            window.Launcher.reload_data(fake)
        data.assert_called_with(self.root)
        load.assert_called_with(self.root)
        self.assertEqual((fake.bundle, fake.manifest), export)
        fake.data_label.configure.assert_called_with(text='Dados de 01/12 · 16.23')


# ---------------------------------------------------------------- active pack: bundled vs downloaded

class ActivePackChoiceDirect(Sandbox):
    """Downloaded pack written by hand in the user folder (no stage()), to test active_pack alone."""

    def write_download(self, generation, created, version='overlay-data-pack-5', pointer_hash=None,
                       manifest_generation=None, pointer_text=None):
        files = synthetic_pack_files(generation, created, version=version,
                                     manifest_generation=manifest_generation)
        folder = self.store/'runs'/generation
        folder.mkdir(parents=True)
        for name, data in files.items():
            (folder/name).write_bytes(data)
        (self.store/'current.json').write_text(pointer_text if pointer_text is not None else json.dumps(
            {'generation': generation, 'manifest_sha256': pointer_hash or sha(files['manifest.json'])}))

    def test_newer_download_wins(self):
        self.write_download(G1, '2026-11-21T00:00:00+00:00')   # bundled 20/11 12:00
        self.assertEqual(self.active_generation(), G1)

    def test_older_download_loses_to_bundled(self):
        self.write_download(G1, '2026-11-19T00:00:00+00:00')
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_created_at_compared_as_instants_with_offsets(self):
        # 20/11 10:00-03:00 == 20/11 13:00 UTC, newer than bundled 20/11 12:00 UTC
        # (textually '2026-11-20T10' < '2026-11-20T12').
        self.write_download(G1, '2026-11-20T10:00:00-03:00')
        self.assertEqual(self.active_generation(), G1)

    def test_unsupported_format_download_ignored_even_if_newer(self):
        self.write_download(G1, '2026-12-01T00:00:00+00:00', version='overlay-data-pack-4')
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_pointer_hash_mismatch_ignored(self):
        self.write_download(G1, '2026-12-01T00:00:00+00:00', pointer_hash='0'*64)
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_garbage_pointer_ignored(self):
        self.write_download(G1, '2026-12-01T00:00:00+00:00', pointer_text='synthetic garbage {')
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_manifest_generation_differs_from_pointer_ignored(self):
        self.write_download(G1, '2026-12-01T00:00:00+00:00', manifest_generation=G2)
        self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_download_ignored_in_source_checkout_without_flag(self):
        self.write_download(G1, '2026-12-01T00:00:00+00:00')
        with mock.patch.dict(os.environ):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            self.assertEqual(self.active_generation(), G_BUNDLED)

    def test_download_used_by_installed_app_without_flag(self):
        self.write_download(G1, '2026-12-01T00:00:00+00:00')
        with mock.patch.dict(os.environ), mock.patch('sys.frozen', True, create=True):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            self.assertEqual(self.active_generation(), G1)


# ---------------------------------------------------------------- watcher follows the active pack

class FakeStop:
    """Stand-in for the watcher's stop event: each wait() is one loop turn; scripted actions run
    between turns; stops after `limit` turns."""

    def __init__(self, limit, actions):
        self.turn, self.limit, self.actions = 0, limit, actions

    def is_set(self):
        return self.turn >= self.limit

    def wait(self, delay=None):
        self.turn += 1
        action = self.actions.get(self.turn)
        if action:
            action()
        return self.is_set()


class WatcherReloadsArsenalsWhenPackChanges(Sandbox):
    """load_export/Importer/Lcu are replaced by fakes that follow the documented contract:
    load_export returns (bundle, manifest) with manifest['runtime_generation'] = active pack."""

    def setUp(self):
        super().setUp()
        from tools.items import watcher
        self.watcher = watcher
        self.exports, self.imports = [], []
        self.context = None
        test = self

        def fake_load_export(root, *a, **kw):
            pack = active_pack(Path(root), verify_files=False)
            generation = pack[1]['generation']
            test.exports.append(generation)
            bundle = {'generation': 'sets-'+generation[:4], 'itemSets': [], 'synthetic_pack': generation}
            return bundle, {'generation': bundle['generation'], 'champions': 1, 'sets': 0,
                            'runtime_generation': generation}

        class FakeImporter:
            def __init__(self, bundle, root=None):
                self.bundle = bundle

            def sync(self, client, champion_id, map_id, context_guard=None):
                test.imports.append(self.bundle['synthetic_pack'])
                return {'champion_id': champion_id, 'synthetic': True}

        clock = iter(range(0, 10_000))
        for name, value in (('load_export', fake_load_export), ('Importer', FakeImporter),
                            ('Lcu', lambda *a, **k: object()),
                            ('champion_context', lambda client: test.context),
                            ('time', types.SimpleNamespace(monotonic=lambda: float(next(clock))))):
            patcher = mock.patch.object(watcher, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_watcher(self, limit, actions):
        self.watcher.ItemSetWatcher(FakeStop(limit, actions), root=self.root).run()

    def switch_to_g1(self):
        self.install(G1, '2026-12-01T00:00:00+00:00')

    def test_reloads_before_importing_after_switch(self):
        # Turn 0-1: no Mayhem champion; after turn 2 the pack switches and the select starts.
        def switch_and_select():
            self.switch_to_g1()
            self.context = {'champion_id': 1, 'map_id': 12}
        self.run_watcher(8, {2: switch_and_select})
        self.assertEqual(self.exports[0], G_BUNDLED)
        self.assertIn(G1, self.exports)
        self.assertTrue(self.imports, 'synthetic champion was never imported')
        self.assertEqual(set(self.imports), {G1})

    def test_switch_between_detection_and_import_uses_new_pack(self):
        # Champion seen on turn 0 (pending); pack switches before the import would happen.
        self.context = {'champion_id': 1, 'map_id': 12}
        self.run_watcher(8, {1: self.switch_to_g1})
        self.assertTrue(self.imports, 'synthetic champion was never imported')
        self.assertNotIn(G_BUNDLED, self.imports)
        self.assertEqual(set(self.imports), {G1})


if __name__ == '__main__':
    unittest.main()
