"""Testes de especificação da fase 2 de Arena: adaptadores (tools.arena.adapters) e pipeline
(tools.arena.pipeline).

Fonte das expectativas: pedido do coordenador (regras da fase 2), docs/arena/design.md
("Divisão Mayhem x Arena", "Acesso às fontes", "Aquisição (fase 1)") e CLAUDE.md (IDs
namespaced, nada promediado entre fontes, 16.xx != 26.xx, runs imutáveis, build != ativação).

Tudo sintético: rodadas montadas em pasta temporária ("synthetic" no nome), sem rede, sem
tocar em data/arena do projeto.
"""
import copy
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from tools.arena import adapters, pipeline

ROOT = Path(__file__).resolve().parents[1]
ROUND = 'synthetic-arena-round'
SOURCES = ('opgg', 'blitz', 'arenasweats')
SWEATS_LABELS = ('Top 3 %', 'Avg place', 'Pick %', 'Ban %', 'Games', 'Win % (1st)')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------------------
# Rodada sintética: Annie (1) e Jax (24) com dados de Arena nas três fontes; 60001 é uma
# variante de outro modo com o mesmo nome "Annie" e sem dados de Arena.
# ---------------------------------------------------------------------------------------

def opgg_champion(cid, play, augments):
    return {'data': {
        'summary': {'id': cid, 'average_stats': {
            'win': play // 2, 'play': play, 'total_place': play * 4, 'first_place': play // 8,
            'pick_rate': 0.021, 'ban_rate': 0.011, 'tier': 3, 'rank': 40}},
        'augment_group': [{'rarity': 1, 'augments': [
            {'id': aid, 'win': 10, 'play': 20, 'total_place': 90, 'first_place': 3,
             'pick_rate': 0.25, 'win_rate': 0.5} for aid in augments]}]}}


def blitz_champion(cid, patch, augments):
    stats = {'tier': 2, 'avg_placement': 4.1, 'top_1_percent': 0.12, 'top_2_percent': 0.25,
             'top_4_percent': 0.51, 'pick_rate': 0.03, 'num_games': 900, 'num_duos': 450}
    return {'data': [{'champion_id': cid, 'patch': patch, 'dt': '2026-12-08', 'data': {
        **stats, 'ban_rate': 0.02, 'match_pick_rate': 0.04,
        'augments': {str(aid): {'tier': 1, 'avg_placement': 3.9, 'top_1_percent': 0.15,
                                'top_2_percent': 0.3, 'top_4_percent': 0.55, 'pick_rate': 0.31,
                                'num_games': 40, 'num_duos': 20} for aid in augments}}}]}


def sweats_row(aid, name, tier=5, pick='0.3415', games='5272', kind='gold'):
    return (f'<tr data-kind="{kind}" data-pick="augment-{aid}">'
            f'<th scope="row" data-v="{name}">{name}</th>'
            f'<td data-v="{tier}"><span class="tier">S</span></td>'
            f'<td data-v="{pick}">34.15%</td><td data-v="{games}">5,272</td></tr>')


HERO = ('<dl class="cp-band cp-band--hero">'
        '<div class="cp-band__stat"><dt>Top 3 %</dt><dd>40.5%</dd></div>'
        '<div class="cp-band__stat"><dt>Avg place</dt><dd>4.2</dd></div>'
        '<div class="cp-band__stat"><dt>Pick %</dt><dd>3.1%</dd></div>'
        '<div class="cp-band__stat"><dt>Ban %</dt><dd>1.2%</dd></div>'
        '<div class="cp-band__stat"><dt>Games</dt><dd>15,440</dd></div>'
        '<div class="cp-band__stat"><dt>Win % (1st)</dt><dd>14.0%</dd></div>'
        '</dl>')


def sweats_page(rows, hero=HERO, rank='master_plus', region='world', patch='26.24'):
    selects = ''
    if rank is not None:
        selects += f'<select name="rank" data-default="{rank}"><option>x</option></select>'
    if region is not None:
        selects += f'<select name="region" data-default="{region}"><option>x</option></select>'
    selects += '<select name="season" data-default="s1"><option>x</option></select>'
    return (f'<html><body>{selects}<span>Patch {patch}</span>{hero}'
            f'<table><tbody>{"".join(rows)}</tbody></table></body></html>')


def sweats_index(entries):
    links = ''.join(f'<a href="/pages/champions/{slug}/"><img alt=""><span class="cp-champ__name">{name}</span></a>'
                    for slug, name in entries)
    return f'<html><body>{links}</body></html>'


class SyntheticRound:
    """Arquivos de uma rodada sintética (nome relativo a raw/ -> objeto JSON ou texto HTML)."""

    def __init__(self):
        champions = [{'id': 1, 'key': 'Annie', 'name': 'Annie'},
                     {'id': 24, 'key': 'Jax', 'name': 'Jax'},
                     {'id': 60001, 'key': 'Jade_Annie', 'name': 'Annie'}]
        augments = [{'id': 11, 'name': 'Blade Waltz', 'rarity': 1},
                    {'id': 12, 'name': 'Typhoon', 'rarity': 1},
                    {'id': 13, 'name': 'Quest: Steel Wings', 'rarity': 2}]
        self.files = {
            'opgg/meta-champions-en_US.json': {'data': champions},
            'opgg/meta-champions-pt_BR.json': {'data': copy.deepcopy(champions)},
            'opgg/meta-augments-en_US.json': {'data': augments},
            'opgg/meta-augments-pt_BR.json': {'data': copy.deepcopy(augments)},
            'opgg/arena-versions.json': {'data': ['16.23', '16.22']},
            'opgg/arena-champions-16.23.json': {'data': [
                {'id': 1, 'average_stats': {'play': 100}},
                {'id': 24, 'average_stats': {'play': 200}},
                {'id': 60001, 'average_stats': None}]},
            'opgg/champion-1-16.23.json': opgg_champion(1, 100, [11, 12]),
            'opgg/champion-24-16.23.json': opgg_champion(24, 200, [11]),
            'blitz/champion-1.json': blitz_champion(1, '16.24', [11, 12]),
            'blitz/champion-24.json': blitz_champion(24, '16.23', [11]),
            'blitz/champion-60001.json': {'data': []},
            'arenasweats/champions-index.html': sweats_index([('annie', 'Annie'), ('jax', 'Jax')]),
            'arenasweats/augments-index.html': '<html></html>',
            'arenasweats/champion-annie.html': sweats_page([sweats_row(11, 'Blade Waltz'),
                                                            sweats_row(12, 'Typhoon')]),
            'arenasweats/champion-jax.html': sweats_page([sweats_row(11, 'Blade Waltz')]),
        }
        self.manifest = {'round': ROUND,
                         'opgg': {'status': 'complete', 'version': '16.23', 'errors': []},
                         'blitz': {'status': 'complete', 'errors': []},
                         'arenasweats': {'status': 'complete', 'errors': []}}
        self.tamper = set()

    def write(self, intake_root, name=ROUND):
        base = Path(intake_root) / name
        for rel, content in self.files.items():
            raw = (content if isinstance(content, str) else json.dumps(content)).encode('utf-8')
            target = base / 'raw' / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            stored = raw + b' ' if rel in self.tamper else raw   # recibo continua com o hash original
            target.with_name(target.name + '.gz').write_bytes(gzip.compress(stored))
            target.with_name(target.name + '.meta.json').write_text(json.dumps({
                'url': f'https://synthetic.invalid/{rel}', 'status': 200, 'sha256': sha256(raw),
                'bytes': len(raw), 'collected_at': '2026-12-09T12:00:00Z'}), encoding='utf-8')
        manifest = dict(self.manifest, round=name)
        (base / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        return base


class ArenaCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='synthetic-arena-')
        self.addCleanup(self._tmp.cleanup)   # registrado primeiro -> roda depois de fechar os bancos
        self.tmp = Path(self._tmp.name)
        self.intake_root = self.tmp / 'intake'
        self.pipeline_root = self.tmp / 'pipeline'
        self.round = SyntheticRound()
        # nunca o arquivo real do projeto: caminho temporário inexistente = sem aliases
        self.aliases_path = self.tmp / 'synthetic-no-aliases.json'

    def build(self, name=ROUND):
        self.round.write(self.intake_root, name)
        return pipeline.build(name, intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=self.aliases_path)

    def db(self, manifest):
        path = self.pipeline_root / 'runs' / manifest['run_id'] / 'arena.sqlite'
        connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        self.addCleanup(connection.close)
        return connection

    def run_dirs(self):
        runs = self.pipeline_root / 'runs'
        return sorted(p.name for p in runs.iterdir()) if runs.exists() else []

    def levels(self, manifest, level):
        return [c for c in manifest['checks'] if c['level'] == level]

    def assert_rejected(self):
        """Erro especificado: ou a build recusa, ou a run sai com erro e não pode ser ativada."""
        try:
            manifest = self.build()
        except (ValueError, KeyError):
            self.assertEqual([], self.run_dirs(), 'build recusada não pode deixar run (nem parcial)')
            return None
        self.assertFalse(manifest['ok'], 'a run deveria sair com erro')
        self.assertTrue(self.levels(manifest, 'error'))
        with self.assertRaises(Exception):
            pipeline.activate(manifest['run_id'], pipeline_root=self.pipeline_root)
        self.assertFalse((self.pipeline_root / 'current.json').exists())
        return manifest

    def assert_warning_only(self, needle):
        manifest = self.build()
        self.assertTrue(manifest['ok'], f'aviso não pode bloquear: {self.levels(manifest, "error")}')
        warnings = self.levels(manifest, 'warning')
        self.assertTrue(any(needle in json.dumps(w, ensure_ascii=False) for w in warnings),
                        f'aviso deveria citar {needle!r}: {warnings}')
        return manifest


# --- Baseline -----------------------------------------------------------------------------

class CleanSyntheticRoundBuildsWithoutFindings(ArenaCase):
    def test_complete_consistent_round_has_no_errors_nor_warnings(self):
        # três fontes completas, mesmos 2 campeões, todas as cartas no catálogo, nomes iguais.
        # Esta rodada só tem cartas (sem opgg/meta-items): design.md "Builds de Arena" manda a run
        # sair sem itens com o aviso items_read; nenhum outro aviso é aceito. A rodada completa
        # com itens, sem aviso nenhum, está em tests/test_spec_arena_items.py.
        manifest = self.build()
        self.assertTrue(manifest['ok'])
        self.assertEqual([], self.levels(manifest, 'error'))
        self.assertEqual(['items_read'], [c['check'] for c in self.levels(manifest, 'warning')])


# --- Bytes brutos -------------------------------------------------------------------------

class RawBytesAreCheckedAgainstReceipt(ArenaCase):
    def test_intake_raw_rejects_bytes_that_differ_from_receipt(self):
        self.round.tamper.add('blitz/champion-1.json')
        base = self.round.write(self.intake_root)
        with self.assertRaises(ValueError):
            adapters.Intake(base).raw('blitz/champion-1.json')
        # o arquivo íntegro continua legível
        self.assertTrue(adapters.Intake(base).raw('blitz/champion-24.json'))

    def test_build_with_tampered_raw_fails_and_leaves_no_run(self):
        for rel in ('opgg/champion-1-16.23.json', 'arenasweats/champion-jax.html', 'opgg/meta-augments-pt_BR.json'):
            with self.subTest(rel=rel):
                self.pipeline_root = self.tmp / f'pipeline-{len(rel)}-{rel.split("/")[0]}'
                self.round = SyntheticRound()
                self.round.tamper.add(rel)
                with self.assertRaises(ValueError):
                    self.build()
                self.assertEqual([], self.run_dirs())


# --- Preservação --------------------------------------------------------------------------

class ValuesKeepSourceMetricUnitAndScope(ArenaCase):
    def test_champion_values_are_exactly_the_published_ones_per_source(self):
        # nada derivado: cada linha (fonte, métrica, valor) de Annie existe tal qual na entrada
        manifest = self.build()
        rows = set(self.db(manifest).execute(
            'SELECT source, metric, value FROM champion_stats WHERE champion_id = ?', ('champion:game:1',)))
        opgg = {('opgg', k, v) for k, v in opgg_champion(1, 100, [])['data']['summary']['average_stats'].items()}
        b = blitz_champion(1, '16.24', [])['data'][0]['data']
        blitz = {('blitz', k, v) for k, v in b.items() if k != 'augments'}
        self.assertEqual(opgg, {r for r in rows if r[0] == 'opgg'})
        self.assertEqual(blitz, {r for r in rows if r[0] == 'blitz'})
        self.assertEqual({'opgg', 'blitz', 'arenasweats'}, {r[0] for r in rows},
                         'nenhuma linha sem fonte ou com fonte combinada')

    def test_augment_values_are_kept_per_source_without_combination(self):
        manifest = self.build()
        rows = set(self.db(manifest).execute(
            'SELECT source, metric, value FROM augment_stats WHERE champion_id = ? AND augment_id = ?',
            ('champion:game:1', 'arena-augment:game:11')))
        # pick_rate OP.GG 0,25 e Blitz 0,31; pick ArenaSweats 0,3415. Média (0,28) nunca aparece.
        self.assertIn(('opgg', 'pick_rate', 0.25), rows)
        self.assertIn(('blitz', 'pick_rate', 0.31), rows)
        self.assertIn(('arenasweats', 'pick', 0.3415), rows)
        self.assertIn(('arenasweats', 'games', 5272), rows)
        self.assertIn(('opgg', 'play', 20), rows)
        self.assertIn(('blitz', 'num_games', 40), rows)
        self.assertFalse({r for r in rows if r[2] in (0.28, 60, 5332, 5312)},
                         'valores combinados entre fontes')

    def test_every_stat_has_unit_and_existing_scope_of_same_source(self):
        manifest = self.build()
        connection = self.db(manifest)
        scopes = {k: s for k, s in connection.execute('SELECT scope_key, source FROM scopes')}
        for table in ('champion_stats', 'augment_stats'):
            for source, unit, key in connection.execute(f'SELECT source, unit, scope_key FROM {table}'):
                self.assertTrue(unit, f'{table}: linha sem unidade')
                self.assertEqual(source, scopes.get(key), f'{table}: escopo {key} de outra fonte')

    def test_ratio_and_count_metrics_have_different_units(self):
        manifest = self.build()
        units = dict(self.db(manifest).execute(
            "SELECT metric, unit FROM champion_stats WHERE source = 'opgg' AND champion_id = 'champion:game:1'"))
        self.assertNotEqual(units['pick_rate'], units['play'])

    def test_each_source_keeps_its_own_patch(self):
        # OP.GG 16.23 (versão da rodada); Blitz por campeão (Annie 16.24, Jax 16.23); ArenaSweats 26.24
        manifest = self.build()
        connection = self.db(manifest)
        patch = {}
        for key, source, p, details in connection.execute('SELECT scope_key, source, patch, details FROM scopes'):
            patch.setdefault(source, set()).add(p)
        self.assertEqual({'16.23'}, patch['opgg'])
        self.assertEqual({'16.23', '16.24'}, patch['blitz'])
        self.assertEqual({'26.24'}, patch['arenasweats'])

    def test_blitz_patch_is_per_champion(self):
        manifest = self.build()
        rows = dict(self.db(manifest).execute(
            "SELECT c.champion_id, s.patch FROM champion_stats c JOIN scopes s USING (scope_key) "
            "WHERE c.source = 'blitz' GROUP BY c.champion_id"))
        self.assertEqual({'champion:game:1': '16.24', 'champion:game:24': '16.23'}, rows)

    def test_scope_records_url_hash_and_collection_date(self):
        manifest = self.build()
        for (details,) in self.db(manifest).execute('SELECT details FROM scopes'):
            text = json.loads(details)
            with self.subTest(scope=text.get('raw')):
                self.assertIn('https://synthetic.invalid/', json.dumps(text))
                self.assertIn('2026-12-09T12:00:00Z', json.dumps(text))
                self.assertTrue(any(len(str(v)) == 64 for v in text.values()), 'sha256 no escopo')

    def test_arenasweats_published_labels_are_recoverable(self):
        # métrica "como publicada": o rótulo da página precisa estar no run (métrica ou escopo)
        manifest = self.build()
        connection = self.db(manifest)
        text = json.dumps([list(r) for r in connection.execute(
            "SELECT metric FROM champion_stats WHERE source = 'arenasweats'")] +
            [r[0] for r in connection.execute("SELECT details FROM scopes WHERE source = 'arenasweats'")],
            ensure_ascii=False)
        for label in SWEATS_LABELS:
            self.assertIn(json.dumps(label, ensure_ascii=False)[1:-1], text)


class DuplicateScopeIsAnError(ArenaCase):
    def test_two_blitz_responses_for_same_champion_and_patch_are_rejected(self):
        self.round.files['blitz/champion-1-again.json'] = blitz_champion(1, '16.24', [11])
        self.assert_rejected()


class OpggUsesOnlyTheRoundVersion(ArenaCase):
    def setUp(self):
        super().setUp()
        other = opgg_champion(1, 99999, [11])
        self.round.files['opgg/champion-1-16.22.json'] = other

    def test_other_version_values_never_enter_the_run(self):
        manifest = self.build()
        connection = self.db(manifest)
        plays = {v for (v,) in connection.execute(
            "SELECT value FROM champion_stats WHERE source = 'opgg' AND metric = 'play'")}
        self.assertNotIn(99999, plays)
        self.assertEqual({'16.23'}, {p for (p,) in connection.execute(
            "SELECT patch FROM scopes WHERE source = 'opgg'")})

    def test_other_version_file_is_reported(self):
        manifest = self.build()
        self.assertIn('champion-1-16.22', json.dumps(manifest['checks']))


# --- Escopo -------------------------------------------------------------------------------

class UnstatedScopeIsUnknown(ArenaCase):
    def scope_details(self, manifest, source, contains):
        for key, details in self.db(manifest).execute('SELECT scope_key, details FROM scopes WHERE source = ?',
                                                      (source,)):
            if contains in key or contains in details:
                return json.loads(details)
        self.fail(f'escopo {source}/{contains} não encontrado')

    def test_blitz_rank_and_region_are_unknown(self):
        manifest = self.build()
        details = self.scope_details(manifest, 'blitz', 'champion-1')
        for field in ('rank', 'region'):
            self.assertTrue(str(details.get(field, '')).startswith('unknown'), f'{field}: {details.get(field)}')

    def test_arenasweats_filter_comes_from_the_page(self):
        self.round.files['arenasweats/champion-jax.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz')], rank='diamond_plus', region=None)
        manifest = self.build()
        annie = self.scope_details(manifest, 'arenasweats', 'annie')
        jax = self.scope_details(manifest, 'arenasweats', 'jax')
        self.assertEqual('master_plus', annie['rank'])
        self.assertEqual('world', annie['region'])
        self.assertEqual('diamond_plus', jax['rank'])
        self.assertEqual('unknown', jax['region'], 'filtro ausente na página não pode ser presumido')

    def test_arenasweats_filters_unit(self):
        page = sweats_page([], rank='master_plus', region=None)
        filters = adapters.arenasweats_filters(page)
        self.assertEqual('master_plus', filters['rank'])
        self.assertEqual('unknown', filters['region'])


# --- Identidade ---------------------------------------------------------------------------

class ChampionIdentity(ArenaCase):
    def sweats_champions(self, manifest):
        return {c for (c,) in self.db(manifest).execute(
            "SELECT DISTINCT champion_id FROM champion_stats WHERE source = 'arenasweats'")}

    def test_arenasweats_slugs_map_to_game_ids(self):
        manifest = self.build()
        self.assertEqual({'champion:game:1', 'champion:game:24'}, self.sweats_champions(manifest))

    def test_other_mode_variant_with_same_name_does_not_capture_real_champion(self):
        # 60001 "Annie" sem dados de Arena não torna "Annie" ambígua nem rouba o slug
        manifest = self.build()
        champions = self.sweats_champions(manifest)
        self.assertIn('champion:game:1', champions)
        self.assertNotIn('champion:game:60001', champions)

    def test_variant_listed_first_in_catalog_still_does_not_capture(self):
        cat = self.round.files['opgg/meta-champions-en_US.json']['data']
        cat.insert(0, cat.pop())   # 60001 antes de 1
        manifest = self.build()
        self.assertIn('champion:game:1', self.sweats_champions(manifest))
        self.assertNotIn('champion:game:60001', self.sweats_champions(manifest))

    def test_unmatched_slug_stays_namespaced_and_is_reported_as_warning(self):
        self.round.files['arenasweats/champions-index.html'] = sweats_index(
            [('annie', 'Annie'), ('jax', 'Jax'), ('zzsynthetic', 'Synthetic Nobody')])
        self.round.files['arenasweats/champion-zzsynthetic.html'] = sweats_page([sweats_row(11, 'Blade Waltz')])
        manifest = self.assert_warning_only('zzsynthetic')
        self.assertIn('champion:arenasweats:zzsynthetic', self.sweats_champions(manifest))
        identities = list(self.db(manifest).execute(
            "SELECT canonical_id, status FROM identities WHERE external_id = 'zzsynthetic'"))
        self.assertEqual(1, len(identities))
        self.assertEqual('champion:arenasweats:zzsynthetic', identities[0][0])
        self.assertNotEqual('matched', identities[0][1])

    def test_name_shared_by_two_arena_champions_matches_none(self):
        # dois campeões com dados de Arena e o mesmo nome: casar com qualquer um seria ambíguo
        for lang in ('en_US', 'pt_BR'):
            self.round.files[f'opgg/meta-champions-{lang}.json']['data'] += [
                {'id': 900, 'key': 'TwinA', 'name': 'Twin'}, {'id': 901, 'key': 'TwinB', 'name': 'Twin'}]
        self.round.files['opgg/arena-champions-16.23.json']['data'] += [
            {'id': 900, 'average_stats': {'play': 10}}, {'id': 901, 'average_stats': {'play': 10}}]
        for cid in (900, 901):
            self.round.files[f'opgg/champion-{cid}-16.23.json'] = opgg_champion(cid, 10, [11])
            self.round.files[f'blitz/champion-{cid}.json'] = blitz_champion(cid, '16.24', [11])
        self.round.files['arenasweats/champions-index.html'] = sweats_index(
            [('annie', 'Annie'), ('jax', 'Jax'), ('twin', 'Twin')])
        self.round.files['arenasweats/champion-twin.html'] = sweats_page([sweats_row(11, 'Blade Waltz')])
        try:
            manifest = self.build()
        except ValueError as error:
            self.fail(f'nome repetido deveria virar identidade não resolvida, não exceção: {error}')
        champions = self.sweats_champions(manifest)
        self.assertNotIn('champion:game:900', champions)
        self.assertNotIn('champion:game:901', champions)
        self.assertIn('champion:arenasweats:twin', champions)


class AugmentIdentity(ArenaCase):
    def augment_ids(self, manifest, source):
        return {a for (a,) in self.db(manifest).execute(
            'SELECT DISTINCT augment_id FROM augment_stats WHERE source = ?', (source,))}

    def test_catalogued_augments_use_arena_namespace(self):
        manifest = self.build()
        for source in SOURCES:
            with self.subTest(source=source):
                self.assertIn('arena-augment:game:11', self.augment_ids(manifest, source))

    def test_no_mayhem_augment_namespace_in_arena_run(self):
        manifest = self.build()
        ids = set().union(*(self.augment_ids(manifest, s) for s in SOURCES))
        self.assertTrue(ids)
        self.assertFalse({a for a in ids if not a.startswith('arena-augment:')})

    def test_arenasweats_name_mismatch_keeps_source_id_and_warns(self):
        self.round.files['arenasweats/champion-annie.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon Synthetic Variant')])
        manifest = self.assert_warning_only('Typhoon Synthetic Variant')
        ids = self.augment_ids(manifest, 'arenasweats')
        self.assertIn('arena-augment:arenasweats:12', ids)
        self.assertNotIn('arena-augment:game:12', ids)

    def test_quest_prefix_is_not_an_approximate_match(self):
        # catálogo 13 = "Quest: Steel Wings"; ArenaSweats chama 13 de "Steel Wings"
        self.round.files['arenasweats/champion-annie.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon'), sweats_row(13, 'Steel Wings')])
        manifest = self.assert_warning_only('Steel Wings')
        ids = self.augment_ids(manifest, 'arenasweats')
        self.assertIn('arena-augment:arenasweats:13', ids)
        self.assertNotIn('arena-augment:game:13', ids)

    def test_arenasweats_id_outside_catalog_keeps_source_id(self):
        self.round.files['arenasweats/champion-annie.html'] = sweats_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(4242, 'Synthetic Unknown Card')])
        manifest = self.assert_warning_only('4242')
        self.assertIn('arena-augment:arenasweats:4242', self.augment_ids(manifest, 'arenasweats'))

    def test_opgg_and_blitz_ids_outside_catalog_keep_source_id(self):
        self.round.files['opgg/champion-1-16.23.json'] = opgg_champion(1, 100, [11, 888])
        self.round.files['blitz/champion-1.json'] = blitz_champion(1, '16.24', [11, 777])
        manifest = self.build()
        self.assertTrue(manifest['ok'])
        self.assertIn('arena-augment:opgg:888', self.augment_ids(manifest, 'opgg'))
        self.assertNotIn('arena-augment:game:888', self.augment_ids(manifest, 'opgg'))
        self.assertIn('arena-augment:blitz:777', self.augment_ids(manifest, 'blitz'))
        self.assertNotIn('arena-augment:game:777', self.augment_ids(manifest, 'blitz'))
        warnings = json.dumps(self.levels(manifest, 'warning'))
        self.assertIn('888', warnings)
        self.assertIn('777', warnings)

    def test_unresolved_ids_resolve_inside_run(self):
        # todo id usado em augment_stats aparece na tabela de cartas (nada órfão)
        self.round.files['blitz/champion-1.json'] = blitz_champion(1, '16.24', [11, 777])
        manifest = self.build()
        connection = self.db(manifest)
        orphan = list(connection.execute(
            'SELECT DISTINCT augment_id FROM augment_stats WHERE augment_id NOT IN (SELECT augment_id FROM augments)'))
        self.assertEqual([], orphan)


# --- Checagens ----------------------------------------------------------------------------

class ChecksThatAreErrors(ArenaCase):
    def test_champion_missing_in_blitz(self):
        self.round.files['blitz/champion-24.json'] = {'data': []}
        self.assert_rejected()

    def test_champion_missing_in_opgg(self):
        del self.round.files['opgg/champion-24-16.23.json']
        self.assert_rejected()

    def test_champion_missing_in_arenasweats(self):
        del self.round.files['arenasweats/champion-jax.html']
        self.round.files['arenasweats/champions-index.html'] = sweats_index([('annie', 'Annie')])
        self.assert_rejected()

    def test_champion_page_missing_in_arenasweats_while_index_lists_it(self):
        del self.round.files['arenasweats/champion-jax.html']
        self.assert_rejected()

    def test_champion_only_in_blitz_is_missing_in_the_others(self):
        # Blitz tem dados de um campeão que OP.GG e ArenaSweats não têm -> falta em duas fontes
        for lang in ('en_US', 'pt_BR'):
            self.round.files[f'opgg/meta-champions-{lang}.json']['data'].append(
                {'id': 50, 'key': 'SyntheticFifty', 'name': 'Synthetic Fifty'})
        self.round.files['blitz/champion-50.json'] = blitz_champion(50, '16.24', [11])
        self.assert_rejected()

    def test_champion_without_augments_in_opgg(self):
        self.round.files['opgg/champion-24-16.23.json'] = opgg_champion(24, 200, [])
        self.assert_rejected()

    def test_champion_without_augments_in_blitz(self):
        self.round.files['blitz/champion-24.json'] = blitz_champion(24, '16.23', [])
        self.assert_rejected()

    def test_champion_without_augments_in_arenasweats(self):
        self.round.files['arenasweats/champion-jax.html'] = sweats_page([])
        self.assert_rejected()

    def test_acquisition_status_not_complete(self):
        for source in SOURCES:
            for status in ('partial', 'failed', 'blocked', 'running'):
                with self.subTest(source=source, status=status):
                    self.pipeline_root = self.tmp / f'pipeline-{source}-{status}'
                    self.round = SyntheticRound()
                    self.round.manifest[source]['status'] = status
                    self.assert_rejected()

    def test_acquisition_status_missing(self):
        self.round.manifest['arenasweats'] = {}
        self.assert_rejected()

    def test_arenasweats_champion_metrics_missing(self):
        self.round.files['arenasweats/champion-jax.html'] = sweats_page([sweats_row(11, 'Blade Waltz')], hero='')
        self.assert_rejected()

    def test_ratio_above_one(self):
        data = blitz_champion(1, '16.24', [11, 12])
        data['data'][0]['data']['top_4_percent'] = 1.5
        self.round.files['blitz/champion-1.json'] = data
        self.assert_rejected()

    def test_ratio_below_zero(self):
        data = opgg_champion(1, 100, [11, 12])
        data['data']['augment_group'][0]['augments'][0]['pick_rate'] = -0.1
        self.round.files['opgg/champion-1-16.23.json'] = data
        self.assert_rejected()

    def test_arenasweats_pick_above_one(self):
        self.round.files['arenasweats/champion-jax.html'] = sweats_page([sweats_row(11, 'Blade Waltz', pick='1.7')])
        self.assert_rejected()

    def test_negative_count(self):
        data = opgg_champion(1, 100, [11, 12])
        data['data']['summary']['average_stats']['first_place'] = -3
        self.round.files['opgg/champion-1-16.23.json'] = data
        self.assert_rejected()

    def test_negative_blitz_games(self):
        data = blitz_champion(1, '16.24', [11, 12])
        data['data'][0]['data']['augments']['11']['num_games'] = -1
        self.round.files['blitz/champion-1.json'] = data
        self.assert_rejected()

    def test_boundaries_zero_and_one_are_valid(self):
        data = blitz_champion(1, '16.24', [11, 12])
        data['data'][0]['data']['top_4_percent'] = 1.0
        data['data'][0]['data']['top_1_percent'] = 0.0
        data['data'][0]['data']['augments']['11']['num_games'] = 0
        self.round.files['blitz/champion-1.json'] = data
        manifest = self.build()
        self.assertTrue(manifest['ok'], self.levels(manifest, 'error'))


class ChecksThatAreWarnings(ArenaCase):
    def test_divergent_champion_lists_do_not_block(self):
        # índice do ArenaSweats com um slug a mais (sem casamento): listas divergem -> aviso
        self.round.files['arenasweats/champions-index.html'] = sweats_index(
            [('annie', 'Annie'), ('jax', 'Jax'), ('zzsynthetic', 'Synthetic Nobody')])
        self.round.files['arenasweats/champion-zzsynthetic.html'] = sweats_page([sweats_row(11, 'Blade Waltz')])
        manifest = self.build()
        self.assertTrue(manifest['ok'], self.levels(manifest, 'error'))
        self.assertTrue(self.levels(manifest, 'warning'))


# --- Run imutável e ativação --------------------------------------------------------------

class ImmutableRun(ArenaCase):
    def test_build_creates_run_with_database_and_manifest(self):
        manifest = self.build()
        run = self.pipeline_root / 'runs' / manifest['run_id']
        self.assertTrue((run / 'arena.sqlite').is_file())
        self.assertTrue((run / 'manifest.json').is_file())
        self.assertEqual(manifest['run_id'], json.loads((run / 'manifest.json').read_text('utf-8'))['run_id'])

    def test_build_never_activates(self):
        self.build()
        self.assertFalse((self.pipeline_root / 'current.json').exists())

    def test_rebuild_with_same_inputs_is_refused(self):
        manifest = self.build()
        before = (self.pipeline_root / 'runs' / manifest['run_id'] / 'arena.sqlite').read_bytes()
        with self.assertRaises(FileExistsError):
            pipeline.build(ROUND, intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=self.aliases_path)
        after = (self.pipeline_root / 'runs' / manifest['run_id'] / 'arena.sqlite').read_bytes()
        self.assertEqual(before, after, 'run existente não pode ser reescrita')

    def test_changed_inputs_give_a_new_run(self):
        first = self.build()
        self.round.files['blitz/champion-24.json'] = blitz_champion(24, '16.24', [11])
        second = self.build()
        self.assertNotEqual(first['run_id'], second['run_id'])
        self.assertEqual(2, len(self.run_dirs()))

    def test_failure_in_the_middle_leaves_no_partial_run(self):
        # escrita do banco falha depois da coleta (simulada): nada fica em runs/
        from unittest import mock
        self.round.write(self.intake_root)
        with mock.patch.object(pipeline, 'write_database', side_effect=RuntimeError('synthetic disk failure')):
            with self.assertRaises(RuntimeError):
                pipeline.build(ROUND, intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=self.aliases_path)
        self.assertEqual([], self.run_dirs())
        # e uma nova tentativa depois funciona normalmente
        manifest = pipeline.build(ROUND, intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=self.aliases_path)
        self.assertTrue(manifest['ok'])

    def test_unknown_round_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            pipeline.build('synthetic-missing-round', intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=self.aliases_path)
        self.assertEqual([], self.run_dirs())


class Activation(ArenaCase):
    def pointer(self):
        return json.loads((self.pipeline_root / 'current.json').read_text('utf-8'))

    def test_activate_valid_run_writes_pointer_without_previous(self):
        manifest = self.build()
        pipeline.activate(manifest['run_id'], pipeline_root=self.pipeline_root)
        pointer = self.pointer()
        self.assertEqual(manifest['run_id'], pointer['run_id'])
        self.assertIsNone(pointer.get('previous_run_id'))

    def test_activate_records_previous_run(self):
        first = self.build()
        pipeline.activate(first['run_id'], pipeline_root=self.pipeline_root)
        second = self.build('synthetic-arena-round-2')
        pipeline.activate(second['run_id'], pipeline_root=self.pipeline_root)
        pointer = self.pointer()
        self.assertEqual(second['run_id'], pointer['run_id'])
        self.assertEqual(first['run_id'], pointer['previous_run_id'])

    def test_verify_ok_for_untouched_run(self):
        manifest = self.build()
        self.assertTrue(pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)['ok'])

    def test_verify_detects_altered_database_and_activation_is_refused(self):
        manifest = self.build()
        path = self.pipeline_root / 'runs' / manifest['run_id'] / 'arena.sqlite'
        connection = sqlite3.connect(path)
        connection.execute("UPDATE champion_stats SET value = 0.99 WHERE metric = 'pick_rate'")
        connection.commit()
        connection.close()
        self.assertFalse(pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)['ok'])
        with self.assertRaises(Exception):
            pipeline.activate(manifest['run_id'], pipeline_root=self.pipeline_root)
        self.assertFalse((self.pipeline_root / 'current.json').exists())

    def test_verify_detects_run_with_errors(self):
        self.round.manifest['blitz']['status'] = 'partial'
        manifest = self.build()
        self.assertFalse(pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)['ok'])

    def test_refused_activation_keeps_current_pointer(self):
        good = self.build()
        pipeline.activate(good['run_id'], pipeline_root=self.pipeline_root)
        before = (self.pipeline_root / 'current.json').read_bytes()
        self.round.manifest['opgg']['status'] = 'failed'
        bad = self.build('synthetic-arena-round-bad')
        with self.assertRaises(Exception):
            pipeline.activate(bad['run_id'], pipeline_root=self.pipeline_root)
        self.assertEqual(before, (self.pipeline_root / 'current.json').read_bytes())

    def test_activate_unknown_run_is_refused(self):
        self.build()
        for run_id in ('synthetic-does-not-exist', '../intake'):
            with self.subTest(run_id=run_id):
                with self.assertRaises(Exception):
                    pipeline.activate(run_id, pipeline_root=self.pipeline_root)
        self.assertFalse((self.pipeline_root / 'current.json').exists())


# --- Isolamento ---------------------------------------------------------------------------

def tree_snapshot(path):
    """Lista (caminho relativo, tipo, tamanho, mtime_ns) de tudo sob `path`.

    Pastas entram com tamanho None: no NTFS o st_size de pasta muda entre duas
    leituras sem nenhuma escrita (ex.: 0 -> 163840 com o mesmo mtime). A pasta
    continua detectada pela presença, pelo mtime e pelas entradas listadas.
    Arquivos mantêm tamanho e mtime.
    """
    path = Path(path)
    if not path.exists():
        return None
    entries = []
    for p in path.rglob('*'):
        st = p.stat()
        is_dir = p.is_dir()
        entries.append((str(p.relative_to(path)), 'dir' if is_dir else 'file',
                        None if is_dir else st.st_size, st.st_mtime_ns))
    return sorted(entries)


class WritesStayInsideGivenRoots(ArenaCase):
    def test_build_verify_activate_touch_only_pipeline_root(self):
        project = {name: tree_snapshot(ROOT / 'data' / name) for name in ('arena', 'runtime-arena')}
        data_listing = sorted(p.name for p in (ROOT / 'data').iterdir()) if (ROOT / 'data').exists() else None
        base = self.round.write(self.intake_root)
        intake_before = tree_snapshot(base)
        outside = self.tmp / 'outside-synthetic'
        outside.mkdir()
        manifest = pipeline.build(ROUND, intake_root=self.intake_root, pipeline_root=self.pipeline_root,
                              aliases_path=self.aliases_path)
        pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)
        pipeline.activate(manifest['run_id'], pipeline_root=self.pipeline_root)
        self.assertEqual(intake_before, tree_snapshot(base), 'a build não pode escrever na rodada de intake')
        self.assertEqual([], list(outside.iterdir()))
        self.assertEqual({'intake', 'pipeline', 'outside-synthetic'}, {p.name for p in self.tmp.iterdir()})
        self.assertEqual({'runs', 'current.json'}, {p.name for p in self.pipeline_root.iterdir()})
        self.assertEqual([manifest['run_id']], self.run_dirs())
        for name, snap in project.items():
            self.assertEqual(snap, tree_snapshot(ROOT / 'data' / name), f'data/{name} do projeto mudou')
        self.assertEqual(data_listing, sorted(p.name for p in (ROOT / 'data').iterdir())
                         if (ROOT / 'data').exists() else None)


if __name__ == '__main__':
    unittest.main()
