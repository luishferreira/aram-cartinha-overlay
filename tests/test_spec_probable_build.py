"""Spec tests for the launcher's probable build (ARAMKit main route).

Expectations come from the request (probable build spec), CLAUDE.md and
docs/data/static-item-sets.md ("O núcleo de cada caminho usa um perfil geral `filtered`,
sem carta condicionante, escolhido por maior amostra. Dentro dele, usa uma rota de maior
amostra cuja ordem contém exatamente os itens do núcleo daquele perfil. Não escolhe o maior
WR." / "ID zero, publicado como opção sem botas, nunca é exportado como item.").
All fixtures are synthetic.
"""
import hashlib
import itertools
import json
import sqlite3
import tempfile
import tkinter as tk
import types
import unittest
from unittest import mock
from pathlib import Path

from tools.items.probable_build import champion_builds, probable_build
from tools.items.static_sets import main_route


# ---------------------------------------------------------------- synthetic builders

def synthetic_option(ids, sample, pick_rate, rank=None):
    """item_row as normalized by build_profiles: None = source item 0 (no boots)."""
    refs = [None if i is None else f'item:game:{i}' for i in ids]
    metrics = {'sample_count': {'value': sample}, 'pick_rate': {'value': pick_rate}}
    if rank is not None:
        metrics['rank'] = {'value': rank}
    return {'item_ids': refs, 'source_item_ids': [i or 0 for i in ids],
            'no_item_option': any(r is None for r in refs), 'metrics': metrics}


def synthetic_route(selector, order, sample, win_rate=0.5, starters=(), boots=(), later=()):
    return {'selector': selector, 'purchase_order': [f'item:game:{i}' for i in order],
            'metrics': {'sample_count': {'value': sample}, 'win_rate': {'value': win_rate}},
            'starters': list(starters), 'boots': list(boots), 'laterItems': list(later)}


def synthetic_profile(ident, item_set, sample, routes, win_rate=0.5, patch='16.1'):
    return {'id': ident, 'patch': patch, 'selector': ident, 'artifact': 'synthetic',
            'metrics': {'sample_count': {'value': sample}, 'win_rate': {'value': win_rate}},
            'item_set': [f'item:game:{i}' for i in item_set], 'routes': list(routes)}


CORE = [6672, 3031, 3036]


def synthetic_full_route(selector='synthetic.r1', order=(3031, 6672, 3036), sample=1000):
    """Route of 1000 games with starters, boots (incl. no-boots) and laterItems."""
    starters = [synthetic_option([1055, 2003], 300, 0.30),
                synthetic_option([1055, 2003, 2003], 600, 0.60),   # largest: 2003 twice
                synthetic_option([1036, 2003], 100, 0.10)]
    boots = [synthetic_option([None], 400, 0.40),                  # no boots: biggest share
             synthetic_option([3047], 150, 0.15),
             synthetic_option([3006], 350, 0.35),                  # most common real boots
             synthetic_option([3009], 100, 0.10)]
    # rank (source's published rank) deliberately disagrees with sample.
    later = [synthetic_option([3094], 120, 0.12, rank=1),
             synthetic_option([3033], 200, 0.20, rank=2),
             synthetic_option([3046], 300, 0.30, rank=3),
             synthetic_option([6676], 50, 0.05, rank=4),
             synthetic_option([3072], 500, 0.50, rank=5),
             synthetic_option([3031], 900, 0.90, rank=6),          # core item
             synthetic_option([3047], 600, 0.60, rank=7),          # boots option item
             synthetic_option([3072], 450, 0.45, rank=8)]          # repeated item
    return synthetic_route(selector, order, sample, starters=starters, boots=boots, later=later)


def synthetic_main_profiles():
    """Profile A (sample 500) is the largest; its coherent largest route is r_main (1000)."""
    r_main = synthetic_full_route('synthetic.A.r_main', (3031, 6672, 3036), 1000)
    r_high_wr = synthetic_route('synthetic.A.r_wr', (6672, 3036, 3031), 400, win_rate=0.9,
                                starters=[synthetic_option([1036], 10, 1.0)])
    r_extra = synthetic_route('synthetic.A.r_extra', (3031, 6672, 3036, 3072), 5000)  # not exactly core
    r_partial = synthetic_route('synthetic.A.r_partial', (3031, 6672), 4000)        # missing a core item
    a = synthetic_profile('synthetic.A', CORE, 500, [r_high_wr, r_extra, r_partial, r_main], win_rate=0.4)
    b = synthetic_profile('synthetic.B', [3089, 3157, 4645], 300,
                          [synthetic_route('synthetic.B.r1', (3089, 3157, 4645), 9000, win_rate=0.8)],
                          win_rate=0.7)
    return [b, a]


def ids(entries):
    return [e['id'] for e in entries]


# ---------------------------------------------------------------- 1. route selection

class RouteSelectionRule(unittest.TestCase):
    """Spec 1 + static-item-sets.md: largest-sample profile, its largest-sample route holding
    exactly the core; never maximum WR."""

    def test_core_comes_from_largest_profile_largest_exact_route_in_purchase_order(self):
        build = probable_build(synthetic_main_profiles())
        # A (500) > B (300); in A: r_extra/r_partial are not exactly the core;
        # r_main (1000) > r_high_wr (400) -> order 3031, 6672, 3036.
        self.assertEqual(build['core'], [3031, 6672, 3036])

    def test_route_is_not_the_highest_win_rate(self):
        build = probable_build(synthetic_main_profiles())
        # r_high_wr (WR 0.9) has order 6672, 3036, 3031; must not be chosen.
        self.assertNotEqual(build['core'], [6672, 3036, 3031])

    def test_profile_with_bigger_route_but_smaller_sample_is_not_chosen(self):
        build = probable_build(synthetic_main_profiles())
        # B has a 9000-game route and WR 0.7, but its profile sample (300) < A (500).
        self.assertNotIn(3089, build['core'])

    def test_route_with_extra_or_missing_core_item_is_ignored_even_if_larger(self):
        profiles = [synthetic_profile('synthetic.A', CORE, 500, [
            synthetic_route('synthetic.extra', (3031, 6672, 3036, 3072), 5000),
            synthetic_route('synthetic.partial', (3031, 6672), 4000),
            synthetic_route('synthetic.exact', (3036, 3031, 6672), 10)])]
        # only "exact" holds exactly {6672, 3031, 3036}
        self.assertEqual(probable_build(profiles)['core'], [3036, 3031, 6672])

    def test_same_route_as_arsenal_main_route(self):
        profiles = synthetic_main_profiles()
        profile, route = main_route(profiles)
        # main_route is the arsenal's selection; hand-computed: A / r_main
        self.assertEqual((profile['id'], route['selector']), ('synthetic.A', 'synthetic.A.r_main'))
        self.assertEqual(probable_build(profiles)['core'],
                         [int(e.rsplit(':', 1)[1]) for e in route['purchase_order']])

    def test_route_sample_is_the_chosen_route_games(self):
        self.assertEqual(probable_build(synthetic_main_profiles())['route_sample'], 1000)


# ---------------------------------------------------------------- 2. starters

class StarterRule(unittest.TestCase):
    """Spec 2: largest-sample starter set of the route; repeated components become a count."""

    def test_largest_starter_set_with_repeated_component_counted(self):
        build = probable_build(synthetic_main_profiles())
        # starter samples 300 / 600 / 100 -> [1055, 2003, 2003] -> 1055x1, 2003x2
        got = sorted((s['id'], s['count']) for s in build['starters'])
        self.assertEqual(got, [(1055, 1), (2003, 2)])

    def test_starters_come_from_chosen_route_not_another(self):
        build = probable_build(synthetic_main_profiles())
        # r_high_wr's starter 1036 (100% of its route) must not leak in.
        self.assertNotIn(1036, ids(build['starters']))


# ---------------------------------------------------------------- 3. boots

class BootsRule(unittest.TestCase):
    """Spec 3: most common real boots with its share; no-boots (item 0) never an item, its share
    kept apart (no_boots_rate) even when bigger."""

    def test_most_common_real_boots_even_when_no_boots_is_larger(self):
        build = probable_build(synthetic_main_profiles())
        # no-boots 400 > 3006 350 > 3047 150 > 3009 100 -> real boots 3006 at 35%
        self.assertEqual(build['boots']['id'], 3006)
        self.assertAlmostEqual(build['boots']['pick_rate'], 0.35)

    def test_no_boots_share_is_reported_apart(self):
        self.assertAlmostEqual(probable_build(synthetic_main_profiles())['no_boots_rate'], 0.40)

    def test_no_boots_never_becomes_an_item(self):
        build = probable_build(synthetic_main_profiles())
        everything = ids(build['starters']) + build['core'] + [build['boots']['id']] + ids(build['later'])
        self.assertNotIn(0, everything)
        self.assertNotIn(None, everything)

    def test_only_no_boots_option_gives_no_boots_item(self):
        route = synthetic_route('synthetic.r', CORE, 100, boots=[synthetic_option([None], 100, 1.0)])
        build = probable_build([synthetic_profile('synthetic.A', CORE, 100, [route])])
        # only option is "sem botas": there is no real boots to show
        self.assertIsNone(build['boots'])
        self.assertAlmostEqual(build['no_boots_rate'], 1.0)

    def test_absent_no_boots_option_is_undefined_not_zero(self):
        route = synthetic_route('synthetic.r', CORE, 100, boots=[synthetic_option([3006], 80, 0.8)])
        build = probable_build([synthetic_profile('synthetic.A', CORE, 100, [route])])
        # CLAUDE.md: indefinido fica indefinido -> not 0
        self.assertIsNone(build['no_boots_rate'])


# ---------------------------------------------------------------- 4. later items

class LaterItemsRule(unittest.TestCase):
    """Spec 4: up to 3 laterItems of the same route, by sample (not source rank), excluding core
    and any boots-option item, no repeats; each share is the individual share of route games."""

    def setUp(self):
        self.build = probable_build(synthetic_main_profiles())

    def test_ordered_by_sample_not_rank_with_exclusions(self):
        # by sample: 3031(900 core) 3047(600 boots) 3072(500) 3072(450 dup) 3046(300) 3033(200) 3094(120)
        # -> 3072, 3046, 3033; by rank it would be 3094, 3033, 3046
        self.assertEqual(ids(self.build['later']), [3072, 3046, 3033])

    def test_at_most_three(self):
        self.assertLessEqual(len(self.build['later']), 3)

    def test_excludes_core_items(self):
        self.assertFalse(set(ids(self.build['later'])) & set(CORE))

    def test_excludes_any_boots_option_item_not_just_the_shown_boots(self):
        # 3047 is a secondary boots option (150), not the shown 3006
        self.assertNotIn(3047, ids(self.build['later']))

    def test_no_repeated_items(self):
        later = ids(self.build['later'])
        self.assertEqual(len(later), len(set(later)))

    def test_share_is_individual_option_share_not_summed(self):
        shares = {e['id']: e['pick_rate'] for e in self.build['later']}
        # 3072 appears at 0.50 and 0.45; individual share of the largest is 0.50, never 0.95
        self.assertAlmostEqual(shares[3072], 0.50)
        self.assertAlmostEqual(shares[3046], 0.30)
        self.assertAlmostEqual(shares[3033], 0.20)

    def test_fewer_candidates_than_limit(self):
        route = synthetic_route('synthetic.r', CORE, 100,
                                boots=[synthetic_option([3006], 60, 0.6)],
                                later=[synthetic_option([3006], 50, 0.5),     # boots -> excluded
                                       synthetic_option([3072], 40, 0.4),
                                       synthetic_option([6672], 90, 0.9)])   # core -> excluded
        build = probable_build([synthetic_profile('synthetic.A', CORE, 100, [route])])
        self.assertEqual(ids(build['later']), [3072])

    def test_no_later_items(self):
        route = synthetic_route('synthetic.r', CORE, 100)
        build = probable_build([synthetic_profile('synthetic.A', CORE, 100, [route])])
        self.assertEqual(build['later'], [])


# ---------------------------------------------------------------- 5. no coherent route

class NoRouteRule(unittest.TestCase):
    """Spec 5: path without a coherent route (or without profiles) has no build."""

    def test_no_profiles(self):
        self.assertIsNone(probable_build([]))

    def test_profile_without_routes(self):
        self.assertIsNone(probable_build([synthetic_profile('synthetic.A', CORE, 100, [])]))

    def test_only_incoherent_routes(self):
        profiles = [synthetic_profile('synthetic.A', CORE, 100, [
            synthetic_route('synthetic.r1', (3031, 6672), 90),
            synthetic_route('synthetic.r2', (3031, 6672, 3036, 3072), 80),
            synthetic_route('synthetic.r3', (), 70)])]
        self.assertIsNone(probable_build(profiles))


# ---------------------------------------------------------------- invariants

class OrderInvarianceRule(unittest.TestCase):
    """The choice is by sample: input order of profiles, routes and options cannot change it."""

    def test_permuting_inputs_gives_same_build(self):
        reference = probable_build(synthetic_main_profiles())
        for perm in itertools.permutations(range(4)):
            profiles = synthetic_main_profiles()
            for profile in profiles:
                profile['routes'] = list(reversed(profile['routes']))
                for route in profile['routes']:
                    for key in ('starters', 'boots', 'laterItems'):
                        rows = route[key]
                        route[key] = [rows[i] for i in perm if i < len(rows)] + rows[4:]
            with self.subTest(perm=perm):
                self.assertEqual(probable_build(list(reversed(profiles))), reference)


# ---------------------------------------------------------------- champion_builds (DB)

BUILD_PROFILES_SCHEMA = '''CREATE TABLE build_profiles(id TEXT PRIMARY KEY,snapshot_id TEXT,
 champion_id TEXT,augment_id TEXT,selection TEXT,archetype TEXT,patch TEXT,artifact TEXT,selector TEXT,
 context_json TEXT,metrics_json TEXT,item_set_json TEXT,routes_json TEXT);'''

RUN = 'synthetic-run'


def insert_profile(db, profile, champion, archetype, selection='filtered', augment=None):
    db.execute('INSERT INTO build_profiles VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (profile['id'], 'synthetic-snap', f'champion:game:{champion}', augment, selection, archetype,
                profile['patch'], 'synthetic', profile['selector'], '{}', json.dumps(profile['metrics']),
                json.dumps(profile['item_set']), json.dumps(profile['routes'])))


def write_registry(root, paths, run=RUN):
    folder = root/'data/recommendation/registries'
    folder.mkdir(parents=True, exist_ok=True)
    (folder/f'build-paths-{run}.json').write_text(json.dumps({'data_run': run, 'paths': paths}), 'utf-8')


def registry_path(champion, key):
    return {'id': f'synthetic:{champion}:{key}', 'champion_id': f'champion:game:{champion}',
            'native_key': key, 'selection': 'filtered'}


def open_db():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript(BUILD_PROFILES_SCHEMA)
    return db


class ChampionBuildsRule(unittest.TestCase):
    """champion_builds: general (no card) filtered profiles only; paths without route absent."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = open_db()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_card_conditioned_and_other_selection_profiles_are_ignored(self):
        general = synthetic_profile('synthetic.general', CORE, 500,
                                    [synthetic_route('synthetic.g.r', (6672, 3031, 3036), 300)])
        card = synthetic_profile('synthetic.card', [3089, 3157, 4645], 9000,
                                 [synthetic_route('synthetic.c.r', (3089, 3157, 4645), 9000)])
        other = synthetic_profile('synthetic.all', [3094, 3046, 3033], 8000,
                                  [synthetic_route('synthetic.o.r', (3094, 3046, 3033), 8000)])
        insert_profile(self.db, general, 86, 'ad')
        insert_profile(self.db, card, 86, 'ad', augment='augment:game:1')
        insert_profile(self.db, other, 86, 'ad', selection='all')
        write_registry(self.root, [registry_path(86, 'ad')])
        result = champion_builds(self.root, self.db, RUN)
        # only the general filtered profile counts -> its route 6672, 3031, 3036
        self.assertEqual(result['86']['AD']['core'], [6672, 3031, 3036])

    def test_path_without_coherent_route_has_no_build(self):
        insert_profile(self.db, synthetic_profile('synthetic.ad', CORE, 500,
                       [synthetic_route('synthetic.ad.r', CORE, 300)]), 86, 'ad')
        insert_profile(self.db, synthetic_profile('synthetic.tank', CORE, 500,
                       [synthetic_route('synthetic.tank.r', (3031,), 300)]), 86, 'tank')
        write_registry(self.root, [registry_path(86, 'ad'), registry_path(86, 'tank'),
                                   registry_path(86, 'ap')])   # ap: no profiles at all
        result = champion_builds(self.root, self.db, RUN)
        self.assertEqual(set(result['86']), {'AD'})

    def test_paths_of_different_champions_do_not_mix(self):
        insert_profile(self.db, synthetic_profile('synthetic.86', CORE, 500,
                       [synthetic_route('synthetic.86.r', CORE, 300)]), 86, 'ad')
        insert_profile(self.db, synthetic_profile('synthetic.1', [3089, 3157, 4645], 900,
                       [synthetic_route('synthetic.1.r', (3089, 3157, 4645), 900)]), 1, 'ad')
        write_registry(self.root, [registry_path(86, 'ad'), registry_path(1, 'ad')])
        result = champion_builds(self.root, self.db, RUN)
        self.assertEqual(result['86']['AD']['core'], CORE)
        self.assertEqual(result['1']['AD']['core'], [3089, 3157, 4645])


# ---------------------------------------------------------------- 6. compile_launcher

ITEM_NAMES_PT = {'1055': 'Lâmina de Doran', '2003': 'Poção de Vida', '6672': 'Matador de Krakens',
                 '3031': 'Gume do Infinito', '3036': 'Lembranças do Lorde Dominik', '3006': 'Grevas do Berserker',
                 '3047': 'Botas Galvanizadas de Aço', '3009': 'Botas da Rapidez', '3072': 'Sedenta por Sangue',
                 '3046': 'Dançarina Fantasma', '3033': 'Lembrete Mortal', '3094': 'Canhão Fumegante',
                 '6676': 'O Coletor', '1036': 'Espada Longa', '3068': 'Égide Solar',
                 '3075': 'Armadura de Espinhos'}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build_synthetic_root(root, db, profile_order=None):
    """Minimal synthetic project tree for compile_launcher: two champions (86, 1)."""
    def write(rel, value):
        path = root/rel
        path.parent.mkdir(parents=True, exist_ok=True)
        data = value if isinstance(value, bytes) else json.dumps(value).encode('utf-8')
        path.write_bytes(data)
        return data
    write('research/champion-snapshots/champion-catalog.json',
          {'champions': [{'id': 86, 'name': 'Garen'}, {'id': 1, 'name': 'Annie'}]})
    manifest = []
    for champion in (86, 1):
        raw = write(f'research/aramkit-data/champion-details/{champion}.json', {'summoners': []})
        manifest.append({'champion_id': champion, 'status': 200, 'sha256': sha(raw),
                         'at': '2026-01-01T00:00:00Z', 'url': 'synthetic://aramkit'})
    write('research/aramkit-data/manifest.json', manifest)
    # Riot catalog lacks 6676: its pt-BR name must come from the research catalog.
    riot = {k: {'name': v} for k, v in ITEM_NAMES_PT.items() if k != '6676'}
    item_raw = write('research/launcher-assets/v1/item.json', {'data': riot})
    manifest_raw = write('research/launcher-assets/v1/manifest.json', {'items_source_sha256': sha(item_raw)})
    write('research/launcher-assets/current.json', {'version': 'v1', 'manifest_sha256': sha(manifest_raw)})

    db.executescript('''CREATE TABLE snapshots(id TEXT PRIMARY KEY,source TEXT NOT NULL,metadata_json TEXT);
        CREATE TABLE catalog(id TEXT PRIMARY KEY,snapshot_id TEXT,entity_id TEXT,native_id TEXT,artifact TEXT,
            names_json TEXT,descriptions_json TEXT,attributes_json TEXT);
        CREATE TABLE observations(id TEXT PRIMARY KEY,snapshot_id TEXT,entity_id TEXT,artifact TEXT,scope TEXT,
            champion_id TEXT,stage TEXT,patch TEXT,stats_date TEXT,context_json TEXT,metrics_json TEXT,
            flags_json TEXT,selector TEXT);''')
    for source in ('aramkit', 'arammayhem', 'opgg'):
        db.execute('INSERT INTO snapshots VALUES(?,?,?)', (f'snap-{source}', source, '{}'))
    db.execute('INSERT INTO catalog VALUES(?,?,?,?,?,?,?,?)',
               ('cat-6676', 'snap-opgg', 'item:game:6676', '6676', 'synthetic',
                json.dumps({'pt-BR': 'O Coletor', 'en-US': 'The Collector'}), '{}', '{}'))
    n = 0
    for champion in (86, 1):
        for source in ('aramkit', 'arammayhem'):
            n += 1
            db.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (f'obs-{n:03d}', f'snap-{source}', f'champion:game:{champion}', 'synthetic', 'global',
                        None, None, '16.1', '2026-01-01', '{}',
                        json.dumps({'tier': {'value': 'A'}, 'win_rate': {'value': 0.5}}), '{}', None))

    # Garen 86: AD (route, measured 67%), Tanque (route, unmeasured), AP (no route, measured <1%).
    ad = synthetic_main_profiles()
    tank = [synthetic_profile('synthetic.tank', [3068, 3075, 6676], 200, [synthetic_route(
        'synthetic.tank.r', (3068, 3075, 6676), 150, starters=[synthetic_option([1055], 100, 0.66)],
        boots=[synthetic_option([3047], 90, 0.6)], later=[synthetic_option([3009], 40, 0.27)])])]
    ap = [synthetic_profile('synthetic.ap', [3089, 3157, 4645], 100,
                            [synthetic_route('synthetic.ap.r', (3089, 3157), 100)])]
    rows = [(p, 86, 'ad') for p in ad] + [(p, 86, 'tank') for p in tank] + [(p, 86, 'ap') for p in ap]
    for index in (profile_order or range(len(rows))):
        insert_profile(db, *rows[index])
    # Registry order differs from the shop order on purpose.
    write_registry(root, [registry_path(86, 'tank'), registry_path(86, 'ap'), registry_path(86, 'ad')])
    return {'data_run': RUN, 'itemSets': [
        {'title': 'Garen · AD · 67%', 'associatedChampions': [86]},
        {'title': 'Garen · Tanque', 'associatedChampions': [86]},
        {'title': 'Garen · AP · <1%', 'associatedChampions': [86]}]}


class CompileLauncherRule(unittest.TestCase):
    """Spec 6: paths (arsenal order), path_popularity (title, absent when unmeasured,
    independent of build), builds (route paths only, path order), item_names pt-BR, deterministic."""

    @classmethod
    def compile(cls, profile_order=None):
        from tools.release.launcher_data import compile_launcher
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = sqlite3.connect(':memory:')
            db.row_factory = sqlite3.Row
            db.executescript(BUILD_PROFILES_SCHEMA)
            bundle = build_synthetic_root(root, db, profile_order)
            try:
                return compile_launcher(root, db, bundle)
            finally:
                db.close()

    @classmethod
    def setUpClass(cls):
        cls.result = cls.compile()
        cls.garen = cls.result['champions']['86']
        cls.annie = cls.result['champions']['1']

    def test_paths_follow_arsenal_order(self):
        self.assertEqual(self.garen['paths'], ['AD', 'Tanque', 'AP'])

    def test_path_popularity_from_title_absent_when_unmeasured(self):
        # AP has no route but is measured; Tanque has a route but no measure.
        self.assertEqual(self.garen['path_popularity'], {'AD': '67%', 'AP': '<1%'})

    def test_builds_only_for_route_paths_in_path_order(self):
        # registry order is tank, ap, ad; shop order is AD, Tanque, AP; AP has no coherent route
        self.assertEqual([b['path'] for b in self.garen['builds']], ['AD', 'Tanque'])

    def test_build_content_matches_main_route(self):
        ad = self.garen['builds'][0]
        self.assertEqual(ad['core'], [3031, 6672, 3036])
        self.assertEqual(ad['boots']['id'], 3006)
        self.assertEqual(ids(ad['later']), [3072, 3046, 3033])

    def test_champion_without_paths_has_empty_lists(self):
        self.assertEqual((self.annie['paths'], self.annie['path_popularity'], self.annie['builds']),
                         ([], {}, []))

    def test_item_names_cover_every_shown_item_in_pt_br(self):
        shown = set()
        for build in self.garen['builds']:
            shown |= {str(i) for i in ids(build['starters']) + build['core'] + ids(build['later'])}
            if build['boots']:
                shown.add(str(build['boots']['id']))
        # AD: 1055 2003 | 3031 6672 3036 | 3006 | 3072 3046 3033 ; Tanque: 1055 | 3068 3075 6676 | 3047 | 3009
        expected = {'1055', '2003', '3031', '6672', '3036', '3006', '3072', '3046', '3033',
                    '3068', '3075', '6676', '3047', '3009'}
        self.assertEqual(shown, expected)
        names = self.result['item_names']
        for ident in sorted(expected):
            with self.subTest(item=ident):
                self.assertEqual(names.get(ident), ITEM_NAMES_PT[ident])

    def test_no_item_zero_in_names(self):
        self.assertNotIn('0', self.result['item_names'])

    def test_deterministic_regardless_of_insertion_order(self):
        reversed_order = list(reversed(range(len(synthetic_main_profiles()) + 2)))
        again = self.compile(reversed_order)
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(self.result, sort_keys=True))


# ---------------------------------------------------------------- 7. BuildCard widget

class FakePortraits:
    def __init__(self, root):
        self.root, self.images = root, []

    def item_photo(self, ident, size):
        image = tk.PhotoImage(master=self.root, width=size, height=size)
        self.images.append(image)
        return image


def synthetic_ui_build(path, core, boots=3006, later=(3072,), patch='16.1'):
    return {'path': path, 'source': 'aramkit', 'patch': patch, 'route_sample': 1000,
            'starters': [{'id': 1055, 'count': 1}, {'id': 2003, 'count': 2}], 'core': list(core),
            'boots': {'id': boots, 'pick_rate': 0.35, 'sample_count': 350}, 'no_boots_rate': 0.4,
            'later': [{'id': i, 'pick_rate': 0.3, 'sample_count': 300} for i in later]}


def all_texts(widget):
    texts = []
    for child in widget.winfo_children():
        try:
            text = child.cget('text')
        except tk.TclError:
            text = None
        if text:
            texts.append(str(text))
        texts.extend(all_texts(child))
    return texts


def find_labels(widget, predicate):
    found = []
    for child in widget.winfo_children():
        try:
            text = str(child.cget('text'))
        except tk.TclError:
            text = ''
        if predicate(text):
            found.append(child)
        found.extend(find_labels(child, predicate))
    return found


NO_ROUTE = 'Sem rota do ARAMKit neste caminho'
NO_PATH = 'Sem caminho disponível'


class BuildCardRule(unittest.TestCase):
    """Spec 7: chips for every path, default first path with build, click switches, texts."""

    def setUp(self):
        from tools.launcher.builds import BuildCard
        self.root = tk.Tk()
        self.root.withdraw()
        self.named = []
        self.card = BuildCard(self.root, FakePortraits(self.root), self.name_of)
        self.card.pack()

    def tearDown(self):
        self.root.destroy()

    def name_of(self, ident):
        self.named.append(int(ident))
        return f'synthetic item {ident}'

    def champion(self, **overrides):
        value = {'id': '86', 'paths': ['Tanque', 'AD', 'AP'], 'path_popularity': {'AD': '67%'},
                 'builds': [synthetic_ui_build('AD', [3031, 6672, 3036]),
                            synthetic_ui_build('Tanque', [3068, 3075, 6676], boots=3047, later=(3009,))]}
        value.update(overrides)
        return value

    def chip(self, path):
        chips = find_labels(self.card, lambda t: t == path or t.startswith(path + ' '))
        self.assertEqual(len(chips), 1, f'chip for {path}')
        return chips[0]

    def click(self, path):
        # Tk only delivers generated mouse events to mapped widgets: show briefly (user allowed windows).
        self.root.deiconify()
        self.root.update()
        self.named.clear()
        self.chip(path).event_generate('<Button-1>', x=2, y=2)
        self.root.update()

    def test_every_path_is_a_chip_and_in_summary(self):
        self.card.set(self.champion())
        for path in ('Tanque', 'AD', 'AP'):
            with self.subTest(path=path):
                self.chip(path)
                self.assertIn(path, self.card.summary)

    def test_default_is_first_path_with_build(self):
        champion = self.champion(builds=[synthetic_ui_build('AD', [3031, 6672, 3036])])
        self.card.set(champion)
        # Tanque (first) has no build here -> AD shown, no "no route" message
        self.assertIn(3031, self.named)
        self.assertNotIn(NO_ROUTE, all_texts(self.card))

    def test_click_switches_shown_build(self):
        self.card.set(self.champion())
        self.click('AD')
        self.assertIn(3031, self.named)
        self.assertNotIn(3068, self.named)
        self.click('Tanque')
        self.assertIn(3068, self.named)
        self.assertNotIn(3031, self.named)

    def test_path_without_build_shows_no_route(self):
        self.card.set(self.champion())
        self.click('AP')
        self.assertIn(NO_ROUTE, all_texts(self.card))
        self.assertEqual(self.named, [])

    def test_no_build_at_all_shows_no_route(self):
        self.card.set(self.champion(builds=[]))
        self.assertIn(NO_ROUTE, all_texts(self.card))

    def test_old_pack_without_builds_key_does_not_claim_no_route(self):
        champion = self.champion()
        del champion['builds']
        self.card.set(champion)
        self.assertNotIn(NO_ROUTE, all_texts(self.card))
        self.chip('AD')  # paths still listed

    def test_no_paths_shows_no_path_available(self):
        self.card.set(self.champion(paths=[], builds=[], path_popularity={}))
        self.assertIn(NO_PATH, all_texts(self.card))

    def test_boots_never_shows_item_zero(self):
        self.card.set(self.champion())
        self.assertNotIn(0, self.named)

    # Clarified by coordinator: set() again for the same champion keeps the chosen chip.
    def test_set_again_keeps_chosen_chip(self):
        self.card.set(self.champion())
        self.click('Tanque')
        self.named.clear()
        self.card.set(self.champion())
        # default would be AD (first with build); chosen Tanque must stay
        self.assertIn(3068, self.named)
        self.assertNotIn(3031, self.named)

    def test_many_chips_wrap_instead_of_one_row(self):
        paths = ['Letalidade', 'Crítico', 'On-hit', 'Lutador', 'Tanque', 'Utilidade', 'Híbrido', 'AD']
        self.card.set({'id': '1', 'paths': paths, 'path_popularity': {}, 'builds': []})
        self.root.update_idletasks()
        chip_widths = sum(self.chip(p).winfo_reqwidth() for p in paths)
        # wrapped chips: the card is narrower than all chips side by side
        self.assertLess(self.card.winfo_reqwidth(), chip_widths)


if __name__ == '__main__':
    unittest.main()


# ================================================================ coordinator follow-up rules

class FallbackToNextProfileRule(unittest.TestCase):
    """Clarified: largest profile without a coherent route -> next profile, as the arsenal does."""

    def test_next_profile_when_largest_has_no_coherent_route(self):
        big = synthetic_profile('synthetic.big', CORE, 900,
                                [synthetic_route('synthetic.big.r', (3031, 6672), 900)])
        small = synthetic_profile('synthetic.small', [3089, 3157, 4645], 100,
                                  [synthetic_route('synthetic.small.r', (4645, 3089, 3157), 80)])
        # big has only an incoherent route -> small's route 4645, 3089, 3157
        self.assertEqual(probable_build([big, small])['core'], [4645, 3089, 3157])


class LaterNoneOptionRule(unittest.TestCase):
    """Clarified: a None option inside laterItems is discarded (never item 0, never a slot)."""

    def test_none_later_option_is_discarded(self):
        route = synthetic_route('synthetic.r', CORE, 100, later=[
            synthetic_option([None], 90, 0.9),
            synthetic_option([3072], 50, 0.5),
            synthetic_option([3046], 40, 0.4),
            synthetic_option([3033], 30, 0.3)])
        build = probable_build([synthetic_profile('synthetic.A', CORE, 100, [route])])
        # None (90) dropped -> 3072, 3046, 3033 (three real items still fit)
        self.assertEqual(ids(build['later']), [3072, 3046, 3033])


# ---------------------------------------------------------------- launcher_assets.build_item_ids

VALID_RUN = '0123456789abcdef01234567'   # 24 hex


def write_pipeline_run(root, run, champions_profiles):
    """Synthetic data/pipeline: current.json -> run, runs/<run>/mayhem.sqlite3, registry."""
    (root/'data/pipeline').mkdir(parents=True, exist_ok=True)
    (root/'data/pipeline/current.json').write_text(json.dumps({'run': run}), 'utf-8')
    folder = root/'data/pipeline/runs'/run
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(folder/'mayhem.sqlite3'))
    try:
        db.executescript(BUILD_PROFILES_SCHEMA)
        paths = []
        for champion, key, profiles in champions_profiles:
            for profile in profiles:
                insert_profile(db, profile, champion, key)
            paths.append(registry_path(champion, key))
        db.commit()
    finally:
        db.close()
    write_registry(root, paths, run)


class BuildItemIdsRule(unittest.TestCase):
    """launcher_assets.build_item_ids(root): sorted unique ids of starters, core, shown boots and
    later of every probable build in the active run; never 0; refuses a non 24-hex run name."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def fixture(self, run):
        ad = synthetic_main_profiles()
        # Annie shares 3031 and 1055 with Garen: must not repeat.
        annie = [synthetic_profile('synthetic.annie', [3089, 3031, 4645], 100, [synthetic_route(
            'synthetic.annie.r', (3089, 3031, 4645), 100, starters=[synthetic_option([1055], 60, 0.6)],
            boots=[synthetic_option([None], 70, 0.7), synthetic_option([3020], 30, 0.3)],
            later=[synthetic_option([3157], 20, 0.2)])])]
        none = [synthetic_profile('synthetic.none', CORE, 100,
                                  [synthetic_route('synthetic.none.r', (3031,), 100)])]
        write_pipeline_run(self.root, run, [(86, 'ad', ad), (1, 'ap', annie), (1, 'tank', none)])

    def test_ids_of_all_shown_items_sorted_unique(self):
        from tools.release.launcher_assets import build_item_ids
        self.fixture(VALID_RUN)
        # Garen AD: 1055 2003 | 3031 6672 3036 | 3006 | 3072 3046 3033
        # Annie AP: 1055 | 3089 3031 4645 | 3020 | 3157 ; Annie tank: no route
        # not shown: secondary boots 3047/3009, later 3094/6676, starter 1036
        expected = sorted({1055, 2003, 3031, 6672, 3036, 3006, 3072, 3046, 3033, 3089, 4645, 3020, 3157})
        self.assertEqual([int(i) for i in build_item_ids(self.root)], expected)

    def test_never_includes_item_zero(self):
        from tools.release.launcher_assets import build_item_ids
        self.fixture(VALID_RUN)
        self.assertNotIn(0, [int(i) for i in build_item_ids(self.root)])

    def test_refuses_invalid_run_name(self):
        from tools.release.launcher_assets import build_item_ids
        # The DB and registry exist under the bad name, so only the name check can refuse.
        for run in ('0123456789abcdef0123456',      # 23
                    '0123456789abcdef012345678',    # 25
                    '0123456789abcdef0123456g',     # non-hex
                    '..'):
            with self.subTest(run=run), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                if run != '..':
                    self.fixture(run)
                else:
                    (self.root/'data/pipeline').mkdir(parents=True)
                    (self.root/'data/pipeline/current.json').write_text(json.dumps({'run': run}), 'utf-8')
                with self.assertRaises(Exception):
                    build_item_ids(self.root)


# ---------------------------------------------------------------- ChampionData.item_name

class ChampionDataItemNameRule(unittest.TestCase):
    """ChampionData.item_name: name from launcher.json item_names; old pack or missing item -> id."""

    def setUp(self):
        import os
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.root/'user')})
        self.env.start()
        os.environ.pop('ARAM_CARTINHA_DATA_UPDATES', None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def data(self, payload):
        from tools.launcher.state import ChampionData
        path = self.root/'data/launcher/current.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema_version': 1, 'champions': {}, **payload}), 'utf-8')
        return ChampionData(self.root)

    def test_name_from_item_names(self):
        data = self.data({'item_names': {'3031': 'Gume do Infinito'}})
        self.assertEqual(data.item_name(3031), 'Gume do Infinito')
        self.assertEqual(data.item_name('3031'), 'Gume do Infinito')

    def test_missing_item_returns_id_text(self):
        data = self.data({'item_names': {'3031': 'Gume do Infinito'}})
        self.assertEqual(data.item_name(3072), '3072')

    def test_old_pack_without_item_names_returns_id_text(self):
        self.assertEqual(self.data({}).item_name(3031), '3031')


class LauncherItemNameRule(unittest.TestCase):
    """Launcher tooltip name: Riot assets (Portraits.item_name) first, else ChampionData.item_name."""

    def name(self, riot, launcher, ident):
        from tools.launcher.window import Launcher
        stub = types.SimpleNamespace(portraits=types.SimpleNamespace(item_name=lambda i: riot.get(str(i))),
                                     data=types.SimpleNamespace(item_name=lambda i: launcher.get(str(i), str(i))))
        return Launcher.item_name(stub, ident)

    def test_riot_asset_name_wins(self):
        self.assertEqual(self.name({'3031': 'Gume do Infinito'}, {'3031': 'Outro nome'}, 3031), 'Gume do Infinito')

    def test_falls_back_to_launcher_data(self):
        self.assertEqual(self.name({}, {'3031': 'Gume do Infinito'}, 3031), 'Gume do Infinito')

    def test_falls_back_to_id_when_nobody_has_it(self):
        self.assertEqual(self.name({}, {}, 3031), '3031')
