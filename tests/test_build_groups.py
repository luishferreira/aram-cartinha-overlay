"""AD / AP / Tanque build groups: data, inference from items and the compact selector."""
import gc
import json
import sqlite3
import tkinter as tk
import unittest

from tools.live.compact_overlay import CompactCards, group_indicator, observation_sections
from tools.recommendation.build_groups import MIN_CARD_SAMPLE, compute, infer


def synthetic_db():
    """Synthetic ARAMKit-like profiles: one champion, three archetypes, one card."""
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE build_profiles(champion_id TEXT,augment_id TEXT,selection TEXT,archetype TEXT,'
               'context_json TEXT,metrics_json TEXT,item_set_json TEXT)')
    def add(card, selection, archetype, pick, sample, wr, items=(), profile_sample=0):
        context = {'archetype_metrics':{'pick_rate':{'value':pick}, 'sample_count':{'value':sample},
                                        'win_rate':{'value':wr}}}
        db.execute('INSERT INTO build_profiles VALUES (?,?,?,?,?,?,?)',
                   ('champion:game:22', card, selection, archetype, json.dumps(context),
                    json.dumps({'sample_count':{'value':profile_sample}}), json.dumps(list(items))))
    # General paths: AP 60%, crit 20% + on-hit 15% (AD 35%), tank 5% (below the 10% floor).
    add(None, 'unfiltered', 'ap', .60, 60000, .43, ['item:game:3115'], 30000)
    add(None, 'unfiltered', 'ap', .60, 60000, .43, ['item:game:4645'], 20000)
    add(None, 'unfiltered', 'crit', .20, 20000, .47, ['item:game:3031'], 15000)
    add(None, 'unfiltered', 'on_hit', .15, 15000, .49, ['item:game:3153'], 9000)
    add(None, 'unfiltered', 'tank', .05, 5000, .50, ['item:game:3075'], 4000)
    # Card games: strong inside AP, small sample inside AD.
    add('augment:game:2087', 'single_augment', 'ap', .8, 4000, .55)
    add('augment:game:2087', 'single_augment', 'crit', .1, 600, .40)
    add('augment:game:2087', 'single_augment', 'on_hit', .1, 300, .40)
    return db


class BuildGroupDataTests(unittest.TestCase):
    def setUp(self):
        self.data = compute(synthetic_db())['champions']['champion:game:22']

    def test_groups_merge_ad_archetypes_and_drop_rare_groups(self):
        self.assertEqual(self.data['options'], [{'group':'AP', 'share':.6}, {'group':'AD', 'share':.35}])
        self.assertEqual(self.data['baselines']['AD']['sample_count'], 35000)
        self.assertAlmostEqual(self.data['baselines']['AD']['win_rate'], round((20000*.47+15000*.49)/35000, 4))
        self.assertNotIn('Tanque', self.data['baselines'])

    def test_card_effect_needs_the_sample_floor_inside_each_group(self):
        card = self.data['cards']['augment:game:2087']
        self.assertEqual(card['AP'], {'win_rate':.55, 'sample_count':4000, 'delta':.12})
        self.assertNotIn('AD', card)  # 900 games < MIN_CARD_SAMPLE
        self.assertLess(900, MIN_CARD_SAMPLE)

    def test_items_infer_the_group_and_unknown_items_do_not_guess(self):
        self.assertEqual(infer(self.data, [3115]), 'AP')
        self.assertEqual(infer(self.data, [3031, 3153]), 'AD')
        self.assertIsNone(infer(self.data, [9999]))
        self.assertIsNone(infer(self.data, []))
        self.assertIsNone(infer(None, [3115]))

    def test_indicator_and_observations_show_the_active_group_only_with_data(self):
        card = {'build_groups':{'options':self.data['options'], 'baselines':self.data['baselines'],
                                'card':self.data['cards']['augment:game:2087']}, 'combo_evidence':{}}
        # Seta segue o sinal, uma casa, sem "pp": +0,12 -> "AP ▲12,0".
        self.assertEqual(group_indicator(card, 'AP')[0], 'AP ▲12,0')
        self.assertEqual(group_indicator(card, 'AD')[0], 'AD —')
        self.assertIsNone(group_indicator(card, None)[0])
        heading, body = observation_sections(card)[0]
        self.assertIn('por build', heading)
        lines = body.split('\n')
        self.assertIn('Build\tCom a carta\tBuild\tΔ\tPartidas', lines)
        self.assertIn('AP\t55,0%\t43,0%\t+12,0\t4.000', lines)
        self.assertIn('AD\tamostra abaixo de 1.000', lines)


class Host:
    def make_overlay(self, window_id, **kwargs):return window_id


class GroupSelectorTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk();self.root.withdraw()
        self.app = CompactCards(self.root, Host())
        self.shown = []
        def show(window, x, y, width, height, interactive=False):
            self.shown.append(window);window.geometry(f'{width}x{height}')
        self.app.show = show

    def tearDown(self):
        self.root.destroy();self.app = None;self.root = None;gc.collect()

    def test_selector_is_hidden_for_a_single_group_and_marks_automatic_choice(self):
        self.app.render_groups(True, [{'group':'AD', 'share':.9}], 'AD', False, 0, 0)
        self.assertNotIn(self.app.group_bar, self.shown)
        options = [{'group':'AP', 'share':.6}, {'group':'AD', 'share':.35}]
        self.app.render_groups(True, options, 'AP', 'common', 0, 0)
        self.assertIn(self.app.group_bar, self.shown)
        # Botões só com o nome; o motivo da escolha automática vai numa linha própria.
        self.assertEqual(self.app.group_buttons['AP'].cget('text'), 'AP')
        self.assertEqual(self.app.group_note.cget('text'), 'AP: build mais comum')
        self.assertTrue(self.app.group_note.winfo_manager())
        self.assertEqual(self.app.group_buttons['AD'].cget('text'), 'AD')
        self.assertFalse(self.app.group_buttons['Tanque'].winfo_manager())
        chosen = []
        self.app.on_group = chosen.append
        self.app.group_buttons['AD'].invoke()
        self.assertEqual(chosen, ['AD'])
        self.app.render_groups(True, options, 'AD', True, 0, 0)
        self.assertEqual(self.app.group_buttons['AD'].cget('text'), 'AD')
        self.assertEqual(self.app.group_buttons['AP'].cget('text'), 'AP')
        self.assertFalse(self.app.group_note.winfo_manager())

    def test_header_with_group_indicator_fits(self):
        card = {'sources':{}, 'opgg_popularity':{'rank':215, 'published_entries':300},
                'keitinha_score':{'value':100, 'available_sources':4}, 'combo_evidence':{},
                'build_groups':{'options':[], 'baselines':{}, 'card':{'Tanque':{'delta':-.1234}}}}
        self.app.render_slot(0, 'Carta', card, None, group='Tanque')
        self.root.update_idletasks()
        widgets = self.app.headers[0][1]
        self.assertEqual(widgets['group'].cget('text'), 'Tanque ▼12,3')
        # Janela 310x78 com borda de 1 px: o quadro interno dispõe de 308x76.
        frame = self.app.headers[0][0].winfo_children()[0]
        self.assertLessEqual(frame.winfo_reqwidth(), 308)
        self.assertLessEqual(frame.winfo_reqheight(), 76)


if __name__ == '__main__':
    unittest.main()
