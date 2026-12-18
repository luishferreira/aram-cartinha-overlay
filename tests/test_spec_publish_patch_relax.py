"""Specification tests: daily data publication relaxes a source's row drop only on a new patch.

Sources of the expectations:
- docs/data/patch-workflow.md, "Publicar e recuperar", paragraph "Publicação diária dos dados":
  a row drop above 10% of one source fails; when that source's own patch label advances in the
  same numbering (16.23 -> 16.24, or season turn 16 -> 17) the drop is expected and the check
  records `relaxed`; it still fails if the source keeps less than 25% of the published rows;
  an unknown label never relaxes; 16.xx and 26.xx are never compared as a sequence.
- docs/arena/design.md, gate "Patch novo": the Arena gate relaxes only if the patch advanced in
  the same numbering (same major, or the next one).

Every summary here is synthetic and built in memory in the shape returned by each module's
summary(); nothing touches the network, GitHub or local data.
"""
import copy
import json
import unittest

from tools.arena import publish as arena_publish
from tools.release import publish_data


# ------------------------------------------------------------------------------------------
# Mayhem (tools/release/publish_data.py)
# ------------------------------------------------------------------------------------------

def synthetic_mayhem_summary(created_at, rows, patches):
    """Synthetic summary in the format of publish_data.summary(): `patches` holds the newest
    `major.minor` of each source as a tuple, or None when unknown."""
    champions = [str(i) for i in range(1, 21)]
    sets = {c: 2 for c in champions}
    augments = [f'augment:game:{1000+i}' for i in range(20)]
    return {'generation': 'synthetic-'+created_at[:10], 'version': 'overlay-data-pack-5',
            'created_at': created_at, 'champions': list(champions),
            'launcher_champions': list(champions), 'sets': dict(sets), 'set_total': sum(sets.values()),
            'augments_ptbr': list(augments), 'augments_enus': list(augments),
            'source_rows': dict(rows),
            'freshness': {'aramkit': '20261210', 'blitz': '20261210', 'opgg': '20261210'},
            'patches': dict(patches), 'excluded': {}, 'stale': {}}


class MayhemCase(unittest.TestCase):
    def setUp(self):
        rows = {'aramkit': 1000, 'blitz': 1000, 'opgg': 1000}
        patches = {'aramkit': (16, 23), 'blitz': (16, 23), 'opgg': None}
        self.previous = synthetic_mayhem_summary('2026-12-15T03:00:00+00:00', rows, patches)
        self.candidate = copy.deepcopy(self.previous)
        self.candidate['generation'] = 'synthetic-candidate'
        self.candidate['created_at'] = '2026-12-16T03:00:00+00:00'

    def run_gates(self):
        return publish_data.gates(self.candidate, self.previous)

    def named(self, checks, name):
        found = [c for c in checks if c['check'] == name]
        self.assertEqual(1, len(found), f'{name} ausente/duplicado em {checks}')
        return found[0]

    def set_patch(self, old, new, source='aramkit'):
        self.previous['patches'][source] = old
        self.candidate['patches'][source] = new


class MayhemBaseline(MayhemCase):
    def test_identical_newer_candidate_passes(self):
        # Pré-condição: sem mudança nenhuma, todos os checks passam.
        checks = self.run_gates()
        self.assertTrue(all(c['ok'] for c in checks), checks)


class MayhemDropRelaxedWhenSourcePatchAdvances(MayhemCase):
    def assert_relaxed(self, old, new, after=700):
        self.set_patch(old, new)
        self.candidate['source_rows']['aramkit'] = after   # 30% de queda (> 10%)
        checks = self.run_gates()
        rows = self.named(checks, 'source_rows:aramkit')
        self.assertTrue(rows['ok'], rows)
        self.assertIn('relaxed', json.dumps(rows['detail']))
        self.assertTrue(all(c['ok'] for c in checks), checks)

    def test_minor_advance_relaxes(self):
        self.assert_relaxed((16, 23), (16, 24))

    def test_season_turn_relaxes(self):
        self.assert_relaxed((16, 24), (17, 1))

    def test_season_turn_to_any_minor_relaxes(self):
        # Doc: "virada de temporada 16 -> 17" (16.x -> 17.y).
        self.assert_relaxed((16, 20), (17, 5))

    def test_minor_skip_in_same_major_relaxes(self):
        # 16.22 -> 16.24: mesmo major, minor maior -> mesma numeração.
        self.assert_relaxed((16, 22), (16, 24))

    def test_real_aramkit_case_from_doc(self):
        # Doc: ARAMKit 35.744 -> 27.122 linhas em 16/12 (24,1% de queda) com patch novo.
        self.previous['source_rows']['aramkit'] = 35744
        self.assert_relaxed((16, 23), (16, 24), after=27122)


class MayhemFloorOfTwentyFivePercent(MayhemCase):
    def setUp(self):
        super().setUp()
        self.set_patch((16, 23), (16, 24))

    def test_below_quarter_still_fails(self):
        self.candidate['source_rows']['aramkit'] = 249   # 24,9% de 1000
        self.assertFalse(self.named(self.run_gates(), 'source_rows:aramkit')['ok'])

    def test_exactly_quarter_passes(self):
        self.candidate['source_rows']['aramkit'] = 250   # 25% de 1000: "menos de 25%" não se aplica
        self.assertTrue(self.named(self.run_gates(), 'source_rows:aramkit')['ok'])

    def test_exactly_quarter_passes_small_count(self):
        self.previous['source_rows']['aramkit'] = 100
        self.candidate['source_rows']['aramkit'] = 25    # 25% de 100
        self.assertTrue(self.named(self.run_gates(), 'source_rows:aramkit')['ok'])

    def test_just_below_quarter_small_count_fails(self):
        self.previous['source_rows']['aramkit'] = 100
        self.candidate['source_rows']['aramkit'] = 24    # 24% de 100
        self.assertFalse(self.named(self.run_gates(), 'source_rows:aramkit')['ok'])

    def test_floor_also_on_season_turn(self):
        self.set_patch((16, 24), (17, 1))
        self.candidate['source_rows']['aramkit'] = 100   # 10% de 1000
        self.assertFalse(self.named(self.run_gates(), 'source_rows:aramkit')['ok'])


class MayhemNoRelaxWithoutSameNumberingAdvance(MayhemCase):
    """Queda de 30% (700/1000) barra quando não há avanço de patch na mesma numeração."""

    def assert_blocked(self, old, new):
        self.set_patch(old, new)
        self.candidate['source_rows']['aramkit'] = 700
        rows = self.named(self.run_gates(), 'source_rows:aramkit')
        self.assertFalse(rows['ok'], rows)

    def test_unknown_published_label(self):
        self.assert_blocked(None, (16, 24))

    def test_unknown_candidate_label(self):
        self.assert_blocked((16, 23), None)

    def test_unknown_both_labels(self):
        self.assert_blocked(None, None)

    def test_same_patch(self):
        self.assert_blocked((16, 23), (16, 23))

    def test_patch_going_back(self):
        self.assert_blocked((16, 24), (16, 23))

    def test_season_going_back(self):
        self.assert_blocked((17, 1), (16, 24))

    def test_jump_16_to_26_is_not_a_sequence(self):
        self.assert_blocked((16, 24), (26, 1))

    def test_jump_26_to_16_is_not_a_sequence(self):
        self.assert_blocked((26, 1), (16, 24))

    def test_opgg_without_label_never_relaxes(self):
        # Doc: OP.GG não tem rótulo de patch das estatísticas no manifesto -> nunca relaxa.
        self.candidate['source_rows']['opgg'] = 700
        self.assertFalse(self.named(self.run_gates(), 'source_rows:opgg')['ok'])


class MayhemNormalDropWithinTenPercent(MayhemCase):
    def test_exactly_ten_percent_passes_without_relaxed(self):
        self.candidate['source_rows']['aramkit'] = 900   # 10% de 1000: não é "mais de 10%"
        rows = self.named(self.run_gates(), 'source_rows:aramkit')
        self.assertTrue(rows['ok'], rows)
        self.assertNotIn('relaxed', json.dumps(rows['detail']))

    def test_just_above_ten_percent_fails(self):
        self.candidate['source_rows']['aramkit'] = 899   # 10,1%
        self.assertFalse(self.named(self.run_gates(), 'source_rows:aramkit')['ok'])


class MayhemRelaxationIsPerSource(MayhemCase):
    def test_other_source_drop_still_fails(self):
        self.set_patch((16, 23), (16, 24), 'aramkit')    # só ARAMKit avança
        self.candidate['source_rows']['blitz'] = 700     # Blitz cai 30% no mesmo 16.23
        self.assertFalse(self.named(self.run_gates(), 'source_rows:blitz')['ok'])

    def test_other_source_check_not_marked_relaxed(self):
        self.set_patch((16, 23), (16, 24), 'aramkit')
        self.candidate['source_rows']['aramkit'] = 700
        blitz = self.named(self.run_gates(), 'source_rows:blitz')
        self.assertTrue(blitz['ok'], blitz)
        self.assertNotIn('relaxed', json.dumps(blitz['detail']))


# ------------------------------------------------------------------------------------------
# Arena (tools/arena/publish.py)
# ------------------------------------------------------------------------------------------

SYNTHETIC_PATCH_SAMPLE = {'synthetic': True}


def synthetic_arena_summary(created_at, patch_by_source):
    """Synthetic summary in the format of arena publish.summary() (schema 1, no items)."""
    sources = ('opgg', 'blitz', 'arenasweats')
    return {'generation': 'synthetic-'+created_at[:10], 'created_at': created_at, 'schema': 1,
            'content': 'synthetic-'+created_at, 'rows': {s: 100 for s in sources},
            'champions': {s: [f'champion:game:{i}' for i in range(1, 11)] for s in sources},
            'augments': [f'arena-augment:game:{i}' for i in range(1, 21)],
            'patches': {s: ({patch_by_source[s]: SYNTHETIC_PATCH_SAMPLE} if patch_by_source.get(s) else {})
                        for s in sources},
            'items': None}


class ArenaCase(unittest.TestCase):
    def build(self, old, new):
        base = {'opgg': '16.23', 'blitz': '16.23', 'arenasweats': '16.23'}
        self.previous = synthetic_arena_summary('2026-12-15T10:00:00+00:00', {**base, 'opgg': old})
        self.candidate = synthetic_arena_summary('2026-12-16T10:00:00+00:00', {**base, 'opgg': new})

    def named(self, checks, name):
        found = [c for c in checks if c['check'] == name]
        self.assertEqual(1, len(found), f'{name} ausente/duplicado em {checks}')
        return found[0]

    def rows_check(self, old, new, after=40):
        self.build(old, new)
        self.candidate['rows']['opgg'] = after   # 60% de queda
        return self.named(arena_publish.gates(self.candidate, self.previous), 'source_rows:opgg')

    def champions_check(self, old, new):
        self.build(old, new)
        self.candidate['champions']['opgg'] = self.previous['champions']['opgg'][1:]
        return self.named(arena_publish.gates(self.candidate, self.previous), 'no_champion_lost:opgg')


class ArenaBaseline(ArenaCase):
    def test_identical_newer_candidate_passes(self):
        self.build('16.23', '16.23')
        checks = arena_publish.gates(self.candidate, self.previous)
        self.assertTrue(all(c['ok'] for c in checks), checks)


class ArenaRelaxesOnSameNumberingAdvance(ArenaCase):
    def test_minor_advance_relaxes_rows(self):
        check = self.rows_check('16.23', '16.24')
        self.assertTrue(check['ok'], check)
        self.assertIn('relaxed', json.dumps(check['detail']))

    def test_season_turn_relaxes_rows(self):
        check = self.rows_check('16.24', '17.1')
        self.assertTrue(check['ok'], check)
        self.assertIn('relaxed', json.dumps(check['detail']))

    def test_minor_advance_relaxes_champion_loss(self):
        check = self.champions_check('16.23', '16.24')
        self.assertTrue(check['ok'], check)
        self.assertIn('relaxed', json.dumps(check['detail']))


class ArenaJumpBetweenNumberingsDoesNotRelax(ArenaCase):
    def test_16_to_26_rows_drop_fails(self):
        self.assertFalse(self.rows_check('16.24', '26.1')['ok'])

    def test_16_to_26_champion_loss_fails(self):
        self.assertFalse(self.champions_check('16.24', '26.1')['ok'])

    def test_same_patch_rows_drop_fails(self):
        self.assertFalse(self.rows_check('16.24', '16.24')['ok'])


if __name__ == '__main__':
    unittest.main()
