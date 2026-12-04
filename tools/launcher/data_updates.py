"""Daily data packs without an app release: verified download, staged, swapped between matches.

The data job publishes data-index.json and data-<generation>.zip on the fixed
'data-latest' release of this repository. The app downloads a newer compatible pack in the
background, verifies the zip hash and every file against the pack manifest, and keeps it
staged; the launcher switches to it only while no champion select or match is running, so
one match never mixes two data generations. The previous pack is kept for recovery.
"""
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import zipfile

from tools.launcher.updates import REPOSITORY, fetch, version
from tools.live.data_paths import (SUPPORTED_PACK_VERSIONS, active_pack, downloaded_pack, instant,
                                   load_pack, pack_created, pointed_pack, store_root)
from tools.version import APP_VERSION

INDEX_URL = f'https://github.com/{REPOSITORY}/releases/download/data-latest/data-index.json'
ASSET_PREFIX = f'https://github.com/{REPOSITORY}/releases/download/'
INDEX_LIMIT = 1024*1024
PACK_LIMIT = 200*1024*1024
FIRST_CHECK = 20          # seconds after start
CHECK_INTERVAL = 3*3600   # while the app stays open
RETRY_INTERVAL = 30*60    # after a failed check or download
GENERATION = re.compile('[0-9a-f]{24}')


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    temporary.replace(path)


def select_pack(index, active_manifest=None, app_version=APP_VERSION):
    """Newest compatible pack strictly newer than the active one, or None."""
    if index.get('schema_version')!=1 or index.get('kind')!='aram-cartinha-data-index':
        raise ValueError('Unsupported data index')
    current = pack_created(active_manifest or {})
    active_generation = (active_manifest or {}).get('generation')
    candidates = []
    for entry in index.get('packs',[]):
        try:
            if entry['pack_version'] not in SUPPORTED_PACK_VERSIONS:
                continue
            if version(entry['min_app_version'])>version(app_version):
                continue
            if not GENERATION.fullmatch(entry['generation']) or entry['generation']==active_generation:
                continue
            if not re.fullmatch('[0-9a-f]{64}',entry['sha256']) or not re.fullmatch('[0-9a-f]{64}',entry['manifest_sha256']):
                continue
            if not re.fullmatch(re.escape(ASSET_PREFIX)+r'[A-Za-z0-9._-]+/data-'+entry['generation']+r'\.zip',entry['url']):
                continue
            if not 0<int(entry['bytes'])<=PACK_LIMIT or instant(entry['created_at'])<=current:
                continue
        except (KeyError,TypeError,ValueError):
            continue
        candidates.append(entry)
    return max(candidates,key=lambda e:instant(e['created_at'])) if candidates else None


def extract(payload, folder):
    """Only the flat files of a pack; anything else rejects the whole archive."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        if 'manifest.json' not in names:
            raise ValueError('Data pack has no manifest')
        for name in names:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',name):
                raise ValueError('Unexpected file in data pack')
        if sum(info.file_size for info in archive.infolist())>4*PACK_LIMIT:
            raise ValueError('Data pack expands beyond the size limit')
        folder.mkdir(parents=True)
        for name in names:
            with archive.open(name) as source, (folder/name).open('wb') as target:
                shutil.copyfileobj(source,target,1024*1024)


def stage(entry, store, fetcher=fetch):
    """Download, verify and unpack one pack into the store; returns the staged pointer."""
    store = Path(store)
    payload = fetcher(entry['url'],min(int(entry['bytes']),PACK_LIMIT))
    if len(payload)!=int(entry['bytes']) or hashlib.sha256(payload).hexdigest()!=entry['sha256']:
        raise ValueError('Data pack failed integrity verification')
    generation = entry['generation']
    runs = store/'runs'
    runs.mkdir(parents=True,exist_ok=True)
    target = runs/generation
    temporary = runs/(generation+'.partial')
    if temporary.exists():
        shutil.rmtree(temporary)
    try:
        extract(payload,temporary)
        manifest = load_pack(temporary,entry['manifest_sha256'],verify_files=True)
        # created_at too: an index promising a newer pack than the one it serves would make the
        # app download it again on every check.
        if (manifest['generation']!=generation or manifest.get('version') not in SUPPORTED_PACK_VERSIONS
                or pack_created(manifest)!=instant(entry['created_at'])):
            raise ValueError('Data pack does not match the index')
    except Exception:
        shutil.rmtree(temporary,ignore_errors=True)  # A failed download leaves nothing behind.
        raise
    if target.exists():
        shutil.rmtree(target)
    temporary.rename(target)
    pointer = {'generation':generation,'manifest_sha256':entry['manifest_sha256'],
               'created_at':pack_created(manifest)}
    atomic_json(store/'staged.json',pointer)
    return pointer


def activate(store):
    """Make the staged pack current; keep the previous one, drop older ones."""
    store = Path(store)
    staged = store/'staged.json'
    value = json.loads(staged.read_text('utf8'))
    candidate = store/'candidate.json'
    atomic_json(candidate,{k:value[k] for k in ('generation','manifest_sha256')})
    pointed_pack(candidate,verify_files=False)
    current = store/'current.json'
    if current.exists():
        shutil.copyfile(current,store/'previous.json')
    candidate.replace(current)
    staged.unlink()
    keep = {value['generation']}
    previous = store/'previous.json'
    if previous.exists():
        keep.add(json.loads(previous.read_text('utf8'))['generation'])
    for folder in (store/'runs').iterdir():
        if folder.is_dir() and folder.name not in keep:
            shutil.rmtree(folder,ignore_errors=True)
    return value['generation']


def rollback(store):
    """Back to the pack that was active before the last switch (or to the bundled one)."""
    store = Path(store)
    current, previous = store/'current.json', store/'previous.json'
    if previous.exists():
        previous.replace(current)
    elif current.exists():
        current.unlink()


def league_game_running():
    from tools.system_process import run
    tasklist = str(Path(os.environ.get('SystemRoot','C:/Windows'))/'System32/tasklist.exe')
    result = run([tasklist,'/FI','IMAGENAME eq League of Legends.exe','/FO','CSV','/NH'],
                 capture_output=True,text=True,timeout=5,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        return True  # Unknown counts as running: never swap data on a guess.
    return 'league of legends.exe' in result.stdout.lower()


def may_apply(selection_state, game_running):
    """No champion select, match or unknown client state: only then may the data change."""
    return selection_state in ('connected','offline') and not game_running


def describe(manifest):
    """'Dados de 25/11 · 16.23' from the pack's own metadata; None when it has none."""
    metadata = (manifest or {}).get('source_metadata') or {}
    try:
        created = datetime.fromisoformat(str(metadata.get('created_at') or ''))
    except ValueError:
        return None
    if created.tzinfo is not None:
        created = created.astimezone()  # The player's own date, not UTC.
    text = f'Dados de {created:%d/%m}'
    # The primary source's own patch label, as published (16.xx and 26.xx are not merged).
    patches = ((metadata.get('sources') or {}).get('aramkit') or {}).get('patches') or []
    return text+(f' · {patches[0]}' if len(patches)==1 else '')


class DataUpdateService:
    def __init__(self, root, *, demo=False, fetcher=fetch, game_running=league_game_running):
        self.root, self.demo, self.fetcher, self.game_running = Path(root), demo, fetcher, game_running
        self.store = store_root(self.root)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.value = {'state':'idle','error_type':None}
        self.game_process = True
        self.rejected = set()  # Generations that failed to load in this session.

    def snapshot(self):
        with self.lock:
            return dict(self.value)

    def staged(self):
        return (self.store/'staged.json').exists()

    def start(self):
        if not self.demo:
            threading.Thread(target=self.run,daemon=True,name='mayhem-data-updates').start()

    def run(self):
        delay = FIRST_CHECK
        while not self.stop.wait(delay):
            delay = CHECK_INTERVAL if self.check() else RETRY_INTERVAL
            # While a pack waits, re-read the match process so the UI can decide quickly.
            while self.staged() and not self.stop.is_set():
                try:
                    self.game_process = self.game_running()
                except Exception:
                    self.game_process = True
                if self.stop.wait(10):
                    return

    def check(self):
        try:
            if self.staged():
                return True
            pack = active_pack(self.root,verify_files=False)
            index = json.loads(self.fetcher(INDEX_URL,INDEX_LIMIT))
            index = {**index,'packs':[p for p in index.get('packs',[])
                                      if not isinstance(p,dict) or p.get('generation') not in self.rejected]}
            entry = select_pack(index,pack[1] if pack else None)
            if entry is None:
                with self.lock:
                    self.value = {'state':'current','error_type':None}
                return True
            with self.lock:
                self.value = {'state':'downloading','error_type':None}
            self.store.mkdir(parents=True,exist_ok=True)
            stage(entry,self.store,self.fetcher)
            with self.lock:
                self.value = {'state':'staged','error_type':None}
            return True
        except Exception as error:
            with self.lock:
                self.value = {'state':'error','error_type':type(error).__name__}
            return False

    def apply_if_idle(self, selection_state):
        """UI thread: switch to the staged pack when nothing is in progress. True if switched."""
        if not self.staged() or not may_apply(selection_state,self.game_process):
            return False
        try:
            activate(self.store)
        except Exception as error:
            with self.lock:
                self.value = {'state':'error','error_type':type(error).__name__}
            return False
        with self.lock:
            self.value = {'state':'applied','error_type':None}
        return True

    def reject_active(self, error):
        """UI thread: the pack just applied could not be loaded; return to the previous one."""
        pack = downloaded_pack(self.root,verify_files=False)
        if pack:
            self.rejected.add(pack[1]['generation'])
        rollback(self.store)
        with self.lock:
            self.value = {'state':'error','error_type':type(error).__name__}
