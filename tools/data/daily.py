"""Daily data job: one command from collection to a checked (optionally published) data pack.

Runs the same collectors and generators as the manual patch flow (docs/data/patch-workflow.md),
in a new isolated intake data/intake/daily-<UTC time>/, never in the project's active data:

  1. fetch       ARAMKit, OP.GG, Blitz and arammayhem (pipeline.py fetch)
  2. aramgg      ARAMGG API (key forwarded on the collector's stdin, never in argv/logs)
  3. conditionals ARAMKit conditional builds
  4. items:*     item references from arammayhem, OP.GG and LemonNation
  5. build       research SQLite inside the intake, compared with the previous daily run
  6. verify      research hashes and SQLite integrity
  7. derive      item registry, classifier, arsenals and runtime pack inside the intake
  8. runtime     runtime pack compared with the research (same check as data_pack verify)
  9. publish     publish_data checks; uploads only with --publish and when every check passes
 10. retention   keeps the last 7 daily intakes plus the newest of each patch

The job's own record (state, step logs, publish report) is data/local/daily-data/runs/<name>/,
outside the intake, because pipeline.py fetch creates the intake folder itself.

A new patch is not special: the publish checks decide. Nothing here activates data in the
project, changes an installed app or commits anything. A failed step stops the job; --resume
continues the newest unfinished intake from that step (completed steps are skipped).
"""
import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
INTAKES = ROOT/'data/intake'
STATE = ROOT/'data/local/daily-data'
RECORDS = STATE/'runs'
FOLDER = re.compile(r'daily-\d{8}-\d{4}')
KEEP_RECENT = 7
KEY_FORMAT = re.compile(r'hx_live_[a-fA-F0-9]+')
PUBLIC_SOURCES = ['aramkit', 'opgg', 'blitz', 'arammayhem']
ITEM_SOURCES = ['arammayhem', 'opgg', 'lemonnation']
STEPS = ['fetch', 'aramgg', 'conditionals', *[f'items:{s}' for s in ITEM_SOURCES],
         'build', 'verify', 'derive', 'runtime', 'publish']


def now_utc():
    return datetime.now(timezone.utc)


def read(path):
    return json.loads(Path(path).read_text('utf8'))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def daily_runs(records=RECORDS):
    """Names of the job's own runs, oldest first. Other intakes (manual patch rounds) are never touched."""
    if not Path(records).exists():
        return []
    return sorted(p.name for p in Path(records).iterdir() if p.is_dir() and FOLDER.fullmatch(p.name))


def job_state(record):
    path = Path(record)/'daily.json'
    return read(path) if path.exists() else None


def intake_patch(workspace):
    """The ARAMKit patch label of a daily intake, as published (None when unknown)."""
    try:
        return read(Path(workspace)/'intake.json')['completed']['aramkit'].get('patch')
    except (OSError, ValueError, KeyError, TypeError):
        return None


def baseline(intakes=INTAKES, records=RECORDS, project=ROOT):
    """Research to compare the new build with: the newest published daily run, else the project's."""
    for name in reversed(daily_runs(records)):
        state = job_state(Path(records)/name)
        pipeline = Path(intakes)/name/'data/pipeline'
        if state and state.get('published') and (pipeline/'current.json').exists():
            return pipeline
    return Path(project)/'data/pipeline'


def retention(intakes=INTAKES, records=RECORDS, keep=KEEP_RECENT, protect=()):
    """Delete daily runs (intake and record) beyond the newest `keep`, except the newest complete
    run of each patch and any protected name (the run in progress and its baseline)."""
    names = daily_runs(records)
    keep_names = set(names[-keep:]) if keep > 0 else set()
    newest_of_patch = {}
    for name in names:
        state = job_state(Path(records)/name) or {}
        patch = intake_patch(Path(intakes)/name)
        if patch and state.get('status') == 'complete':
            newest_of_patch[patch] = name
    keep_names |= set(newest_of_patch.values()) | set(protect)
    removed = []
    for name in names:
        if name not in keep_names:
            for folder in (Path(intakes)/name, Path(records)/name):
                if folder.exists():
                    shutil.rmtree(folder)
            removed.append(name)
    return removed


def step_command(step, workspace, base, publish, first, record):
    python = sys.executable
    if step == 'fetch':
        command = [python, 'tools/data/pipeline.py', 'fetch', '--sources', *PUBLIC_SOURCES,
                   '--workspace', str(workspace)]
        return command+(['--resume'] if (workspace/'intake.json').exists() else [])
    if step == 'aramgg':
        return [python, 'research/collect_aramgg_api.py', '--output', str(workspace/'research/aramgg-api'),
                '--key-stdin', '--sync-champions']
    if step == 'conditionals':
        return [python, 'tools/data/collect_aramkit_conditionals.py', '--input-root', str(workspace)]
    if step.startswith('items:'):
        return [python, 'tools/data/refresh_item_references.py', '--input-root', str(workspace),
                '--source', step.split(':', 1)[1]]
    if step == 'build':
        return [python, 'tools/data/pipeline.py', '--output', str(workspace/'data/pipeline'), 'build',
                '--input-root', str(workspace), '--baseline-output', str(base)]
    if step == 'verify':
        return [python, 'tools/data/pipeline.py', '--output', str(workspace/'data/pipeline'), 'verify']
    if step == 'derive':
        return [python, 'tools/data/derive_patch_candidate.py', '--input-root', str(workspace)]
    if step == 'runtime':
        return [python, '-m', 'tools.data.daily', '--verify-runtime', str(workspace)]
    if step == 'publish':
        return [python, '-m', 'tools.release.publish_data', '--runtime', str(workspace/'data/runtime'),
                '--report', str(record/'publish.json')]+(['--publish'] if publish else [])+(['--first'] if first else [])
    raise ValueError('Unknown step: '+step)


SECRETS = ('ARAMGG_API_KEY', 'DATA_STATE_TOKEN', 'GITHUB_TOKEN', 'GH_TOKEN')


def step_environment(command):
    """No step inherits a secret, except the GitHub token for the publish step that uploads."""
    env = {k: v for k, v in os.environ.items() if k not in SECRETS}
    if 'tools.release.publish_data' in command and os.environ.get('GITHUB_TOKEN'):
        env['GITHUB_TOKEN'] = os.environ['GITHUB_TOKEN']
    env['PYTHONIOENCODING'] = 'utf-8'
    return env


def run_step(command, log, stdin_text=None):
    """Run one step from the project root, its output only in the step log. Returns the exit code."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf-8') as stream:
        # Steps without input get no stdin at all, so nothing piped to the job reaches them.
        stdin = {'input': stdin_text} if stdin_text is not None else {'stdin': subprocess.DEVNULL}
        result = subprocess.run(command, cwd=ROOT, text=True, stdout=stream, **stdin,
                                stderr=subprocess.STDOUT, env=step_environment(command))
    return result.returncode


def verify_runtime(workspace):
    """The intake's runtime pack against the intake's research, like data_pack verify does."""
    sys.path.insert(0, str(ROOT))
    from tools.live.data_paths import pointed_pack
    from tools.release.data_pack import compare
    folder, manifest = pointed_pack(Path(workspace)/'data/runtime/current.json')
    result = compare(Path(workspace), folder)
    result['generation'] = manifest['generation']
    return result


def run_job(name, key=None, publish=False, first=False, runner=run_step, clock=now_utc,
            intakes=INTAKES, records=RECORDS, keep=KEEP_RECENT):
    """Run (or continue) every step of one daily run; its record keeps each outcome."""
    workspace, record = Path(intakes)/name, Path(records)/name
    state = job_state(record) or {'started_at': clock().isoformat(), 'steps': {}, 'status': 'running',
                                  'published': False}
    # The research baseline is fixed when the run starts, so a resumed run compares the same way.
    state.setdefault('baseline', str(baseline(intakes, records)))
    state.update(status='running', publish_requested=publish)
    state.pop('failed_step', None)
    write(record/'daily.json', state)
    for step in STEPS:
        if state['steps'].get(step, {}).get('status') == 'ok':
            continue
        if step == 'aramgg' and not key:
            raise SystemExit('The ARAMGG step needs the key (--aramgg-key-prompt or --aramgg-key-stdin).')
        command = step_command(step, workspace, state['baseline'], publish, first, record)
        started = clock().isoformat()
        log = record/'logs'/(step.replace(':', '-')+'.log')
        if step == 'publish':
            # publish_data writes its report only when it ran to the end; a stale one must not count.
            (record/'publish.json').unlink(missing_ok=True)
        code = runner(command, log, key+'\n' if step == 'aramgg' else None)
        state['steps'][step] = {'status': 'ok' if code == 0 else 'failed', 'exit_code': code,
                                'started_at': started, 'finished_at': clock().isoformat(),
                                'log': str(log.relative_to(record))}
        if code != 0:
            # A publish report with failed checks means nothing was uploaded and the last pack
            # stays: final for this run. Any other failure (a collector, the network, the GitHub
            # API mid-upload) leaves the run 'failed', which --resume continues from this step.
            checks_failed = step == 'publish' and (record/'publish.json').exists() and                 not read(record/'publish.json').get('ok')
            state.update(status='checks_failed' if checks_failed else 'failed', failed_step=step,
                         finished_at=clock().isoformat())
            return finish(state, name, intakes, records, keep)
        write(record/'daily.json', state)
    report = read(record/'publish.json')
    state.update(status='complete', finished_at=clock().isoformat(), published=bool(report.get('published')),
                 generation=report.get('generation'), patch=intake_patch(workspace))
    return finish(state, name, intakes, records, keep)


def finish(state, name, intakes, records, keep):
    """Save the outcome and apply retention on every exit, so failing days do not pile up."""
    record = Path(records)/name
    write(record/'daily.json', state)
    state['retention_removed'] = retention(intakes, records, keep,
                                           protect=[name, Path(state['baseline']).parents[1].name])
    write(record/'daily.json', state)
    return state


def read_key(prompt, stdin):
    if not (prompt or stdin):
        return None
    key = getpass.getpass('ARAMGG key (hidden input): ') if prompt else sys.stdin.readline().strip()
    if not KEY_FORMAT.fullmatch(key):
        raise SystemExit('The ARAMGG key has an unexpected format; nothing was displayed or saved.')
    return key


def acquire_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise SystemExit(f'Another daily job is running (lock {path}). Remove the file only if no job is running.')
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(str(os.getpid()))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--publish', action='store_true', help='Upload the pack when every publish check passes')
    parser.add_argument('--first', action='store_true', help='Pass --first to publish_data (first publication only)')
    parser.add_argument('--resume', action='store_true', help='Continue the newest unfinished daily intake')
    key_group = parser.add_mutually_exclusive_group()
    key_group.add_argument('--aramgg-key-prompt', action='store_true', help='Read the ARAMGG key with hidden input')
    key_group.add_argument('--aramgg-key-stdin', action='store_true', help='Read the ARAMGG key from stdin (CI)')
    parser.add_argument('--verify-runtime', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify_runtime:
        print(json.dumps(verify_runtime(args.verify_runtime), ensure_ascii=True, indent=2))
        return 0
    lock = STATE/'lock'
    acquire_lock(lock)
    try:
        if args.resume:
            unfinished = [n for n in daily_runs() if (job_state(RECORDS/n) or {}).get('status') in ('running', 'failed')]
            if not unfinished:
                raise SystemExit('No unfinished daily run to resume.')
            name = unfinished[-1]
        else:
            name = f'daily-{now_utc():%Y%m%d-%H%M}'
            if (INTAKES/name).exists() or (RECORDS/name).exists():
                raise SystemExit(f'{name} already exists; use --resume or wait a minute.')
        # The key is needed only while the ARAMGG step has not succeeded (a resume may be past it).
        done = ((job_state(RECORDS/name) or {}).get('steps', {}).get('aramgg') or {}).get('status') == 'ok'
        key = None if done else read_key(args.aramgg_key_prompt, args.aramgg_key_stdin)
        if not done and not key:
            raise SystemExit('The ARAMGG key is required (--aramgg-key-prompt or --aramgg-key-stdin).')
        print(f'Daily data job: data/intake/{name}', flush=True)
        state = run_job(name, key, args.publish, args.first)
        summary = {'intake': name, 'status': state['status'], 'failed_step': state.get('failed_step'),
                   'published': state.get('published'), 'generation': state.get('generation'),
                   'patch': state.get('patch'), 'removed': state.get('retention_removed', [])}
        write(STATE/'latest.json', summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        return 0 if state['status'] == 'complete' else 1
    finally:
        lock.unlink(missing_ok=True)


if __name__ == '__main__':
    sys.exit(main())
