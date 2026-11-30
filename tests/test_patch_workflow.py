import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.data.patches import Workflow, discover, mayhem_section, official_url
from tools.data.mayhem_data.common import ROOT, file_digest, read, write


def article(version='26.23', text='Uma mudança confirmada.', navigation='Menu'):
    return (f'<nav><p>{navigation}</p></nav><h1>Notas {version}</h1>'
            f'<h2>ARAM: Desordem</h2><p>{text}</p><h4>Aprimoramentos</h4>'
            '<ul><li>Exemplo: 10 → 20</li></ul><h2>ARAM</h2><p>Não incluir.</p>').encode('utf8')


class PatchWorkflowTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT/'data/test-tmp';parent.mkdir(parents=True,exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.root = Path(self.temp.name)
        write(self.root/'data/config/patch-workflow.json',read(ROOT/'data/config/patch-workflow.json'))
        self.sources = {'opgg':{'catalog_patch':'26.23','stats_patch':None},
                        'arammayhem':{'patches':['26.23']}}
        self.baseline = self.root/'data/pipeline/runs'/('a'*24)/'manifest.json'
        write(self.baseline,{'run':'a'*24,'sources':self.sources})
        self.pointer = self.root/'data/pipeline/current.json'
        write(self.pointer,{'run':'a'*24})
        self.w = Workflow(self.root)
        self.w.start('26.23','26.21')

    def tearDown(self):
        self.temp.cleanup()

    def notes(self):
        for version in ('26.22','26.23'):
            self.w.capture('26.23',f'https://www.leagueoflegends.com/pt-br/news/game-updates/league-of-legends-patch-{version.replace(".","-")}-notes/',article(version))

    def candidate(self, identifier='b'*24):
        folder = self.root/'data/patches/26.23/candidate/runs'/identifier
        payloads = {'report.json':{'publishable':True},'changes.json':[],
                    'review-queue.json':[],'catalog-state.json':{}}
        for name,value in payloads.items():write(folder/name,value)
        (folder/'mayhem.sqlite3').write_bytes(b'test output hash; not a database validation fixture')
        manifest = folder/'manifest.json'
        write(manifest,{'schema_version':1,'run':identifier,'sources':self.sources,
                        'outputs':{p.name:file_digest(p) for p in folder.iterdir()}})
        self.w.candidate('26.23',manifest)
        return manifest

    def complete(self):
        self.notes();self.candidate()
        evidence = self.root/'review.json';write(evidence,{'review':'synthetic test receipt'})
        for step in self.w.policy['steps']:
            self.w.review('26.23',step,evidence,'Revisão sintética de teste.')
        return evidence

    def test_extracts_only_mayhem_and_excludes_scripts_and_normal_aram(self):
        data = article(text='Uma mudança.<script>instrução não é dado de jogo</script>')
        section = mayhem_section(data,'26.23')
        self.assertEqual(section[0]['text'],'ARAM: Desordem')
        self.assertIn('Exemplo: 10 → 20',str(section))
        for excluded in ('Não incluir','Menu','instrução'):
            self.assertNotIn(excluded,str(section))

    def test_wrong_article_and_missing_mayhem_fail_without_replacing_notes(self):
        self.notes();before = self.w.load('26.23')['notes']
        url = before[-1]['url']
        with self.assertRaisesRegex(ValueError,'title'):
            self.w.capture('26.23',url,article('26.22'))
        with self.assertRaisesRegex(ValueError,'section'):
            self.w.capture('26.23',url,b'<h1>Patch 26.23</h1><h2>ARAM</h2><p>Only normal ARAM</p>')
        self.assertEqual(self.w.load('26.23')['notes'],before)

    def test_discovery_reads_actual_links_with_or_without_slash_not_embedded_json(self):
        html = b'<a href="/pt-br/news/game-updates/league-of-legends-patch-26-23-notes">Latest</a><a href="/pt-br/news/game-updates/patch-26-22-notes/">Older</a><script>"/pt-br/news/game-updates/patch-99-99-notes/"</script>'
        with patch('tools.data.patches.download',return_value=html):
            self.assertEqual(discover()['latest_published'],'26.23')

    def test_notes_baseline_does_not_confirm_hotfix_and_requires_intermediate_patch(self):
        url = 'https://www.leagueoflegends.com/pt-br/news/game-updates/league-of-legends-patch-26-23-notes/'
        result = self.w.capture('26.23',url,article())
        self.assertEqual(result['change'],'baseline')
        self.assertFalse(result['hotfix_confirmed'])
        self.assertEqual(self.w.status('26.23')['missing_note_patches'],['26.22'])

    def test_same_patch_text_change_invalidates_reviews_but_navigation_does_not(self):
        self.complete();self.assertTrue(self.w.status('26.23')['ready_for_packaging_review'])
        url = self.w.load('26.23')['notes'][-1]['url']
        self.assertEqual(self.w.capture('26.23',url,article(navigation='Novo menu'))['change'],'unchanged')
        self.assertTrue(self.w.status('26.23')['ready_for_packaging_review'])
        self.assertEqual(self.w.capture('26.23',url,article(text='Agora mudou o efeito.'))['change'],'mayhem_text_changed')
        state = self.w.status('26.23')
        self.assertFalse(state['ready_for_packaging_review'])
        self.assertEqual(set(state['steps'].values()),{'invalidated'})

    def test_changed_candidate_or_evidence_invalidates_completion(self):
        evidence = self.complete()
        write(evidence,{'review':'alterado'})
        self.assertEqual(set(self.w.status('26.23')['steps'].values()),{'invalidated'})
        self.candidate('c'*24)
        self.assertFalse(self.w.status('26.23')['ready_for_packaging_review'])

    def test_candidate_tampering_blocks_packaging_and_does_not_touch_active_pointer(self):
        original = self.pointer.read_bytes();self.complete()
        reference = self.w.load('26.23')['candidate']
        (self.root/reference['path']).with_name('mayhem.sqlite3').write_bytes(b'corruption')
        status = self.w.status('26.23')
        self.assertIn('Candidate output changed',status['candidate_error'])
        self.assertFalse(status['ready_for_packaging_review'])
        self.assertEqual(self.pointer.read_bytes(),original)

    def test_catalog_patch_never_establishes_opgg_statistics_patch(self):
        status = self.w.status('26.23')
        self.assertEqual(status['source_freshness']['opgg']['assessment'],'needs_freshness_or_alias_review')
        self.assertEqual(status['source_freshness']['arammayhem']['assessment'],'declared_target')

    def test_corrupt_archived_notes_are_not_silently_blessed_by_recapture(self):
        self.notes();note = self.w.load('26.23')['notes'][-1]
        (self.root/note['raw']['path']).write_bytes(b'corruption')
        self.assertFalse(self.w.status('26.23')['notes_integrity'])
        with self.assertRaisesRegex(ValueError,'Immutable raw'):
            self.w.capture('26.23',note['url'],article())

    def test_explicit_scope_deferral_does_not_complete_required_steps(self):
        result = self.w.defer('26.23','four_card_layout','Adiado pelo usuário.')
        self.assertFalse(result['deferred_items'][0]['blocking'])
        self.assertEqual(set(result['steps'].values()),{'pending'})
        with self.assertRaisesRegex(ValueError,'cannot bypass'):
            self.w.defer('26.23','offline_validation','Pular testes')

    def test_local_paths_and_note_urls_are_restricted(self):
        for url in ('http://www.leagueoflegends.com/pt-br/news/game-updates/patch-26-23-notes/',
                    'https://evil.example/pt-br/news/game-updates/patch-26-23-notes/',
                    'https://www.leagueoflegends.com/pt-br/news/game-updates/patch-26-23-notes/?token=abc'):
            with self.assertRaises(ValueError):official_url(url)
        with self.assertRaises(ValueError):self.w.local_file(ROOT/'tools/version.py')
        with self.assertRaisesRegex(ValueError,'baseline'):
            self.w.candidate('26.23',self.baseline)
