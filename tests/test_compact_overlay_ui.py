"""Verify the compact score stays visible and refreshes without changing source tiers.

Painéis exclusivos, rolagem das notas e encaixe nas janelas ficaram em
tests/test_spec_overlay_redesign.py (ToggleButtons, NotesScrollKeepsOtherColumns,
HeaderFitsWindow e ComparisonTableFits), que cobrem o que os testes antigos daqui cobriam."""
import gc
import tkinter as tk
import unittest

from tools.live.compact_overlay import CompactCards


class Host:
    def make_overlay(self,window_id,**kwargs):return window_id


class CompactScoreLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Um Tk por classe; CompactCards novo por teste.
        cls.root=tk.Tk();cls.root.withdraw()
        def destroy():
            cls.root.destroy();cls.root=None;gc.collect()
        cls.addClassCleanup(destroy)

    def setUp(self):
        self.app=CompactCards(self.root,Host())
        # Measure the real Tk widgets without displaying extra windows on the desktop.
        self.app.show=lambda window,x,y,width,height,interactive=False:window.geometry(f'{width}x{height}')

    def tearDown(self):
        for callback in self.root.tk.splitlist(self.root.tk.call('after','info')):
            self.root.tk.call('after','cancel',callback)
        for child in self.root.winfo_children():child.destroy()
        self.app=None

    def card(self,value):
        return {'sources':{},'opgg_popularity':{'rank':215,'published_entries':300},
                'keitinha_score':{'value':value,'available_sources':3},'combo_evidence':{}}

    def test_score_refreshes_even_when_tiers_and_pick_position_do_not_change(self):
        self.app.render_slot(0,'Carta',self.card(81.3),None)
        label=self.app.headers[0][1]['score']
        # Cabeçalho mostra o score inteiro (meio para cima): 81,3 -> 81; 74,8 -> 75.
        self.assertEqual(label.cget('text'),'81')
        self.app.render_slot(0,'Carta',self.card(74.8),None)
        self.assertEqual(label.cget('text'),'75')
        self.app.render_slot(0,'Carta',self.card(None),None)
        self.assertEqual(label.cget('text'),'—')
