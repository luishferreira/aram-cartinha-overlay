"""Specification tests: arammayhem build pages with the "Older numbers" note.

Source of the expectations: docs/data/arammayhem.md, section "Páginas de build e números
antigos" (since 16/12/2026 the "Core Builds" and "Other completed items" headings of
/build/<champion>/ may carry "Older numbers: unchanged since at least <date>"; the parser keeps
that date in `older_numbers_since` per group (`core`, `late`); it is a bound, not a sample of the
page's patch) plus the task request (note without a date -> error; no note -> {}; missing
heading -> error; the group is read normally).

The HTML is synthetic, modelled on the public page structure (heading div
"font-semibold mb-3" followed by a list of rows with /items/ links and Pick Rate / Win Rate).
"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'research'))

from html_tree import Tree  # noqa: E402
from normalize_item_source_audit import arammayhem  # noqa: E402


URL = 'https://arammayhem.com/build/annie/'
ORIGIN = 'synthetic-arammayhem-annie.html'
ITEM_MAP = {'lost_chapter': '3802', 'health_potion': '2003', 'boots': '1001',
            'sorcerers_shoes': '3020', 'malignance': '3118', 'liandrys_torment': '6653',
            'rabadons_deathcap': '3089', 'shadowflame': '4645'}
CHAMPION_IDS = {'annie': 'champion:game:1'}

GROUP_ROWS = {
    'Starting Items': [(['lost_chapter', 'health_potion'], '29.59', '51.56')],
    'Boots': [(['sorcerers_shoes'], '80.10', '52.00'), (['boots'], '10.00', '49.00')],
    'Core Builds': [(['malignance', 'liandrys_torment'], '12.34', '55.10'),
                    (['malignance', 'shadowflame'], '8.00', '53.20')],
    'Other completed items': [(['rabadons_deathcap'], '40.00', '58.00'),
                              (['shadowflame'], '20.00', '54.00')],
}


def synthetic_row(items, pick, win):
    anchors = ''.join(f'<a href="/items/{i}/" class="inline-flex" title="{i}">'
                      f'<img src="x.png" alt=""><span class="sr-only">{i}</span></a>' for i in items)
    return ('<div class="flex flex-col gap-2 rounded-md">'
            f'<div class="flex min-w-0 flex-1">{anchors}</div>'
            '<div class="flex shrink-0 items-baseline">'
            f'<span class="text-muted-foreground">Pick Rate <span class="font-data">{pick}%</span></span>'
            f'<span class="text-muted-foreground">Win Rate <span class="font-data">{win}%</span></span>'
            '</div></div>')


def synthetic_page(notes=None, omit=()):
    """notes: {heading label: note text}; omit: heading labels left out of the page."""
    notes = notes or {}
    sections = []
    for label, rows in GROUP_ROWS.items():
        if label in omit:
            continue
        note = (f'<p data-older-numbers class="text-xs">{notes[label]}</p>' if label in notes else '')
        sections.append('<section class="rounded-xl border p-4">'
                        f'<div class="font-semibold mb-3">{label}{note}</div>'
                        '<!-- synthetic -->'
                        '<div class="space-y-2">' + ''.join(synthetic_row(*r) for r in rows) + '</div>'
                        '</section>')
    return ('<html><body><header><span>Patch: 16.24</span><span>Data date 2026-12-15</span></header>'
            + ''.join(sections) + '</body></html>')


NOTE = 'Older numbers: unchanged since at least 2026-08-30.'


def parse(html):
    return arammayhem(Tree(html).root, URL, ORIGIN, ITEM_MAP, CHAMPION_IDS)


class NoteRecordsDatePerGroup(unittest.TestCase):
    def test_core_note_date(self):
        row = parse(synthetic_page({'Core Builds': NOTE}))
        self.assertEqual('2026-08-30', row['older_numbers_since'].get('core'))

    def test_late_note_date(self):
        row = parse(synthetic_page({'Other completed items': NOTE}))
        self.assertEqual('2026-08-30', row['older_numbers_since'].get('late'))

    def test_only_noted_groups_get_a_date(self):
        row = parse(synthetic_page({'Core Builds': NOTE, 'Other completed items': NOTE}))
        self.assertEqual({'core': '2026-08-30', 'late': '2026-08-30'}, row['older_numbers_since'])

    def test_note_in_one_group_does_not_leak_to_other(self):
        row = parse(synthetic_page({'Core Builds': NOTE}))
        self.assertEqual({'core': '2026-08-30'}, row['older_numbers_since'])

    def test_each_group_keeps_its_own_date(self):
        row = parse(synthetic_page({'Core Builds': NOTE,
                                    'Other completed items': 'Older numbers: unchanged since at least 2026-10-01.'}))
        self.assertEqual({'core': '2026-08-30', 'late': '2026-10-01'}, row['older_numbers_since'])


class NotedGroupIsReadNormally(unittest.TestCase):
    def test_groups_identical_with_and_without_note(self):
        plain = parse(synthetic_page())
        noted = parse(synthetic_page({'Core Builds': NOTE, 'Other completed items': NOTE}))
        self.assertEqual(plain['groups'], noted['groups'])

    def test_noted_core_keeps_its_options(self):
        noted = parse(synthetic_page({'Core Builds': NOTE}))
        natives = [[i['native_id'] for i in o['items']] for o in noted['groups']['core']]
        self.assertEqual([['malignance', 'liandrys_torment'], ['malignance', 'shadowflame']], natives)

    def test_noted_late_keeps_its_options(self):
        noted = parse(synthetic_page({'Other completed items': NOTE}))
        natives = [[i['native_id'] for i in o['items']] for o in noted['groups']['late']]
        self.assertEqual([['rabadons_deathcap'], ['shadowflame']], natives)

    def test_note_date_is_not_the_page_date_or_patch(self):
        # Doc: a data do aviso é um limite, não amostra do patch da página.
        row = parse(synthetic_page({'Core Builds': NOTE}))
        self.assertEqual(('16.24', '2026-12-15'), (row['patch'], row['data_date']))


class NoteWithoutDateIsAnError(unittest.TestCase):
    def test_note_without_date_raises(self):
        with self.assertRaises(Exception):
            parse(synthetic_page({'Core Builds': 'Older numbers: unchanged.'}))


class PageWithoutNote(unittest.TestCase):
    def test_no_note_gives_empty_mapping(self):
        self.assertEqual({}, parse(synthetic_page())['older_numbers_since'])

    def test_no_note_reads_all_four_groups(self):
        groups = parse(synthetic_page())['groups']
        self.assertEqual({'starting', 'boots', 'core', 'late'}, set(groups))


class MissingHeadingIsAnError(unittest.TestCase):
    def test_each_missing_heading_raises(self):
        for label in GROUP_ROWS:
            with self.subTest(label=label), self.assertRaises(Exception):
                parse(synthetic_page(omit=(label,)))

    def test_missing_heading_raises_even_with_note_elsewhere(self):
        with self.assertRaises(Exception):
            parse(synthetic_page({'Core Builds': NOTE}, omit=('Other completed items',)))


if __name__ == '__main__':
    unittest.main()
