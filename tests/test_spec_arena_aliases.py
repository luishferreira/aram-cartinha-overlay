"""Testes de especificação: aliases explícitos de identidade no pipeline de Arena.

Fonte das expectativas: pedido do coordenador (aliases de identidade), docs/arena/design.md
("Decisões pendentes", item 2: só um alias explícito em configuração juntaria a carta 393) e
CLAUDE.md (IDs namespaced, sem correspondência aproximada, nada combinado entre fontes).

Tudo sintético: rodada e arquivo de aliases em pasta temporária. O arquivo real
data/config/arena/identity-aliases.json nunca é usado.
"""
import json
from pathlib import Path
import unittest

from tools.arena import pipeline
from tests.test_spec_arena_pipeline import (ROUND, ArenaCase, blitz_champion, opgg_champion,
                                            sweats_page, sweats_row)

# Carta sintética 14: catálogo OP.GG publica "Synthetic Fall"; ArenaSweats publica
# "Quest: Synthetic Fall" (mesmo caso da carta 393 real, com nomes sintéticos).
FALL_ID = 14
FALL_CATALOG = 'Synthetic Fall'
FALL_SWEATS = 'Quest: Synthetic Fall'
RISE_ID = 15
RISE_CATALOG = 'Synthetic Rise'
RISE_SWEATS = 'Quest: Synthetic Rise'


def alias_entry(**overrides):
    entry = {'source': 'arenasweats', 'external_id': str(FALL_ID), 'external_name': FALL_SWEATS,
             'canonical_id': f'arena-augment:game:{FALL_ID}', 'catalog_name': FALL_CATALOG,
             'evidence': 'synthetic: same id, rarity and icon', 'decided_by': 'user',
             'decided_at': '2026-12-09'}
    entry.update(overrides)
    return entry


class AliasCase(ArenaCase):
    def setUp(self):
        super().setUp()
        self.aliases_path = self.tmp / 'synthetic-identity-aliases.json'
        self.add_catalog(FALL_ID, FALL_CATALOG)
        self.set_annie(extra=[FALL_ID], sweats_extra=[sweats_row(FALL_ID, FALL_SWEATS, pick='0.2222',
                                                                 games='777', kind='prismatic')])

    # --- montagem ---------------------------------------------------------------------
    def add_catalog(self, gid, name):
        for lang in ('en_US', 'pt_BR'):
            self.round.files[f'opgg/meta-augments-{lang}.json']['data'].append(
                {'id': gid, 'name': name, 'rarity': 3})

    def rename_catalog(self, gid, name):
        for lang in ('en_US', 'pt_BR'):
            for card in self.round.files[f'opgg/meta-augments-{lang}.json']['data']:
                if card['id'] == gid:
                    card['name'] = name

    def set_annie(self, extra, sweats_extra):
        self.round.files['opgg/champion-1-16.23.json'] = opgg_champion(1, 100, [11, 12, *extra])
        self.round.files['blitz/champion-1.json'] = blitz_champion(1, '16.24', [11, 12, *extra])
        self.round.files['arenasweats/champion-annie.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon'), *sweats_extra])

    def write_aliases(self, entries, path=None):
        path = path or self.aliases_path
        Path(path).write_text(json.dumps({'schema_version': 1, 'augments': entries}), encoding='utf-8')
        return path

    def build(self, name=ROUND, aliases_path=None):
        self.round.write(self.intake_root, name)
        return pipeline.build(name, intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=aliases_path or self.aliases_path)

    # --- leitura ----------------------------------------------------------------------
    def augment_ids(self, manifest, source):
        return {a for (a,) in self.db(manifest).execute(
            'SELECT DISTINCT augment_id FROM augment_stats WHERE source = ?', (source,))}

    def identity(self, manifest, external_id, source='arenasweats'):
        rows = list(self.db(manifest).execute(
            "SELECT canonical_id, status FROM identities WHERE kind = 'augment' AND source = ? "
            "AND external_id = ?", (source, str(external_id))))
        self.assertEqual(1, len(rows), f'identidade {source}/{external_id}: {rows}')
        return rows[0]

    def assert_alias_not_applied(self, manifest, needle, gid=FALL_ID):
        self.assertTrue(manifest['ok'], f'divergência de alias é aviso, não erro: {self.levels(manifest, "error")}')
        warnings = json.dumps(self.levels(manifest, 'warning'), ensure_ascii=False)
        self.assertIn(needle, warnings, 'carta sem alias deve gerar aviso de identidade')
        ids = self.augment_ids(manifest, 'arenasweats')
        self.assertIn(f'arena-augment:arenasweats:{gid}', ids)
        self.assertNotIn(f'arena-augment:game:{gid}', ids)
        canonical, status = self.identity(manifest, gid)
        self.assertEqual(f'arena-augment:arenasweats:{gid}', canonical)
        self.assertNotIn(status, ('alias', 'matched'))


# --- Onde ficam --------------------------------------------------------------------------

class WithoutAliasFileThereAreNoAliases(AliasCase):
    def test_missing_alias_file_keeps_source_namespace(self):
        # arquivo inexistente -> nenhum alias -> "Quest: Synthetic Fall" != "Synthetic Fall"
        missing = self.tmp / 'synthetic-no-aliases.json'
        manifest = self.build(aliases_path=missing)
        self.assert_alias_not_applied(manifest, FALL_SWEATS)

    def test_empty_alias_list_keeps_source_namespace(self):
        self.write_aliases([])
        manifest = self.build()
        self.assert_alias_not_applied(manifest, FALL_SWEATS)


# --- Quando se aplicam -------------------------------------------------------------------

class ExactAliasIsApplied(AliasCase):
    def setUp(self):
        super().setUp()
        self.write_aliases([alias_entry()])

    def test_source_card_uses_canonical_game_id(self):
        manifest = self.build()
        ids = self.augment_ids(manifest, 'arenasweats')
        self.assertIn('arena-augment:game:14', ids)
        self.assertNotIn('arena-augment:arenasweats:14', ids)

    def test_identity_is_recorded_with_alias_status(self):
        manifest = self.build()
        self.assertEqual(('arena-augment:game:14', 'alias'), self.identity(manifest, FALL_ID))

    def test_applied_alias_records_the_decision_in_identities(self):
        manifest = self.build()
        rows = list(self.db(manifest).execute(
            "SELECT decided_by, decided_at, evidence FROM identities WHERE kind = 'augment' "
            "AND source = 'arenasweats' AND external_id = '14'"))
        self.assertEqual([('user', '2026-12-09', 'synthetic: same id, rarity and icon')], rows)

    def test_aliased_card_counts_as_covered_by_the_source(self):
        manifest = self.build()
        connection = self.db(manifest)
        rows = list(connection.execute('SELECT sources FROM augments WHERE augment_id = ?',
                                       ('arena-augment:game:14',)))
        self.assertEqual(1, len(rows))
        self.assertIn('arenasweats', rows[0][0])
        self.assertEqual([], list(connection.execute(
            'SELECT augment_id FROM augments WHERE augment_id = ?', ('arena-augment:arenasweats:14',))),
            'com alias aplicado não sobra carta no namespace da fonte')

    def test_applied_alias_is_not_a_pending_warning(self):
        # rodada base limpa + alias exato -> nenhuma pendência de alias. A rodada sintética não tem
        # catálogo de itens, e isso gera o aviso `items_read` (design.md "Falha nos itens"), que não
        # é pendência de alias.
        manifest = self.build()
        self.assertTrue(manifest['ok'], self.levels(manifest, 'error'))
        self.assertEqual([], [c for c in self.levels(manifest, 'warning') if c.get('check') != 'items_read'])


# --- Qualquer divergência impede o alias -------------------------------------------------

class AnyDivergenceBlocksTheAlias(AliasCase):
    def test_different_published_name(self):
        for name in ('Quest: Synthetic Fall II', 'quest: synthetic fall', 'Synthetic Fall Quest'):
            with self.subTest(external_name=name):
                self.pipeline_root = self.tmp / f'pipeline-name-{abs(hash(name))}'
                self.write_aliases([alias_entry(external_name=name)])
                self.assert_alias_not_applied(self.build(), FALL_SWEATS)

    def test_different_external_id(self):
        self.write_aliases([alias_entry(external_id='4014')])
        self.assert_alias_not_applied(self.build(), FALL_SWEATS)

    def test_different_source(self):
        for source in ('blitz', 'opgg', 'synthetic-other'):
            with self.subTest(source=source):
                self.pipeline_root = self.tmp / f'pipeline-source-{source}'
                self.write_aliases([alias_entry(source=source)])
                self.assert_alias_not_applied(self.build(), FALL_SWEATS)

    def test_catalog_name_changed(self):
        # decisão tomada para "Synthetic Fall"; catálogo passou a publicar outro nome
        self.rename_catalog(FALL_ID, 'Synthetic Fall Renamed')
        self.write_aliases([alias_entry()])
        self.assert_alias_not_applied(self.build(), FALL_SWEATS)

    def test_published_name_changed_in_the_source(self):
        # alias continua igual, mas a fonte passou a publicar outro nome
        self.set_annie(extra=[FALL_ID], sweats_extra=[sweats_row(FALL_ID, 'Quest: Synthetic Fall Again',
                                                                 kind='prismatic')])
        self.write_aliases([alias_entry()])
        self.assert_alias_not_applied(self.build(), 'Quest: Synthetic Fall Again')


# --- Sem generalização -------------------------------------------------------------------

class AliasDoesNotGeneralize(AliasCase):
    def test_alias_for_one_quest_does_not_merge_another_quest(self):
        # alias só para 14; 15 tem o mesmo padrão ("Quest: Y" x "Y") e deve continuar separada
        self.add_catalog(RISE_ID, RISE_CATALOG)
        self.set_annie(extra=[FALL_ID, RISE_ID], sweats_extra=[
            sweats_row(FALL_ID, FALL_SWEATS, kind='prismatic'),
            sweats_row(RISE_ID, RISE_SWEATS, kind='prismatic')])
        self.write_aliases([alias_entry()])
        manifest = self.build()
        ids = self.augment_ids(manifest, 'arenasweats')
        self.assertIn('arena-augment:game:14', ids)
        self.assert_alias_not_applied(manifest, RISE_SWEATS, gid=RISE_ID)


# --- Entrada inválida --------------------------------------------------------------------

class InvalidAliasIsAnError(AliasCase):
    # 5 campos de correspondência + 3 de decisão (atualização da spec: evidence/decided_*)
    REQUIRED = ('source', 'external_id', 'external_name', 'canonical_id', 'catalog_name',
                'evidence', 'decided_by', 'decided_at')

    def test_alias_missing_a_required_field_is_rejected_without_run(self):
        for field in self.REQUIRED:
            with self.subTest(missing=field):
                self.pipeline_root = self.tmp / f'pipeline-missing-{field}'
                entry = alias_entry()
                del entry[field]
                self.write_aliases([entry])
                with self.assertRaises(Exception):
                    self.build()
                self.assertEqual([], self.run_dirs(), 'alias inválido não pode gerar run')

    def test_duplicate_alias_is_rejected_without_run(self):
        # mesma fonte, ID e nome publicado duas vezes -> erro (mesmo com o resto idêntico)
        self.write_aliases([alias_entry(), alias_entry(evidence='synthetic: second copy')])
        with self.assertRaises(Exception):
            self.build()
        self.assertEqual([], self.run_dirs())


# --- Alias não usado ---------------------------------------------------------------------

class UnusedAliasIsWarned(AliasCase):
    def identity_aliases_check(self, manifest):
        checks = [c for c in manifest['checks'] if c['check'] == 'identity_aliases']
        self.assertEqual(1, len(checks), manifest['checks'])
        return checks[0]

    def test_alias_matching_no_card_is_a_warning_listing_it_as_unused(self):
        # alias exato da 14 aplicado + alias para carta 4099 que não existe na rodada
        unused = alias_entry(external_id='4099', external_name='Quest: Synthetic Nowhere',
                             canonical_id='arena-augment:game:4099', catalog_name='Synthetic Nowhere')
        self.write_aliases([alias_entry(), unused])
        manifest = self.build()
        self.assertTrue(manifest['ok'], f'alias não usado é aviso, não erro: {self.levels(manifest, "error")}')
        check = self.identity_aliases_check(manifest)
        self.assertEqual('warning', check['level'])
        listed = json.dumps(check['detail'].get('unused'), ensure_ascii=False)
        self.assertIn('Quest: Synthetic Nowhere', listed)
        self.assertNotIn(FALL_SWEATS, listed, 'o alias aplicado não está sem uso')

    def test_divergent_alias_is_listed_as_unused(self):
        # nome publicado diferente -> não aplica em nenhuma carta -> unused
        self.write_aliases([alias_entry(external_name='Quest: Synthetic Fall II')])
        manifest = self.build()
        check = self.identity_aliases_check(manifest)
        self.assertEqual('warning', check['level'])
        self.assertIn('Quest: Synthetic Fall II', json.dumps(check['detail'].get('unused'), ensure_ascii=False))

    def test_all_aliases_used_is_not_a_warning(self):
        self.write_aliases([alias_entry()])
        check = self.identity_aliases_check(self.build())
        self.assertNotEqual('warning', check['level'])
        self.assertFalse(check['detail'].get('unused'))


# --- run_id e manifesto ------------------------------------------------------------------

class AliasFileIsPartOfTheRunIdentity(AliasCase):
    def test_changing_alias_file_gives_a_different_run_id(self):
        self.write_aliases([])
        first = self.build()
        self.write_aliases([alias_entry()])
        second = self.build()   # mesma rodada, mesmas entradas, só o arquivo de aliases mudou
        self.assertNotEqual(first['run_id'], second['run_id'])
        self.assertEqual(2, len(self.run_dirs()))

    def test_manifest_records_alias_file_fingerprint(self):
        self.write_aliases([])
        first = self.build()
        self.write_aliases([alias_entry()])
        second = self.build()
        keys = [k for k in second if 'alias' in k.lower() and 'fingerprint' in k.lower()]
        self.assertTrue(keys, f'manifesto sem impressão dos aliases: {sorted(second)}')
        key = keys[0]
        self.assertTrue(first.get(key))
        self.assertNotEqual(first[key], second[key])
        # e é a mesma informação gravada no manifest.json da run
        stored = json.loads((self.pipeline_root / 'runs' / second['run_id'] / 'manifest.json')
                            .read_text('utf-8'))
        self.assertEqual(second[key], stored[key])


# --- Nada misturado ----------------------------------------------------------------------

class AliasedCardKeepsValuesPerSourceAndScope(AliasCase):
    def setUp(self):
        super().setUp()
        self.write_aliases([alias_entry()])

    def rows(self, manifest):
        return list(self.db(manifest).execute(
            'SELECT source, metric, value, scope_key FROM augment_stats WHERE champion_id = ? '
            'AND augment_id = ?', ('champion:game:1', 'arena-augment:game:14')))

    def test_each_source_keeps_its_own_values(self):
        # OP.GG pick_rate 0,25 / play 20; Blitz pick_rate 0,31 / num_games 40;
        # ArenaSweats pick 0,2222 / games 777. Média (0,25+0,31+0,2222)/3 = 0,2607 nunca aparece.
        manifest = self.build()
        values = {(s, m, v) for s, m, v, _ in self.rows(manifest)}
        self.assertIn(('opgg', 'pick_rate', 0.25), values)
        self.assertIn(('blitz', 'pick_rate', 0.31), values)
        self.assertIn(('arenasweats', 'pick', 0.2222), values)
        self.assertIn(('arenasweats', 'games', 777), values)
        self.assertIn(('opgg', 'play', 20), values)
        self.assertIn(('blitz', 'num_games', 40), values)
        # médias 2 a 2: 0,28 (OP.GG/Blitz), 0,2661 (Blitz/AS), 0,2361 (OP.GG/AS); somas de jogos
        combined = {0.28, 0.2661, 0.2361, round((0.25 + 0.31 + 0.2222) / 3, 4), 60, 797, 817, 837}
        self.assertFalse({v for _, _, v in values if isinstance(v, (int, float))
                          and round(v, 4) in combined}, 'valores combinados entre fontes')
        self.assertEqual({'opgg', 'blitz', 'arenasweats'}, {s for s, _, _ in values})

    def test_each_row_stays_in_a_scope_of_its_own_source(self):
        manifest = self.build()
        scopes = dict(self.db(manifest).execute('SELECT scope_key, source FROM scopes'))
        by_source = {}
        for source, _, _, key in self.rows(manifest):
            self.assertEqual(source, scopes.get(key), f'linha {source} em escopo {key} de outra fonte')
            by_source.setdefault(source, set()).add(key)
        self.assertEqual(3, len(by_source))
        all_keys = [k for keys in by_source.values() for k in keys]
        self.assertEqual(len(all_keys), len(set(all_keys)), 'recortes de fontes diferentes não se fundem')

    def test_arenasweats_metrics_are_not_duplicated_by_the_alias(self):
        # uma linha por métrica: o alias não faz a mesma carta entrar duas vezes
        manifest = self.build()
        metrics = [m for s, m, _, _ in self.rows(manifest) if s == 'arenasweats']
        self.assertEqual(len(metrics), len(set(metrics)))


if __name__ == '__main__':
    unittest.main()
