import unittest

from tools.live.compact_overlay import tiers, combo_summary, comparison_rows,score_text,observation_sections
from tools.live.source_cards import SourceReader
from tests.reference_data import historical_reader


class CompactPresentationTests(unittest.TestCase):
    def setUp(self):
        self.reader = historical_reader()

    def tearDown(self):
        self.reader.close()

    def test_tiers_use_champion_evidence_and_never_fall_back_to_global(self):
        card = self.reader.read(11, 3086, [2141])
        self.assertEqual(tiers(card), ("A", "S", "A", "—"))
        self.assertIsNotNone(card["sources"]["arammayhem_tier"])
        self.assertEqual(tiers(self.reader.read(None, 3086)), ("—",)*4)

    def test_compact_par_summary_refers_to_selected_card_and_has_no_wr(self):
        summary = combo_summary(self.reader.read(11, 3086, [2141]))
        # Novo contrato (chip, texto, tom): par ARAMKit completo -> "par AK", "Completo com …", ok.
        self.assertEqual(summary[0], "par AK")
        self.assertTrue(summary[1].startswith("Completo com "))
        self.assertIn("Ultra-Hidra", summary[1])
        self.assertEqual(summary[2], "ok")
        self.assertNotIn("WR", " ".join(summary))

    def test_comparison_keeps_incomplete_trio_separate_from_wr(self):
        card = self.reader.read(11, 1058, [1029])
        summary = combo_summary(card)
        # Trio ARAMGG incompleto -> "trio GG", "Falta …", warn; nunca WR na faixa.
        self.assertEqual(summary[0], "trio GG")
        self.assertTrue(summary[1].startswith("Falta "))
        self.assertIn("Recursão", summary[1])
        self.assertEqual(summary[2], "warn")
        self.assertNotIn("WR", " ".join(summary))
        self.assertNotIn("%", " ".join(summary))
        rows = comparison_rows([card, None, self.reader.read(None, 1058)])
        self.assertEqual(rows[-1][1], ["Incompleto", "—", "—"])
        self.assertEqual(len(rows), 10)
        self.assertNotIn("índice", str(rows))
        self.assertNotIn("jogos", str(rows))
        self.assertNotIn("CN", str(rows))

    def test_score_is_a_separate_number_with_coverage_not_a_percentage(self):
        card=self.reader.read(18,3078)
        value=card['keitinha_score']['value']
        self.assertEqual(score_text(card),f'{value:.1f}'.replace('.',','))
        self.assertNotIn('%',score_text(card))
        self.assertIn('/3 fontes',comparison_rows([card,None,None])[0][1][0])  # modelo 1.1.0: 3 entradas
        self.assertEqual(score_text(self.reader.read(None,3078)),'—')
        self.assertEqual(score_text({'error':'unavailable'}),'—')

    def test_no_contextual_data_does_not_create_a_recommendation(self):
        self.assertIsNone(combo_summary(None))
        self.assertIsNone(combo_summary({"error": "unavailable"}))
        self.assertIsNone(combo_summary(self.reader.read(None, 1058)))
        self.assertEqual(tiers({"error": "unavailable"}), ("—",)*4)

    def test_editorial_summary_keeps_source_wording_without_invented_requirements(self):
        card = self.reader.read(11, 1015, [2141])
        summary = combo_summary(card)
        # Nota editorial -> chip "nota AM", texto literal da fonte, tom info.
        self.assertEqual(summary[0], "nota AM")
        self.assertEqual(summary[1], card["editorial"]["text"])
        self.assertEqual(summary[2], "info")
        self.assertFalse(summary[1].startswith("Falta"))

    def test_expanded_observations_include_every_full_editorial_and_combo(self):
        # Notas: cada nota editorial tem seção própria; pares/trios incompletos da mesma fonte,
        # tamanho e cartas escolhidas são agrupados, mas nenhum nome some.
        card = self.reader.read(11, 1058, [1029])
        evidence = card['combo_evidence']
        sections = observation_sections(card)
        notes = [body for heading, body in sections if heading == 'Nota editorial · ARAM Mayhem (EN)']
        self.assertEqual(len(notes), len(evidence['editorial']))
        for note, body in zip(evidence['editorial'], notes):
            self.assertIn(note['text'], body)
            for name in note['other_names']:
                self.assertIn(name, body)
        combos = [(heading, body) for heading, body in sections if heading != 'Nota editorial · ARAM Mayhem (EN)']
        everything = '\n'.join(body for _, body in combos)
        for combo in evidence['observed']:
            for name in combo['member_names']+combo['missing_names']:
                self.assertIn(name, everything)
        for heading, body in combos:
            if 'incompleto' in heading:
                self.assertNotIn('WR', body)
            else:
                self.assertIn('WR observado', body)
        self.assertTrue(any('incompleto' in heading for heading, _ in combos))


if __name__ == "__main__":
    unittest.main()
