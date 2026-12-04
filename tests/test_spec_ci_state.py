"""Testes de especificação do estado do job diário entre rodadas na nuvem (tools/data/ci_state.py).

Expectativas derivadas do pedido (parte 4 do plano de dados diários): conteúdo do estado,
formato do arquivo, recusas da restauração, repositório privado (releases state-<nome>),
retenção "manter as últimas 7" + a mais nova de cada patch, token DATA_STATE_TOKEN e CLI save.

Tudo offline: raízes temporárias sintéticas, API do GitHub falsa (instância com `call`
substituído ou urllib simulado), tokens sintéticos. Nada em data/ ou research/ do projeto.
"""
import contextlib
import email.message
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse

from tools.data import ci_state
from tools.release import publish_data

SYNTHETIC_STATE_TOKEN = 'synthetic-state-token-7f3a9c1e'
SYNTHETIC_OTHER_TOKEN = 'synthetic-github-token-5b2d8e04'
RUN = '0123456789abcdef01234567'          # 24 hex: run apontado
OTHER_RUN = 'fedcba9876543210fedcba98'    # 24 hex: run não apontado
CUR = 'c0ffee0000000000aaaa'              # snapshot condicional apontada
OLD = 'deadbeef00000000bbbb'              # snapshot condicional antiga
NAME = 'daily-20261204-0300'

# Arquivos que devem entrar no estado (caminho -> bytes). Bytes binários/CRLF para checar ida e volta.
INCLUDED = {
    'research/external-pages-normalized.json': b'{"synthetic": "seed-file"}',
    'research/champion-snapshots/champion-catalog.json': b'{"champions": []}',
    'research/public-snapshots/opgg-synthetic.json': b'{"s": 1}\r\n',
    'research/aramkit-data/champions-en-US.json': b'{}',
    'research/aramkit-data/conditionals-current.json':
        json.dumps({'snapshot': f'conditional-snapshots/{CUR}', 'complete': True}).encode(),
    'research/aramkit-data/champion-details/1.json': b'{"id": 1}',
    f'research/aramkit-data/conditional-snapshots/{CUR}/1.json': b'{"cur": true}',
    'research/external-champions/aramgg-ahri.html': b'<html>synthetic</html>',
    'research/external-champions/aramgg-ahri.meta.json': b'{"m": 1}',
    'research/arammayhem-mcp/tools/list.json': b'[]',
    'research/aramgg-api/raw/page-1.bin': bytes(range(256)),
    'data/sources/arammayhem/pages/a.txt': 'ação\r\n'.encode('utf8'),
    'research/launcher-assets/current.json': b'{"version": "16.22.1"}',
    'research/launcher-assets/16.22.1/1.png': b'\x89PNG\r\n\x1a\nsynthetic',
    'research/item-sources/2026-11-06/manifest.json': b'{"pages": []}',
    'data/pipeline/current.json': json.dumps({'run': RUN, 'schema_version': 1}).encode(),
    f'data/pipeline/runs/{RUN}/manifest.json': b'{"run": "synthetic"}',
    f'data/pipeline/runs/{RUN}/report.json': b'{"ok": true}',
}
# Arquivos presentes na raiz que NÃO devem entrar.
EXCLUDED = {
    f'research/aramkit-data/conditional-snapshots/{OLD}/1.json': b'{"old": true}',
    'data/config/rules.json': b'{"versioned": true}',
    'data/config/sources.json': b'{"versioned": true}',
    'data/item-sets/export-exclusions.json': b'{"versioned": true}',
    f'data/pipeline/runs/{RUN}/mayhem.sqlite3': b'SQLite format 3\x00synthetic',
    f'data/pipeline/runs/{RUN}/sub/nested.json': b'{}',
    f'data/pipeline/runs/{OTHER_RUN}/manifest.json': b'{}',
    'research/external-champions/other-ahri.html': b'<html/>',
    'research/aramkit-data/notes.txt': b'notes',
    'research/notes-synthetic.txt': b'notes',
    'research/item-sources/2026-11-06/page.html': b'<html/>',
    'research/launcher-assets/stray.txt': b'stray',
}
EXTRAS = ['research/launcher-assets/current.json', 'research/launcher-assets/16.22.1/1.png',
          'research/item-sources/2026-11-06/manifest.json']

ERRORS = (Exception, SystemExit)


def write_files(root, files):
    for relative, data in files.items():
        path = Path(root)/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def files_tree(root):
    root = Path(root)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())


def manifest_hashes(state):
    """Mapa caminho -> sha256 a partir de state['files'] (dict de str/dict ou lista de dicts)."""
    files = state['files']
    if isinstance(files, dict):
        return {k: (v if isinstance(v, str) else v.get('sha256')) for k, v in files.items()}
    return {row['path']: row['sha256'] for row in files}


def add_manifest_entry(state, path, digest):
    files = state['files']
    if isinstance(files, dict):
        sample = next(iter(files.values()))
        files[path] = digest if isinstance(sample, str) else {**sample, 'sha256': digest}
    else:
        files.append({**files[0], 'path': path, 'sha256': digest})


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-ci-state-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_root(self, name='root', included=INCLUDED, excluded=EXCLUDED):
        root = self.tmp/name
        root.mkdir(parents=True, exist_ok=True)
        write_files(root, included)
        write_files(root, excluded)
        return root


# ---------------------------------------------------------------- conteúdo do estado

class TestStateContent(TempCase):
    """Pedido: seed da intake, assets do launcher, lista LemonNation, ponteiro + .json do topo do run."""

    def test_contains_exactly_the_specified_files(self):
        root = self.make_root()
        result = ci_state.state_files(root, project=root)
        self.assertEqual(sorted(result), sorted(INCLUDED))

    def test_values_are_the_files_of_root(self):
        root = self.make_root()
        result = ci_state.state_files(root, project=root)
        for relative, path in result.items():
            self.assertEqual(Path(path).read_bytes(), INCLUDED[relative], relative)

    def test_keys_are_relative_posix(self):
        root = self.make_root()
        for key in ci_state.state_files(root, project=root):
            self.assertNotIn('\\', key)
            self.assertFalse(key.startswith('/'))
            self.assertNotIn(':', key)

    def test_only_the_pointed_conditional_snapshot(self):
        root = self.make_root()
        keys = set(ci_state.state_files(root, project=root))
        self.assertIn(f'research/aramkit-data/conditional-snapshots/{CUR}/1.json', keys)
        self.assertNotIn(f'research/aramkit-data/conditional-snapshots/{OLD}/1.json', keys)

    def test_pointer_switch_changes_the_snapshot(self):
        # Ponteiro passa a apontar OLD -> só OLD entra.
        root = self.make_root()
        (root/'research/aramkit-data/conditionals-current.json').write_text(
            json.dumps({'snapshot': f'conditional-snapshots/{OLD}', 'complete': True}), 'utf8')
        keys = set(ci_state.state_files(root, project=root))
        self.assertIn(f'research/aramkit-data/conditional-snapshots/{OLD}/1.json', keys)
        self.assertNotIn(f'research/aramkit-data/conditional-snapshots/{CUR}/1.json', keys)

    def test_versioned_files_never_enter(self):
        root = self.make_root()
        keys = set(ci_state.state_files(root, project=root))
        for path in ('data/config/rules.json', 'data/config/sources.json',
                     'data/item-sets/export-exclusions.json'):
            self.assertNotIn(path, keys)

    def test_no_sqlite_and_no_run_subfolders(self):
        root = self.make_root()
        keys = set(ci_state.state_files(root, project=root))
        self.assertNotIn(f'data/pipeline/runs/{RUN}/mayhem.sqlite3', keys)
        self.assertNotIn(f'data/pipeline/runs/{RUN}/sub/nested.json', keys)
        self.assertFalse(any(k.endswith('.sqlite3') for k in keys))

    def test_only_the_pointed_run(self):
        root = self.make_root()
        keys = set(ci_state.state_files(root, project=root))
        self.assertFalse(any(OTHER_RUN in k for k in keys))

    def test_every_state_path_is_allowed(self):
        # Invariante: tudo o que o estado contém, a restauração aceita.
        root = self.make_root()
        for key in ci_state.state_files(root, project=root):
            self.assertTrue(ci_state.allowed(key), key)


class TestIntakeTakesMissingExtrasFromProject(TempCase):
    """Pedido: salvando de uma intake, extras que ela não tem vêm do checkout do projeto."""

    def setUp(self):
        super().setUp()
        intake_files = {k: v for k, v in INCLUDED.items() if k not in EXTRAS}
        self.intake = self.make_root('intake', included=intake_files, excluded={
            'data/config/rules.json': b'{"intake": "versioned"}'})
        self.project = self.make_root('project', included={
            **{k: b'project:' + v for k, v in INCLUDED.items()}})

    def test_missing_extras_come_from_project(self):
        result = ci_state.state_files(self.intake, project=self.project)
        for relative in EXTRAS:
            self.assertIn(relative, result)
            self.assertEqual(Path(result[relative]).read_bytes(), b'project:' + INCLUDED[relative])

    def test_seed_comes_from_intake(self):
        result = ci_state.state_files(self.intake, project=self.project)
        relative = 'research/public-snapshots/opgg-synthetic.json'
        self.assertEqual(Path(result[relative]).read_bytes(), INCLUDED[relative])

    def test_intake_own_extra_wins(self):
        relative = 'research/item-sources/2026-11-06/manifest.json'
        write_files(self.intake, {relative: b'{"intake": "lemon"}'})
        result = ci_state.state_files(self.intake, project=self.project)
        self.assertEqual(Path(result[relative]).read_bytes(), b'{"intake": "lemon"}')

    def test_versioned_never_enters_from_intake_or_project(self):
        keys = set(ci_state.state_files(self.intake, project=self.project))
        self.assertNotIn('data/config/rules.json', keys)
        self.assertNotIn('data/item-sets/export-exclusions.json', keys)


class TestStateContentErrors(TempCase):
    """Pedido: falta de obrigatório e ponteiro inválido são erro."""

    def assert_error_without(self, relative):
        root = self.make_root()
        (root/relative).unlink()
        with self.assertRaises(ERRORS):
            ci_state.state_files(root, project=root)

    def test_missing_seed_file_is_error(self):
        for relative in ci_state.SEED_FILES:
            with self.subTest(relative=relative):
                shutil.rmtree(self.tmp/'root', ignore_errors=True)
                self.assert_error_without(relative)

    def test_missing_lemonnation_list_is_error(self):
        self.assert_error_without('research/item-sources/2026-11-06/manifest.json')

    def test_missing_research_pointer_is_error(self):
        self.assert_error_without('data/pipeline/current.json')

    def test_invalid_research_pointer_is_error(self):
        for run in ('not-a-hex-run-identifier', RUN[:-1], RUN + '0', '../' + RUN[3:], 'g' * 24):
            with self.subTest(run=run):
                root = self.make_root()
                (root/'data/pipeline/current.json').write_text(json.dumps({'run': run}), 'utf8')
                with self.assertRaises(ERRORS):
                    ci_state.state_files(root, project=root)
                shutil.rmtree(root)


class TestSymlinksIgnored(TempCase):
    """Pedido: links simbólicos são ignorados."""

    def setUp(self):
        super().setUp()
        self.root = self.make_root()
        self.outside = self.tmp/'outside'
        write_files(self.outside, {'secret.json': b'{"outside": true}', 'dir/a.json': b'{}'})
        try:
            os.symlink(self.outside/'secret.json', self.root/'research/public-snapshots/linked.json')
            os.symlink(self.outside/'dir', self.root/'research/arammayhem-mcp/linkeddir',
                       target_is_directory=True)
        except OSError as error:  # ambiente sem permissão de symlink
            self.skipTest(f'symlink indisponível: {error}')

    def test_symlinked_file_is_ignored(self):
        keys = set(ci_state.state_files(self.root, project=self.root))
        self.assertNotIn('research/public-snapshots/linked.json', keys)

    def test_files_under_symlinked_directory_are_ignored(self):
        keys = set(ci_state.state_files(self.root, project=self.root))
        self.assertFalse(any('linkeddir' in k for k in keys))


# ---------------------------------------------------------------- arquivo

class PackCase(TempCase):
    def packed(self, name=NAME, details=None):
        root = self.make_root()
        archive = self.tmp/'out'/'state.tar.gz'
        archive.parent.mkdir(parents=True, exist_ok=True)
        state = ci_state.pack(root, archive, name, details if details is not None else {'patch': '26.24'})
        return root, archive, state

    def members(self, archive):
        with tarfile.open(archive, 'r:gz') as tar:
            return [(m, tar.extractfile(m).read() if m.isfile() else None) for m in tar.getmembers()]


class TestPackFormat(PackCase):
    """Pedido: tar.gz cujo primeiro membro é state.json com schema/kind/nome/detalhes/run/hashes."""

    def test_first_member_is_state_json(self):
        _, archive, _ = self.packed()
        self.assertEqual(self.members(archive)[0][0].name, 'state.json')

    def test_manifest_fields(self):
        _, archive, _ = self.packed(details={'source': 'daily', 'patch': '26.24'})
        manifest = json.loads(self.members(archive)[0][1])
        self.assertEqual(manifest['schema_version'], 1)
        self.assertEqual(manifest['kind'], 'aram-cartinha-data-state')
        self.assertEqual(manifest['name'], NAME)
        self.assertEqual(manifest['research_run'], RUN)

    def test_manifest_keeps_details(self):
        details = {'source': 'daily', 'patch': '26.24', 'runtime_generation': 'synthetic-gen'}
        _, archive, _ = self.packed(details=details)
        manifest = json.loads(self.members(archive)[0][1])
        # "detalhes" podem estar aninhados ou no topo; os valores precisam estar no manifesto.
        holder = manifest.get('details', manifest)
        for key, value in details.items():
            self.assertEqual(holder.get(key), value, key)

    def test_manifest_hashes_every_file(self):
        _, archive, _ = self.packed()
        manifest = json.loads(self.members(archive)[0][1])
        self.assertEqual(manifest_hashes(manifest), {k: sha(v) for k, v in INCLUDED.items()})

    def test_members_match_manifest(self):
        _, archive, _ = self.packed()
        names = [m.name for m, _ in self.members(archive)[1:]]
        self.assertEqual(sorted(names), sorted(INCLUDED))

    def test_pack_returns_the_manifest(self):
        _, archive, state = self.packed()
        manifest = json.loads(self.members(archive)[0][1])
        self.assertEqual(state['name'], manifest['name'])
        self.assertEqual(manifest_hashes(state), manifest_hashes(manifest))


class TestRoundTrip(PackCase):
    """Pedido: ida e volta restaura exatamente os mesmos bytes."""

    def test_round_trip_same_bytes(self):
        _, archive, _ = self.packed()
        target = self.tmp/'restored'
        target.mkdir()
        ci_state.unpack(archive, target)
        self.assertEqual(files_tree(target), sorted(INCLUDED))
        for relative, data in INCLUDED.items():
            self.assertEqual((target/relative).read_bytes(), data, relative)

    def test_round_trip_overwrites_older_copy(self):
        _, archive, _ = self.packed()
        target = self.tmp/'restored'
        relative = 'research/public-snapshots/opgg-synthetic.json'
        write_files(target, {relative: b'stale'})
        ci_state.unpack(archive, target)
        self.assertEqual((target/relative).read_bytes(), INCLUDED[relative])


class TestUnpackRefuses(PackCase):
    """Pedido: a restauração recusa o arquivo inteiro, sem gravar nada na raiz."""

    PRESENT = 'research/public-snapshots/opgg-synthetic.json'

    def setUp(self):
        super().setUp()
        _, archive, _ = self.packed()
        members = self.members(archive)
        self.manifest = json.loads(members[0][1])
        # Ordem: o arquivo já existente na raiz vai primeiro, para pegar gravação parcial.
        files = [(m.name, data) for m, data in members[1:]]
        files.sort(key=lambda item: item[0] != self.PRESENT)
        self.files = files
        self.target = self.tmp/'target'
        write_files(self.target, {self.PRESENT: b'previous-synthetic'})

    def build(self, manifest=None, files=None, manifest_first=True, extra_members=()):
        """Monta um tar.gz com state.json + arquivos (+ membros especiais no fim)."""
        path = self.tmp/'crafted'/'state.tar.gz'
        path.parent.mkdir(parents=True, exist_ok=True)
        manifest = self.manifest if manifest is None else manifest
        files = self.files if files is None else files
        with tarfile.open(path, 'w:gz') as tar:
            def add(name, data):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            if manifest is not False and manifest_first:
                add('state.json', json.dumps(manifest).encode())
            for name, data in files:
                add(name, data)
            for info in extra_members:
                tar.addfile(info)
        return path

    def assert_refused(self, archive):
        with self.assertRaises(ERRORS):
            ci_state.unpack(archive, self.target)
        self.assertEqual(files_tree(self.target), [self.PRESENT])
        self.assertEqual((self.target/self.PRESENT).read_bytes(), b'previous-synthetic')

    def test_crafted_baseline_is_accepted(self):
        # Controle: o arquivo remontado sem alteração é aceito (senão as recusas abaixo nada provam).
        ci_state.unpack(self.build(), self.target)
        self.assertEqual((self.target/self.PRESENT).read_bytes(), INCLUDED[self.PRESENT])

    def test_missing_manifest(self):
        self.assert_refused(self.build(manifest=False))

    def test_unknown_schema_version(self):
        self.assert_refused(self.build(manifest={**self.manifest, 'schema_version': 2}))

    def test_unknown_kind(self):
        self.assert_refused(self.build(manifest={**self.manifest, 'kind': 'synthetic-other-kind'}))

    def test_extra_member_not_in_manifest(self):
        extra = ('research/public-snapshots/extra-synthetic.json', b'{}')
        self.assert_refused(self.build(files=self.files + [extra]))

    def test_member_missing_from_archive(self):
        self.assert_refused(self.build(files=self.files[:-1]))

    def test_duplicated_member(self):
        self.assert_refused(self.build(files=self.files + [self.files[-1]]))

    def test_symlink_member(self):
        name, _ = self.files[-1]
        link = tarfile.TarInfo(name)
        link.type = tarfile.SYMTYPE
        link.linkname = '../../outside.json'
        self.assert_refused(self.build(files=self.files[:-1], extra_members=[link]))

    def test_hardlink_member(self):
        name, _ = self.files[-1]
        link = tarfile.TarInfo(name)
        link.type = tarfile.LNKTYPE
        link.linkname = self.PRESENT
        self.assert_refused(self.build(files=self.files[:-1], extra_members=[link]))

    def test_directory_member(self):
        directory = tarfile.TarInfo('research/public-snapshots')
        directory.type = tarfile.DIRTYPE
        self.assert_refused(self.build(extra_members=[directory]))

    def test_device_member(self):
        device = tarfile.TarInfo('research/public-snapshots/device-synthetic.json')
        device.type = tarfile.CHRTYPE
        self.assert_refused(self.build(extra_members=[device]))

    def bad_path(self, path):
        data = b'{"bad": "synthetic"}'
        manifest = json.loads(json.dumps(self.manifest))
        add_manifest_entry(manifest, path, sha(data))
        self.assert_refused(self.build(manifest=manifest, files=self.files + [(path, data)]))

    def test_absolute_path(self):
        self.bad_path('/research/public-snapshots/abs-synthetic.json')

    def test_dotdot_path(self):
        self.bad_path('research/../research/public-snapshots/dotdot-synthetic.json')

    def test_dotdot_escaping_root(self):
        self.bad_path('../escape-synthetic.json')

    def test_backslash_path(self):
        self.bad_path('research\\public-snapshots\\back-synthetic.json')

    def test_colon_path(self):
        self.bad_path('research/public-snapshots/ads-synthetic.json:stream')

    def test_versioned_path(self):
        self.bad_path('data/config/rules.json')

    def test_path_outside_state_set(self):
        self.bad_path('research/notes-synthetic.txt')

    def test_sqlite_path(self):
        self.bad_path(f'data/pipeline/runs/{RUN}/mayhem.sqlite3')

    def test_hash_mismatch(self):
        files = self.files[:-1] + [(self.files[-1][0], self.files[-1][1] + b' ')]
        self.assert_refused(self.build(files=files))

    def test_escape_does_not_write_outside_root(self):
        # Além de não gravar na raiz, nada aparece ao lado dela.
        self.bad_path('../escape-synthetic.json')
        self.assertFalse((self.tmp/'escape-synthetic.json').exists())


class TestAllowed(unittest.TestCase):
    """Pedido: allowed(path) reflete exatamente as regras de caminho da restauração."""

    POSITIVE = [
        'research/external-pages-normalized.json',
        'research/champion-snapshots/champion-catalog.json',
        'research/public-snapshots/opgg-synthetic.json',
        'research/aramkit-data/champions-en-US.json',
        'research/aramkit-data/conditionals-current.json',
        'research/aramkit-data/champion-details/1.json',
        f'research/aramkit-data/conditional-snapshots/{CUR}/1.json',
        'research/external-champions/aramgg-ahri.html',
        'research/external-champions/aramgg-ahri.meta.json',
        'research/arammayhem-mcp/tools/list.json',
        'research/aramgg-api/raw/page-1.bin',
        'data/sources/arammayhem/pages/a.txt',
        'research/launcher-assets/current.json',
        'research/launcher-assets/16.22.1/1.png',
        'research/item-sources/2026-11-06/manifest.json',
        'data/pipeline/current.json',
        f'data/pipeline/runs/{RUN}/manifest.json',
    ]
    NEGATIVE = [
        'data/config/rules.json',
        'data/config/sources.json',
        'data/item-sets/export-exclusions.json',
        f'data/pipeline/runs/{RUN}/mayhem.sqlite3',
        f'data/pipeline/runs/{RUN}/sub/nested.json',
        'data/pipeline/runs/not-a-hex-run-identifier/manifest.json',
        'research/external-champions/other-ahri.html',
        'research/notes-synthetic.txt',
        'research/item-sources/2026-11-06/page.html',
        'research/launcher-assets/stray.txt',
        'tools/data/ci_state.py',
        '/research/public-snapshots/a.json',
        'research/../research/public-snapshots/a.json',
        '../research/public-snapshots/a.json',
        'research\\public-snapshots\\a.json',
        'research/public-snapshots/a.json:stream',
        'C:/research/public-snapshots/a.json',
        'state.json',
        '',
    ]

    def test_positive(self):
        for path in self.POSITIVE:
            with self.subTest(path=path):
                self.assertTrue(ci_state.allowed(path))

    def test_negative(self):
        for path in self.NEGATIVE:
            with self.subTest(path=path):
                self.assertFalse(ci_state.allowed(path))


# ---------------------------------------------------------------- repositório privado

class FakeGitHubAPI:
    """API de releases falsa, no lugar de GitHub.call (method, url, data, content_type)."""

    def __init__(self):
        self.releases = []
        self.tags = set()
        self.blobs = {}
        self.log = []
        self.next_id = 1000

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def add_release(self, tag, assets=('state.tar.gz',), body=''):
        release = {'id': self.new_id(), 'tag_name': tag, 'name': tag, 'body': body,
                   'assets': [{'id': self.new_id(), 'name': a, 'size': 10} for a in assets]}
        self.releases.append(release)
        self.tags.add(tag)
        return release

    def find(self, release_id):
        return next(r for r in self.releases if r['id'] == release_id)

    def call(self, method, url, data=None, content_type='application/json'):
        self.log.append((method, url))
        parts = urllib.parse.urlsplit(url)
        segments = [s for s in parts.path.split('/') if s][3:]  # após repos/<owner>/<repo>
        query = urllib.parse.parse_qs(parts.query)
        if segments == ['releases'] and method == 'GET':
            return json.loads(json.dumps(self.releases))
        if segments == ['releases'] and method == 'POST':
            body = json.loads(data)
            release = {'id': self.new_id(), 'tag_name': body['tag_name'], 'name': body.get('name'),
                       'body': body.get('body', ''), 'prerelease': body.get('prerelease'), 'assets': []}
            self.releases.append(release)
            self.tags.add(body['tag_name'])
            return json.loads(json.dumps(release))
        if segments[:2] == ['releases', 'tags'] and method == 'GET':
            for release in self.releases:
                if release['tag_name'] == segments[2]:
                    return json.loads(json.dumps(release))
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        if len(segments) == 3 and segments[0] == 'releases' and segments[2] == 'assets':
            release = self.find(int(segments[1]))
            if method == 'GET':
                return json.loads(json.dumps(release['assets']))
            if method == 'POST':
                asset = {'id': self.new_id(), 'name': query['name'][0], 'size': len(data)}
                release['assets'].append(asset)
                self.blobs[asset['id']] = bytes(data)
                return dict(asset)
        if segments[:2] == ['releases', 'assets'] and len(segments) == 3:
            asset_id = int(segments[2])
            for release in self.releases:
                for asset in release['assets']:
                    if asset['id'] == asset_id:
                        if method == 'PATCH':
                            asset['name'] = json.loads(data)['name']
                            return dict(asset)
                        if method == 'DELETE':
                            release['assets'].remove(asset)
                            return None
        if len(segments) == 2 and segments[0] == 'releases' and method == 'DELETE':
            self.releases.remove(self.find(int(segments[1])))
            return None
        if segments[:3] == ['git', 'refs', 'tags'] and method == 'DELETE':
            self.tags.discard('/'.join(segments[3:]))
            return None
        raise AssertionError(f'chamada inesperada: {method} {url}')


@contextlib.contextmanager
def state_token_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ('DATA_STATE_TOKEN', 'GITHUB_TOKEN', 'GH_TOKEN', 'GITHUB_ACTIONS')}
    env.update(extra)
    with mock.patch.dict(os.environ, env, clear=True):
        yield


def fake_repository(api=None):
    with state_token_env(DATA_STATE_TOKEN=SYNTHETIC_STATE_TOKEN):
        repository = ci_state.StateRepository('synthetic-owner/synthetic-state')
    repository.call = (api or FakeGitHubAPI()).call
    return repository


class TestStatesListing(unittest.TestCase):
    """Pedido: states() só releases de estado válidas com o asset, da mais nova para a mais antiga."""

    def test_valid_states_newest_first(self):
        api = FakeGitHubAPI()
        api.add_release('state-daily-20261202-0300')
        api.add_release('state-bootstrap-20261203-1200')
        api.add_release('state-daily-20261201-0300')
        api.add_release('state-daily-20261204-0300', assets=('next-state.tar.gz',))  # sem asset final
        api.add_release('state-manual-20261205-0300')                                # nome inválido
        api.add_release('state-daily-2026120-0300')                                   # data malformada
        api.add_release('state-daily-20261206-0300-extra')                            # sufixo
        api.add_release('data', assets=('state.tar.gz', 'data-index.json'))           # release do app
        api.add_release('daily-20261207-0300')                                        # sem prefixo state-
        states = fake_repository(api).states()
        self.assertEqual([r['tag_name'] for r in states],
                         ['state-bootstrap-20261203-1200', 'state-daily-20261202-0300',
                          'state-daily-20261201-0300'])

    def test_same_day_ordered_by_time(self):
        api = FakeGitHubAPI()
        api.add_release('state-daily-20261204-0300')
        api.add_release('state-daily-20261204-1500')
        api.add_release('state-bootstrap-20261204-0900')
        states = fake_repository(api).states()
        self.assertEqual([r['tag_name'] for r in states],
                         ['state-daily-20261204-1500', 'state-bootstrap-20261204-0900',
                          'state-daily-20261204-0300'])

    def test_no_states(self):
        api = FakeGitHubAPI()
        api.add_release('data', assets=('data-index.json',))
        self.assertEqual(fake_repository(api).states(), [])


class FakeStateSource:
    def __init__(self, states, archive):
        self._states = states
        self.archive = archive
        self.downloaded = []

    def states(self):
        return self._states

    def download(self, release, target):
        self.downloaded.append(release['tag_name'])
        shutil.copyfile(self.archive, target)


class TestRestore(PackCase):
    """Pedido: restore usa a mais nova; sem nenhuma, para pedindo bootstrap."""

    def test_restore_uses_newest(self):
        _, archive, _ = self.packed()
        states = [{'tag_name': 'state-daily-20261204-0300'}, {'tag_name': 'state-daily-20261203-0300'}]
        source = FakeStateSource(states, archive)
        target = self.tmp/'restored'
        target.mkdir()
        ci_state.restore(target, repository=source)
        self.assertEqual(source.downloaded, ['state-daily-20261204-0300'])
        for relative, data in INCLUDED.items():
            self.assertEqual((target/relative).read_bytes(), data)

    def test_no_state_stops_asking_for_bootstrap(self):
        source = FakeStateSource([], None)
        target = self.tmp/'restored'
        target.mkdir()
        with self.assertRaises(SystemExit) as caught:
            ci_state.restore(target, repository=source)
        self.assertIn('bootstrap', str(caught.exception.code))
        self.assertEqual(files_tree(target), [])


class TestDownload(TempCase):
    """Pedido: token só para a API; redirecionamento seguido sem token; tamanho divergente é erro."""

    STORAGE = 'https://objects.synthetic-storage.example/state?sig=synthetic'

    def run_download(self, payload, size):
        repository = fake_repository()
        release = {'tag_name': 'state-daily-20261204-0300',
                   'assets': [{'id': 76, 'name': 'next-state.tar.gz', 'size': 3},
                              {'id': 77, 'name': 'state.tar.gz', 'size': size}]}
        requests = []
        storage = self.STORAGE

        def respond(request, *args, **kwargs):
            url = request.full_url if hasattr(request, 'full_url') else str(request)
            requests.append(request)
            if urllib.parse.urlsplit(url).hostname == 'api.github.com':
                headers = email.message.Message()
                headers['Location'] = storage
                raise urllib.error.HTTPError(url, 302, 'Found', headers, None)
            return io.BytesIO(payload)

        opener = mock.Mock()
        opener.open.side_effect = respond
        target = self.tmp/'download'/'state.tar.gz'
        target.parent.mkdir(parents=True)
        with mock.patch('urllib.request.build_opener', return_value=opener), \
                mock.patch('urllib.request.urlopen', side_effect=respond):
            try:
                repository.download(release, target)
                error = None
            except ERRORS as caught:
                error = caught
        return requests, target, error

    @staticmethod
    def header_values(request):
        return {k.lower(): v for k, v in [*request.header_items()]}

    def test_api_request_carries_token(self):
        payload = b'synthetic-archive-bytes'
        requests, _, error = self.run_download(payload, len(payload))
        self.assertIsNone(error)
        api = [r for r in requests if urllib.parse.urlsplit(r.full_url).hostname == 'api.github.com']
        self.assertEqual(len(api), 1)
        self.assertIn('/releases/assets/77', api[0].full_url)
        self.assertIn(SYNTHETIC_STATE_TOKEN, self.header_values(api[0]).get('authorization', ''))

    def test_redirect_followed_without_token(self):
        payload = b'synthetic-archive-bytes'
        requests, target, error = self.run_download(payload, len(payload))
        self.assertIsNone(error)
        storage = [r for r in requests if r.full_url == self.STORAGE]
        self.assertEqual(len(storage), 1)
        headers = self.header_values(storage[0])
        self.assertNotIn('authorization', headers)
        self.assertFalse(any(SYNTHETIC_STATE_TOKEN in str(v) for v in headers.values()))
        self.assertEqual(target.read_bytes(), payload)

    def test_size_mismatch_is_error(self):
        payload = b'synthetic-archive-bytes'
        _, _, error = self.run_download(payload, len(payload) + 1)
        self.assertIsNotNone(error)


class TestSave(PackCase):
    """Pedido: save cria a release state-<nome> e sobe o asset state.tar.gz."""

    def test_save_creates_release_with_asset(self):
        _, archive, state = self.packed()
        api = FakeGitHubAPI()
        fake_repository(api).save(archive, state)
        releases = [r for r in api.releases if r['tag_name'] == f'state-{NAME}']
        self.assertEqual(len(releases), 1)
        assets = releases[0]['assets']
        self.assertEqual([a['name'] for a in assets], ['state.tar.gz'])
        self.assertEqual(api.blobs[assets[0]['id']], archive.read_bytes())


class TestRetention(PackCase):
    """Pedido: mantém as 7 mais novas + a mais nova de cada patch; apaga as outras e as tags."""

    def populate(self, api, plan):
        """plan: lista (nome, patch ou None). Corpos gerados pelo próprio save + pack."""
        repository = fake_repository(api)
        root = self.make_root()
        for index, (name, patch) in enumerate(plan):
            archive = self.tmp/'packs'/f'{index}'/'state.tar.gz'
            archive.parent.mkdir(parents=True)
            details = {'source': 'daily', 'patch': patch} if patch else {'source': 'project'}
            state = ci_state.pack(root, archive, name, details)
            repository.save(archive, state)
        return repository

    def test_keeps_seven_and_newest_of_each_patch(self):
        # dia 1 = 26.22, dias 2-3 = 26.23, dias 4-10 = 26.24.
        # 7 mais novas = dias 4..10; mais nova de 26.23 = dia 3; de 26.22 = dia 1 -> só o dia 2 sai.
        plan = [(f'daily-202612{d:02d}-0300', '26.22' if d == 1 else '26.23' if d <= 3 else '26.24')
                for d in range(1, 11)]
        api = FakeGitHubAPI()
        api.add_release('data', assets=('data-index.json',))
        repository = self.populate(api, plan)
        repository.prune()
        remaining = sorted(r['tag_name'] for r in api.releases)
        expected = sorted(['data'] + [f'state-{n}' for n, _ in plan if n != 'daily-20261202-0300'])
        self.assertEqual(remaining, expected)
        self.assertNotIn('state-daily-20261202-0300', api.tags)
        self.assertIn('data', api.tags)

    def test_same_patch_keeps_seven(self):
        # 9 estados do mesmo patch: a mais nova do patch já está entre as 7 -> saem os 2 mais antigos.
        plan = [(f'daily-202612{d:02d}-0300', '26.24') for d in range(1, 10)]
        api = FakeGitHubAPI()
        repository = self.populate(api, plan)
        repository.prune()
        remaining = sorted(r['tag_name'] for r in api.releases)
        self.assertEqual(remaining, sorted(f'state-{n}' for n, _ in plan[2:]))
        for name, _ in plan[:2]:
            self.assertNotIn(f'state-{name}', api.tags)

    def test_old_bootstrap_without_patch_is_removed(self):
        # bootstrap sem patch + 7 diários mais novos -> bootstrap sai.
        plan = [('bootstrap-20261130-1200', None)] + [
            (f'daily-202612{d:02d}-0300', '26.24') for d in range(1, 8)]
        api = FakeGitHubAPI()
        repository = self.populate(api, plan)
        repository.prune()
        self.assertNotIn('state-bootstrap-20261130-1200', [r['tag_name'] for r in api.releases])
        self.assertNotIn('state-bootstrap-20261130-1200', api.tags)
        self.assertEqual(len(api.releases), 7)

    def test_seven_or_fewer_removes_nothing(self):
        plan = [(f'daily-202612{d:02d}-0300', '26.24') for d in range(1, 8)]
        api = FakeGitHubAPI()
        repository = self.populate(api, plan)
        repository.prune()
        self.assertEqual(len(api.releases), 7)

    def test_module_save_applies_retention(self):
        # 8 existentes + 1 novo (mesmo patch) = 9 -> restam 7.
        plan = [(f'daily-202612{d:02d}-0300', '26.24') for d in range(1, 9)]
        api = FakeGitHubAPI()
        repository = self.populate(api, plan)
        root = self.tmp/'root'
        ci_state.save(root, 'daily-20261209-0300', {'source': 'daily', 'patch': '26.24'},
                      repository=repository)
        remaining = sorted(r['tag_name'] for r in api.releases)
        self.assertEqual(remaining, sorted(f'state-daily-202612{d:02d}-0300' for d in range(3, 10)))


class TestToken(unittest.TestCase):
    """Pedido: token de DATA_STATE_TOKEN; no Actions sem o secret, para claro e não usa outro token."""

    def test_uses_data_state_token(self):
        requests = []

        def urlopen(request, *args, **kwargs):
            requests.append(request)
            return io.BytesIO(b'[]')

        with state_token_env(DATA_STATE_TOKEN=SYNTHETIC_STATE_TOKEN, GITHUB_TOKEN=SYNTHETIC_OTHER_TOKEN):
            repository = ci_state.StateRepository('synthetic-owner/synthetic-state')
        with mock.patch('urllib.request.urlopen', side_effect=urlopen):
            repository.states()
        self.assertTrue(requests)
        auth = {k.lower(): v for k, v in requests[0].header_items()}.get('authorization', '')
        self.assertIn(SYNTHETIC_STATE_TOKEN, auth)
        self.assertNotIn(SYNTHETIC_OTHER_TOKEN, auth)

    def test_actions_without_secret_stops(self):
        credential = mock.Mock(side_effect=AssertionError('git credential não deve ser usado'))
        with state_token_env(GITHUB_ACTIONS='true', GITHUB_TOKEN=SYNTHETIC_OTHER_TOKEN, GH_TOKEN=SYNTHETIC_OTHER_TOKEN), \
                mock.patch.object(publish_data.subprocess, 'run', credential), \
                mock.patch('urllib.request.urlopen', side_effect=AssertionError('sem rede')):
            with self.assertRaises(SystemExit) as caught:
                ci_state.StateRepository('synthetic-owner/synthetic-state')
        message = str(caught.exception.code)
        self.assertIn('DATA_STATE_TOKEN', message)
        self.assertNotIn(SYNTHETIC_OTHER_TOKEN, message)
        credential.assert_not_called()

    def test_actions_with_secret_works(self):
        with state_token_env(GITHUB_ACTIONS='true', DATA_STATE_TOKEN=SYNTHETIC_STATE_TOKEN,
                             GITHUB_TOKEN=SYNTHETIC_OTHER_TOKEN):
            repository = ci_state.StateRepository('synthetic-owner/synthetic-state')
        requests = []
        with mock.patch('urllib.request.urlopen',
                        side_effect=lambda r, *a, **k: requests.append(r) or io.BytesIO(b'[]')):
            repository.states()
        auth = {k.lower(): v for k, v in requests[0].header_items()}.get('authorization', '')
        self.assertIn(SYNTHETIC_STATE_TOKEN, auth)


# ---------------------------------------------------------------- CLI save

class TestCliSave(TempCase):
    """Pedido: save só aceita intake daily-… com rodada complete e published true; senão não envia."""

    def setUp(self):
        super().setUp()
        self.project = self.tmp/'project'
        self.project.mkdir()

    def run_cli(self, name, record):
        intake = self.tmp/'intakes'/name
        intake.mkdir(parents=True)
        if record is not None:
            path = self.project/'data/local/daily-data/runs'/name/'daily.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(record), 'utf8')
        save = mock.Mock(return_value={'saved': f'state-{name}', 'files': 0, 'removed': []})
        repository = mock.Mock(side_effect=AssertionError('não deve abrir o repositório'))
        argv = ['ci_state', 'save', '--intake', str(intake)]
        out = io.StringIO()
        with mock.patch.object(ci_state, 'ROOT', self.project), \
                mock.patch.object(ci_state, 'save', save), \
                mock.patch.object(ci_state, 'StateRepository', repository), \
                mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out):
            try:
                ci_state.main()
                error = None
            except ERRORS as caught:
                error = caught
        return save, error

    PUBLISHED = {'status': 'complete', 'published': True, 'patch': '26.24', 'generation': 'synthetic-gen'}

    def test_accepts_published_complete_daily(self):
        save, error = self.run_cli(NAME, self.PUBLISHED)
        self.assertIsNone(error)
        save.assert_called_once()
        self.assertIn(NAME, [str(a) for a in save.call_args.args] + [str(v) for v in save.call_args.kwargs.values()])

    def test_refuses_non_daily_name(self):
        save, error = self.run_cli('manual-20261204-0300', self.PUBLISHED)
        self.assertIsNotNone(error)
        save.assert_not_called()

    def test_refuses_bootstrap_named_intake(self):
        # "só aceita intake diária (nome daily-…)": bootstrap-… não é intake diária.
        save, error = self.run_cli('bootstrap-20261204-0300', self.PUBLISHED)
        self.assertIsNotNone(error)
        save.assert_not_called()

    def test_refuses_incomplete_run(self):
        save, error = self.run_cli(NAME, {**self.PUBLISHED, 'status': 'failed'})
        self.assertIsNotNone(error)
        save.assert_not_called()

    def test_refuses_unpublished_run(self):
        save, error = self.run_cli(NAME, {**self.PUBLISHED, 'published': False})
        self.assertIsNotNone(error)
        save.assert_not_called()

    def test_refuses_without_record(self):
        save, error = self.run_cli(NAME, None)
        self.assertIsNotNone(error)
        save.assert_not_called()


if __name__ == '__main__':
    unittest.main()
