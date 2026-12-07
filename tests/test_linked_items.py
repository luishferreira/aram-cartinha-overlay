"""Card-linked items (ARAMKit augmentSpecific) and raw-data build-path fallback."""
import json
from pathlib import Path
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools/recommendation'))
from offline import general_path_selection
from tools.live.compact_overlay import linked_item_cells, observation_sections
from tools.live.source_cards import LINKED_MIN_SAMPLE, SourceReader, linked_variant


def synthetic_reader(rows):
    """Synthetic: an in-memory store with only the columns linked_items reads."""
    reader = SourceReader.__new__(SourceReader)
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('CREATE TABLE snapshots(id TEXT,source TEXT);'
                     'CREATE TABLE catalog(id INTEGER,entity_id TEXT,snapshot_id TEXT,names_json TEXT);'
                     'CREATE TABLE observations(id INTEGER,snapshot_id TEXT,entity_id TEXT,champion_id TEXT,'
                     'scope TEXT,context_json TEXT,metrics_json TEXT,patch TEXT,artifact TEXT,selector TEXT);')
    db.execute('INSERT INTO snapshots VALUES ("kit","aramkit")')
    for number, (item, card, context, sample, pick, wr) in enumerate(rows, 1):
        metrics = {'sample_count':{'value':sample}, 'pick_rate':{'value':pick}, 'win_rate':{'value':wr},
                   'synergy_delta':{'value':.01}}
        db.execute('INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (number, 'kit', f'item:game:{item}', 'champion:game:54', 'champion_augment_item',
                    json.dumps({'augment_id':f'augment:game:{card}', **context}), json.dumps(metrics),
                    '16.23', 'artifact', 'selector'))
    reader.db, reader.labels, reader.linked = db, {}, {}
    return reader


RAW_ALL = {'selection':'unfiltered', 'aggregation':'item_all_slots', 'reference_parent_slot':'all'}


def raw_slot(slot):
    return {'selection':'unfiltered', 'aggregation':'item_slot', 'reference_parent_slot':slot, 'slot':slot}


class LinkedItemTests(unittest.TestCase):
    def test_only_raw_data_all_slot_and_matching_slot_listings_are_used(self):
        self.assertEqual(linked_variant(RAW_ALL), 'all')
        self.assertEqual(linked_variant(raw_slot('2')), '2')
        self.assertIsNone(linked_variant({**RAW_ALL, 'selection':'filtered'}))
        # Re-listed all-slot links under a slot section duplicate the all-slot row.
        self.assertIsNone(linked_variant({**RAW_ALL, 'reference_parent_slot':'3'}))
        self.assertIsNone(linked_variant({**raw_slot('2'), 'slot':'3'}))

    def test_largest_sample_variant_represents_each_item_and_order_ignores_wr(self):
        reader = synthetic_reader([
            (3075, 3265, raw_slot('1'), 2277, .08, .68),
            (3075, 3265, raw_slot('3'), 3922, .15, .55),
            (6665, 3265, raw_slot('3'), 2278, .09, .99),
            (3742, 3265, RAW_ALL, LINKED_MIN_SAMPLE-1, .5, .7),
            (3143, 3049, RAW_ALL, 5000, .2, .6),
            (3075, 3265, {**raw_slot('3'), 'selection':'filtered'}, 9000, .9, .9)])
        rows = reader.linked_items(54, 3265)
        self.assertEqual([r['item_id'] for r in rows], ['item:game:3075', 'item:game:6665'])
        self.assertEqual(rows[0]['slot'], '3')
        self.assertEqual([v['slot'] for v in rows[0]['variants']], ['3', '1'])
        self.assertFalse(rows[0]['causal'])
        self.assertEqual(reader.linked_items(None, 3265), [])
        self.assertEqual(reader.linked_items(54, 1), [])

    def test_compact_cells_show_share_and_wr_and_mark_owned_items(self):
        reader = synthetic_reader([(3075, 3265, raw_slot('3'), 3922, .1499, .5479),
                                   (6665, 3265, raw_slot('3'), 2278, .0871, .5672)])
        card = {'linked_items':reader.linked_items(54, 3265), 'combo_evidence':{}}
        self.assertEqual(linked_item_cells(card, owned=[6665]),
                         [(3075, '15%', 'WR 55%', False), (6665, '9%', 'WR 57%', True)])
        self.assertEqual(linked_item_cells({'error':'x'}), [])
        heading, body = observation_sections(card, lambda ident:{3075:'Armadura de Espinhos'}.get(ident))[0]
        self.assertIn('Itens com esta carta', heading)
        # Tabela: nome numa linha, dados na seguinte; taxas com uma casa (14,99% -> 15,0%).
        lines = body.split('\n')
        self.assertIn('Slot\tUso\tWR\tΔ\tPartidas', lines)
        row = lines.index('Armadura de Espinhos')+1
        self.assertEqual(lines[row], '3º item\t15,0%\t54,8%\t+1,0\t3.922')

    def test_raw_data_path_fills_an_archetype_missing_from_filtered(self):
        self.assertEqual(general_path_selection({'filtered':3, 'unfiltered':4}, .5), 'filtered')
        self.assertEqual(general_path_selection({'unfiltered':4}, .26), 'unfiltered')
        self.assertEqual(general_path_selection({'unfiltered':4}, .01), 'unfiltered')
        self.assertIsNone(general_path_selection({'unfiltered':4}, .009))
        self.assertIsNone(general_path_selection({'unfiltered':4}, None))


class CurrentPackLinkedItemTests(unittest.TestCase):
    """Coverage of the active runtime pack, without pinning patch-specific numbers."""
    def setUp(self):
        from tools.live.data_paths import active_pack
        pack = active_pack(ROOT, verify_files=False)
        if pack is None or pack[1].get('version') != 'overlay-data-pack-5':
            self.skipTest('Requires a local overlay-data-pack-5 runtime')
        self.reader = SourceReader(ROOT, runtime_directory=pack[0])

    def tearDown(self):
        self.reader.close()

    def test_runtime_carries_linked_items_for_the_new_tank_card(self):
        rows = self.reader.linked_items(54, 3265)
        self.assertTrue(rows)
        self.assertTrue(all(r['metrics']['sample_count']['value'] >= LINKED_MIN_SAMPLE for r in rows))
        self.assertIn('item:game:3075', [r['item_id'] for r in rows])
        self.assertIn('linked_items', self.reader.read(54, 3265))


if __name__ == '__main__':
    unittest.main()
