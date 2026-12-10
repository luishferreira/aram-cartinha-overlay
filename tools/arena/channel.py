"""Arena data channel on the app side: verified download, staged, swapped outside a match.

Separate from the Mayhem channel (tools/launcher/data_updates.py): own release tag
`arena-data-latest`, own index `arena-data-index.json`, own store `<user>/arena-data-packs`.
A failure here never touches Mayhem data. The pack is the runtime generation folder
(manifest.json + arena-runtime.sqlite) as a flat zip; the app verifies the zip hash, the
manifest against the index, the generation identity and the database hash before staging,
and switches only while League is not running. The previous pack is kept for recovery.

Where the app reads: the newer valid one of the local pack (<app>/data/runtime-arena: shipped
with the installer by `bundle`, or built in a source checkout) and the downloaded pack (installed app, or a checkout with
ARAM_CARTINHA_DATA_UPDATES=1), compared by when their research run was built.
"""
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import zipfile

from .runtime_reader import DATABASE, GENERATION, SCHEMA_VERSIONS, file_digest, load_generation, pointed_generation

TAG = 'arena-data-latest'
INDEX_NAME = 'arena-data-index.json'
INDEX_KIND = 'arena-cartinha-data-index'
PACK_FILES = ('manifest.json', DATABASE)
INDEX_LIMIT = 1024 * 1024
PACK_LIMIT = 100 * 1024 * 1024
FIRST_CHECK = 30          # seconds after start
CHECK_INTERVAL = 3 * 3600
RETRY_INTERVAL = 30 * 60
HASH = re.compile(r'[0-9a-f]{64}')


def repository():
    from tools.launcher.updates import REPOSITORY
    return REPOSITORY


def index_url():
    return f'https://github.com/{repository()}/releases/download/{TAG}/{INDEX_NAME}'


def asset_url(generation):
    return f'https://github.com/{repository()}/releases/download/{TAG}/arena-data-{generation}.zip'


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def created(manifest):
    """When the pack's research run was built (ISO text); '' when unknown, i.e. oldest."""
    return str((manifest or {}).get('research_built_at') or '')


OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def rank(manifest_or_entry, schema=None):
    """Which pack is newer: research date first, then the richer schema of the same research.

    The same research is published as schema 1 (cards) and schema 2 (cards + items); this app
    reads both and prefers 2. Unknown date is oldest; unknown schema counts as 1.
    """
    value = manifest_or_entry or {}
    date = value.get('created_at') if 'created_at' in value else created(value)
    found = schema if schema is not None else value.get('runtime_schema', value.get('schema_version'))
    return moment(date), found if isinstance(found, int) and not isinstance(found, bool) else 1


def replaces(candidate, current, candidate_schema=None, current_schema=None):
    """Whether `candidate` should replace `current` in this app.

    Newer by `rank`, except that a pack with items is never replaced by one without them (user
    decision, 10/12/2026): if items break for a day, the app keeps its builds and its older cards
    until a pack with items returns. `current` None means nothing is active.
    """
    if current is None:
        return True
    new, old = rank(candidate, candidate_schema), rank(current, current_schema)
    if old[1] >= 2 and new[1] < 2:
        return False
    return new > old


def moment(text):
    """An ISO instant as an aware datetime, so offsets and formats compare correctly; unknown is oldest."""
    try:
        value = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except ValueError:
        return OLDEST
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --- pack files ---------------------------------------------------------------------------

def zip_generation(directory, destination):
    """Flat zip of one generation folder, written atomically."""
    directory, destination = Path(directory), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.tmp')
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in PACK_FILES:
            archive.write(directory / name, name)
    temporary.replace(destination)
    return destination


def extract(payload, folder):
    """Exactly the pack's files; anything else rejects the whole archive."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        if sorted(names) != sorted(PACK_FILES):
            raise ValueError('Unexpected files in Arena data pack')
        if sum(info.file_size for info in archive.infolist()) > 4 * PACK_LIMIT:
            raise ValueError('Arena data pack expands beyond the size limit')
        folder.mkdir(parents=True)
        for name in names:
            with archive.open(name) as source, (folder / name).open('wb') as target:
                shutil.copyfileobj(source, target, 1024 * 1024)


# --- index --------------------------------------------------------------------------------

def select_pack(index, active_manifest=None, rejected=()):
    """Newest compatible pack strictly newer than the active one (by `rank`), or None."""
    if not isinstance(index, dict) or index.get('schema_version') != 1 or index.get('kind') != INDEX_KIND:
        raise ValueError('Unsupported Arena data index')
    active_generation = (active_manifest or {}).get('generation')
    candidates = []
    for entry in index.get('packs', []):
        try:
            generation = entry['generation']
            if entry['runtime_schema'] not in SCHEMA_VERSIONS or not GENERATION.fullmatch(generation):
                continue
            if generation == active_generation or generation in rejected:
                continue
            if not HASH.fullmatch(entry['sha256']) or not HASH.fullmatch(entry['manifest_sha256']):
                continue
            if entry['url'] != asset_url(generation):
                continue
            if (not 0 < int(entry['bytes']) <= PACK_LIMIT or moment(entry['created_at']) == OLDEST
                    or (active_manifest and not replaces(entry, active_manifest))):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        candidates.append(entry)
    return max(candidates, key=rank) if candidates else None


# --- store --------------------------------------------------------------------------------

def store_root(root=None):
    from tools.app_paths import local_root
    return local_root(root) / 'arena-data-packs'


def stage(entry, store, fetcher):
    """Download, verify and unpack one pack; returns the staged pointer."""
    store = Path(store)
    payload = fetcher(entry['url'], min(int(entry['bytes']), PACK_LIMIT))
    if len(payload) != int(entry['bytes']) or hashlib.sha256(payload).hexdigest() != entry['sha256']:
        raise ValueError('Arena data pack failed integrity verification')
    generation = entry['generation']
    runs = store / 'runs'
    runs.mkdir(parents=True, exist_ok=True)
    temporary = runs / (generation + '.partial')
    if temporary.exists():
        shutil.rmtree(temporary)
    try:
        extract(payload, temporary)
        # load_generation checks the folder name; verify under the final name's rules first.
        manifest = json.loads((temporary / 'manifest.json').read_text('utf-8'))
        if (manifest.get('generation') != generation or created(manifest) != str(entry['created_at'])
                or manifest.get('schema_version') != entry['runtime_schema']):
            raise ValueError('Arena data pack does not match the index')
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    target = runs / generation
    if target.exists():
        # Never delete the pack the app reads (or its fallback): its SQLite may be open.
        if generation in protected(store):
            shutil.rmtree(temporary, ignore_errors=True)
            raise ValueError('Arena data pack is already active in this store')
        shutil.rmtree(target)
    temporary.rename(target)
    try:
        load_generation(target, entry['manifest_sha256'], verify_database=True)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    pointer = {'generation': generation, 'manifest_sha256': entry['manifest_sha256'],
               'created_at': created(manifest)}
    atomic_json(store / 'staged.json', pointer)
    return pointer


def protected(store):
    out = set()
    for name in ('current.json', 'previous.json'):
        try:
            out.add(json.loads((Path(store) / name).read_text('utf-8')).get('generation'))
        except (OSError, ValueError, AttributeError):
            pass
    return out


def rollback(store):
    """Back to the pack active before the last switch (or to the shipped/checkout one)."""
    store = Path(store)
    current, previous = store / 'current.json', store / 'previous.json'
    if previous.exists():
        previous.replace(current)
    elif current.exists():
        current.unlink()


def activate(store):
    """Make the staged pack current; keep the previous one, drop older ones."""
    store = Path(store)
    staged = store / 'staged.json'
    value = json.loads(staged.read_text('utf-8'))
    candidate = store / 'candidate.json'
    atomic_json(candidate, {k: value[k] for k in ('generation', 'manifest_sha256')})
    load_generation(store / 'runs' / value['generation'], value['manifest_sha256'], verify_database=False)
    current = store / 'current.json'
    if current.exists():
        shutil.copyfile(current, store / 'previous.json')
    candidate.replace(current)
    staged.unlink()
    keep = {value['generation']}
    previous = store / 'previous.json'
    if previous.exists():
        keep.add(json.loads(previous.read_text('utf-8')).get('generation'))
    for folder in (store / 'runs').iterdir():
        if folder.is_dir() and folder.name not in keep:
            shutil.rmtree(folder, ignore_errors=True)
    return value['generation']


PACK_FOLDER = ('data', 'runtime-arena')


def bundle(project_root, app_folder):
    """Copy the project's active Arena pack into a built app folder (installer and portable zip).

    Optional by design: without a valid pack the app is built with Mayhem only and the result
    says why (type only, never a path of the build machine), so an Arena problem never holds back
    an app release. A partial copy is never shipped: the pack is copied and verified in a staging
    folder outside data/ and renamed into place only when complete; if a failed copy cannot be
    removed, the build stops. The installed app uses the newer of this pack and a download.
    """
    app_folder = Path(app_folder)
    try:
        source = Path(project_root).joinpath(*PACK_FOLDER)
        directory, manifest = pointed_generation(source, verify_database=True)
    except Exception as error:
        return {'arena_generation': None, 'arena_skipped': f'{type(error).__name__}: no valid Arena pack'}
    staging = app_folder / '.arena-pack-staging'
    target_root = app_folder.joinpath(*PACK_FOLDER)
    if staging.exists() or target_root.exists():
        # Not created by this copy: left as is (the build refuses an app with a stray pack).
        return {'arena_generation': None, 'arena_skipped': 'FileExistsError: Arena folder already in the app'}
    try:
        runs = staging / 'runs' / manifest['generation']
        runs.mkdir(parents=True)
        for name in PACK_FILES:
            shutil.copyfile(directory / name, runs / name)
        shutil.copyfile(source / 'current.json', staging / 'current.json')
        # The copy must read exactly like the source (pointer, manifest, identity, database).
        pointed_generation(staging, verify_database=True)
        target_root.parent.mkdir(parents=True, exist_ok=True)
        staging.rename(target_root)
    except Exception as error:
        for folder in (staging, target_root):
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                raise RuntimeError('A partial Arena pack could not be removed from the app folder') from error
        return {'arena_generation': None, 'arena_skipped': f'{type(error).__name__}: copy failed'}
    return {'arena_generation': manifest['generation'],
            'arena_manifest_sha256': file_digest(target_root / 'runs' / manifest['generation'] / 'manifest.json'),
            'arena_research_built_at': created(manifest)}


def downloads_enabled():
    return getattr(sys, 'frozen', False) or os.environ.get('ARAM_CARTINHA_DATA_UPDATES') == '1'


def valid_root(root):
    """(root, manifest) when <root>/current.json names a valid pack, else None."""
    try:
        return Path(root), pointed_generation(root, verify_database=False)[1]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def active_root(checkout_root, user_root=None):
    """The folder ArenaRuntime.open should read: the newer valid pack, or the checkout folder."""
    checkout = valid_root(checkout_root)
    downloaded = valid_root(store_root(user_root)) if downloads_enabled() else None
    # Neither side is "active" here: a pack with items wins over one without, whichever is newer;
    # otherwise the newer by rank, and on a tie the shipped one.
    if downloaded and (checkout is None or replaces(downloaded[1], checkout[1])
                       or (rank(downloaded[1])[1] >= 2 > rank(checkout[1])[1])):
        return downloaded[0]
    return Path(checkout_root)


def league_running():
    from tools.launcher.data_updates import league_game_running
    return league_game_running()


class ArenaDataUpdates:
    """Background check every few hours; a staged pack is applied only while League is closed."""

    def __init__(self, stop, checkout_root, *, user_root=None, fetcher=None, game_running=league_running,
                 log=lambda *a, **k: None):
        if fetcher is None:
            from tools.launcher.updates import fetch as fetcher
        self.stop, self.checkout_root, self.fetcher = stop, Path(checkout_root), fetcher
        self.user_root = user_root   # app root for local_root(); the store is resolved once
        self.store = store_root(user_root)
        self.game_running, self.log = game_running, log
        self.rejected = set()
        self.lock = threading.Lock()
        self.value = {'state': 'idle', 'error_type': None}
        self.applied = 0   # bumped on every switch; the app shell re-opens the Arena pack

    def snapshot(self):
        with self.lock:
            return dict(self.value)

    def set(self, state, error=None):
        with self.lock:
            self.value = {'state': state, 'error_type': type(error).__name__ if error else None}
        self.log('arena_data_update', state=state, error_type=type(error).__name__ if error else None)

    def start(self):
        if downloads_enabled():
            threading.Thread(target=self.run, daemon=True, name='arena-data-updates').start()

    def run(self):
        delay = FIRST_CHECK
        while not self.stop.wait(delay):
            delay = CHECK_INTERVAL if self.check() else RETRY_INTERVAL
            while (self.store / 'staged.json').exists() and not self.stop.is_set():
                if self.apply_if_idle() or self.stop.wait(30):
                    break

    def check(self):
        try:
            if (self.store / 'staged.json').exists():
                return True
            active = valid_root(self.active())
            index = json.loads(self.fetcher(index_url(), INDEX_LIMIT))
            entry = select_pack(index, active[1] if active else None, self.rejected)
            if entry is None:
                self.set('current')
                return True
            self.set('downloading')
            self.store.mkdir(parents=True, exist_ok=True)
            try:
                stage(entry, self.store, self.fetcher)
            except ValueError:
                self.rejected.add(entry['generation'])
                raise
            self.set('staged')
            return True
        except Exception as error:
            self.set('error', error)
            return False

    def active(self):
        return active_root(self.checkout_root, self.user_root)

    def apply_if_idle(self):
        """Switch only while the match process is closed, so a match never mixes two packs.

        The League *client* may be open (champion select included): Arena reads its data only
        inside a match. With no valid pack at all (a build without Arena data, or a damaged
        shipped pack) there is nothing to mix, so the first download is applied right away.
        """
        if valid_root(self.active()) is not None:
            try:
                running = self.game_running()
            except Exception:
                running = True   # unknown counts as running: never swap data on a guess
            if running:
                return False
        try:
            generation = activate(self.store)
        except Exception as error:
            self.set('error', error)
            return False
        from .runtime_reader import ArenaRuntime
        runtime = ArenaRuntime.open(self.store, verify_database=True)
        if runtime is None:   # applied but unreadable: back to the previous pack, never again
            self.rejected.add(generation)
            rollback(self.store)
            self.set('error', ValueError('applied Arena pack could not be opened'))
            return False
        runtime.close()
        with self.lock:
            self.applied += 1
        self.set('applied')
        self.log('arena_data_applied', generation=generation)
        return True
