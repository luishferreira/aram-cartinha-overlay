"""Specification tests for the Keitinha Score (model 1.1.0).

Expectations come from docs/data/keitinha-score.md, docs/architecture-decisions.md
("Keitinha Score — 09/11/2026" and "Keitinha Score 1.1.0 sem o tier do arammayhem — 19/12/2026")
and CLAUDE.md ("Convenções de dados"). Model 1.1.0: three equal inputs (ARAMKit tier, Blitz tier,
OP.GG popularity percentile); the arammayhem rarity tier and the OP.GG tier stay visible only. Every expected
number is computed by hand in a comment; no value was copied from running the code.
All rows below are synthetic.
"""
import copy
import unittest

from tools.recommendation.keitinha_score import calculate, popularity_percentiles, tier_points
from tools.live.compact_overlay import score_text, tiers, comparison_rows


def synthetic_row(source, tier=None, scope="champion", ranking_scope=None, **metrics):
    context = {"ranking_scope": ranking_scope} if ranking_scope else {}
    values = {key: {"value": value} for key, value in metrics.items()}
    if tier is not None:
        values["tier"] = {"value": tier}
    return {"source": source, "scope": scope, "stage": None, "patch": "synthetic",
            "context": context, "metrics": values, "flags": []}


def synthetic_sources(aramkit=None, blitz=None, opgg=None, mayhem=None, **extra):
    sources = {
        "aramkit": synthetic_row("aramkit", aramkit) if aramkit else None,
        "blitz": synthetic_row("blitz", blitz) if blitz else None,
        "opgg": synthetic_row("opgg", opgg) if opgg else None,
        "arammayhem_champion_tier": synthetic_row("arammayhem", mayhem, ranking_scope="rarity") if mayhem else None,
        "aramgg": None, "aramgg_popularity": None, "arammayhem_tier": None, "arammayhem_popularity": None,
    }
    sources.update(extra)
    return sources


def synthetic_popularity(rank, n):
    """Full synthetic population of n distinct ranks; return the normalized entry for `rank`."""
    rankings = {f"augment:game:{900000+i}": {"rank": i, "published_entries": n} for i in range(1, n+1)}
    return popularity_percentiles(rankings)[f"augment:game:{900000+rank}"]


def walk(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key, child
            yield from walk(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from walk(child)


class TierScaleTest(unittest.TestCase):
    """doc §Uma contribuição por fonte: S=90, A=70, B=50, C=30, D=10; + soma 5, − tira 5."""

    def test_letters_map_to_fixed_points(self):
        for letter, points in (("S", 90), ("A", 70), ("B", 50), ("C", 30), ("D", 10)):
            self.assertEqual(tier_points(letter), points, letter)

    def test_subtiers_add_or_remove_five(self):
        self.assertEqual(tier_points("A+"), 75)  # 70+5
        self.assertEqual(tier_points("B-"), 45)  # 50-5
        self.assertEqual(tier_points("S+"), 95)  # 90+5
        self.assertEqual(tier_points("D-"), 5)   # 10-5

    def test_letter_with_spaces_or_lowercase_is_the_same_tier(self):
        # Migrado de test_keitinha_score.py (a doc não fala de caixa/espaços): ' a+ ' = A+ = 70+5
        self.assertEqual(tier_points(" a+ "), 75)

    def test_unknown_letters_are_not_converted(self):
        for tier in ("X", "F", "", None, "AA", 70):
            self.assertIsNone(tier_points(tier), repr(tier))


class PopularityPercentileTest(unittest.TestCase):
    """doc §Popularidade: pontos = 100×(N−posição_média)/(N−1), posição_média = rank+(empatados−1)/2."""

    def test_no_ties_first_is_100_last_is_0(self):
        rankings = {f"c{i}": {"rank": i, "published_entries": 5} for i in range(1, 6)}
        result = popularity_percentiles(rankings)
        # N=5: rank1 100*(4/4)=100; rank2 75; rank3 50; rank4 25; rank5 0
        expected = {"c1": 100, "c2": 75, "c3": 50, "c4": 25, "c5": 0}
        for candidate, points in expected.items():
            self.assertAlmostEqual(result[candidate]["points"], points, places=9)

    def test_ties_share_the_midrank(self):
        # Competitive ranks 1,2,2,4 (N=4). Tied group at rank 2 with 2 entries: midrank 2+(2-1)/2=2.5
        rankings = {"a": {"rank": 1, "published_entries": 4}, "b": {"rank": 2, "published_entries": 4},
                    "c": {"rank": 2, "published_entries": 4}, "d": {"rank": 4, "published_entries": 4}}
        result = popularity_percentiles(rankings)
        self.assertAlmostEqual(result["a"]["points"], 100)        # 100*(4-1)/3
        self.assertAlmostEqual(result["b"]["points"], 50)         # 100*(4-2.5)/3 = 50
        self.assertAlmostEqual(result["c"]["points"], 50)
        self.assertAlmostEqual(result["d"]["points"], 0)          # 100*(4-4)/3

    def test_constant_population_scores_50(self):
        rankings = {f"c{i}": {"rank": 1, "published_entries": 3} for i in range(3)}
        result = popularity_percentiles(rankings)
        for candidate in rankings:
            self.assertAlmostEqual(result[candidate]["points"], 50)

    def test_single_entry_scores_50(self):
        result = popularity_percentiles({"only": {"rank": 1, "published_entries": 1}})
        self.assertAlmostEqual(result["only"]["points"], 50)

    def test_doc_example_rank_32_of_195(self):
        # 100*(195-32)/194 = 16300/194 = 84.020618...
        self.assertAlmostEqual(synthetic_popularity(32, 195)["points"], 16300/194, places=9)
        self.assertAlmostEqual(synthetic_popularity(32, 195)["points"], 84.0206, places=4)

    def test_incomplete_population_is_not_rescaled_as_complete(self):
        # Published population is 4, but only 2 entries arrived (ranks 1 and 4).
        # Rescaling as if complete (N=2) would give 100 and 0; that is forbidden.
        rankings = {"a": {"rank": 1, "published_entries": 4}, "d": {"rank": 4, "published_entries": 4}}
        result = popularity_percentiles(rankings)
        self.assertNotAlmostEqual((result.get("d") or {}).get("points", -1), 0)
        self.assertNotEqual((result.get("a") or {}).get("published_entries"), 2)

    def test_inconsistent_rank_is_not_rescaled(self):
        # Ranks 1..5 de N=5; um rank fora de 1..N ou não numérico torna a população inconsistente.
        for bad in (0, 6, None, float("nan"), True):
            rankings = {f"c{i}": {"rank": i, "published_entries": 5} for i in range(1, 6)}
            rankings["c1"]["rank"] = bad
            with self.subTest(rank=bad):
                self.assertEqual(popularity_percentiles(rankings), {})


class EqualWeightsTest(unittest.TestCase):
    """doc §Uma contribuição por fonte / §Média: 1/3 cada com 3 fontes; média simples das presentes."""

    def test_three_sources_have_equal_weight(self):
        pop = synthetic_popularity(32, 195)
        score = calculate(synthetic_sources("A", "S"), pop)
        # (70 + 90 + 84.020618) / 3 = 244.020618/3 = 81.340206
        self.assertAlmostEqual(score["value"], (70+90+16300/194)/3, places=9)
        self.assertEqual(score["available_sources"], 3)

    def test_doc_example_tristana(self):
        # ARAMKit A=70, Blitz S=90, OP.GG #32/195=84.020618, sem tier Mayhem -> 244.020618/3 = 81.340206
        score = calculate(synthetic_sources("A", "S"), synthetic_popularity(32, 195))
        self.assertAlmostEqual(score["value"], 81.3402, places=4)
        self.assertEqual(score["available_sources"], 3)

    def test_swapping_sources_does_not_change_score(self):
        # Pesos iguais: A no ARAMKit + S no Blitz = S no ARAMKit + A no Blitz = 80
        first = calculate(synthetic_sources("A", "S"))["value"]
        second = calculate(synthetic_sources("S", "A"))["value"]
        self.assertAlmostEqual(first, 80)
        self.assertAlmostEqual(second, 80)

    def test_components_record_equal_weights(self):
        # 3 entradas válidas (Mayhem C presente, mas fora da nota) -> 1/3 cada
        score = calculate(synthetic_sources("A", "S", mayhem="C"), synthetic_popularity(1, 3))
        weights = [c["weight"] for c in score["components"]]
        self.assertEqual(len(weights), 3)
        for weight in weights:
            self.assertAlmostEqual(weight, 1/3)

    def test_model_version_and_expected_sources(self):
        # doc título "modelo 1.1.0"; tabela com 3 entradas
        score = calculate(synthetic_sources("A", "S"), synthetic_popularity(32, 195))
        self.assertEqual(score["model_version"], "1.1.0")
        self.assertEqual(score["expected_sources"], 3)


class OpggTierExcludedTest(unittest.TestCase):
    """doc: o tier OP.GG continua visível, mas não participa da nota; OP.GG entra só pela popularidade."""

    def test_opgg_tier_does_not_change_value(self):
        # Só ARAMKit B=50 e Blitz D=10 contam -> 30, com ou sem tier OP.GG S
        without = calculate(synthetic_sources("B", "D"))
        with_tier = calculate(synthetic_sources("B", "D", opgg="S"))
        self.assertAlmostEqual(without["value"], 30)
        self.assertAlmostEqual(with_tier["value"], 30)
        self.assertEqual(with_tier["available_sources"], 2)

    def test_opgg_tier_alone_is_still_undefined(self):
        score = calculate(synthetic_sources(opgg="S"))
        self.assertIsNone(score["value"])
        self.assertEqual(score["available_sources"], 0)

    def test_opgg_contributes_once_via_popularity(self):
        # Tier OP.GG S + popularidade 50 (rank 2/3): só a popularidade entra -> 1 fonte, valor 50
        score = calculate(synthetic_sources(opgg="S"), synthetic_popularity(2, 3))
        self.assertAlmostEqual(score["value"], 50)
        self.assertEqual(score["available_sources"], 1)
        opgg = [c for c in score["components"] if c["source"] == "opgg"]
        self.assertEqual(len(opgg), 1)
        self.assertNotEqual(opgg[0].get("indicator"), "tier")

    def test_opgg_tier_remains_visible_in_compact_tiers(self):
        # doc §Runtime: o compacto preserva os quatro tiers originais
        card = {"sources": synthetic_sources("A", "S", opgg="B", mayhem="C")}
        self.assertEqual(tiers(card), ("A", "S", "B", "C"))


class AbsenceRedistributesWeightTest(unittest.TestCase):
    """doc §Média e cobertura: ausência não é zero; pesos passam a 1/N; sem entradas -> —."""

    def test_absent_source_redistributes_weight(self):
        # Só ARAMKit C=30 e Blitz A=70 (popularidade ausente) -> 1/2 cada -> 50
        score = calculate(synthetic_sources("C", "A"))
        self.assertAlmostEqual(score["value"], 50)
        self.assertEqual(score["available_sources"], 2)
        for component in score["components"]:
            self.assertAlmostEqual(component["weight"], 0.5)

    def test_single_source_has_full_weight(self):
        score = calculate(synthetic_sources(blitz="D"))
        self.assertAlmostEqual(score["value"], 10)
        self.assertEqual(score["available_sources"], 1)
        self.assertAlmostEqual(score["components"][0]["weight"], 1.0)

    def test_no_source_is_undefined_not_zero(self):
        score = calculate(synthetic_sources())
        self.assertIsNone(score["value"])
        self.assertEqual(score["available_sources"], 0)

    def test_unknown_letter_is_absence_not_zero(self):
        # ARAMKit "X" desconhecido -> ausente; Blitz A=70 sozinho -> 70 (não (0+70)/2=35)
        score = calculate(synthetic_sources("X", "A"))
        self.assertAlmostEqual(score["value"], 70)
        self.assertEqual(score["available_sources"], 1)

    def test_observed_zero_popularity_still_counts(self):
        # Último de 3 -> popularidade 0; com ARAMKit A=70 -> (70+0)/2 = 35
        score = calculate(synthetic_sources("A"), synthetic_popularity(3, 3))
        self.assertAlmostEqual(score["value"], 35)
        self.assertEqual(score["available_sources"], 2)

    def test_invalid_popularity_points_are_absence(self):
        # Pontos fora de 0..100 ou não numéricos não contam: só ARAMKit A=70 -> 70, 1 fonte
        for bad in (float("nan"), float("inf"), -1, 101, True):
            with self.subTest(points=bad):
                score = calculate(synthetic_sources("A"), {"points": bad})
                self.assertAlmostEqual(score["value"], 70)
                self.assertEqual(score["available_sources"], 1)

    def test_missing_popularity_is_absence(self):
        # Sem popularidade: só ARAMKit A=70 -> 70
        score = calculate(synthetic_sources("A"), None)
        self.assertAlmostEqual(score["value"], 70)
        self.assertEqual(score["available_sources"], 1)


class ScopeIsolationTest(unittest.TestCase):
    """CLAUDE.md: nunca somar escopos distintos; doc §Validação: exclusão de fallbacks globais."""

    def test_global_mayhem_tier_is_not_a_champion_tier(self):
        # Tier Mayhem global S não substitui o tier por raridade ausente: só ARAMKit B=50
        sources = synthetic_sources("B", arammayhem_tier=synthetic_row("arammayhem", "S", scope="global"))
        score = calculate(sources)
        self.assertAlmostEqual(score["value"], 50)
        self.assertEqual(score["available_sources"], 1)

    def test_mayhem_champion_tier_requires_rarity_scope(self):
        # Linha de campeão sem ranking_scope=rarity não é o "tier do campeão por raridade"
        sources = synthetic_sources("B", arammayhem_champion_tier=synthetic_row("arammayhem", "S"))
        score = calculate(sources)
        self.assertAlmostEqual(score["value"], 50)
        self.assertEqual(score["available_sources"], 1)

    def test_global_rows_of_scored_sources_are_ignored(self):
        sources = synthetic_sources(aramkit=None, blitz=None)
        sources["aramkit"] = synthetic_row("aramkit", "S", scope="global")
        sources["blitz"] = synthetic_row("blitz", "S", scope="global")
        score = calculate(sources)
        self.assertIsNone(score["value"])
        self.assertEqual(score["available_sources"], 0)

    def test_non_score_inputs_do_not_enter(self):
        # WR, amostras, ARAMGG e popularidade Mayhem global não entram: continua (70+90)/2 = 80
        sources = synthetic_sources("A", "S",
                                    aramgg=synthetic_row("aramgg", "S", win_rate=0.9, sample_count=999),
                                    aramgg_popularity=synthetic_row("aramgg", "S", popular_raw=1),
                                    arammayhem_popularity=synthetic_row("arammayhem", scope="global", popularity_rank=1))
        sources["aramkit"]["metrics"]["win_rate"] = {"value": 0.99}
        sources["aramkit"]["metrics"]["sample_count"] = {"value": 5}
        score = calculate(sources)
        self.assertAlmostEqual(score["value"], 80)
        self.assertEqual(score["available_sources"], 2)
        self.assertEqual({c["source"] for c in score["components"]}, {"aramkit", "blitz"})

    def test_components_follow_the_doc_source_order(self):
        # Ordem da tabela da doc (1.1.0): ARAMKit, Blitz, OP.GG
        score = calculate(synthetic_sources("A", "S", mayhem="B"), synthetic_popularity(1, 2))
        self.assertEqual([c["source"] for c in score["components"]], ["aramkit", "blitz", "opgg"])

    def test_inputs_are_not_mutated(self):
        sources = synthetic_sources("A", "S", opgg="B", mayhem="C")
        popularity = synthetic_popularity(2, 3)
        before = copy.deepcopy((sources, popularity))
        calculate(sources, popularity)
        self.assertEqual((sources, popularity), before)

    def test_one_component_per_source(self):
        score = calculate(synthetic_sources("A", "S", opgg="A", mayhem="B"), synthetic_popularity(1, 2))
        sources = [c["source"] for c in score["components"]]
        self.assertEqual(len(sources), len(set(sources)))
        self.assertEqual(len(sources), 3)


class MayhemTierExcludedTest(unittest.TestCase):
    """Modelo 1.1.0 (doc §Uma contribuição por fonte; architecture-decisions 19/12/2026): o tier do
    arammayhem por raridade sai da nota, mas continua visível como evidência."""

    def test_valid_rarity_tier_does_not_change_value(self):
        # ARAMKit A=70, Blitz S=90, pop #32/195=84.020618 -> 81.340206 com ou sem Mayhem D (=10)
        pop = synthetic_popularity(32, 195)
        without = calculate(synthetic_sources("A", "S"), pop)
        for letter in ("S+", "D"):
            with self.subTest(mayhem=letter):
                with_tier = calculate(synthetic_sources("A", "S", mayhem=letter), pop)
                self.assertAlmostEqual(with_tier["value"], without["value"], places=9)
                self.assertAlmostEqual(with_tier["value"], (70+90+16300/194)/3, places=9)
                self.assertEqual(with_tier["available_sources"], 3)

    def test_rarity_tier_is_not_a_component(self):
        score = calculate(synthetic_sources("A", "S", mayhem="S"), synthetic_popularity(1, 2))
        self.assertNotIn("arammayhem", {c["source"] for c in score["components"]})

    def test_rarity_tier_alone_is_undefined(self):
        # Só Mayhem S -> nenhuma entrada da nota -> indefinido, não 90
        score = calculate(synthetic_sources(mayhem="S"))
        self.assertIsNone(score["value"])
        self.assertEqual(score["available_sources"], 0)

    def test_rarity_tier_does_not_count_in_coverage(self):
        # ARAMKit A + Mayhem S, sem Blitz e sem pop -> 1/3, valor 70 (não (70+90)/2=80)
        score = calculate(synthetic_sources("A", mayhem="S"))
        self.assertAlmostEqual(score["value"], 70)
        self.assertEqual(score["available_sources"], 1)

    def test_rarity_tier_stays_visible_as_evidence(self):
        # doc: "O tier continua visível como evidência"; compacto preserva os quatro tiers
        sources = synthetic_sources("A", "S", opgg="B", mayhem="C")
        card = {"sources": sources, "keitinha_score": calculate(sources, synthetic_popularity(32, 195))}
        self.assertEqual(tiers(card), ("A", "S", "B", "C"))
        rows = dict(comparison_rows([card]))
        tier_am = next(values for label, values in rows.items() if label.startswith("Tier · ARAM Mayhem"))
        self.assertEqual(tier_am, ["C"])


class RawEvidenceAuditTest(unittest.TestCase):
    """doc §Runtime, cache e auditoria: versão, nota sem arredondamento, fontes, pontos, pesos, normalização."""

    def setUp(self):
        self.pop = synthetic_popularity(32, 195)
        self.score = calculate(synthetic_sources("A", "S"), self.pop)

    def test_value_is_not_visually_rounded(self):
        # 244.020618.../3 = 81.34020618... (não 81.3)
        self.assertAlmostEqual(self.score["value"], (70+90+16300/194)/3, places=9)

    def test_components_keep_raw_tier_and_points(self):
        by_source = {c["source"]: c for c in self.score["components"]}
        self.assertEqual(by_source["aramkit"]["raw_value"], "A")
        self.assertEqual(by_source["aramkit"]["points"], 70)
        self.assertEqual(by_source["blitz"]["raw_value"], "S")
        self.assertEqual(by_source["blitz"]["points"], 90)

    def test_popularity_normalization_is_recorded(self):
        opgg = next(c for c in self.score["components"] if c["source"] == "opgg")
        self.assertAlmostEqual(opgg["points"], 16300/194, places=9)
        normalization = opgg["normalization"]
        self.assertEqual(normalization["rank"], 32)
        self.assertEqual(normalization["published_entries"], 195)

    def test_score_and_points_stay_between_0_and_100(self):
        for key, value in walk(self.score):
            if key == "points" and isinstance(value, (int, float)):
                self.assertTrue(0 <= value <= 100)
        self.assertTrue(0 <= self.score["value"] <= 100)


class CompactScoreTextTest(unittest.TestCase):
    """CLAUDE.md/doc: vírgula decimal ("81,3"), "—" quando indefinido, cobertura "x/3 fontes"."""

    def card(self, sources, popularity=None):
        return {"sources": sources, "keitinha_score": calculate(sources, popularity)}

    def test_score_uses_decimal_comma(self):
        card = self.card(synthetic_sources("A", "S"), synthetic_popularity(32, 195))
        self.assertEqual(score_text(card), "81,3")

    def test_undefined_score_shows_dash(self):
        self.assertEqual(score_text(self.card(synthetic_sources())), "—")

    def test_missing_or_error_card_shows_dash(self):
        self.assertEqual(score_text(None), "—")
        self.assertEqual(score_text({"error": "synthetic"}), "—")

    def test_observed_zero_is_shown_not_dash(self):
        # Só popularidade 0 (último de 2) -> 0, que é valor observado, não ausência
        text = score_text(self.card(synthetic_sources(), synthetic_popularity(2, 2)))
        self.assertNotEqual(text, "—")
        self.assertTrue(text.startswith("0"))

    def test_coverage_is_shown_in_comparison(self):
        card = self.card(synthetic_sources("A", "S"), synthetic_popularity(32, 195))
        text = score_text(card, coverage=True)
        self.assertTrue(text.startswith("81,3"))
        self.assertIn("3/3 fontes", text)

    def test_partial_coverage_doc_example_two_of_three(self):
        # doc §Média e cobertura: "2/3 fontes". ARAMKit A=70 + pop #32/195 -> (70+84.020618)/2 = 77.01 -> "77,0"
        card = self.card(synthetic_sources("A"), synthetic_popularity(32, 195))
        text = score_text(card, coverage=True)
        self.assertTrue(text.startswith("77,0"))
        self.assertIn("2/3 fontes", text)

    def test_mayhem_tier_does_not_raise_coverage(self):
        # Mayhem S presente não vira 4ª fonte nem conta na cobertura: ARAMKit+Blitz+pop -> 3/3
        card = self.card(synthetic_sources("A", "S", mayhem="S"), synthetic_popularity(32, 195))
        self.assertIn("3/3 fontes", score_text(card, coverage=True))

    def test_comparison_keeps_score_and_original_tiers(self):
        card = self.card(synthetic_sources("A", "S", opgg="B"), synthetic_popularity(32, 195))
        card["opgg_popularity"] = {"rank": 32, "published_entries": 195}
        rows = dict(comparison_rows([card]))
        score_row = next(values for label, values in rows.items() if "Keitinha" in label)
        self.assertIn("81,3", score_row[0])
        self.assertIn("3/3 fontes", score_row[0])
        # Chaves únicas "Grupo · Fonte" (contrato do redesenho do overlay).
        self.assertEqual(rows["Tier · ARAMKit"], ["A"])
        self.assertEqual(rows["Tier · Blitz"], ["S"])
        self.assertEqual(rows["Tier · OP.GG"], ["B"])
        tier_am = next(values for label, values in rows.items() if label.startswith("Tier · ARAM Mayhem"))
        self.assertEqual(tier_am, ["—"])
        pick = next(values for label, values in rows.items() if label.startswith("Popularidade · Pick OP.GG"))
        self.assertEqual(pick, ["#32/195"])


if __name__ == "__main__":
    unittest.main()
