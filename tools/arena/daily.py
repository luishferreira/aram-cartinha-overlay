"""Daily Arena data: collect, build research and runtime, check and (optionally) publish.

Separate from the Mayhem daily job (tools/data/daily.py): own intake round, research run,
runtime generation and release (`arena-data-latest`). A failure here never touches Mayhem
data or its publication. Nothing is activated in this checkout: the new run and generation
are built next to the active ones and published straight from their folders.

Stops without publishing when a source did not complete or the research run has an error
check (unknown stays unknown: no partial pack is shipped as if it were complete).

Each research run gives two packs, published together: schema 1 (cards, for apps released
before items) and schema 2 (cards + items). A research run without item tables gives only the
schema 1 pack.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.arena import acquire, pipeline, publish, runtime  # noqa: E402
from tools.arena.runtime_reader import SCHEMA_VERSIONS  # noqa: E402

RECORD = ROOT / 'data' / 'local' / 'arena-daily'


def save(record, folder=RECORD):
    folder = Path(folder)
    (folder / 'runs').mkdir(parents=True, exist_ok=True)
    text = json.dumps(record, ensure_ascii=False, indent=2)
    (folder / 'runs' / f'{record["round"]}.json').write_text(text, encoding='utf-8')
    (folder / 'latest.json').write_text(text, encoding='utf-8')


def run(round_name=None, publish_pack=False, first=False, steps=None, record_folder=RECORD, build_only=False,
        accept_drop=()):
    """steps: injectable (acquire, research, runtime, publish) for tests.

    build_only stops after the runtime build (ok=True, stage 'built'): the CI collects without the
    repository token and publishes in a later step with `resume`.
    """
    steps = steps or {'acquire': acquire.run, 'research': pipeline.build, 'runtime': runtime.build,
                      'publish': publish.run}
    round_name = round_name or 'daily-' + datetime.now(timezone.utc).strftime('%Y-%m-%d')
    record = {'round': round_name, 'started_at': datetime.now(timezone.utc).isoformat(),
              'stage': 'acquire', 'ok': False, 'published': False}
    try:
        intake = steps['acquire'](round_name)
        record['acquisition'] = {s: {k: intake[s].get(k) for k in ('status', 'ok', 'no_data', 'reason')}
                                 for s in acquire.SOURCES}
        incomplete = [s for s in acquire.SOURCES if intake[s].get('status') != 'complete']
        if incomplete:
            record['stopped'] = f'sources not complete: {incomplete}'
            return record
        record['stage'] = 'research'
        research = steps['research'](round_name)
        record['research_run'] = research['run_id']
        record['research_checks'] = [c for c in research.get('checks', []) if c.get('level') in ('error', 'warning')]
        if not research.get('ok'):
            record['stopped'] = 'research run has error checks'
            return record
        record['stage'] = 'runtime'
        schemas = SCHEMA_VERSIONS if research.get('schema_version', 0) >= runtime.ITEM_RESEARCH_SCHEMA else (1,)
        generations = [steps['runtime'](research['run_id'], schema=s)['generation'] for s in schemas]
        record['generations'] = generations
        record['generation'] = generations[-1]
        if build_only:
            record.update(stage='built', ok=True)
            return record
        record['stage'] = 'publish'
        report = steps['publish'](generations, publish=publish_pack, first=first,
                                  **({'accept_drop': tuple(accept_drop)} if accept_drop else {}))
        record['checks'] = report['checks']
        record['unchanged'] = report.get('unchanged', False)
        record['published'] = report['published']
        record['ok'] = report['ok']
        if not report['ok']:
            record['stopped'] = 'publication checks failed'
        return record
    except Exception as error:   # recorded, never half-published: the index goes up last
        record['stopped'] = f'{type(error).__name__}: {str(error)[:300]}'
        return record
    finally:
        record['finished_at'] = datetime.now(timezone.utc).isoformat()
        save(record, record_folder)


def resume(publish_pack=False, first=False, publish_step=None, record_folder=RECORD, accept_drop=()):
    """Publish the generation a `build_only` run left; anything else stays unpublished."""
    publish_step = publish_step or publish.run
    path = Path(record_folder) / 'latest.json'
    record = json.loads(path.read_text('utf-8')) if path.exists() else {'round': 'unknown'}
    if record.get('stage') != 'built' or not record.get('ok') or not record.get('generation'):
        record.setdefault('stopped', 'nothing built to publish')
        record['ok'] = False
        return record
    record.update(stage='publish', ok=False)
    try:
        report = publish_step(record.get('generations') or record['generation'], publish=publish_pack, first=first,
                              **({'accept_drop': tuple(accept_drop)} if accept_drop else {}))
        record.update(checks=report['checks'], unchanged=report.get('unchanged', False),
                      published=report['published'], ok=report['ok'])
        if not report['ok']:
            record['stopped'] = 'publication checks failed'
    except Exception as error:
        record['stopped'] = f'{type(error).__name__}: {str(error)[:300]}'
    finally:
        record['finished_at'] = datetime.now(timezone.utc).isoformat()
        save(record, record_folder)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--round', help='Intake round name (default: daily-<UTC date>)')
    parser.add_argument('--publish', action='store_true', help='Publish when every check passes')
    parser.add_argument('--first', action='store_true', help='Very first publication only')
    parser.add_argument('--accept-drop', action='append', choices=publish.SOURCES, default=[],
                        help='Accept a row/champion drop of this source once (manual run)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--build-only', action='store_true', help='Collect and build; publish later with --resume')
    mode.add_argument('--resume', action='store_true', help='Check/publish what --build-only left')
    args = parser.parse_args(argv)
    if args.resume:
        record = resume(args.publish, args.first, accept_drop=args.accept_drop)
    else:
        record = run(args.round, args.publish, args.first, build_only=args.build_only,
                     accept_drop=args.accept_drop)
    print(json.dumps({k: record.get(k) for k in ('round', 'stage', 'ok', 'published', 'unchanged',
                                                 'generations', 'stopped')}, ensure_ascii=False))
    return 0 if record['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
