"""Testes de especificação da fase 3 de "Builds de Arena": pacote de runtime com itens (esquema 2),
leitor do app, canal (app), publicador e job diário com os dois esquemas.

Fonte das expectativas: docs/arena/design.md, "Builds de Arena" -> "Pipeline e pacote" (itens
"Runtime (fase 3)", "Leitor do app", "Apps já instalados", "Canal e publicação", "Job diário"),
mais "Runtime (fase 3)" e "Canal de dados (fase 5)"; CLAUDE.md (nada promediado, indefinido fica
indefinido); pedido do coordenador (10/12/2026).

Tudo sintético: três pesquisas de esquema 3 com itens (rodada sintética de
tests/test_spec_arena_pipeline.py + itens de tests/test_spec_arena_items.py), datas
P = 01/12, M = 03/12, Q = 05/12, cada uma empacotada nos esquemas 1 e 2; uma pesquisa sem
catálogo de itens (esquema 2 sem itens). Pastas temporárias, fetcher e GitHub falsos, sem rede.
"""
import copy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from tools.arena import channel, daily, pipeline, publish, runtime
from tools.arena import runtime_reader
from tools.arena.runtime_reader import ArenaRuntime
from tests.test_spec_arena_pipeline import SyntheticRound
from tests.test_spec_arena_items import SWEATS_ITEM_LABELS, add_items, logical_cards, walk
from tests.test_spec_arena_channel import (NOW, FakeFetcher, FakeGitHub, Pack, index_bytes, index_of, make_zip,
                                           sha)

DATABASE = 'arena-runtime.sqlite'
SOURCES = ('opgg', 'blitz', 'arenasweats')

BASE = None            # pasta temporária do módulo
PIPELINE_ROOT = None
RUNTIME_ROOT = None
RESEARCH = {}          # nome -> manifesto da pesquisa
PACKS = {}             # 'P1', 'P2', 'M1', 'M2', 'Q1', 'Q2', 'E1', 'E2' -> Pack
_HOLDER = None


def _research(name, built_at, games, items=True):
    synthetic = SyntheticRound()
    add_items(synthetic, catalog=items)
    synthetic.files['blitz/champion-1.json']['data'][0]['data']['num_games'] = games   # cartas diferentes
    synthetic.write(BASE / 'intake', name)
    with mock.patch('tools.arena.pipeline.now', return_value=built_at):
        manifest = pipeline.build(name, intake_root=BASE / 'intake', pipeline_root=PIPELINE_ROOT,
                                  aliases_path=BASE / 'synthetic-no-aliases.json')
    if not manifest['ok'] or manifest['schema_version'] != 3:
        raise AssertionError(f'pesquisa sintética deveria ser limpa e de esquema 3: {manifest["checks"]}')
    return manifest


def _pack(run_id, schema):
    manifest = runtime.build(run_id, pipeline_root=PIPELINE_ROOT, runtime_root=RUNTIME_ROOT, schema=schema)
    return Pack(RUNTIME_ROOT / 'runs' / manifest['generation'], manifest)


def setUpModule():
    global BASE, PIPELINE_ROOT, RUNTIME_ROOT, _HOLDER
    _HOLDER = tempfile.TemporaryDirectory(prefix='synthetic-arena-items-pack-', ignore_cleanup_errors=True)
    BASE = Path(_HOLDER.name)
    PIPELINE_ROOT, RUNTIME_ROOT = BASE / 'pipeline', BASE / 'runtime'
    for key, name, built_at, games, items in (
            ('P', 'synthetic-items-p', '2026-12-01T10:00:00+00:00', 901, True),
            ('M', 'synthetic-items-m', '2026-12-03T10:00:00+00:00', 903, True),
            ('Q', 'synthetic-items-q', '2026-12-05T10:00:00+00:00', 905, True),
            ('E', 'synthetic-items-empty', '2026-12-03T10:00:00+00:00', 907, False)):
        RESEARCH[key] = _research(name, built_at, games, items)
        for schema in (1, 2):
            PACKS[f'{key}{schema}'] = _pack(RESEARCH[key]['run_id'], schema)


def tearDownModule():
    if _HOLDER is not None:
        _HOLDER.cleanup()


class Case(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='synthetic-arena-items-pack-', ignore_cleanup_errors=True)
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)

    def connect(self, path, readonly=True):
        uri = f'{Path(path).as_uri()}?mode=ro' if readonly else Path(path).as_uri()
        connection = sqlite3.connect(uri, uri=True)
        self.addCleanup(connection.close)
        return connection

    def research_db(self, key):
        return self.connect(PIPELINE_ROOT / 'runs' / RESEARCH[key]['run_id'] / 'arena.sqlite')

    def pack_db(self, pack):
        return self.connect(pack.folder / DATABASE)

    def install(self, root, pack):
        root = Path(root)
        target = root / 'runs' / pack.generation
        target.mkdir(parents=True, exist_ok=True)
        (target / 'manifest.json').write_bytes(pack.manifest_bytes)
        (target / DATABASE).write_bytes(pack.db_bytes)
        (root / 'current.json').write_text(json.dumps({'generation': pack.generation,
                                                       'manifest_sha256': pack.manifest_sha256}), encoding='utf-8')
        return root

    def open_reader(self, pack):
        reader = ArenaRuntime.open(self.install(self.tmp / f'reader-{pack.generation}', pack))
        self.assertIsNotNone(reader, 'pré-condição: o pacote abre')
        self.addCleanup(reader.close)
        return reader


def typed(value):
    return (type(value).__name__, value)


# --- conteúdo lógico dos itens: pesquisa x pacote ---------------------------------------------

def research_item_entries(connection):
    out = []
    for entry_id, source, champion, list_name, position, scope in connection.execute(
            'SELECT entry_id, source, champion_id, list, position, scope_key FROM item_entries'):
        items = tuple(i for (i,) in connection.execute(
            'SELECT item_id FROM item_entry_items WHERE entry_id = ? ORDER BY slot', (entry_id,)))
        metrics = tuple(sorted((m, u, typed(v)) for m, u, v in connection.execute(
            'SELECT metric, unit, value FROM item_stats WHERE entry_id = ?', (entry_id,))))
        out.append((source, champion, list_name, position, scope, items, metrics))
    return sorted(out, key=repr)


def pack_item_entries(connection):
    out = []
    for entry_key, source, champion, list_name, position, scope in connection.execute(
            'SELECT e.entry_key, s.source, c.champion_id, e.list, e.position, k.scope_id FROM item_entries e '
            'JOIN sources s ON s.source_key = e.source_key JOIN champions c ON c.champion_key = e.champion_key '
            'JOIN scopes k ON k.scope_key = e.scope_key'):
        items = tuple(i for (i,) in connection.execute(
            'SELECT i.item_id FROM item_entry_items x JOIN items i ON i.item_key = x.item_key '
            'WHERE x.entry_key = ? ORDER BY x.slot', (entry_key,)))
        metrics = tuple(sorted((m, u, typed(v)) for m, u, v in connection.execute(
            'SELECT m.metric, m.unit, v.value FROM item_values v JOIN metrics m USING (metric_key) '
            'WHERE v.entry_key = ?', (entry_key,))))
        out.append((source, champion, list_name, position, scope, items, metrics))
    return sorted(out, key=repr)


ITEM_CATALOG_SQL = ('SELECT item_id, game_id, name_en, name_pt, opgg_group, arenasweats_group, item_group, sources '
                    'FROM items ORDER BY item_id')


def research_item_scopes(connection):
    return sorted(connection.execute('SELECT scope_key, details FROM item_scopes'))


def pack_item_scopes(connection):
    return sorted(connection.execute('SELECT k.scope_id, i.details FROM item_scopes i JOIN scopes k USING (scope_key)'))


# =========================================================================================
# Runtime: esquemas 1 e 2
# =========================================================================================

class RuntimeDefaultSchemaIsTwo(Case):
    def test_build_without_schema_gives_schema_2(self):
        manifest = runtime.build(RESEARCH['P']['run_id'], pipeline_root=PIPELINE_ROOT, runtime_root=self.tmp / 'rt')
        self.assertEqual(2, manifest['schema_version'])

    def test_default_build_is_the_same_generation_as_explicit_schema_2(self):
        # id = run de pesquisa + hash do banco + código + esquema -> mesmo id do esquema 2 explícito
        manifest = runtime.build(RESEARCH['P']['run_id'], pipeline_root=PIPELINE_ROOT, runtime_root=self.tmp / 'rt')
        self.assertEqual(PACKS['P2'].generation, manifest['generation'])


class SameResearchGivesTwoGenerations(Case):
    def test_one_generation_per_schema(self):
        self.assertNotEqual(PACKS['P1'].generation, PACKS['P2'].generation)
        self.assertEqual(PACKS['P1'].manifest()['research_run'], PACKS['P2'].manifest()['research_run'])
        self.assertEqual((1, 2), (PACKS['P1'].manifest()['schema_version'], PACKS['P2'].manifest()['schema_version']))

    def test_card_digests_are_equal_between_schemas(self):
        # todo digest do esquema 1 é de cartas; o esquema 2 tem os mesmos, com o mesmo valor
        one, two = PACKS['P1'].manifest()['content_sha256'], PACKS['P2'].manifest()['content_sha256']
        self.assertTrue(one)
        self.assertEqual(one, {k: two.get(k) for k in one})

    def test_schema_2_has_more_digests_than_cards(self):
        # os digests do esquema 2 também cobrem os itens
        one, two = PACKS['P1'].manifest()['content_sha256'], PACKS['P2'].manifest()['content_sha256']
        self.assertGreater(set(two), set(one))

    def test_card_logical_content_is_equal_between_schemas(self):
        self.assertEqual(logical_cards(self.pack_db(PACKS['P1'])), logical_cards(self.pack_db(PACKS['P2'])))

    def test_cards_match_the_research_in_both_schemas(self):
        research = self.research_db('P')
        expected = {
            'champion_values': sorted(((c, s, m, u, k, v) for s, c, m, v, u, k in research.execute(
                'SELECT source, champion_id, metric, value, unit, scope_key FROM champion_stats')), key=repr),
            'augment_values': sorted(((c, a, s, m, u, k, v) for s, c, a, m, v, u, k in research.execute(
                'SELECT source, champion_id, augment_id, metric, value, unit, scope_key FROM augment_stats')), key=repr)}
        for key in ('P1', 'P2'):
            with self.subTest(pack=key):
                found = logical_cards(self.pack_db(PACKS[key]))
                for table, rows in expected.items():
                    self.assertEqual(rows, sorted(found[table], key=repr), table)


class SchemaTwoNeedsResearchSchemaThree(Case):
    def setUp(self):
        super().setUp()
        synthetic = SyntheticRound()
        add_items(synthetic)
        synthetic.write(self.tmp / 'intake', 'synthetic-items-r2')
        self.pipeline_root = self.tmp / 'pipeline'
        with mock.patch.object(pipeline, 'SCHEMA_VERSION', 2):
            self.research = pipeline.build('synthetic-items-r2', intake_root=self.tmp / 'intake',
                                           pipeline_root=self.pipeline_root,
                                           aliases_path=self.tmp / 'synthetic-no-aliases.json')
        self.assertEqual(2, self.research['schema_version'])

    def test_schema_2_pack_from_research_schema_2_is_refused_and_leaves_nothing(self):
        out = self.tmp / 'runtime'
        with self.assertRaises(Exception):
            runtime.build(self.research['run_id'], pipeline_root=self.pipeline_root, runtime_root=out, schema=2)
        runs = out / 'runs'
        self.assertEqual([], sorted(p.name for p in runs.iterdir()) if runs.exists() else [])

    def test_schema_1_pack_from_research_schema_2_is_built(self):
        manifest = runtime.build(self.research['run_id'], pipeline_root=self.pipeline_root,
                                 runtime_root=self.tmp / 'runtime', schema=1)
        self.assertEqual(1, manifest['schema_version'])


class UnknownPackSchemaIsRefused(Case):
    def test_schema_other_than_1_or_2(self):
        for schema in (0, 3, 99):
            with self.subTest(schema=schema):
                out = self.tmp / f'runtime-{schema}'
                with self.assertRaises(Exception):
                    runtime.build(RESEARCH['P']['run_id'], pipeline_root=PIPELINE_ROOT, runtime_root=out,
                                  schema=schema)
                runs = out / 'runs'
                self.assertEqual([], sorted(p.name for p in runs.iterdir()) if runs.exists() else [])


class SchemaTwoItemsMatchResearch(Case):
    def test_entries_with_their_items_in_order_and_values(self):
        self.assertEqual(research_item_entries(self.research_db('P')), pack_item_entries(self.pack_db(PACKS['P2'])))

    def test_item_catalog(self):
        self.assertEqual(list(self.research_db('P').execute(ITEM_CATALOG_SQL)),
                         list(self.pack_db(PACKS['P2']).execute(ITEM_CATALOG_SQL)))

    def test_item_scopes(self):
        self.assertEqual(research_item_scopes(self.research_db('P')), pack_item_scopes(self.pack_db(PACKS['P2'])))

    def test_opgg_core_combinations_by_hand(self):
        # OPGG_ITEMS[1]['core_items']: 2 combinações de 3 itens, na ordem publicada
        rows = [r for r in pack_item_entries(self.pack_db(PACKS['P2']))
                if r[:3] == ('opgg', 'champion:game:1', 'core_items')]
        got = sorted((r[3], r[5], {m: v[1] for m, _, v in r[6]}) for r in rows)
        self.assertEqual([
            (1, ('item:game:223153', 'item:game:223078', 'item:game:223089'),
             {'win': 7, 'play': 12, 'total_place': 39, 'first_place': 2, 'pick_rate': 0.0337}),
            (2, ('item:game:223078', 'item:game:223153', 'item:game:220007'),
             {'win': 3, 'play': 8, 'total_place': 27, 'first_place': 2, 'pick_rate': 0.0225})], got)

    def test_blitz_empty_item_zero_is_not_packed(self):
        ids = {i for (i,) in self.pack_db(PACKS['P2']).execute('SELECT item_id FROM items')}
        self.assertFalse({i for i in ids if i.endswith(':0')}, ids)

    def test_empty_research_items_give_empty_item_tables(self):
        # pesquisa sem catálogo -> sem itens; o pacote 2 abre, mas sem nenhuma entrada
        connection = self.pack_db(PACKS['E2'])
        self.assertEqual(0, connection.execute('SELECT count(*) FROM item_entries').fetchone()[0])


# =========================================================================================
# verify detecta adulteração das cartas e dos itens no esquema 2
# =========================================================================================

class VerifyDetectsTamperingInSchema2(Case):
    def copy_pack(self, pack):
        root = self.tmp / 'runtime'
        shutil.copytree(pack.folder, root / 'runs' / pack.generation)
        return root, root / 'runs' / pack.generation

    def verify(self, root, pack):
        return runtime.verify(pack.generation, runtime_root=root, pipeline_root=PIPELINE_ROOT)

    def test_untouched_pack_verifies_against_research(self):
        root, _ = self.copy_pack(PACKS['P2'])
        result = self.verify(root, PACKS['P2'])
        self.assertTrue(result['ok'], result)
        self.assertTrue(result.get('compared_with_research'), result)

    def tamper(self, sql, adversary):
        """adversary: 'plain' (só o banco), 'rehash' (atualiza o hash do banco no manifesto),
        'digests' (também recalcula os digests de conteúdo: só a comparação com a pesquisa pega)."""
        root, folder = self.copy_pack(PACKS['P2'])
        connection = sqlite3.connect(folder / DATABASE)
        try:
            connection.executescript(sql)
            connection.commit()
        finally:
            connection.close()
        if adversary != 'plain':
            path = folder / 'manifest.json'
            manifest = json.loads(path.read_text('utf-8'))
            manifest['database_sha256'] = runtime_reader.file_digest(folder / DATABASE)
            if adversary == 'digests':
                connection = sqlite3.connect(folder / DATABASE)
                try:
                    manifest['content_sha256'] = runtime.content_digests(runtime.runtime_content(connection, 2))
                finally:
                    connection.close()
            path.write_text(json.dumps(manifest), encoding='utf-8')
        return self.verify(root, PACKS['P2'])

    def assert_detected(self, sql):
        for adversary in ('plain', 'rehash', 'digests'):
            with self.subTest(adversary=adversary):
                self.setUp_tmp_reset()
                result = self.tamper(sql, adversary)
                self.assertFalse(result['ok'], result)

    def setUp_tmp_reset(self):
        shutil.rmtree(self.tmp / 'runtime', ignore_errors=True)

    def test_item_value_changed(self):
        self.assert_detected('UPDATE item_values SET value = 12345 WHERE rowid = (SELECT min(rowid) FROM item_values);')

    def test_item_order_inside_an_entry_swapped(self):
        # núcleo da OP.GG: troca os itens dos slots de uma entrada com 3 itens
        self.assert_detected(
            'CREATE TEMP TABLE e AS SELECT entry_key FROM item_entry_items GROUP BY entry_key HAVING count(*) = 3 '
            'ORDER BY entry_key LIMIT 1;'
            'CREATE TEMP TABLE s AS SELECT min(slot) AS a, max(slot) AS b FROM item_entry_items '
            'WHERE entry_key = (SELECT entry_key FROM e);'
            'UPDATE item_entry_items SET slot = -1 WHERE entry_key = (SELECT entry_key FROM e) '
            'AND slot = (SELECT a FROM s);'
            'UPDATE item_entry_items SET slot = (SELECT a FROM s) WHERE entry_key = (SELECT entry_key FROM e) '
            'AND slot = (SELECT b FROM s);'
            'UPDATE item_entry_items SET slot = (SELECT b FROM s) WHERE entry_key = (SELECT entry_key FROM e) '
            'AND slot = -1;')

    def test_item_of_an_entry_replaced(self):
        self.assert_detected(
            'UPDATE item_entry_items SET item_key = (SELECT max(item_key) FROM items) '
            'WHERE rowid = (SELECT min(rowid) FROM item_entry_items WHERE item_key <> (SELECT max(item_key) FROM items));')

    def test_entry_values_deleted_but_entry_kept(self):
        # a entrada continua com seus itens, sem métrica
        self.assert_detected('DELETE FROM item_values WHERE entry_key = (SELECT min(entry_key) FROM item_entries);')

    def test_catalog_name_changed(self):
        self.assert_detected("UPDATE items SET name_pt = 'Synthetic Tampered' WHERE rowid = (SELECT min(rowid) FROM items);")

    def test_item_scope_details_changed(self):
        self.assert_detected("UPDATE item_scopes SET details = '{}' WHERE rowid = (SELECT min(rowid) FROM item_scopes);")

    def test_card_value_changed(self):
        self.assert_detected(
            'UPDATE augment_values SET value = 12345 WHERE rowid = (SELECT min(rowid) FROM augment_values);')


# =========================================================================================
# Leitor do app
# =========================================================================================

class ReaderOpensSchemas1And2(Case):
    def test_schema_2_has_items(self):
        self.assertTrue(self.open_reader(PACKS['P2']).has_items)

    def test_schema_1_has_no_items_and_no_error(self):
        reader = self.open_reader(PACKS['P1'])
        self.assertFalse(reader.has_items)
        for source in SOURCES:
            self.assertEqual([], reader.champion_items(1, source))

    def test_schema_1_still_reads_cards(self):
        self.assertTrue(self.open_reader(PACKS['P1']).champion(1))

    def forged(self, schema_version):
        """Cópia de P2 com o esquema trocado no manifesto e identidade/geração/ponteiro coerentes."""
        manifest = PACKS['P2'].manifest()
        manifest['schema_version'] = schema_version
        identity = {k: manifest[k] for k in runtime_reader.IDENTITY_FIELDS}
        manifest['generation'] = runtime_reader.generation_id(identity)
        root = self.tmp / f'forged-{schema_version}'
        folder = root / 'runs' / manifest['generation']
        folder.mkdir(parents=True)
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        (folder / DATABASE).write_bytes(PACKS['P2'].db_bytes)
        (root / 'current.json').write_text(json.dumps({
            'generation': manifest['generation'],
            'manifest_sha256': runtime_reader.file_digest(folder / 'manifest.json')}), encoding='utf-8')
        return root

    def test_forging_procedure_is_valid_for_schema_2(self):
        # controle: o mesmo procedimento com esquema 2 abre (senão o teste abaixo não prova nada)
        reader = ArenaRuntime.open(self.forged(2))
        self.assertIsNotNone(reader)
        reader.close()

    def test_other_schemas_are_refused(self):
        for schema in (0, 3, 99):
            with self.subTest(schema=schema):
                reader = ArenaRuntime.open(self.forged(schema))
                if reader is not None:
                    reader.close()
                self.assertIsNone(reader)


class ReaderChampionItems(Case):
    def setUp(self):
        super().setUp()
        self.reader = self.open_reader(PACKS['P2'])

    def entries(self, champion, source, list_name):
        return [e for e in self.reader.champion_items(champion, source) if e['list'] == list_name]

    @staticmethod
    def game_ids(entry):
        return [i['game_id'] for i in entry['items']]

    @staticmethod
    def values(entry):
        return {m: v['value'] for m, v in entry['metrics'].items()}

    def test_opgg_core_items_in_source_order_with_items_in_order(self):
        core = self.entries(1, 'opgg', 'core_items')
        self.assertEqual([[223153, 223078, 223089], [223078, 223153, 220007]], [self.game_ids(e) for e in core])

    def test_opgg_metrics_as_published(self):
        core = self.entries(1, 'opgg', 'core_items')
        self.assertEqual({'win': 7, 'play': 12, 'total_place': 39, 'first_place': 2, 'pick_rate': 0.0337},
                         self.values(core[0]))

    def test_positions_ascend_within_each_list(self):
        for champion in (1, 24):
            for source in SOURCES:
                by_list = {}
                for e in self.reader.champion_items(champion, source):
                    by_list.setdefault(e['list'], []).append(e['position'])
                for list_name, positions in by_list.items():
                    with self.subTest(champion=champion, source=source, list=list_name):
                        known = [p for p in positions if p is not None]
                        self.assertEqual(sorted(known), known)

    def test_blitz_items_and_metrics_as_published_without_item_zero(self):
        rows = self.reader.champion_items(1, 'blitz')
        by_item = {self.game_ids(e)[0]: self.values(e) for e in rows}
        self.assertEqual({223153, 447113, 447199, 3330}, set(by_item))
        self.assertEqual({'tier': 4, 'tier_filtered': 5, 'avg_placement': 3.4, 'top_1_percent': 0.09,
                          'top_2_percent': 0.34, 'top_4_percent': 0.71, 'pick_rate': 0.0037, 'num_games': 134,
                          'num_duos': 134}, by_item[447199])

    def test_arenasweats_prismatic_list_in_page_order(self):
        prism = self.entries(1, 'arenasweats', 'item-list:prismatic')
        self.assertEqual([447113, 443090], [i for e in prism for i in self.game_ids(e)])

    def test_arenasweats_values_as_published(self):
        prism = self.entries(1, 'arenasweats', 'item-list:prismatic')
        values = set(self.values(prism[1]).values())
        for v in (0.6851, 0.2948, 2.7426, 0.2051, 3182, 'S'):
            self.assertIn(v, values)

    def test_arenasweats_recommended_core_keeps_cell_order(self):
        core = self.entries(1, 'arenasweats', 'recommended:core')
        self.assertEqual([223153, 223078], [i for e in core for i in self.game_ids(e)])

    def test_item_names_from_catalog(self):
        core = self.entries(1, 'opgg', 'core_items')
        first = core[0]['items'][0]
        self.assertEqual(('item:game:223153', 'Synthetic Blade', 'Lâmina Sintética'),
                         (first['item_id'], first['name_en'], first['name_pt']))

    def test_opgg_lists_carry_list_sizes(self):
        # Annie: núcleo 2, botas 2, prismáticos 2, últimos 1, iniciais 0
        for entry in self.reader.champion_items(1, 'opgg'):
            found = [{k: d.get(k) for k in ('core_items', 'boots', 'prism_items', 'last_items', 'starter_items')}
                     for d in walk(entry['lists']) if 'core_items' in d]
            self.assertIn({'core_items': 2, 'boots': 2, 'prism_items': 2, 'last_items': 1, 'starter_items': 0},
                          found, entry['lists'])

    def test_arenasweats_lists_carry_original_labels(self):
        for entry in self.reader.champion_items(1, 'arenasweats'):
            text = json.dumps(entry['lists'], ensure_ascii=False)
            for label in SWEATS_ITEM_LABELS:
                self.assertIn(label, text)

    def test_reader_matches_research_for_every_champion_and_source(self):
        research = self.research_db('P')
        for champion in (1, 24):
            for source in SOURCES:
                with self.subTest(champion=champion, source=source):
                    expected = sorted(
                        (r[2], r[3], list(r[5]), {m: v[1] for m, _, v in r[6]})
                        for r in research_item_entries(research)
                        if r[0] == source and r[1] == f'champion:game:{champion}')
                    found = sorted((e['list'], e['position'], [i['item_id'] for i in e['items']], self.values(e))
                                   for e in self.reader.champion_items(champion, source))
                    self.assertTrue(expected)
                    self.assertEqual(expected, found)

    def test_unknown_champion_or_source_gives_empty(self):
        for champion, source in ((999, 'opgg'), ('abc', 'opgg'), (None, 'blitz'), (60001, 'opgg'),
                                 (1, 'metasrc')):
            with self.subTest(champion=champion, source=source):
                self.assertEqual([], self.reader.champion_items(champion, source))


# =========================================================================================
# Canal (app): rank, índice, stage, embutido x baixado
# =========================================================================================

class ChannelRank(unittest.TestCase):
    D1, D2 = '2026-12-01T10:00:00+00:00', '2026-12-03T10:00:00+00:00'

    def test_same_date_prefers_schema_2(self):
        self.assertGreater(channel.rank({'created_at': self.D1, 'runtime_schema': 2}),
                           channel.rank({'created_at': self.D1, 'runtime_schema': 1}))

    def test_date_comes_before_schema(self):
        self.assertGreater(channel.rank({'created_at': self.D2, 'runtime_schema': 1}),
                           channel.rank({'created_at': self.D1, 'runtime_schema': 2}))

    def test_manifests_rank_like_entries(self):
        self.assertGreater(channel.rank({'research_built_at': self.D1, 'schema_version': 2}),
                           channel.rank({'research_built_at': self.D1, 'schema_version': 1}))
        self.assertEqual(channel.rank(PACKS['P2'].manifest()), channel.rank(PACKS['P2'].entry()))

    def test_unknown_schema_counts_as_1(self):
        self.assertEqual(channel.rank({'created_at': self.D1, 'runtime_schema': 1}),
                         channel.rank({'created_at': self.D1}))


class IndexWithBothSchemas(unittest.TestCase):
    def test_without_active_schema_2_wins_same_research(self):
        chosen = channel.select_pack(index_of(PACKS['P1'].entry(), PACKS['P2'].entry()), None)
        self.assertEqual(PACKS['P2'].generation, chosen['generation'])

    def test_schema_1_entry_is_accepted(self):
        chosen = channel.select_pack(index_of(PACKS['P1'].entry()), None)
        self.assertEqual(PACKS['P1'].generation, chosen['generation'])

    def test_active_schema_1_upgrades_to_schema_2_of_same_research(self):
        chosen = channel.select_pack(index_of(PACKS['P1'].entry(), PACKS['P2'].entry()), PACKS['P1'].manifest())
        self.assertEqual(PACKS['P2'].generation, chosen['generation'])

    def test_active_schema_2_does_not_go_back_to_schema_1_of_same_research(self):
        self.assertIsNone(channel.select_pack(index_of(PACKS['P1'].entry(), PACKS['P2'].entry()),
                                              PACKS['P2'].manifest()))

    def test_newer_research_schema_2_wins_over_its_schema_1(self):
        chosen = channel.select_pack(index_of(PACKS['M1'].entry(), PACKS['M2'].entry(), PACKS['P2'].entry()),
                                     PACKS['P2'].manifest())
        self.assertEqual(PACKS['M2'].generation, chosen['generation'])

    # Decisão do usuário (design.md "manter os itens"): ativo de esquema 2 nunca troca para esquema 1,
    # nem de pesquisa mais nova (channel.replaces). Fora isso, segue o rank (data, depois esquema).
    def test_active_schema_2_ignores_newer_schema_1(self):
        self.assertIsNone(channel.select_pack(index_of(PACKS['M1'].entry()), PACKS['P2'].manifest()))

    def test_active_schema_2_ignores_several_newer_schema_1(self):
        self.assertIsNone(channel.select_pack(index_of(PACKS['M1'].entry(), PACKS['Q1'].entry()),
                                              PACKS['P2'].manifest()))

    def test_active_schema_2_takes_newer_schema_2_next_to_newer_schema_1(self):
        chosen = channel.select_pack(index_of(PACKS['Q1'].entry(), PACKS['M2'].entry()), PACKS['P2'].manifest())
        self.assertEqual(PACKS['M2'].generation, chosen['generation'])

    def test_active_schema_1_takes_newer_schema_1(self):
        chosen = channel.select_pack(index_of(PACKS['M1'].entry()), PACKS['P1'].manifest())
        self.assertEqual(PACKS['M1'].generation, chosen['generation'])

    def test_active_schema_1_takes_schema_2_of_same_research_alone(self):
        chosen = channel.select_pack(index_of(PACKS['P2'].entry()), PACKS['P1'].manifest())
        self.assertEqual(PACKS['P2'].generation, chosen['generation'])

    def test_active_schema_1_ignores_older_schema_2(self):
        # subir de 1 para 2 segue o rank: P2 (01/12) não é mais novo que M1 (03/12)
        self.assertIsNone(channel.select_pack(index_of(PACKS['P2'].entry()), PACKS['M1'].manifest()))

    def test_without_active_newest_by_rank_of_any_schema(self):
        chosen = channel.select_pack(index_of(PACKS['P2'].entry(), PACKS['M1'].entry()), None)
        self.assertEqual(PACKS['M1'].generation, chosen['generation'])

    def test_entry_without_date_is_refused(self):
        for missing in ('drop', '', None):
            with self.subTest(created_at=missing):
                entry = PACKS['P2'].entry()
                if missing == 'drop':
                    del entry['created_at']
                else:
                    entry['created_at'] = missing
                self.assertIsNone(channel.select_pack(index_of(entry), None))

    def test_schema_3_entry_is_ignored(self):
        entry = PACKS['M2'].entry(runtime_schema=3)
        chosen = channel.select_pack(index_of(PACKS['P2'].entry(), entry), None)
        self.assertEqual(PACKS['P2'].generation, chosen['generation'])


class StageRefusesSchemaMismatch(Case):
    def assert_refused(self, pack, announced):
        store = self.tmp / 'store'
        entry = pack.entry(runtime_schema=announced)
        with self.assertRaises(Exception):
            channel.stage(entry, store, FakeFetcher({entry['url']: pack.zip}))
        self.assertFalse((store / 'staged.json').exists())
        runs = store / 'runs'
        self.assertEqual([], sorted(p.name for p in runs.iterdir()) if runs.exists() else [])

    def test_schema_2_zip_announced_as_schema_1(self):
        self.assert_refused(PACKS['P2'], 1)

    def test_schema_1_zip_announced_as_schema_2(self):
        self.assert_refused(PACKS['P1'], 2)

    def test_schema_2_zip_announced_as_schema_2_stages(self):
        store = self.tmp / 'store'
        channel.stage(PACKS['P2'].entry(), store, FakeFetcher({PACKS['P2'].entry()['url']: PACKS['P2'].zip}))
        self.assertEqual(PACKS['P2'].generation, json.loads((store / 'staged.json').read_text('utf-8'))['generation'])


class ShippedVersusDownloaded(Case):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / 'user'
        self.user.mkdir()
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.user),
                                           'ARAM_CARTINHA_DATA_UPDATES': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.store = self.user / 'arena-data-packs'

    def chosen(self, shipped, downloaded):
        checkout = self.install(self.tmp / 'checkout', PACKS[shipped])
        self.install(self.store, PACKS[downloaded])
        return 'downloaded' if Path(channel.active_root(checkout)) == self.store else 'shipped'

    def test_downloaded_schema_2_of_same_research_wins(self):
        self.assertEqual('downloaded', self.chosen('P1', 'P2'))

    def test_shipped_schema_2_of_same_research_wins(self):
        self.assertEqual('shipped', self.chosen('P2', 'P1'))

    def test_tie_goes_to_shipped(self):
        self.assertEqual('shipped', self.chosen('P2', 'P2'))

    # Decisão do usuário: o de esquema 2 fica, mesmo com esquema 1 mais novo do outro lado.
    def test_shipped_schema_2_kept_over_newer_downloaded_schema_1(self):
        self.assertEqual('shipped', self.chosen('P2', 'M1'))

    def test_downloaded_schema_2_kept_over_newer_shipped_schema_1(self):
        # simétrico pela regra "se um tem esquema 2 e o outro esquema 1 mais novo, fica o de esquema 2"
        self.assertEqual('downloaded', self.chosen('M1', 'P2'))

    def test_newer_downloaded_schema_2_wins_over_shipped_schema_1(self):
        self.assertEqual('downloaded', self.chosen('P1', 'M2'))

    def test_same_schema_newer_wins(self):
        self.assertEqual('downloaded', self.chosen('P1', 'M1'))
        self.assertEqual('shipped', self.chosen('M2', 'P2'))


# =========================================================================================
# Publicador: portões de itens (publish.gates com resumos)
# =========================================================================================

class ItemGatesCase(Case):
    """Resumos reais de P2 e M2, com números sintéticos nas partes que os portões comparam."""

    def setUp(self):
        super().setUp()
        base = publish.summary(PACKS['P2'].folder, PACKS['P2'].manifest())
        self.sample = next(v for by_patch in base['patches'].values() for v in (by_patch or {}).values())
        base['rows'] = {s: 100 for s in SOURCES}
        base['augments'] = [f'arena-augment:game:{i}' for i in range(1, 21)]
        base['patches'] = {s: {'26.10': self.sample} for s in SOURCES}
        base['items'] = {'rows': {s: 100 for s in SOURCES},
                         'champions': {s: ['champion:game:1', 'champion:game:24'] for s in SOURCES},
                         'distinct': {s: 10 for s in SOURCES}, 'outside_catalog': {}}
        self.previous = base
        self.candidate = copy.deepcopy(base)
        self.candidate['created_at'] = '2026-12-05T10:00:00+00:00'
        self.candidate['content'] = {'synthetic': 'different'}

    def checks(self, first=False, previous='same'):
        return publish.gates(self.candidate, self.previous if previous == 'same' else previous, first)

    def ok(self, **kw):
        return all(c['ok'] for c in self.checks(**kw))

    def check_named(self, name, **kw):
        found = [c for c in self.checks(**kw) if c['check'] == name]
        self.assertEqual(1, len(found), [c['check'] for c in self.checks(**kw)])
        return found[0]

    def advance(self, source):
        self.candidate['patches'][source] = {'26.11': self.sample}


class ItemGatesBaseline(ItemGatesCase):
    def test_identical_newer_candidate_passes(self):
        self.assertTrue(self.ok(), self.checks())

    def test_cards_only_candidate_has_no_item_gates(self):
        self.candidate['items'] = None
        self.candidate['schema'] = 1
        names = [c['check'] for c in self.checks()]
        self.assertFalse([n for n in names if 'item' in n], names)


class ItemSourcesPresent(ItemGatesCase):
    def test_source_without_item_rows_fails(self):
        self.candidate['items']['rows']['blitz'] = 0
        self.assertFalse(self.check_named('item_sources_present')['ok'])

    def test_source_missing_from_items_fails(self):
        del self.candidate['items']['rows']['arenasweats']
        self.assertFalse(self.ok())

    def test_not_relaxed_by_patch_advance(self):
        self.advance('blitz')
        self.candidate['items']['rows']['blitz'] = 0
        self.assertFalse(self.ok())

    def test_missing_item_source_fails_even_on_first_publication(self):
        # como sources_present das cartas: não é portão de comparação
        self.candidate['items']['rows']['opgg'] = 0
        self.assertFalse(self.ok(first=True, previous=None))


class ItemsInCatalog(ItemGatesCase):
    def test_exactly_ten_percent_outside_passes(self):
        self.candidate['items']['outside_catalog'] = {'opgg': 1}   # 1/10 = 10%, não é "mais de 10%"
        self.assertTrue(self.check_named('items_in_catalog:opgg')['ok'])

    def test_more_than_ten_percent_outside_fails(self):
        self.candidate['items']['outside_catalog'] = {'opgg': 2}   # 2/10 = 20%
        self.assertFalse(self.check_named('items_in_catalog:opgg')['ok'])
        self.assertFalse(self.ok())

    def test_one_gate_per_source(self):
        names = {c['check'] for c in self.checks()}
        self.assertTrue({f'items_in_catalog:{s}' for s in SOURCES} <= names, names)

    def test_not_relaxed_by_patch_advance(self):
        self.advance('opgg')
        self.candidate['items']['outside_catalog'] = {'opgg': 2}
        self.assertFalse(self.ok())

    def test_outside_catalog_blocks_even_on_first_publication(self):
        self.candidate['items']['outside_catalog'] = {'blitz': 5}
        self.assertFalse(self.ok(first=True, previous=None))


class ItemRowsAndChampions(ItemGatesCase):
    def test_losing_exactly_ten_percent_rows_passes(self):
        self.candidate['items']['rows']['blitz'] = 90
        self.assertTrue(self.check_named('item_rows:blitz')['ok'])

    def test_losing_more_than_ten_percent_rows_fails(self):
        self.candidate['items']['rows']['blitz'] = 89
        self.assertFalse(self.check_named('item_rows:blitz')['ok'])

    def test_losing_a_champion_fails(self):
        self.candidate['items']['champions']['arenasweats'] = ['champion:game:1']
        self.assertFalse(self.check_named('no_champion_lost_items:arenasweats')['ok'])

    def test_patch_advance_relaxes_row_loss_and_records_it(self):
        self.advance('opgg')
        self.candidate['items']['rows']['opgg'] = 40
        check = self.check_named('item_rows:opgg')
        self.assertTrue(check['ok'])
        self.assertIn('relaxed', json.dumps(check))
        self.assertTrue(self.ok())

    def test_patch_advance_relaxes_champion_loss(self):
        self.advance('opgg')
        self.candidate['items']['champions']['opgg'] = []
        self.assertTrue(self.check_named('no_champion_lost_items:opgg')['ok'])

    def test_relaxation_is_per_source(self):
        self.advance('opgg')
        self.candidate['items']['rows']['blitz'] = 40
        self.assertFalse(self.ok())


class FirstItems(ItemGatesCase):
    def setUp(self):
        super().setUp()
        cards_only = publish.summary(PACKS['P1'].folder, PACKS['P1'].manifest())
        cards_only.update(rows=self.previous['rows'], augments=self.previous['augments'],
                          patches=self.previous['patches'])
        self.cards_only = cards_only

    def test_schema_1_predecessor_without_first_blocks(self):
        self.assertFalse(self.check_named('first_items', previous=self.cards_only)['ok'])
        self.assertFalse(self.ok(previous=self.cards_only))

    def test_schema_1_predecessor_with_first_passes(self):
        self.assertTrue(self.ok(previous=self.cards_only, first=True), self.checks(previous=self.cards_only, first=True))

    def test_schema_2_predecessor_needs_no_first(self):
        names = [c['check'] for c in self.checks()]
        self.assertNotIn('first_items', names)


# =========================================================================================
# Publicador: publish.run com os dois esquemas
# =========================================================================================

class PublishBothCase(Case):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        self.fetcher = FakeFetcher()

    def published(self, *keys_or_entries):
        entries = []
        for item in keys_or_entries:
            if isinstance(item, dict):
                entries.append(item)
            else:
                entries.append(PACKS[item].entry())
                self.fetcher.routes[channel.asset_url(PACKS[item].generation)] = PACKS[item].zip
        self.fetcher.routes[channel.index_url()] = index_bytes(*entries)

    def run_publish(self, keys, first=False, publish_flag=True):
        generations = [PACKS[k].generation for k in keys]
        return publish.run(generations, runtime_root=RUNTIME_ROOT, fetcher=self.fetcher, github=self.github,
                           now=NOW, work=self.tmp / 'work', publish=publish_flag, first=first)

    def uploads(self):
        return [c[1] for c in self.github.calls if c[0] == 'upload']

    def zip_name(self, key):
        return f'arena-data-{PACKS[key].generation}.zip'

    def index(self):
        return json.loads(self.github.uploads[channel.INDEX_NAME])

    def index_generations(self):
        return {p['generation'] for p in self.index()['packs']}

    def checks_of(self, report, key):
        return [c for c in report['checks'] if c.get('pack') == PACKS[key].generation]


class PublishBothWithFirst(PublishBothCase):
    def setUp(self):
        super().setUp()
        self.published('P1')
        self.report = self.run_publish(['M1', 'M2'], first=True)

    def test_report_ok_and_published(self):
        self.assertTrue(self.report['ok'], self.report['checks'])
        self.assertTrue(self.report['published'])

    def test_both_zips_then_one_index_then_prune(self):
        sequence = [c[1] if c[0] == 'upload' else c[0] for c in self.github.calls if c[0] != 'release']
        self.assertEqual({self.zip_name('M1'), self.zip_name('M2')}, set(sequence[:2]))
        self.assertEqual([channel.INDEX_NAME, 'prune'], sequence[2:])

    def test_index_names_both_packs_and_keeps_the_older(self):
        self.assertEqual({PACKS[k].generation for k in ('P1', 'M1', 'M2')}, self.index_generations())

    def test_index_entries_carry_their_schema(self):
        schemas = {p['generation']: p['runtime_schema'] for p in self.index()['packs']}
        self.assertEqual((1, 2), (schemas[PACKS['M1'].generation], schemas[PACKS['M2'].generation]))

    def test_old_app_still_finds_schema_1_of_newest_research(self):
        # app antigo: só runtime_schema 1; o mais novo dele é M1
        old_app = [p for p in self.index()['packs'] if p['runtime_schema'] == 1]
        newest = max(old_app, key=lambda p: channel.moment(p['created_at']))
        self.assertEqual(PACKS['M1'].generation, newest['generation'])
        self.assertEqual(sha(self.github.uploads[self.zip_name('M1')]), newest['sha256'])

    def test_new_app_picks_schema_2(self):
        chosen = channel.select_pack(self.index(), PACKS['P1'].manifest())
        self.assertEqual(PACKS['M2'].generation, chosen['generation'])

    def test_published_schema_2_zip_stages_and_opens_with_items(self):
        entry = next(p for p in self.index()['packs'] if p['generation'] == PACKS['M2'].generation)
        store = self.tmp / 'app-store'
        channel.stage(entry, store, FakeFetcher({entry['url']: self.github.uploads[self.zip_name('M2')]}))
        channel.activate(store)
        reader = ArenaRuntime.open(store)
        self.assertIsNotNone(reader)
        self.addCleanup(reader.close)
        self.assertTrue(reader.has_items)


class PublishSchema2WithoutPredecessorWithoutFirst(PublishBothCase):
    def setUp(self):
        super().setUp()
        self.published('P1')
        self.report = self.run_publish(['M1', 'M2'], first=False)

    def test_report_is_not_ok(self):
        self.assertFalse(self.report['ok'])

    def test_first_items_blocks_schema_2(self):
        first_items = [c for c in self.checks_of(self.report, 'M2') if c['check'] == 'first_items']
        self.assertEqual([False], [c['ok'] for c in first_items])

    def test_schema_1_still_published_alone(self):
        self.assertIn(self.zip_name('M1'), self.uploads())
        self.assertNotIn(self.zip_name('M2'), self.uploads())
        self.assertEqual(1, self.uploads().count(channel.INDEX_NAME))
        self.assertEqual({PACKS['P1'].generation, PACKS['M1'].generation}, self.index_generations())


class PublishSchema2ComparedWithSchema1OnCards(PublishBothCase):
    def test_same_research_in_richer_schema_counts_as_newer(self):
        self.published('P1')
        report = self.run_publish(['P2'], first=True)
        newer = [c for c in report['checks'] if c['check'] == 'newer_than_published']
        self.assertEqual([True], [c['ok'] for c in newer], report['checks'])
        self.assertTrue(report['published'], report['checks'])

    def test_card_gates_run_against_schema_1(self):
        self.published('P1')
        report = self.run_publish(['M2'], first=True)
        names = {c['check'] for c in report['checks']}
        self.assertTrue({f'source_rows:{s}' for s in SOURCES} <= names, names)

    def test_same_research_same_schema_is_not_published_again(self):
        self.published('P1', 'P2')
        report = self.run_publish(['P1', 'P2'])
        self.assertFalse(report['published'])
        self.assertEqual([], self.github.calls)


class PublishEachSchemaAgainstItsOwn(PublishBothCase):
    def setUp(self):
        super().setUp()
        self.published('P1', 'P2')
        self.report = self.run_publish(['M1', 'M2'], first=False)

    def test_both_pass_without_first(self):
        self.assertTrue(self.report['ok'], self.report['checks'])
        self.assertTrue(self.report['published'])

    def test_schema_2_compared_with_published_schema_2(self):
        newer = [c for c in self.checks_of(self.report, 'M2') if c['check'] == 'newer_than_published']
        self.assertEqual(1, len(newer))
        self.assertEqual(2, newer[0]['detail'].get('published_schema'), newer[0])

    def test_item_comparison_gates_run(self):
        names = {c['check'] for c in self.checks_of(self.report, 'M2')}
        for source in SOURCES:
            self.assertIn(f'item_rows:{source}', names)
            self.assertIn(f'no_champion_lost_items:{source}', names)
        self.assertNotIn('first_items', names)


class PublishAfterSchema2LeftTheIndex(PublishBothCase):
    def test_first_items_is_required_again(self):
        # o último esquema 2 saiu pela retenção: o índice só tem esquema 1
        self.published('P1', 'M1')
        report = self.run_publish(['Q1', 'Q2'], first=False)
        first_items = [c for c in self.checks_of(report, 'Q2') if c['check'] == 'first_items']
        self.assertEqual([False], [c['ok'] for c in first_items])
        self.assertNotIn(self.zip_name('Q2'), self.uploads())
        self.assertIn(self.zip_name('Q1'), self.uploads())


class PublishPassingPackEvenIfSchema1Fails(PublishBothCase):
    def setUp(self):
        super().setUp()
        # esquema 1 publicado é mais novo (Q1) -> M1 reprova; esquema 2 publicado é P2 -> M2 passa
        self.published('Q1', 'P2')
        self.report = self.run_publish(['M1', 'M2'], first=False)

    def test_report_not_ok(self):
        self.assertFalse(self.report['ok'])

    def test_only_schema_2_goes_up(self):
        self.assertIn(self.zip_name('M2'), self.uploads())
        self.assertNotIn(self.zip_name('M1'), self.uploads())

    def test_index_keeps_previous_and_adds_m2(self):
        self.assertEqual({PACKS[k].generation for k in ('Q1', 'P2', 'M2')}, self.index_generations())


class PublishItemlessSchema2IsBlocked(PublishBothCase):
    def test_with_schema_1_predecessor_and_first(self):
        self.published('P1')
        report = self.run_publish(['E2'], first=True)
        self.assertFalse(report['ok'])
        self.assertNotIn(self.zip_name('E2'), self.uploads())

    def test_on_the_very_first_publication(self):
        # sem índice nenhum: --first libera a comparação, não a falta de itens
        report = self.run_publish(['E1', 'E2'], first=True)
        self.assertFalse(report['ok'], report['checks'])
        self.assertNotIn(self.zip_name('E2'), self.uploads())


class PublishDryRunUploadsNothing(PublishBothCase):
    def test_without_publish_flag(self):
        self.published('P1', 'P2')
        report = self.run_publish(['M1', 'M2'], publish_flag=False)
        self.assertTrue(report['ok'], report['checks'])
        self.assertFalse(report['published'])
        self.assertEqual([], self.github.calls)


# =========================================================================================
# Job diário
# =========================================================================================

class FakeSteps:
    def __init__(self, research_schema):
        self.research_schema = research_schema
        self.called, self.runtime_schemas, self.publish_args = [], [], []

    def acquire(self, round_name):
        self.called.append('acquire')
        return {s: {'status': 'complete', 'ok': True} for s in SOURCES}

    def research(self, round_name):
        self.called.append('research')
        return {'run_id': 'synthetic-run', 'ok': True, 'checks': [], 'schema_version': self.research_schema}

    def runtime(self, run_id, schema):
        self.called.append('runtime')
        self.runtime_schemas.append(schema)
        return {'generation': f'{70 + schema:024x}'}

    def publish(self, generation, publish=False, first=False):
        self.called.append('publish')
        self.publish_args.append(list(generation) if isinstance(generation, (list, tuple)) else [generation])
        return {'checks': [], 'published': publish, 'ok': True}

    def as_dict(self):
        return {'acquire': self.acquire, 'research': self.research, 'runtime': self.runtime, 'publish': self.publish}


GEN1, GEN2 = f'{71:024x}', f'{72:024x}'


class DailyBuildsBothSchemas(Case):
    def run_daily(self, steps, **kw):
        return daily.run('synthetic-daily-items', steps=steps.as_dict(), record_folder=self.tmp / 'record', **kw)

    def test_research_schema_3_builds_schemas_1_and_2(self):
        steps = FakeSteps(3)
        self.run_daily(steps, publish_pack=True)
        self.assertEqual([1, 2], sorted(steps.runtime_schemas))

    def test_both_published_in_one_call(self):
        steps = FakeSteps(3)
        record = self.run_daily(steps, publish_pack=True)
        self.assertEqual(1, steps.called.count('publish'))
        self.assertEqual({GEN1, GEN2}, set(steps.publish_args[0]))
        self.assertTrue(record['published'])

    def test_record_has_generations(self):
        record = self.run_daily(FakeSteps(3), publish_pack=True)
        self.assertEqual({GEN1, GEN2}, set(record['generations']))

    def test_research_without_items_builds_only_schema_1(self):
        steps = FakeSteps(2)
        record = self.run_daily(steps, publish_pack=True)
        self.assertEqual([1], steps.runtime_schemas)
        self.assertEqual([GEN1], list(record['generations']))

    def test_resume_publishes_both(self):
        self.run_daily(FakeSteps(3), build_only=True)
        steps = FakeSteps(3)
        record = daily.resume(publish_pack=True, publish_step=steps.publish, record_folder=self.tmp / 'record')
        self.assertEqual({GEN1, GEN2}, set(steps.publish_args[0]))
        self.assertTrue(record['published'])


class DailyWithRealResearchAndRuntime(Case):
    def test_builds_two_generations_of_the_same_research(self):
        synthetic = SyntheticRound()
        add_items(synthetic)
        synthetic.write(self.tmp / 'intake', 'synthetic-daily-items-real')
        pipeline_root, runtime_root = self.tmp / 'pipeline', self.tmp / 'runtime'
        fake = FakeSteps(3)
        steps = {'acquire': fake.acquire,
                 'research': lambda name: pipeline.build(name, intake_root=self.tmp / 'intake',
                                                         pipeline_root=pipeline_root,
                                                         aliases_path=self.tmp / 'synthetic-no-aliases.json'),
                 'runtime': lambda run_id, schema: runtime.build(run_id, pipeline_root=pipeline_root,
                                                                 runtime_root=runtime_root, schema=schema),
                 'publish': fake.publish}
        record = daily.run('synthetic-daily-items-real', publish_pack=False, steps=steps,
                           record_folder=self.tmp / 'record')
        self.assertTrue(record['ok'], record)
        manifests = [json.loads((runtime_root / 'runs' / g / 'manifest.json').read_text('utf-8'))
                     for g in record['generations']]
        self.assertEqual([1, 2], sorted(m['schema_version'] for m in manifests))
        self.assertEqual(1, len({m['research_run'] for m in manifests}))
        self.assertEqual(set(record['generations']), set(fake.publish_args[0]))


if __name__ == '__main__':
    unittest.main()
