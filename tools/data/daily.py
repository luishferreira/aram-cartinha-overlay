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

--only <sources> (manual, to refresh only what failed): a comma-separated list of collectors
(aramkit, opgg, blitz, arammayhem, aramgg, items:arammayhem, items:opgg, items:lemonnation;
aramkit brings its conditional builds along; item references need aramkit or blitz in the same
run, the only sources that show a patch change). Only those are collected; the others keep
the data of the last published run (from the project or the restored cloud state), declared
stale with their own dates; the same build, checks and publication follow. A chosen source that
does not complete stays 'failed' (no fallback) and --resume retries it. --only aramgg alone
keeps its shortcut: an ARAMGG snapshot already published means nothing new is built. Limit: a
run without aramkit or blitz cannot see a patch change, so it declares the others stale only.

In the cloud, a failed run is saved as a partial state (ci_state save-partial: the collected
data, without generated outputs) and the workflow's `resume` input continues it from the
failed step (collectors already done are not repeated; build and later steps run again).

A new patch is not special: the publish checks decide. Nothing here activates data in the
project, changes an installed app or commits anything.

Failures (decided by the user, 04/12): collectors retry transient errors (network, 5xx) and
never blocks (401/403/404/429). A source that still fails keeps its last good data, with its
own dates, and the run goes on with the others ('degraded'); once a reference source shows a
new patch, a source still stuck on the previous one is excluded from the pack instead
(recorded in the pack manifest). Sources kept stale are declared in the pack too. Three cases
stop the run instead (--resume retries): no source refreshed; ARAMKit stale across a patch
change (no arsenals without it); item references stale across a patch change; conditional
builds that failed while ARAMKit brought a new release. A failure of the build itself stops
the job; --resume continues from that step.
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
STEPS = ['fetch', 'aramgg', 'conditionals', *[f'items:{s}' for s in ITEM_SOURCES], 'sources',
         'build', 'verify', 'derive', 'runtime', 'publish']
# Steps whose failure keeps that source's last good data instead of stopping the job.
SOURCE_STEPS = {'aramgg', 'conditionals', *[f'items:{s}' for s in ITEM_SOURCES]}
# What --only can name: each collector of the job, the public sources one by one. Conditional
# builds are not on their own: they belong to an ARAMKit release and come with 'aramkit'.
SELECTABLE = [*PUBLIC_SOURCES, 'aramgg', *[f'items:{s}' for s in ITEM_SOURCES]]
RESTORED = 'data/local/daily-data/restored-state.json'   # written by ci_state restore
PIPELINE_SOURCES = ['aramkit', 'opgg', 'blitz', 'arammayhem', 'aramgg']
# A patch change is read only from the same source's own label (16.xx and 26.xx are never
# compared with each other): ARAMKit's, else Blitz's.
REFERENCE_SOURCES = ['aramkit', 'blitz']
SOURCE_RECORD = 'research/daily-sources.json'
REFRESH = 'research/item-sources/patch-refresh'
LAST_GOOD = 'research/item-sources/last-good'
# The first name of each list is the normalized reference; the folder after the coverage is the
# raw page archive the references point to (kept with them for traceability).
ITEM_OUTPUTS = {'arammayhem': ['normalized/arammayhem.json', 'arammayhem-coverage.json', 'arammayhem',
                               'unresolved-recommendations.json'],
                'opgg': ['normalized/opgg.json', 'opgg-coverage.json', 'opgg'],
                'lemonnation': ['normalized/lemonnation.json', 'lemonnation-coverage.json', 'lemonnation']}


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


def read_intake(workspace):
    path = Path(workspace)/'intake.json'
    return read(path) if path.exists() else {}


def job_state(record):
    path = Path(record)/'daily.json'
    return read(path) if path.exists() else None


def intake_patch(workspace):
    """The ARAMKit patch label of a daily intake, as published (None when unknown): from today's
    collection, else from the ARAMKit release the intake kept (its own label, as import_aramkit
    reads it)."""
    try:
        return read(Path(workspace)/'intake.json')['completed']['aramkit'].get('patch')
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        release = aramkit_release(workspace)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
    return release.split('-')[0] if release else None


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


def only_sources(value):
    """--only as the collectors to run, in job order; None for a full run. Accepts a list or a
    comma-separated text ('aramgg', 'opgg,items:opgg'). ARAMKit brings the conditional builds of
    its own release (the build rejects older ones), so naming ARAMKit collects those too."""
    if value is None or value == '' or value == []:
        return None
    names = [n.strip() for n in (value.split(',') if isinstance(value, str) else value) if n and n.strip()]
    # 'conditionals' only next to 'aramkit' (a normalized list read back, e.g. on resume).
    unknown = [n for n in names if n not in SELECTABLE and not (n == 'conditionals' and 'aramkit' in names)]
    if unknown or not names:
        raise ValueError('Unknown source for --only: '+', '.join(unknown or [str(value)])
                         +'. Choose from: '+', '.join(SELECTABLE))
    if any(n.startswith('items:') for n in names) and not set(names) & set(REFERENCE_SOURCES):
        # Item references are tied to a patch; only a fresh reference source shows a patch
        # change, so without one, new references could join arsenals of the previous patch.
        raise ValueError('Item references need a reference source in the same run (aramkit or blitz), '
                         'so a patch change is detected.')
    if 'aramkit' in names:
        names.append('conditionals')
    return [s for s in [*SELECTABLE, 'conditionals'] if s in names]


def step_command(step, workspace, base, publish, first, record, only=None):
    python = sys.executable
    only = only_sources(only)
    if step == 'fetch':
        sources = [s for s in PUBLIC_SOURCES if only is None or s in only]
        command = [python, 'tools/data/pipeline.py', 'fetch', '--sources', *sources,
                   '--workspace', str(workspace), '--isolate-sources']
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
    if step == 'sources':
        return None  # runs in-process (plan_sources)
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


def copy_item_outputs(source, origin, target):
    """Copy one item source's reference outputs (normalized pages, coverage, archive) between
    a patch-refresh folder and a last-good folder. False when origin has none."""
    origin, target = Path(origin), Path(target)
    names = ITEM_OUTPUTS[source]
    if not all((origin/n).exists() for n in names):
        return False
    for name in names:
        source_path, target_path = origin/name, target/name
        if target_path.is_dir():
            shutil.rmtree(target_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if source_path.is_dir():
            shutil.copytree(source_path, target_path)
        else:
            shutil.copy2(source_path, target_path)
    return True


def seed_last_good(workspace, project=ROOT, previous=None):
    """Give the intake the last good item references and the source record of the previous run:
    from `previous` (the intake of the last published daily run) when given, else from the
    project (a checkout restored from the cloud state keeps them under last-good; a project that
    never ran the job falls back to its active patch-refresh references)."""
    workspace, project = Path(workspace), Path(project)
    origins = [Path(previous)] if previous else []
    origins.append(project)
    for source in ITEM_SOURCES:
        if not (workspace/LAST_GOOD/ITEM_OUTPUTS[source][0]).exists():
            any(copy_item_outputs(source, origin/LAST_GOOD, workspace/LAST_GOOD) for origin in origins) or \
                copy_item_outputs(source, project/REFRESH, workspace/LAST_GOOD)
    if not (workspace/SOURCE_RECORD).exists():
        for origin in origins:
            if (origin/SOURCE_RECORD).exists():
                (workspace/SOURCE_RECORD).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(origin/SOURCE_RECORD, workspace/SOURCE_RECORD)
                break


def aramgg_snapshot(workspace):
    """The complete ARAMGG snapshot the intake points to (None when none)."""
    try:
        return read(Path(workspace)/'research/aramgg-api/current.json').get('snapshot')
    except (OSError, ValueError, AttributeError):
        return None


def check_only_seed(project=ROOT, fetcher=None):
    """A run of chosen sources (--only) republishes the others from the checkout, so before
    publishing it must hold the state of the newest published pack (restored from the cloud):
    otherwise an older pack's data would come back without any check noticing."""
    from tools.release.publish_data import published_index, fetch
    marker = Path(project)/RESTORED
    if not marker.exists():
        raise SystemExit('A publication of chosen sources (--only) needs the state restored from the cloud '
                         '(ci_state restore); run it from the workflow.')
    restored = read(marker).get('runtime_generation')
    packs = (published_index(fetcher or fetch) or {}).get('packs') or []
    newest = packs[0].get('generation') if packs else None
    if not restored or restored != newest:
        raise SystemExit(f'The restored state (pack {restored}) is not the newest published pack ({newest}); '
                         'nothing was collected.')
    return newest


def previous_intake(state, intakes=INTAKES):
    """The intake of the baseline run when it is a daily run (published), else None."""
    folder = Path(state['baseline']).parents[1]
    return folder if FOLDER.fullmatch(folder.name) and folder.parent == Path(intakes) else None


def aramkit_release(workspace):
    """The ARAMKit release the intake's champion files come from (as in its URLs)."""
    records = read(Path(workspace)/'research/aramkit-data/manifest.json')
    bases = {r['url'].split('champion-details/')[0] for r in records}
    return bases.pop().split('/data/')[1].split('/')[0] if len(bases) == 1 else None


def conditionals_match(workspace):
    """True when the conditional builds the intake points to belong to its ARAMKit release (or
    there are none). Otherwise the build would reject them, so keeping them is not possible."""
    pointer = Path(workspace)/'research/aramkit-data/conditionals-current.json'
    if not pointer.exists():
        return True
    try:
        return read(pointer).get('release') == aramkit_release(workspace)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return False


def snapshot_collected(workspace, source):
    """When the source record does not know a stale source (it never completed in the job), the
    time its own kept files declare: for ARAMGG, when the snapshot in use was confirmed at the
    end of its acquisition (release_rechecked_at; files rewritten by later attempts do not move
    it), with that release. None when the files declare nothing (unknown stays unknown)."""
    if source != 'aramgg':
        return None
    try:
        folder = Path(workspace)/'research/aramgg-api'
        snapshot = read(folder/'current.json')['snapshot']
        manifest = read(folder/snapshot/'manifest.json')
    except (OSError, ValueError, KeyError, TypeError):
        return None
    confirmed = manifest.get('release_rechecked_at') if isinstance(manifest, dict) else None
    return {'last_collected': confirmed, 'release': manifest.get('release')} if confirmed else None


def patch_changed(then, now):
    """Compare one reference source's own labels: ARAMKit's when both are known, else Blitz's.
    None when neither is known on both sides (unknown stays unknown)."""
    for source in REFERENCE_SOURCES:
        if then.get(source) and now.get(source):
            return {source: {'then': then[source], 'now': now[source]}} if then[source] != now[source] else {}
    return None


def source_labels(workspace, fresh):
    """Today's own patch label of each fresh reference source, as published."""
    labels = {}
    try:
        if 'aramkit' in fresh:
            labels['aramkit'] = read(Path(workspace)/'intake.json')['completed']['aramkit']['patch']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if 'blitz' in fresh:
        for path in sorted((Path(workspace)/'research/champion-snapshots').glob('blitz-*.json')):
            try:
                labels['blitz'] = read(path)['payload']['data'][0]['patch']
                break
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                continue
    return {k: str(v) for k, v in labels.items() if v}


def plan_sources(workspace, state, name, clock=now_utc):
    """After collection: which sources are fresh, which keep their last good data and which
    are excluded because the patch changed since they were last collected. Item references
    that are stale across a patch change stop the run (old arsenals would look current)."""
    workspace = Path(workspace)
    intake = read(workspace/'intake.json')
    steps = state['steps']
    fresh = [s for s in PUBLIC_SOURCES if s in (intake.get('completed') or {})]
    if (steps.get('aramgg') or {}).get('status') == 'ok':
        fresh.append('aramgg')
    items = [f'items:{s}' for s in ITEM_SOURCES]
    fresh_items = [i for i in items if (steps.get(i) or {}).get('status') == 'ok']
    # A run of chosen sources may refresh only item references; a full run needs a data source.
    if not fresh and not (state.get('only') and fresh_items):
        raise RuntimeError('No source was refreshed today; nothing new to build.')
    labels = source_labels(workspace, fresh)
    record = read(workspace/SOURCE_RECORD) if (workspace/SOURCE_RECORD).exists() else {}
    excluded, stale, blocked = {}, {}, {}
    for source in [*PIPELINE_SOURCES, *items]:
        if source in fresh or source in fresh_items:
            continue
        previous = record.get(source) or {}
        changed = patch_changed(previous.get('reference') or {}, labels)
        detail = {'last_collected': previous.get('collected_at'), 'run': previous.get('run')}
        if not detail['last_collected'] and (declared := snapshot_collected(workspace, source)):
            detail.update(declared, last_collected_from='source_files')
        if changed and source in items:
            blocked[source] = {**detail, 'patch_labels': changed}
        elif changed:
            excluded[source] = {'reason': 'stale_after_patch_change', **detail, 'patch_labels': changed}
        else:
            stale[source] = detail
    if 'aramkit' in excluded:
        raise RuntimeError('ARAMKit is stale after a patch change; without it there are no arsenals. '
                           'Resume when ARAMKit answers again.')
    if blocked:
        raise RuntimeError('Item references stale after a patch change: '+', '.join(sorted(blocked))
                           +'. Resume when the source answers again.')
    collected = clock().isoformat()
    kept = {x: ((record.get(x) or {}).get('reference') or {}).get(x) for x in REFERENCE_SOURCES
            if x not in fresh and x not in excluded}
    kept = {k: v for k, v in kept.items() if v}
    for source in [*fresh, *fresh_items]:
        # Only today's labels: an older label would date this collection to a previous patch.
        # With no reference source refreshed today (ARAMGG-only run), the labels of the reference
        # data kept in this same pack, each from its own source; marked as such.
        if labels:
            record[source] = {'collected_at': collected, 'run': name, 'reference': labels}
        else:
            record[source] = {'collected_at': collected, 'run': name, 'reference': kept,
                              'reference_from': 'kept_sources'}
    write(workspace/SOURCE_RECORD, record)
    intake['excluded_sources'] = excluded
    intake['stale_sources'] = stale
    write(workspace/'intake.json', intake)
    return {'fresh': [*fresh, *fresh_items], 'stale': sorted(stale), 'excluded': excluded, 'labels': labels,
            'public_failures': intake.get('failed') or {}}


def run_job(name, key=None, publish=False, first=False, runner=run_step, clock=now_utc,
            intakes=INTAKES, records=RECORDS, keep=KEEP_RECENT, only=None):
    """Run (or continue) every step of one daily run; its record keeps each outcome.

    only: the collectors to run (see only_sources). The others are not collected and keep the
    data of the last published run, declared stale with their own dates. A chosen source that
    fails stays 'failed' (it is the reason for the run) and --resume retries it."""
    only = only_sources(only)
    workspace, record = Path(intakes)/name, Path(records)/name
    state = job_state(record) or {'started_at': clock().isoformat(), 'steps': {}, 'status': 'running',
                                  'published': False}
    # The research baseline is fixed when the run starts, so a resumed run compares the same way.
    state.setdefault('baseline', str(baseline(intakes, records)))
    # The sources are fixed when the run starts, so a resume continues the same kind of run.
    if 'only' in state:
        only = only_sources(state['only'])
    state['only'] = only
    aramgg_only = only == ['aramgg']
    state.update(status='running', publish_requested=publish)
    state.pop('failed_step', None)
    write(record/'daily.json', state)
    for step in STEPS:
        if state['steps'].get(step, {}).get('status') in ('ok', 'degraded', 'skipped'):
            continue
        if only is not None and step in SOURCE_STEPS and step not in only:
            # Not collected: the last published data stays (item references from last-good;
            # ARAMGG and conditional builds keep the pointer the intake was seeded with).
            at = clock().isoformat()
            if step.startswith('items:') and not copy_item_outputs(step.split(':', 1)[1], workspace/LAST_GOOD,
                                                                   workspace/REFRESH):
                state['steps'][step] = {'status': 'failed', 'started_at': at, 'finished_at': at,
                                        'error': 'No last good item references to keep'}
                state.update(status='failed', failed_step=step, finished_at=at)
                return finish(state, name, intakes, records, keep)
            state['steps'][step] = {'status': 'skipped', 'started_at': at, 'finished_at': at}
            write(record/'daily.json', state)
            continue
        if step == 'sources':
            started = clock().isoformat()
            try:
                state['sources'] = plan_sources(workspace, state, name, clock)
                outcome = {'status': 'ok'}
            except Exception as error:
                outcome = {'status': 'failed', 'error': f'{type(error).__name__}: {error}'[:300]}
            state['steps'][step] = {**outcome, 'started_at': started, 'finished_at': clock().isoformat()}
            if outcome['status'] != 'ok':
                state.update(status='failed', failed_step=step, finished_at=clock().isoformat())
                return finish(state, name, intakes, records, keep)
            write(record/'daily.json', state)
            continue
        if step == 'aramgg' and not key:
            raise SystemExit('The ARAMGG step needs the key (--aramgg-key-prompt or --aramgg-key-stdin).')
        command = step_command(step, workspace, state['baseline'], publish, first, record, only)
        started = clock().isoformat()
        log = record/'logs'/(step.replace(':', '-')+'.log')
        if step == 'publish':
            # publish_data writes its report only when it ran to the end; a stale one must not count.
            (record/'publish.json').unlink(missing_ok=True)
        if step == 'aramgg' and aramgg_only:
            state.setdefault('aramgg_before', aramgg_snapshot(workspace))
        code = runner(command, log, key+'\n' if step == 'aramgg' else None)
        state['steps'][step] = {'status': 'ok' if code == 0 else 'failed', 'exit_code': code,
                                'started_at': started, 'finished_at': clock().isoformat(),
                                'log': str(log.relative_to(record))}
        if step == 'fetch' and code == 0 and only is not None:
            # With isolated sources fetch succeeds when any source completed; a chosen source
            # that did not is the reason for the run: failed, and --resume fetches it again.
            missing = [s for s in PUBLIC_SOURCES if s in only and s in (read_intake(workspace).get('failed') or {})]
            if missing:
                code = 1
                state['steps'][step].update(status='failed', error='Chosen sources failed: '+', '.join(missing))
        if step == 'fetch' and code == 0:
            seed_last_good(workspace, previous=previous_intake(state, intakes))
        if step == 'aramgg' and aramgg_only and code == 0 and aramgg_snapshot(workspace) == state['aramgg_before']:
            # The published pack already has this ARAMGG snapshot: nothing new to build or publish.
            state.update(status='unchanged', finished_at=clock().isoformat())
            return finish(state, name, intakes, records, keep)
        # In a run of chosen sources, a chosen one is the run: its failure stays 'failed' and
        # --resume retries it, instead of falling back to its last good data.
        chosen = only is not None and step in only
        if step.startswith('items:'):
            source = step.split(':', 1)[1]
            if code == 0:
                copy_item_outputs(source, workspace/REFRESH, workspace/LAST_GOOD)
            elif not chosen and copy_item_outputs(source, workspace/LAST_GOOD, workspace/REFRESH):
                code = None  # fell back to the last good references
        elif step in SOURCE_STEPS and code != 0 and not chosen \
                and (step != 'conditionals' or conditionals_match(workspace)):
            # ARAMGG and the conditional builds publish their pointer only after a complete
            # acquisition, so the intake still points to the last good data. Conditional builds
            # of an older ARAMKit release cannot be kept: that failure stays and --resume retries.
            code = None
        if code is None:
            state['steps'][step]['status'] = 'degraded'
            state.setdefault('degraded', []).append(step)
            write(record/'daily.json', state)
            continue
        if code != 0:
            # A publish report with failed checks means nothing was uploaded and the last pack
            # stays: final for this run. Any other failure (a collector, the network, the GitHub
            # API mid-upload) leaves the run 'failed', which --resume continues from this step.
            checks_failed = (step == 'publish' and (record/'publish.json').exists()
                             and not read(record/'publish.json').get('ok'))
            state.update(status='checks_failed' if checks_failed else 'failed', failed_step=step,
                         finished_at=clock().isoformat())
            return finish(state, name, intakes, records, keep)
        write(record/'daily.json', state)
    report = read(record/'publish.json')
    # 'complete' even when degraded: the sources that failed kept their last good data (or were
    # excluded after a patch change), all listed in state['sources'] and state['degraded'].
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
    parser.add_argument('--only', metavar='SOURCES',
                        help='Collect only these sources, comma-separated ('+', '.join(SELECTABLE)
                             +'); the others keep the last published data, declared stale')
    key_group = parser.add_mutually_exclusive_group()
    key_group.add_argument('--aramgg-key-prompt', action='store_true', help='Read the ARAMGG key with hidden input')
    key_group.add_argument('--aramgg-key-stdin', action='store_true', help='Read the ARAMGG key from stdin (CI)')
    parser.add_argument('--verify-runtime', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify_runtime:
        print(json.dumps(verify_runtime(args.verify_runtime), ensure_ascii=True, indent=2))
        return 0
    try:
        args.only = only_sources(args.only)
    except ValueError as error:
        raise SystemExit(str(error))
    lock = STATE/'lock'
    acquire_lock(lock)
    try:
        if args.resume:
            unfinished = [n for n in daily_runs() if (job_state(RECORDS/n) or {}).get('status') in ('running', 'failed')]
            if not unfinished:
                raise SystemExit('No unfinished daily run to resume.')
            name = unfinished[-1]
            stored = only_sources((job_state(RECORDS/name) or {}).get('only'))
            if args.only and args.only != stored:
                raise SystemExit(f'{name} is a run of sources {stored!r}; resume it without --only or with the same sources.')
            args.only = stored
        else:
            name = f'daily-{now_utc():%Y%m%d-%H%M}'
            if (INTAKES/name).exists() or (RECORDS/name).exists():
                raise SystemExit(f'{name} already exists; use --resume or wait a minute.')
        # The key is needed only while the ARAMGG step has not succeeded (a resume may be past it).
        # A run of chosen sources without ARAMGG never needs the key.
        done = ((job_state(RECORDS/name) or {}).get('steps', {}).get('aramgg') or {}).get('status') == 'ok' \
            or (args.only is not None and 'aramgg' not in args.only)
        key = None if done else read_key(args.aramgg_key_prompt, args.aramgg_key_stdin)
        if not done and not key:
            raise SystemExit('The ARAMGG key is required (--aramgg-key-prompt or --aramgg-key-stdin).')
        if args.only is not None and args.publish:
            check_only_seed()
        print(f'Daily data job: data/intake/{name}', flush=True)
        state = run_job(name, key, args.publish, args.first, only=args.only)
        sources = state.get('sources') or {}
        summary = {'intake': name, 'only': state.get('only'), 'status': state['status'], 'failed_step': state.get('failed_step'),
                   'degraded': state.get('degraded', []), 'stale_sources': sources.get('stale', []),
                   'excluded_sources': sorted(sources.get('excluded') or {}),
                   'public_failures': sorted(sources.get('public_failures') or {}),
                   'published': state.get('published'), 'generation': state.get('generation'),
                   'patch': state.get('patch'), 'removed': state.get('retention_removed', [])}
        write(STATE/'latest.json', summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        return 0 if state['status'] in ('complete', 'unchanged') else 1
    finally:
        lock.unlink(missing_ok=True)


if __name__ == '__main__':
    sys.exit(main())
