"""Refresh preserved item pages in an isolated intake, with resumable archives.

Champion rarity recommendations share the same Mayhem pages and are refreshed
alongside items. No source patch is inferred from the acquisition date.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'research'))
from audit_item_sources import Archive, write
from html_tree import Tree
from normalize_external_pages import clean
from normalize_item_source_audit import arammayhem, opgg, lemon


MAX_WITHOUT_TABLES=.05   # OP.GG champions allowed without an item table before the step fails
MAX_UNRESOLVED=.02       # arammayhem recommendations allowed without a game identity
MAX_WITHOUT_CORE=.25     # arammayhem champions allowed without Core Builds before the step fails


def collect(root,source):
    root=Path(root).resolve()
    if (ROOT/'data/intake').resolve() not in root.parents:
        raise ValueError('References must be staged inside a patch intake')
    folder=root/'research/item-sources/patch-refresh'
    archive=Archive(folder/source)
    catalog=json.loads((root/'research/champion-snapshots/champion-catalog.json').read_text('utf8'))['champions']
    champions={c['key'].lower():c['id'] for c in catalog}
    aliases={re.sub('[^a-z0-9]','',c[field].lower()):c['id'] for c in catalog for field in ['name','key']}
    if source=='arammayhem':
        urls=[f'https://arammayhem.com/build/{c["key"].lower()}/' for c in catalog]
        item_data=json.loads(archive.get('https://arammayhem.com/data/v1/latest/items.json'))
        item_map={r['itemId']:int(r['gameItemId']) for r in item_data['rows'] if r.get('gameItemId')}
        names=defaultdict(set)
        for row in json.loads((root/'research/public-snapshots/opgg-augments-enus.json').read_text('utf8'))['data']:
            names[clean(row['name'])].add(row['id'])
        sys.path.insert(0,str(ROOT/'tools/data'))
        from mayhem_data.adapters import identity_from_research
        identities=identity_from_research(root)
        downloads=root/'data/sources/arammayhem'
        snapshot=json.loads((downloads/'current.json').read_text('utf8'))['snapshot']
        augment_rows=json.loads((downloads/snapshot/'latest/augments.json').read_text('utf8'))['rows']
        native_by_slug={r['slug']:r['augmentId'] for r in augment_rows}
    elif source=='opgg':
        urls=[f'https://op.gg/lol/modes/aram-mayhem/{c["key"].lower()}/items' for c in catalog]
    else:
        old=json.loads((ROOT/'research/item-sources/2026-11-06/manifest.json').read_text('utf8'))
        urls=[u for u in old['records'] if u.startswith('https://lemonnation.gg/builds/') and '?build=' in u]
    rows=[]; tiers=[]; unmatched=[]; without_tables=[]
    for index,url in enumerate(urls,1):
        raw=archive.get(url);meta=archive.manifest['records'][url]
        origin={'file':(archive.out/meta['file']).relative_to(root).as_posix(),
                'sha256':meta['sha256'],'collected_at':meta['collected_at']}
        tree=Tree(raw.decode('utf8')).root
        row=(arammayhem(tree,url,origin,item_map,champions) if source=='arammayhem' else
             opgg(tree,url,origin) if source=='opgg' else lemon(tree,url,origin))
        if source=='opgg' and row['published_modes']!=['aram_mayhem']:
            # A real champion page (its query carries the patch) with no item table at all (Yorick
            # since 12/12/2026) is "no OP.GG data" for that champion; the consumers already skip it.
            # Another mode, or a page that is not the champion page (challenge, error), is an error.
            if row['published_modes'] or row['groups'] or not row['patch']:
                raise ValueError('Wrong or missing OP.GG mode: '+url)
            without_tables.append(url)
        if source=='lemonnation':
            row['champion_id']=aliases.get(re.sub('[^a-z0-9]','',row['champion_key'].lower()))
            if row['champion_id'] is None:raise ValueError('Unknown editorial champion: '+url)
        rows.append(row)
        if source=='arammayhem':
            for anchor in tree.find('a',lambda n:n.attrs.get('href','').startswith('/augments/')):
                rarity=next(anchor.find('span',lambda n:n.attrs.get('data-recommendation-rank')=='rarity'),None)
                overall=next(anchor.find('span',lambda n:n.attrs.get('data-recommendation-rank')=='overall'),None)
                # Since 18/12/2026 the page publishes only the rank inside the rarity; the overall
                # rank (never used by the runtime) stays unknown when absent.
                if not rarity:continue
                title=next(anchor.find('div',lambda n:'title' in n.attrs),None)
                if title is None:raise ValueError('Recommendation name missing: '+url)
                name=title.attrs['title'];ids=names[clean(name)]
                if not ids and name.startswith('Quest: '):ids=names[clean(name.removeprefix('Quest: '))]
                if not ids:
                    native=anchor.attrs['href'].rstrip('/').rsplit('/',1)[-1]
                    resolved=identities.augment(native_by_slug.get(native,native),name)
                    if resolved.startswith('augment:game:'):ids={int(resolved.rsplit(':',1)[1])}
                if len(ids)>1:
                    # Several game identities for one name means a broken catalog: always an error.
                    raise ValueError(f'Ambiguous recommendation identity {name!r}: {url}')
                if not ids:
                    unmatched.append({'url':url,'name':name,'reason':'no_identity'});continue
                rm=re.fullmatch(r'([SABCDE][+-]?) · #(\d+)',rarity.text())
                om=re.fullmatch(r'Overall ([SABCDE][+-]?) · #(\d+)',overall.text()) if overall else None
                if not rm or (overall and not om):raise ValueError('Recommendation schema changed: '+url)
                pick=re.search(r'Appearance rate: ([\d.]+)%',anchor.text())
                tiers.append({'source':source,'champion_id':row['champion_id'],'augment_id':next(iter(ids)),
                    'name':name,'tier_raw':rm[1],'rank':int(rm[2]),'overall_tier_raw':om[1] if om else None,
                    'overall_rank':int(om[2]) if om else None,'pick_rate':float(pick[1])/100 if pick else None,
                    'patch':row['patch'],'stats_date':row['data_date'],'origin':origin,'url':url})
        if index%20==0:print(f'{source} references: {index}/{len(urls)}',flush=True)
    if len(rows)!=len(urls):raise ValueError('Incomplete reference acquisition')
    without_core=[r['url'] for r in rows if 'core' in r.get('missing_groups',[])] if source=='arammayhem' else []
    if len(without_core)>MAX_WITHOUT_CORE*len(urls):
        raise ValueError(f'arammayhem Core Builds missing for {len(without_core)} of {len(urls)} champions: '
                         f'{without_core[:8]}')
    if len(without_tables)>MAX_WITHOUT_TABLES*len(urls):
        # Many champions at once means the page changed, not a few champions without data.
        raise ValueError(f'OP.GG item tables missing for {len(without_tables)} of {len(urls)} champions: '
                         f'{without_tables[:8]}')
    if source=='arammayhem':
        write(folder/'unresolved-recommendations.json',unmatched)
        # A card only this source lists (Double Defense on 18/12/2026: absent from the OP.GG,
        # ARAMKit and Blitz catalogs) has no game identity: left out and recorded, never matched
        # by approximation. Many at once means the identity mapping broke.
        if len(unmatched)>MAX_UNRESOLVED*(len(tiers)+len(unmatched)):
            raise ValueError(f'Unresolved recommendation identities: {unmatched[:8]}')
        if {r['champion_id'] for r in tiers}!=set(champions.values()):raise ValueError('Incomplete rarity tiers')
        write(root/'research/external-pages-normalized.json',tiers)
    write(folder/'normalized'/f'{source}.json',{'schema':'item-source-research-1','metric_unit':'proportion','records':rows})
    report={'source':source,'pages':len(rows),'patches':dict(Counter(r['patch'] for r in rows)),
            'recommendations':len(tiers),'complete':True,
            **({'without_tables':without_tables} if source=='opgg' else {}),
            **({'without_core':without_core,'unresolved_recommendations':len(unmatched)} if source=='arammayhem' else {})}
    write(folder/f'{source}-coverage.json',report)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-root',type=Path,required=True)
    parser.add_argument('--source',choices=['arammayhem','opgg','lemonnation'],required=True)
    args=parser.parse_args()
    print(json.dumps(collect(args.input_root,args.source)))
