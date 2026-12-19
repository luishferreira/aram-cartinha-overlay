"""Testes de especificação do redesenho visual do overlay de partida (compact-v2).

Expectativas derivadas do pedido do redesenho (itens 1-9), de CLAUDE.md, de
docs/debug-overlay.md e de docs/data/keitinha-score.md, nunca da saída do código.
Todas as cartas e builds abaixo são sintéticas. Sem LoL, sem rede, sem janela visível
(o `show` é substituído para medir os widgets reais) e sem escrever no perfil do usuário.
"""
import argparse
import gc
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import tkinter as tk
import unittest

from tools.live import compact_overlay
from tools.live.compact_overlay import (CompactCards, combo_summary, comparison_best, comparison_rows,
                                        group_indicator, header_score_text, header_tiers, linked_item_cells,
                                        observation_sections, pick_text, score_caption, score_text)
from tools.ui import theme

ROOT = Path(__file__).resolve().parents[1]
_USER_DIR = tempfile.TemporaryDirectory(prefix='synthetic-overlay-user-')


def setUpModule():
    os.environ['ARAM_CARTINHA_USER_DIR'] = _USER_DIR.name


def tearDownModule():
    os.environ.pop('ARAM_CARTINHA_USER_DIR', None)
    _USER_DIR.cleanup()


# --- Fixtures sintéticas -------------------------------------------------------------------

SOURCE_KEYS = {'AK': 'aramkit', 'BL': 'blitz', 'OP': 'opgg', 'AM': 'arammayhem_champion_tier'}


def synthetic_row(tier=None, **metrics):
    values = {key: {'value': value} for key, value in metrics.items()}
    if tier is not None:
        values['tier'] = {'value': tier}
    return {'scope': 'champion', 'patch': 'synthetic', 'context': {}, 'metrics': values}


def synthetic_pair(members, missing, source='aramkit', kind='observed_pair', win_rate=.612):
    return {'kind': kind, 'source': source,
            'status': 'observed_path' if missing else 'completes_observed',
            'member_names': list(members), 'selected_members': [f'augment:game:{9000+i}' for i in range(len(members))],
            'missing_names': list(missing), 'missing_members': [f'augment:game:{9100+i}' for i in range(len(missing))],
            'metrics': {'win_rate': {'value': win_rate}, 'sample_count': {'value': 1500}}}


def synthetic_note(text, others=(), members=()):
    return {'text': text, 'source': 'arammayhem', 'member_names': list(members),
            'selected_members': [f'augment:game:{9200+i}' for i in range(len(members))],
            'other_names': list(others), 'other_members': [f'augment:game:{9300+i}' for i in range(len(others))]}


def synthetic_linked(item, pick=.15, wr=.548, sample=3922, slot='3', delta=.01):
    return {'item_id': f'item:game:{item}', 'slot': slot, 'name': f'Synthetic item {item}', 'causal': False,
            'metrics': {'pick_rate': {'value': pick}, 'win_rate': {'value': wr},
                        'sample_count': {'value': sample}, 'synergy_delta': {'value': delta}}}


def synthetic_card(score=81.3, available=3, tiers=None, rank=(26, 215), observed=(), editorial=(),
                   linked=(), groups=None, kit_wr=None, kit_pick=None, gg_wr=None):
    tiers = {'AK': 'A', 'BL': 'S', 'OP': 'B', 'AM': 'C'} if tiers is None else tiers
    sources = {key: None for key in ('aramkit', 'blitz', 'opgg', 'arammayhem_champion_tier', 'aramgg')}
    for sigla, letter in tiers.items():
        if letter is not None:
            sources[SOURCE_KEYS[sigla]] = synthetic_row(letter)
    kit_metrics = {k: v for k, v in (('win_rate', kit_wr), ('pick_rate', kit_pick)) if v is not None}
    if kit_metrics:
        sources['aramkit'] = synthetic_row(tiers.get('AK'), **kit_metrics)
    if gg_wr is not None:
        sources['aramgg'] = synthetic_row(None, win_rate=gg_wr)
    card = {'sources': sources, 'data_run': 'synthetic-run',
            'keitinha_score': {'model_version': '1.1.0', 'value': score, 'expected_sources': 3,
                               'available_sources': available if score is not None else 0},
            'opgg_popularity': {'rank': rank[0], 'published_entries': rank[1]} if rank else None,
            'combo_evidence': {'observed': list(observed), 'editorial': list(editorial)},
            'linked_items': list(linked)}
    if groups is not None:
        card['build_groups'] = groups
    return card


def synthetic_groups(card_effects, options=(('AP', .6), ('AD', .35))):
    return {'options': [{'group': g, 'share': s} for g, s in options],
            'baselines': {'AP': {'win_rate': .43, 'sample_count': 60000},
                          'AD': {'win_rate': .47, 'sample_count': 35000}},
            'card': card_effects}


# --- Utilitários de medição ----------------------------------------------------------------

def managed(widget):
    return widget.winfo_manager() != ''


def walk(widget, only_visible=True):
    """Descendentes geridos (pack/grid/place); com only_visible, não desce em filhos esquecidos."""
    for child in widget.winfo_children():
        if only_visible and not isinstance(child, tk.Toplevel) and not managed(child):
            continue
        yield child
        yield from walk(child, only_visible)


def visible_texts(window):
    return [w.cget('text') for w in walk(window) if isinstance(w, (tk.Label, tk.Button)) and w.cget('text')]


def wcag(root, foreground, background):
    """Contraste WCAG 2 calculado aqui, sem usar theme.contrast."""
    def lum(color):
        channels = [c/65535 for c in root.winfo_rgb(color)]
        channels = [c/12.92 if c <= .03928 else ((c+.055)/1.055)**2.4 for c in channels]
        return .2126*channels[0]+.7152*channels[1]+.0722*channels[2]
    high, low = sorted((lum(foreground), lum(background)), reverse=True)
    return (high+.05)/(low+.05)


def hex_wcag(foreground, background):
    def lum(value):
        channels = [int(value[i:i+2], 16)/255 for i in (1, 3, 5)]
        channels = [c/12.92 if c <= .03928 else ((c+.055)/1.055)**2.4 for c in channels]
        return .2126*channels[0]+.7152*channels[1]+.0722*channels[2]
    high, low = sorted((lum(foreground), lum(background)), reverse=True)
    return (high+.05)/(low+.05)


def shared_root(cls):
    """Tk oculto compartilhado pela classe; destruído (com gc) no fim da classe."""
    root = tk.Tk()
    root.withdraw()

    def destroy():
        clear_root(root)
        root.destroy()
        gc.collect()
    cls.addClassCleanup(destroy)
    return root


def clear_root(root):
    """Isolamento entre testes: cancela `after` pendentes e destrói todo widget filho do root."""
    for callback in root.tk.splitlist(root.tk.call('after', 'info')):
        root.tk.call('after', 'cancel', callback)
    for child in root.winfo_children():
        child.destroy()


class Host:
    def make_overlay(self, window_id, **kwargs):
        return window_id


class OverlayCase(unittest.TestCase):
    """Padrão de tests/test_compact_overlay_ui.py: Tk oculto, Host falso, show substituído.
    Um Tk por classe (criar/destruir o interpretador é o custo fixo); CompactCards novo por teste,
    e o tearDown destrói todas as janelas filhas do teste para nada vazar para o seguinte."""

    @classmethod
    def setUpClass(cls):
        cls.root = shared_root(cls)

    def setUp(self):
        self.app = CompactCards(self.root, Host())
        self.app.icons = False  # sem ícones reais: não lê o pacote de retratos
        self.shown = {}

        def show(window, x, y, width, height, interactive=False):
            self.shown[str(window)] = (width, height)
            window.geometry(f'{width}x{height}')
        self.app.show = show

    def tearDown(self):
        clear_root(self.root)
        self.app = None

    def frame(self, cards, order=(0, 1, 2), owned=(), group=None):
        """Um quadro da oferta: prepare com as três cartas e desenho na ordem pedida.
        Posição com valor 'hidden' fica oculta (None em prepare)."""
        self.shown = {}
        self.app.prepare([None if c == 'hidden' else c for c in cards])
        for slot in order:
            if cards[slot] == 'hidden':
                self.app.hide_slot(slot)
            else:
                self.app.render_slot(slot, f'Carta sintética {slot}', cards[slot], None, owned, group)
        self.root.update_idletasks()

    def header(self, slot):
        return self.app.headers[slot][0]

    def strip(self, slot):
        return self.app.combos[slot][0]

    def strip_height(self, slot):
        return self.shown.get(str(self.strip(slot)), (None, None))[1]


# --- 1. Tema --------------------------------------------------------------------------------

class ThemeContrastPairs(unittest.TestCase):
    """Pedido item 1 (overlay) e spec do launcher: TEXT_PAIRS >= 4,5:1; BOUNDARY_PAIRS >= 3:1.
    Cópia única do contrato de tools/ui/theme.py (o launcher usa o mesmo tema)."""

    def test_every_text_pair_reaches_4_5(self):
        self.assertTrue(theme.TEXT_PAIRS)
        for fg, bg in theme.TEXT_PAIRS:
            with self.subTest(fg=fg, bg=bg):
                self.assertGreaterEqual(hex_wcag(fg, bg), 4.5)

    def test_every_boundary_pair_reaches_3(self):
        self.assertTrue(theme.BOUNDARY_PAIRS)
        for fg, bg in theme.BOUNDARY_PAIRS:
            with self.subTest(fg=fg, bg=bg):
                self.assertGreaterEqual(hex_wcag(fg, bg), 3)

    def test_info_chip_mark_and_overlay_edge_are_checked(self):
        # O dourado do maior score só aparece com marca; nenhum teste de janela o mede.
        background, foreground = theme.PILL['info']
        self.assertIn((foreground, background), theme.TEXT_PAIRS)
        self.assertIn((theme.MARK_FG, theme.MARK_BG), theme.TEXT_PAIRS)
        self.assertIn((theme.OVERLAY_EDGE, theme.BG), theme.BOUNDARY_PAIRS)


class OverlayUsesThemeTokens(OverlayCase):
    """Pedido item 1, conferido nas janelas reais do overlay depois de desenhar todos os painéis."""

    def render_everything(self):
        groups = synthetic_groups({'AP': {'delta': .118, 'win_rate': .55, 'sample_count': 4000}})
        cards = [synthetic_card(observed=[synthetic_pair(['Escolhida'], [])], groups=groups,
                                linked=[synthetic_linked(3075), synthetic_linked(6665)]),
                 synthetic_card(available=3, observed=[synthetic_pair(['Escolhida'], ['Falta'])], groups=groups),
                 synthetic_card(editorial=[synthetic_note('Synthetic editorial note.', ['Outra'])], groups=groups)]
        self.frame(cards, owned=[3075], group='AP')
        self.app.render_groups(True, groups['options'], 'AP', 'items', 0, 0)
        self.app.toggle()
        self.app.render_controls(True, None, 0, 0, 180)
        self.app.toggle_notes()
        self.app.render_controls(True, None, 0, 0, 180)
        self.root.update_idletasks()

    def windows(self):
        return [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]

    def test_every_overlay_window_uses_alpha_0_92(self):
        self.render_everything()
        self.assertTrue(self.windows())
        for window in self.windows():
            with self.subTest(window=str(window)):
                self.assertAlmostEqual(float(window.attributes('-alpha')), .92, places=2)

    def test_no_overlay_font_below_9_points(self):
        self.render_everything()
        for window in self.windows():
            for widget in walk(window, only_visible=False):
                fonts = []
                try:
                    fonts.append(widget.cget('font'))
                except tk.TclError:
                    pass
                if isinstance(widget, tk.Text):
                    for tag in widget.tag_names():
                        font = widget.tag_cget(tag, 'font')
                        if font:
                            fonts.append(font)
                for font in fonts:
                    size = int(self.root.tk.call('font', 'actual', font, '-size'))
                    with self.subTest(widget=str(widget), font=font):
                        # Tamanho negativo seria em pixels; o overlay declara pontos.
                        self.assertGreater(size, 0)
                        self.assertGreaterEqual(size, 9)

    def test_visible_text_keeps_4_5_contrast(self):
        self.render_everything()
        for window in self.windows():
            for widget in walk(window):
                if isinstance(widget, (tk.Label, tk.Button)) and widget.cget('text').strip():
                    with self.subTest(text=widget.cget('text')[:40]):
                        self.assertGreaterEqual(wcag(self.root, widget.cget('fg'), widget.cget('bg')), 4.5)

    def test_header_tier_letters_use_the_shared_tier_color(self):
        card = synthetic_card(tiers={'AK': 'S+', 'BL': 'A', 'OP': 'C', 'AM': 'D'})
        self.frame([card, 'hidden', 'hidden'])
        letters = {w.cget('text'): w.cget('fg') for w in walk(self.header(0)) if isinstance(w, tk.Label)}
        for tier in ('S+', 'A', 'C', 'D'):
            with self.subTest(tier=tier):
                self.assertEqual(letters[tier].lower(), theme.tier_color(tier).lower())

    def test_comparison_tier_cells_use_the_shared_tier_color(self):
        cards = [synthetic_card(tiers={'AK': 'S', 'BL': 'B', 'OP': 'A', 'AM': 'C'}) for _ in range(3)]
        self.frame(cards)
        self.app.toggle()
        self.app.render_controls(True, None, 0, 0, 180)
        self.root.update_idletasks()
        cells = [w for w in walk(self.app.details) if isinstance(w, tk.Label) and w.cget('text') in ('S', 'B')]
        self.assertTrue(cells)
        for cell in cells:
            self.assertEqual(cell.cget('fg').lower(), theme.tier_color(cell.cget('text')).lower())


# --- 2. Cabeçalho da carta ------------------------------------------------------------------

class HeaderScoreIsWholeNumberRoundedHalfUp(unittest.TestCase):
    """Pedido item 2 / keitinha-score.md: inteiro no cabeçalho, ,5 arredonda para cima;
    o decimal continua em Comparar fontes. Regra na função pura; a janela está em HeaderOnScreen."""

    def score_label(self, value):
        return header_score_text(synthetic_card(score=value))

    def test_half_rounds_up(self):
        self.assertEqual(self.score_label(85.5), '86')   # 85,5 -> 86
        self.assertEqual(self.score_label(84.5), '85')   # 84,5 -> 85 (não "par mais próximo")
        self.assertEqual(self.score_label(0.5), '1')

    def test_below_half_rounds_down(self):
        self.assertEqual(self.score_label(84.49), '84')
        self.assertEqual(self.score_label(81.3402), '81')

    def test_bounds(self):
        self.assertEqual(self.score_label(100), '100')
        self.assertEqual(self.score_label(0), '0')       # zero observado continua zero

    def test_comparison_keeps_one_decimal_and_coverage(self):
        # Comparar fontes: "<score com uma casa> · N/3 fontes" (modelo 1.1.0, três entradas).
        card = synthetic_card(score=85.5, available=2)
        self.assertEqual(score_text(card), '85,5')
        self.assertEqual(score_text(card, coverage=True), '85,5 · 2/3 fontes')
        self.assertEqual(comparison_rows([card])[0][1][0], '85,5 · 2/3 fontes')
        for available, expected in ((1, '81,3 · 1/3 fontes'), (2, '81,3 · 2/3 fontes'), (3, '81,3 · 3/3 fontes')):
            with self.subTest(available=available):
                card = synthetic_card(score=81.3, available=available)
                self.assertEqual(score_text(card, coverage=True), expected)
                self.assertEqual(comparison_rows([card])[0][1][0], expected)


class HeaderScoreCaption(unittest.TestCase):
    """Decisão do usuário (12/2026, substitui "Keitinha · 3/4"): com a carta pronta, o rótulo
    sob o score é sempre "Keitinha"; a cobertura (x/3 no modelo 1.1.0) nunca aparece no cabeçalho
    e fica só em Comparar fontes, como "· x/3 fontes" ao lado do score com uma casa (ver
    HeaderScoreIsWholeNumberRoundedHalfUp.test_comparison_keeps_one_decimal_and_coverage)."""

    def test_ready_card_caption_is_only_the_name_whatever_the_coverage(self):
        for available in (3, 2, 1):
            with self.subTest(available=available):
                self.assertEqual(score_caption(synthetic_card(available=available)), 'Keitinha')


def coverage_in_text(text):
    """True se o texto mostra uma cobertura "x/y" (com ou sem "fontes"). O pick "#26/215" é a
    posição de popularidade, não cobertura, e é removido antes da busca."""
    rest = re.sub(r'#\d+/\d+', '', text)
    return bool(re.search(r'\d+\s*/\s*\d+', rest)) or 'fontes' in rest.lower()


class CoverageDetectorIsNotVacuous(unittest.TestCase):
    """Garante que o detector usado nas checagens do cabeçalho pega a cobertura em qualquer forma."""

    def test_detects_coverage_and_ignores_pick(self):
        for text in ('81,3 · 3/3 fontes', 'Keitinha · 2/3', '1 / 3', '4/4 fontes', '3 fontes'):
            with self.subTest(text=text):
                self.assertTrue(coverage_in_text(text))
        for text in ('Pick #26/215', 'Keitinha', '86', 'AP ▲11,8'):
            with self.subTest(text=text):
                self.assertFalse(coverage_in_text(text))


class HeaderTextsCarryNoCoverage(unittest.TestCase):
    """keitinha-score.md §Runtime: score no cabeçalho "sem a cobertura"; regra nas funções puras."""

    def test_header_score_and_caption_without_coverage(self):
        for available in (1, 2, 3):
            card = synthetic_card(score=81.3, available=available)
            for text in (header_score_text(card), score_caption(card), pick_text(card)):
                with self.subTest(available=available, text=text):
                    self.assertFalse(coverage_in_text(text))


class HeaderScoreCaptionOnScreen(OverlayCase):
    """Mesma decisão, conferida em todos os textos visíveis do cabeçalho real."""

    def test_no_coverage_in_any_header_text(self):
        # Carta pronta com 1, 2 e 3 fontes e score indefinido (0 fontes): nenhuma cobertura
        # "x/y" nem "fontes" no cabeçalho, qualquer que seja o total de fontes do modelo.
        cards = [synthetic_card(available=1), synthetic_card(available=2), synthetic_card(available=3),
                 synthetic_card(score=None, tiers={}, rank=None)]
        for card in cards:
            self.frame([card, 'hidden', 'hidden'])
            for text in visible_texts(self.header(0)):
                with self.subTest(available=card['keitinha_score']['available_sources'], text=text):
                    self.assertFalse(coverage_in_text(text), text)


class UndefinedScoreIsDashNotZero(unittest.TestCase):
    """Pedido item 2 / CLAUDE.md: indefinido fica indefinido; nunca vira zero nem veto."""

    def test_header_shows_dash_and_no_zero_anywhere(self):
        # Score indefinido, sem tier e sem pick: "—" no número; nenhum texto do cabeçalho vira 0.
        card = synthetic_card(score=None, tiers={}, rank=None)
        self.assertEqual(header_score_text(card), '—')
        texts = [header_score_text(card), score_caption(card), pick_text(card), *header_tiers(card),
                 group_indicator(card, 'AP')[0] or '']
        for text in texts:
            with self.subTest(text=text):
                self.assertIsNone(re.search(r'(^|\D)0(\D|$)', text))

    def test_comparison_shows_dash(self):
        # Carta presente com score indefinido (partição diferente de carta ausente, que é
        # ComparisonFormatting.test_missing_values_are_dash).
        self.assertEqual(comparison_rows([synthetic_card(score=None)])[0][1], ['—'])


class FourOriginalTiersAlwaysVisible(unittest.TestCase):
    """Pedido item 2: AK, BL, OP, AM (nessa ordem) sempre com sigla; sem valor -> "—";
    nenhum tier agregado. Siglas e ordem na tela: HeaderOnScreen."""

    def test_letters_follow_sources_in_order(self):
        # Ordem AK, BL, OP, AM; OP sem tier -> "—".
        card = synthetic_card(tiers={'AK': 'A', 'BL': 'S', 'OP': None, 'AM': 'B'})
        self.assertEqual(list(header_tiers(card)), ['A', 'S', '—', 'B'])

    def test_no_tier_at_all_shows_dash_for_each_source(self):
        self.assertEqual(list(header_tiers(synthetic_card(tiers={}))), ['—']*4)

    def test_no_aggregated_tier(self):
        # Exatamente um tier por fonte; nenhum quinto valor agregado.
        card = synthetic_card(tiers={'AK': 'A', 'BL': 'S', 'OP': 'B', 'AM': 'C'})
        self.assertEqual(list(header_tiers(card)), ['A', 'S', 'B', 'C'])


class HeaderPickText(unittest.TestCase):
    """Pedido item 2: "Pick #<posição>/<total publicado>"; sem dado "Pick —"."""

    def test_pick_with_rank(self):
        self.assertEqual(pick_text(synthetic_card(rank=(26, 215))), 'Pick #26/215')

    def test_pick_without_rank(self):
        self.assertEqual(pick_text(synthetic_card(rank=None)), 'Pick —')


class BuildIndicator(unittest.TestCase):
    """Pedido item 2: "AP ▲11,8" positivo, "AP ▼12,3" negativo, "AP 0,0", "AP —"; sem "pp".
    Regra em group_indicator(card, group) -> (texto, cor); a janela está em HeaderOnScreen."""

    def indicator(self, effects, group='AP'):
        text, color = group_indicator(synthetic_card(groups=synthetic_groups(effects)), group)
        return text or '', str(color).lower()

    def test_positive(self):
        # delta 0,118 -> 11,8 pontos
        self.assertEqual(self.indicator({'AP': {'delta': .118}}), ('AP ▲11,8', theme.POSITIVE.lower()))

    def test_negative(self):
        # delta −0,1234 -> 12,3 pontos
        self.assertEqual(self.indicator({'AP': {'delta': -.1234}}), ('AP ▼12,3', theme.NEGATIVE.lower()))

    def test_zero(self):
        self.assertEqual(self.indicator({'AP': {'delta': 0.0}})[0], 'AP 0,0')

    def test_arrow_follows_displayed_value(self):
        # ±0,0004 -> ±0,04 ponto, exibido 0,0: sem seta
        self.assertEqual(self.indicator({'AP': {'delta': .0004}})[0], 'AP 0,0')
        self.assertEqual(self.indicator({'AP': {'delta': -.0004}})[0], 'AP 0,0')

    def test_rounds_to_one_decimal(self):
        # 0,0996 -> 9,96 -> 10,0
        self.assertEqual(self.indicator({'AP': {'delta': .0996}})[0], 'AP ▲10,0')

    def test_without_sample(self):
        self.assertEqual(self.indicator({'AD': {'delta': .05}})[0], 'AP —')

    def test_without_active_build_no_indicator(self):
        text, _ = self.indicator({'AP': {'delta': .118}}, group=None)
        self.assertEqual(text, '')


class HeaderOnScreen(OverlayCase):
    """Integração do pedido item 2: o cabeçalho real mostra o que as regras puras acima definem
    (score inteiro, rótulo, siglas na ordem, letras por fonte, pick, indicador de build)."""

    def test_header_widgets_show_the_header_rules(self):
        groups = synthetic_groups({'AP': {'delta': .118}})
        ready = synthetic_card(score=85.5, available=2, tiers={'AK': 'A', 'BL': 'S', 'OP': None, 'AM': 'B'},
                               rank=(26, 215), groups=groups)
        undefined = synthetic_card(score=None, tiers={}, rank=None)
        self.frame([ready, undefined, 'hidden'], group='AP')
        widgets, texts = self.app.headers[0][1], visible_texts(self.header(0))
        self.assertEqual(widgets['score'].cget('text'), '86')              # 85,5 -> 86
        self.assertEqual(widgets['caption'].cget('text'), 'Keitinha')      # "2/3 fontes" fica fora
        self.assertEqual([w.cget('text') for w in widgets['letters']], ['A', 'S', '—', 'B'])
        positions = [texts.index(s) for s in ('AK', 'BL', 'OP', 'AM')]
        self.assertEqual(positions, sorted(positions))
        tier_like = [t for t in texts if re.fullmatch(r'[SABCD][+\-]?', t)]
        self.assertEqual(sorted(tier_like), ['A', 'B', 'S'])               # nenhum tier agregado
        self.assertIn('Pick #26/215', texts)
        self.assertEqual((widgets['group'].cget('text'), widgets['group'].cget('fg').lower()),
                         ('AP ▲11,8', theme.POSITIVE.lower()))               # 0,118 -> 11,8
        self.assertFalse(any(coverage_in_text(t) for t in texts))
        # Posição 1: indefinido -> "—", siglas presentes, "Pick —", nenhum 0 inventado.
        widgets, texts = self.app.headers[1][1], visible_texts(self.header(1))
        self.assertEqual(widgets['score'].cget('text'), '—')
        self.assertEqual([w.cget('text') for w in widgets['letters']], ['—']*4)
        for sigla in ('AK', 'BL', 'OP', 'AM'):
            self.assertIn(sigla, texts)
        self.assertIn('Pick —', texts)
        for text in texts:
            self.assertIsNone(re.search(r'(^|\D)0(\D|$)', text), text)

    def test_without_active_build_no_arrow_on_screen(self):
        self.frame([synthetic_card(groups=synthetic_groups({'AP': {'delta': .118}})), 'hidden', 'hidden'])
        self.assertEqual(self.app.headers[0][1]['group'].cget('text'), '')
        self.assertFalse(any('▲' in t or '▼' in t for t in visible_texts(self.header(0))))


class HeaderStates(OverlayCase):
    """Pedido item 2: lendo (None), erro só desta carta, falha da base local."""

    def test_loading_shows_dots_and_reading_message(self):
        self.frame([None, 'hidden', 'hidden'])
        widgets = self.app.headers[0][1]
        self.assertRegex(widgets['score'].cget('text'), r'^·+$')
        for letter in widgets['letters']:
            self.assertRegex(letter.cget('text'), r'^·+$')
        self.assertIn('lendo a carta', visible_texts(self.header(0)))

    def test_card_error_shows_dash_and_message(self):
        self.frame([{'error': 'synthetic', 'card_id': 1234}, 'hidden', 'hidden'])
        self.assertEqual(self.app.headers[0][1]['score'].cget('text'), '—')
        self.assertIn('carta sem leitura', visible_texts(self.header(0)))

    def test_base_failure_points_to_launcher_and_hides_tiers_and_pick(self):
        self.frame([{'error': 'synthetic'}, 'hidden', 'hidden'])
        self.assertEqual(self.app.headers[0][1]['score'].cget('text'), '!')
        texts = visible_texts(self.header(0))
        self.assertTrue(any('launcher' in t and 'Atualizações' in t for t in texts), texts)
        for sigla in ('AK', 'BL', 'OP', 'AM'):
            self.assertNotIn(sigla, texts)
        self.assertFalse(any(t.startswith('Pick') for t in texts))

    def test_states_are_distinct(self):
        renders = []
        for card in (None, {'error': 'x', 'card_id': 1}, {'error': 'x'}):
            self.frame([card, 'hidden', 'hidden'])
            renders.append(tuple(visible_texts(self.header(0))))
        self.assertEqual(len(set(renders)), 3)

    def test_state_change_back_to_ready_restores_tiers(self):
        self.frame([{'error': 'x'}, 'hidden', 'hidden'])
        self.frame([synthetic_card(), 'hidden', 'hidden'])
        texts = visible_texts(self.header(0))
        for sigla in ('AK', 'BL', 'OP', 'AM'):
            self.assertIn(sigla, texts)
        self.assertIn('Pick #26/215', texts)


class HeaderFitsWindow(OverlayCase):
    """Pedido item 2: janela 310×78; o quadro interno (borda de 1 px) dispõe de 308×76."""

    def assert_fits(self, card, group=None):
        self.frame([card, 'hidden', 'hidden'], group=group)
        frame = self.header(0).winfo_children()[0]
        self.assertLessEqual(frame.winfo_reqwidth(), 308)
        self.assertLessEqual(frame.winfo_reqheight(), 76)

    def test_widest_ready_content_fits(self):
        groups = synthetic_groups({'Tanque': {'delta': -.1234}}, options=(('Tanque', .5), ('AP', .5)))
        card = synthetic_card(score=100, available=3, tiers={'AK': 'S+', 'BL': 'S+', 'OP': 'S+', 'AM': 'S+'},
                              rank=(215, 215), groups=groups)
        self.assert_fits(card, group='Tanque')

    def test_base_failure_message_fits(self):
        self.assert_fits({'error': 'synthetic'})

    def test_loading_fits(self):
        self.assert_fits(None)


class HighestScoreSlotRule(unittest.TestCase):
    """Decisão do usuário (12/2026, substitui "nenhuma carta é marcada"): highest_score_slot(values)
    marca a posição do único maior score EXIBIDO (inteiro, meio para cima); empate no maior,
    menos de dois scores definidos -> None; indefinido nunca é marcado nem vale zero."""

    def mark(self, values):
        from tools.recommendation.keitinha_score import highest_score_slot
        return highest_score_slot(values)

    def test_single_highest(self):
        self.assertEqual(self.mark([70, 80.2, 60]), 1)
        self.assertEqual(self.mark([90, 50, 50]), 0)      # empate só abaixo do maior não importa

    def test_tie_on_top_marks_nothing(self):
        self.assertIsNone(self.mark([90, 90, 50]))

    def test_compares_displayed_whole_numbers(self):
        # 85,5 -> 86 e 85,6 -> 86: empate exibido
        self.assertIsNone(self.mark([85.5, 85.6, 10]))
        # 85,4 -> 85 e 85,5 -> 86: o segundo é o maior exibido
        self.assertEqual(self.mark([85.4, 85.5, 10]), 1)
        # 84,5 -> 85 e 84,4 -> 84
        self.assertEqual(self.mark([84.5, 84.4]), 0)

    def test_fewer_than_two_defined(self):
        self.assertIsNone(self.mark([80, None, None]))
        self.assertIsNone(self.mark([None, None, None]))
        self.assertIsNone(self.mark([]))
        self.assertIsNone(self.mark([80]))

    def test_undefined_is_not_zero(self):
        # Se indefinido valesse 0, [0, None] seria empate e [3, None] marcaria 0.
        self.assertIsNone(self.mark([3, None, None]))
        self.assertEqual(self.mark([None, 0, 3]), 2)
        self.assertEqual(self.mark([None, 5, 3]), 1)

    def test_observed_zero_still_counts(self):
        # 0 é score definido: [0, 0,4] -> 0 e 0 exibidos, empate
        self.assertIsNone(self.mark([0, 0.4, None]))
        self.assertEqual(self.mark([0, 1, None]), 1)

    def test_mark_follows_permutation(self):
        values = [61, 88, 74]
        for order in ((0, 1, 2), (2, 0, 1), (1, 2, 0)):
            permuted = [values[i] for i in order]
            self.assertEqual(self.mark(permuted), order.index(1))


class HighestScoreHighlight(OverlayCase):
    """Decisão do usuário: o número do score da carta com maior Keitinha Score recebe
    fundo theme.MARK_BG e texto theme.MARK_FG; a marca é calculada em prepare() por quadro.
    A regra (empate, menos de dois definidos, indefinido ≠ 0, zero observado, permutação) está em
    HighestScoreSlotRule; aqui só o estado de tela e o mapeamento dos estados da carta."""

    def marked(self):
        result = []
        for slot in range(3):
            label = self.app.headers[slot][1]['score']
            gold = (label.cget('bg').lower(), label.cget('fg').lower()) == \
                (theme.MARK_BG.lower(), theme.MARK_FG.lower())
            result.append(gold)
        return [slot for slot, gold in enumerate(result) if gold]

    def scores(self, *values):
        return [v if v in ('hidden', None) else synthetic_card(score=v) for v in values]

    def test_highest_card_is_gold_and_others_plain(self):
        self.frame(self.scores(50, 90, 70))
        self.assertEqual(self.marked(), [1])
        for slot in (0, 2):
            self.assertEqual(self.app.headers[slot][1]['score'].cget('bg').lower(), theme.BG.lower())

    def test_mark_does_not_depend_on_draw_order(self):
        self.frame(self.scores(50, 70, 90), order=(0, 1, 2))
        forward = self.marked()
        self.frame(self.scores(50, 70, 90), order=(2, 1, 0))
        self.assertEqual(self.marked(), forward)
        self.assertEqual(forward, [2])

    def test_previous_frame_mark_does_not_leak(self):
        # Regressão: quadro anterior marcava a posição 2; no seguinte o maior é a 0,
        # desenhada antes da 2. Só a 0 pode ficar dourada.
        self.frame(self.scores(50, 70, 90))
        self.frame(self.scores(95, 70, 90))
        self.assertEqual(self.marked(), [0])

    def test_mark_follows_reroll(self):
        self.frame(self.scores(50, 90, 70))
        self.frame(self.scores(50, 60, 70))           # reroll da posição 1
        self.assertEqual(self.marked(), [2])

    def test_hidden_slot_does_not_count(self):
        self.frame(self.scores(80, 60, 'hidden'))
        self.assertEqual(self.marked(), [0])
        self.frame(self.scores(80, 'hidden', 'hidden'))
        self.assertEqual(self.marked(), [])

    def test_undefined_loading_and_error_cards_do_not_compete(self):
        # Estados da carta -> valor da regra: indefinido, lendo e erro não contam como score.
        self.frame(self.scores(80, 60, 70))
        self.frame([synthetic_card(score=80), synthetic_card(score=None), None])  # sobra 1 definido
        self.assertEqual(self.marked(), [])
        self.frame([{'error': 'x'}, {'error': 'x', 'card_id': 1}, synthetic_card(score=30)])
        self.assertEqual(self.marked(), [])

    def test_only_the_score_number_changes(self):
        # O destaque fica no número; o resto do cabeçalho não ganha outro estilo.
        def style(slot):
            items = []
            score = self.app.headers[slot][1]['score']
            for widget in walk(self.header(slot)):
                if widget is score:
                    continue
                entry = [widget.winfo_class()]
                for option in ('font', 'fg', 'bg', 'relief', 'highlightthickness', 'highlightbackground'):
                    try:
                        entry.append(str(widget.cget(option)))
                    except tk.TclError:
                        pass
                items.append(tuple(entry))
            return items
        self.frame(self.scores(50, 90, 70))
        self.assertEqual(style(0), style(1))
        self.assertEqual(style(1), style(2))

    def test_marked_header_still_fits(self):
        self.frame(self.scores(100, 10, 'hidden'))
        frame = self.header(0).winfo_children()[0]
        self.assertLessEqual(frame.winfo_reqwidth(), 308)


# --- 3. Faixa de combo ----------------------------------------------------------------------

class ComboSummaryContract(unittest.TestCase):
    """Pedido item 3: combo_summary -> (chip, texto, tom)."""

    def test_complete_pair_aramkit(self):
        card = synthetic_card(observed=[synthetic_pair(['Escolhida'], [])])
        chip, text, tone = combo_summary(card)
        self.assertEqual(chip, 'par AK')
        self.assertTrue(text.startswith('Completo com '))
        self.assertIn('Escolhida', text)
        self.assertEqual(tone, 'ok')

    def test_complete_trio_aramgg(self):
        card = synthetic_card(observed=[synthetic_pair(['Um', 'Dois'], [], source='aramgg', kind='observed_trio')])
        chip, text, tone = combo_summary(card)
        self.assertEqual(chip, 'trio GG')
        self.assertTrue(text.startswith('Completo com '))
        self.assertEqual(tone, 'ok')

    def test_incomplete_says_what_is_missing_without_wr(self):
        card = synthetic_card(observed=[synthetic_pair(['Escolhida'], ['Faltante'], win_rate=.71)])
        chip, text, tone = combo_summary(card)
        self.assertEqual(chip, 'par AK')
        self.assertTrue(text.startswith('Falta '))
        self.assertIn('Faltante', text)
        self.assertEqual(tone, 'warn')
        self.assertNotIn('WR', chip+text)
        self.assertNotIn('71', chip+text)
        self.assertNotIn('%', chip+text)

    def test_editorial_note_keeps_source_text(self):
        card = synthetic_card(editorial=[synthetic_note('Synthetic literal note from the source.')])
        self.assertEqual(combo_summary(card), ('nota AM', 'Synthetic literal note from the source.', 'info'))

    def test_editorial_other_names_are_not_requirements(self):
        card = synthetic_card(editorial=[synthetic_note('Synthetic note.', others=['Alfa', 'Beta'])])
        chip, text, tone = combo_summary(card)
        self.assertEqual((chip, tone), ('nota AM', 'info'))
        self.assertTrue(text == 'Synthetic note.' or text.startswith('Outras citadas: '), text)
        self.assertNotIn('Falta', text)
        if text.startswith('Outras citadas: '):
            self.assertIn('Alfa', text)
            self.assertIn('Beta', text)

    def test_no_data_is_none(self):
        self.assertIsNone(combo_summary(synthetic_card()))
        self.assertIsNone(combo_summary(None))
        self.assertIsNone(combo_summary({'error': 'synthetic'}))
        self.assertIsNone(combo_summary({'error': 'synthetic', 'card_id': 1}))


class ComboStripHeights(OverlayCase):
    """Pedido item 3: três faixas da mesma oferta com a mesma altura (36 só linha, 76 com itens)."""

    def test_line_only_offer_uses_36_for_all_three(self):
        self.frame([synthetic_card(observed=[synthetic_pair(['E'], ['F'])]), synthetic_card(), synthetic_card()])
        self.assertEqual([self.strip_height(s) for s in range(3)], [36, 36, 36])

    def test_any_linked_item_makes_all_three_76(self):
        self.frame([synthetic_card(observed=[synthetic_pair(['E'], ['F'])]), synthetic_card(),
                    synthetic_card(linked=[synthetic_linked(3075)])])
        self.assertEqual([self.strip_height(s) for s in range(3)], [76, 76, 76])

    def test_card_without_data_shows_an_empty_strip(self):
        self.frame([synthetic_card(observed=[synthetic_pair(['E'], ['F'])]), synthetic_card(), synthetic_card()])
        self.assertIsNotNone(self.strip_height(1))
        self.assertEqual(visible_texts(self.strip(1)), [])

    def test_no_content_anywhere_hides_all_strips(self):
        self.frame([synthetic_card(), synthetic_card(), synthetic_card()])
        self.assertEqual([self.strip_height(s) for s in range(3)], [None]*3)

    def test_height_does_not_depend_on_draw_order(self):
        cards = [synthetic_card(), synthetic_card(), synthetic_card(linked=[synthetic_linked(3075)])]
        self.frame(cards, order=(0, 1, 2))
        forward = [self.strip_height(s) for s in range(3)]
        self.app = None
        self.tearDown()
        self.setUp()
        self.frame(cards, order=(2, 1, 0))
        self.assertEqual([self.strip_height(s) for s in range(3)], forward)
        self.assertEqual(forward, [76, 76, 76])

    def test_previous_frame_does_not_leak_into_next(self):
        # Regressão: o 1º quadro tinha itens só na posição 2; no seguinte ninguém tem itens
        # e só a posição 0 tem combo. Desenhando 0 antes de 2, todas devem ser 36.
        self.frame([synthetic_card(), synthetic_card(), synthetic_card(linked=[synthetic_linked(3075)])])
        self.frame([synthetic_card(observed=[synthetic_pair(['E'], ['F'])]), synthetic_card(), synthetic_card()])
        self.assertEqual([self.strip_height(s) for s in range(3)], [36, 36, 36])

    def test_content_only_in_last_slot_shows_first_slot_strip(self):
        # Desenho na ordem 0,1,2: a posição 0 precisa saber, antes, que a 2 tem conteúdo.
        self.frame([synthetic_card(), synthetic_card(), synthetic_card()])
        self.frame([synthetic_card(), synthetic_card(), synthetic_card(observed=[synthetic_pair(['E'], ['F'])])])
        self.assertEqual([self.strip_height(s) for s in range(3)], [36, 36, 36])

    def test_hidden_slot_does_not_count(self):
        self.frame([synthetic_card(), synthetic_card(), 'hidden'])
        self.assertEqual([self.strip_height(s) for s in range(3)], [None]*3)


class ComboStripSingleLine(OverlayCase):
    """Pedido item 3: uma linha; texto longo cabe na janela de 310."""

    def test_long_text_stays_on_one_line_and_fits(self):
        names = ['Uma carta sintética com nome bem comprido número %d' % i for i in range(4)]
        self.frame([synthetic_card(observed=[synthetic_pair(['E'], names)]), 'hidden', 'hidden'])
        texts = visible_texts(self.strip(0))
        self.assertTrue(texts)
        for text in texts:
            self.assertNotIn('\n', text)
        frame = self.strip(0).winfo_children()[0]
        self.assertLessEqual(frame.winfo_reqwidth(), 308)
        self.assertLessEqual(frame.winfo_reqheight(), 34)


class ComboStripHiddenWhilePanelsOpen(OverlayCase):
    """Pedido item 3 / debug-overlay.md: faixas ocultas com Fontes ou Notas abertos."""

    def offer(self):
        return [synthetic_card(observed=[synthetic_pair(['E'], ['F'])]) for _ in range(3)]

    def test_hidden_while_sources_open(self):
        self.app.toggle()
        self.frame(self.offer())
        self.assertEqual([self.strip_height(s) for s in range(3)], [None]*3)

    def test_hidden_while_notes_open(self):
        self.app.toggle_notes()
        self.frame(self.offer())
        self.assertEqual([self.strip_height(s) for s in range(3)], [None]*3)

    def test_back_after_closing(self):
        self.app.toggle()
        self.frame(self.offer())
        self.app.toggle()
        self.frame(self.offer())
        self.assertEqual([self.strip_height(s) for s in range(3)], [36, 36, 36])


class LinkedItems(OverlayCase):
    """Pedido item 3: até 3 itens; comprado tem "✓ " antes do uso e contorno (não só cor)."""

    def test_at_most_three(self):
        card = synthetic_card(linked=[synthetic_linked(3000+i) for i in range(5)])
        self.assertEqual(len(linked_item_cells(card)), 3)
        self.frame([card, 'hidden', 'hidden'])
        shares = [t for t in visible_texts(self.strip(0)) if t.endswith('%') and not t.startswith('WR')]
        self.assertEqual(len(shares), 3)

    def test_owned_item_has_check_and_outline(self):
        card = synthetic_card(linked=[synthetic_linked(3075), synthetic_linked(6665)])
        self.frame([card, 'hidden', 'hidden'], owned=[6665])
        cells = self.app.combos[0][1]['cells']
        self.assertFalse(cells[0]['share'].cget('text').startswith('✓'))
        self.assertTrue(cells[1]['share'].cget('text').startswith('✓ '))
        self.assertEqual(cells[1]['icon'].cget('highlightbackground').lower(), theme.POSITIVE.lower())
        self.assertGreaterEqual(int(cells[1]['icon'].cget('highlightthickness')), 1)
        self.assertNotEqual(cells[0]['icon'].cget('highlightbackground').lower(), theme.POSITIVE.lower())

    def test_strip_with_items_fits_76(self):
        card = synthetic_card(observed=[synthetic_pair(['E'], ['F'])],
                              linked=[synthetic_linked(3000+i) for i in range(3)])
        self.frame([card, 'hidden', 'hidden'], owned=[3000, 3001, 3002])
        frame = self.strip(0).winfo_children()[0]
        self.assertLessEqual(frame.winfo_reqwidth(), 308)
        self.assertLessEqual(frame.winfo_reqheight(), 74)


# --- 4. Comparar fontes ---------------------------------------------------------------------

class ComparisonRowKeys(unittest.TestCase):
    """Pedido item 4: 10 linhas, 5 grupos, chaves únicas "Grupo · Fonte"."""

    def setUp(self):
        self.rows = comparison_rows([synthetic_card(), None, synthetic_card(score=None)])
        self.keys = [key for key, _ in self.rows]

    def test_keys_follow_the_spec_layout(self):
        # O pedido fixa grupos e ordem, o formato "Grupo · Fonte" e três chaves literais; os
        # rótulos das demais fontes (Score, AM, 2ª Vitória, 2ª Popularidade, Conjunto) não
        # estão escritos na spec, então só o formato é conferido para elas.
        self.assertEqual(len(set(self.keys)), 10, self.keys)
        groups = [key.split(' · ', 1)[0] for key in self.keys]
        self.assertEqual(groups, ['Score']+['Tier']*4+['Vitória']*2+['Popularidade']*2+['Conjunto'])
        for key in ('Tier · ARAMKit', 'Vitória · ARAMKit', 'Popularidade · Pick OP.GG³'):
            self.assertIn(key, self.keys)
        for key in self.keys:
            group, _, source = key.partition(' · ')
            self.assertTrue(group and source, key)

    def test_one_value_per_card(self):
        for _, values in self.rows:
            self.assertEqual(len(values), 3)


class ComparisonFormatting(unittest.TestCase):
    """Pedido item 4: taxas com uma casa e vírgula; incompleto como "Incompleto"."""

    def row(self, rows, key):
        return dict(rows)[key]

    def test_rates_have_one_decimal_with_comma(self):
        # 0,5479 -> 54,8%; 0,1234 -> 12,3%; 0,5 -> 50,0%
        rows = comparison_rows([synthetic_card(kit_wr=.5479, kit_pick=.1234, gg_wr=.5)])
        self.assertEqual(self.row(rows, 'Vitória · ARAMKit'), ['54,8%'])
        self.assertEqual(self.row(rows, 'Popularidade · ARAMKit'), ['12,3%'])
        gg = [values for key, values in rows if key.startswith('Vitória · ') and key != 'Vitória · ARAMKit']
        self.assertEqual(gg, [['50,0%']])

    def test_no_two_decimal_rate_anywhere(self):
        rows = comparison_rows([synthetic_card(kit_wr=.54791, kit_pick=.12345, gg_wr=.50555,
                                               observed=[synthetic_pair(['E'], [], win_rate=.61234)])])
        for key, values in rows:
            for value in values:
                self.assertIsNone(re.search(r'\d,\d\d', value), (key, value))

    def test_incomplete_set_reads_incompleto(self):
        rows = comparison_rows([synthetic_card(observed=[synthetic_pair(['E'], ['F'])])])
        self.assertEqual(rows[-1][0].split(' · ')[0], 'Conjunto')
        self.assertEqual(rows[-1][1], ['Incompleto'])

    def test_missing_values_are_dash(self):
        rows = comparison_rows([None])
        for key, values in rows:
            self.assertEqual(values, ['—'], key)


class ComparisonBest(unittest.TestCase):
    """Pedido item 4: único melhor valor exibido entre >= 2 valores; empate -> None."""

    def best(self, cards, key):
        keys = [k for k, _ in comparison_rows(cards)]
        return comparison_best(cards)[keys.index(key)]

    def score_key(self, cards):
        return comparison_rows(cards)[0][0]

    def test_score_single_best(self):
        cards = [synthetic_card(score=s) for s in (70, 80.2, 60)]
        self.assertEqual(comparison_best(cards)[0], 1)

    def test_score_tie_on_displayed_value(self):
        # 85,54 e 85,46 aparecem ambos como 85,5 -> empate
        cards = [synthetic_card(score=85.54), synthetic_card(score=85.46), synthetic_card(score=10)]
        self.assertIsNone(comparison_best(cards)[0])

    def test_fewer_than_two_values(self):
        cards = [synthetic_card(score=80), synthetic_card(score=None), None]
        self.assertIsNone(comparison_best(cards)[0])

    def test_tier_uses_tier_points(self):
        cards = [synthetic_card(tiers={'AK': t}) for t in ('A', 'S+', 'S')]
        self.assertEqual(self.best(cards, 'Tier · ARAMKit'), 1)
        cards = [synthetic_card(tiers={'AK': t}) for t in ('A-', 'A', 'A+')]
        self.assertEqual(self.best(cards, 'Tier · ARAMKit'), 2)

    def test_tier_tie(self):
        cards = [synthetic_card(tiers={'BL': t}) for t in ('S', 'S', 'A')]
        self.assertIsNone(self.best(cards, 'Tier · Blitz'))

    def test_unknown_tier_does_not_count(self):
        # "Z" e "?" não são tiers; sobra um só valor válido -> None
        cards = [synthetic_card(tiers={'OP': t}) for t in ('Z', 'A', '?')]
        self.assertIsNone(self.best(cards, 'Tier · OP.GG'))

    def test_unknown_tier_is_not_best_against_a_known_one(self):
        cards = [synthetic_card(tiers={'AK': t}) for t in ('Z', 'B', 'C')]
        self.assertEqual(self.best(cards, 'Tier · ARAMKit'), 1)

    def test_am_tier_never_has_best(self):
        cards = [synthetic_card(tiers={'AM': t}) for t in ('S', 'B', 'D')]
        keys = [k for k, _ in comparison_rows(cards)]
        am = next(k for k in keys if k.startswith('Tier · ') and k not in
                  ('Tier · ARAMKit', 'Tier · Blitz', 'Tier · OP.GG'))
        self.assertIsNone(comparison_best(cards)[keys.index(am)])

    def test_win_rate_single_best(self):
        # 55,2% > 54,8% > 40,0%
        cards = [synthetic_card(kit_wr=w) for w in (.548, .552, .40)]
        self.assertEqual(self.best(cards, 'Vitória · ARAMKit'), 1)

    def test_win_rate_tie_on_displayed_value(self):
        # 0,5501 e 0,5504 aparecem ambos como 55,0%
        cards = [synthetic_card(kit_wr=w) for w in (.5501, .5504, .40)]
        self.assertIsNone(self.best(cards, 'Vitória · ARAMKit'))

    def test_pick_lower_position_is_better(self):
        cards = [synthetic_card(rank=(30, 215)), synthetic_card(rank=(5, 215)), synthetic_card(rank=None)]
        self.assertEqual(self.best(cards, 'Popularidade · Pick OP.GG³'), 1)

    def test_pick_tie(self):
        cards = [synthetic_card(rank=(5, 215)), synthetic_card(rank=(5, 215)), synthetic_card(rank=(9, 215))]
        self.assertIsNone(self.best(cards, 'Popularidade · Pick OP.GG³'))

    def test_set_win_rate_never_has_best(self):
        cards = [synthetic_card(observed=[synthetic_pair(['E'], [], win_rate=w)]) for w in (.70, .50, .60)]
        self.assertIsNone(comparison_best(cards)[-1])

    def test_best_has_one_entry_per_row(self):
        cards = [synthetic_card() for _ in range(3)]
        self.assertEqual(len(comparison_best(cards)), 10)


class ComparisonTableFits(OverlayCase):
    """Pedido item 4: a tabela cabe em 1046×260 (quadro interno 1044×258)."""

    def test_table_fits_with_long_names_and_values(self):
        cards = [synthetic_card(score=100, available=3, tiers={'AK': 'S+', 'BL': 'S+', 'OP': 'S+', 'AM': 'S+'},
                                rank=(215, 215), kit_wr=.5555, kit_pick=.1234, gg_wr=.5,
                                observed=[synthetic_pair(['E'], ['F'])]) for _ in range(3)]
        self.app.prepare(cards)
        for slot in range(3):
            self.app.render_slot(slot, 'Uma carta sintética com um nome realmente comprido demais '+str(slot),
                                 cards[slot], None)
        self.app.toggle()
        self.app.render_controls(True, None, 0, 0, 180)
        self.root.update_idletasks()
        frame = self.app.details.winfo_children()[0]
        self.assertLessEqual(frame.winfo_reqwidth(), 1044)
        self.assertLessEqual(frame.winfo_reqheight(), 258)


# --- 5. Notas -------------------------------------------------------------------------------

def lines_of(sections):
    return [line for _, body in sections for line in body.split('\n')]


class NotesBuildTable(unittest.TestCase):
    """Pedido item 5: WR por build em tabela."""

    def setUp(self):
        card = synthetic_card(groups=synthetic_groups({'AP': {'win_rate': .55, 'sample_count': 4000, 'delta': .12}}))
        self.lines = lines_of(observation_sections(card))

    def test_header(self):
        self.assertIn('Build\tCom a carta\tBuild\tΔ\tPartidas', self.lines)

    def test_row_with_sample(self):
        # 55% com a carta, 43% na build, +12,0 pontos, 4.000 partidas
        self.assertIn('AP\t55,0%\t43,0%\t+12,0\t4.000', self.lines)

    def test_row_without_sample(self):
        self.assertIn('AD\tamostra abaixo de 1.000', self.lines)


class NotesItemTable(unittest.TestCase):
    """Pedido item 5: itens com a carta; nome numa linha, dados na seguinte."""

    def setUp(self):
        card = synthetic_card(linked=[synthetic_linked(3075, pick=.15, wr=.548, sample=3922, slot='3', delta=.01)])
        self.lines = lines_of(observation_sections(card, lambda ident: {3075: 'Item sintético'}.get(ident)))

    def test_header(self):
        self.assertIn('Slot\tUso\tWR\tΔ\tPartidas', self.lines)

    def test_name_then_data(self):
        row = self.lines.index('Item sintético')+1
        self.assertTrue(self.lines[row].startswith('3º item\t15,0%\t54,8%\t'), self.lines[row])
        self.assertTrue(self.lines[row].endswith('\t3.922'), self.lines[row])


class NotesEditorial(unittest.TestCase):
    """Pedido item 5: título "Nota editorial · ARAM Mayhem (EN)" e texto integral."""

    def test_title_and_full_text(self):
        text = 'Synthetic editorial text. '*80+'END OF NOTE'
        sections = observation_sections(synthetic_card(editorial=[synthetic_note(text, others=['Alfa'])]))
        notes = [body for heading, body in sections if heading == 'Nota editorial · ARAM Mayhem (EN)']
        self.assertEqual(len(notes), 1)
        self.assertIn(text, notes[0])
        self.assertIn('Alfa', notes[0])


class NotesGroupIncompleteSets(unittest.TestCase):
    """Pedido item 5: incompletos da mesma fonte, tamanho e escolhidas num título só."""

    def sections(self, observed):
        return observation_sections(synthetic_card(observed=observed))

    def test_each_missing_one_card(self):
        sections = self.sections([synthetic_pair(['Escolhida'], [n]) for n in ('A', 'B', 'C')])
        incomplete = [(h, b) for h, b in sections if 'incompletos' in h]
        self.assertEqual([h for h, _ in incomplete], ['Pares incompletos · ARAMKit'])
        self.assertIn('Falta uma de: A, B, C', incomplete[0][1].split('\n'))

    def test_single_missing_card(self):
        sections = self.sections([synthetic_pair(['Escolhida'], ['A'])])
        incomplete = [(h, b) for h, b in sections if 'incompletos' in h]
        self.assertEqual([h for h, _ in incomplete], ['Pares incompletos · ARAMKit'])
        self.assertIn('Falta: A', incomplete[0][1].split('\n'))

    def test_several_missing_one_line_per_set(self):
        trios = [synthetic_pair(['Escolhida'], m, source='aramgg', kind='observed_trio') for m in (('X', 'Y'), ('Z', 'W'))]
        sections = self.sections(trios)
        incomplete = [(h, b) for h, b in sections if 'incompletos' in h]
        self.assertEqual(len(incomplete), 1)
        lines = incomplete[0][1].split('\n')
        self.assertIn('Falta: X + Y', lines)
        self.assertIn('Falta: Z + W', lines)

    def test_different_chosen_cards_are_separate(self):
        sections = self.sections([synthetic_pair(['Escolhida 1'], ['A']), synthetic_pair(['Escolhida 2'], ['B'])])
        self.assertEqual(len([h for h, _ in sections if 'incompletos' in h]), 2)

    def test_different_sources_are_separate(self):
        sections = self.sections([synthetic_pair(['E'], ['A']), synthetic_pair(['E'], ['B'], source='aramgg')])
        self.assertEqual(len([h for h, _ in sections if 'incompletos' in h]), 2)

    def test_different_sizes_are_separate(self):
        sections = self.sections([synthetic_pair(['E'], ['A']), synthetic_pair(['E'], ['B', 'C'], kind='observed_trio')])
        self.assertEqual(len([h for h, _ in sections if 'incompletos' in h]), 2)

    def test_incomplete_never_shows_wr(self):
        sections = self.sections([synthetic_pair(['E'], [n], win_rate=.77) for n in ('A', 'B')])
        for heading, body in sections:
            if 'incompletos' in heading:
                self.assertNotIn('WR', body)
                self.assertNotIn('77', body)

    def test_complete_pair(self):
        sections = self.sections([synthetic_pair(['Escolhida'], [], win_rate=.612)])
        complete = [(h, b) for h, b in sections if h == 'Par completo · ARAMKit']
        self.assertEqual(len(complete), 1)
        self.assertIn('WR observado', complete[0][1])

    def test_no_name_disappears(self):
        observed = [synthetic_pair(['E1'], ['A']), synthetic_pair(['E1'], ['B']),
                    synthetic_pair(['E2'], ['C', 'D'], source='aramgg', kind='observed_trio'),
                    synthetic_pair(['E3'], [], win_rate=.6)]
        editorial = [synthetic_note('Nota sintética um.', others=['O1', 'O2'], members=['E1']),
                     synthetic_note('Nota sintética dois.')]
        everything = '\n'.join(h+'\n'+b for h, b in observation_sections(
            synthetic_card(observed=observed, editorial=editorial)))
        for name in ('E1', 'E2', 'E3', 'A', 'B', 'C', 'D', 'O1', 'O2', 'Nota sintética um.', 'Nota sintética dois.'):
            self.assertIn(name, everything)


class NotesScrollKeepsOtherColumns(OverlayCase):
    """Pedido item 5: texto longo rola sem perder as outras colunas."""

    def test_scroll_survives_update_of_another_column(self):
        # Fundido com o antigo test_compact_overlay_ui.test_full_observations_scroll_and_refresh_...:
        # trouxe a 2ª nota na mesma coluna, texto só leitura, coluna que perde as notas e a altura.
        long_text = 'Texto sintético longo. '*600+'FIM'
        cards = [synthetic_card(editorial=[synthetic_note(long_text), synthetic_note('Segunda nota completa.')]),
                 synthetic_card(editorial=[synthetic_note('Coluna dois.')]),
                 synthetic_card(editorial=[synthetic_note('Coluna três.')])]
        self.frame(cards)
        self.app.toggle_notes()
        self.app.render_controls(True, None, 0, 0, 180)
        self.root.update_idletasks()
        first = self.app.notes_texts[0]
        self.assertIn(long_text, first.get('1.0', 'end'))
        self.assertIn('Segunda nota completa.', first.get('1.0', 'end'))
        self.assertEqual(first.cget('state'), 'disabled')
        first.yview_moveto(1)
        self.root.update_idletasks()
        position = first.yview()
        self.assertGreater(position[0], 0)
        self.app.cards[1] = synthetic_card(editorial=[synthetic_note('Coluna dois atualizada.')])
        self.app.render_controls(True, None, 0, 0, 180)
        self.root.update_idletasks()
        self.assertEqual(first.yview(), position)
        self.assertIn('Coluna dois atualizada.', self.app.notes_texts[1].get('1.0', 'end'))
        self.assertIn('Coluna três.', self.app.notes_texts[2].get('1.0', 'end'))
        self.app.cards[1] = synthetic_card()   # a coluna 2 fica sem notas
        self.app.render_controls(True, None, 0, 0, 180)
        self.root.update_idletasks()
        self.assertEqual(first.yview(), position)
        self.assertIn('Sem observações salvas', self.app.notes_texts[1].get('1.0', 'end'))
        self.assertLessEqual(self.app.notes.winfo_children()[0].winfo_reqheight(), 486)


# --- 6. Controles ---------------------------------------------------------------------------

class ToggleButtons(OverlayCase):
    """Pedido item 6: "Fontes" e "Notas" fixos; preenchimento indica o aberto; exclusivos."""

    def setUp(self):
        super().setUp()
        self.frame([synthetic_card(), synthetic_card(), synthetic_card()])

    def labels(self):
        return self.app.button.cget('text'), self.app.notes_button.cget('text')

    def test_labels_never_change(self):
        self.assertEqual(self.labels(), ('Fontes', 'Notas'))
        self.app.toggle()
        self.assertEqual(self.labels(), ('Fontes', 'Notas'))
        self.app.toggle_notes()
        self.assertEqual(self.labels(), ('Fontes', 'Notas'))

    def test_fill_marks_open_panel(self):
        closed = self.app.button.cget('bg')
        self.app.toggle()
        self.assertNotEqual(self.app.button.cget('bg'), closed)
        self.assertEqual(self.app.notes_button.cget('bg'), closed)
        self.app.toggle_notes()
        self.assertEqual(self.app.button.cget('bg'), closed)
        self.assertNotEqual(self.app.notes_button.cget('bg'), closed)

    def test_panels_are_exclusive(self):
        self.app.toggle()
        self.app.toggle_notes()
        self.assertTrue(self.app.notes_open)
        self.assertFalse(self.app.details_open)
        self.app.toggle()
        self.assertTrue(self.app.details_open)
        self.assertFalse(self.app.notes_open)

    def test_end_of_offer_closes_both(self):
        for opener in (self.app.toggle, self.app.toggle_notes):
            with self.subTest(opener=opener.__name__):
                opener()
                self.app.render_controls(False, None, 0, 0, 180)
                self.assertFalse(self.app.details_open)
                self.assertFalse(self.app.notes_open)
                self.assertEqual(self.app.details.state(), 'withdrawn')
                self.assertEqual(self.app.notes.state(), 'withdrawn')


class BuildSelector(OverlayCase):
    """Pedido item 6: seletor só com 2+ builds; botões só com o nome; motivo da escolha automática."""

    options = [{'group': 'AP', 'share': .6}, {'group': 'AD', 'share': .35}]

    def note_texts(self):
        return [t for t in visible_texts(self.app.group_bar) if t not in ('AD', 'AP', 'Tanque')]

    def test_hidden_with_one_build(self):
        self.app.render_groups(True, [{'group': 'AD', 'share': .9}], 'AD', 'common', 0, 0)
        self.assertNotIn(str(self.app.group_bar), self.shown)

    def test_shown_with_two_builds(self):
        self.app.render_groups(True, self.options, 'AP', 'common', 0, 0)
        self.assertIn(str(self.app.group_bar), self.shown)

    def test_buttons_show_only_names(self):
        self.app.render_groups(True, self.options, 'AP', 'items', 0, 0)
        buttons = [w.cget('text') for w in walk(self.app.group_bar) if isinstance(w, tk.Button)]
        self.assertEqual(sorted(buttons), ['AD', 'AP'])

    def test_reason_items(self):
        self.app.render_groups(True, self.options, 'AP', 'items', 0, 0)
        self.assertEqual(self.note_texts(), ['AP escolhido pelos itens'])

    def test_reason_common(self):
        self.app.render_groups(True, self.options, 'AP', 'common', 0, 0)
        self.assertEqual(self.note_texts(), ['AP: build mais comum'])

    def test_manual_has_no_reason(self):
        self.app.render_groups(True, self.options, 'AP', 'common', 0, 0)
        self.app.render_groups(True, self.options, 'AD', True, 0, 0)
        self.assertEqual(self.note_texts(), [])

    def test_selector_window_fits_reason(self):
        self.app.render_groups(True, self.options, 'AP', 'common', 0, 0)
        self.root.update_idletasks()
        _, height = self.shown[str(self.app.group_bar)]
        self.assertLessEqual(self.app.group_bar.winfo_children()[0].winfo_reqheight(), height-2)


def synthetic_group_data():
    """Perfis sintéticos no formato do ARAMKit (mesmo esquema de tests/test_build_groups.py)."""
    from tools.recommendation.build_groups import compute
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE build_profiles(champion_id TEXT,augment_id TEXT,selection TEXT,archetype TEXT,'
               'context_json TEXT,metrics_json TEXT,item_set_json TEXT)')

    def add(archetype, pick, sample, wr, items, profile_sample):
        context = {'archetype_metrics': {'pick_rate': {'value': pick}, 'sample_count': {'value': sample},
                                         'win_rate': {'value': wr}}}
        db.execute('INSERT INTO build_profiles VALUES (?,?,?,?,?,?,?)',
                   ('champion:game:22', None, 'unfiltered', archetype, json.dumps(context),
                    json.dumps({'sample_count': {'value': profile_sample}}), json.dumps(list(items))))
    add('ap', .60, 60000, .43, ['item:game:3115'], 30000)
    add('crit', .20, 20000, .47, ['item:game:3031'], 15000)
    add('on_hit', .15, 15000, .49, ['item:game:3153'], 9000)
    return compute(db)['champions']['champion:game:22']


class ActiveGroupReason(unittest.TestCase):
    """Pedido item 6: active_group -> True manual, "items" pelos itens, "common" mais comum."""

    def setUp(self):
        from tools.live.debug_overlay import DebugApp
        data = synthetic_group_data()
        self.app = DebugApp.__new__(DebugApp)
        self.app.args = argparse.Namespace(demo=False)
        self.app.log = lambda *a, **k: None
        self.app.group_choice = {'champion': None, 'manual': None}
        self.app.source_cards = type('SyntheticCards', (), {'champion_groups': lambda _, c: data if c == 22 else None})()
        self.options = data['options']

    def test_most_common_without_items(self):
        options, group, why = self.app.active_group(22, [])
        most_common = max(options, key=lambda o: o['share'])['group']   # AP 60% > AD 35%
        self.assertEqual((group, why), (most_common, 'common'))

    def test_inferred_from_items(self):
        _, group, why = self.app.active_group(22, [3031, 3153])   # itens de crit/on-hit -> AD
        self.assertEqual((group, why), ('AD', 'items'))

    def test_manual_choice(self):
        self.app.active_group(22, [])
        self.app.choose_group('AD')
        _, group, why = self.app.active_group(22, [3115])
        self.assertEqual((group, why), ('AD', True))

    def test_manual_choice_does_not_carry_to_another_champion(self):
        self.app.active_group(22, [])
        self.app.choose_group('AD')
        self.app.active_group(99, [])
        _, group, why = self.app.active_group(22, [])
        self.assertIsNot(why, True)

    def test_champion_without_groups(self):
        options, group, why = self.app.active_group(99, [3115])
        self.assertEqual(options, [])
        self.assertIsNone(group)
        self.assertNotEqual(why, True)


# --- 7. Painel lateral ----------------------------------------------------------------------

class SidePanelCase(unittest.TestCase):
    """DebugApp montado sem __init__ (que abre API/OCR/launcher); só os campos que render usa."""

    def setUp(self):
        from tools.live import debug_overlay
        self.module = debug_overlay
        self.tmp = tempfile.TemporaryDirectory(prefix='synthetic-debug-local-')
        self.root = tk.Tk()
        self.root.withdraw()
        self.events = []
        self.app = self.make_app(Path(self.tmp.name))

    def make_app(self, local, demo=False):
        app = self.module.DebugApp.__new__(self.module.DebugApp)
        app.args = argparse.Namespace(demo=demo, x=0, y=0)
        app.local = local
        app.root = self.root
        app.log = lambda kind, **values: self.events.append((kind, values))
        app.labels = {1: 'Confirmada pelo nome', 2: 'Confirmada pelo ícone', 3: 'Inferida pela animação'}
        app.panel_width, app.panel_height = 300, 180
        frame = tk.Frame(self.root, bg=theme.BG)
        frame.pack(fill='both', expand=True)
        app.frame_widget = frame
        app.widgets = {key: tk.Label(frame, text='', bg=theme.BG, fg=color)
                       for key, color in (('champion', theme.TEXT), ('selected', theme.TEXT),
                                          ('uncertain', theme.MUTED), ('pending', theme.MUTED),
                                          ('legend', theme.MUTED))}
        app.legend_seen = app.load_legend_seen()
        return app

    def tearDown(self):
        self.root.destroy()
        self.root = None
        self.app = None
        gc.collect()
        self.tmp.cleanup()

    def view(self, match_key='synthetic-match-1', **extra):
        view = {'champion': {'name': 'Campeão sintético', 'champion_id': 22}, 'api_stale': False,
                'selected': [{'id': 1, 'catalog_name': 'x', 'confidence': 'visual_name'},
                             {'id': 2, 'catalog_name': 'y', 'confidence': 'visual_icon'},
                             {'id': 3, 'catalog_name': 'z', 'confidence': 'animation'}],
                'match_key': match_key, 'validation_pending': False, 'panel': None}
        view.update(extra)
        return view

    def panel(self, view, app=None):
        (app or self.app).render(view)
        self.root.update_idletasks()
        return [(w.cget('text'), w.cget('fg').lower()) for w in walk(self.app.frame_widget)
                if isinstance(w, tk.Label) and w.cget('text')]

    def text(self, view, app=None):
        return '\n'.join(t for t, _ in self.panel(view, app))

    def legend_shown(self, match_key, app=None):
        text = self.text(self.view(match_key), app)
        return 'ARAMKit' in text and 'Blitz' in text


class SidePanelContent(SidePanelCase):
    """Pedido item 7: sem "ESCOLHIDAS", sem atalhos fixos; confirmadas normais, demais cinza com " ?"."""

    def test_no_section_title_or_shortcuts(self):
        text = self.text(self.view())
        self.assertNotIn('ESCOLHIDAS', text.upper())
        self.assertNotIn('Ctrl', text)
        self.assertNotIn('F8', text)
        self.assertNotIn('F9', text)

    def test_confirmed_cards_in_plain_text(self):
        panel = self.panel(self.view())
        for name in ('Confirmada pelo nome', 'Confirmada pelo ícone'):
            entry = next((t, fg) for t, fg in panel if name in t)
            self.assertNotIn(name+' ?', entry[0])
            self.assertEqual(entry[1], theme.TEXT.lower())

    def test_uncertain_card_is_muted_with_question_mark(self):
        panel = self.panel(self.view())
        entry = next((t, fg) for t, fg in panel if 'Inferida pela animação' in t)
        self.assertIn('Inferida pela animação ?', entry[0])
        self.assertEqual(entry[1], theme.MUTED.lower())

    def test_pending_validation_outside_offer(self):
        self.assertIn('Confira as cartas com TAB e o mouse',
                      self.text(self.view(validation_pending=True, panel='absent')))

    def test_no_pending_message_without_validation(self):
        self.assertNotIn('Confira as cartas', self.text(self.view()))


class SidePanelLegend(SidePanelCase):
    """Pedido item 7: legenda só nas 3 primeiras partidas distintas; persistida em legend-hint.json."""

    def test_first_three_matches_show_fourth_does_not(self):
        self.assertTrue(self.legend_shown('m1'))
        self.assertTrue(self.legend_shown('m2'))
        self.assertTrue(self.legend_shown('m3'))
        self.assertFalse(self.legend_shown('m4'))

    def test_same_match_keeps_showing(self):
        for _ in range(5):
            self.assertTrue(self.legend_shown('m1'))
        self.assertTrue(self.legend_shown('m2'))
        self.assertTrue(self.legend_shown('m3'))
        self.assertTrue(self.legend_shown('m1'))
        self.assertFalse(self.legend_shown('m4'))

    def test_without_match_key_does_not_show(self):
        self.assertFalse(self.legend_shown(None))
        self.assertFalse(self.legend_shown(''))

    def test_match_without_key_does_not_use_a_slot(self):
        self.legend_shown(None)
        for key in ('m1', 'm2', 'm3'):
            self.assertTrue(self.legend_shown(key))

    def test_persisted_in_local_debug_dir(self):
        self.legend_shown('m1')
        self.assertTrue((Path(self.tmp.name)/'legend-hint.json').exists())

    def test_persists_across_restart(self):
        for key in ('m1', 'm2', 'm3'):
            self.legend_shown(key)
        restarted = self.make_app(Path(self.tmp.name))
        self.app.frame_widget.destroy()
        self.app = restarted
        self.assertTrue(self.legend_shown('m2'))     # mesma partida continua
        self.assertFalse(self.legend_shown('m4'))    # 4ª partida, mesmo após reiniciar

    def test_demo_always_shows(self):
        for key in ('m1', 'm2', 'm3'):
            self.legend_shown(key)
        demo = self.make_app(Path(self.tmp.name), demo=True)
        self.app.frame_widget.destroy()
        self.app = demo
        self.assertTrue(self.legend_shown('m9'))
        self.assertTrue(self.legend_shown(None))

    def test_legend_lists_the_four_siglas(self):
        text = self.text(self.view('m1'))
        for sigla, name in (('AK', 'ARAMKit'), ('BL', 'Blitz'), ('OP', 'OP.GG'), ('AM', 'ARAM Mayhem')):
            self.assertIn(sigla, text)
            self.assertIn(name, text)

    def test_write_failure_does_not_break_panel(self):
        blocker = Path(self.tmp.name)/'not-a-directory'
        blocker.write_text('synthetic', encoding='utf-8')
        broken = self.make_app(blocker)   # gravar em <arquivo>/legend-hint.json falha
        self.app.frame_widget.destroy()
        self.app = broken
        text = self.text(self.view('m1'))
        self.assertIn('Campeão sintético', text)


# --- 8. Launcher ----------------------------------------------------------------------------

class LauncherLegendBlock(unittest.TestCase):
    """Pedido item 8: aba Atualizações com bloco "Na partida", siglas e Ctrl+F8/Ctrl+F9."""

    def setUp(self):
        from tools.launcher.window import Launcher
        self.root = tk.Tk()
        self.root.withdraw()
        launcher = Launcher.__new__(Launcher)
        launcher.root = Path(_USER_DIR.name)
        launcher.update_page = tk.Frame(self.root, bg=theme.SURFACE)
        launcher.update_page.pack()
        launcher.show_data_label = lambda: None   # não lê o pacote de dados ativo
        launcher.build_updates()
        self.root.update_idletasks()
        self.texts = [w.cget('text') for w in walk(launcher.update_page)
                      if isinstance(w, (tk.Label, tk.Button)) and w.cget('text')]

    def tearDown(self):
        self.root.destroy()
        self.root = None
        gc.collect()

    def test_block_has_title_siglas_and_shortcuts(self):
        self.assertIn('Na partida', self.texts)
        text = '\n'.join(self.texts)
        for expected in ('AK ARAMKit', 'BL Blitz', 'OP OP.GG', 'AM ARAM Mayhem', 'Ctrl+F8', 'Ctrl+F9'):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)


# --- 9. Registro do layout ------------------------------------------------------------------

class LayoutIsLoggedAsCompactV2(unittest.TestCase):
    """Pedido item 9: source_card_visible registra layout "compact-v2". (window.json é gravado no
    __init__, que abre API/OCR; sem teste que prove o que é gravado — ver relatório.)"""

    def test_source_card_visible_event(self):
        from tools.live import debug_overlay
        root = tk.Tk()
        root.withdraw()
        tmp = tempfile.TemporaryDirectory(prefix='synthetic-debug-run-')
        try:
            events = []
            app = debug_overlay.DebugApp.__new__(debug_overlay.DebugApp)
            app.args = argparse.Namespace(demo=False, x=0, y=0)
            app.root = root
            app.run = Path(tmp.name)
            app.log = lambda kind, **values: events.append((kind, values))
            app.labels = {501: 'Carta sintética'}
            app.group_choice = {'champion': None, 'manual': None}
            card = synthetic_card()
            app.source_cards = type('SyntheticCards', (), {
                'champion_groups': lambda _, c: None,
                'get': lambda _, champion, ident, selected: card})()
            app.compact = CompactCards(root, Host())
            app.compact.icons = False
            app.compact.show = lambda window, x, y, width, height, interactive=False: None
            app.card_windows = app.compact.headers
            app.tag_drawn = [None]*3
            app.source_drawn = [None]*3
            app.panel_height = 180
            now = time.monotonic()
            tag = {'id': 501, 'catalog_name': 'Carta sintética', 'generation': 0, 'observed_at': now,
                   'detected_at': now, 'sampled_at': now, 'panel_seen_at': now}
            view = {'champion': {'champion_id': 22, 'item_ids': []}, 'selected': []}
            app.render_card_tags([tag, None, None], {'x': 0, 'y': 0}, True, now, view)
            visible = [values for kind, values in events if kind == 'source_card_visible']
            self.assertTrue(visible)
            self.assertEqual(visible[0].get('layout'), 'compact-v2')
        finally:
            root.destroy()
            gc.collect()
            tmp.cleanup()


# --- Regras inegociáveis nos arquivos do redesenho -----------------------------------------

class NoForbiddenMechanisms(unittest.TestCase):
    """CLAUDE.md: sem Overwolf, hooks globais, simulação de clique ou leitura de memória."""

    FILES = ('tools/live/compact_overlay.py', 'tools/live/debug_overlay.py', 'tools/ui/theme.py',
             'tools/launcher/window.py')
    FORBIDDEN = ('overwolf', 'SetWindowsHookEx', 'SendInput', 'mouse_event', 'keybd_event',
                 'ReadProcessMemory', 'WriteProcessMemory', 'pynput', 'import keyboard', 'import mouse')

    def test_no_forbidden_names(self):
        for name in self.FILES:
            source = (ROOT/name).read_text(encoding='utf-8')
            for token in self.FORBIDDEN:
                with self.subTest(file=name, token=token):
                    self.assertNotIn(token.lower(), source.lower())


if __name__ == '__main__':
    unittest.main()
