"""Testes de especificação da fase 2 de "Builds de Arena": itens na pesquisa de Arena.

Fonte das expectativas: docs/arena/design.md, seção "Builds de Arena" (subseções "O que já temos
coletado", "Arsenal", "Pipeline e pacote"), mais "Pipeline de pesquisa (fase 2)" e "Runtime
(fase 3)"; CLAUDE.md (IDs namespaced, sem correspondência aproximada, nada somado/promediado
entre fontes, indefinido fica indefinido); pedido do coordenador (10/12/2026).

Tudo sintético: rodadas montadas em pasta temporária a partir da rodada sintética de
tests/test_spec_arena_pipeline.py, com itens sintéticos ("Synthetic ..."). Sem rede, sem tocar
em data/ do projeto.
"""
import gzip
import json
from pathlib import Path
import re
import sqlite3
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

from tools.arena import acquire, pipeline, runtime
from tests.test_spec_arena_acquire import Base as AcquireBase, SyntheticWeb
from tests.test_spec_arena_pipeline import (ROUND, ArenaCase, blitz_champion, opgg_champion,
                                            sweats_page, sweats_row)

SOURCES = ('opgg', 'blitz', 'arenasweats')

# --- Catálogo sintético de itens (OP.GG /api/meta/items) -----------------------------------
# id -> (nome en_US, nome pt_BR). 3089 (Summoner's Rift) tem o mesmo nome de 223089 (Arena) de
# propósito: nem prefixo nem nome podem levar um ao outro.
CATALOG = {
    447113: ('Synthetic Prism A', 'Prisma Sintético A'),
    447114: ('Synthetic Prism B', 'Prisma Sintético B'),
    447199: ('Synthetic Prism Blitz Only', 'Prisma Sintético Só Blitz'),
    443090: ("Synthetic Reaper's Toll", 'Pedágio Sintético'),
    223111: ('Synthetic Treads', 'Botas Sintéticas'),
    223020: ('Synthetic Sorcerer Shoes', 'Sapatos Sintéticos'),
    223153: ('Synthetic Blade', 'Lâmina Sintética'),
    223078: ('Synthetic Trinity', 'Trindade Sintética'),
    223089: ('Synthetic Deathcap', 'Capuz Sintético'),
    3089: ('Synthetic Deathcap', 'Capuz Sintético'),
    3330: ('Synthetic Scarecrow', 'Espantalho Sintético'),
    220007: ('Synthetic Prismatic Item', 'Item Prismático Sintético'),
}


def catalog_payload(locale, catalog=None):
    index = 0 if locale == 'en_US' else 1
    rows = [{'id': gid, 'name': names[index], 'gold': {'total': 2500 + gid % 1000},
             'image_url': f'https://synthetic.invalid/item/{gid}.png'}
            for gid, names in (catalog or CATALOG).items()]
    return {'meta': {'version': '16.24'}, 'data': rows}


# --- OP.GG: listas por campeão (mesma resposta das cartas) ---------------------------------

def opgg_entry(ids, win, play, total_place, first_place, pick_rate):
    return {'ids': list(ids), 'win': win, 'play': play, 'total_place': total_place,
            'first_place': first_place, 'pick_rate': pick_rate}


OPGG_ITEMS = {
    1: {'core_items': [opgg_entry([223153, 223078, 223089], 7, 12, 39, 2, 0.0337),
                       opgg_entry([223078, 223153, 220007], 3, 8, 27, 2, 0.0225)],
        'boots': [opgg_entry([223111], 46, 105, 392, 12, 0.3323),
                  opgg_entry([223020], 29, 81, 325, 7, 0.2563)],
        'prism_items': [opgg_entry([447113], 103, 163, 493, 47, 0.1803),
                        opgg_entry([447114], 83, 126, 376, 35, 0.1394)],
        'last_items': [opgg_entry([223153], 134, 236, 768, 42, 0.0771)],
        'starter_items': []},
    24: {'core_items': [opgg_entry([223078, 223153, 223089], 2, 6, 26, 0, 0.0169)],
         'boots': [opgg_entry([223111], 17, 39, 144, 5, 0.1234)],
         'prism_items': [opgg_entry([447114], 62, 94, 272, 23, 0.1039)],
         'last_items': [opgg_entry([3330], 5, 11, 40, 1, 0.0102)],
         'starter_items': []},
}


# --- Blitz: mapa item -> métricas, sem grupos ----------------------------------------------

def blitz_item(tier, tier_filtered, place, top1, top2, top4, pick, games, duos):
    return {'tier': tier, 'tier_filtered': tier_filtered, 'avg_placement': place, 'top_1_percent': top1,
            'top_2_percent': top2, 'top_4_percent': top4, 'pick_rate': pick, 'num_games': games,
            'num_duos': duos}


BLITZ_ITEMS = {
    1: {'0': blitz_item(1, 1, 4.4, 0.1, 0.2, 0.5, 0.45, 15614, 15614),
        '223153': blitz_item(2, 3, 3.9, 0.15, 0.31, 0.61, 0.31, 900, 880),
        '447113': blitz_item(1, 2, 3.1, 0.22, 0.43, 0.7, 0.14, 500, 490),
        '447199': blitz_item(4, 5, 3.4, 0.09, 0.34, 0.71, 0.0037, 134, 134),
        '3330': blitz_item(5, 5, 4.6, 0.05, 0.12, 0.4, 0.002, 40, 40)},
    24: {'223111': blitz_item(3, 3, 3.5, 0.12, 0.3, 0.6, 0.2, 700, 690),
         '447114': blitz_item(2, 2, 3.2, 0.2, 0.4, 0.68, 0.18, 650, 640)},
}


# --- ArenaSweats: tabela de itens (data-kind) e build recomendada ---------------------------

SWEATS_ITEM_HEAD = ('<thead><tr><th scope="col">Item</th><th scope="col">When</th><th scope="col">Tier</th>'
                    '<th scope="col">Top 3 %</th><th scope="col">Win % (1st)</th><th scope="col">Avg place</th>'
                    '<th scope="col">Pick %</th><th scope="col">Games</th></tr></thead>')
SWEATS_ITEM_LABELS = ('Top 3 %', 'Win % (1st)', 'Avg place', 'Pick %', 'Games')


def sweats_item_row(gid, name, kind, tier=6, label='S+', top3='0.7338', win='0.3563', place='2.536',
                    pick='0.2668', games='4140', when=None):
    """`name` já vem como aparece no HTML (entidades escapadas)."""
    when_cell = (f'<td><span class="cp-when cp-when--{when}" title="synthetic">{when.title()}</span></td>'
                 if when else '<td></td>')
    return (f'<tr data-kind="{kind}" data-pick="item-{gid}">\n'
            f'<th scope="row" data-v="{name}"><a class="cp-namecell" href="/pages/items/x/">'
            f'<img class="j-icon cp-item" src="/static/imgs/items/{gid}.webp" alt="{name}"><span>{name}</span></a></th>\n'
            f'{when_cell}\n'
            f'<td data-v="{tier}" class="is-num"><span class="cp-tier" title="{label} tier">{label}</span></td>\n'
            f'<td data-v="{top3}" class="is-num">x%</td>\n'
            f'<td data-v="{win}" class="is-num">x%</td>\n'
            f'<td data-v="{place}" class="is-num">x</td>\n'
            f'<td data-v="{pick}" class="is-num">x%</td>\n'
            f'<td data-v="{games}" class="is-num cp-dim">x</td>\n</tr>')


def sweats_build(core, prismatic, boots):
    def cell(kind, ids):
        picks = ''.join(f'<span class="cp-glance__pick" data-jump="item-{i}" ><span class="j-sr-only">x</span></span>'
                        for i in ids)
        return (f'<a class="cp-glance__cell cp-glance__cell--{kind}" href="#{kind}">'
                f'<span class="cp-glance__picks">{picks}</span>\n</a>')
    augments = ('<a class="cp-glance__cell cp-glance__cell--augments" href="#augments">'
                '<span class="cp-glance__pick" data-jump="augment-11">Blade Waltz</span></a>')
    return ('<section class="j-panel cp-glance" id="build" aria-labelledby="build-title">'
            '<h2 class="cp-glance__title" id="build-title">Synthetic Recommended Build</h2>'
            f'<div class="cp-glance__cells">{augments}{cell("core", core)}{cell("prismatic", prismatic)}'
            f'{cell("boots", boots)}</div></section>')


def sweats_items_section(rows):
    return ('<section class="j-panel" id="items"><table class="cp-table cp-table--list" id="item-list">'
            f'{SWEATS_ITEM_HEAD}<tbody>{"".join(rows)}</tbody></table></section>')


def sweats_boots_tiles(ids):
    tiles = ''.join(f'<li class="cp-tile cp-card" data-pick="item-{i}"><span>x</span></li>' for i in ids)
    return f'<section class="j-panel cp-boots" id="boots"><ol class="cp-tiles">{tiles}</ol></section>'


def sweats_champion_page(augment_rows, item_rows, build, boots_tiles=()):
    extra = build + sweats_items_section(item_rows) + sweats_boots_tiles(boots_tiles)
    return sweats_page(augment_rows).replace('</body>', extra + '</body>')


def annie_item_rows():
    return [sweats_item_row(447113, 'Synthetic Prism A', 'prismatic', when='early'),
            sweats_item_row(443090, 'Synthetic Reaper&#39;s Toll', 'prismatic', tier=5, label='S',
                            top3='0.6851', win='0.2948', place='2.7426', pick='0.2051', games='3182', when='late'),
            sweats_item_row(223153, 'Synthetic Blade', 'legendary', tier=4, label='A', top3='0.63',
                            win='0.21', place='3.1', pick='0.39', games='9000'),
            sweats_item_row(223111, 'Synthetic Treads', 'boots', tier=3, label='B', top3='0.62',
                            win='0.2', place='3.3', pick='0.3', games='7000')]


def jax_item_rows(boots_kind='boots'):
    return [sweats_item_row(447114, 'Synthetic Prism B', 'prismatic', tier=5, label='S', top3='0.67',
                            win='0.29', place='2.8', pick='0.11', games='1500'),
            sweats_item_row(223153, 'Synthetic Blade', 'legendary', tier=4, label='A', top3='0.6',
                            win='0.2', place='3.2', pick='0.35', games='5000'),
            sweats_item_row(223020, 'Synthetic Sorcerer Shoes', boots_kind, tier=2, label='C',
                            top3='0.55', win='0.15', place='3.6', pick='0.2', games='800')]


def add_items(round_, catalog=True):
    """Acrescenta à rodada sintética das cartas os itens de cada fonte (+ catálogo, se pedido)."""
    files = round_.files
    if catalog:
        for locale in ('en_US', 'pt_BR'):
            files[f'opgg/meta-items-{locale}.json'] = catalog_payload(locale)
    for cid, lists in OPGG_ITEMS.items():
        files[f'opgg/champion-{cid}-16.23.json']['data'].update(json.loads(json.dumps(lists)))
    for cid, items in BLITZ_ITEMS.items():
        files[f'blitz/champion-{cid}.json']['data'][0]['data']['items'] = json.loads(json.dumps(items))
    files['arenasweats/champion-annie.html'] = sweats_champion_page(
        [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon')], annie_item_rows(),
        sweats_build([223153, 223078], [447113, 443090], [223111]), boots_tiles=[223111])
    files['arenasweats/champion-jax.html'] = sweats_champion_page(
        [sweats_row(11, 'Blade Waltz')], jax_item_rows(),
        sweats_build([223153], [447114], [223020]), boots_tiles=[223020])


def walk(value):
    """Todos os dicts aninhados de um JSON (para achar campos sem fixar a estrutura exata)."""
    if isinstance(value, dict):
        yield value
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)


def numbers(value):
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [value]
    if isinstance(value, dict):
        return [n for v in value.values() for n in numbers(v)]
    if isinstance(value, list):
        return [n for v in value for n in numbers(v)]
    return []


CARD_TABLES = {
    'champions': 'SELECT * FROM champions ORDER BY 1',
    'augments': 'SELECT * FROM augments ORDER BY 1',
    'champion_stats': 'SELECT source, champion_id, metric, value, unit, scope_key FROM champion_stats ORDER BY 1,2,3,6',
    'augment_stats': 'SELECT source, champion_id, augment_id, metric, value, unit, scope_key FROM augment_stats '
                     'ORDER BY 1,2,3,4,7',
}


class ItemCase(ArenaCase):
    catalog = True

    def setUp(self):
        super().setUp()
        add_items(self.round, catalog=self.catalog)

    def build_in(self, name, pipeline_root):
        """Mesma rodada (mesmo nome) numa raiz de intake e de pesquisa próprias."""
        intake_root = Path(pipeline_root).with_name(Path(pipeline_root).name + '-intake')
        self.round.write(intake_root, name)
        return pipeline.build(name, intake_root=intake_root, pipeline_root=pipeline_root,
                              aliases_path=self.aliases_path)

    def db_at(self, pipeline_root, manifest):
        path = Path(pipeline_root) / 'runs' / manifest['run_id'] / 'arena.sqlite'
        connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        self.addCleanup(connection.close)
        return connection

    # --- consultas -------------------------------------------------------------------------
    def entries(self, connection, source, champion, list_name):
        """[(posição, [itens na ordem dos slots], {métrica: valor})] de uma lista publicada."""
        out = []
        for entry_id, position in connection.execute(
                'SELECT entry_id, position FROM item_entries WHERE source = ? AND champion_id = ? AND list = ?',
                (source, champion, list_name)):
            items = [i for (i,) in connection.execute(
                'SELECT item_id FROM item_entry_items WHERE entry_id = ? ORDER BY slot', (entry_id,))]
            stats = dict(connection.execute('SELECT metric, value FROM item_stats WHERE entry_id = ?', (entry_id,)))
            out.append((position, items, stats))
        return sorted(out, key=lambda e: (e[0] is None, e[0] or 0, e[1]))

    def entry_items(self, connection, source=None):
        sql = 'SELECT DISTINCT i.item_id FROM item_entry_items i JOIN item_entries e USING (entry_id)'
        if source:
            return {r for (r,) in connection.execute(sql + ' WHERE e.source = ?', (source,))}
        return {r for (r,) in connection.execute(sql)}

    def groups(self, connection):
        return {r[0]: r[1:] for r in connection.execute(
            'SELECT item_id, opgg_group, arenasweats_group, item_group FROM items')}

    def item_identities(self, connection):
        return list(connection.execute(
            "SELECT source, external_id, external_name, canonical_id, status FROM identities WHERE kind = 'item'"))

    def card_tables(self, connection):
        return {name: list(connection.execute(sql)) for name, sql in CARD_TABLES.items()}

    def item_counts(self, connection):
        return {t: connection.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
                for t in ('items', 'item_entries', 'item_entry_items', 'item_stats', 'item_scopes')}

    def warnings_named(self, manifest, needle):
        return [c for c in manifest['checks'] if c['level'] == 'warning' and needle in c.get('check', '')]


# =========================================================================================
# Coleta: catálogo de itens da OP.GG em en_US e pt_BR
# =========================================================================================

class AcquireRequestsOpggItemCatalogInBothLocales(AcquireBase):
    # design.md "Pipeline e pacote": /api/meta/items?hl=en_US|pt_BR, coletado na pesquisa
    def web(self):
        web = SyntheticWeb()

        def items(url):
            locale = parse_qs(urlparse(url).query)['hl'][0]
            return json.dumps(catalog_payload(locale)).encode('utf-8')
        web.override(lambda url: urlparse(url).hostname == 'lol-api-champion.op.gg'
                     and urlparse(url).path.endswith('/meta/items'), items)
        return web

    def item_calls(self, web):
        return [u for u in web.calls if urlparse(u).hostname == 'lol-api-champion.op.gg'
                and urlparse(u).path == '/api/meta/items']

    def test_item_catalog_is_requested_once_per_locale(self):
        web = self.web()
        self.run_round(web, sources=('opgg',))
        locales = sorted(parse_qs(urlparse(u).query).get('hl', [None])[0] for u in self.item_calls(web))
        self.assertEqual(['en_US', 'pt_BR'], locales)

    def test_item_catalog_is_stored_as_meta_items_per_locale_byte_for_byte(self):
        web = self.web()
        self.run_round(web, sources=('opgg',))
        raw = self.root / 'synthetic-round' / 'raw' / 'opgg'
        for locale in ('en_US', 'pt_BR'):
            with self.subTest(locale=locale):
                body = raw / f'meta-items-{locale}.json.gz'
                self.assertTrue(body.is_file(), f'faltou opgg/meta-items-{locale}.json')
                self.assertEqual(json.dumps(catalog_payload(locale)).encode('utf-8'),
                                 gzip.decompress(body.read_bytes()))
                self.assertTrue((raw / f'meta-items-{locale}.json.meta.json').is_file(), 'recibo do catálogo')

    def test_item_catalog_comes_from_opgg_not_from_local_client(self):
        # o cliente local não existe no CI; nenhuma rota fora das três fontes
        web = self.web()
        self.run_round(web, sources=('opgg',))
        self.assertEqual(set(), {urlparse(u).hostname for u in web.calls} - set(acquire.HOSTS))


class ItemCatalogFailureDoesNotStopOpgg(AcquireBase):
    # Decisão do coordenador (10/12/2026): 404/5xx/rede em /meta/items não derruba a OP.GG
    # (complete se o resto der certo) e fica em report['opgg']['item_catalog_errors'];
    # bloqueio (401/403/429) em /meta/items para a OP.GG inteira (blocked).
    @staticmethod
    def is_items(url):
        return urlparse(url).hostname == 'lol-api-champion.op.gg' and urlparse(url).path.endswith('/meta/items')

    def run_with(self, response, locale=None):
        web = SyntheticWeb()
        predicate = (self.is_items if locale is None else
                     lambda url: self.is_items(url) and parse_qs(urlparse(url).query).get('hl') == [locale])
        web.override(predicate, response)
        self.run_round(web)
        return self.manifest()

    def test_not_found_or_server_error_or_network_keeps_opgg_complete(self):
        from urllib.error import URLError
        for label, response in (('404', 404), ('500', 500), ('503', 503),
                                ('network', URLError('synthetic network down'))):
            with self.subTest(case=label):
                self.tearDown()
                self.setUp()
                manifest = self.run_with(response)
                self.assertEqual('complete', manifest['opgg']['status'], manifest['opgg'])
                self.assertTrue(manifest['opgg'].get('item_catalog_errors'), manifest['opgg'])
                # o catálogo de campeões continua servindo a Blitz
                self.assertEqual('complete', manifest['blitz']['status'], manifest['blitz'])

    def test_failure_in_one_locale_is_recorded_and_opgg_continues(self):
        manifest = self.run_with(404, locale='pt_BR')
        self.assertEqual('complete', manifest['opgg']['status'])
        self.assertTrue(manifest['opgg'].get('item_catalog_errors'))

    def test_successful_catalog_records_no_item_catalog_errors(self):
        self.run_round(SyntheticWeb())
        self.assertFalse(self.manifest()['opgg'].get('item_catalog_errors'))

    def test_block_on_item_catalog_stops_opgg(self):
        for code in (401, 403, 429):
            with self.subTest(code=code):
                self.tearDown()
                self.setUp()
                manifest = self.run_with(code)
                self.assertEqual('blocked', manifest['opgg']['status'], manifest['opgg'])


class ItemCatalogInOnlyOneLanguageMeansNoCatalog(ItemCase):
    def test_single_locale_catalog_gives_run_without_items_and_cards_ok(self):
        del self.round.files['opgg/meta-items-pt_BR.json']
        manifest = self.build()
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])
        self.assertTrue(self.warnings_named(manifest, 'items_read'), manifest['checks'])
        self.assertEqual({'items': 0, 'item_entries': 0, 'item_entry_items': 0, 'item_stats': 0, 'item_scopes': 0},
                         self.item_counts(self.db(manifest)))
        self.assertGreater(self.db(manifest).execute('SELECT count(*) FROM augment_stats').fetchone()[0], 0)

    def test_only_pt_br_also_means_no_catalog(self):
        del self.round.files['opgg/meta-items-en_US.json']
        manifest = self.build()
        self.assertTrue(manifest['ok'])
        self.assertTrue(self.warnings_named(manifest, 'items_read'))
        self.assertEqual(0, self.item_counts(self.db(manifest))['items'])


class ArenaSweatsNameCaseIsTheSameName(ItemCase):
    # Decisão do coordenador: diferença só de maiúsculas/minúsculas é o mesmo nome
    # (ex. real: "Blade of The Ruined King" x "Blade of the Ruined King").
    def test_case_only_difference_keeps_catalog_id(self):
        rows = annie_item_rows()
        rows[2] = sweats_item_row(223153, 'SYNTHETIC blade', 'legendary', tier=4, label='A')
        self.round.files['arenasweats/champion-annie.html'] = sweats_champion_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon')], rows,
            sweats_build([223153, 223078], [447113, 443090], [223111]))
        manifest = self.build()
        connection = self.db(manifest)
        legendary = self.entries(connection, 'arenasweats', 'champion:game:1', 'item-list:legendary')
        self.assertEqual([['item:game:223153']], [i for _, i, _ in legendary])
        self.assertNotIn('item:arenasweats:223153', self.entry_items(connection))
        self.assertEqual([], self.item_identities(connection))


# =========================================================================================
# Pesquisa: rodada limpa com itens
# =========================================================================================

class CleanItemRound(ItemCase):
    def test_round_with_items_builds_ok_with_schema_3(self):
        manifest = self.build()
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])
        self.assertEqual(3, manifest['schema_version'])

    def test_complete_round_with_items_has_no_warnings(self):
        # catálogo presente, itens de todos nas três fontes, sem conflito nem ID fora do catálogo
        manifest = self.build()
        self.assertEqual([], [c for c in manifest['checks'] if c['level'] == 'warning'])

    def test_items_are_read_without_items_read_warning(self):
        manifest = self.build()
        self.assertEqual([], self.warnings_named(manifest, 'items_read'))
        counts = self.item_counts(self.db(manifest))
        for table in ('items', 'item_entries', 'item_entry_items', 'item_stats'):
            self.assertGreater(counts[table], 0, table)

    def test_full_coverage_has_no_item_coverage_warning(self):
        # as três fontes publicam itens para Annie e Jax
        manifest = self.build()
        self.assertEqual([], self.warnings_named(manifest, 'item_coverage'))

    def test_item_names_come_from_catalog_in_both_languages(self):
        manifest = self.build()
        names = {r[0]: r[1:] for r in self.db(manifest).execute('SELECT item_id, name_en, name_pt FROM items')}
        self.assertEqual(('Synthetic Prism A', 'Prisma Sintético A'), names['item:game:447113'])
        self.assertEqual(('Synthetic Blade', 'Lâmina Sintética'), names['item:game:223153'])

    def test_item_entries_use_canonical_champion_ids(self):
        manifest = self.build()
        champions = {c for (c,) in self.db(manifest).execute('SELECT DISTINCT champion_id FROM item_entries')}
        self.assertEqual({'champion:game:1', 'champion:game:24'}, champions)


class MissingSourceItemsIsACoverageWarning(ItemCase):
    def test_blitz_champion_without_items_warns_item_coverage_blitz(self):
        # design.md: "A cobertura por fonte é um aviso do build (item_coverage:<fonte>)"
        self.round.files['blitz/champion-24.json']['data'][0]['data']['items'] = {}
        manifest = self.build()
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])
        self.assertTrue(self.warnings_named(manifest, 'item_coverage:blitz'))
        self.assertEqual([], self.warnings_named(manifest, 'item_coverage:opgg'))


# =========================================================================================
# Identidade: ID exato publicado; fora do catálogo -> item:<fonte>:<id>; nunca por prefixo
# =========================================================================================

class ItemIdentityKeepsPublishedId(ItemCase):
    def test_catalogued_ids_are_item_game_with_exact_id(self):
        manifest = self.build()
        core = self.entries(self.db(manifest), 'opgg', 'champion:game:1', 'core_items')
        self.assertEqual(['item:game:223153', 'item:game:223078', 'item:game:223089'], core[0][1])

    def test_arena_id_is_never_mapped_to_summoners_rift_id_by_prefix_or_name(self):
        # catálogo tem 3089 com o mesmo nome de 223089; nenhuma fonte publica 3089
        manifest = self.build()
        connection = self.db(manifest)
        self.assertNotIn('item:game:3089', self.entry_items(connection))
        self.assertNotIn('item:game:3089', self.groups(connection))
        self.assertIn('item:game:223089', self.entry_items(connection, 'opgg'))

    def test_four_digit_id_stays_as_published(self):
        # design.md: IDs de 4 dígitos ficam com o mesmo ID
        manifest = self.build()
        connection = self.db(manifest)
        self.assertIn('item:game:3330', self.entry_items(connection, 'opgg'))
        self.assertIn('item:game:3330', self.entry_items(connection, 'blitz'))

    def test_html_escaped_english_name_still_confirms_the_id(self):
        # "Synthetic Reaper&#39;s Toll" na página = "Synthetic Reaper's Toll" no catálogo
        manifest = self.build()
        connection = self.db(manifest)
        self.assertIn('item:game:443090', self.entry_items(connection, 'arenasweats'))
        self.assertNotIn('443090', [r[1] for r in self.item_identities(connection)])

    def test_clean_round_has_no_item_identities(self):
        manifest = self.build()
        self.assertEqual([], self.item_identities(self.db(manifest)))


class ItemOutsideCatalogIsNamespacedBySource(ItemCase):
    def setUp(self):
        super().setUp()
        # 223089 sai do catálogo (3089 continua): a OP.GG publica 223089 no núcleo
        for locale in ('en_US', 'pt_BR'):
            self.round.files[f'opgg/meta-items-{locale}.json'] = catalog_payload(
                locale, {k: v for k, v in CATALOG.items() if k != 223089})
        self.round.files['blitz/champion-1.json']['data'][0]['data']['items']['999902'] = \
            blitz_item(3, 3, 4.0, 0.1, 0.2, 0.5, 0.01, 50, 50)
        self.round.files['arenasweats/champion-annie.html'] = sweats_champion_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon')],
            annie_item_rows() + [sweats_item_row(999903, 'Synthetic Unknown Item', 'legendary')],
            sweats_build([223153, 223078], [447113, 443090], [223111]))

    def test_opgg_core_keeps_slot_with_source_namespaced_id(self):
        manifest = self.build()
        core = self.entries(self.db(manifest), 'opgg', 'champion:game:1', 'core_items')
        self.assertEqual(['item:game:223153', 'item:game:223078', 'item:opgg:223089'], core[0][1])

    def test_prefix_match_never_happens(self):
        # 223089 fora do catálogo não vira 3089 (nem 223089 canônico)
        manifest = self.build()
        ids = self.entry_items(self.db(manifest))
        self.assertNotIn('item:game:3089', ids)
        self.assertNotIn('item:game:223089', ids)

    def test_each_source_namespaces_with_its_own_name(self):
        manifest = self.build()
        connection = self.db(manifest)
        self.assertIn('item:blitz:999902', self.entry_items(connection, 'blitz'))
        self.assertIn('item:arenasweats:999903', self.entry_items(connection, 'arenasweats'))
        self.assertNotIn('item:game:999902', self.entry_items(connection))
        self.assertNotIn('item:game:999903', self.entry_items(connection))

    def test_identities_record_not_in_catalog(self):
        manifest = self.build()
        rows = {(r[0], r[1]): r for r in self.item_identities(self.db(manifest))}
        for source, gid in (('opgg', '223089'), ('blitz', '999902'), ('arenasweats', '999903')):
            with self.subTest(source=source):
                self.assertIn((source, gid), rows)
                self.assertEqual(f'item:{source}:{gid}', rows[source, gid][3])
                self.assertEqual('not_in_catalog', rows[source, gid][4])

    def test_every_source_namespaced_item_is_in_identities(self):
        manifest = self.build()
        connection = self.db(manifest)
        reported = {r[3] for r in self.item_identities(connection)}
        namespaced = {i for i in self.groups(connection) if not i.startswith('item:game:')}
        self.assertTrue(namespaced)
        self.assertEqual(set(), namespaced - reported)

    def test_outside_catalog_does_not_block_cards(self):
        manifest = self.build()
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])


class ArenaSweatsNameMismatchIsNamespaced(ItemCase):
    def setUp(self):
        super().setUp()
        rows = annie_item_rows()
        rows[0] = sweats_item_row(447113, 'Synthetic Prism A Remix', 'prismatic', when='early')
        self.round.files['arenasweats/champion-annie.html'] = sweats_champion_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon')], rows,
            sweats_build([223153, 223078], [447113, 443090], [223111]))

    def test_mismatched_item_row_uses_arenasweats_namespace(self):
        manifest = self.build()
        prismatic = self.entries(self.db(manifest), 'arenasweats', 'champion:game:1', 'item-list:prismatic')
        listed = [items[0] for _, items, _ in prismatic]
        self.assertIn('item:arenasweats:447113', listed)
        self.assertNotIn('item:game:447113', listed)

    def test_identity_records_name_mismatch(self):
        manifest = self.build()
        rows = [r for r in self.item_identities(self.db(manifest)) if r[0] == 'arenasweats' and r[1] == '447113']
        self.assertEqual(1, len(rows), rows)
        self.assertEqual('item:arenasweats:447113', rows[0][3])
        self.assertEqual('name_mismatch', rows[0][4])
        self.assertIn('Synthetic Prism A Remix', rows[0][2] or '')

    def test_other_sources_keep_the_catalog_id(self):
        # o nome do ArenaSweats só confere o ID dele; OP.GG continua item:game:447113
        manifest = self.build()
        self.assertIn('item:game:447113', self.entry_items(self.db(manifest), 'opgg'))


# =========================================================================================
# Grupo do item: só o que OP.GG (prism_items/boots) e ArenaSweats (data-kind) publicam
# =========================================================================================

class ItemGroupsComeOnlyFromWhatSourcesPublish(ItemCase):
    # Esperado à mão, pela regra:
    #  447113 OP.GG prism + AS prismatic -> prismatic | 447114 idem
    #  443090 só AS prismatic -> prismatic            | 223111 OP.GG boots + AS boots -> boots
    #  223020 OP.GG boots + AS boots -> boots         | 223153 só AS legendary -> legendary
    #  223078 só em núcleo OP.GG e build AS -> unattested
    #  223089, 220007 (genérico) só em núcleo -> unattested
    #  447199 e 3330 só Blitz (+3330 em last_items) -> unattested (Blitz não atesta; nunca por faixa de ID)
    EXPECTED = {
        'item:game:447113': 'prismatic', 'item:game:447114': 'prismatic', 'item:game:443090': 'prismatic',
        'item:game:223111': 'boots', 'item:game:223020': 'boots', 'item:game:223153': 'legendary',
        'item:game:223078': 'unattested', 'item:game:223089': 'unattested', 'item:game:220007': 'unattested',
        'item:game:447199': 'unattested', 'item:game:3330': 'unattested',
    }

    def test_final_group_per_item(self):
        manifest = self.build()
        groups = self.groups(self.db(manifest))
        self.assertEqual(self.EXPECTED, {k: v[2] for k, v in groups.items()})

    def test_attesting_columns_record_who_said_what(self):
        manifest = self.build()
        groups = self.groups(self.db(manifest))
        self.assertEqual(('prismatic', 'prismatic'), groups['item:game:447113'][:2])
        self.assertEqual(('boots', 'boots'), groups['item:game:223111'][:2])
        self.assertEqual((None, 'legendary'), groups['item:game:223153'][:2])
        self.assertEqual((None, 'prismatic'), groups['item:game:443090'][:2])
        self.assertEqual((None, None), groups['item:game:447199'][:2])

    def test_blitz_alone_never_attests_even_in_prismatic_id_range(self):
        manifest = self.build()
        self.assertEqual('unattested', self.groups(self.db(manifest))['item:game:447199'][2])

    def test_blitz_items_use_group_attested_by_others(self):
        # 447113 está na Blitz e é prismático na OP.GG e no ArenaSweats
        manifest = self.build()
        self.assertEqual('prismatic', self.groups(self.db(manifest))['item:game:447113'][2])

    def test_membership_in_combinations_or_recommended_build_does_not_attest(self):
        manifest = self.build()
        self.assertEqual('unattested', self.groups(self.db(manifest))['item:game:223078'][2])


class ContradictingSourcesGiveConflict(ItemCase):
    def test_boots_in_opgg_and_legendary_in_arenasweats_is_conflict(self):
        self.round.files['arenasweats/champion-jax.html'] = sweats_champion_page(
            [sweats_row(11, 'Blade Waltz')], jax_item_rows(boots_kind='legendary'),
            sweats_build([223153], [447114], [223020]))
        manifest = self.build()
        groups = self.groups(self.db(manifest))
        self.assertEqual(('boots', 'legendary', 'conflict'), groups['item:game:223020'])
        # o resto não é contaminado
        self.assertEqual('boots', groups['item:game:223111'][2])

    def test_conflict_does_not_block_cards(self):
        self.round.files['arenasweats/champion-jax.html'] = sweats_champion_page(
            [sweats_row(11, 'Blade Waltz')], jax_item_rows(boots_kind='prismatic'),
            sweats_build([223153], [447114], [223020]))
        manifest = self.build()
        self.assertEqual('conflict', self.groups(self.db(manifest))['item:game:223020'][2])
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])


# =========================================================================================
# Item "0" da Blitz: excluído, com a exclusão registrada num check
# =========================================================================================

class BlitzEmptyItemZero(ItemCase):
    def zero_checks(self, manifest):
        return [c for c in manifest['checks'] if re.search(r'item[ _]?0\b', json.dumps(c))]

    def test_item_zero_never_enters_the_run(self):
        manifest = self.build()
        connection = self.db(manifest)
        everything = set(self.groups(connection)) | self.entry_items(connection)
        self.assertEqual(set(), {i for i in everything if i.endswith(':0')})
        self.assertNotIn('0', [r[1] for r in self.item_identities(connection)])

    def test_exclusion_is_recorded_with_champion_count(self):
        # só Annie publica o item 0 -> 1 campeão (Jax não)
        manifest = self.build()
        found = self.zero_checks(manifest)
        self.assertTrue(found, 'exclusão do item 0 deveria estar num check')
        self.assertTrue(any(1 in numbers(c.get('detail')) for c in found), found)
        self.assertFalse([c for c in found if c['level'] == 'error'])

    def test_count_follows_the_data(self):
        # item 0 nos dois campeões -> 2
        self.round.files['blitz/champion-24.json']['data'][0]['data']['items']['0'] = \
            blitz_item(1, 1, 4.4, 0.1, 0.2, 0.5, 0.45, 100, 100)
        manifest = self.build()
        self.assertTrue(any(2 in numbers(c.get('detail')) for c in self.zero_checks(manifest)),
                        self.zero_checks(manifest))


# =========================================================================================
# Combinações, ordem/posição da fonte, tamanhos e rótulos no recorte, ausência = não listado
# =========================================================================================

class CombinationsKeepSourceOrderAndPosition(ItemCase):
    def test_opgg_core_combinations_keep_order_and_position(self):
        manifest = self.build()
        core = self.entries(self.db(manifest), 'opgg', 'champion:game:1', 'core_items')
        self.assertEqual([1, 2], [p for p, _, _ in core])
        self.assertEqual(['item:game:223153', 'item:game:223078', 'item:game:223089'], core[0][1])
        # mesmos dois primeiros itens em outra ordem = outra combinação, ordem preservada
        self.assertEqual(['item:game:223078', 'item:game:223153', 'item:game:220007'], core[1][1])

    def test_opgg_core_metrics_as_published(self):
        manifest = self.build()
        core = self.entries(self.db(manifest), 'opgg', 'champion:game:1', 'core_items')
        self.assertEqual({'win': 7, 'play': 12, 'total_place': 39, 'first_place': 2, 'pick_rate': 0.0337},
                         core[0][2])

    def test_opgg_single_lists_keep_position(self):
        manifest = self.build()
        connection = self.db(manifest)
        boots = self.entries(connection, 'opgg', 'champion:game:1', 'boots')
        self.assertEqual([(1, ['item:game:223111']), (2, ['item:game:223020'])], [(p, i) for p, i, _ in boots])
        prism = self.entries(connection, 'opgg', 'champion:game:1', 'prism_items')
        self.assertEqual([(1, ['item:game:447113']), (2, ['item:game:447114'])], [(p, i) for p, i, _ in prism])

    def test_arenasweats_recommended_build_keeps_cell_order(self):
        manifest = self.build()
        connection = self.db(manifest)
        expected = {'recommended:core': [(1, ['item:game:223153']), (2, ['item:game:223078'])],
                    'recommended:prismatic': [(1, ['item:game:447113']), (2, ['item:game:443090'])],
                    'recommended:boots': [(1, ['item:game:223111'])]}
        for list_name, rows in expected.items():
            with self.subTest(list=list_name):
                got = self.entries(connection, 'arenasweats', 'champion:game:1', list_name)
                self.assertEqual(rows, [(p, i) for p, i, _ in got])

    def test_recommended_build_ignores_augment_picks(self):
        manifest = self.build()
        lists = {r for (r,) in self.db(manifest).execute(
            "SELECT DISTINCT list FROM item_entries WHERE source = 'arenasweats'")}
        self.assertFalse({l for l in lists if 'augment' in l}, lists)

    def test_arenasweats_item_list_by_published_kind_in_page_order(self):
        manifest = self.build()
        prism = self.entries(self.db(manifest), 'arenasweats', 'champion:game:1', 'item-list:prismatic')
        order = [items[0] for _, items, _ in prism]
        self.assertEqual(['item:game:447113', 'item:game:443090'], order)
        self.assertLess(prism[0][0], prism[1][0])

    def test_arenasweats_item_rows_are_not_duplicated_by_other_sections(self):
        # boots aparecem também em tiles (#boots) e na build: a tabela tem uma linha por item
        manifest = self.build()
        boots = self.entries(self.db(manifest), 'arenasweats', 'champion:game:1', 'item-list:boots')
        self.assertEqual([['item:game:223111']], [i for _, i, _ in boots])

    def test_absent_item_is_not_listed_not_zero(self):
        # Jax na OP.GG: 1 núcleo, 1 bota, 1 prismático, 1 último -> 4 entradas, nenhuma de 447113
        manifest = self.build()
        connection = self.db(manifest)
        jax = []
        for list_name in ('core_items', 'boots', 'prism_items', 'last_items', 'starter_items'):
            jax += self.entries(connection, 'opgg', 'champion:game:24', list_name)
        self.assertEqual(4, len(jax))
        self.assertFalse([e for e in jax if 'item:game:447113' in e[1]])

    def test_empty_published_list_creates_no_entries(self):
        manifest = self.build()
        self.assertEqual([], self.entries(self.db(manifest), 'opgg', 'champion:game:1', 'starter_items'))


class ItemScopesRecordListSizesAndLabels(ItemCase):
    def item_scope_details(self, connection, source):
        return [json.loads(d) for (d,) in connection.execute(
            'SELECT i.details FROM item_scopes i JOIN scopes s USING (scope_key) WHERE s.source = ?', (source,))]

    def test_every_item_entry_scope_is_an_existing_scope_of_same_source(self):
        manifest = self.build()
        connection = self.db(manifest)
        scopes = dict(connection.execute('SELECT scope_key, source FROM scopes'))
        for source, key in connection.execute('SELECT source, scope_key FROM item_entries'):
            self.assertEqual(source, scopes.get(key))

    def test_opgg_list_sizes_per_scope(self):
        # Annie: núcleo 2, botas 2, prismáticos 2, últimos 1, iniciais 0; Jax: 1, 1, 1, 1, 0
        manifest = self.build()
        found = []
        for details in self.item_scope_details(self.db(manifest), 'opgg'):
            for d in walk(details):
                if 'core_items' in d:
                    found.append({k: d.get(k) for k in ('core_items', 'boots', 'prism_items', 'last_items',
                                                         'starter_items')})
        self.assertIn({'core_items': 2, 'boots': 2, 'prism_items': 2, 'last_items': 1, 'starter_items': 0}, found)
        self.assertIn({'core_items': 1, 'boots': 1, 'prism_items': 1, 'last_items': 1, 'starter_items': 0}, found)

    def test_arenasweats_original_labels_per_scope(self):
        manifest = self.build()
        details = self.item_scope_details(self.db(manifest), 'arenasweats')
        self.assertEqual(2, len(details), 'um recorte de itens por página (Annie e Jax)')
        for d in details:
            text = json.dumps(d, ensure_ascii=False)
            for label in SWEATS_ITEM_LABELS:
                self.assertIn(json.dumps(label, ensure_ascii=False)[1:-1], text)

    def test_item_information_stays_out_of_scopes_table(self):
        # mesma rodada sem catálogo de itens (sem itens) -> tabela scopes idêntica
        with_items = self.build()
        for locale in ('en_US', 'pt_BR'):
            del self.round.files[f'opgg/meta-items-{locale}.json']
        other_root = self.tmp / 'pipeline-no-items'
        without = self.build_in(ROUND, other_root)
        sql = 'SELECT scope_key, source, patch, details FROM scopes ORDER BY scope_key'
        self.assertEqual(list(self.db_at(other_root, without).execute(sql)),
                         list(self.db(with_items).execute(sql)))


# =========================================================================================
# Nada somado ou promediado entre fontes; métricas como publicadas
# =========================================================================================

class ItemMetricsAsPublishedPerSource(ItemCase):
    def test_opgg_single_item_metrics_exact(self):
        manifest = self.build()
        last = self.entries(self.db(manifest), 'opgg', 'champion:game:1', 'last_items')
        self.assertEqual([(1, ['item:game:223153'],
                           {'win': 134, 'play': 236, 'total_place': 768, 'first_place': 42, 'pick_rate': 0.0771})],
                         last)

    def test_opgg_nothing_derived_from_win_or_total_place(self):
        manifest = self.build()
        metrics = {m for (m,) in self.db(manifest).execute(
            "SELECT DISTINCT s.metric FROM item_stats s JOIN item_entries e USING (entry_id) WHERE e.source = 'opgg'")}
        self.assertEqual(set(), metrics - {'win', 'play', 'total_place', 'first_place', 'pick_rate'})

    def test_blitz_metrics_exact_including_tier_and_tier_filtered(self):
        manifest = self.build()
        rows = self.entries(self.db(manifest), 'blitz', 'champion:game:1', 'items')
        by_item = {items[0]: stats for _, items, stats in rows}
        self.assertEqual(BLITZ_ITEMS[1]['223153'], by_item['item:game:223153'])
        self.assertEqual(BLITZ_ITEMS[1]['447113'], by_item['item:game:447113'])

    def test_blitz_has_one_entry_per_published_item_except_zero(self):
        # Annie: 5 itens publicados, menos o 0 -> 4 entradas
        manifest = self.build()
        rows = self.entries(self.db(manifest), 'blitz', 'champion:game:1', 'items')
        self.assertEqual(4, len(rows))

    def test_arenasweats_values_as_published(self):
        manifest = self.build()
        prism = self.entries(self.db(manifest), 'arenasweats', 'champion:game:1', 'item-list:prismatic')
        values = set(prism[0][2].values())
        for v in (0.7338, 0.3563, 2.536, 0.2668, 4140):
            self.assertIn(v, values)

    def test_arenasweats_tier_label_as_published(self):
        manifest = self.build()
        prism = self.entries(self.db(manifest), 'arenasweats', 'champion:game:1', 'item-list:prismatic')
        self.assertIn('S+', prism[0][2].values())

    def test_no_entry_mixes_sources_and_no_cross_source_value(self):
        # 223153 em Annie: pick OP.GG 0,0771; Blitz 0,31; AS 0,39. Média/soma nunca aparecem.
        manifest = self.build()
        connection = self.db(manifest)
        sources = {s for (s,) in connection.execute('SELECT DISTINCT source FROM item_entries')}
        self.assertEqual(set(SOURCES), sources)
        values = {v for (v,) in connection.execute('SELECT value FROM item_stats')}
        for combined in (round((0.0771 + 0.31) / 2, 6), round(0.0771 + 0.31, 6), round((0.0771 + 0.31 + 0.39) / 3, 6),
                         round(0.0771 + 0.31 + 0.39, 6)):
            self.assertFalse({v for v in values if isinstance(v, float) and abs(v - combined) < 1e-9}, combined)
        # nenhuma entrada com o mesmo item de duas fontes
        mixed = list(connection.execute(
            'SELECT entry_id FROM item_entries GROUP BY entry_id HAVING count(DISTINCT source) > 1'))
        self.assertEqual([], mixed)


# =========================================================================================
# Falha nos itens: run sem itens, aviso items_read, cartas iguais e ok
# =========================================================================================

class ItemReadFailureKeepsCards(ItemCase):
    def baseline_cards(self):
        """Cartas da mesma rodada sem nenhuma alteração de itens (outra raiz)."""
        root = self.tmp / 'pipeline-baseline'
        manifest = self.build_in(ROUND, root)
        return self.card_tables(self.db_at(root, manifest))

    def assert_cards_ok_without_items(self, manifest, baseline):
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])
        self.assertTrue(self.warnings_named(manifest, 'items_read'), manifest['checks'])
        connection = self.db(manifest)
        self.assertEqual({'items': 0, 'item_entries': 0, 'item_entry_items': 0, 'item_stats': 0, 'item_scopes': 0},
                         self.item_counts(connection))
        self.assertEqual(baseline, self.card_tables(connection))

    def test_broken_arenasweats_item_row(self):
        baseline = self.baseline_cards()
        broken = annie_item_rows()
        broken[2] = ('<tr data-kind="legendary" data-pick="item-223153">'
                     '<th scope="row" data-v="Synthetic Blade">Synthetic Blade</th></tr>')
        self.round.files['arenasweats/champion-annie.html'] = sweats_champion_page(
            [sweats_row(11, 'Blade Waltz'), sweats_row(12, 'Typhoon')], broken,
            sweats_build([223153, 223078], [447113, 443090], [223111]))
        self.assert_cards_ok_without_items(self.build(), baseline)

    def test_changed_opgg_item_json(self):
        # campo "ids" renomeado numa lista: formato mudou
        baseline = self.baseline_cards()
        data = self.round.files['opgg/champion-24-16.23.json']['data']
        data['boots'] = [{'id': 223111, 'win': 1, 'play': 2, 'total_place': 5, 'first_place': 0, 'pick_rate': 0.1}]
        self.assert_cards_ok_without_items(self.build(), baseline)

    def test_round_without_item_catalog(self):
        baseline = self.baseline_cards()
        for locale in ('en_US', 'pt_BR'):
            del self.round.files[f'opgg/meta-items-{locale}.json']
        self.assert_cards_ok_without_items(self.build(), baseline)

    def test_items_read_is_never_an_error(self):
        for locale in ('en_US', 'pt_BR'):
            del self.round.files[f'opgg/meta-items-{locale}.json']
        manifest = self.build()
        self.assertFalse([c for c in manifest['checks'] if c['level'] == 'error' and 'item' in c.get('check', '')])

    def test_run_without_items_still_verifies(self):
        for locale in ('en_US', 'pt_BR'):
            del self.round.files[f'opgg/meta-items-{locale}.json']
        manifest = self.build()
        self.assertTrue(pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)['ok'])


# =========================================================================================
# verify (esquema 3) detecta adulteração nas tabelas de itens
# =========================================================================================

class VerifyDetectsItemTampering(ItemCase):
    def setUp(self):
        super().setUp()
        # com um item namespaced (223089 fora do catálogo) para o caso de identities
        for locale in ('en_US', 'pt_BR'):
            self.round.files[f'opgg/meta-items-{locale}.json'] = catalog_payload(
                locale, {k: v for k, v in CATALOG.items() if k != 223089})

    def tamper(self, sql, rehash):
        manifest = self.build()
        run = self.pipeline_root / 'runs' / manifest['run_id']
        connection = sqlite3.connect(run / 'arena.sqlite')
        try:
            connection.executescript(sql)
            connection.commit()
        finally:
            connection.close()
        if rehash:
            # adversário que também atualiza o hash: só as checagens estruturais podem pegar
            path = run / 'manifest.json'
            data = json.loads(path.read_text('utf-8'))
            data['database_sha256'] = pipeline.file_digest(run / 'arena.sqlite')
            path.write_text(json.dumps(data), encoding='utf-8')
        return manifest

    def assert_detected(self, sql):
        for rehash in (False, True):
            with self.subTest(rehash=rehash):
                self.pipeline_root = self.tmp / f'pipeline-tamper-{rehash}'
                manifest = self.tamper(sql, rehash)
                result = pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)
                self.assertFalse(result['ok'], result)
                with self.assertRaises(Exception):
                    pipeline.activate(manifest['run_id'], pipeline_root=self.pipeline_root)

    def test_untouched_run_verifies(self):
        manifest = self.build()
        self.assertEqual(3, manifest['schema_version'])
        self.assertTrue(pipeline.verify(manifest['run_id'], pipeline_root=self.pipeline_root)['ok'])

    def test_deleted_item_stats_row(self):
        self.assert_detected('DELETE FROM item_stats WHERE rowid = (SELECT min(rowid) FROM item_stats);')

    def test_deleted_item_entry(self):
        self.assert_detected('DELETE FROM item_entries WHERE entry_id = (SELECT max(entry_id) FROM item_entries);')

    def test_deleted_items_row_still_referenced(self):
        self.assert_detected("DELETE FROM items WHERE item_id = 'item:game:223153';")

    def test_entry_item_pointing_to_unknown_item(self):
        self.assert_detected("UPDATE item_entry_items SET item_id = 'item:game:123456' "
                             "WHERE rowid = (SELECT min(rowid) FROM item_entry_items);")

    def test_entry_pointing_to_unknown_scope(self):
        self.assert_detected("UPDATE item_entries SET scope_key = 'synthetic-missing-scope' "
                             "WHERE entry_id = (SELECT min(entry_id) FROM item_entries);")

    def test_namespaced_item_missing_from_identities(self):
        self.assert_detected("DELETE FROM identities WHERE kind = 'item';")


# =========================================================================================
# Runtime: aceita esquema 2 e 3, recusa desconhecido, pacote de cartas igual
# =========================================================================================

# Conteúdo lógico das cartas num pacote: chaves inteiras resolvidas para os IDs/nomes de texto,
# porque as chaves internas podem mudar entre esquemas (design.md "Runtime (fase 3)": "As chaves
# internas podem mudar ... O leitor busca sempre por ID e nome de métrica").
LOGICAL_CARD_QUERIES = {
    'champions': 'SELECT champion_id, game_id, key, name_en, name_pt FROM champions',
    'augments': 'SELECT augment_id, game_id, name_en, name_pt, opgg_rarity, arenasweats_kind, sources FROM augments',
    'scopes': 'SELECT k.scope_id, s.source, k.patch, k.details FROM scopes k JOIN sources s USING (source_key)',
    'champion_values': (
        'SELECT c.champion_id, s.source, m.metric, m.unit, k.scope_id, v.value FROM champion_values v '
        'JOIN champions c USING (champion_key) JOIN metrics m USING (metric_key) '
        'JOIN sources s ON s.source_key = m.source_key JOIN scopes k ON k.scope_key = v.scope_key'),
    'augment_values': (
        'SELECT c.champion_id, a.augment_id, s.source, m.metric, m.unit, k.scope_id, v.value FROM augment_values v '
        'JOIN champions c USING (champion_key) JOIN augments a USING (augment_key) JOIN metrics m USING (metric_key) '
        'JOIN sources s ON s.source_key = m.source_key JOIN scopes k ON k.scope_key = v.scope_key'),
}


def logical_cards(connection):
    def key(row):
        return tuple((type(v).__name__, '' if v is None else str(v)) for v in row)
    return {name: sorted((tuple(r) for r in connection.execute(sql)), key=key)
            for name, sql in LOGICAL_CARD_QUERIES.items()}


class RuntimeAcceptsResearchSchemas2And3(ItemCase):
    def research(self, pipeline_root, name):
        manifest = self.build_in(name, pipeline_root)
        self.assertTrue(manifest['ok'], [c for c in manifest['checks'] if c['level'] == 'error'])
        return manifest

    def pack(self, run_id, pipeline_root, runtime_root, schema):
        return runtime.build(run_id, pipeline_root=pipeline_root, runtime_root=runtime_root, schema=schema)

    def pack_db(self, runtime_root, generation):
        path = Path(runtime_root) / 'runs' / generation / 'arena-runtime.sqlite'
        connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        self.addCleanup(connection.close)
        return connection

    def test_schema_3_research_run_is_packed(self):
        research = self.research(self.pipeline_root, ROUND)
        self.assertEqual(3, research['schema_version'])
        for schema in (1, 2):
            with self.subTest(schema=schema):
                out = self.tmp / f'runtime-{schema}'
                generation = self.pack(research['run_id'], self.pipeline_root, out, schema)['generation']
                self.assertTrue((out / 'runs' / generation / 'arena-runtime.sqlite').is_file())

    def test_schema_2_research_run_is_packed_as_cards_only(self):
        # pesquisa de esquema 2 (sem tabelas de itens) -> pacote de esquema 1 (só cartas)
        with mock.patch.object(pipeline, 'SCHEMA_VERSION', 2):
            research = self.research(self.pipeline_root, ROUND)
        self.assertEqual(2, research['schema_version'])
        generation = self.pack(research['run_id'], self.pipeline_root, self.tmp / 'runtime', 1)['generation']
        self.assertTrue((self.tmp / 'runtime' / 'runs' / generation / 'arena-runtime.sqlite').is_file())

    def test_unknown_research_schema_is_refused(self):
        for schema in (1, 4, 99):
            with self.subTest(schema=schema):
                root, out = self.tmp / f'pipeline-s{schema}', self.tmp / f'runtime-s{schema}'
                with mock.patch.object(pipeline, 'SCHEMA_VERSION', schema):
                    research = self.build_in(f'synthetic-arena-round-s{schema}', root)
                self.assertEqual(schema, research['schema_version'])
                with self.assertRaises(Exception):
                    self.pack(research['run_id'], root, out, 1)
                runs = out / 'runs'
                self.assertEqual([], sorted(p.name for p in runs.iterdir()) if runs.exists() else [])

    def test_card_content_is_the_same_with_or_without_items(self):
        # mesma rodada; uma run lê itens (catálogo presente), a outra não (sem catálogo).
        # Igualdade do conteúdo lógico das cartas (chaves internas podem mudar), nos dois esquemas.
        with_items = self.research(self.tmp / 'pipeline-items', ROUND)
        self.assertTrue(self.item_counts(self.db_at(self.tmp / 'pipeline-items', with_items))['item_stats'] > 0)
        for locale in ('en_US', 'pt_BR'):
            del self.round.files[f'opgg/meta-items-{locale}.json']
        without = self.research(self.tmp / 'pipeline-cards', ROUND)
        for schema in (1, 2):
            with self.subTest(schema=schema):
                ra, rb = self.tmp / f'runtime-a{schema}', self.tmp / f'runtime-b{schema}'
                a = self.pack(with_items['run_id'], self.tmp / 'pipeline-items', ra, schema)['generation']
                b = self.pack(without['run_id'], self.tmp / 'pipeline-cards', rb, schema)['generation']
                self.assertEqual(logical_cards(self.pack_db(rb, b)), logical_cards(self.pack_db(ra, a)))

    def test_cards_only_pack_has_no_item_tables(self):
        # esquema 1 = só cartas, como o pacote de antes dos itens
        research = self.research(self.pipeline_root, ROUND)
        generation = self.pack(research['run_id'], self.pipeline_root, self.tmp / 'runtime', 1)['generation']
        connection = self.pack_db(self.tmp / 'runtime', generation)
        tables = {t for (t,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertFalse({t for t in tables if 'item' in t}, tables)


if __name__ == '__main__':
    unittest.main()
