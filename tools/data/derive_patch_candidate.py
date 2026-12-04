"""Build item and runtime artifacts inside a verified patch intake, offline.

Does not activate the candidate in the project or change an installed app.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tools/data'))
sys.path.insert(0,str(ROOT/'tools/recommendation'))
from mayhem_data.common import read, atomic_json
from mayhem_data.pipeline import verify_run


def derive(root):
    root=Path(root).resolve()
    if (ROOT/'data/intake').resolve() not in root.parents:
        raise ValueError('Candidate must be inside data/intake')
    run=read(root/'data/pipeline/current.json')['run']
    verification=verify_run(root/'data/pipeline',run)
    report=read(root/'data/pipeline/runs'/run/'report.json')
    if not report['publishable']:raise ValueError('Candidate failed data validation')
    intake=read(root/'intake.json')
    if intake['status'] not in ('complete','partial'):raise ValueError('Public acquisition is incomplete')
    if not read(root/'research/aramgg-api/current.json').get('champion_sync_complete'):
        raise ValueError('ARAMGG acquisition is incomplete')
    for source in ('arammayhem','opgg','lemonnation'):
        if not read(root/f'research/item-sources/patch-refresh/{source}-coverage.json')['complete']:
            raise ValueError('Item references are incomplete: '+source)
    # Portraits and spell icons are separately pinned Riot assets. Copy only the
    # selected release, keeping its original version and checksums.
    assets=ROOT/'research/launcher-assets'
    selected=read(assets/'current.json')
    shutil.copytree(assets/selected['version'],root/'research/launcher-assets'/selected['version'],dirs_exist_ok=True)
    atomic_json(root/'research/launcher-assets/current.json',selected)
    exclusions=root/'data/item-sets/export-exclusions.json'
    exclusions.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(ROOT/'data/item-sets/export-exclusions.json',exclusions)
    from offline import extract_registry, write
    registry=extract_registry(root,run)
    write(root/f'data/recommendation/registries/build-paths-{run}.json',registry)
    from tools.items.classification_cli import publish
    classification=publish(root,root/'research/item-sources/patch-refresh')
    from tools.items.static_sets import export_all
    items=export_all(root)
    from tools.release.data_pack import build
    runtime=build(root)
    result={'data_run':run,'research_verification':verification,
            'registry_coverage':registry['coverage'],
            'classifier_release':classification['release'],
            'classification_validation':classification['validation'],
            'item_generation':items['generation'],'item_sets':items['sets'],
            'champions':items['champions'],'runtime':runtime,
            'active_project_unchanged':True,'ingame_smoke':'pending'}
    atomic_json(root/'derived-candidate.json',result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-root',type=Path,required=True)
    print(json.dumps(derive(parser.parse_args().input_root),ensure_ascii=True,indent=2))
