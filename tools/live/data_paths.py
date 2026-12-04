"""Locate a verified, self-contained distribution data pack; research stays separate.

Two places can hold a pack: the one shipped with the app (<app>/data/runtime) and the
daily packs downloaded into the user folder (<user>/data-packs, see
tools/launcher/data_updates.py). The newer valid one wins, so an app update with fresher
bundled data is never held back by an older download.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys


# Pack formats this app can read; a downloaded pack in any other format is ignored.
SUPPORTED_PACK_VERSIONS = ('overlay-data-pack-5',)


def file_hash(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024), b''):
            value.update(chunk)
    return value.hexdigest()


def load_pack(directory, expected_manifest=None, verify_files=True):
    directory = Path(directory)
    manifest_path = directory/'manifest.json'
    if expected_manifest is not None and file_hash(manifest_path)!=expected_manifest:
        raise ValueError('Runtime data manifest changed')
    manifest = json.loads(manifest_path.read_text('utf8'))
    if manifest['schema_version']!=1 or manifest['kind']!='overlay-runtime-data':
        raise ValueError('Unsupported runtime data pack')
    if not re.fullmatch('[0-9a-f]{24}',manifest['generation']):
        raise ValueError('Invalid runtime generation')
    for name, expected in manifest['files'].items():
        if Path(name).name!=name or not re.fullmatch('[0-9a-f]{64}',expected):
            raise ValueError('Invalid runtime artifact')
        if verify_files and file_hash(directory/name)!=expected:
            raise ValueError('Runtime data file changed: '+name)
    required = {'cards.sqlite3','champions.json','augments-ptbr.json','augments-enus.json','item-sets.json'}
    version = manifest.get('version')
    if version in ('overlay-data-pack-2','overlay-data-pack-3','overlay-data-pack-4','overlay-data-pack-5'):
        required.add('launcher.json')
    if version in ('overlay-data-pack-3','overlay-data-pack-4','overlay-data-pack-5'):
        required.add('champion-portraits.zip')
    if version=='overlay-data-pack-5':
        required.add('build-groups.json')
    if not required<=manifest['files'].keys():
        raise ValueError('Incomplete runtime data pack')
    return manifest


def pointed_pack(pointer, verify_files=True):
    """The pack a current.json pointer names, verified against the pointer."""
    value = json.loads(Path(pointer).read_text('utf8'))
    if not re.fullmatch('[0-9a-f]{24}',value['generation']):
        raise ValueError('Invalid runtime generation pointer')
    directory = Path(pointer).parent/'runs'/value['generation']
    manifest = load_pack(directory,value['manifest_sha256'],verify_files)
    if manifest['generation']!=value['generation']:
        raise ValueError('Runtime generation mismatch')
    return directory,manifest


def instant(value):
    """An ISO time as comparable text: offsets turned into UTC, so '10:00-03:00' > '12:00Z'.
    Missing or unreadable values become '' (oldest)."""
    try:
        moment = datetime.fromisoformat(str(value or ''))
    except ValueError:
        return ''
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.isoformat()


def pack_created(manifest):
    """When the pack's research run was built; packs without it are treated as oldest."""
    return instant((manifest.get('source_metadata') or {}).get('created_at'))


def store_root(root):
    from tools.app_paths import local_root
    return local_root(root)/'data-packs'


def downloads_enabled():
    # The installed app uses downloaded packs. A source checkout keeps reading the
    # developer's own runtime unless explicitly opted in (QA of the update flow).
    return getattr(sys,'frozen',False) or os.environ.get('ARAM_CARTINHA_DATA_UPDATES')=='1'


def downloaded_pack(root, verify_files=True):
    """The active downloaded pack, or None when absent, unreadable or of another format."""
    try:
        pointer = store_root(root)/'current.json'
        if not pointer.exists():
            return None
        pack = pointed_pack(pointer,verify_files)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):
        return None
    return pack if pack[1].get('version') in SUPPORTED_PACK_VERSIONS else None


def active_pack(root, verify_files=True):
    pointer = Path(root)/'data/runtime/current.json'
    bundled = pointed_pack(pointer,verify_files) if pointer.exists() else None
    downloaded = downloaded_pack(root,verify_files) if downloads_enabled() else None
    if downloaded and (bundled is None or pack_created(downloaded[1])>pack_created(bundled[1])):
        return downloaded
    return bundled


def resource(root, name, fallback):
    pack = active_pack(root,verify_files=False)
    if pack is None:
        return Path(root)/fallback
    directory,manifest = pack
    if name not in manifest['files'] or file_hash(directory/name)!=manifest['files'][name]:
        raise ValueError('Runtime resource changed: '+name)
    return directory/name
