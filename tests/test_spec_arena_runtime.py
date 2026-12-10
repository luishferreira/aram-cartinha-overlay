"""Testes de especificação do pacote de runtime de Arena: gerador (tools.arena.runtime) e
leitor do app (tools.arena.runtime_reader).

Fonte das expectativas: pedido do coordenador (regras do runtime de Arena), docs/arena/design.md
("Divisão Mayhem x Arena": runtime separado, sem score na v1, evidência bruta por fonte;
"Pipeline de pesquisa": runs imutáveis, build != ativação, ausência na OP.GG = não listada) e
CLAUDE.md (nada promediado entre fontes, indefinido fica indefinido, desconhecido não vira veto).

Tudo sintético: a run de pesquisa vem da rodada sintética de tests/test_spec_arena_pipeline.py,
montada em pasta temporária. Sem rede e sem tocar em data/ do projeto.

Os valores esperados de fidelidade vêm da run de pesquisa sintética (lida direto do SQLite dela),
porque a regra é "todo valor da pesquisa chega igual ao pacote".
"""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import unittest
from unittest import mock

from tools.arena import pipeline, runtime
from tools.arena.runtime_reader import ArenaRuntime
from tests.test_spec_arena_pipeline import ROOT, ROUND, ArenaCase, blitz_champion, opgg_champion, tree_snapshot

HEX24 = re.compile(r'[0-9a-f]{24}')
SOURCES = {'opgg', 'blitz', 'arenasweats'}


def file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def as_details(value):
    """Detalhes do recorte: aceita dict ou o texto JSON (a representação não está especificada)."""
    return json.loads(value) if isinstance(value, str) else value


class RuntimeCase(ArenaCase):
    """Rodada sintética ajustada para o runtime:
    - nomes PT diferentes dos EN (para provar que cada um chega ao pacote);
    - Jax (24): Blitz lista as cartas 11 e 12; OP.GG e ArenaSweats só a 11. Então a carta 12
      no Jax existe só na Blitz (as outras fontes "não listam", o que não é zero).
    """

    def setUp(self):
        super().setUp()
        self.runtime_root = self.tmp / 'runtime'
        pt = self.round.files['opgg/meta-augments-pt_BR.json']['data']
        names = {11: 'Valsa das Lâminas sintética', 12: 'Tufão sintético', 13: 'Missão: Asas de Aço'}
        for entry in pt:
            entry['name'] = names[entry['id']]
        self.round.files['blitz/champion-24.json'] = blitz_champion(24, '16.23', [11, 12])
        self.round.files['opgg/champion-24-16.23.json'] = opgg_champion(24, 200, [11])

    # --- pesquisa -----------------------------------------------------------------------
    def research(self, name=ROUND, activate=True):
        manifest = self.build(name)
        self.assertTrue(manifest['ok'], f'rodada sintética deveria ser limpa: {manifest["checks"]}')
        if activate:
            pipeline.activate(manifest['run_id'], pipeline_root=self.pipeline_root)
        return manifest

    def research_db_path(self, run_id):
        return self.pipeline_root / 'runs' / run_id / 'arena.sqlite'

    # --- runtime ------------------------------------------------------------------------
    def pack(self, run_id=None):
        return runtime.build(run_id, pipeline_root=self.pipeline_root, runtime_root=self.runtime_root)

    def gen_dir(self, generation):
        return self.runtime_root / 'runs' / generation

    def runtime_entries(self):
        runs = self.runtime_root / 'runs'
        return sorted(p.name for p in runs.iterdir()) if runs.exists() else []

    def ready(self):
        """Run de pesquisa ativa + geração de runtime ativa."""
        research = self.research()
        generation = self.pack()['generation']
        runtime.activate(generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        return research, generation

    def open(self, root=None):
        reader = ArenaRuntime.open(root or self.runtime_root)
        if reader is not None:
            self.addCleanup(reader.close)
        return reader

    def pointer(self):
        return json.loads((self.runtime_root / 'current.json').read_text('utf-8'))

    def edit_manifest(self, generation, change):
        path = self.gen_dir(generation) / 'manifest.json'
        manifest = json.loads(path.read_text('utf-8'))
        change(manifest)
        path.write_text(json.dumps(manifest), encoding='utf-8')

    def assert_verify_rejects(self, generation=None):
        """Verify 'detecta': devolve ok=False ou recusa com erro (as duas formas valem)."""
        try:
            result = runtime.verify(generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        except (ValueError, FileNotFoundError, OSError):
            return
        self.assertFalse(result['ok'], f'verify deveria recusar {generation!r}: {result}')


# --- Build --------------------------------------------------------------------------------

class BuildUsesActiveResearchRun(RuntimeCase):
    def test_without_run_id_uses_active_research_run(self):
        # duas runs; a ativa é a segunda -> o pacote deriva dela
        self.research(ROUND, activate=False)
        second = self.research('synthetic-arena-round-2', activate=True)
        manifest = self.pack()
        self.assertEqual(second['run_id'], manifest['research_run'])

    def test_explicit_run_id_overrides_active(self):
        first = self.research(ROUND, activate=False)
        self.research('synthetic-arena-round-2', activate=True)
        manifest = self.pack(first['run_id'])
        self.assertEqual(first['run_id'], manifest['research_run'])

    def test_without_run_id_and_without_active_run_is_refused(self):
        self.research(activate=False)
        with self.assertRaises(Exception):
            self.pack()
        self.assertEqual([], self.runtime_entries())


class BuildCreatesGeneration(RuntimeCase):
    def test_generation_has_database_and_manifest(self):
        self.research()
        manifest = self.pack()
        folder = self.gen_dir(manifest['generation'])
        self.assertTrue((folder / 'arena-runtime.sqlite').is_file())
        self.assertTrue((folder / 'manifest.json').is_file())
        self.assertEqual(manifest['generation'],
                         json.loads((folder / 'manifest.json').read_text('utf-8'))['generation'])

    def test_generation_is_24_hex_chars(self):
        self.research()
        generation = self.pack()['generation']
        self.assertRegex(generation, r'\A[0-9a-f]{24}\Z')

    def test_generation_is_deterministic_for_same_inputs(self):
        # mesma run, mesmo código, mesmo esquema -> mesma geração em outra raiz
        research = self.research()
        first = self.pack()['generation']
        other = runtime.build(research['run_id'], pipeline_root=self.pipeline_root,
                              runtime_root=self.tmp / 'runtime-other')['generation']
        self.assertEqual(first, other)

    def test_generation_changes_with_research_run(self):
        first = self.research(ROUND, activate=False)
        second = self.research('synthetic-arena-round-2', activate=False)
        self.assertNotEqual(self.pack(first['run_id'])['generation'],
                            self.pack(second['run_id'])['generation'])

    def test_generation_changes_with_code(self):
        research = self.research()
        first = self.pack()['generation']
        with mock.patch.object(runtime, 'code_fingerprint', return_value='synthetic-other-code'):
            second = runtime.build(research['run_id'], pipeline_root=self.pipeline_root,
                                   runtime_root=self.tmp / 'runtime-other')['generation']
        self.assertNotEqual(first, second)

    def test_build_never_activates(self):
        self.research()
        self.pack()
        self.assertFalse((self.runtime_root / 'current.json').exists())


class BuildRefusals(RuntimeCase):
    def test_research_run_with_errors_is_refused(self):
        self.round.manifest['blitz']['status'] = 'partial'
        research = self.build()
        self.assertFalse(research['ok'])
        with self.assertRaises(Exception):
            self.pack(research['run_id'])
        self.assertEqual([], self.runtime_entries())

    def test_tampered_research_database_is_refused(self):
        research = self.research()
        connection = sqlite3.connect(self.research_db_path(research['run_id']))
        connection.execute("UPDATE champion_stats SET value = 0.99 WHERE metric = 'pick_rate'")
        connection.commit()
        connection.close()
        with self.assertRaises(Exception):
            self.pack()
        self.assertEqual([], self.runtime_entries())

    def test_research_run_of_another_schema_is_refused(self):
        # run coerente consigo mesma, mas gravada com um esquema que o runtime não conhece.
        # design.md "Builds de Arena": o runtime aceita pesquisa de esquema 2 ou 3; 3 deixou de
        # ser "outro esquema" (10/12/2026). Abaixo (1) e acima (4, 99) continuam recusados.
        for schema in (1, 4, 99):
            with self.subTest(schema=schema):
                self.pipeline_root = self.tmp / f'pipeline-schema-{schema}'
                with mock.patch.object(pipeline, 'SCHEMA_VERSION', schema):
                    research = self.build()
                self.assertEqual(schema, research['schema_version'])
                with self.assertRaises(Exception):
                    self.pack(research['run_id'])
                self.assertEqual([], self.runtime_entries())

    def test_existing_generation_is_refused_and_kept(self):
        self.research()
        generation = self.pack()['generation']
        folder = self.gen_dir(generation)
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        with self.assertRaises(FileExistsError):
            self.pack()
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})

    def test_failure_in_the_middle_leaves_no_partial_generation(self):
        self.research()
        with mock.patch.object(runtime, 'write_database', side_effect=RuntimeError('synthetic disk failure')):
            with self.assertRaises(RuntimeError):
                self.pack()
        self.assertEqual([], self.runtime_entries(), 'nem pasta final nem temporária podem sobrar')
        # nova tentativa funciona
        generation = self.pack()['generation']
        self.assertEqual([generation], self.runtime_entries())


# --- Fidelidade ---------------------------------------------------------------------------

CHAMPION_ROWS_RESEARCH = """
SELECT s.source, s.champion_id, s.metric, s.unit, s.scope_key, sc.patch, sc.details, s.value, typeof(s.value)
FROM champion_stats s JOIN scopes sc ON sc.scope_key = s.scope_key"""
AUGMENT_ROWS_RESEARCH = """
SELECT s.source, s.champion_id, s.augment_id, s.metric, s.unit, s.scope_key, sc.patch, sc.details,
       s.value, typeof(s.value)
FROM augment_stats s JOIN scopes sc ON sc.scope_key = s.scope_key"""
# chaves inteiras do pacote resolvidas de volta para os textos (esquema publicado em runtime.SCHEMA)
CHAMPION_ROWS_PACK = """
SELECT so.source, c.champion_id, m.metric, m.unit, sc.scope_id, sc.patch, sc.details, v.value, typeof(v.value)
FROM champion_values v JOIN champions c USING (champion_key) JOIN metrics m USING (metric_key)
JOIN sources so ON so.source_key = m.source_key JOIN scopes sc ON sc.scope_key = v.scope_key"""
AUGMENT_ROWS_PACK = """
SELECT so.source, c.champion_id, a.augment_id, m.metric, m.unit, sc.scope_id, sc.patch, sc.details,
       v.value, typeof(v.value)
FROM augment_values v JOIN champions c USING (champion_key) JOIN augments a USING (augment_key)
JOIN metrics m USING (metric_key) JOIN sources so ON so.source_key = m.source_key
JOIN scopes sc ON sc.scope_key = v.scope_key"""


class Fidelity(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.research_manifest, self.generation = self.ready()
        self.src = sqlite3.connect(f'file:{self.research_db_path(self.research_manifest["run_id"])}?mode=ro', uri=True)
        self.addCleanup(self.src.close)
        self.dst = sqlite3.connect(f'file:{self.gen_dir(self.generation) / "arena-runtime.sqlite"}?mode=ro', uri=True)
        self.addCleanup(self.dst.close)

    def rows(self, connection, query):
        return sorted(connection.execute(query).fetchall(), key=repr)

    def test_champion_values_identical_with_type(self):
        expected = self.rows(self.src, CHAMPION_ROWS_RESEARCH)
        self.assertTrue(expected)
        self.assertEqual(expected, self.rows(self.dst, CHAMPION_ROWS_PACK))

    def test_augment_values_identical_with_type(self):
        expected = self.rows(self.src, AUGMENT_ROWS_RESEARCH)
        self.assertTrue(expected)
        self.assertEqual(expected, self.rows(self.dst, AUGMENT_ROWS_PACK))

    def test_fixture_covers_integer_real_and_text(self):
        # pré-condição do teste de tipo: a run sintética tem os três tipos
        types = {r[0] for r in self.src.execute('SELECT typeof(value) FROM augment_stats '
                                                 'UNION SELECT typeof(value) FROM champion_stats')}
        self.assertTrue({'integer', 'real', 'text'} <= types, types)

    def test_scopes_identical(self):
        expected = self.rows(self.src, 'SELECT scope_key, source, patch, details FROM scopes')
        actual = self.rows(self.dst, 'SELECT sc.scope_id, so.source, sc.patch, sc.details '
                                     'FROM scopes sc JOIN sources so USING (source_key)')
        self.assertEqual(expected, actual)

    def test_champions_identical(self):
        query = 'SELECT champion_id, game_id, key, name_en, name_pt FROM champions'
        self.assertEqual(self.rows(self.src, query), self.rows(self.dst, query))

    def test_augments_identical_including_names_and_rarity(self):
        query = 'SELECT augment_id, game_id, name_en, name_pt, opgg_rarity, arenasweats_kind, sources FROM augments'
        self.assertEqual(self.rows(self.src, query), self.rows(self.dst, query))

    def test_no_extra_rows_means_nothing_combined_across_sources(self):
        # cada número do pacote é exatamente um número da pesquisa; nada somado/promediado a mais
        for research_table, pack_table in (('champion_stats', 'champion_values'), ('augment_stats', 'augment_values')):
            with self.subTest(table=pack_table):
                self.assertEqual(self.src.execute(f'SELECT count(*) FROM {research_table}').fetchone(),
                                 self.dst.execute(f'SELECT count(*) FROM {pack_table}').fetchone())

    def test_no_score_anywhere_in_pack(self):
        schema = ' '.join(r[0] or '' for r in self.dst.execute('SELECT sql FROM sqlite_master')).lower()
        for word in ('score', 'average', 'avg_'):
            self.assertNotIn(word, schema)
        metrics = {r[0] for r in self.dst.execute('SELECT metric FROM metrics')}
        research_metrics = {r[0] for r in self.src.execute(
            'SELECT metric FROM champion_stats UNION SELECT metric FROM augment_stats')}
        self.assertEqual(research_metrics, metrics, 'nenhuma métrica nova (ex.: score) no pacote')

    def test_reader_champion_matches_research_per_source(self):
        reader = self.open()
        for champion_id, game in (('champion:game:1', 1), ('champion:game:24', 24)):
            expected = {}
            for source, metric, unit, scope, patch, details, value in self.src.execute(
                    'SELECT s.source, s.metric, s.unit, s.scope_key, sc.patch, sc.details, s.value '
                    'FROM champion_stats s JOIN scopes sc USING (scope_key) WHERE champion_id = ?', (champion_id,)):
                expected.setdefault(source, {})[metric] = (value, type(value), unit, patch, scope, json.loads(details))
            got = reader.champion(game)
            actual = {source: {metric: (e['value'], type(e['value']), e['unit'], e['patch'], e['scope'],
                                        as_details(e['scope_details'])) for metric, e in metrics.items()}
                      for source, metrics in got.items()}
            with self.subTest(champion=game):
                self.assertEqual(expected, actual)

    def test_reader_has_no_score_key(self):
        reader = self.open()
        dumped = json.dumps(reader.champion(24), default=str).lower()
        self.assertNotIn('score', dumped)


# --- Verify e activate --------------------------------------------------------------------

class Verify(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.research()
        self.generation = self.pack()['generation']

    def test_untouched_generation_is_ok(self):
        self.assertTrue(runtime.verify(self.generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)['ok'])

    def test_altered_database_is_detected(self):
        connection = sqlite3.connect(self.gen_dir(self.generation) / 'arena-runtime.sqlite')
        connection.execute('UPDATE champion_values SET value = 0.99 WHERE rowid = 1')
        connection.commit()
        connection.close()
        self.assert_verify_rejects(self.generation)

    def test_altered_database_with_coherent_rehashed_manifest_is_detected(self):
        # "atacante" altera um número e regrava hashes coerentes no manifesto
        path = self.gen_dir(self.generation) / 'arena-runtime.sqlite'
        connection = sqlite3.connect(path)
        connection.execute('UPDATE champion_values SET value = 0.99 WHERE rowid = 1')
        connection.commit()
        connection.close()
        reader = runtime.connect_ro(path)
        try:
            content = runtime.content_digests(runtime.runtime_content(reader))
        finally:
            reader.close()

        def rehash(manifest):
            manifest['database_sha256'] = file_sha256(path)
            manifest['database_bytes'] = path.stat().st_size
            manifest['content_sha256'] = content
        self.edit_manifest(self.generation, rehash)
        self.assert_verify_rejects(self.generation)

    def test_untouched_generation_is_compared_with_available_research(self):
        result = runtime.verify(self.generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        self.assertTrue(result['ok'], result)
        self.assertIs(True, result['compared_with_research'])

    def test_without_research_run_only_internal_check_and_not_compared(self):
        # pipeline_root sem a run citada: só coerência interna, compared_with_research falso
        empty = self.tmp / 'synthetic-empty-pipeline'
        empty.mkdir()
        result = runtime.verify(self.generation, runtime_root=self.runtime_root, pipeline_root=empty)
        self.assertTrue(result['ok'], result)
        self.assertIs(False, result['compared_with_research'])

    def test_research_database_hash_differing_from_manifest_is_refused(self):
        # a run citada existe, mas o banco dela não tem mais o hash gravado em research_database_sha256
        run_id = json.loads((self.gen_dir(self.generation) / 'manifest.json').read_text('utf-8'))['research_run']
        connection = sqlite3.connect(self.research_db_path(run_id))
        connection.execute("UPDATE champion_stats SET value = 0.99 WHERE metric = 'pick_rate'")
        connection.commit()
        connection.close()
        self.assert_verify_rejects(self.generation)

    def test_altered_manifest_counts_are_detected(self):
        def bump(manifest):
            counts = manifest['counts']
            key = next(k for k, v in counts.items() if isinstance(v, int))
            counts[key] += 1
        self.edit_manifest(self.generation, bump)
        self.assert_verify_rejects(self.generation)

    def test_identity_fields_cannot_change_without_changing_generation(self):
        # a geração deriva de run de pesquisa, hash do banco, código e esquema
        path = self.gen_dir(self.generation) / 'manifest.json'
        original = path.read_bytes()
        for field, value in (('research_run', 'synthetic-other-run'),
                             ('research_database_sha256', '0' * 64),
                             ('code', '0' * 64), ('schema_version', 99)):
            with self.subTest(field=field):
                self.edit_manifest(self.generation, lambda m: m.__setitem__(field, value))
                self.assert_verify_rejects(self.generation)
                path.write_bytes(original)

    def test_generation_name_not_matching_folder_is_detected(self):
        other = 'abcdef0123456789abcdef01'
        self.assertNotEqual(other, self.generation)
        shutil.copytree(self.gen_dir(self.generation), self.gen_dir(other))
        self.assert_verify_rejects(other)

    def test_invalid_generation_names_are_refused(self):
        staging = f'.{self.generation}.building'
        shutil.copytree(self.gen_dir(self.generation), self.runtime_root / 'runs' / staging)
        for name in (staging, '.x.building', '../x', '../runs/' + self.generation,
                     'z' * 24, self.generation.upper() if self.generation.upper() != self.generation else 'G' * 24):
            with self.subTest(name=name):
                self.assert_verify_rejects(name)

    def test_without_argument_detects_manifest_differing_from_pointer(self):
        runtime.activate(self.generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        self.assertTrue(runtime.verify(runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)['ok'])
        self.edit_manifest(self.generation, lambda m: m.__setitem__('note', 'synthetic edited note'))
        self.assert_verify_rejects(None)

    def test_without_argument_and_without_pointer_is_not_ok(self):
        self.assert_verify_rejects(None)


class Activate(RuntimeCase):
    def test_activate_writes_pointer_fields(self):
        research = self.research()
        generation = self.pack()['generation']
        runtime.activate(generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        pointer = self.pointer()
        self.assertEqual(generation, pointer['generation'])
        self.assertEqual(file_sha256(self.gen_dir(generation) / 'manifest.json'), pointer['manifest_sha256'])
        self.assertEqual(research['run_id'], pointer['research_run'])
        self.assertIn('previous_generation', pointer)
        self.assertIsNone(pointer['previous_generation'])

    def test_activate_records_previous_generation(self):
        first = self.research(ROUND, activate=False)
        second = self.research('synthetic-arena-round-2', activate=False)
        g1 = self.pack(first['run_id'])['generation']
        g2 = self.pack(second['run_id'])['generation']
        runtime.activate(g1, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        runtime.activate(g2, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        pointer = self.pointer()
        self.assertEqual(g2, pointer['generation'])
        self.assertEqual(g1, pointer['previous_generation'])
        self.assertEqual(second['run_id'], pointer['research_run'])

    def test_activate_refuses_generation_failing_verify_and_keeps_pointer(self):
        first = self.research(ROUND, activate=False)
        second = self.research('synthetic-arena-round-2', activate=False)
        good = self.pack(first['run_id'])['generation']
        bad = self.pack(second['run_id'])['generation']
        runtime.activate(good, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        before = (self.runtime_root / 'current.json').read_bytes()
        connection = sqlite3.connect(self.gen_dir(bad) / 'arena-runtime.sqlite')
        connection.execute('UPDATE champion_values SET value = 0.99 WHERE rowid = 1')
        connection.commit()
        connection.close()
        with self.assertRaises(Exception):
            runtime.activate(bad, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        self.assertEqual(before, (self.runtime_root / 'current.json').read_bytes())

    def test_activate_refuses_invalid_name_without_pointer(self):
        self.research()
        self.pack()
        for name in ('../x', '.x.building', 'z' * 24):
            with self.subTest(name=name):
                with self.assertRaises(Exception):
                    runtime.activate(name, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        self.assertFalse((self.runtime_root / 'current.json').exists())


# --- Leitor -------------------------------------------------------------------------------

class ReaderImportsNothingFromCollectionOrPipeline(unittest.TestCase):
    def test_fresh_process_import_loads_no_forbidden_module(self):
        code = ('import json, sys; import tools.arena.runtime_reader; '
                'print(json.dumps(sorted(sys.modules)))')
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(0, result.returncode, result.stderr)
        modules = set(json.loads(result.stdout.strip().splitlines()[-1]))
        forbidden = {'tools.arena.acquire', 'tools.arena.pipeline', 'tools.arena.adapters',
                     'tools.arena.runtime', 'urllib.request'}
        self.assertEqual(set(), modules & forbidden)
        self.assertEqual([], sorted(m for m in modules if m == 'tools.data' or m.startswith('tools.data.')))


class ReaderOpen(RuntimeCase):
    def test_open_returns_active_pack(self):
        self.ready()
        self.assertIsNotNone(self.open())

    def test_no_pointer_returns_none(self):
        self.research()
        self.pack()
        self.assertIsNone(self.open())

    def test_missing_root_returns_none(self):
        self.assertIsNone(self.open(self.tmp / 'synthetic-nowhere'))

    def _repoint(self, generation):
        pointer = self.pointer()
        pointer['manifest_sha256'] = file_sha256(self.gen_dir(generation) / 'manifest.json')
        (self.runtime_root / 'current.json').write_text(json.dumps(pointer), encoding='utf-8')

    def test_other_kind_returns_none(self):
        _, generation = self.ready()
        self.edit_manifest(generation, lambda m: m.__setitem__('kind', 'synthetic-other-kind'))
        self._repoint(generation)   # ponteiro coerente: só o kind difere
        self.assertIsNone(self.open())

    def test_other_schema_returns_none(self):
        _, generation = self.ready()
        self.edit_manifest(generation, lambda m: m.__setitem__('schema_version', 99))
        self._repoint(generation)
        self.assertIsNone(self.open())

    def test_manifest_not_matching_pointer_returns_none(self):
        _, generation = self.ready()
        self.edit_manifest(generation, lambda m: m.__setitem__('note', 'synthetic edited note'))
        self.assertIsNone(self.open())

    def test_pointer_to_missing_generation_returns_none(self):
        self.ready()
        pointer = self.pointer()
        pointer['generation'] = 'abcdef0123456789abcdef01'
        (self.runtime_root / 'current.json').write_text(json.dumps(pointer), encoding='utf-8')
        self.assertIsNone(self.open())

    def test_hash_and_percent_in_folder_path(self):
        self.runtime_root = self.tmp / 'pack #1 %20 synthetic'
        self.ready()
        reader = self.open()
        self.assertIsNotNone(reader)
        self.assertEqual(SOURCES, set(reader.champion(24)))

    def test_created_in_one_thread_and_queried_in_another(self):
        self.ready()
        box = {}

        def create():
            box['reader'] = ArenaRuntime.open(self.runtime_root)
        thread = threading.Thread(target=create)
        thread.start()
        thread.join()
        reader = box['reader']
        self.assertIsNotNone(reader)
        self.addCleanup(reader.close)
        self.assertEqual(SOURCES, set(reader.champion(24)))   # consulta na thread principal

    def test_created_in_main_thread_and_queried_in_worker(self):
        self.ready()
        reader = self.open()
        box = {}

        def query():
            try:
                box['result'] = reader.champion(1)
            except Exception as error:   # noqa: BLE001 - registrado para a asserção
                box['error'] = error
        thread = threading.Thread(target=query)
        thread.start()
        thread.join()
        self.assertNotIn('error', box)
        self.assertEqual(SOURCES, set(box['result']))


class ReaderQueries(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.research_manifest, _ = self.ready()
        self.reader = self.open()
        self.src = sqlite3.connect(f'file:{self.research_db_path(self.research_manifest["run_id"])}?mode=ro', uri=True)
        self.addCleanup(self.src.close)

    def test_champion_entry_has_specified_fields(self):
        result = self.reader.champion(24)
        self.assertEqual(SOURCES, set(result))
        for source, metrics in result.items():
            self.assertTrue(metrics, source)
            for metric, entry in metrics.items():
                with self.subTest(source=source, metric=metric):
                    self.assertEqual({'value', 'unit', 'patch', 'scope', 'scope_details'}, set(entry))

    def test_each_source_keeps_its_own_patch(self):
        # Jax: OP.GG 16.23, Blitz 16.23 (por campeão), ArenaSweats 26.24 -> nunca unificados
        result = self.reader.champion(24)
        self.assertEqual({'16.23'}, {e['patch'] for e in result['opgg'].values()})
        self.assertEqual({'16.23'}, {e['patch'] for e in result['blitz'].values()})
        self.assertEqual({'26.24'}, {e['patch'] for e in result['arenasweats'].values()})
        annie = self.reader.champion(1)
        self.assertEqual({'16.24'}, {e['patch'] for e in annie['blitz'].values()})

    def test_sources_for_lists_covering_sources(self):
        self.assertEqual(SOURCES, set(self.reader.sources_for(24)))
        self.assertEqual(SOURCES, set(self.reader.sources_for(1)))

    def test_augments_only_known_cards_with_names_and_rarity(self):
        # 13 está no catálogo OP.GG mas sem dado de Arena -> não entra; 9999 não existe
        result = self.reader.augments(24, [11, 12, 13, 9999])
        self.assertEqual({11, 12}, set(result))
        self.assertEqual('Blade Waltz', result[11]['name_en'])
        self.assertEqual('Valsa das Lâminas sintética', result[11]['name_pt'])
        self.assertEqual('Typhoon', result[12]['name_en'])
        self.assertEqual('Tufão sintético', result[12]['name_pt'])
        self.assertEqual(1, result[11]['opgg_rarity'])
        self.assertEqual('gold', result[11]['arenasweats_kind'])

    def test_card_listed_by_all_sources_has_all_sources(self):
        result = self.reader.augments(24, [11])
        self.assertEqual(SOURCES, set(result[11]['sources']))

    def test_card_not_listed_by_a_source_has_no_entry_for_it(self):
        # Jax + carta 12: só a Blitz lista; OP.GG/ArenaSweats sem entrada (não zero, não veto)
        result = self.reader.augments(24, [12])
        self.assertEqual({'blitz'}, set(result[12]['sources']))

    def test_card_values_match_research(self):
        result = self.reader.augments(24, [12])
        expected = {metric: (value, type(value), unit) for metric, value, unit in self.src.execute(
            "SELECT metric, value, unit FROM augment_stats WHERE champion_id = 'champion:game:24' "
            "AND augment_id = 'arena-augment:game:12' AND source = 'blitz'")}
        self.assertTrue(expected)
        actual = {metric: (e['value'], type(e['value']), e['unit'])
                  for metric, e in result[12]['sources']['blitz'].items()}
        self.assertEqual(expected, actual)

    def test_text_value_keeps_type(self):
        # ArenaSweats publica um rótulo (unidade label) por carta: continua texto
        result = self.reader.augments(24, [11])
        labels = [e for e in result[11]['sources']['arenasweats'].values() if e['unit'] == 'label']
        self.assertTrue(labels)
        for entry in labels:
            self.assertIsInstance(entry['value'], str)

    def test_unknown_none_and_invalid_champion_give_empty(self):
        for champion in (9999, None, 'abc', '', 'champion:game:abc'):
            with self.subTest(champion=champion):
                self.assertEqual({}, self.reader.champion(champion))
                self.assertEqual(0, len(self.reader.sources_for(champion)))

    def test_unknown_champion_augments_have_no_source_evidence(self):
        result = self.reader.augments(9999, [11, 12])
        for entry in result.values():
            self.assertFalse(entry.get('sources'))

    def test_invalid_augment_ids_are_ignored(self):
        result = self.reader.augments(24, [None, 'abc', '', 11])
        self.assertEqual({11}, set(result))

    def test_augments_with_none_champion_does_not_raise(self):
        result = self.reader.augments(None, [11])
        for entry in result.values():
            self.assertFalse(entry.get('sources'))


# --- Isolamento ---------------------------------------------------------------------------

class WritesStayInsideGivenRoots(RuntimeCase):
    def test_build_verify_activate_open_touch_only_runtime_root(self):
        project = {name: tree_snapshot(ROOT / 'data' / name) for name in ('arena', 'runtime-arena', 'runtime')}
        research = self.research()
        research_before = tree_snapshot(self.pipeline_root)
        research_db = file_sha256(self.research_db_path(research['run_id']))
        generation = self.pack()['generation']
        runtime.verify(generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        runtime.activate(generation, runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        runtime.verify(runtime_root=self.runtime_root, pipeline_root=self.pipeline_root)
        self.assertEqual(research_before, tree_snapshot(self.pipeline_root), 'run de pesquisa precisa ficar intacta')
        self.assertEqual(research_db, file_sha256(self.research_db_path(research['run_id'])))
        self.assertEqual({'intake', 'pipeline', 'runtime'}, {p.name for p in self.tmp.iterdir()})
        self.assertEqual({'runs', 'current.json'}, {p.name for p in self.runtime_root.iterdir()})
        self.assertEqual([generation], self.runtime_entries())
        for name, snap in project.items():
            self.assertEqual(snap, tree_snapshot(ROOT / 'data' / name), f'data/{name} do projeto mudou')

    def test_reader_writes_nothing(self):
        self.ready()
        before = tree_snapshot(self.runtime_root)
        with ArenaRuntime.open(self.runtime_root) as reader:
            reader.champion(24)
            reader.sources_for(1)
            reader.augments(24, [11, 12])
        self.assertEqual(before, tree_snapshot(self.runtime_root))


if __name__ == '__main__':
    unittest.main()
