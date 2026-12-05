"""Unit tests for alloy_lexer (M1) covering TRAP-45 character-level offset alignment."""

from __future__ import annotations

import unittest

from steel_grade_query.alloy_lexer import AlloyLexerService, TokenKind


class TestAlloyLexer(unittest.TestCase):
    """Verify mixed-script steel query tokenization and exact Unicode offset mapping."""

    def setUp(self) -> None:
        self.service = AlloyLexerService()

    def test_trap45_fullwidth_and_symbol_exact_char_offsets(self) -> None:
        """TRAP-45: Full-width chars, <=, +-, and CJK symbols must preserve raw[start:end] == raw_text."""
        raw = "　桥梁用钢　Ｑ３５５Ｄ　δ＝１６±０．５ｍｍ　Ｃ≤０．２０％　－２０℃冲击≥３４Ｊ　"
        result = self.service.analyze(raw)

        self.assertTrue(result.has_fullwidth)
        self.assertIn("Q355D", result.grade_mentions)
        self.assertEqual(result.governing_thickness_mm(), 16.5)
        self.assertEqual(result.governing_impact_temp_c(), -20.0)
        self.assertEqual(result.governing_impact_joules(), 34.0)
        self.assertGreaterEqual(len(result.tokens), 5)

        for tok in result.tokens:
            self.assertEqual(raw[tok.start : tok.end], tok.raw_text)

    def test_trap45_zero_width_characters_do_not_shift_offsets(self) -> None:
        """TRAP-45: Embedded zero-width spaces must never drift downstream token offsets."""
        raw = "现货\u200b\u200b低合金\u200c Q355B \ufeffδ=12mm C≤0.18%"
        result = self.service.analyze(raw)

        self.assertTrue(result.has_zero_width)
        self.assertEqual(result.grade_mentions, ("Q355B",))
        grade_tok = self.service.find_token_by_normalized(result, "Q355B")
        self.assertIsNotNone(grade_tok)
        assert grade_tok is not None
        self.assertEqual(raw[grade_tok.start : grade_tok.end], "Q355B")
        self.assertEqual(raw[grade_tok.start : grade_tok.end], grade_tok.raw_text)

        spans = self.service.extract_highlight_spans(result)
        self.assertTrue(all(span["exact_slice_matches"] for span in spans))

    def test_multi_standard_grade_normalization(self) -> None:
        """Normalize ASTM, EN, JIS, and GB multi-token grade strings cleanly."""
        raw = "对比 ASTM A572 Gr.50 / EN 10025 S355J2 / JIS G3106 SM490B / 06Cr19Ni10"
        result = self.service.analyze(raw)

        self.assertEqual(
            result.grade_mentions,
            ("A572Gr50", "S355J2", "SM490B", "06Cr19Ni10"),
        )
        for tok in result.tokens:
            self.assertEqual(raw[tok.start : tok.end], tok.raw_text)

    def test_plate_dimensions_and_thickness_range(self) -> None:
        """Parse both plate dimension triples (12mm*2000*6000) and explicit thickness ranges."""
        raw = "碳素结构钢 A36 12mm×2000×6000 备用 t16-25mm"
        result = self.service.analyze(raw)

        self.assertEqual(result.grade_mentions, ("A36",))
        self.assertEqual(len(result.thickness_specs), 2)
        self.assertEqual(result.governing_thickness_mm(), 25.0)
        kinds = {tok.kind for tok in result.tokens}
        self.assertIn(TokenKind.DIMENSION_SPEC, kinds)
        self.assertIn(TokenKind.THICKNESS_SPEC, kinds)

    def test_negative_chemistry_and_unknown_grade_warnings(self) -> None:
        """Flag negative chemistry limits and unrecognized grade-like codes cleanly."""
        raw = "未知牌号 XYZ9999K δ=999mm C≤-0.5%"
        result = self.service.analyze(raw)

        self.assertEqual(result.grade_mentions, ())
        self.assertEqual(len(result.chemistry_limits), 1)
        self.assertFalse(result.chemistry_limits[0].is_valid)
        self.assertTrue(any("invalid_chemistry_pct" in w for w in result.warnings))
        self.assertTrue(any("implausible_thickness_mm" in w for w in result.warnings))
        self.assertTrue(any("unrecognized_grade_like_code" in w for w in result.warnings))

    def test_empty_and_whitespace_queries_safe(self) -> None:
        """Empty and whitespace-only queries return empty token lists without errors."""
        for empty_q in ("", "   \t\n  ", "\u3000\u200b"):
            result = self.service.analyze(empty_q)
            self.assertEqual(result.tokens, ())
            self.assertEqual(result.grade_mentions, ())
            self.assertIn("empty_or_whitespace_query", result.warnings)


if __name__ == "__main__":
    unittest.main()
