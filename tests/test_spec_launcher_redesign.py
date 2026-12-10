"""Testes de especificação do redesign do launcher de pré-jogo.

Expectativas derivadas da especificação aprovada (pedido do redesign), de CLAUDE.md e de
docs/launcher.md, nunca da saída do código. Tudo em modo demo/simulado: sem LoL, sem rede,
sem janela visível e sem escrita no perfil do usuário.
"""
import gc
import os
import sys
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from tools.app_paths import app_root
from tools.launcher import state as launcher_state
from tools.launcher.state import outranks, percent, import_status
from tools.ui import theme

_USER_DIR = tempfile.TemporaryDirectory(prefix='synthetic-launcher-user-')


def setUpModule():
    # Isola qualquer leitura/escrita de perfil num diretório temporário.
    os.environ['ARAM_CARTINHA_USER_DIR'] = _USER_DIR.name


def tearDownModule():
    os.environ.pop('ARAM_CARTINHA_USER_DIR', None)
    _USER_DIR.cleanup()


def _launcher_data_available():
    try:
        launcher_state.ChampionData(app_root())
        return True
    except (OSError, ValueError):
        return False


LOCAL_DATA = _launcher_data_available()

# --- Oráculos independentes, escritos a partir da spec -------------------------------------

_LETTERS = 'SABCD'
_MODS = {'+': 0, '': 1, '-': 2}


def spec_tier_rank(tier):
    """Rank do tier pela spec (menor = melhor); None quando não reconhecido.
    Reconhecido: uma letra S, A, B, C ou D, com modificador '+' ou '-' opcional."""
    if not isinstance(tier, str) or not 1 <= len(tier) <= 2:
        return None
    if tier[0] not in _LETTERS or tier[1:] not in _MODS:
        return None
    return _LETTERS.index(tier[0]) * 3 + _MODS[tier[1:]]


def spec_displayed(rate):
    return None if rate is None else f'{rate*100:.1f}'


def spec_outranks(metrics, own):
    a, b = spec_tier_rank(metrics.get('tier')), spec_tier_rank(own.get('tier'))
    if a is None or b is None:
        return False
    if a != b:
        return a < b
    ra, rb = metrics.get('win_rate'), own.get('win_rate')
    if ra is None or rb is None:
        return False
    return float(spec_displayed(ra)) > float(spec_displayed(rb))


def spec_percent(rate):
    return '—' if rate is None else f'{rate*100:.1f}%'.replace('.', ',')


def wcag_luminance(hex_color):
    # WCAG 2.x: linearização sRGB e pesos 0.2126/0.7152/0.0722.
    out = []
    for i in (1, 3, 5):
        c = int(hex_color[i:i+2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def wcag_ratio(fg, bg):
    hi, lo = sorted((wcag_luminance(fg), wcag_luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# --- 1. Porcentagens ------------------------------------------------------------------------

class PercentFormatRule(unittest.TestCase):
    """Spec item 1: uma casa decimal, vírgula; ausente -> '—'."""

    def test_fraction_is_shown_with_one_decimal_and_comma(self):
        # 0.52153 * 100 = 52.153 -> 52,2%
        self.assertEqual(percent(0.52153), '52,2%')

    def test_missing_value_is_em_dash(self):
        self.assertEqual(percent(None), '—')

    def test_zero_is_a_value_not_missing(self):
        # 0 é dado presente: 0,0%, não '—'.
        self.assertEqual(percent(0.0), '0,0%')

    def test_bounds_one_hundred_percent(self):
        self.assertEqual(percent(1.0), '100,0%')

    def test_rounds_down_below_half_step(self):
        # 0.48749 -> 48.749 -> 48,7%
        self.assertEqual(percent(0.48749), '48,7%')


# --- 2. Regra pura "melhor que o seu" -------------------------------------------------------

class OutranksAnchors(unittest.TestCase):
    """Exemplos manuais que ancoram o oráculo spec_outranks (o oráculo cobre o resto)."""

    def test_better_tier_marks_even_with_lower_win_rate(self):
        # Tier decide primeiro; win rate só desempata.
        self.assertTrue(outranks({'tier': 'S', 'win_rate': .40}, {'tier': 'A', 'win_rate': .55}))

    def test_same_tier_decided_by_displayed_win_rate(self):
        # 52,3% > 52,2%
        self.assertTrue(outranks({'tier': 'A', 'win_rate': .5230}, {'tier': 'A', 'win_rate': .5215}))

    def test_same_tier_equal_displayed_win_rate_does_not_mark(self):
        # .52190 -> 52,2% e .52160 -> 52,2%: iguais como exibidos, mesmo com fração maior.
        self.assertFalse(outranks({'tier': 'B', 'win_rate': .52190}, {'tier': 'B', 'win_rate': .52160}))

    def test_missing_win_rate_never_breaks_tie_in_favour(self):
        for candidate, own in (({'tier': 'A', 'win_rate': None}, {'tier': 'A', 'win_rate': .40}),
                               ({'tier': 'A', 'win_rate': .60}, {'tier': 'A', 'win_rate': None}),
                               ({'tier': 'A'}, {'tier': 'A', 'win_rate': .40})):
            with self.subTest(candidate=candidate, own=own):
                self.assertFalse(outranks(candidate, own))

    def test_minus_of_better_letter_beats_plus_of_worse_letter(self):
        # Subtier faz parte do tier (docs/launcher.md), mas não atravessa letras: A- > B+.
        self.assertTrue(outranks({'tier': 'A-', 'win_rate': .40}, {'tier': 'B+', 'win_rate': .60}))


class OutranksUnknownTierNeverMarks(unittest.TestCase):
    """Spec: tier reconhecido = S, A, B, C ou D com '+'/'-' opcional; fora disso, nunca marca
    (nem como candidato, nem como o seu)."""

    UNRECOGNISED = [None, '', '—', 'E', 'X', 'Sx', 'S++', 'SSS', 'MISSING']

    def test_unrecognised_tier_on_either_side_never_marks(self):
        for tier in self.UNRECOGNISED:
            candidate = {'win_rate': .70} if tier == 'MISSING' else {'tier': tier, 'win_rate': .70}
            own = {'win_rate': .30} if tier == 'MISSING' else {'tier': tier, 'win_rate': .30}
            with self.subTest(side='candidate', tier=tier):
                self.assertFalse(outranks(candidate, {'tier': 'D', 'win_rate': .30}))
            with self.subTest(side='own', tier=tier):
                self.assertFalse(outranks({'tier': 'S', 'win_rate': .70}, own))

    def test_empty_metrics_on_either_side(self):
        self.assertFalse(outranks({}, {'tier': 'D', 'win_rate': .30}))
        self.assertFalse(outranks({'tier': 'S', 'win_rate': .70}, {}))


class OutranksInvariants(unittest.TestCase):
    TIERS = [None, '', 'S+', 'S', 'S-', 'A+', 'A', 'A-', 'B', 'C', 'D-', 'X']
    RATES = [None, .40, .5214, .5216, .5230, .60]

    def combos(self):
        for t in self.TIERS:
            for r in self.RATES:
                yield {'tier': t, 'win_rate': r}

    def test_never_outranks_itself(self):
        for m in self.combos():
            self.assertFalse(outranks(m, dict(m)), m)

    def test_never_both_directions(self):
        items = list(self.combos())
        for a in items:
            for b in items:
                self.assertFalse(outranks(a, b) and outranks(b, a), (a, b))

    def test_matches_spec_oracle_on_all_valid_letter_combinations(self):
        # Só tiers reconhecidos ou ausentes aqui (os inválidos têm testes próprios acima).
        tiers = [None, 'S+', 'S', 'S-', 'A+', 'A', 'A-', 'B', 'C', 'D-']
        items = [{'tier': t, 'win_rate': r} for t in tiers for r in self.RATES]
        for a in items:
            for b in items:
                self.assertEqual(outranks(a, b), spec_outranks(a, b), (a, b))


# --- 3. Tema --------------------------------------------------------------------------------

# O contrato de contraste de TEXT_PAIRS/BOUNDARY_PAIRS (mesmo tools/ui/theme.py) fica numa só
# cópia: tests/test_spec_overlay_redesign.py, ThemeContrastPairs.

class TierColourRule(unittest.TestCase):
    def test_five_tiers_have_distinct_colours(self):
        colours = [theme.tier_color(t) for t in 'SABCD']
        self.assertEqual(len(set(colours)), 5, colours)

    def test_known_tiers_are_not_the_muted_colour(self):
        for t in 'SABCD':
            self.assertNotEqual(theme.tier_color(t), theme.MUTED, t)

    def test_missing_tier_is_muted(self):
        for value in (None, '', '—'):
            self.assertEqual(theme.tier_color(value), theme.MUTED, value)

    def test_letter_outside_scale_is_muted(self):
        for value in ('X', 'E', '?'):
            self.assertEqual(theme.tier_color(value), theme.MUTED, value)

    def test_modifier_keeps_letter_colour(self):
        # +/- é modificador opcional do mesmo tier (spec item 2).
        self.assertEqual(theme.tier_color('S+'), theme.tier_color('S'))
        self.assertEqual(theme.tier_color('B-'), theme.tier_color('B'))

    def test_known_letter_with_invalid_suffix_is_muted(self):
        # Mesmo critério de "não reconhecido" do item 2: 'Sx' não é um tier.
        self.assertEqual(theme.tier_color('Sx'), theme.MUTED)

    def test_tier_colours_are_readable_on_launcher_surfaces(self):
        for t in 'SABCD':
            for bg in (theme.BG, theme.SURFACE, theme.RAISED):
                self.assertGreaterEqual(wcag_ratio(theme.tier_color(t), bg), 4.5, (t, bg))


# --- Janela (modo demo) ---------------------------------------------------------------------

@unittest.skipUnless(LOCAL_DATA, 'dados locais ausentes')
class LauncherCase(unittest.TestCase):
    """Mesmo padrão de tests/test_launcher_ui.py: Tk oculto, Launcher(..., demo=True).
    Um Tk por classe; Launcher novo por teste, e o tearDown cancela os `after` e destrói
    as janelas do teste para nada vazar para o seguinte."""

    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()

        def destroy():
            cls.root.destroy()
            cls.root = None
            gc.collect()
        cls.addClassCleanup(destroy)

    def setUp(self):
        from tools.launcher.window import Launcher
        self.stop = threading.Event()
        self.app = Launcher(self.root, self.stop, lambda: None, demo=True)
        self.app.window.withdraw()
        self.app.show = lambda: None  # mede sem abrir janela
        self.app.tick()
        self.root.update_idletasks()

    def tearDown(self):
        self.stop.set()
        for callback in self.root.tk.splitlist(self.root.tk.call('after', 'info')):
            self.root.tk.call('after', 'cancel', callback)
        for child in self.root.winfo_children():
            child.destroy()
        self.app = None
        gc.collect()

    # helpers
    def set_source(self, label):
        self.app.source.set(label)
        self.app.redraw()
        self.app.tick()
        self.root.update_idletasks()

    def refresh(self):
        self.app.redraw()
        self.app.tick()
        self.root.update_idletasks()

    def use_synthetic_metrics(self, table):
        """table: {source_key: {champion_id: {'tier':..., 'win_rate':...}}}."""
        def synthetic_metrics(ident, source):
            return dict(table.get(source, {}).get(ident, {}))
        self.app.data.metrics = synthetic_metrics

    def real(self, ident, source):
        return self.app.data.metrics(ident, source)


class LauncherPercentDisplay(LauncherCase):
    """Spec item 1 nas superfícies do launcher: uma casa decimal, vírgula; ausente -> '—'."""

    def test_rates_use_one_decimal_on_every_surface(self):
        import re
        two_decimals = re.compile(r'\d,\d\d%')
        with self.subTest(surface='time'):
            text = self.app.team_strip.cards[0]['metrics'].cget('text')
            self.assertIn(spec_percent(self.real(103, 'aramkit')['win_rate']), text)
            self.assertIsNone(two_decimals.search(text))
        for card in self.app.bench_strip.cards:
            with self.subTest(surface='banco', champion=card['id']):
                text = card['metrics'].cget('text')
                self.assertIn(spec_percent(self.real(card['id'], 'aramkit').get('win_rate')), text)
                self.assertIsNone(two_decimals.search(text))
        rows = self.app.data.spells(103)[:3]
        with self.subTest(surface='feitiços'):
            self.assertTrue(rows)
            for labels, row in zip(self.app.draft_spells, rows):
                self.assertEqual(labels[1].cget('text'), spec_percent(row.get('pick_rate')))
                self.assertEqual(labels[2].cget('text'), spec_percent(row.get('win_rate')))
        with self.subTest(surface='detalhes'):
            texts = [labels[2].cget('text') for _, labels in self.app.draft_metrics]
            self.assertIn(spec_percent(self.real(103, 'aramkit')['win_rate']), texts)
            self.assertIn(spec_percent(self.real(103, 'arammayhem')['win_rate']), texts)

    def test_missing_win_rate_on_card_is_em_dash(self):
        self.use_synthetic_metrics({'aramkit': {103: {'tier': 'A', 'win_rate': .5},
                                                11: {'tier': 'B'}}})
        self.refresh()
        card = next(c for c in self.app.bench_strip.cards if c['id'] == 11)
        self.assertIn('—', card['metrics'].cget('text'))
        self.assertNotIn('%', card['metrics'].cget('text'))


class BenchMarkWithDemoData(LauncherCase):
    """Marca 'melhor que o seu' usando os dados do pacote, com oráculo independente."""

    def test_marks_follow_rule_in_each_source(self):
        for label, key in (('ARAMKit', 'aramkit'), ('Mayhem.com', 'arammayhem')):
            self.set_source(label)
            own = self.real(103, key)
            expected = [spec_outranks(self.real(i, key), own) for i in self.app.service.snapshot()['bench']]
            with self.subTest(source=label):
                self.assertEqual([c['better'] for c in self.app.bench_strip.cards], expected)


class BenchMarkWithSyntheticMetrics(LauncherCase):
    """Métricas sintéticas por fonte; campeão próprio 103, banco demo [11,21,145,17,81,22,40,45]."""

    SYNTHETIC = {
        'aramkit': {
            103: {'tier': 'B', 'win_rate': .5000},   # próprio: B 50,0%
            11: {'tier': 'A', 'win_rate': .4000},    # tier melhor -> marca
            21: {'tier': 'B', 'win_rate': .5004},    # 50,0% = 50,0% -> não marca
            145: {'tier': 'B', 'win_rate': .5006},   # 50,1% > 50,0% -> marca
            17: {'tier': 'C', 'win_rate': .9000},    # tier pior -> não marca
            81: {'tier': None, 'win_rate': .9000},   # tier ausente -> não marca
            22: {'tier': 'Z', 'win_rate': .9000},    # tier não reconhecido -> não marca
            40: {'tier': 'B', 'win_rate': None},     # empate sem win rate -> não marca
            45: {'tier': 'D', 'win_rate': .3000},    # tier pior -> não marca
            222: {'tier': 'S', 'win_rate': .9000},   # time: nunca marca
            12: {'tier': 'S', 'win_rate': .9000},
        },
        'arammayhem': {
            103: {'tier': 'A', 'win_rate': .5000},   # próprio: A 50,0%
            11: {'tier': 'C', 'win_rate': .4000},
            21: {'tier': 'C', 'win_rate': .4000},
            145: {'tier': 'C', 'win_rate': .4000},
            17: {'tier': 'C', 'win_rate': .4000},
            81: {'tier': 'C', 'win_rate': .4000},
            22: {'tier': 'C', 'win_rate': .4000},
            40: {'tier': 'C', 'win_rate': .4000},
            45: {'tier': 'S', 'win_rate': .4000},    # só aqui é melhor -> marca só em Mayhem.com
            222: {'tier': 'S', 'win_rate': .9000},   # time: nunca marca
            12: {'tier': 'S', 'win_rate': .9000},
        },
    }

    def setUp(self):
        super().setUp()
        self.use_synthetic_metrics(self.SYNTHETIC)
        self.refresh()

    def marked(self):
        return [c['id'] for c in self.app.bench_strip.cards if c['better']]

    def test_aramkit_marks_better_tier_and_higher_displayed_win_rate_only(self):
        self.assertEqual(self.marked(), [11, 145])

    def test_switching_source_recomputes_marks_and_back(self):
        self.set_source('Mayhem.com')
        self.assertEqual(self.marked(), [45])
        self.set_source('ARAMKit')
        self.assertEqual(self.marked(), [11, 145])

    def test_marked_text_starts_with_arrow_and_others_do_not(self):
        for card in self.app.bench_strip.cards:
            self.assertEqual(card['metrics'].cget('text').startswith('↑'), card['id'] in (11, 145), card['id'])

    def test_marked_card_still_states_tier_and_rate_as_text(self):
        card = next(c for c in self.app.bench_strip.cards if c['id'] == 11)
        text = card['metrics'].cget('text')
        self.assertIn('A', text)
        self.assertIn('40,0%', text)

    def test_header_hint_present_when_something_is_marked(self):
        self.assertTrue(self.app.bench_hint.cget('text').strip())

    def test_client_order_is_kept_regardless_of_marks(self):
        order = [45, 40, 22, 81, 17, 145, 21, 11]
        self.app.service.value['bench'] = list(order)
        self.refresh()
        self.assertEqual([c['id'] for c in self.app.bench_strip.cards], order)

    def test_team_never_marked_even_when_better(self):
        for source in ('ARAMKit', 'Mayhem.com'):
            self.set_source(source)
            for card in self.app.team_strip.cards:
                with self.subTest(source=source, champion=card['id']):
                    self.assertFalse(card['better'])
                    self.assertFalse(card['metrics'].cget('text').startswith('↑'))


class BenchMarkNeverMixesSources(LauncherCase):
    def test_own_tier_only_in_other_source_marks_nothing(self):
        # Próprio sem tier em Mayhem.com (só tem em ARAMKit); banco é S em Mayhem.com.
        self.use_synthetic_metrics({
            'aramkit': {103: {'tier': 'D', 'win_rate': .40}},
            'arammayhem': {i: {'tier': 'S', 'win_rate': .60} for i in (11, 21, 145, 17, 81, 22, 40, 45)},
        })
        self.set_source('Mayhem.com')
        self.assertFalse(any(c['better'] for c in self.app.bench_strip.cards))

    def test_no_hint_when_nothing_is_marked(self):
        self.use_synthetic_metrics({'aramkit': {103: {'tier': 'S+', 'win_rate': .90},
                                                **{i: {'tier': 'C', 'win_rate': .50} for i in (11, 21, 145)}}})
        self.refresh()
        self.assertFalse(any(c['better'] for c in self.app.bench_strip.cards))
        hint = self.app.bench_hint
        self.assertFalse(hint.winfo_manager() and hint.cget('text').strip())


class TierColourIsConsistentAcrossSurfaces(LauncherCase):
    def test_tier_colour_on_every_surface(self):
        # Cor da letra (modificador +/- mantém a cor) em time, banco, detalhes e tabela.
        with self.subTest(surface='time'):
            tier = self.real(103, 'aramkit')['tier']
            self.assertEqual(self.app.team_strip.cards[0]['metrics'].cget('fg'), theme.TIER[tier[0]])
        with self.subTest(surface='detalhes'):
            for name, labels in self.app.draft_metrics:
                key = {'ARAMKit': 'aramkit', 'Mayhem.com': 'arammayhem'}[name]
                self.assertEqual(labels[1].cget('fg'), theme.TIER[self.real(103, key)['tier'][0]], name)
        self.set_source('Mayhem.com')
        for card in self.app.bench_strip.cards:
            with self.subTest(surface='banco', champion=card['id']):
                tier = self.real(card['id'], 'arammayhem').get('tier')
                self.assertEqual(card['metrics'].cget('fg'), theme.TIER[tier[0]])
        self.set_source('ARAMKit')
        # Tabela: fora da seleção.
        self.app.service.value = {'state': 'offline', 'champion_id': None, 'bench': [], 'team': [], 'spells': []}
        self.app.tick()
        self.root.update_idletasks()
        with self.subTest(surface='tabela'):
            tier = self.real(103, 'aramkit')['tier']
            tags = self.app.table.item('103', 'tags')
            colours = [str(self.app.table.tag_configure(t, 'foreground')) for t in tags]
            self.assertIn(theme.TIER[tier[0]], colours)

    def test_missing_tier_card_is_muted(self):
        self.use_synthetic_metrics({'aramkit': {103: {'tier': 'A', 'win_rate': .5}, 11: {'win_rate': .5}}})
        self.refresh()
        card = next(c for c in self.app.bench_strip.cards if c['id'] == 11)
        self.assertEqual(card['metrics'].cget('fg'), theme.MUTED)


# --- 4. Selo de importação ------------------------------------------------------------------

class ImportBadge(LauncherCase):
    def test_confirmed_import_is_visible_and_reads_ready_for_the_current_champion(self):
        # Demo: seleção com o campeão 103 e importação confirmada para ele.
        name = self.app.data.champion(103)['name']
        self.assertTrue(self.app.import_badge.winfo_manager())
        self.assertEqual(self.app.import_badge.cget('text'), f'Arsenais de {name} prontos')

    def test_import_for_another_champion_is_not_shown_as_ready(self):
        # Status demo confirma 103; o jogador trocou para 11 -> não pode aparecer como pronto.
        self.app.service.value['champion_id'] = 11
        self.app.service.value['team'] = [11, 222, 12, 99, 64]
        self.refresh()
        text = self.app.import_badge.cget('text')
        self.assertTrue(text)
        self.assertNotIn('pronto', text.lower())
        self.assertNotIn(self.app.data.champion(103)['name'], text)

    def test_badge_hidden_outside_select(self):
        self.app.service.value = {'state': 'connected', 'phase': 'Lobby', 'champion_id': None,
                                  'bench': [], 'team': [], 'spells': []}
        self.refresh()
        self.assertEqual(self.app.import_badge.winfo_manager(), '')

    def test_error_status_is_shown_as_its_own_text(self):
        # Status sintético de erro lido de um perfil temporário (sem o override do demo).
        import json
        from tools.launcher import window
        with tempfile.TemporaryDirectory(prefix='synthetic-import-error-') as folder:
            path = Path(folder) / 'item-sets'
            path.mkdir()
            (path / 'status.json').write_text(json.dumps({'state': 'import_error', 'champion_id': 103}), 'utf8')
            ready = self.app.import_badge.cget('text')
            with mock.patch.object(window, 'local_root', return_value=Path(folder)), \
                    mock.patch.object(self.app.data_updates, 'apply_if_idle', return_value=False):
                self.app.demo = False
                try:
                    self.refresh()
                finally:
                    self.app.demo = True
            text = self.app.import_badge.cget('text')
        self.assertTrue(text)
        self.assertNotEqual(text, ready)
        self.assertNotIn('pronto', text.lower())


class ImportStatusTexts(unittest.TestCase):
    """Estado por texto, não só cor: pronto, pendente/erro e preparação têm textos distintos."""

    SNAP = {'state': 'select', 'champion_id': 103}

    def title(self, status):
        return import_status(status, self.SNAP, 'gen-synthetic', 42)[0]

    def test_three_states_have_distinct_texts(self):
        ready = self.title({'state': 'imported', 'champion_id': 103, 'generation': 'gen-synthetic', 'owner_pid': 42})
        error = self.title({'state': 'import_error', 'champion_id': 103})
        preparing = self.title({})
        self.assertEqual(len({ready, error, preparing}), 3, (ready, error, preparing))
        for text in (ready, error, preparing):
            self.assertTrue(text.strip())

    def test_success_of_old_generation_is_not_ready(self):
        ready = self.title({'state': 'imported', 'champion_id': 103, 'generation': 'gen-synthetic', 'owner_pid': 42})
        old = self.title({'state': 'imported', 'champion_id': 103, 'generation': 'old-synthetic', 'owner_pid': 42})
        self.assertNotEqual(old, ready)

    def test_success_for_another_champion_is_not_ready(self):
        # docs/launcher.md / CLAUDE.md: só o campeão selecionado; sucesso do 103 com o 11 na seleção.
        status = {'state': 'imported', 'champion_id': 103, 'generation': 'gen-synthetic', 'owner_pid': 42}
        ready = self.title(status)
        other = import_status(status, {'state': 'select', 'champion_id': 11}, 'gen-synthetic', 42)[0]
        self.assertNotEqual(other, ready)
        self.assertNotIn('pront', other.lower())


# --- 5. Navegação ---------------------------------------------------------------------------

class Navigation(LauncherCase):
    def signals(self, button):
        import tkinter.font as tkfont
        weight = tkfont.Font(font=button.cget('font')).actual('weight')
        return {'fg': button.cget('fg'), 'weight': weight, 'indicator': button.indicator.cget('bg')}

    def test_open_tab_differs_by_indicator_and_by_weight_or_colour(self):
        for page in ('select', 'updates'):
            self.app.set_page(page)
            other = 'updates' if page == 'select' else 'select'
            active, idle = self.signals(self.app.nav_buttons[page]), self.signals(self.app.nav_buttons[other])
            self.assertNotEqual(active['indicator'], idle['indicator'], page)
            self.assertTrue(active['fg'] != idle['fg'] or active['weight'] != idle['weight'], page)

    def test_open_tab_indicator_is_visible_against_background(self):
        self.app.set_page('updates')
        indicator = self.app.nav_buttons['updates'].indicator
        self.assertNotEqual(indicator.cget('bg'), indicator.master.cget('bg'))
        self.assertGreater(indicator.winfo_reqheight(), 0)


# --- 6. Aba Atualizações --------------------------------------------------------------------

class UpdatesPage(LauncherCase):
    def labels(self, widget):
        out = []
        for child in widget.winfo_children():
            try:
                out.append(child.cget('text'))
            except tk.TclError:
                pass
            out.extend(self.labels(child))
        return out

    def test_shows_installed_version(self):
        from tools.version import APP_VERSION
        self.assertTrue(any(APP_VERSION in t for t in self.labels(self.app.update_page)))

    def test_shows_data_line_when_a_pack_is_active(self):
        from tools.live.data_paths import active_pack
        pack = active_pack(self.app.root, verify_files=False)
        if not pack or not (pack[1] or {}).get('source_metadata'):
            self.skipTest('dados locais ausentes')
        self.assertTrue(self.app.data_label.cget('text').startswith('Dados de'))

    def test_disabled_button_in_simulation_stays_visible_and_legible(self):
        self.app.set_page('updates')
        self.root.update_idletasks()
        button = self.app.update_button
        self.assertEqual(str(button.cget('state')), 'disabled')
        self.assertTrue(button.winfo_manager())
        self.assertTrue(button.cget('text').strip())
        self.assertGreaterEqual(wcag_ratio(button.cget('disabledforeground'), button.cget('bg')), 4.5)

    def test_disabled_button_while_busy_stays_legible(self):
        from tools.launcher import window
        self.app.updates.value = {'state': 'busy', 'message': 'synthetic'}
        with mock.patch.object(window, 'local_root', return_value=Path(_USER_DIR.name)), \
                mock.patch.object(self.app.data_updates, 'apply_if_idle', return_value=False):
            self.app.demo = False
            try:
                self.refresh()
            finally:
                self.app.demo = True
        button = self.app.update_button
        self.assertEqual(str(button.cget('state')), 'disabled')
        self.assertTrue(button.winfo_manager())
        self.assertGreaterEqual(wcag_ratio(button.cget('disabledforeground'), button.cget('bg')), 4.5)


# --- 7. Mensagens de instalação -------------------------------------------------------------

class InstallMessages(LauncherCase):
    def start_install(self):
        from tools.launcher import window
        threads = []

        class CapturedThread:
            def __init__(self, target=None, **kwargs):
                threads.append(target)

            def start(self):
                pass

        self.app.updates.value = {'state': 'downloaded', 'path': 'synthetic-setup.exe',
                                  'sha256': '0' * 64, 'message': ''}
        self.app.demo = False
        try:
            with mock.patch.object(window.threading, 'Thread', CapturedThread):
                self.app.update_action()
        finally:
            self.app.demo = True
        return threads

    def test_preparing_message_is_shown(self):
        self.start_install()
        self.assertTrue(self.app.updates.snapshot()['message'].strip())

    def test_failure_has_its_own_message_and_is_not_ready(self):
        from tools.launcher import window
        threads = self.start_install()
        preparing = self.app.updates.snapshot()['message']
        self.assertEqual(len(threads), 1)
        with mock.patch.object(window, 'install_after_exit', side_effect=OSError('synthetic')), \
                mock.patch.object(sys, 'frozen', True, create=True):
            threads[0]()
        failure = self.app.updates.snapshot()['message']
        self.assertTrue(failure.strip())
        self.assertNotEqual(failure, preparing)
        self.assertFalse(getattr(self.app, 'install_ready', False))


# --- 8. Caminhos de build na seleção --------------------------------------------------------

class SelectShowsBuildPaths(LauncherCase):
    def test_select_screen_lists_paths_of_own_champion(self):
        self.assertTrue(self.app.draft_view.winfo_manager())
        self.assertTrue(self.app.draft_paths.winfo_manager())
        self.assertIs(self.app.draft_paths.winfo_toplevel(), self.app.window)
        # BuildCard lista os caminhos como chips e expõe os nomes em `.summary`.
        text = self.app.draft_paths.summary
        paths = self.app.data.champion(103)['paths']
        self.assertTrue(paths)
        for path in paths:
            self.assertIn(path, text)

    def test_paths_follow_the_champion_in_focus(self):
        self.app.choose_portrait(11)
        self.root.update_idletasks()
        text = self.app.draft_paths.summary
        paths = self.app.data.champion(11)['paths']
        self.assertTrue(paths)
        for path in paths:
            self.assertIn(path, text)


if __name__ == '__main__':
    unittest.main()
