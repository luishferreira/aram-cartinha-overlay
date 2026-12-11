"""Arena item sets in the LoL client: one per source for the selected Arena champion.

Separate from the Mayhem importer (tools/items): own UIDs, backups and checks; it only shares the
local-client HTTP helper (tools.items.lcu). Measured on 10/12/2026 (docs/arena/design.md): the Arena
shop shows only sets for all maps (`associatedMaps: []`), never sets tied to map 30. So the sets
exist only while the client is in an Arena game: written in Arena champion select, removed as soon
as the client is anywhere else, so they do not show up in Mayhem or other queues.

Content, per source and in its own order/metric (no mixing): only shop items (boots and legendary,
as attested by the sources; prismatics come from offers and are not bought). An item the installed
client does not know is left out.
"""
from datetime import datetime, timezone
import copy
import hashlib
import json
import threading
import time
import uuid

from tools.app_paths import local_root
from tools.items.lcu import COLLECTION_LOCK, Lcu, ClientUnavailable, LcuError
from .mode import ARENA_GAME_MODE, queue_game_mode
from .runtime_reader import ArenaRuntime

NAMESPACE = uuid.UUID('62832cbc-81fd-4418-b055-a30c2c50a14e')
SOURCES = (('opgg', 'OP.GG'), ('arenasweats', 'ArenaSweats'), ('blitz', 'Blitz'))
UIDS = {source: str(uuid.uuid5(NAMESPACE, f'arena-item-set:{source}')) for source, _ in SOURCES}
OWNED = frozenset(UIDS.values())
SHOP_GROUPS = ('legendary', 'boots')
BLOCK_SIZE = 8
CORES = 3
# Phases of an Arena game in which the sets stay; anything else removes them.
GAME_PHASES = ('ChampSelect', 'GameStart', 'InProgress', 'Reconnect')
STABLE_SECONDS = .8
BACKUPS_KEPT = 30


def value(entry, metric):
    found = entry['metrics'].get(metric)
    return found['value'] if found else None


def shop_ids(entries, seen=()):
    """Shop item ids of the entries, in order, without repeats nor ids in `seen`."""
    result, seen = [], set(seen)
    for entry in entries:
        for item in entry['items']:
            gid = item['game_id']
            if item['group'] in SHOP_GROUPS and gid not in seen:
                seen.add(gid)
                result.append(gid)
    return result


def listed(entries, name):
    return sorted((e for e in entries if e['list'] == name), key=lambda e: (e['position'] is None, e['position'] or 0))


def opgg_blocks(entries):
    cores = sorted(listed(entries, 'core_items'), key=lambda e: -(value(e, 'play') or 0))[:CORES]
    blocks, seen = [], []
    for number, entry in enumerate(cores, 1):
        ids = shop_ids([entry])
        if ids:
            play = value(entry, 'play')
            blocks.append((f'Núcleo {number} · {play:g} jogos' if play is not None else f'Núcleo {number}', ids))
            seen += ids
    boots = shop_ids(listed(entries, 'boots'))
    blocks.append(('Botas', boots))
    blocks.append(('Mais comprados', shop_ids(listed(entries, 'last_items'), seen + boots)[:BLOCK_SIZE]))
    return blocks


def arenasweats_blocks(entries):
    core = shop_ids(listed(entries, 'recommended:core'))
    legendary = [e for e in listed(entries, 'item-list:legendary') if shop_ids([e], core)][:BLOCK_SIZE]
    tiers = list(dict.fromkeys(value(e, 'tier') for e in legendary if value(e, 'tier')))
    return [('Build recomendada', core),
            ('Botas recomendadas', shop_ids(listed(entries, 'recommended:boots'))),
            ('Lendários · tier ' + '/'.join(tiers) if tiers else 'Lendários', shop_ids(legendary, core))]


def blitz_blocks(entries):
    by_pick = sorted(entries, key=lambda e: -(value(e, 'pick_rate') or 0))
    boots = [e for e in by_pick if any(i['group'] == 'boots' for i in e['items'])]
    legendary = [e for e in by_pick if any(i['group'] == 'legendary' for i in e['items'])]
    return [('Botas mais escolhidas', shop_ids(boots)[:3]),
            ('Lendários mais escolhidos', shop_ids(legendary)[:BLOCK_SIZE])]


BLOCKS = {'opgg': opgg_blocks, 'arenasweats': arenasweats_blocks, 'blitz': blitz_blocks}


def build_sets(runtime, champion_id, known_ids=None):
    """The sets for one champion, OP.GG first; a source without shop items gets no set."""
    result = []
    for rank, (source, label) in enumerate(SOURCES):
        blocks = []
        for title, ids in BLOCKS[source](runtime.champion_items(champion_id, source)):
            ids = [i for i in ids if known_ids is None or str(i) in {str(k) for k in known_ids}]
            if ids:
                blocks.append({'type': title, 'items': [{'id': str(i), 'count': 1} for i in ids]})
        if blocks:
            result.append({'uid': UIDS[source], 'title': f'Arena · {label}', 'type': 'custom', 'map': 'any',
                           'mode': 'any', 'priority': False, 'sortrank': rank, 'startedFrom': 'blank',
                           'associatedChampions': [int(champion_id)], 'associatedMaps': [],
                           'preferredItemSlots': [], 'blocks': blocks})
    return result


def projection(item_set):
    return {'uid': item_set.get('uid'), 'title': item_set.get('title'),
            'associatedChampions': sorted(item_set.get('associatedChampions', [])),
            'associatedMaps': sorted(item_set.get('associatedMaps', [])),
            'blocks': [{'type': b.get('type'), 'items': [{'id': str(i.get('id')), 'count': i.get('count', 1)}
                                                       for i in b.get('items', [])]}
                       for b in item_set.get('blocks', [])]}


def validate_collection(collection):
    if not isinstance(collection, dict) or not isinstance(collection.get('itemSets'), list) \
            or not collection.get('accountId'):
        raise ValueError('Unexpected LCU item set collection')
    uids = [s.get('uid') if isinstance(s, dict) else None for s in collection['itemSets']]
    if any(not isinstance(uid, str) or not uid for uid in uids) or len(uids) != len(set(uids)):
        raise ValueError('Ambiguous existing item set identities')


def signature(collection):
    text = json.dumps({'accountId': collection['accountId'], 'itemSets': collection['itemSets']},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def owned_sets(collection):
    return [s for s in collection['itemSets'] if s['uid'] in OWNED]


def replaced(collection, desired):
    """The collection with our sets swapped for `desired`; every other set kept as is, in order."""
    if any(s['uid'] not in OWNED for s in desired):
        raise ValueError('Attempt to manage a foreign UID')
    result = copy.deepcopy(collection)
    result['itemSets'] = [s for s in result['itemSets'] if s['uid'] not in OWNED] + copy.deepcopy(desired)
    return result


def own_champion(client):
    session = client.request('GET', '/lol-champ-select/v1/session')
    cell = session.get('localPlayerCellId') if isinstance(session, dict) else None
    own = [m for m in (session.get('myTeam') or []) if isinstance(m, dict) and m.get('cellId') == cell] \
        if isinstance(session, dict) else []
    champion = own[0].get('championId') if len(own) == 1 else None
    return champion if isinstance(champion, int) and champion > 0 else None


class ArenaItemSets:
    def __init__(self, stop, runtime_root, *, log=lambda *a, **k: None, client_factory=Lcu, user_root=None):
        self.stop, self.runtime_root, self.log, self.client_factory = stop, runtime_root, log, client_factory
        self.folder = local_root(user_root) / 'arena-item-sets'
        self.present = None      # our sets in the client: None = unknown, else True/False
        self.pending, self.began, self.synced = None, 0.0, None
        self.known = None        # item ids of the installed client
        self.status_signature = None
        self.delay = 1

    def status(self, state, **fields):
        current = json.dumps({'state': state, **fields}, sort_keys=True)
        if current != self.status_signature:
            self.status_signature = current
            self.log('arena_item_sets', state=state, **fields)

    def run(self):
        client = None
        while not self.stop.is_set():
            delay = 1
            try:
                client = client or self.client_factory()
                self.step(client)
            except ClientUnavailable:
                client, self.present, self.pending, self.synced, self.known = None, None, None, None, None
                delay = 5
            except Exception as error:   # never let the thread die: removal is the safety path
                delay = 8
                self.synced = None
                self.status('error', error_type=type(error).__name__, detail=str(error)[:300])
            else:
                delay = self.delay
            self.stop.wait(delay)

    def step(self, client):
        phase = client.request('GET', '/lol-gameflow/v1/gameflow-phase')
        self.delay = 1
        arena = False
        if phase in GAME_PHASES:
            mode = queue_game_mode(client.request('GET', '/lol-gameflow/v1/session'))
            if mode is None:
                return       # unreadable for a moment: never remove mid-game on a blip
            arena = mode == ARENA_GAME_MODE
        if not arena:
            self.pending, self.synced = None, None
            if self.present is not False:
                self.status('removed' if self.write(client, []) else 'idle')
            return
        if phase != 'ChampSelect':
            self.delay = 5   # in game: only waiting for it to end
            return
        champion = own_champion(client)
        if champion is None:
            return
        if self.pending != champion:
            self.pending, self.began = champion, time.monotonic()
            return
        if champion == self.synced or time.monotonic() - self.began < STABLE_SECONDS:
            return
        runtime = ArenaRuntime.open(self.runtime_root(), verify_database=False)
        if runtime is None:
            self.synced = champion
            self.status('no_item_data', champion_id=champion)
            return
        try:
            self.sync(client, runtime, champion)
        finally:
            runtime.close()

    def sync(self, client, runtime, champion):
        if not runtime.has_items:
            self.synced = champion
            self.status('no_item_data', champion_id=champion)
            return
        if self.known is None:
            catalog = client.request('GET', '/lol-game-data/assets/v1/items.json')
            if not isinstance(catalog, list):
                raise ValueError('Unexpected client item catalog')
            self.known = {str(i['id']) for i in catalog if isinstance(i, dict) and 'id' in i}
        desired = build_sets(runtime, champion, self.known)
        guard = lambda: (not self.stop.is_set() and client.request('GET', '/lol-gameflow/v1/gameflow-phase') == 'ChampSelect'
                         and own_champion(client) == champion)
        changed = self.write(client, desired, guard)
        self.synced = champion
        self.status('imported', champion_id=champion, sets=len(desired), changed=changed,
                    generation=runtime.manifest.get('generation'))

    def write(self, client, desired, guard=None):
        """Swap our sets for `desired` (empty removes them); False when nothing had to change."""
        with COLLECTION_LOCK:
            return self._write(client, desired, guard)

    def _write(self, client, desired, guard):
        sid = client.account()
        before = client.collection(sid)
        validate_collection(before)
        wanted = {s['uid']: projection(s) for s in desired}
        if {s['uid']: projection(s) for s in owned_sets(before)} == wanted:
            self.present = bool(desired)
            return False
        merged = replaced(before, desired)
        latest = client.collection(sid)
        validate_collection(latest)
        if signature(latest) != signature(before):
            raise RuntimeError('Item sets changed concurrently; retrying')
        self.backup(before)
        if client.account() != sid:
            raise RuntimeError('LoL account changed before writing')
        if guard is not None and not guard():
            raise RuntimeError('Arena selection changed before writing; waiting for the new one')
        merged['timestamp'] = max(int(time.time() * 1000), int(before.get('timestamp', 0)) + 1)
        client.put_collection(sid, merged)
        after = client.collection(sid)
        validate_collection(after)
        actual = {s['uid']: s for s in after['itemSets']}
        if {s['uid']: projection(s) for s in owned_sets(after)} != wanted:
            raise RuntimeError('Client did not keep the Arena item sets as written')
        foreign = [s for s in before['itemSets'] if s['uid'] not in OWNED]
        if any(s['uid'] not in actual or projection(actual[s['uid']]) != projection(s) for s in foreign):
            raise RuntimeError('Other item sets changed while writing the Arena ones')
        self.present = bool(desired)
        return True

    def backup(self, collection):
        account = hashlib.sha256(str(collection['accountId']).encode()).hexdigest()[:16]
        folder = self.folder / 'backups' / account
        folder.mkdir(parents=True, exist_ok=True)
        name = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + '.json'
        (folder / name).write_text(json.dumps({'before': collection, 'owned_uids': sorted(OWNED)},
                                              ensure_ascii=False), encoding='utf-8')
        for old in sorted(folder.glob('*.json'))[:-BACKUPS_KEPT]:
            old.unlink()


def start(stop, runtime_root, log):
    watcher = ArenaItemSets(stop, runtime_root, log=log)
    threading.Thread(target=watcher.run, daemon=True, name='arena-item-sets').start()
    return watcher
