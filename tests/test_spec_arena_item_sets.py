"""Testes de especificação: arsenais (item sets) de Arena no cliente (tools/arena/item_sets.py).

Fontes das regras:
- pedido do coordenador (10/12/2026), itens 1-9;
- docs/arena/design.md, "Arsenal (implementado em 10/12/2026)".

Sem Tk, sem LoL real, sem rede: cliente LCU falso, runtime sintético em memória e perfil do
usuário num diretório temporário (ARAM_CARTINHA_USER_DIR + user_root).
"""
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from tools.arena import item_sets
from tools.arena.item_sets import ArenaItemSets, build_sets
from tools.items.lcu import COLLECTION_LOCK, ClientUnavailable, LcuError

SID = 987654321
CHAMP = 157      # campeão do jogador
OTHER_CHAMP = 266

# itens sintéticos (IDs no formato de Arena; grupos como o pacote publica)
B1, B2, B3, B4 = 223006, 223009, 223111, 223020          # botas
L = {n: 223030 + n for n in range(1, 20)}                 # lendários L1..L19
P = 447113                                               # prismático
U = 220001                                               # sem grupo (unattested)
C = 226630                                               # conflict
GROUPS = {B1: 'boots', B2: 'boots', B3: 'boots', B4: 'boots', P: 'prismatic', U: 'unattested', C: 'conflict'}
GROUPS.update({gid: 'legendary' for gid in L.values()})
ALL_IDS = set(GROUPS)


def known(game_ids):
    """known_ids como o watcher monta do catálogo do cliente: IDs em texto."""
    return {str(gid) for gid in game_ids}

TITLES = ['Arena · OP.GG', 'Arena · ArenaSweats', 'Arena · Blitz']


def entry(list_name, position, items, **metrics):
    return {'list': list_name, 'position': position,
            'items': [{'game_id': gid, 'item_id': f'item:game:{gid}', 'name_en': f'n{gid}',
                       'name_pt': f'n{gid}', 'group': GROUPS.get(gid)} for gid in items],
            'metrics': {name: {'value': v, 'unit': None, 'patch': 'synthetic', 'scope': 'synthetic',
                               'scope_details': {}} for name, v in metrics.items()},
            'lists': None}


def synthetic_opgg():
    return [
        entry('core_items', 0, [L[1], L[2], P], play=50),
        entry('core_items', 1, [L[3], L[1], L[4]], play=120),
        entry('core_items', 2, [L[5], U, L[6]], play=80),
        entry('core_items', 3, [L[7], L[8], L[9]], play=10),
        entry('boots', 0, [B2], play=40), entry('boots', 1, [B1], play=30),
        entry('boots', 2, [B2], play=20), entry('boots', 3, [B3], play=10),
        entry('prism_items', 0, [P], play=99),
        *[entry('last_items', i, [gid], play=100 - i) for i, gid in enumerate(
            [L[3], L[10], B1, P, L[11], C, L[12], L[13], L[14], L[10], L[15], L[16], L[17], L[18], L[19]])],
    ]


def synthetic_arenasweats():
    return [
        entry('recommended:core', 0, [L[5]]), entry('recommended:core', 1, [P]),
        entry('recommended:core', 2, [L[6]]), entry('recommended:core', 3, [L[7]]),
        entry('recommended:prismatic', 0, [P]),
        entry('recommended:boots', 0, [B3]), entry('recommended:boots', 1, [B1]),
        entry('item-list:prismatic', 0, [P]),
        entry('item-list:boots', 0, [B2]),
        entry('item-list:legendary', 0, [L[8]]), entry('item-list:legendary', 1, [L[9]]),
        entry('item-list:legendary', 2, [L[9]]), entry('item-list:legendary', 3, [U]),
        entry('item-list:legendary', 4, [L[10]]),
    ]


def synthetic_blitz():
    rates = {B1: .10, B2: .30, B3: .20, B4: .05,
             L[1]: .01, L[2]: .09, L[3]: .05, L[4]: .07, L[5]: .02, L[6]: .08, L[7]: .03, L[8]: .06,
             L[9]: .04, L[10]: .10, P: .90, U: .80, C: .70}
    return [entry('items', i, [gid], pick_rate=rate) for i, (gid, rate) in enumerate(rates.items())]


def full_data(champions=(CHAMP, OTHER_CHAMP)):
    data = {}
    for champion in champions:
        data[(champion, 'opgg')] = synthetic_opgg()
        data[(champion, 'arenasweats')] = synthetic_arenasweats()
        data[(champion, 'blitz')] = synthetic_blitz()
    return data


class SyntheticArenaRuntime:
    """Runtime de Arena sintético: só a superfície usada pelo importador."""

    def __init__(self, data=None, has_items=True):
        self.data = full_data() if data is None else data
        self.has_items = has_items
        self.manifest = {'generation': 'synthetic', 'schema_version': 2 if has_items else 1}
        self.closed = False

    def champion_items(self, champion, source):
        return copy.deepcopy(self.data.get((int(champion), source), []))

    def close(self):
        self.closed = True


class ExplodingSyntheticRuntime(SyntheticArenaRuntime):
    def champion_items(self, champion, source):
        raise ZeroDivisionError('synthetic unexpected failure')


def contains_item_sets(value, expected):
    if isinstance(value, dict):
        if value.get('itemSets') == expected:
            return True
        return any(contains_item_sets(v, expected) for v in value.values())
    if isinstance(value, list):
        return any(contains_item_sets(v, expected) for v in value)
    return False


def ids(block):
    return [int(item['id']) for item in block['items']]


def by_title(sets):
    return {s['title']: s for s in sets}


def other_sets():
    """Conjuntos que não são do importador de Arena: Mayhem, Blitz (inclusive com título igual)."""
    return [
        {'uid': 'synthetic-mayhem-uid-1', 'title': 'Mayhem · Yasuo', 'type': 'custom', 'map': 'any',
         'mode': 'any', 'priority': False, 'sortrank': 0, 'startedFrom': 'blank',
         'associatedChampions': [CHAMP], 'associatedMaps': [12], 'preferredItemSlots': [],
         'blocks': [{'type': 'Core', 'items': [{'id': '3031', 'count': 1}]}]},
        {'uid': 'synthetic-blitz-uid-2', 'title': 'Arena · OP.GG', 'type': 'custom', 'map': 'any',
         'mode': 'any', 'priority': False, 'sortrank': 1, 'startedFrom': 'blank',
         'associatedChampions': [CHAMP], 'associatedMaps': [], 'preferredItemSlots': [],
         'blocks': [{'type': 'Blitz', 'items': [{'id': '223006', 'count': 1}]}]},
        {'uid': 'synthetic-other-uid-3', 'title': 'Outro app', 'type': 'custom', 'map': 'any',
         'mode': 'any', 'priority': False, 'sortrank': 2, 'startedFrom': 'blank',
         'associatedChampions': [], 'associatedMaps': [], 'preferredItemSlots': [],
         'blocks': [{'type': 'x', 'items': [{'id': '1001', 'count': 2}]}]},
    ]


def own_sets(champion=CHAMP):
    return build_sets(SyntheticArenaRuntime(), champion, known(ALL_IDS))


OWN_UIDS = {s['uid'] for s in own_sets()}


class FakeLcu:
    """Dublê do cliente: fase, fila, campeão e coleção controlados pelo teste."""

    def __init__(self, *, phase='None', game_mode=None, queue_id=None, champion=0, item_sets=None,
                 catalog=None, readable=True):
        self.phase, self.game_mode, self.queue_id, self.champion = phase, game_mode, queue_id, champion
        self.readable = readable
        self.catalog = ALL_IDS if catalog is None else catalog
        self.stored = {'accountId': SID, 'itemSets': copy.deepcopy(item_sets or []), 'timestamp': 1000}
        self.puts = []
        self.gets = 0
        self.on_collection_get = None   # gancho: chamado a cada GET da coleção
        self.mutate_every_get = False

    def arena(self, phase, champion=CHAMP):
        self.phase, self.game_mode, self.queue_id, self.champion = phase, 'CHERRY', 1750, champion

    def mayhem(self, phase, champion=CHAMP):
        self.phase, self.game_mode, self.queue_id, self.champion = phase, 'KIWI', 2400, champion

    def session(self):
        if not self.readable:
            return {'phase': self.phase, 'gameData': {'queue': {}}}
        queue = {'id': self.queue_id, 'gameMode': self.game_mode} if self.game_mode else {}
        return {'phase': self.phase, 'gameData': {'queue': queue}, 'map': {'id': 30}}

    def request(self, method, path, body=None):
        if method == 'GET' and path == '/lol-gameflow/v1/gameflow-phase':
            return self.phase
        if method == 'GET' and path == '/lol-gameflow/v1/session':
            return self.session()
        if method == 'GET' and path == '/lol-champ-select/v1/session':
            if self.phase != 'ChampSelect':
                raise LcuError(404, method=method, path=path)
            return {'localPlayerCellId': 2, 'myTeam': [
                {'cellId': 0, 'championId': 86}, {'cellId': 2, 'championId': self.champion},
                {'cellId': 1, 'championId': 99}]}
        if method == 'GET' and path == '/lol-game-data/assets/v1/items.json':
            return [{'id': gid, 'name': f'n{gid}'} for gid in sorted(self.catalog)]
        if method == 'GET' and path == '/lol-summoner/v1/current-summoner':
            return {'summonerId': SID}
        if path == f'/lol-item-sets/v1/item-sets/{SID}/sets':
            return self.collection(SID) if method == 'GET' else self.put_collection(SID, body)
        raise LcuError(404, method=method, path=path)

    def account(self):
        return SID

    def collection(self, sid):
        self.gets += 1
        if self.on_collection_get:
            self.on_collection_get(self)
        if self.mutate_every_get:
            self.stored['timestamp'] += 1
            self.stored['itemSets'].append({'uid': f'synthetic-concurrent-{self.gets}', 'title': 'x',
                                            'associatedChampions': [], 'associatedMaps': [],
                                            'blocks': [{'type': 'x', 'items': [{'id': '1001', 'count': 1}]}]})
        return copy.deepcopy(self.stored)

    def put_collection(self, sid, value):
        self.puts.append(copy.deepcopy(value))
        self.stored = copy.deepcopy(value)
        return None

    # leitura
    def own(self):
        return [s for s in self.stored['itemSets'] if s.get('uid') in OWN_UIDS]

    def others(self):
        return [s for s in self.stored['itemSets'] if s.get('uid') not in OWN_UIDS]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class WatcherCase(unittest.TestCase):
    """Base: perfil temporário, relógio falso e runtime sintético injetado."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='synthetic-arena-item-sets-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {'ARAM_CARTINHA_USER_DIR': str(self.tmp)})
        env.start()
        self.addCleanup(env.stop)
        self.clock = Clock()
        patcher = mock.patch.object(item_sets.time, 'monotonic', self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runtime = SyntheticArenaRuntime()
        self.opened = []

        def open_runtime(*_a, **_k):
            self.opened.append(self.runtime)
            return self.runtime
        opener = mock.patch.object(item_sets.ArenaRuntime, 'open', side_effect=open_runtime)
        opener.start()
        self.addCleanup(opener.stop)
        self.stop = threading.Event()
        self.logs = []
        self.step_errors = []

    def watcher(self, client):
        return ArenaItemSets(self.stop, lambda: self.tmp / 'runtime-synthetic',
                             log=lambda *a, **k: self.logs.append((a, k)),
                             client_factory=lambda *a, **k: client, user_root=self.tmp)

    def step(self, watcher, client, advance=0.0):
        """Uma volta do laço. Erro levantado por step é o jeito do laço tentar de novo (item 8
        cobre o laço); aqui só se registra, e cada teste confere o efeito no cliente."""
        self.clock.now += advance
        try:
            watcher.step(client)
        except Exception as error:
            self.step_errors.append(error)

    def settle(self, watcher, client):
        """Duas leituras do mesmo campeão separadas por mais de 0,8 s."""
        self.step(watcher, client)
        self.step(watcher, client, 0.5)
        self.step(watcher, client, 0.5)

    def backups(self):
        root = self.tmp / 'arena-item-sets' / 'backups'
        return sorted(root.rglob('*.json')) if root.exists() else []


# ---------------------------------------------------------------- conteúdo (build_sets)

class SetsShapeTests(unittest.TestCase):
    """Item 5: até três conjuntos, um por fonte, ordem OP.GG, ArenaSweats, Blitz; todos os mapas."""

    def test_three_sets_in_source_order_with_titles(self):
        sets = build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS))
        self.assertEqual(TITLES, [s['title'] for s in sets])

    def test_sets_apply_to_all_maps_and_only_this_champion(self):
        # design.md: a loja da Arena só mostra associatedMaps: []
        for s in build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)):
            with self.subTest(title=s['title']):
                self.assertEqual([], s['associatedMaps'])
                self.assertEqual([CHAMP], s['associatedChampions'])

    def test_uids_are_fixed_per_source_and_shared_between_champions(self):
        first = {s['title']: s['uid'] for s in build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS))}
        second = {s['title']: s['uid'] for s in build_sets(SyntheticArenaRuntime(), OTHER_CHAMP, known(ALL_IDS))}
        self.assertEqual(first, second)
        self.assertEqual(3, len(set(first.values())))

    def test_uids_do_not_collide_with_other_apps(self):
        self.assertFalse(OWN_UIDS & {s['uid'] for s in other_sets()})

    def test_absent_source_gets_no_set_and_order_is_kept(self):
        data = full_data()
        del data[(CHAMP, 'blitz')]
        sets = build_sets(SyntheticArenaRuntime(data), CHAMP, known(ALL_IDS))
        self.assertEqual(TITLES[:2], [s['title'] for s in sets])

    def test_source_with_only_non_shop_items_gets_no_set(self):
        # só prismático, unattested e conflict -> nenhum item de loja -> sem conjunto
        data = full_data()
        data[(CHAMP, 'opgg')] = [entry('core_items', 0, [P, U, C], play=10),
                                 entry('prism_items', 0, [P], play=5),
                                 entry('last_items', 0, [U], play=5)]
        sets = build_sets(SyntheticArenaRuntime(data), CHAMP, known(ALL_IDS))
        self.assertEqual(TITLES[1:], [s['title'] for s in sets])

    def test_champion_without_data_gets_no_sets(self):
        self.assertEqual([], build_sets(SyntheticArenaRuntime({}), CHAMP, known(ALL_IDS)))


class ShopItemsOnlyTests(unittest.TestCase):
    """Item 5: só botas e lendários; prismáticos, unattested e conflict nunca entram."""

    def test_no_non_shop_item_in_any_block(self):
        for s in build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)):
            for block in s['blocks']:
                with self.subTest(title=s['title'], block=block['type']):
                    self.assertFalse({P, U, C} & set(ids(block)))
                    self.assertTrue(all(GROUPS[gid] in ('boots', 'legendary') for gid in ids(block)))

    def test_no_empty_block(self):
        for s in build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)):
            for block in s['blocks']:
                with self.subTest(title=s['title'], block=block['type']):
                    self.assertTrue(block['items'])

    def test_no_repeated_item_inside_a_block(self):
        for s in build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)):
            for block in s['blocks']:
                with self.subTest(title=s['title'], block=block['type']):
                    self.assertEqual(len(ids(block)), len(set(ids(block))))

    def test_items_unknown_to_client_are_left_out(self):
        known_set = ALL_IDS - {L[4], B2, L[10]}
        for s in build_sets(SyntheticArenaRuntime(), CHAMP, known(known_set)):
            for block in s['blocks']:
                with self.subTest(title=s['title'], block=block['type']):
                    self.assertFalse({L[4], B2, L[10]} & set(ids(block)))

    def test_block_emptied_by_unknown_items_is_dropped(self):
        # botas OP.GG: B2, B1, B3; cliente não conhece nenhuma -> sem bloco "Botas"
        known_set = ALL_IDS - {B1, B2, B3}
        opgg = by_title(build_sets(SyntheticArenaRuntime(), CHAMP, known(known_set)))['Arena · OP.GG']
        self.assertNotIn('Botas', [b['type'] for b in opgg['blocks']])
        for block in opgg['blocks']:
            self.assertTrue(block['items'])

    def test_source_whose_items_are_all_unknown_gets_no_set(self):
        data = full_data()
        data[(CHAMP, 'blitz')] = [entry('items', 0, [L[1]], pick_rate=.5),
                                  entry('items', 1, [B1], pick_rate=.4)]
        sets = build_sets(SyntheticArenaRuntime(data), CHAMP, known(ALL_IDS - {L[1], B1}))
        self.assertNotIn('Arena · Blitz', [s['title'] for s in sets])


class OpggBlocksTests(unittest.TestCase):
    """Item 5 / design.md: 3 núcleos mais jogados (com jogos), botas, "Mais comprados" (até 8)."""

    def setUp(self):
        self.opgg = by_title(build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)))['Arena · OP.GG']
        self.blocks = self.opgg['blocks']

    def test_block_order_cores_then_boots_then_most_bought(self):
        types = [b['type'] for b in self.blocks]
        self.assertEqual(5, len(types))
        self.assertEqual(['Botas', 'Mais comprados'], types[3:])

    def test_cores_are_top_three_by_play_descending(self):
        # play: pos1=120 [L3,L1,L4], pos2=80 [L5,U,L6], pos0=50 [L1,L2,P]; pos3=10 fica fora
        self.assertEqual([[L[3], L[1], L[4]], [L[5], L[6]], [L[1], L[2]]], [ids(b) for b in self.blocks[:3]])

    def test_core_headers_carry_the_number_of_games(self):
        for block, play in zip(self.blocks[:3], (120, 80, 50)):
            with self.subTest(play=play):
                self.assertIn(str(play), block['type'])

    def test_boots_block_in_source_order_without_repeats(self):
        # boots: B2, B1, B2 (repetida), B3
        self.assertEqual([B2, B1, B3], ids(self.blocks[3]))

    def test_most_bought_skips_items_shown_and_stops_at_eight(self):
        # last_items: L3 (núcleo), L10, B1 (botas), P, L11, C, L12, L13, L14, L10 (rep.), L15, L16, L17, L18...
        expected = [L[10], L[11], L[12], L[13], L[14], L[15], L[16], L[17]]
        self.assertEqual(expected, ids(self.blocks[4]))


class ArenaSweatsBlocksTests(unittest.TestCase):
    """Item 5: recommended:core, recommended:boots, item-list:legendary, na ordem da fonte."""

    def test_blocks_follow_source_lists_and_order(self):
        sweats = by_title(build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)))['Arena · ArenaSweats']
        # core: L5, P(fora), L6, L7; boots: B3, B1; legendary: L8, L9, L9(rep.), U(fora), L10
        # item-list:boots (B2) e listas prismáticas não fazem parte do conjunto
        self.assertEqual([[L[5], L[6], L[7]], [B3, B1], [L[8], L[9], L[10]]],
                         [ids(b) for b in sweats['blocks']])


class BlitzBlocksTests(unittest.TestCase):
    """Item 5: Blitz, 3 botas e 8 lendários por pick_rate desc; nada de grupo fora da loja."""

    def test_top_boots_and_legendaries_by_pick_rate(self):
        blitz = by_title(build_sets(SyntheticArenaRuntime(), CHAMP, known(ALL_IDS)))['Arena · Blitz']
        # botas: B2 .30, B3 .20, B1 .10 (B4 .05 fica fora)
        # lendários: L10 .10, L2 .09, L6 .08, L4 .07, L8 .06, L3 .05, L9 .04, L7 .03 (L5, L1 fora)
        # P .90, U .80, C .70 nunca entram
        boots = [B2, B3, B1]
        legendary = [L[10], L[2], L[6], L[4], L[8], L[3], L[9], L[7]]
        self.assertCountEqual([boots, legendary], [ids(b) for b in blitz['blocks']])


# ---------------------------------------------------------------- quando grava / mantém / remove

class WritesOnlyInArenaChampSelectTests(WatcherCase):
    """Item 1: ChampSelect de fila CHERRY, campeão do próprio jogador, estável por ~0,8 s."""

    def test_stable_champion_in_arena_champ_select_writes_three_sets(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual(1, len(client.puts))
        self.assertEqual(TITLES, [s['title'] for s in client.own()])
        self.assertTrue(all(s['associatedChampions'] == [CHAMP] for s in client.own()))

    def test_first_observation_never_writes(self):
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.step(w, client)
        self.assertEqual([], client.puts)

    def test_not_written_before_stable_time(self):
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.step(w, client)
        self.step(w, client, 0.3)
        self.step(w, client, 0.3)   # 0,6 s desde a primeira observação
        self.assertEqual([], client.puts)

    def test_champion_change_restarts_stability(self):
        client = FakeLcu()
        client.arena('ChampSelect', CHAMP)
        w = self.watcher(client)
        self.step(w, client)
        client.champion = OTHER_CHAMP
        self.step(w, client, 0.5)     # novo campeão visto agora
        self.step(w, client, 0.5)     # só 0,5 s com OTHER_CHAMP
        self.assertEqual([], client.puts)
        self.step(w, client, 0.5)     # 1,0 s estável
        self.assertEqual(1, len(client.puts))
        self.assertTrue(all(s['associatedChampions'] == [OTHER_CHAMP] for s in client.own()))

    def test_uses_local_player_cell_not_teammates(self):
        client = FakeLcu()
        client.arena('ChampSelect', CHAMP)
        w = self.watcher(client)
        self.settle(w, client)
        for s in client.own():
            self.assertNotIn(86, s['associatedChampions'])
            self.assertNotIn(99, s['associatedChampions'])

    def test_no_champion_selected_does_not_write(self):
        client = FakeLcu()
        client.arena('ChampSelect', 0)
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual([], client.puts)

    def test_mayhem_champ_select_does_not_write(self):
        client = FakeLcu()
        client.mayhem('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual([], client.own())

    def test_in_game_arena_without_sets_does_not_write(self):
        # item 2: mantém (não grava) em GameStart/InProgress/Reconnect
        for phase in ('GameStart', 'InProgress', 'Reconnect'):
            with self.subTest(phase=phase):
                client = FakeLcu()
                client.arena(phase)
                w = self.watcher(client)
                self.settle(w, client)
                self.assertEqual([], client.puts)

    def test_switching_champion_replaces_never_accumulates(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect', CHAMP)
        w = self.watcher(client)
        self.settle(w, client)
        client.champion = OTHER_CHAMP
        self.settle(w, client)
        self.assertEqual(3, len(client.own()))
        self.assertTrue(all(s['associatedChampions'] == [OTHER_CHAMP] for s in client.own()))
        self.assertEqual(other_sets(), client.others())


class KeepsDuringArenaGameTests(WatcherCase):
    """Item 2: mantém em GameStart, InProgress e Reconnect da Arena."""

    def test_sets_kept_through_game_phases(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        written = copy.deepcopy(client.stored['itemSets'])
        for phase in ('GameStart', 'InProgress', 'Reconnect', 'InProgress'):
            client.arena(phase)
            self.step(w, client, 1.0)
            self.step(w, client, 1.0)
        self.assertEqual(1, len(client.puts))
        self.assertEqual(written, client.stored['itemSets'])

    def test_opening_mid_arena_game_keeps_residue(self):
        # item 4 só remove "fora da Arena"; app aberto no meio da partida não remove
        for phase in ('GameStart', 'InProgress', 'Reconnect'):
            with self.subTest(phase=phase):
                client = FakeLcu(item_sets=other_sets() + own_sets())
                client.arena(phase)
                w = self.watcher(client)
                self.settle(w, client)
                self.assertEqual([], client.puts)


class RemovesOutsideArenaTests(WatcherCase):
    """Item 3: remove em qualquer outra fase ou fila; sessão ilegível em fase de jogo não remove."""

    def written(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual(3, len(client.own()))
        return client, w

    def test_removed_when_leaving_arena(self):
        for phase in ('None', 'Lobby', 'Matchmaking', 'ReadyCheck', 'EndOfGame', 'PreEndOfGame', 'WaitingForStats'):
            with self.subTest(phase=phase):
                client, w = self.written()
                client.phase = phase   # mesma fila CHERRY, fase fora da lista
                self.step(w, client, 1.0)
                self.assertEqual([], client.own())
                self.assertEqual(other_sets(), client.others())

    def test_removed_in_other_queue_game_phases(self):
        for phase in ('ChampSelect', 'GameStart', 'InProgress', 'Reconnect'):
            with self.subTest(phase=phase):
                client, w = self.written()
                client.mayhem(phase)
                self.step(w, client, 1.0)
                self.assertEqual([], client.own())
                self.assertEqual(other_sets(), client.others())

    def test_unreadable_session_in_game_phase_removes_nothing(self):
        for phase in ('ChampSelect', 'GameStart', 'InProgress', 'Reconnect'):
            with self.subTest(phase=phase):
                client, w = self.written()
                client.phase, client.readable = phase, False
                self.step(w, client, 1.0)
                self.step(w, client, 1.0)
                self.assertEqual(1, len(client.puts))
                self.assertEqual(3, len(client.own()))


class OpeningCleanupTests(WatcherCase):
    """Item 4: na abertura, fora da Arena, remove resíduo; sem resíduo não faz PUT."""

    def test_residue_removed_on_open_outside_arena(self):
        for phase in ('None', 'Lobby', 'EndOfGame'):
            with self.subTest(phase=phase):
                client = FakeLcu(phase=phase, game_mode='CLASSIC', queue_id=420,
                                 item_sets=other_sets()[:1] + own_sets() + other_sets()[1:])
                w = self.watcher(client)
                self.step(w, client)
                self.assertEqual([], client.own())
                self.assertEqual(other_sets(), client.others())

    def test_residue_removed_on_open_in_mayhem(self):
        client = FakeLcu(item_sets=other_sets() + own_sets())
        client.mayhem('InProgress')
        w = self.watcher(client)
        self.step(w, client)
        self.assertEqual([], client.own())

    def test_no_residue_no_put(self):
        client = FakeLcu(phase='Lobby', game_mode='CLASSIC', queue_id=420, item_sets=other_sets())
        w = self.watcher(client)
        self.step(w, client)
        self.step(w, client, 1.0)
        self.step(w, client, 1.0)
        self.assertEqual([], client.puts)


# ---------------------------------------------------------------- segurança

class OtherAppsSetsPreservedTests(WatcherCase):
    """Item 6: conjuntos de outros apps/Mayhem nunca alterados, removidos ou reordenados."""

    def test_write_keeps_other_sets_identical_and_in_order(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual(other_sets(), client.others())

    def test_set_with_same_title_but_other_uid_is_not_ours(self):
        # o Blitz usa o título "Arena · OP.GG"; identidade é o UID, não o título
        client = FakeLcu(item_sets=other_sets() + own_sets())
        client.phase = 'Lobby'
        w = self.watcher(client)
        self.step(w, client)
        self.assertIn(other_sets()[1], client.stored['itemSets'])

    def test_put_keeps_account_id(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual(SID, client.puts[0].get('accountId'))


class ConcurrentChangeTests(WatcherCase):
    """Item 6: coleção mudou entre a leitura e a escrita -> não faz PUT."""

    def test_collection_changing_between_reads_blocks_put(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        client.mutate_every_get = True   # cada GET devolve uma coleção diferente
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual([], client.puts)

    def test_collection_changing_blocks_removal_too(self):
        client = FakeLcu(phase='Lobby', item_sets=other_sets() + own_sets())
        client.mutate_every_get = True
        w = self.watcher(client)
        self.step(w, client)
        self.assertEqual([], client.puts)

    def test_champion_change_before_put_blocks_write(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect', CHAMP)
        w = self.watcher(client)
        self.step(w, client)
        self.step(w, client, 0.5)

        def swap(c):   # o jogador troca de campeão depois da leitura e antes do PUT
            c.champion = OTHER_CHAMP
        client.on_collection_get = swap
        self.step(w, client, 0.5)
        self.assertFalse(any(s['associatedChampions'] == [CHAMP] for s in client.own()))
        self.assertTrue(all(CHAMP not in s.get('associatedChampions', []) for p in client.puts
                            for s in p['itemSets'] if s.get('uid') in OWN_UIDS))


class IdempotentTests(WatcherCase):
    """Item 6: coleção já como desejado -> sem PUT."""

    def test_already_desired_no_put_on_new_watcher(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        self.settle(self.watcher(client), client)
        self.assertEqual(1, len(client.puts))
        fresh = self.watcher(client)    # app reaberto na mesma seleção
        self.settle(fresh, client)
        self.step(fresh, client, 1.0)
        self.assertEqual(1, len(client.puts))

    def test_repeated_steps_do_not_rewrite(self):
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        for _ in range(5):
            self.step(w, client, 1.0)
        self.assertEqual(1, len(client.puts))


class BackupTests(WatcherCase):
    """Item 6: backup JSON da coleção anterior em <user>/arena-item-sets/backups/<hash>/, 30 mais novos."""

    def test_backup_written_before_put_with_previous_collection(self):
        client = FakeLcu(item_sets=other_sets())
        client.arena('ChampSelect')
        previous = copy.deepcopy(client.stored)
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual(1, len(client.puts))
        files = self.backups()
        self.assertEqual(1, len(files))
        saved = json.loads(files[0].read_text(encoding='utf-8'))
        # a spec diz "JSON com a coleção anterior", sem fixar a chave: procura a coleção no JSON
        self.assertTrue(contains_item_sets(saved, previous['itemSets']))

    def test_backup_folder_is_account_hash_not_raw_id(self):
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        files = self.backups()
        self.assertTrue(files)
        folder = files[0].parent
        self.assertEqual(self.tmp / 'arena-item-sets' / 'backups', folder.parent)
        self.assertNotIn(str(SID), folder.name)

    def test_no_backup_without_put(self):
        client = FakeLcu(phase='Lobby', item_sets=other_sets())
        w = self.watcher(client)
        self.step(w, client)
        self.assertEqual([], self.backups())

    def test_keeps_only_thirty_newest(self):
        client = FakeLcu()
        client.arena('ChampSelect', CHAMP)
        w = self.watcher(client)
        self.settle(w, client)
        folder = self.backups()[0].parent
        for n in range(35):   # backups antigos (nome e mtime mais velhos)
            old = folder / f'1999010{n % 9 + 1}T0000{n:02d}.000000Z.json'
            old.write_text('{"itemSets": []}', encoding='utf-8')
            os.utime(old, (946684800 + n, 946684800 + n))
        newest_before = {p.name for p in self.backups() if not p.name.startswith('1999')}
        client.champion = OTHER_CHAMP
        self.settle(w, client)
        self.assertEqual(2, len(client.puts))
        files = self.backups()
        self.assertEqual(30, len(files))
        names = {p.name for p in files}
        self.assertTrue(newest_before <= names)
        self.assertEqual(2, len([n for n in names if not n.startswith('1999')]))


class NoItemDataTests(WatcherCase):
    """Item 7: pacote sem itens (has_items False) ou ausente -> não grava."""

    def test_pack_without_items_writes_nothing(self):
        self.runtime = SyntheticArenaRuntime(has_items=False)
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.step(w, client, 1.0)
        self.assertEqual([], client.puts)

    def test_missing_pack_writes_nothing(self):
        self.runtime = None
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.step(w, client, 1.0)
        self.assertEqual([], client.puts)

    def test_runtime_is_closed_after_use(self):
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertTrue(self.opened)
        self.assertTrue(all(r.closed for r in self.opened))


class CatalogFilterThroughClientTests(WatcherCase):
    """Item 5: o catálogo do cliente (/lol-game-data/assets/v1/items.json) decide o que é conhecido."""

    def test_items_missing_from_client_catalog_not_written(self):
        client = FakeLcu(catalog=ALL_IDS - {L[3], B2})
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.settle(w, client)
        self.assertEqual(1, len(client.puts))
        written = {int(i['id']) for s in client.own() for b in s['blocks'] for i in b['items']}
        self.assertFalse({L[3], B2} & written)


class SharedLockTests(WatcherCase):
    """Item 9: COLLECTION_LOCK preso por outra thread -> Arena espera, sem PUT."""

    def test_no_put_while_lock_held_elsewhere(self):
        client = FakeLcu()
        client.arena('ChampSelect')
        w = self.watcher(client)
        self.step(w, client)
        self.step(w, client, 0.5)
        self.clock.now += 0.5
        held, release = threading.Event(), threading.Event()

        def holder():
            with COLLECTION_LOCK:
                held.set()
                release.wait(10)
        t_hold = threading.Thread(target=holder, daemon=True)
        t_hold.start()
        self.assertTrue(held.wait(5))
        errors = []

        def run_step():
            try:
                w.step(client)
            except Exception as error:   # registra; o teste checa só o PUT
                errors.append(error)
        t_step = threading.Thread(target=run_step, daemon=True)
        t_step.start()
        t_step.join(0.5)
        try:
            self.assertEqual([], client.puts)
        finally:
            release.set()
            t_hold.join(5)
            t_step.join(5)
        # "espera": liberado o lock, a mesma volta segue e grava
        self.assertFalse(t_step.is_alive())
        self.assertEqual([], errors)
        self.assertEqual(1, len(client.puts))


# ---------------------------------------------------------------- laço (run)

class ScriptedStop(threading.Event):
    """stop.wait avança o roteiro (uma fase por volta) e o relógio; encerra no fim."""

    def __init__(self, client, clock, script):
        super().__init__()
        self.client, self.clock, self.script, self.tick = client, clock, list(script), 0

    def wait(self, timeout=None):
        self.clock.now += 1.0
        self.tick += 1
        if self.tick >= len(self.script):
            self.set()
            return True
        self.script[self.tick](self.client)
        return False


class LoopSurvivesErrorsTests(WatcherCase):
    """Item 8: erro inesperado (ex.: do runtime) não mata o laço; depois ainda remove fora da Arena."""

    def test_unexpected_runtime_error_then_removal(self):
        self.runtime = ExplodingSyntheticRuntime()
        client = FakeLcu(item_sets=other_sets() + own_sets())
        client.arena('ChampSelect')
        arena = lambda c: c.arena('ChampSelect')
        lobby = lambda c: setattr(c, 'phase', 'Lobby')
        stop = ScriptedStop(client, self.clock, [arena] * 6 + [lobby] * 4)
        w = ArenaItemSets(stop, lambda: self.tmp / 'runtime-synthetic', log=lambda *a, **k: None,
                          client_factory=lambda *a, **k: client, user_root=self.tmp)
        runner = threading.Thread(target=w.run, daemon=True)
        runner.start()
        runner.join(20)
        self.assertFalse(runner.is_alive())
        self.assertGreaterEqual(stop.tick, 6)       # passou da fase com erro
        self.assertEqual([], client.own())
        self.assertEqual(other_sets(), client.others())

    def test_client_unavailable_does_not_kill_loop(self):
        client = FakeLcu(item_sets=other_sets() + own_sets())
        real_request = client.request
        state = {'down': True}

        def request(method, path, body=None):
            if state['down']:
                raise ClientUnavailable('synthetic: cliente fechado')
            return real_request(method, path, body)
        client.request = request
        client.account = lambda: (_ for _ in ()).throw(ClientUnavailable('synthetic')) if state['down'] else SID
        real_collection = client.collection

        def collection(sid):
            if state['down']:
                raise ClientUnavailable('synthetic')
            return real_collection(sid)
        client.collection = collection
        client.phase = 'Lobby'
        up = lambda c: state.update(down=False)
        stop = ScriptedStop(client, self.clock, [lambda c: None] * 3 + [up] * 4)
        w = ArenaItemSets(stop, lambda: self.tmp / 'runtime-synthetic', log=lambda *a, **k: None,
                          client_factory=lambda *a, **k: client, user_root=self.tmp)
        runner = threading.Thread(target=w.run, daemon=True)
        runner.start()
        runner.join(20)
        self.assertFalse(runner.is_alive())
        self.assertEqual([], client.own())


if __name__ == '__main__':
    unittest.main()
