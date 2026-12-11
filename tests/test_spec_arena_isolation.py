"""Testes de especificação: isolamento Mayhem x Arena (estático).

Regras (costura ampliada, decisão do usuário de 10/12/2026):
- docs/architecture-decisions.md, "Arena no mesmo app" e "Ampliação";
  docs/arena/design.md, "Canal de dados (fase 5)" -> "Pacote no instalador".
- O casco do app (tools/live/debug_overlay.py e tools/launcher/state.py) pode importar só
  tools.arena.mode (detecção) e tools.arena.overlay (painel).
- O build (tools/release/build_windows.py) pode importar só tools.arena.channel.
- A janela do launcher (tools/launcher/window.py) pode importar só tools.arena.launcher
  (Ampliação de 10/12/2026, aba "Arena"); o import fica dentro da proteção da aba.
- Nenhum outro módulo do Mayhem importa tools.arena.
- Nenhum módulo do Mayhem (casco e build incluídos) cita data/arena ou runtime-arena: quem
  conhece o caminho é o canal de Arena.
- Módulos do Mayhem: tools/data, tools/recommendation, tools/live, tools/items, tools/launcher,
  tools/release (pedido do coordenador).
- No sentido inverso, de tools.items os módulos de tools/arena só importam tools.items.lcu
  (cliente HTTP local compartilhado; design.md "Arsenal (implementado em 10/12/2026)").
Análise de texto/AST, sem importar os módulos do Mayhem.
"""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAYHEM_PACKAGES = ('data', 'recommendation', 'live', 'items', 'launcher', 'release')
# architecture-decisions.md "Arena no mesmo app" + "Ampliação": cada ponto de costura e os únicos
# módulos de Arena que ele pode importar
SHELL = ('tools/live/debug_overlay.py', 'tools/launcher/state.py')
ALLOWED_SEAM = {'tools.arena.mode', 'tools.arena.overlay'}
BUILD = 'tools/release/build_windows.py'
ALLOWED_BUILD = {'tools.arena.channel'}
LAUNCHER_WINDOW = 'tools/launcher/window.py'
ALLOWED_LAUNCHER = {'tools.arena.launcher'}
SEAMS = {**{name: ALLOWED_SEAM for name in SHELL}, BUILD: ALLOWED_BUILD,
         LAUNCHER_WINDOW: ALLOWED_LAUNCHER}

# referências a caminhos de dados da Arena, em qualquer forma comum de escrever
PATH_PATTERNS = (
    re.compile(r'data\s*[/\\]+\s*arena', re.I),                       # 'data/arena', r'data\arena'
    re.compile(r'''['"]data['"]\s*[/,]\s*['"]arena''', re.I),           # 'data' / 'arena', join('data','arena')
    re.compile(r'runtime-arena', re.I),
    re.compile(r'''['"]arena['"]\s*/\s*['"]intake''', re.I),
)


def rel(path):
    return path.relative_to(ROOT).as_posix()


def mayhem_files(suffixes=('.py', '.ps1', '.json', '.cmd', '.bat', '.spec', '.iss', '.toml', '.txt')):
    for package in MAYHEM_PACKAGES:
        base = ROOT / 'tools' / package
        if not base.exists():
            continue
        for path in base.rglob('*'):
            if path.is_file() and path.suffix.lower() in suffixes and '__pycache__' not in path.parts:
                yield path


def arena_imports(tree):
    """Módulos de Arena importados, já resolvidos ('tools.arena.mode', 'tools.arena', ...).

    `from tools.arena import x` conta como 'tools.arena.x'; import relativo de 'arena' e
    `from tools import arena` contam como o pacote inteiro (fora da costura).
    """
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'tools.arena' or alias.name.startswith('tools.arena.'):
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if node.level == 0 and module == 'tools.arena':
                found.extend(f'tools.arena.{a.name}' for a in node.names)
            elif node.level == 0 and module.startswith('tools.arena.'):
                found.append(module)
            elif node.level == 0 and module == 'tools' and any(a.name == 'arena' for a in node.names):
                found.append('tools.arena')
            elif node.level and (module == 'arena' or module.startswith('arena.')):
                found.append(f'relative {module}')
            elif node.level >= 2 and module == '' and any(a.name == 'arena' for a in node.names):
                found.append('relative arena')
        elif isinstance(node, ast.Call):
            # importlib.import_module('tools.arena...') / __import__('tools.arena')
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                        and arg.value.startswith('tools.arena'):
                    found.append(arg.value)
    return found


def imports_of(path):
    return arena_imports(ast.parse(path.read_text(encoding='utf-8'), filename=str(path)))


class ImportClassifierSelfTest(unittest.TestCase):
    """Garante que os testes de costura não passam por o classificador não enxergar nada."""

    def classify(self, source):
        return arena_imports(ast.parse(source))

    def test_allowed_forms_resolve_to_seam_modules(self):
        self.assertEqual(['tools.arena.mode'], self.classify('from tools.arena.mode import is_arena_live'))
        self.assertEqual(['tools.arena.overlay'], self.classify(
            'def f():\n    from tools.arena.overlay import ArenaPanel\n'))
        self.assertEqual(['tools.arena.mode'], self.classify('from tools.arena import mode'))

    def test_forbidden_forms_are_seen(self):
        cases = {
            'from tools.arena.runtime_reader import ArenaRuntime': 'tools.arena.runtime_reader',
            'from tools.arena import panel': 'tools.arena.panel',
            'import tools.arena.pipeline': 'tools.arena.pipeline',
            'from tools import arena': 'tools.arena',
            'import importlib\nimportlib.import_module("tools.arena.acquire")': 'tools.arena.acquire',
        }
        for source, module in cases.items():
            with self.subTest(source=source):
                found = self.classify(source)
                self.assertIn(module, found)
                self.assertFalse(set(found) <= ALLOWED_SEAM)

    def test_build_seam_forms_resolve_to_channel(self):
        self.assertEqual(['tools.arena.channel'], self.classify(
            'def build():\n    from tools.arena.channel import bundle as bundle_arena\n'))
        self.assertEqual(['tools.arena.channel'], self.classify('from tools.arena import channel'))

    def test_channel_is_not_allowed_in_shell_nor_mode_in_build(self):
        self.assertNotIn('tools.arena.channel', ALLOWED_SEAM)
        self.assertNotIn('tools.arena.mode', ALLOWED_BUILD)
        self.assertNotIn('tools.arena.overlay', ALLOWED_BUILD)

    def test_launcher_seam_is_only_arena_launcher(self):
        # Ampliação 10/12/2026: a janela importa tools.arena.launcher "e só ele"
        self.assertEqual({'tools.arena.launcher'}, ALLOWED_LAUNCHER)
        self.assertNotIn('tools.arena.launcher', ALLOWED_SEAM)
        self.assertNotIn('tools.arena.launcher', ALLOWED_BUILD)
        self.assertEqual(['tools.arena.launcher'], self.classify(
            'def f():\n    try:\n        from tools.arena.launcher import ArenaTab\n'
            '    except Exception:\n        pass\n'))


class MayhemDoesNotImportArenaTests(unittest.TestCase):
    def test_mayhem_packages_exist(self):
        # garante que o teste abaixo não passa por não achar nada
        for package in MAYHEM_PACKAGES:
            with self.subTest(package=package):
                self.assertTrue((ROOT / 'tools' / package).is_dir())

    def test_seam_files_exist(self):
        for name in SEAMS:
            with self.subTest(file=name):
                self.assertTrue((ROOT / name).is_file())

    def test_no_mayhem_module_outside_seams_imports_tools_arena(self):
        # "nenhum outro módulo do Mayhem importa tools.arena" (fora do casco e do build)
        offenders = {}
        for path in mayhem_files(('.py',)):
            if rel(path) in SEAMS:
                continue
            found = imports_of(path)
            if found:
                offenders[rel(path)] = found
        self.assertEqual(offenders, {})

    def test_shell_imports_only_mode_and_overlay(self):
        # design.md: o casco importa "apenas tools.arena.mode e tools.arena.overlay"; acquire,
        # adapters, pipeline, runtime, runtime_reader, panel ou o pacote inteiro são falha
        offenders = {}
        for name in SHELL:
            extra = [m for m in imports_of(ROOT / name) if m not in ALLOWED_SEAM]
            if extra:
                offenders[name] = extra
        self.assertEqual(offenders, {})

    def test_build_imports_only_channel(self):
        # "Ampliação": o build pode importar tools.arena.channel, e só ele
        extra = [m for m in imports_of(ROOT / BUILD) if m not in ALLOWED_BUILD]
        self.assertEqual(extra, [])

    def test_launcher_window_imports_only_arena_launcher(self):
        # Ampliação 10/12/2026: nada de channel/overlay/mode nem do pacote inteiro na janela
        extra = [m for m in imports_of(ROOT / LAUNCHER_WINDOW) if m not in ALLOWED_LAUNCHER]
        self.assertEqual(extra, [])

    def test_no_mayhem_file_outside_seams_mentions_tools_arena_module_path(self):
        pattern = re.compile(r'tools[./\\]arena\b')
        offenders = [rel(p) for p in mayhem_files()
                     if rel(p) not in SEAMS
                     and pattern.search(p.read_text(encoding='utf-8', errors='replace'))]
        self.assertEqual(offenders, [])

    def test_seams_mention_only_their_modules(self):
        # cita o diretório (comentário "Arena lives in tools/arena") pode; módulo de Arena fora
        # da costura de cada arquivo, não (nem em string, ex.: import dinâmico ou caminho)
        dotted = re.compile(r'tools\.arena\.(\w+)')
        slashed = re.compile(r'tools[/\\]arena[/\\](\w+)')
        offenders = {}
        for name, allowed in SEAMS.items():
            text = (ROOT / name).read_text(encoding='utf-8', errors='replace')
            modules = {f'tools.arena.{m}' for m in dotted.findall(text) + slashed.findall(text)}
            extra = sorted(modules - allowed)
            if extra:
                offenders[name] = extra
        self.assertEqual(offenders, {})


class MayhemDoesNotReferenceArenaDataTests(unittest.TestCase):
    def test_no_mayhem_file_references_data_arena_or_runtime_arena(self):
        # vale também para o casco e para o build: quem conhece o caminho é o canal de Arena
        offenders = {}
        for path in mayhem_files():
            text = path.read_text(encoding='utf-8', errors='replace')
            hits = [p.pattern for p in PATH_PATTERNS if p.search(text)]
            if hits:
                offenders[rel(path)] = hits
        self.assertEqual(offenders, {})


def items_imports(tree):
    """Módulos de tools.items importados por um módulo de tools/arena, já resolvidos.

    `from tools.items import lcu` conta como 'tools.items.lcu'; `from tools import items` e
    `from .. import items` contam como o pacote inteiro; `from ..items.x import y` como 'tools.items.x'.
    """
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'tools.items' or alias.name.startswith('tools.items.'):
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if node.level == 0 and module == 'tools.items':
                found.extend(f'tools.items.{a.name}' for a in node.names)
            elif node.level == 0 and module.startswith('tools.items.'):
                found.append(module)
            elif node.level == 0 and module == 'tools' and any(a.name == 'items' for a in node.names):
                found.append('tools.items')
            elif node.level >= 2 and module == 'items':
                found.extend(f'tools.items.{a.name}' for a in node.names)
            elif node.level >= 2 and module.startswith('items.'):
                found.append(f'tools.{module}')
            elif node.level >= 2 and module == '' and any(a.name == 'items' for a in node.names):
                found.append('tools.items')
        elif isinstance(node, ast.Call):
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                        and arg.value.startswith('tools.items'):
                    found.append(arg.value)
    return found


# Pedido do coordenador (10/12/2026) e design.md "Arsenal": a Arena só reaproveita o cliente HTTP
# local (tools.items.lcu); nada do importador/arsenais do Mayhem
ALLOWED_ARENA_FROM_ITEMS = {'tools.items.lcu'}


class ArenaUsesOnlyLcuFromItemsTests(unittest.TestCase):
    def classify(self, source):
        return items_imports(ast.parse(source))

    def test_classifier_sees_allowed_and_forbidden_forms(self):
        allowed = ('from tools.items.lcu import COLLECTION_LOCK, Lcu',
                   'from tools.items import lcu',
                   'import tools.items.lcu',
                   'from ..items.lcu import Lcu')
        for source in allowed:
            with self.subTest(source=source):
                self.assertEqual(['tools.items.lcu'], self.classify(source))
        forbidden = {
            'from tools.items.import_sets import Importer': 'tools.items.import_sets',
            'from tools.items import static_sets': 'tools.items.static_sets',
            'from tools import items': 'tools.items',
            'import tools.items.watcher': 'tools.items.watcher',
            'from ..items import import_sets': 'tools.items.import_sets',
            'import importlib\nimportlib.import_module("tools.items.static_sets")': 'tools.items.static_sets',
        }
        for source, module in forbidden.items():
            with self.subTest(source=source):
                found = self.classify(source)
                self.assertIn(module, found)
                self.assertFalse(set(found) <= ALLOWED_ARENA_FROM_ITEMS)

    def test_arena_modules_import_only_lcu_from_items(self):
        offenders = {}
        for path in (ROOT / 'tools' / 'arena').rglob('*.py'):
            if '__pycache__' in path.parts:
                continue
            extra = [m for m in items_imports(ast.parse(path.read_text(encoding='utf-8'), filename=str(path)))
                     if m not in ALLOWED_ARENA_FROM_ITEMS]
            if extra:
                offenders[rel(path)] = extra
        self.assertEqual(offenders, {})

    def test_arena_item_sets_module_exists_and_uses_lcu(self):
        # garante que o caso acima não passa por não achar o módulo novo
        path = ROOT / 'tools' / 'arena' / 'item_sets.py'
        self.assertTrue(path.is_file())
        self.assertIn('tools.items.lcu', items_imports(ast.parse(path.read_text(encoding='utf-8'))))


class ArenaIntakeIsSeparateTests(unittest.TestCase):
    def test_arena_intake_is_not_the_mayhem_intake(self):
        # design.md: Aquisição Mayhem em data/intake/, Arena em data/arena/intake/
        from tools.arena import acquire
        intake = Path(acquire.INTAKE).resolve()
        self.assertEqual(intake, (ROOT / 'data' / 'arena' / 'intake').resolve())
        self.assertNotEqual(intake, (ROOT / 'data' / 'intake').resolve())


if __name__ == '__main__':
    unittest.main()
