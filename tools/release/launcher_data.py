"""Compile champion and spell aggregates from pinned research; never synthesize a tier."""
import hashlib
import json

from tools.items.probable_build import build_item_ids, champion_builds
from tools.items.static_sets import path_label, title_popularity


def riot_item_names(root):
    """pt-BR names from the pinned Riot item.json of the launcher assets, verified by hash."""
    folder = root/'research/launcher-assets'
    pointer = json.loads((folder/'current.json').read_text('utf8'))
    raw_manifest = (folder/pointer['version']/'manifest.json').read_bytes()
    if hashlib.sha256(raw_manifest).hexdigest()!=pointer['manifest_sha256']:
        raise ValueError('Launcher asset manifest changed')
    manifest = json.loads(raw_manifest)
    if not manifest.get('items_source_sha256'):
        return {}
    raw = (folder/pointer['version']/'item.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=manifest['items_source_sha256']:
        raise ValueError('Riot item catalog changed')
    return {k:v['name'] for k,v in json.loads(raw)['data'].items()}


def item_names(root, db, idents):
    """pt-BR item names for tooltips: Riot's pinned catalog, else the research catalog (OP.GG first)."""
    riot = riot_item_names(root)
    names = {}
    for ident in sorted(idents):
        if str(ident) in riot:
            names[str(ident)] = riot[str(ident)]
            continue
        name = None
        for (raw,) in db.execute('SELECT c.names_json FROM catalog c JOIN snapshots s ON s.id=c.snapshot_id '
                                 'WHERE c.entity_id=? ORDER BY CASE s.source WHEN "opgg" THEN 0 '
                                 'WHEN "blitz" THEN 1 ELSE 2 END,c.id', (f'item:game:{ident}',)):
            value = json.loads(raw)
            if value.get('pt-BR'):
                name = value['pt-BR']
                break
            name = name or value.get('en-US')
        names[str(ident)] = name or str(ident)
    return names


def compile_launcher(root, db, bundle):
    champions = json.loads((root/'research/champion-snapshots/champion-catalog.json').read_text('utf8'))['champions']
    output = {str(c['id']):{**c,'sources':{},'summoners':{},'paths':[],'path_popularity':{},'builds':[]}
              for c in champions}
    probable = champion_builds(root, db, bundle['data_run'])
    shown = set()
    for item_set in bundle['itemSets']:
        champion = str(item_set['associatedChampions'][0])
        label = path_label(item_set['title'])
        output[champion]['paths'].append(label)
        # Share of the champion's games on the path, as the shop title shows it; unmeasured stays absent.
        popularity = title_popularity(item_set['title'])
        if popularity:
            output[champion]['path_popularity'][label] = popularity
        # Same order as the shop (path popularity); paths without an ARAMKit route have no build.
        build = probable.get(champion,{}).get(label)
        if build:
            output[champion]['builds'].append({'path':label,**build})
            shown.update(build_item_ids(build))
    for row in db.execute('SELECT o.*,s.source FROM observations o JOIN snapshots s ON s.id=o.snapshot_id '
                          'WHERE o.entity_id LIKE "champion:game:%" AND o.scope="global" ORDER BY o.id'):
        if row['source'] not in ('aramkit','arammayhem'):
            continue
        if json.loads(row['context_json']).get('series')=='historical':
            continue
        metrics = json.loads(row['metrics_json'])
        if not all(metrics.get(k,{}).get('value') is not None for k in ('tier','win_rate')):
            continue
        target = output[row['entity_id'].rsplit(':',1)[1]]
        target['sources'][row['source']] = {'patch':row['patch'],'date':row['stats_date'],
            'artifact':row['artifact'], 'metrics':metrics}
    manifest_path = root/'research/aramkit-data/manifest.json'
    manifest = json.loads(manifest_path.read_text('utf8'))
    origins = {str(r['champion_id']):r for r in manifest if r.get('status')==200}
    for ident, champion in output.items():
        path = root/'research/aramkit-data/champion-details'/f'{ident}.json'
        origin = origins[ident]
        if hashlib.sha256(path.read_bytes()).hexdigest()!=origin['sha256']:
            raise ValueError('ARAMKit spell source changed: '+ident)
        raw = json.loads(path.read_text('utf8'))
        rows = []
        for row in raw.get('summoners',[]):
            ids = [s['id'] for s in row['spells']]
            if len(ids)!=2 or any(type(i) is not int or i<=0 for i in ids):
                raise ValueError('Invalid summoner spell pair')
            rows.append({'ids':ids,'rank':row.get('rank'),'pick_rate':row.get('pickRate'),
                         'win_rate':row.get('winRate'),'sample_count':row.get('sampleCount')})
        champion['summoners']['aramkit'] = {'rows':rows,'collected_at':origin['at'],
                                           'sha256':origin['sha256'],'url':origin['url']}
        champion['sources']['aramkit']['collected_at'] = origin['at']
    if any(set(c['sources'])!={'aramkit','arammayhem'} for c in output.values()):
        raise ValueError('Incomplete launcher champion coverage')
    return {'schema_version':1,'champions':output,'item_names':item_names(root,db,shown),'sources':{'aramkit':'ARAMKit','arammayhem':'Mayhem.com'},
            'spell_source':'aramkit','aramkit_manifest_sha256':hashlib.sha256(manifest_path.read_bytes()).hexdigest()}
