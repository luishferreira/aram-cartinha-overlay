"""Activate reviewed local data for gameplay validation; never publish a release.

Six offline review receipts are required. The ingame review stays pending until
the candidate has actually been tested. Previous immutable runs are retained.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tools/data'))
from mayhem_data.common import atomic_json, read, file_digest
from mayhem_data.pipeline import verify_run
from tools.data.patches import Workflow
from tools.live.data_paths import load_pack


def activate(patch,intake,root=ROOT):
    root=Path(root).resolve();intake=Path(intake).resolve()
    if (root/'data/intake').resolve() not in intake.parents:
        raise ValueError('Candidate must be an intake within this project')
    workflow=Workflow(root)
    status=workflow.status(patch);state=workflow.load(patch)
    if any(v!='done' for k,v in status['steps'].items() if k!='ingame_smoke'):
        raise ValueError('Complete the six offline reviews before local activation')
    manifest=workflow.verify_candidate(state['candidate'])
    run=read(intake/'data/pipeline/current.json')['run']
    if manifest['run']!=run:raise ValueError('Intake differs from reviewed candidate')
    if read(root/'data/pipeline/current.json')['run']!=state['baseline_run']:
        raise ValueError('Active baseline changed; review before applying')
    derived=read(intake/'derived-candidate.json')
    if derived['data_run']!=run or not derived['runtime']['verified']:
        raise ValueError('Runtime candidate has not been verified')
    verify_run(intake/'data/pipeline',run)
    runtime_pointer=read(intake/'data/runtime/current.json')
    generation=runtime_pointer['generation']
    runtime_folder=intake/'data/runtime/runs'/generation
    runtime=load_pack(runtime_folder,runtime_pointer['manifest_sha256'])
    if runtime['data_run']!=run:raise ValueError('Runtime and research versions differ')
    backup=root/'data/patches'/patch/'local-activation'/generation
    backup.mkdir(parents=True,exist_ok=True)
    if (backup/'receipt.json').exists():raise ValueError('Candidate already has an activation receipt')
    folders=['research','data/sources/arammayhem','data/pipeline/raw','data/pipeline/runs',
             'data/build-classification/runs','data/item-sets/runs','data/recommendation/registries',
             'data/runtime/runs','data/runtime/reports','data/runtime/downloads']
    pointers={}
    def install(source):
        relative=source.relative_to(intake);target=(root/relative).resolve()
        if not target.is_relative_to(root):raise ValueError('Destination escaped project')
        expected=file_digest(source)
        if target.exists() and file_digest(target)==expected:return 0
        target.parent.mkdir(parents=True,exist_ok=True)
        temp=target.with_suffix(target.suffix+'.patch-download')
        shutil.copyfile(source,temp)
        if file_digest(temp)!=expected:raise ValueError('Changed candidate during copy')
        temp.replace(target)
        return 1
    pending=[]
    for folder in folders:
        for path in sorted((intake/folder).rglob('*')):
            if not path.is_file():continue
            if path.name=='current.json' or path.name.endswith('-current.json'):
                pointers[path.relative_to(intake).as_posix()]=path
            else:pending.append(path)
    copied=0
    pool=ThreadPoolExecutor(max_workers=4)
    try:
        jobs=[pool.submit(install,path) for path in pending]
        for number,job in enumerate(as_completed(jobs),1):
            copied+=job.result()
            if number%250==0:print(f'Candidate files verified/copied: {number}/{len(pending)}',flush=True)
    finally:pool.shutdown(wait=True,cancel_futures=True)
    for name in ['data/pipeline/current.json','data/build-classification/current.json',
                 'data/item-sets/current.json','data/runtime/current.json']:
        pointers[name]=intake/name
    # Validate copied immutable files before touching active runtime pointers.
    verify_run(root/'data/pipeline',run)
    load_pack(root/'data/runtime/runs'/generation,runtime_pointer['manifest_sha256'])
    previous={name:read(root/name) if (root/name).exists() else None for name in pointers}
    atomic_json(backup/'previous-pointers.json',previous)
    try:
        # Runtime is switched last; current consumers continue reading the old pack.
        order=sorted(pointers,key=lambda name:(name=='data/runtime/current.json',name))
        for name in order:atomic_json(root/name,read(pointers[name]))
    except Exception:
        for name,value in previous.items():
            if value is not None:atomic_json(root/name,value)
            else:(root/name).unlink(missing_ok=True)
        raise
    receipt={'at':datetime.now(timezone.utc).isoformat(),'patch':patch,'data_run':run,
             'runtime_generation':generation,'copied_files':copied,
             'previous_pointers':'previous-pointers.json','purpose':'local_ingame_validation',
             'ingame_smoke':status['steps']['ingame_smoke'],'release_published':False}
    atomic_json(backup/'receipt.json',receipt)
    state['history'].append({'event':'local_candidate_activated','at':receipt['at'],
        'data_run':run,'runtime_generation':generation,'release_published':False})
    workflow.save(state)
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('patch');parser.add_argument('--input-root',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(activate(args.patch,args.input_root),ensure_ascii=True,indent=2))
