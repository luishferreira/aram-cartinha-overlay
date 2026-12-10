"""Testes de especificação do canal de dados de Arena: app (tools.arena.channel), servidor
(tools.arena.publish) e job diário (tools.arena.daily).

Fonte das expectativas: pedido do coordenador (regras 1 a 8 do canal de Arena) e
docs/arena/design.md (seção do canal: verificação no app, escolha do pacote, troca, publicação,
ordem zip -> índice -> remoção de pacotes com mais de 14 dias, job diário sem ativar nada).

Tudo sintético e isolado:
- pacotes reais montados a partir da rodada sintética de tests/test_spec_arena_pipeline.py
  (rodada -> pipeline.build -> runtime.build), em pasta temporária dentro de data/test-tmp;
- fetchers falsos (url, limit -> bytes) e cliente GitHub falso; nenhuma rede;
- pasta do usuário via ARAM_CARTINHA_USER_DIR temporário; nenhuma janela Tk.
"""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import zipfile

from tools.arena import channel, daily, pipeline, publish, runtime
from tools.arena.runtime_reader import SCHEMA_VERSION
from tests.test_spec_arena_pipeline import ROOT, SyntheticRound

TMP_PARENT = ROOT / 'data' / 'test-tmp'
DATABASE = 'arena-runtime.sqlite'
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fake_gen(i):
    return f'{i:024x}'


def make_zip(files):
    """files: lista de (nome, bytes) na ordem dada."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return buffer.getvalue()


def http_404(url):
    return urllib.error.HTTPError(url, 404, 'Not Found', {}, None)


class FakeFetcher:
    """url, limit -> bytes; registra as chamadas; URL desconhecida = 404."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []

    def __call__(self, url, limit):
        self.calls.append(url)
        if url not in self.routes:
            raise http_404(url)
        return self.routes[url]

    def count(self, url):
        return self.calls.count(url)


class FakeGitHub:
    """Registra a ordem das chamadas release/upload/prune; guarda os bytes enviados."""

    def __init__(self):
        self.calls = []
        self.uploads = {}

    def release(self):
        self.calls.append(('release',))
        return {'id': 7}

    def upload(self, release, path, name, content_type):
        self.calls.append(('upload', name))
        self.uploads[name] = Path(path).read_bytes()

    def prune(self, release, keep):
        self.calls.append(('prune', frozenset(keep)))
        return []


# --- pacotes sintéticos (montados uma vez por módulo) -------------------------------------

class Pack:
    def __init__(self, folder, manifest):
        self.folder = Path(folder)
        self.generation = manifest['generation']
        self.created_at = manifest['research_built_at']
        self.manifest_bytes = (self.folder / 'manifest.json').read_bytes()
        self.db_bytes = (self.folder / DATABASE).read_bytes()
        self.manifest_sha256 = sha(self.manifest_bytes)
        self.zip = make_zip([('manifest.json', self.manifest_bytes), (DATABASE, self.db_bytes)])

    def entry(self, **change):
        # esquema do índice = esquema do pacote (design.md "Canal e publicação")
        value = {'generation': self.generation, 'runtime_schema': json.loads(self.manifest_bytes)['schema_version'],
                 'created_at': self.created_at, 'url': channel.asset_url(self.generation),
                 'sha256': sha(self.zip), 'bytes': len(self.zip), 'manifest_sha256': self.manifest_sha256}
        value.update(change)
        return value

    def manifest(self):
        return json.loads(self.manifest_bytes)


PACKS = {}
_MODULE_TMP = None
PACK_RUNTIME = None


def index_of(*entries):
    return {'schema_version': 1, 'kind': 'arena-cartinha-data-index', 'packs': list(entries)}


def index_bytes(*entries):
    return json.dumps(index_of(*entries)).encode('utf-8')


def _build_pack(base, name, built_at, games):
    """Rodada sintética; `games` muda um valor da Blitz para o conteúdo diferir entre pacotes."""
    synthetic = SyntheticRound()
    synthetic.files['blitz/champion-1.json']['data'][0]['data']['num_games'] = games
    synthetic.write(base / 'intake', name)
    with mock.patch('tools.arena.pipeline.now', return_value=built_at):
        research = pipeline.build(name, intake_root=base / 'intake', pipeline_root=base / 'pipeline',
                                  aliases_path=base / 'synthetic-no-aliases.json')
    if not research['ok']:
        raise AssertionError(f'rodada sintética deveria ser limpa: {research["checks"]}')
    # Estes testes são do canal de cartas: pacote de esquema 1, explícito (o padrão agora é 2,
    # que exige itens; os pacotes com itens ficam em tests/test_spec_arena_items_pack.py).
    manifest = runtime.build(research['run_id'], pipeline_root=base / 'pipeline', runtime_root=base / 'runtime',
                             schema=1)
    return Pack(base / 'runtime' / 'runs' / manifest['generation'], manifest)


def setUpModule():
    global _MODULE_TMP, PACK_RUNTIME
    TMP_PARENT.mkdir(parents=True, exist_ok=True)
    _MODULE_TMP = tempfile.TemporaryDirectory(dir=TMP_PARENT, prefix='synthetic-arena-channel-',
                                              ignore_cleanup_errors=True)
    base = Path(_MODULE_TMP.name)
    PACK_RUNTIME = base / 'runtime'
    PACKS['A'] = _build_pack(base, 'synthetic-channel-a', '2026-12-01T10:00:00+00:00', 901)
    PACKS['B'] = _build_pack(base, 'synthetic-channel-b', '2026-12-02T10:00:00+00:00', 902)
    PACKS['C'] = _build_pack(base, 'synthetic-channel-c', '2026-12-03T10:00:00+00:00', 903)
    # mesmo conteúdo de B, pesquisa mais nova (para "conteúdo igual ao publicado")
    PACKS['B2'] = _build_pack(base, 'synthetic-channel-b2', '2026-12-04T10:00:00+00:00', 902)


def tearDownModule():
    if _MODULE_TMP is not None:
        _MODULE_TMP.cleanup()


def file_tree(root):
    root = Path(root)
    if not root.exists():
        return {}
    return {str(p.relative_to(root)): sha(p.read_bytes()) for p in sorted(root.rglob('*')) if p.is_file()}


class ChannelCase(unittest.TestCase):
    def setUp(self):
        TMP_PARENT.mkdir(parents=True, exist_ok=True)
        holder = tempfile.TemporaryDirectory(dir=TMP_PARENT, prefix='synthetic-arena-channel-',
                                             ignore_cleanup_errors=True)
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)

    def install(self, root, pack):
        """Copia o pacote para <root>/runs/<geração> e aponta <root>/current.json para ele."""
        root = Path(root)
        target = root / 'runs' / pack.generation
        target.mkdir(parents=True, exist_ok=True)
        (target / 'manifest.json').write_bytes(pack.manifest_bytes)
        (target / DATABASE).write_bytes(pack.db_bytes)
        (root / 'current.json').write_text(json.dumps({'generation': pack.generation,
                                                       'manifest_sha256': pack.manifest_sha256}), encoding='utf-8')
        return root

    def stage_ok(self, pack, store):
        fetcher = FakeFetcher({channel.asset_url(pack.generation): pack.zip})
        return channel.stage(pack.entry(), store, fetcher)

    def pointer(self, path):
        path = Path(path)
        return json.loads(path.read_text('utf-8')).get('generation') if path.exists() else None


# =========================================================================================
# 1. Índice: channel.select_pack
# =========================================================================================

def synthetic_entry(i, created_at, **change):
    generation = fake_gen(i)
    value = {'generation': generation, 'runtime_schema': SCHEMA_VERSION, 'created_at': created_at,
             'url': channel.asset_url(generation), 'sha256': 'ab' * 32, 'bytes': 1000,
             'manifest_sha256': 'cd' * 32}
    value.update(change)
    return value


# Ativo do mesmo esquema das entradas: na mesma data, esquema 2 é "mais novo" que esquema 1
# (channel.rank), então a comparação só de data precisa de esquemas iguais.
ACTIVE = {'generation': fake_gen(999), 'research_built_at': '2026-12-02T12:00:00+00:00',
          'schema_version': SCHEMA_VERSION}
OLDER_VALID = synthetic_entry(1, '2026-12-03T00:00:00+00:00')   # válido, mais novo que o ativo


class IndexPicksNewestValid(unittest.TestCase):
    def test_newest_compatible_is_chosen(self):
        newest = synthetic_entry(2, '2026-12-05T00:00:00+00:00')
        middle = synthetic_entry(3, '2026-12-04T00:00:00+00:00')
        chosen = channel.select_pack(index_of(OLDER_VALID, newest, middle), ACTIVE)
        self.assertEqual(newest['generation'], chosen['generation'])

    def test_without_active_any_valid_pack_serves(self):
        old = synthetic_entry(4, '2020-01-01T00:00:00+00:00')
        self.assertEqual(old['generation'], channel.select_pack(index_of(old), None)['generation'])

    def test_empty_index_selects_nothing(self):
        self.assertIsNone(channel.select_pack(index_of(), ACTIVE))

    def test_index_of_other_kind_is_an_error(self):
        index = dict(index_of(OLDER_VALID), kind='aram-cartinha-data-index')
        with self.assertRaises(Exception):
            channel.select_pack(index, ACTIVE)


class IndexStrictlyNewerThanActive(unittest.TestCase):
    def test_same_instant_as_active_is_not_newer(self):
        same = synthetic_entry(5, ACTIVE['research_built_at'])
        self.assertIsNone(channel.select_pack(index_of(same), ACTIVE))

    def test_older_than_active_is_ignored(self):
        older = synthetic_entry(6, '2026-12-01T00:00:00+00:00')
        self.assertIsNone(channel.select_pack(index_of(older), ACTIVE))


class IndexComparesCreatedAtAsInstant(unittest.TestCase):
    def test_offset_entry_later_as_instant_is_newer_than_active(self):
        # ativo 12:00Z; 10:00-03:00 = 13:00Z -> mais novo (como texto seria "menor")
        entry = synthetic_entry(7, '2026-12-02T10:00:00-03:00')
        self.assertEqual(entry['generation'], channel.select_pack(index_of(entry), ACTIVE)['generation'])

    def test_offset_entry_earlier_as_instant_is_not_newer(self):
        # 14:00+03:00 = 11:00Z < 12:00Z ativo (como texto seria "maior")
        entry = synthetic_entry(8, '2026-12-02T14:00:00+03:00')
        self.assertIsNone(channel.select_pack(index_of(entry), ACTIVE))

    def test_z_suffix_equals_utc_offset(self):
        # "Z" == "+00:00": mesmo instante do ativo -> não é estritamente mais novo
        entry = synthetic_entry(9, '2026-12-02T12:00:00Z')
        self.assertIsNone(channel.select_pack(index_of(entry), ACTIVE))

    def test_newest_by_instant_not_by_text(self):
        # X: 01:00+05:00 em 03/12 = 20:00Z de 02/12; Y: 18:00-03:00 em 02/12 = 21:00Z -> Y vence
        x = synthetic_entry(10, '2026-12-03T01:00:00+05:00')
        y = synthetic_entry(11, '2026-12-02T18:00:00-03:00')
        self.assertEqual(y['generation'], channel.select_pack(index_of(x, y), ACTIVE)['generation'])


class IndexIgnoresInvalidEntries(unittest.TestCase):
    """Cada entrada inválida é a mais nova; se fosse aceita, venceria OLDER_VALID."""

    def assert_ignored(self, bad, rejected=()):
        chosen = channel.select_pack(index_of(OLDER_VALID, bad), ACTIVE, rejected)
        self.assertEqual(OLDER_VALID['generation'], chosen['generation'])

    def test_other_runtime_schema(self):
        self.assert_ignored(synthetic_entry(20, '2026-12-08T00:00:00+00:00', runtime_schema=SCHEMA_VERSION + 1))

    def test_malformed_generation(self):
        bad = synthetic_entry(21, '2026-12-08T00:00:00+00:00')
        bad.update(generation='not-a-generation', url=channel.asset_url('not-a-generation'))
        self.assert_ignored(bad)

    def test_generation_equal_to_active(self):
        bad = synthetic_entry(999, '2026-12-08T00:00:00+00:00')
        self.assertEqual(ACTIVE['generation'], bad['generation'])
        self.assert_ignored(bad)

    def test_rejected_generation(self):
        bad = synthetic_entry(22, '2026-12-08T00:00:00+00:00')
        self.assert_ignored(bad, rejected={bad['generation']})

    def test_malformed_sha256(self):
        self.assert_ignored(synthetic_entry(23, '2026-12-08T00:00:00+00:00', sha256='abc'))

    def test_malformed_manifest_sha256(self):
        self.assert_ignored(synthetic_entry(24, '2026-12-08T00:00:00+00:00', manifest_sha256='xyz'))

    def test_url_other_than_fixed_release_url(self):
        bad = synthetic_entry(25, '2026-12-08T00:00:00+00:00')
        bad['url'] = 'https://example.invalid/arena-data-' + bad['generation'] + '.zip'
        self.assert_ignored(bad)

    def test_url_of_another_generation(self):
        bad = synthetic_entry(26, '2026-12-08T00:00:00+00:00', url=channel.asset_url(fake_gen(27)))
        self.assert_ignored(bad)

    def test_zero_size(self):
        self.assert_ignored(synthetic_entry(28, '2026-12-08T00:00:00+00:00', bytes=0))

    def test_size_above_limit(self):
        self.assert_ignored(synthetic_entry(29, '2026-12-08T00:00:00+00:00', bytes=channel.PACK_LIMIT + 1))

    def test_size_at_limit_is_accepted(self):
        edge = synthetic_entry(30, '2026-12-08T00:00:00+00:00', bytes=channel.PACK_LIMIT)
        chosen = channel.select_pack(index_of(OLDER_VALID, edge), ACTIVE)
        self.assertEqual(edge['generation'], chosen['generation'])


# =========================================================================================
# 2. Zip: channel.extract
# =========================================================================================

class ZipAcceptsExactlyThePackFiles(ChannelCase):
    def test_exact_pack_files_are_extracted(self):
        target = self.tmp / 'out'
        channel.extract(make_zip([('manifest.json', b'{}'), (DATABASE, b'db')]), target)
        self.assertEqual(b'{}', (target / 'manifest.json').read_bytes())
        self.assertEqual(b'db', (target / DATABASE).read_bytes())

    def assert_rejected(self, files):
        target = self.tmp / 'out'
        with self.assertRaises(Exception):
            channel.extract(make_zip(files), target)
        self.assertEqual({}, file_tree(target), 'zip rejeitado não pode deixar arquivo extraído')

    def test_extra_file_rejects_whole_zip(self):
        self.assert_rejected([('manifest.json', b'{}'), (DATABASE, b'db'), ('extra.txt', b'x')])

    def test_missing_database_rejects(self):
        self.assert_rejected([('manifest.json', b'{}')])

    def test_missing_manifest_rejects(self):
        self.assert_rejected([(DATABASE, b'db')])

    def test_file_inside_folder_rejects(self):
        self.assert_rejected([('pack/manifest.json', b'{}'), (DATABASE, b'db')])

    def test_parent_path_rejects(self):
        self.assert_rejected([('../manifest.json', b'{}'), (DATABASE, b'db')])


# =========================================================================================
# 3. Download: channel.stage
# =========================================================================================

class StageRejectsAndLeavesNothing(ChannelCase):
    def setUp(self):
        super().setUp()
        self.store = self.tmp / 'store'
        self.pack = PACKS['B']

    def assert_rejected(self, entry, payload):
        fetcher = FakeFetcher({entry['url']: payload})
        with self.assertRaises(Exception):
            channel.stage(entry, self.store, fetcher)
        self.assertFalse((self.store / 'staged.json').exists())
        runs = self.store / 'runs'
        leftovers = sorted(p.name for p in runs.iterdir()) if runs.exists() else []
        self.assertEqual([], leftovers, 'pacote rejeitado não pode deixar pasta na loja')

    def test_size_differs_from_index(self):
        self.assert_rejected(self.pack.entry(bytes=len(self.pack.zip) + 1), self.pack.zip)

    def test_sha256_differs_from_index(self):
        self.assert_rejected(self.pack.entry(sha256='0' * 64), self.pack.zip)

    def test_manifest_generation_differs_from_index(self):
        # zip de A anunciado como geração B (hash/tamanho/manifesto/data coerentes com o zip de A)
        a, b = PACKS['A'], self.pack
        entry = a.entry(generation=b.generation, url=channel.asset_url(b.generation))
        self.assert_rejected(entry, a.zip)

    def test_manifest_created_at_differs_from_index(self):
        self.assert_rejected(self.pack.entry(created_at='2026-12-07T10:00:00+00:00'), self.pack.zip)

    def test_manifest_does_not_match_manifest_sha256(self):
        self.assert_rejected(self.pack.entry(manifest_sha256='0' * 64), self.pack.zip)

    def test_tampered_database(self):
        db = bytearray(self.pack.db_bytes)
        db[len(db) // 2] ^= 0xFF
        payload = make_zip([('manifest.json', self.pack.manifest_bytes), (DATABASE, bytes(db))])
        self.assert_rejected(self.pack.entry(sha256=sha(payload), bytes=len(payload)), payload)


class StageSuccessWritesStaged(ChannelCase):
    def test_staged_json_names_the_generation(self):
        store = self.tmp / 'store'
        self.stage_ok(PACKS['B'], store)
        self.assertEqual(PACKS['B'].generation, self.pointer(store / 'staged.json'))
        self.assertTrue((store / 'runs' / PACKS['B'].generation / DATABASE).exists())


class StageNeverDeletesActiveOrPrevious(ChannelCase):
    def tampered_zip(self, pack):
        db = bytearray(pack.db_bytes)
        db[len(db) // 2] ^= 0xFF
        payload = make_zip([('manifest.json', pack.manifest_bytes), (DATABASE, bytes(db))])
        return payload, pack.entry(sha256=sha(payload), bytes=len(payload))

    def restage(self, store, entry, payload):
        try:
            channel.stage(entry, store, FakeFetcher({entry['url']: payload}))
        except Exception:
            pass

    def test_current_generation_folder_survives(self):
        store = self.install(self.tmp / 'store', PACKS['B'])
        before = file_tree(store / 'runs' / PACKS['B'].generation)
        payload, entry = self.tampered_zip(PACKS['B'])
        self.restage(store, entry, payload)
        self.assertEqual(before, file_tree(store / 'runs' / PACKS['B'].generation))

    def test_current_generation_folder_survives_valid_restage(self):
        store = self.install(self.tmp / 'store', PACKS['B'])
        before = file_tree(store / 'runs' / PACKS['B'].generation)
        self.restage(store, PACKS['B'].entry(), PACKS['B'].zip)
        self.assertEqual(before, file_tree(store / 'runs' / PACKS['B'].generation))
        self.assertTrue((store / 'runs' / PACKS['B'].generation).is_dir())

    def test_previous_generation_folder_survives(self):
        store = self.install(self.tmp / 'store', PACKS['C'])
        b = PACKS['B']
        (store / 'runs' / b.generation).mkdir(parents=True)
        (store / 'runs' / b.generation / 'manifest.json').write_bytes(b.manifest_bytes)
        (store / 'runs' / b.generation / DATABASE).write_bytes(b.db_bytes)
        (store / 'previous.json').write_text(json.dumps({'generation': b.generation,
                                                         'manifest_sha256': b.manifest_sha256}), encoding='utf-8')
        before = file_tree(store / 'runs' / b.generation)
        payload, entry = self.tampered_zip(b)
        self.restage(store, entry, payload)
        self.assertEqual(before, file_tree(store / 'runs' / b.generation))


# =========================================================================================
# 4. Ativação e rollback
# =========================================================================================

class ActivateKeepsCurrentAndPrevious(ChannelCase):
    def setUp(self):
        super().setUp()
        self.store = self.tmp / 'store'

    def apply(self, pack):
        self.stage_ok(pack, self.store)
        channel.activate(self.store)

    def test_first_activation_makes_staged_current(self):
        self.apply(PACKS['A'])
        self.assertEqual(PACKS['A'].generation, self.pointer(self.store / 'current.json'))
        self.assertFalse((self.store / 'staged.json').exists())

    def test_second_activation_keeps_previous(self):
        self.apply(PACKS['A'])
        self.apply(PACKS['B'])
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'current.json'))
        self.assertEqual(PACKS['A'].generation, self.pointer(self.store / 'previous.json'))

    def test_only_two_generations_are_kept(self):
        for name in ('A', 'B', 'C'):
            self.apply(PACKS[name])
        folders = sorted(p.name for p in (self.store / 'runs').iterdir())
        self.assertEqual(sorted([PACKS['B'].generation, PACKS['C'].generation]), folders)
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'previous.json'))


class RollbackReturnsToPreviousOrCheckout(ChannelCase):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / 'user'
        self.user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.user),
                                           'ARAM_CARTINHA_DATA_UPDATES': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.store = self.user / 'arena-data-packs'
        self.checkout = self.install(self.tmp / 'checkout', PACKS['A'])

    def apply(self, pack):
        self.stage_ok(pack, self.store)
        channel.activate(self.store)

    def test_rollback_goes_back_to_previous(self):
        self.apply(PACKS['B'])
        self.apply(PACKS['C'])
        channel.rollback(self.store)
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'current.json'))

    def test_rollback_without_previous_goes_back_to_checkout(self):
        self.apply(PACKS['B'])
        self.assertEqual(self.store, Path(channel.active_root(self.checkout)))   # pré-condição
        channel.rollback(self.store)
        self.assertEqual(self.checkout, Path(channel.active_root(self.checkout)))


# =========================================================================================
# 5. channel.active_root
# =========================================================================================

class ActiveRootPicksNewestValid(ChannelCase):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / 'user'
        self.user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.user),
                                           'ARAM_CARTINHA_DATA_UPDATES': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.store = self.user / 'arena-data-packs'

    def test_downloaded_newer_wins(self):
        checkout = self.install(self.tmp / 'checkout', PACKS['A'])
        self.install(self.store, PACKS['B'])
        self.assertEqual(self.store, Path(channel.active_root(checkout)))

    def test_checkout_newer_wins(self):
        checkout = self.install(self.tmp / 'checkout', PACKS['C'])
        self.install(self.store, PACKS['B'])
        self.assertEqual(checkout, Path(channel.active_root(checkout)))

    def test_downloaded_ignored_when_downloads_disabled(self):
        checkout = self.install(self.tmp / 'checkout', PACKS['A'])
        self.install(self.store, PACKS['B'])
        with mock.patch.dict(os.environ):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            self.assertEqual(checkout, Path(channel.active_root(checkout)))

    def test_downloaded_used_when_checkout_has_no_pack(self):
        checkout = self.tmp / 'checkout'
        checkout.mkdir()
        self.install(self.store, PACKS['B'])
        self.assertEqual(self.store, Path(channel.active_root(checkout)))

    def test_invalid_downloaded_pack_is_ignored(self):
        checkout = self.install(self.tmp / 'checkout', PACKS['A'])
        self.install(self.store, PACKS['C'])
        manifest = self.store / 'runs' / PACKS['C'].generation / 'manifest.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')   # não bate com o ponteiro
        self.assertEqual(checkout, Path(channel.active_root(checkout)))

    def test_invalid_checkout_pack_is_ignored(self):
        checkout = self.install(self.tmp / 'checkout', PACKS['C'])
        manifest = checkout / 'runs' / PACKS['C'].generation / 'manifest.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')
        self.install(self.store, PACKS['A'])
        self.assertEqual(self.store, Path(channel.active_root(checkout)))


# =========================================================================================
# 6. channel.ArenaDataUpdates
# =========================================================================================

class UpdatesCase(ChannelCase):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / 'user'
        self.user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.user),
                                           'ARAM_CARTINHA_DATA_UPDATES': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.store = self.user / 'arena-data-packs'
        self.checkout = self.install(self.tmp / 'checkout', PACKS['A'])
        self.fetcher = FakeFetcher()
        self.running = False

    def serve(self, *packs, entries=None):
        entries = entries if entries is not None else [p.entry() for p in packs]
        self.fetcher.routes[channel.index_url()] = index_bytes(*entries)
        for pack in packs:
            self.fetcher.routes[channel.asset_url(pack.generation)] = pack.zip

    def updates(self, checkout=None, game_running=None):
        return channel.ArenaDataUpdates(threading.Event(), checkout or self.checkout, fetcher=self.fetcher,
                                        game_running=game_running or (lambda: self.running))

    def corrupt_database(self, generation):
        path = self.store / 'runs' / generation / DATABASE
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        path.write_bytes(bytes(data))


class CheckStagesNewPack(UpdatesCase):
    def test_new_pack_is_downloaded_and_staged(self):
        self.serve(PACKS['B'])
        self.updates().check()
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'staged.json'))

    def test_no_new_pack_is_current(self):
        self.serve(PACKS['A'])
        updates = self.updates()
        updates.check()
        self.assertEqual('current', updates.snapshot()['state'])
        self.assertFalse((self.store / 'staged.json').exists())


class CheckRejectsFailedPackForTheSession(UpdatesCase):
    def setUp(self):
        super().setUp()
        bad = PACKS['B'].entry(sha256='0' * 64)   # hash bem formado, mas não é o do zip
        self.serve(PACKS['B'], entries=[bad])
        self.updates_ = self.updates()
        self.updates_.check()

    def test_failed_pack_enters_rejected(self):
        self.assertIn(PACKS['B'].generation, self.updates_.rejected)

    def test_failed_pack_is_not_downloaded_again(self):
        url = channel.asset_url(PACKS['B'].generation)
        self.assertEqual(1, self.fetcher.count(url))   # pré-condição: tentou uma vez
        self.updates_.check()
        self.assertEqual(1, self.fetcher.count(url))


class CheckDoesNotReselectApplied(UpdatesCase):
    def test_applied_pack_is_not_selected_again(self):
        self.serve(PACKS['B'])
        updates = self.updates()
        updates.check()
        self.assertTrue(updates.apply_if_idle())   # pré-condição
        url = channel.asset_url(PACKS['B'].generation)
        downloads = self.fetcher.count(url)
        updates.check()
        self.assertEqual(downloads, self.fetcher.count(url))
        self.assertFalse((self.store / 'staged.json').exists())


class ApplyOnlyOutsideMatch(UpdatesCase):
    def setUp(self):
        super().setUp()
        self.serve(PACKS['B'])

    def staged_updates(self, **kw):
        updates = self.updates(**kw)
        updates.check()
        self.assertTrue((self.store / 'staged.json').exists())   # pré-condição
        return updates

    def test_running_match_does_not_switch(self):
        self.running = True
        updates = self.staged_updates()
        self.assertFalse(updates.apply_if_idle())
        self.assertIsNone(self.pointer(self.store / 'current.json'))
        self.assertEqual(0, updates.applied)

    def test_unknown_match_state_does_not_switch(self):
        def unknown():
            raise OSError('estado desconhecido (sintético)')
        updates = self.staged_updates(game_running=unknown)
        self.assertFalse(updates.apply_if_idle())
        self.assertIsNone(self.pointer(self.store / 'current.json'))
        self.assertEqual(0, updates.applied)

    def test_closed_match_switches_and_counts(self):
        updates = self.staged_updates()
        self.assertTrue(updates.apply_if_idle())
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'current.json'))
        self.assertEqual(1, updates.applied)


class FirstPackAppliesEvenDuringMatch(UpdatesCase):
    def test_no_valid_active_pack_applies_with_match_running(self):
        empty = self.tmp / 'empty-checkout'
        empty.mkdir()
        self.running = True
        self.serve(PACKS['B'])
        updates = self.updates(checkout=empty)
        updates.check()
        self.assertTrue(updates.apply_if_idle())
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'current.json'))
        self.assertEqual(1, updates.applied)


class AppliedPackThatDoesNotOpenRollsBack(UpdatesCase):
    def test_unreadable_first_download_returns_to_checkout(self):
        self.serve(PACKS['B'])
        updates = self.updates()
        updates.check()
        self.corrupt_database(PACKS['B'].generation)
        self.assertFalse(updates.apply_if_idle())
        self.assertNotEqual(PACKS['B'].generation, self.pointer(self.store / 'current.json'))
        self.assertEqual(self.checkout, Path(updates.active()))
        self.assertIn(PACKS['B'].generation, updates.rejected)
        self.assertEqual(0, updates.applied)

    def test_unreadable_pack_returns_to_previous_download(self):
        self.serve(PACKS['B'])
        updates = self.updates()
        updates.check()
        self.assertTrue(updates.apply_if_idle())   # pré-condição: B ativo
        self.serve(PACKS['B'], PACKS['C'])
        updates.check()
        self.corrupt_database(PACKS['C'].generation)
        self.assertFalse(updates.apply_if_idle())
        self.assertEqual(PACKS['B'].generation, self.pointer(self.store / 'current.json'))
        self.assertIn(PACKS['C'].generation, updates.rejected)
        self.assertEqual(1, updates.applied)


class ArenaFailuresNeverTouchMayhemData(UpdatesCase):
    def test_failures_and_switches_touch_only_the_arena_store(self):
        mayhem = self.user / 'synthetic-mayhem-data'
        mayhem.mkdir()
        (mayhem / 'current.json').write_text('{"generation": "synthetic"}', encoding='utf-8')
        before = file_tree(mayhem)
        self.serve(PACKS['B'], entries=[PACKS['B'].entry(sha256='0' * 64)])
        self.updates().check()                                  # falha de verificação
        self.serve(PACKS['C'])
        updates = self.updates()
        updates.check()
        self.corrupt_database(PACKS['C'].generation)
        updates.apply_if_idle()                                 # falha ao abrir -> rollback
        self.assertEqual(before, file_tree(mayhem))
        self.assertEqual({'arena-data-packs', 'synthetic-mayhem-data'}, {p.name for p in self.user.iterdir()})


# =========================================================================================
# 7. Publicação: publish.gates e publish.run
# =========================================================================================

def summary_of(pack):
    return publish.summary(pack.folder, pack.manifest())


class GatesCase(ChannelCase):
    def setUp(self):
        super().setUp()
        base = summary_of(PACKS['B'])
        sample = next(v for by_patch in base['patches'].values() for v in (by_patch or {}).values())
        self.sample = sample
        base['rows'] = {'opgg': 100, 'blitz': 100, 'arenasweats': 100}
        base['augments'] = [f'arena-augment:game:{i}' for i in range(1, 21)]
        base['patches'] = {s: {'26.10': sample} for s in ('opgg', 'blitz', 'arenasweats')}
        self.previous = base
        self.candidate = copy.deepcopy(base)
        self.candidate['created_at'] = '2026-12-05T10:00:00+00:00'
        self.assertGreater(self.candidate['created_at'], self.previous['created_at'])

    def ok(self, first=False, previous='same'):
        checks = publish.gates(self.candidate, self.previous if previous == 'same' else previous, first)
        return all(c['ok'] for c in checks), checks

    def patch(self, summary, source, patch):
        summary['patches'][source] = {patch: self.sample}


class GatesBaseline(GatesCase):
    def test_newer_identical_candidate_passes(self):
        self.assertTrue(self.ok()[0])


class GatesAllSourcesPresent(GatesCase):
    def test_source_without_rows_fails(self):
        self.candidate['rows']['arenasweats'] = 0
        self.assertFalse(self.ok()[0])

    def test_source_missing_fails(self):
        del self.candidate['rows']['blitz']
        self.assertFalse(self.ok()[0])

    def test_missing_source_fails_even_on_first_publication(self):
        del self.candidate['rows']['opgg']
        self.assertFalse(self.ok(first=True, previous=None)[0])


class GatesFirstPublicationIsExplicit(GatesCase):
    def test_no_published_pack_without_first_fails(self):
        self.assertFalse(self.ok(first=False, previous=None)[0])

    def test_no_published_pack_with_first_passes(self):
        self.assertTrue(self.ok(first=True, previous=None)[0])


class GatesAgainstPublished(GatesCase):
    def test_not_newer_fails(self):
        self.candidate['created_at'] = self.previous['created_at']
        self.assertFalse(self.ok()[0])

    def test_older_fails(self):
        self.candidate['created_at'] = '2026-11-01T10:00:00+00:00'
        self.assertFalse(self.ok()[0])

    def test_losing_exactly_ten_percent_rows_passes(self):
        self.candidate['rows']['blitz'] = 90   # 10/100 = 10%, não é "mais de 10%"
        self.assertTrue(self.ok()[0])

    def test_losing_more_than_ten_percent_rows_fails(self):
        self.candidate['rows']['blitz'] = 89   # 11%
        self.assertFalse(self.ok()[0])

    def test_losing_a_champion_fails(self):
        source = next(s for s, c in self.previous['champions'].items() if c)
        self.candidate['champions'][source] = self.previous['champions'][source][1:]
        self.assertFalse(self.ok()[0])

    def test_ten_percent_cards_gone_passes(self):
        self.candidate['augments'] = self.previous['augments'][2:]   # 2/20 = 10%
        self.assertTrue(self.ok()[0])

    def test_more_than_ten_percent_cards_gone_fails(self):
        self.candidate['augments'] = self.previous['augments'][3:]   # 3/20 = 15%
        self.assertFalse(self.ok()[0])

    def test_source_patch_going_back_fails(self):
        self.patch(self.candidate, 'opgg', '26.9')   # 26.9 < 26.10 (numérico, não texto)
        self.assertFalse(self.ok()[0])


class GatesRelaxedWhenSourcePatchAdvances(GatesCase):
    def setUp(self):
        super().setUp()
        self.patch(self.candidate, 'opgg', '26.11')

    def test_row_loss_passes_and_is_recorded(self):
        self.candidate['rows']['opgg'] = 40
        ok, checks = self.ok()
        self.assertTrue(ok, checks)
        self.assertIn('relaxed', json.dumps(checks))

    def test_champion_loss_passes_and_is_recorded(self):
        self.candidate['champions']['opgg'] = []
        ok, checks = self.ok()
        self.assertTrue(ok, checks)
        self.assertIn('relaxed', json.dumps(checks))

    def test_relaxation_is_per_source(self):
        self.candidate['rows']['blitz'] = 40   # blitz não mudou de patch
        self.assertFalse(self.ok()[0])

    def test_numeric_patch_advance_is_relaxed(self):
        self.patch(self.previous, 'opgg', '26.9')
        self.patch(self.candidate, 'opgg', '26.10')   # 26.10 > 26.9
        self.candidate['rows']['opgg'] = 40
        self.assertTrue(self.ok()[0])


class GatesUnknownPatchNeverBlocks(GatesCase):
    def test_unknown_candidate_patch(self):
        self.candidate['patches'] = {}
        self.assertTrue(self.ok()[0])

    def test_unknown_published_patch(self):
        self.previous['patches'] = {}
        self.assertTrue(self.ok()[0])

    def test_unparseable_candidate_patch(self):
        self.patch(self.candidate, 'blitz', 'desconhecido')
        self.assertTrue(self.ok()[0])


class PublishCase(ChannelCase):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        self.fetcher = FakeFetcher()

    def publish_previous(self, *entries_and_packs):
        entries = [e if isinstance(e, dict) else e.entry() for e in entries_and_packs]
        self.fetcher.routes[channel.index_url()] = index_bytes(*entries)
        for item in entries_and_packs:
            if isinstance(item, Pack):
                self.fetcher.routes[channel.asset_url(item.generation)] = item.zip

    def run_publish(self, pack, **kw):
        kw.setdefault('first', False)
        return publish.run(pack.generation, runtime_root=PACK_RUNTIME, fetcher=self.fetcher,
                           github=self.github, now=NOW, work=self.tmp / 'work', **kw)


class PublishRunDoesNotPublish(PublishCase):
    def test_without_publish_flag(self):
        report = self.run_publish(PACKS['C'], first=True, publish=False)
        self.assertTrue(report['ok'], report['checks'])   # pré-condição: checks passam
        self.assertFalse(report['published'])
        self.assertEqual([], self.github.calls)

    def test_with_failed_check(self):
        report = self.run_publish(PACKS['C'], first=False, publish=True)   # nada publicado, sem first
        self.assertFalse(report['ok'])
        self.assertFalse(report['published'])
        self.assertEqual([], self.github.calls)

    def test_with_content_equal_to_published(self):
        self.assertEqual(PACKS['B'].manifest()['content_sha256'], PACKS['B2'].manifest()['content_sha256'],
                         'fixture: B2 deveria ter o mesmo conteúdo de B')
        self.publish_previous(PACKS['B'])
        report = self.run_publish(PACKS['B2'], publish=True)
        self.assertTrue(report['unchanged'])
        self.assertFalse(report['published'])
        self.assertEqual([], self.github.calls)


class PublishRunPublishes(PublishCase):
    def setUp(self):
        super().setUp()
        old = synthetic_entry(50, (NOW - timedelta(days=15)).isoformat())     # fora da retenção (14 dias)
        recent = synthetic_entry(51, (NOW - timedelta(days=13)).isoformat())  # dentro
        self.old, self.recent = old, recent
        self.publish_previous(PACKS['B'], old, recent)
        self.report = self.run_publish(PACKS['C'], publish=True)

    def uploaded_index(self):
        return json.loads(self.github.uploads[channel.INDEX_NAME])

    def test_published(self):
        self.assertTrue(self.report['ok'], self.report['checks'])
        self.assertTrue(self.report['published'])

    def test_zip_before_index_before_prune(self):
        sequence = [c[1] if c[0] == 'upload' else c[0] for c in self.github.calls if c[0] != 'release']
        self.assertEqual([f'arena-data-{PACKS["C"].generation}.zip', channel.INDEX_NAME, 'prune'], sequence)

    def test_index_kind(self):
        self.assertEqual('arena-cartinha-data-index', self.uploaded_index()['kind'])

    def test_index_entry_accepted_by_app(self):
        chosen = channel.select_pack(self.uploaded_index(), PACKS['B'].manifest())
        self.assertEqual(PACKS['C'].generation, chosen['generation'])

    def test_prune_keeps_retained_packs(self):
        keep = next(c[1] for c in self.github.calls if c[0] == 'prune')
        for generation in (PACKS['C'].generation, PACKS['B'].generation, self.recent['generation']):
            self.assertIn(f'arena-data-{generation}.zip', keep)

    def test_prune_drops_packs_outside_retention(self):
        keep = next(c[1] for c in self.github.calls if c[0] == 'prune')
        self.assertNotIn(f'arena-data-{self.old["generation"]}.zip', keep)

    def test_round_trip_published_zip_stages_in_app(self):
        index = self.uploaded_index()
        entry = next(p for p in index['packs'] if p['generation'] == PACKS['C'].generation)
        name = f'arena-data-{PACKS["C"].generation}.zip'
        fetcher = FakeFetcher({entry['url']: self.github.uploads[name]})
        store = self.tmp / 'app-store'
        channel.stage(entry, store, fetcher)
        self.assertEqual(PACKS['C'].generation, self.pointer(store / 'staged.json'))


class FirstPublicationRoundTrip(PublishCase):
    def test_first_publication_with_no_index_publishes(self):
        report = self.run_publish(PACKS['A'], publish=True, first=True)
        self.assertTrue(report['published'], report['checks'])
        index = json.loads(self.github.uploads[channel.INDEX_NAME])
        self.assertEqual(PACKS['A'].generation, channel.select_pack(index, None)['generation'])


class PruneRemovesOnlyArenaPacksOutsideRetention(unittest.TestCase):
    def test_real_client_prune_deletes_only_unkept_arena_zips(self):
        keep_gen, drop_gen = fake_gen(60), fake_gen(61)
        assets = [{'id': 1, 'name': f'arena-data-{keep_gen}.zip'},
                  {'id': 2, 'name': f'arena-data-{drop_gen}.zip'},
                  {'id': 3, 'name': 'arena-data-index.json'},
                  {'id': 4, 'name': f'data-{drop_gen}.zip'},
                  {'id': 5, 'name': 'AramCartinhaOverlay-setup.exe'}]
        calls = []

        def fake_call(method, url, data=None, content_type='application/json'):
            calls.append((method, url))
            return assets if method == 'GET' else None

        with mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'synthetic-token'}):
            client = publish.github_client()
        client.call = fake_call
        client.prune({'id': 7}, {f'arena-data-{keep_gen}.zip'})
        deleted = [url for method, url in calls if method == 'DELETE']
        self.assertEqual(1, len(deleted), deleted)
        self.assertTrue(deleted[0].endswith('/2'), deleted)


# =========================================================================================
# 8. Job diário: daily.run / daily.resume
# =========================================================================================

class FakeSteps:
    def __init__(self, statuses=None, research_ok=True, fail=None, research_schema=2):
        # research_schema 2 = pesquisa sem itens -> só o pacote de esquema 1 (design.md "Job diário")
        self.research_schema = research_schema
        self.statuses = statuses or {}
        self.research_ok = research_ok
        self.fail = fail
        self.called = []

    def _maybe_fail(self, step):
        self.called.append(step)
        if self.fail == step:
            raise RuntimeError(f'synthetic-boom-{step}')

    def acquire(self, round_name):
        self._maybe_fail('acquire')
        return {s: {'status': self.statuses.get(s, 'complete'), 'ok': True} for s in ('opgg', 'blitz', 'arenasweats')}

    def research(self, round_name):
        self._maybe_fail('research')
        return {'run_id': 'synthetic-run', 'ok': self.research_ok, 'checks': [],
                'schema_version': self.research_schema}

    def runtime(self, run_id, schema):
        self._maybe_fail('runtime')
        self.runtime_schemas = getattr(self, 'runtime_schemas', []) + [schema]
        return {'generation': fake_gen(70 + schema)}

    def publish(self, generation, publish=False, first=False):
        self._maybe_fail('publish')
        self.published_args = (generation, publish, first)
        return {'checks': [], 'published': publish, 'ok': True}

    def as_dict(self):
        return {'acquire': self.acquire, 'research': self.research, 'runtime': self.runtime,
                'publish': self.publish}


class DailyCase(ChannelCase):
    def setUp(self):
        super().setUp()
        self.record = self.tmp / 'record'

    def run_daily(self, steps, **kw):
        return daily.run('synthetic-daily-round', steps=steps.as_dict(), record_folder=self.record, **kw)

    def latest(self):
        return json.loads((self.record / 'latest.json').read_text('utf-8'))


class DailyStopsOnIncompleteSource(DailyCase):
    def check_status(self, status):
        steps = FakeSteps(statuses={'blitz': status})
        record = self.run_daily(steps, publish_pack=True)
        self.assertEqual(['acquire'], steps.called)
        self.assertFalse(record['published'])
        self.assertFalse(record['ok'])

    def test_partial(self):
        self.check_status('partial')

    def test_failed(self):
        self.check_status('failed')

    def test_blocked(self):
        self.check_status('blocked')

    def test_skipped(self):
        self.check_status('skipped')


class DailyStopsOnResearchError(DailyCase):
    def test_research_not_ok_stops_before_runtime(self):
        steps = FakeSteps(research_ok=False)
        record = self.run_daily(steps, publish_pack=True)
        self.assertEqual(['acquire', 'research'], steps.called)
        self.assertFalse(record['published'])
        self.assertFalse(record['ok'])


class DailyBuildOnly(DailyCase):
    def test_build_only_stops_after_runtime(self):
        steps = FakeSteps()
        record = self.run_daily(steps, publish_pack=True, build_only=True)
        self.assertEqual(['acquire', 'research', 'runtime'], steps.called)
        self.assertEqual('built', record['stage'])
        self.assertEqual('built', self.latest()['stage'])
        self.assertFalse(record['published'])


class DailyResume(DailyCase):
    def test_resume_publishes_what_build_only_left(self):
        self.run_daily(FakeSteps(), build_only=True)
        steps = FakeSteps()
        record = daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        self.assertEqual(['publish'], steps.called)
        # publish aceita uma geração ou uma lista; pesquisa sem itens -> só o esquema 1
        published = steps.published_args[0]
        self.assertEqual([fake_gen(71)], published if isinstance(published, list) else [published])
        self.assertTrue(record['published'])

    def test_resume_after_stopped_run_does_not_publish(self):
        self.run_daily(FakeSteps(research_ok=False))
        steps = FakeSteps()
        record = daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        self.assertEqual([], steps.called)
        self.assertFalse(record.get('published', False))

    def test_resume_after_full_run_does_not_publish_again(self):
        self.run_daily(FakeSteps(), publish_pack=True)
        steps = FakeSteps()
        daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        self.assertEqual([], steps.called)

    def test_resume_without_record_does_not_publish(self):
        steps = FakeSteps()
        daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        self.assertEqual([], steps.called)

    def test_resume_exception_is_recorded_and_not_published(self):
        self.run_daily(FakeSteps(), build_only=True)
        steps = FakeSteps(fail='publish')
        daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.record)
        latest = self.latest()
        self.assertIn('synthetic-boom-publish', json.dumps(latest))
        self.assertFalse(latest.get('published', False))


class DailyExceptionsAreRecorded(DailyCase):
    def check_failure(self, step):
        steps = FakeSteps(fail=step)
        try:
            self.run_daily(steps, publish_pack=True)
        except Exception:
            pass   # o que importa é o registro e não publicar
        latest = self.latest()
        self.assertIn(f'synthetic-boom-{step}', json.dumps(latest))
        self.assertFalse(latest['published'])
        self.assertFalse(latest['ok'])
        if step != 'publish':
            self.assertNotIn('publish', steps.called)

    def test_acquire(self):
        self.check_failure('acquire')

    def test_research(self):
        self.check_failure('research')

    def test_runtime(self):
        self.check_failure('runtime')

    def test_publish(self):
        self.check_failure('publish')


class DailyActivatesNothing(ChannelCase):
    def test_research_and_runtime_pointers_stay_intact(self):
        base = self.tmp
        intake, pipeline_root, runtime_root = base / 'intake', base / 'pipeline', base / 'runtime'
        aliases = base / 'synthetic-no-aliases.json'
        SyntheticRound().write(intake, 'synthetic-daily-active')
        active = pipeline.build('synthetic-daily-active', intake_root=intake, pipeline_root=pipeline_root,
                                aliases_path=aliases)
        pipeline.activate(active['run_id'], pipeline_root=pipeline_root)
        generation = runtime.build(active['run_id'], pipeline_root=pipeline_root, runtime_root=runtime_root,
                                   schema=1)
        runtime.activate(generation['generation'], runtime_root=runtime_root, pipeline_root=pipeline_root)
        pointers = {p: p.read_bytes() for p in (pipeline_root / 'current.json', runtime_root / 'current.json')}

        new_round = SyntheticRound()
        new_round.files['blitz/champion-1.json']['data'][0]['data']['num_games'] = 950
        new_round.write(intake, 'synthetic-daily-new')
        fake = FakeSteps()
        steps = {'acquire': fake.acquire,
                 'research': lambda name: pipeline.build(name, intake_root=intake, pipeline_root=pipeline_root,
                                                         aliases_path=aliases),
                 'runtime': lambda run_id, schema: runtime.build(run_id, pipeline_root=pipeline_root,
                                                                 runtime_root=runtime_root, schema=schema),
                 'publish': fake.publish}
        guard = mock.Mock(side_effect=AssertionError('o job não pode ativar nada'))
        with mock.patch('tools.arena.pipeline.activate', guard), mock.patch('tools.arena.runtime.activate', guard):
            record = daily.run('synthetic-daily-new', publish_pack=True, steps=steps,
                               record_folder=base / 'record')
        self.assertTrue(record['ok'], record)   # pré-condição: o job foi até o fim
        for path, data in pointers.items():
            self.assertEqual(data, path.read_bytes(), f'{path.name} mudou')


if __name__ == '__main__':
    unittest.main()
