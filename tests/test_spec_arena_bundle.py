"""Testes de especificação: pacote de Arena embutido no app (instalador e zip portátil).

Fonte das expectativas (pedido do coordenador, decisão do usuário de 10/12/2026):
- docs/architecture-decisions.md, "Arena no mesmo app" -> "Ampliação": o build embute o pacote
  de runtime de Arena ativo; é opcional; sem um válido, segue só com o Mayhem e registra
  `arena_skipped`; o app instalado usa o mais novo entre o embutido e o baixado.
- docs/arena/design.md, "Canal de dados (fase 5)" -> "Pacote no instalador": cópia feita e
  verificada numa pasta temporária antes de entrar no app; se uma cópia falha e não pode ser
  removida, o build para; "Escolha do pacote": vence o mais novo válido, pela data da run de
  pesquisa.
- Pedido: `channel.bundle(project_root, app_folder)` e `channel.active_root(checkout, user_root)`.

Tudo sintético: pacotes montados com os helpers de tests/test_spec_arena_channel.py (rodada
sintética -> pipeline.build -> runtime.build) em data/test-tmp. Sem rede, sem Tk, sem
PyInstaller/ISCC, sem tocar em data/runtime-arena do projeto.
"""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tools.arena import channel
from tools.arena.runtime_reader import ArenaRuntime, pointed_generation
from tests.test_spec_arena_channel import DATABASE, TMP_PARENT, _build_pack, file_tree, sha

PACKS = {}
_MODULE_TMP = None
REAL_COPYFILE = shutil.copyfile
# marcador no caminho do projeto: se vazar no motivo, o motivo tem caminho da máquina
MARKER = 'synthetic-machine-path-marker'
DRIVE_PATH = re.compile(r'[A-Za-z]:[\\/]')


def setUpModule():
    global _MODULE_TMP
    TMP_PARENT.mkdir(parents=True, exist_ok=True)
    _MODULE_TMP = tempfile.TemporaryDirectory(dir=TMP_PARENT, prefix='synthetic-arena-bundle-',
                                              ignore_cleanup_errors=True)
    base = Path(_MODULE_TMP.name)
    PACKS['A'] = _build_pack(base, 'synthetic-bundle-a', '2026-12-01T10:00:00+00:00', 901)
    PACKS['B'] = _build_pack(base, 'synthetic-bundle-b', '2026-12-02T10:00:00+00:00', 902)
    # mesma data de pesquisa de A, conteúdo (e geração) diferente: empate
    PACKS['A_TIE'] = _build_pack(base, 'synthetic-bundle-a-tie', '2026-12-01T10:00:00+00:00', 904)


def tearDownModule():
    if _MODULE_TMP is not None:
        _MODULE_TMP.cleanup()


def install(root, pack):
    """<root>/current.json + <root>/runs/<geração>/{manifest.json, banco}."""
    root = Path(root)
    target = root / 'runs' / pack.generation
    target.mkdir(parents=True, exist_ok=True)
    (target / 'manifest.json').write_bytes(pack.manifest_bytes)
    (target / DATABASE).write_bytes(pack.db_bytes)
    (root / 'current.json').write_text(json.dumps({'generation': pack.generation,
                                                   'manifest_sha256': pack.manifest_sha256}), encoding='utf-8')
    return root


def all_paths(root):
    """Todos os caminhos (pastas e arquivos) relativos; pega pasta temporária vazia também."""
    root = Path(root)
    return {p.relative_to(root).as_posix() for p in root.rglob('*')}


class BundleCase(unittest.TestCase):
    def setUp(self):
        TMP_PARENT.mkdir(parents=True, exist_ok=True)
        holder = tempfile.TemporaryDirectory(dir=TMP_PARENT, prefix='synthetic-arena-bundle-',
                                             ignore_cleanup_errors=True)
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)
        self.project = self.tmp / MARKER / 'project'
        self.project.mkdir(parents=True)
        self.source = self.project / 'data' / 'runtime-arena'
        # app já montado pelo PyInstaller, com o runtime do Mayhem
        self.app = self.tmp / MARKER / 'app'
        (self.app / 'data' / 'runtime').mkdir(parents=True)
        (self.app / 'data' / 'runtime' / 'current.json').write_text('{"generation": "synthetic-mayhem"}',
                                                                    encoding='utf-8')
        (self.app / 'AramCartinhaOverlay.exe').write_bytes(b'synthetic exe')
        self.app_before = file_tree(self.app)
        self.app_paths_before = all_paths(self.app)

    def bundle(self):
        return channel.bundle(self.project, self.app)

    def assert_skipped(self, result):
        self.assertIsNone(result.get('arena_generation'))
        self.assertIsInstance(result.get('arena_skipped'), str)
        self.assertTrue(result['arena_skipped'].strip())

    def assert_app_untouched(self):
        self.assertEqual(self.app_paths_before, all_paths(self.app))
        self.assertEqual(self.app_before, file_tree(self.app))

    def assert_reason_has_no_path(self, reason):
        for text in (MARKER, str(self.tmp), str(self.project), str(self.app), self.tmp.name,
                     str(TMP_PARENT)):
            self.assertNotIn(text, reason)
        self.assertIsNone(DRIVE_PATH.search(reason), reason)


# =========================================================================================
# 1. Pacote válido: cópia idêntica, verificada, só data/runtime-arena
# =========================================================================================

class BundleCopiesActivePack(BundleCase):
    def setUp(self):
        super().setUp()
        install(self.source, PACKS['B'])
        self.result = self.bundle()
        self.target = self.app / 'data' / 'runtime-arena'

    def test_result_names_the_active_generation(self):
        self.assertEqual(PACKS['B'].generation, self.result.get('arena_generation'))

    def test_result_manifest_sha_is_of_the_copied_manifest(self):
        copied = self.target / 'runs' / PACKS['B'].generation / 'manifest.json'
        self.assertEqual(sha(copied.read_bytes()), self.result.get('arena_manifest_sha256'))
        # e é o mesmo do manifesto de origem (cópia idêntica)
        self.assertEqual(PACKS['B'].manifest_sha256, self.result.get('arena_manifest_sha256'))

    def test_result_has_research_built_at(self):
        self.assertEqual('2026-12-02T10:00:00+00:00', self.result.get('arena_research_built_at'))

    def test_copy_has_pointer_manifest_and_database_identical_to_source(self):
        gen = PACKS['B'].generation
        for name in ('current.json', f'runs/{gen}/manifest.json', f'runs/{gen}/{DATABASE}'):
            with self.subTest(file=name):
                self.assertEqual((self.source / name).read_bytes(), (self.target / name).read_bytes())

    def test_copy_reads_as_verified_pack(self):
        # ponteiro, manifesto, identidade e banco verificados pelo leitor do app
        folder, manifest = pointed_generation(self.target, verify_database=True)
        self.assertEqual(PACKS['B'].generation, manifest['generation'])
        runtime = ArenaRuntime.open(self.target)
        self.assertIsNotNone(runtime)
        runtime.close()   # Windows: banco aberto impede a limpeza da pasta temporária

    def test_only_runtime_arena_is_added_to_the_app(self):
        added = all_paths(self.app) - self.app_paths_before
        outside = sorted(p for p in added if p != 'data/runtime-arena' and not p.startswith('data/runtime-arena/'))
        self.assertEqual([], outside)
        # o que já existia no app continua igual
        after = file_tree(self.app)
        self.assertEqual(self.app_before, {k: v for k, v in after.items() if k in self.app_before})

    def test_source_pack_is_not_changed(self):
        install(self.tmp / 'reference', PACKS['B'])
        self.assertEqual(file_tree(self.tmp / 'reference'), file_tree(self.source))


# =========================================================================================
# 2. Pacote inválido: pulado, motivo sem caminho, nada criado no app
# =========================================================================================

class BundleSkipsInvalidPack(BundleCase):
    def check_skipped(self):
        result = self.bundle()
        self.assert_skipped(result)
        self.assert_reason_has_no_path(result['arena_skipped'])
        self.assert_app_untouched()
        self.assertFalse((self.app / 'data' / 'runtime-arena').exists())

    def test_absent_pack(self):
        self.check_skipped()

    def test_pointer_json_not_an_object(self):
        install(self.source, PACKS['A'])
        for text in ('[]', '"synthetic"', 'null', '3', 'true'):
            with self.subTest(pointer=text):
                (self.source / 'current.json').write_text(text, encoding='utf-8')
                self.check_skipped()

    def test_tampered_manifest(self):
        install(self.source, PACKS['A'])
        manifest = self.source / 'runs' / PACKS['A'].generation / 'manifest.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')   # não bate com o ponteiro
        self.check_skipped()

    def test_tampered_database(self):
        install(self.source, PACKS['A'])
        database = self.source / 'runs' / PACKS['A'].generation / DATABASE
        data = bytearray(database.read_bytes())
        data[-1] ^= 0xFF   # mesmo tamanho, hash diferente do manifesto
        database.write_bytes(bytes(data))
        self.check_skipped()


# =========================================================================================
# 3. Pasta runtime-arena já existente no app: não mexe, diz que pulou
# =========================================================================================

class BundleKeepsExistingAppFolder(BundleCase):
    def setUp(self):
        super().setUp()
        install(self.source, PACKS['B'])
        existing = self.app / 'data' / 'runtime-arena'
        install(existing, PACKS['A'])
        (existing / 'synthetic-preexisting.txt').write_text('synthetic', encoding='utf-8')
        self.app_before = file_tree(self.app)
        self.app_paths_before = all_paths(self.app)

    def test_existing_folder_is_not_changed_and_result_is_skipped(self):
        result = self.bundle()
        self.assert_skipped(result)
        self.assert_reason_has_no_path(result['arena_skipped'])
        self.assert_app_untouched()


# =========================================================================================
# 4. Falha no meio da cópia: nada parcial no app; limpeza falhando levanta erro
# =========================================================================================

def failing_copyfile_after(count):
    """Copia `count` arquivos de verdade e falha no seguinte (cópia parcial)."""
    calls = {'n': 0}

    def copyfile(src, dst, *args, **kwargs):
        calls['n'] += 1
        if calls['n'] > count:
            raise OSError('synthetic copy failure')
        return REAL_COPYFILE(src, dst, *args, **kwargs)
    return copyfile, calls


class BundleNeverLeavesPartialCopy(BundleCase):
    def setUp(self):
        super().setUp()
        install(self.source, PACKS['B'])

    def test_copy_failure_leaves_app_untouched_and_skips(self):
        # design.md: o build só para se a cópia falha E não pode ser removida; aqui ela pode
        copyfile, calls = failing_copyfile_after(1)
        with mock.patch('shutil.copyfile', side_effect=copyfile):
            result = self.bundle()
        self.assertGreaterEqual(calls['n'], 2, 'a cópia deveria passar por shutil.copyfile')
        self.assert_skipped(result)
        self.assert_reason_has_no_path(result['arena_skipped'])
        self.assert_app_untouched()

    def test_copy_failure_on_first_file_leaves_app_untouched(self):
        copyfile, calls = failing_copyfile_after(0)
        with mock.patch('shutil.copyfile', side_effect=copyfile):
            try:
                self.bundle()
            except Exception:
                pass   # o resultado é o tema do teste acima; aqui só o estado do app
        self.assertGreaterEqual(calls['n'], 1)
        self.assert_app_untouched()

    def test_cleanup_failure_raises(self):
        copyfile, calls = failing_copyfile_after(1)

        def refuse(*args, **kwargs):
            raise PermissionError('synthetic cleanup failure')
        patches = [mock.patch('shutil.copyfile', side_effect=copyfile),
                   mock.patch('shutil.rmtree', side_effect=refuse),
                   mock.patch('os.remove', side_effect=refuse),
                   mock.patch('os.unlink', side_effect=refuse),
                   mock.patch('os.rmdir', side_effect=refuse),
                   mock.patch.object(Path, 'unlink', side_effect=refuse, autospec=True),
                   mock.patch.object(Path, 'rmdir', side_effect=refuse, autospec=True)]
        for patch in patches:
            patch.start()
        try:
            with self.assertRaises(Exception):
                self.bundle()
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertGreaterEqual(calls['n'], 2)


# =========================================================================================
# 5. active_root no app instalado: embutido = checkout
# =========================================================================================

class ActiveRootEmbeddedVersusDownloaded(BundleCase):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / 'user'
        self.user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.user),
                                           'ARAM_CARTINHA_DATA_UPDATES': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.store = self.user / 'arena-data-packs'
        self.embedded = self.app / 'data' / 'runtime-arena'

    def active(self):
        return Path(channel.active_root(self.embedded, self.user))

    def test_tie_keeps_embedded(self):
        # A e A_TIE: mesma data de pesquisa, gerações diferentes -> empate -> embutido
        install(self.embedded, PACKS['A'])
        install(self.store, PACKS['A_TIE'])
        self.assertEqual(self.embedded, self.active())

    def test_tie_keeps_embedded_either_way(self):
        install(self.embedded, PACKS['A_TIE'])
        install(self.store, PACKS['A'])
        self.assertEqual(self.embedded, self.active())

    def test_tie_with_same_generation_keeps_embedded(self):
        install(self.embedded, PACKS['A'])
        install(self.store, PACKS['A'])
        self.assertEqual(self.embedded, self.active())

    def test_newer_download_wins(self):
        install(self.embedded, PACKS['A'])
        install(self.store, PACKS['B'])
        self.assertEqual(self.store, self.active())

    def test_newer_embedded_wins(self):
        install(self.embedded, PACKS['B'])
        install(self.store, PACKS['A'])
        self.assertEqual(self.embedded, self.active())

    def test_installed_app_tie_keeps_embedded(self):
        # app instalado (frozen): download habilitado mesmo sem a variável
        install(self.embedded, PACKS['A'])
        install(self.store, PACKS['A_TIE'])
        with mock.patch.dict(os.environ):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            with mock.patch.object(sys, 'frozen', True, create=True):
                self.assertEqual(self.embedded, self.active())

    def test_installed_app_newer_download_wins(self):
        install(self.embedded, PACKS['A'])
        install(self.store, PACKS['B'])
        with mock.patch.dict(os.environ):
            os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)
            with mock.patch.object(sys, 'frozen', True, create=True):
                self.assertEqual(self.store, self.active())

    def test_bundled_pack_is_used_against_older_download(self):
        # ponta a ponta: o que bundle copia é o que o app lê
        install(self.source, PACKS['B'])
        self.assertEqual(PACKS['B'].generation, self.bundle().get('arena_generation'))
        install(self.store, PACKS['A'])
        self.assertEqual(self.embedded, self.active())


# =========================================================================================
# 6. build_windows.build: recusa runtime-arena parcial quando a Arena foi pulada
#    (PyInstaller e ISCC trocados por mocks; nada roda de verdade)
# =========================================================================================

class BuildRefusesPartialArena(unittest.TestCase):
    COMPILER = 'synthetic-ISCC.exe'

    def setUp(self):
        from tools.release import build_windows
        from tools.version import APP_VERSION
        self.build_windows = build_windows
        TMP_PARENT.mkdir(parents=True, exist_ok=True)
        holder = tempfile.TemporaryDirectory(dir=TMP_PARENT, prefix='synthetic-arena-build-',
                                             ignore_cleanup_errors=True)
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.pack = self.root / 'data' / 'runtime' / 'runs' / 'synthetic-mayhem'
        self.pack.mkdir(parents=True)
        (self.pack / 'manifest.json').write_text('{"generation": "synthetic-mayhem", "files": []}',
                                                 encoding='utf-8')
        (self.root / 'data' / 'runtime' / 'current.json').write_text('{"generation": "synthetic-mayhem"}',
                                                                     encoding='utf-8')
        self.app = self.root / 'dist' / APP_VERSION / 'AramCartinhaOverlay'
        self.calls = []

    def fake_run(self, args, *a, **k):
        self.calls.append([str(x) for x in args])
        return mock.Mock(returncode=0)

    def run_build(self, bundle):
        manifest = {'generation': 'synthetic-mayhem', 'files': []}
        with mock.patch.object(self.build_windows, 'app_root', return_value=self.root), \
                mock.patch.object(self.build_windows, 'active_pack', return_value=(self.pack, manifest)), \
                mock.patch.object(self.build_windows.subprocess, 'run', side_effect=self.fake_run), \
                mock.patch.object(channel, 'bundle', side_effect=bundle):
            self.build_windows.build(self.COMPILER)

    def compiler_called(self):
        return any(self.COMPILER in ' '.join(call) for call in self.calls)

    def test_refuses_partial_runtime_arena_when_skipped(self):
        def partial_bundle(project_root, app_folder):
            partial = Path(app_folder) / 'data' / 'runtime-arena' / 'runs'
            partial.mkdir(parents=True)
            (partial / 'synthetic-partial.bin').write_bytes(b'partial')
            return {'arena_generation': None, 'arena_skipped': 'OSError: synthetic'}
        with self.assertRaises(Exception) as ctx:
            self.run_build(partial_bundle)
        self.assertNotIsInstance(ctx.exception, FileNotFoundError)   # recusa, não erro acidental
        self.assertFalse(self.compiler_called(), 'o instalador não pode ser montado')

    def test_bundle_error_stops_the_build(self):
        # design.md: "Se uma cópia falha e não pode ser removida, o build para."
        boom = RuntimeError('synthetic arena cleanup failure')

        def failing_bundle(project_root, app_folder):
            raise boom
        with self.assertRaises(Exception) as ctx:
            self.run_build(failing_bundle)
        chain, error = [], ctx.exception
        while error is not None and len(chain) < 10:
            chain.append(error)
            error = error.__cause__ or error.__context__
        self.assertIn(boom, chain)
        self.assertFalse(self.compiler_called())


if __name__ == '__main__':
    unittest.main()
