"""State the daily data job needs between cloud runs, kept in a private GitHub repository.

A GitHub runner starts empty, but a daily run starts from the previous one: the acquired
snapshots an intake is seeded from (mayhem_data.fetch.SEED_PATTERNS), the pinned launcher
assets and export exclusions derive_patch_candidate copies, and the small JSON outputs of
the research run the next build is compared with (no SQLite: it is rebuilt every day).

Each published daily run becomes one release `state-<run>` in the private repository, with a
single `state.tar.gz` whose `state.json` lists every file and its sha256. Restoring verifies
every hash and accepts only those relative paths. Releases instead of commits, so the
repository does not grow with every day. Retention: the 7 newest states plus the newest of
each patch (the user's decision for research history).

    python -m tools.data.ci_state bootstrap            # once, from this project's research
    python -m tools.data.ci_state restore --root .     # cloud run, before the job
    python -m tools.data.ci_state save --intake data/intake/<run>   # after a published run

The token comes from DATA_STATE_TOKEN (Actions secret), else git's credential helper.
"""
import argparse
from datetime import datetime, timezone
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT/'tools/data'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from mayhem_data.fetch import SEED_FILES, SEED_PATTERNS  # noqa: E402
from tools.release.publish_data import GitHub  # noqa: E402
from tools.data.daily import ITEM_OUTPUTS, LAST_GOOD, REFRESH, SOURCE_RECORD  # noqa: E402

STATE_REPOSITORY = os.environ.get('DATA_STATE_REPOSITORY', 'luishferreira/aram-cartinha-data-state')
ASSET = 'state.tar.gz'
RESTORED = 'data/local/daily-data/restored-state.json'
KEEP_RECENT = 7
ASSET_LIMIT = 2*1024**3 - 1  # GitHub release asset limit
# Beyond the intake seed: the pinned launcher assets derive_patch_candidate copies, and the
# LemonNation page list refresh_item_references reads from the 2026-11-06 audit.
EXTRA_PATTERNS = ['research/launcher-assets/current.json', 'research/launcher-assets/*/**/*',
                  'research/item-sources/2026-11-06/manifest.json',
                  # Fallbacks of the daily job: last good item references, and when each source
                  # was last collected with which patch labels.
                  LAST_GOOD+'/**/*', SOURCE_RECORD]
# Versioned in Git: the checkout's copy always wins, so a commit reaches the next run.
VERSIONED = ['data/config/*.json', 'data/item-sets/export-exclusions.json']
NAME = re.compile(r'daily-\d{8}-\d{4}|bootstrap-\d{8}-\d{4}')


def sha256(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            value.update(chunk)
    return value.hexdigest()


def read(path):
    return json.loads(Path(path).read_text('utf8'))


def conditional_snapshot(root):
    """Only the conditional snapshot the pointer names; older ones are history, not seed."""
    pointer = Path(root)/'research/aramkit-data/conditionals-current.json'
    if not pointer.exists():
        return None
    snapshot = read(pointer)['snapshot']
    if not re.fullmatch(r'conditional-snapshots/[0-9a-f]{20}', snapshot):
        raise ValueError('Unexpected conditional snapshot pointer')
    return 'research/aramkit-data/'+snapshot+'/'


def state_files(root, project=ROOT):
    """Every state file as {relative POSIX path: file}, from root (a project or an intake).
    Extra files an intake does not hold (all but the launcher assets derive copies) come from
    the project checkout the job ran in, which restored them from the previous state."""
    root = Path(root)
    current = conditional_snapshot(root)
    found = {}

    def collect(base, patterns):
        for pattern in patterns:
            for path in Path(base).glob(pattern):
                if not path.is_file() or path.is_symlink():
                    continue
                relative = path.relative_to(base).as_posix()
                if versioned(relative) or relative in found:
                    continue
                if relative.startswith('research/aramkit-data/conditional-snapshots/') and \
                        not (current and relative.startswith(current)):
                    continue
                found[relative] = path
    collect(root, [*SEED_PATTERNS, *EXTRA_PATTERNS])
    for pattern in EXTRA_PATTERNS:
        if not any(fnmatch.fnmatchcase(f, pattern.replace('**/', '*')) for f in found):
            collect(project, [pattern])
    # A project that never ran the daily job keeps its item references in patch-refresh only:
    # those are its last good ones. Only for the project itself, never for another folder.
    if root.resolve() == Path(project).resolve():
        for source, names in ITEM_OUTPUTS.items():
            if any(f.startswith(f'{LAST_GOOD}/{names[0]}') for f in found):
                continue
            if all((root/REFRESH/n).exists() for n in names):
                for n in names:
                    origin = root/REFRESH/n
                    for path in ([origin] if origin.is_file() else sorted(origin.rglob('*'))):
                        if path.is_file() and not path.is_symlink():
                            found[f'{LAST_GOOD}/{path.relative_to(root/REFRESH).as_posix()}'] = path
    for name in [*SEED_FILES, 'research/item-sources/2026-11-06/manifest.json']:
        if name not in found:
            if not (root/name).is_file():
                raise ValueError('Missing state file: '+name)
            found[name] = root/name
    # The research run the next build compares with: pointer and its small JSON outputs.
    pointer = root/'data/pipeline/current.json'
    run = read(pointer)['run']
    if not re.fullmatch('[0-9a-f]{24}', run):
        raise ValueError('Invalid research run pointer')
    found['data/pipeline/current.json'] = pointer
    for path in (root/'data/pipeline/runs'/run).glob('*.json'):
        found[path.relative_to(root).as_posix()] = path
    return dict(sorted(found.items()))


def versioned(relative):
    return any(fnmatch.fnmatchcase(relative, p) for p in VERSIONED)


def allowed(relative):
    """A path restore may write: one the state set can contain, nothing else."""
    path = PurePosixPath(relative)
    if path.is_absolute() or '..' in path.parts or '\\' in relative or ':' in relative \
            or versioned(relative):
        return False
    if relative in SEED_FILES or relative == 'data/pipeline/current.json':
        return True
    if re.fullmatch(r'data/pipeline/runs/[0-9a-f]{24}/[A-Za-z0-9._-]+\.json', relative):
        return True
    return any(fnmatch.fnmatchcase(relative, p.replace('**/', '*')) for p in [*SEED_PATTERNS, *EXTRA_PATTERNS])


def pack(root, output, name, details=None):
    """Write the state archive of `root` to `output`; returns its state.json content."""
    root = Path(root)
    files = state_files(root)
    state = {'schema_version': 1, 'kind': 'aram-cartinha-data-state', 'name': name,
             'created_at': datetime.now(timezone.utc).isoformat(), **(details or {}),
             'research_run': read(root/'data/pipeline/current.json')['run'],
             'files': {f: sha256(p) for f, p in files.items()}}
    with tarfile.open(output, 'w:gz', compresslevel=6) as archive:
        payload = json.dumps(state, ensure_ascii=False, indent=2).encode()
        info = tarfile.TarInfo('state.json')
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
        for relative, path in files.items():
            archive.add(path, arcname=relative, recursive=False)
    if Path(output).stat().st_size > ASSET_LIMIT:
        raise ValueError('State archive exceeds the release asset limit')
    return state


def unpack(archive_path, root):
    """Extract a state archive into root, verifying every path and hash before writing."""
    root = Path(root)
    with tarfile.open(archive_path, 'r:gz') as archive:
        members = archive.getmembers()
        if not members or members[0].name != 'state.json':
            raise ValueError('State archive has no manifest')
        state = json.loads(archive.extractfile(members[0]).read())
        if state.get('schema_version') != 1 or state.get('kind') != 'aram-cartinha-data-state':
            raise ValueError('Unsupported state archive')
        names = [m.name for m in members[1:]]
        if sorted(names) != sorted(state['files']) or len(set(names)) != len(names):
            raise ValueError('State archive does not match its manifest')
        for member in members[1:]:
            if not member.isfile() or not allowed(member.name):
                raise ValueError('Unexpected entry in state archive: '+member.name)
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            scratch = Path(scratch)
            for member in members[1:]:
                target = scratch/member.name
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, target.open('wb') as stream:
                    stream.write(source.read())
                if sha256(target) != state['files'][member.name]:
                    raise ValueError('State file changed: '+member.name)
            for relative in state['files']:
                target = root/relative
                target.parent.mkdir(parents=True, exist_ok=True)
                (scratch/relative).replace(target)
    return state


class StateRepository(GitHub):
    def __init__(self, repository=STATE_REPOSITORY):
        token = os.environ.get('DATA_STATE_TOKEN')
        if not token and os.environ.get('GITHUB_ACTIONS') == 'true':
            # Never fall back to the public repository's token in the cloud: fail clearly.
            raise SystemExit('DATA_STATE_TOKEN secret is missing.')
        super().__init__(repository, token)

    def states(self):
        """Releases holding a state, newest first."""
        releases = self.call('GET', f'{self.api}/releases?per_page=100') or []
        result = [r for r in releases if r['tag_name'].startswith('state-')
                  and NAME.fullmatch(r['tag_name'][6:]) and any(a['name'] == ASSET for a in r.get('assets', []))]
        return sorted(result, key=lambda r: r['tag_name'][6:].split('-', 1)[1], reverse=True)

    def download(self, release, target):
        asset = next(a for a in release['assets'] if a['name'] == ASSET)
        # The API answers with a redirect to storage; the token must not follow it.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        request = urllib.request.Request(f'{self.api}/releases/assets/{asset["id"]}',
                                         headers={**self.headers, 'Accept': 'application/octet-stream'})
        try:
            response = opener.open(request, timeout=600)
        except urllib.error.HTTPError as error:
            if error.code not in (301, 302, 303, 307, 308):
                raise
            response = urllib.request.urlopen(urllib.request.Request(
                error.headers['Location'], headers={'User-Agent': self.headers['User-Agent']}), timeout=600)
        with response, Path(target).open('wb') as stream:
            while chunk := response.read(1024*1024):
                stream.write(chunk)
        if Path(target).stat().st_size != asset['size']:
            raise ValueError('State download is incomplete')

    def save(self, archive_path, state):
        body = {'tag_name': 'state-'+state['name'], 'name': f"Estado {state['name']}"
                + (f" · {state['patch']}" if state.get('patch') else ''),
                'body': json.dumps({k: v for k, v in state.items() if k != 'files'}, ensure_ascii=False, indent=2),
                'prerelease': True}
        release = self.call('POST', f'{self.api}/releases', json.dumps(body).encode())
        self.upload(release, archive_path, ASSET, 'application/gzip')
        return release

    def prune(self, keep=KEEP_RECENT):
        """Delete states beyond the newest `keep`, except the newest of each patch."""
        states = self.states()
        keep_ids = {r['id'] for r in states[:keep]}
        newest = {}
        for release in reversed(states):  # oldest first, so the newest wins
            try:
                patch = json.loads(release.get('body') or '{}').get('patch')
            except ValueError:
                patch = None
            if patch:
                newest[patch] = release['id']
        keep_ids |= set(newest.values())
        removed = []
        for release in states:
            if release['id'] not in keep_ids:
                self.call('DELETE', f'{self.api}/releases/{release["id"]}')
                self.call('DELETE', f'{self.api}/git/refs/tags/{release["tag_name"]}')
                removed.append(release['tag_name'])
        return removed


def restore(root, repository=None):
    repository = repository or StateRepository()
    states = repository.states()
    if not states:
        raise SystemExit('No saved state in the private repository; run `bootstrap` once first.')
    with tempfile.TemporaryDirectory() as scratch:
        archive = Path(scratch)/ASSET
        repository.download(states[0], archive)
        return unpack(archive, root)


def save(source, name, details, repository=None, keep=KEEP_RECENT):
    repository = repository or StateRepository()
    with tempfile.TemporaryDirectory() as scratch:
        archive = Path(scratch)/ASSET
        state = pack(source, archive, name, details)
        repository.save(archive, state)
    return {'saved': 'state-'+name, 'files': len(state['files']), 'removed': repository.prune(keep)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('bootstrap', help="Save this project's research as the first state")
    restore_parser = commands.add_parser('restore', help='Download the newest state into a checkout')
    restore_parser.add_argument('--root', type=Path, default=ROOT)
    save_parser = commands.add_parser('save', help='Save the state of a published daily intake')
    save_parser.add_argument('--intake', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'bootstrap':
        result = save(ROOT, f'bootstrap-{datetime.now(timezone.utc):%Y%m%d-%H%M}', {'source': 'project'})
    elif args.command == 'restore':
        state = restore(args.root)
        # Which published pack this checkout now holds: an ARAMGG-only run republishes the
        # other sources from here, so it checks this is still the newest published pack.
        marker = Path(args.root)/RESTORED
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({k: v for k, v in state.items() if k != 'files'}, ensure_ascii=False, indent=2),
                          encoding='utf-8')
        result = {'restored': state['name'], 'files': len(state['files']), 'research_run': state['research_run']}
    else:
        intake = args.intake.resolve()
        if not re.fullmatch(r'daily-\d{8}-\d{4}', intake.name):
            raise SystemExit('Only a daily intake can be saved as state.')
        record = ROOT/'data/local/daily-data/runs'/intake.name/'daily.json'
        job = read(record)
        if job.get('status') != 'complete' or not job.get('published'):
            raise SystemExit('Only a run that published its pack is saved as state.')
        result = save(intake, intake.name, {'source': 'daily', 'patch': job.get('patch'),
                                            'runtime_generation': job.get('generation')})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
