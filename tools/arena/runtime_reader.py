"""Read-only access to the Arena runtime pack, for the app.

Depends only on the standard library: the app never loads the research pipeline or the
collectors. A pack that is missing, unsupported or does not match its pointer/manifest is
refused by `load_generation`; `ArenaRuntime.open` turns that into "no Arena data" instead of an
exception. A card a source does not list for a champion has no entry for that source:
undefined, never zero and never a veto (OP.GG publishes only its top 15 per rarity).

Pack schemas: 1 has cards only; 2 adds the items (builds) each source publishes, in the
source's own lists and order. This reader opens both; with schema 1 there are no items.
"""
import hashlib
import json
import re
import sqlite3
from pathlib import Path

KIND = 'arena-runtime-data'
SCHEMA_VERSION = 2            # the newest pack this app reads (cards + items)
SCHEMA_VERSIONS = (1, 2)      # 1: cards only, still published for apps before items
DATABASE = 'arena-runtime.sqlite'
GENERATION = re.compile(r'[0-9a-f]{24}')
IDENTITY_FIELDS = ('schema_version', 'research_run', 'research_database_sha256', 'code')


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def file_digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def generation_id(identity):
    return hashlib.sha256(dumps({k: identity[k] for k in IDENTITY_FIELDS}).encode('utf-8')).hexdigest()[:24]


def connect_ro(path):
    """Read-only SQLite; the path goes through as_uri so '#' or '%' in folders stay literal."""
    connection = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, check_same_thread=False)
    connection.execute('PRAGMA query_only=ON')
    return connection


def load_generation(directory, expected_manifest_sha256=None, verify_database=True):
    """The manifest of a pack folder, after the checks the app can afford."""
    directory = Path(directory)
    manifest_path = directory / 'manifest.json'
    if expected_manifest_sha256 is not None and file_digest(manifest_path) != expected_manifest_sha256:
        raise ValueError('Arena runtime manifest differs from its pointer')
    manifest = json.loads(manifest_path.read_text('utf-8'))
    if manifest.get('kind') != KIND or manifest.get('schema_version') not in SCHEMA_VERSIONS:
        raise ValueError('Unsupported Arena runtime pack')
    generation = manifest.get('generation')
    if not isinstance(generation, str) or not GENERATION.fullmatch(generation) or generation != directory.name:
        raise ValueError('Arena runtime generation does not match its folder')
    if generation_id(manifest) != generation:
        raise ValueError('Arena runtime generation does not match its identity')
    if verify_database and file_digest(directory / DATABASE) != manifest.get('database_sha256'):
        raise ValueError('Arena runtime database differs from its manifest')
    return manifest


def pointed_generation(root, verify_database=True):
    """(folder, manifest) named by <root>/current.json, verified against the pointer."""
    root = Path(root)
    pointer = json.loads((root / 'current.json').read_text('utf-8'))
    generation = pointer.get('generation')
    if not isinstance(generation, str) or not GENERATION.fullmatch(generation):
        raise ValueError('Invalid Arena runtime pointer')
    directory = root / 'runs' / generation
    return directory, load_generation(directory, pointer.get('manifest_sha256'), verify_database)


def game_id(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class ArenaRuntime:
    """Per-source evidence for a champion and the offered cards. Use `open` from the app."""

    def __init__(self, directory, manifest=None):
        directory = Path(directory)
        self.manifest = manifest or load_generation(directory)
        self.connection = connect_ro(directory / DATABASE)

    @classmethod
    def open(cls, root, verify_database=True):
        """The active pack, or None when there is none or it fails its checks (app shows no Arena data).

        verify_database=False skips hashing the database (pointer, manifest and identity are still
        checked), for opening on the UI thread during a match.
        """
        try:
            directory, manifest = pointed_generation(root, verify_database)
            return cls(directory, manifest)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            return None

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _champion_key(self, champion):
        gid = game_id(champion)
        if gid is None:
            return None
        row = self.connection.execute('SELECT champion_key FROM champions WHERE champion_id = ?',
                                      (f'champion:game:{gid}',)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _entry(value, unit, patch, scope, details):
        return {'value': value, 'unit': unit, 'patch': patch, 'scope': scope, 'scope_details': json.loads(details)}

    def champion(self, champion):
        """{source: {metric: entry}} for the sources that cover the champion; {} when unknown."""
        key = self._champion_key(champion)
        out = {}
        if key is None:
            return out
        for source, metric, unit, patch, scope, details, value in self.connection.execute(
                'SELECT s.source, m.metric, m.unit, k.patch, k.scope_id, k.details, v.value FROM champion_values v '
                'JOIN metrics m USING (metric_key) JOIN sources s ON s.source_key = m.source_key '
                'JOIN scopes k ON k.scope_key = v.scope_key WHERE v.champion_key = ?', (key,)):
            out.setdefault(source, {})[metric] = self._entry(value, unit, patch, scope, details)
        return out

    def sources_for(self, champion):
        """Sources that publish data for this champion; a card missing in one of them is 'not listed'."""
        key = self._champion_key(champion)
        if key is None:
            return []
        return sorted(r[0] for r in self.connection.execute(
            'SELECT DISTINCT s.source FROM champion_values v JOIN metrics m USING (metric_key) '
            'JOIN sources s ON s.source_key = m.source_key WHERE v.champion_key = ?', (key,)))

    def augment_names(self):
        """[(game id, name_en, name_pt)] of every Arena card in the pack (the Arena set only)."""
        # Only the game namespace: a card whose identity stayed uncertain (arena-augment:<source>:<id>)
        # must never be read as the game card with the same number.
        return self.connection.execute("SELECT game_id, name_en, name_pt FROM augments "
                                       "WHERE augment_id LIKE 'arena-augment:game:%' AND game_id IS NOT NULL "
                                       "ORDER BY game_id").fetchall()

    def item_names(self):
        """[(game id, name_en, name_pt)] of every item in the pack (empty without items)."""
        if not self.has_items:
            return []
        # Only the game namespace, as with the cards: a source-namespaced item is never read on screen.
        return self.connection.execute("SELECT game_id, name_en, name_pt FROM items "
                                       "WHERE item_id LIKE 'item:game:%' AND game_id IS NOT NULL "
                                       "ORDER BY game_id").fetchall()

    def champion_cards(self, champion, source):
        """Every card one source lists for the champion, same shape as `augments`."""
        key = self._champion_key(champion)
        if key is None:
            return {}
        ids = [r[0] for r in self.connection.execute(
            'SELECT DISTINCT g.game_id FROM augment_values v JOIN augments g USING (augment_key) '
            'JOIN metrics m USING (metric_key) JOIN sources s ON s.source_key = m.source_key '
            'WHERE v.champion_key = ? AND s.source = ? AND g.game_id IS NOT NULL', (key, source))]
        return self.augments(champion, ids) if ids else {}

    def augments(self, champion, augment_ids):
        """{augment game id: {'name_en', 'name_pt', 'opgg_rarity', 'arenasweats_kind', 'sources': {...}}}.

        Only known cards appear; a source without an entry for a card did not list it.
        """
        ids = [gid for gid in (game_id(a) for a in augment_ids) if gid is not None]
        out = {}
        if not ids:
            return out
        names = [f'arena-augment:game:{i}' for i in ids]
        marks = ','.join('?' * len(ids))
        for gid, name_en, name_pt, rarity, kind in self.connection.execute(
                f'SELECT game_id, name_en, name_pt, opgg_rarity, arenasweats_kind FROM augments '
                f'WHERE augment_id IN ({marks})', names):
            out[gid] = {'name_en': name_en, 'name_pt': name_pt, 'opgg_rarity': rarity,
                        'arenasweats_kind': kind, 'sources': {}}
        key = self._champion_key(champion)
        if key is None:
            return out
        for gid, source, metric, unit, patch, scope, details, value in self.connection.execute(
                'SELECT g.game_id, s.source, m.metric, m.unit, k.patch, k.scope_id, k.details, v.value '
                'FROM augment_values v JOIN augments g USING (augment_key) JOIN metrics m USING (metric_key) '
                'JOIN sources s ON s.source_key = m.source_key JOIN scopes k ON k.scope_key = v.scope_key '
                f'WHERE v.champion_key = ? AND g.augment_id IN ({marks})', [key, *names]):
            out[gid]['sources'].setdefault(source, {})[metric] = self._entry(value, unit, patch, scope, details)
        return out

    # --- items (schema 2) -------------------------------------------------------------------

    @property
    def has_items(self):
        """Whether this pack carries items at all (schema 2); schema 1 packs show "no builds"."""
        return self.manifest.get('schema_version', 1) >= 2

    def champion_items(self, champion, source):
        """The item lists one source publishes for the champion, in the source's order.

        [{'list', 'position', 'items': [{'game_id', 'item_id', 'name_en', 'name_pt', 'group'}],
          'metrics': {metric: entry}, 'lists': {list sizes, original labels, note}}]. `lists` comes
        from the source's item scope. An item a source does not list is absent (not listed),
        never zero. Empty when the pack has no items or the source does not cover the champion.
        """
        key = self._champion_key(champion)
        if key is None or not self.has_items:
            return []
        entries = {}
        for entry_key, list_name, position, patch, scope, details, lists in self.connection.execute(
                'SELECT e.entry_key, e.list, e.position, k.patch, k.scope_id, k.details, i.details FROM item_entries e '
                'JOIN sources s ON s.source_key = e.source_key JOIN scopes k ON k.scope_key = e.scope_key '
                'LEFT JOIN item_scopes i ON i.scope_key = e.scope_key '
                'WHERE e.champion_key = ? AND s.source = ? ORDER BY e.list, e.position, e.entry_key', (key, source)):
            entries[entry_key] = {'list': list_name, 'position': position, 'items': [], 'metrics': {},
                                  'lists': json.loads(lists) if lists else None,
                                  '_scope': (patch, scope, details)}
        if not entries:
            return []
        marks = ','.join('?' * len(entries))
        for entry_key, game, item_id, name_en, name_pt, group in self.connection.execute(
                'SELECT m.entry_key, i.game_id, i.item_id, i.name_en, i.name_pt, i.item_group FROM item_entry_items m '
                f'JOIN items i USING (item_key) WHERE m.entry_key IN ({marks}) ORDER BY m.entry_key, m.slot',
                list(entries)):
            entries[entry_key]['items'].append({'game_id': game, 'item_id': item_id, 'name_en': name_en,
                                                'name_pt': name_pt, 'group': group})
        for entry_key, metric, unit, value in self.connection.execute(
                'SELECT v.entry_key, m.metric, m.unit, v.value FROM item_values v JOIN metrics m USING (metric_key) '
                f'WHERE v.entry_key IN ({marks})', list(entries)):
            patch, scope, details = entries[entry_key]['_scope']
            entries[entry_key]['metrics'][metric] = self._entry(value, unit, patch, scope, details)
        out = []
        for entry in entries.values():
            entry.pop('_scope')
            out.append(entry)
        return out
