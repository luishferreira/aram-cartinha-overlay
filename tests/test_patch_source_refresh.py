"""Schema changes and intake isolation discovered during the 26.23 refresh."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'research'))
from html_tree import Tree
from normalize_item_source_audit import opgg
from tools.items.classification_cli import records_from_audit
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools/data'))
from mayhem_data.adapters import import_aramkit_items
from mayhem_data.model import Batch
from mayhem_data.validation import validate
from mayhem_data.fetch import pin_mcp_release
from tools.recommendation.policy import evidence_path


class PatchSourceRefreshTests(unittest.TestCase):
    def test_historical_policy_uses_verified_archive_but_current_tampering_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);old='a'*24;new='b'*24;payload=b'original catalog'
            sha=lambda raw:hashlib.sha256(raw).hexdigest()
            expected=sha(payload)
            def save(name,value):
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(value),'utf8');return path
            source=root/'research/catalog.json';source.parent.mkdir();source.write_bytes(b'new catalog')
            archive=root/'data/pipeline/raw'/expected;archive.parent.mkdir(parents=True);archive.write_bytes(payload)
            manifest=save(f'data/pipeline/runs/{old}/manifest.json',{'artifacts':{expected:{'archive_path':f'raw/{expected}'}}})
            registry=save('data/recommendation/registry.json',{'data_run':old,'data_manifest_sha256':sha(manifest.read_bytes())})
            policy={'data_run':old,'build_paths':{'registry_path':str(registry.relative_to(root)),
                    'registry_sha256':sha(registry.read_bytes())}}
            evidence={'path':'research/catalog.json','sha256':expected}
            save('data/pipeline/current.json',{'run':new})
            self.assertEqual(evidence_path(root,policy,evidence),archive)
            archive.write_bytes(b'tampered')
            with self.assertRaises(ValueError):evidence_path(root,policy,evidence)
            archive.write_bytes(payload)
            save('data/pipeline/current.json',{'run':old})
            with self.assertRaises(ValueError):evidence_path(root,policy,evidence)

    def test_mcp_resume_rejects_changed_or_unpinned_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with self.assertRaises(ValueError):pin_mcp_release(folder,{'a':{}},'A','a'*64)
            pin_mcp_release(folder,{},'A','a'*64)
            pin_mcp_release(folder,{'a':{}},'A','a'*64)
            with self.assertRaises(ValueError):pin_mcp_release(folder,{'a':{}},'B','b'*64)

    def test_aramkit_keeps_item_totals_and_slot_statistics_separate(self):
        batch=Batch('aramkit')
        data={'items':{'unfiltered':{'slots':{'2':[{'id':3074,'sampleCount':1068,
            'augmentSpecific':[{'id':2140,'sampleCount':1871,'pickRate':.7326},
                               {'id':2140,'sampleCount':608,'pickRate':.239,'slot':2}]}]}}}}
        import_aramkit_items(batch,data,'champion:game:106','fixture','16.23')
        conditional=[r for r in batch.observations if r['context']['scope']=='champion_augment_item']
        self.assertEqual([r['context']['slot'] for r in conditional],['all','2'])
        self.assertEqual([r['context']['reference_parent_slot'] for r in conditional],['2','2'])
        self.assertEqual([r['metrics']['sample_count']['value'] for r in conditional],[1871,608])
        self.assertTrue(validate([batch],set(),[],{'item:game:3074'},[])['publishable'])

    def test_opgg_counts_accept_integer_and_localized_string(self):
        for count in (1234,'1,234'):
            component={'mode':'aram_mayhem','data':[{'ids':[3003,3089,4645],
                'metaBuildItems':[], 'pick_rate':12.5,'win_rate':55.0,'play':count}]}
            flight='0:'+json.dumps([component,{'query':{'patch':'16.23'}}])+'\n'
            html='<script>self.__next_f.push('+json.dumps([1,flight])+')</script>'
            result=opgg(Tree(html).root,'https://op.gg/lol/modes/aram-mayhem/ahri/items',{})
            self.assertEqual(result['groups']['core'][0]['sample_games'],1234)
            self.assertEqual(result['groups']['core'][0]['pick_rate'],.125)
            self.assertEqual(result['published_modes'],['aram_mayhem'])
            self.assertEqual(result['patch'],'16.23')

    def test_classifier_uses_intake_references_without_old_archive_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'research/item-sources/patch-refresh'
            folder.joinpath('normalized').mkdir(parents=True)
            mayhem={'source':'arammayhem','champion_id':103,'champion_key':'ahri','patch':'26.23',
                'url':'https://arammayhem.com/build/ahri/','groups':{'core':[
                    {'source_position':1,'items':[{'game_item_id':3003},{'game_item_id':3089}]}]}}
            op={'source':'opgg','published_modes':['aram_mayhem'],'patch':'16.23',
                'url':'https://op.gg/lol/modes/aram-mayhem/ahri/items','groups':{'core':[
                    {'source_position':1,'item_ids':[3003,4645]}]}}
            for source,rows in [('arammayhem',[mayhem]),('opgg',[op]),('lemonnation',[])]:
                (folder/'normalized'/f'{source}.json').write_text(json.dumps({'records':rows}),'utf8')
            old=folder.parent/'opgg-items-2026-11-06/normalized'
            old.mkdir(parents=True)
            (old/'opgg.json').write_text('invalid historical payload','utf8')
            records,origins=records_from_audit(folder,root)
            self.assertEqual({r['source'] for r in records},{'arammayhem','opgg'})
            self.assertEqual({r['champion_id'] for r in records},{103})
            self.assertEqual(next(r['items'] for r in records if r['source']=='opgg'),[3003,4645])
            for name,digest in origins.items():
                self.assertEqual(hashlib.sha256((root/name).read_bytes()).hexdigest(),digest)


if __name__=='__main__':unittest.main()
