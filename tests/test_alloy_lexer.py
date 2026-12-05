"""Unit tests for alloy_lexer (M1) covering TRAP-45 character-level offset alignment."""

from __future__ import annotations

import unittest

from steel_grade_query.alloy_lexer import AlloyLexerService, TokenKind, build_grade_lexicon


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

    def test_dictionary_driven_grade_recognized_without_hardcoded_regex(self) -> None:
        """A code present only in the dictionary (Q460C) is recognized from the packaged catalog."""
        raw = "\u4f4e\u5408\u91d1\u4e2d\u539a\u677f Q460C \u03b4=16\u00b10.5mm C\u22640.20%"
        result = self.service.analyze(raw)
        self.assertEqual(result.grade_mentions, ("Q460C",))
        self.assertEqual(result.governing_thickness_mm(), 16.5)

    def test_fullwidth_and_zero_width_inside_new_grade_keep_offsets(self) -> None:
        """Full-width or embedded ZWSP inside Q460C must not drift the raw span."""
        for raw in ("\uff31\uff14\uff16\uff10\uff23 t=16mm \uff23\u2264\uff10\uff0e\uff12\uff10\uff05", "Q4\u200b60C \u03b4=16mm C\u22640.20%"):
            result = self.service.analyze(raw)
            self.assertEqual(result.grade_mentions, ("Q460C",))
            grade_tok = self.service.find_token_by_normalized(result, "Q460C")
            self.assertIsNotNone(grade_tok)
            assert grade_tok is not None
            self.assertTrue(result.has_fullwidth or result.has_zero_width)
            for tok in result.tokens:
                self.assertEqual(raw[tok.start : tok.end], tok.raw_text)

    def test_interleaved_long_and_short_grades_do_not_split_thickness(self) -> None:
        """Interleaving Q460C (5 chars) with 06Cr19Ni10 (10 chars) keeps thickness clauses whole."""
        raw = "06Cr19Ni10 3.0\u00d71500mm \u4e0e Q460C 16mm \u4e0e Q355B 25-30mm"
        result = self.service.analyze(raw)
        self.assertEqual(result.grade_mentions, ("06Cr19Ni10", "Q460C", "Q355B"))
        self.assertEqual(len(result.thickness_specs), 3)
        self.assertEqual(result.governing_thickness_mm(), 30.0)
        for tok in result.tokens:
            self.assertEqual(raw[tok.start : tok.end], tok.raw_text)

    def test_thickness_fused_to_grades_without_whitespace(self) -> None:
        """Grade-fused thickness/dimension tails stay attached to the right spec."""
        cases = {
            "Q460C16mm": 16.0,
            "Q460C12mm*2000*6000": 12.0,
            "Q460C3.0\u00d71500mm": 3.0,
            "\uff31460C\u03b4\uff1d\uff11\uff16\u00b1\uff10\uff0e\uff15\uff4d\uff4d": 16.5,
        }
        for raw, expected in cases.items():
            result = self.service.analyze(raw)
            self.assertEqual(result.grade_mentions, ("Q460C",), raw)
            self.assertEqual(result.governing_thickness_mm(), expected, raw)
            for tok in result.tokens:
                self.assertEqual(raw[tok.start : tok.end], tok.raw_text)

    def test_withdrawn_code_no_longer_recognized_by_scoped_lexicon(self) -> None:
        """A snapshot lexicon only recognizes codes that snapshot actually carries."""
        lexicon = build_grade_lexicon(
            edition_id="TEST-EDITION",
            edition_hash="test-hash",
            grade_pairs=(("Q355B", "GB"), ("SM490B", "JIS")),
        )
        scoped = AlloyLexerService(lexicon=lexicon)
        self.assertEqual(scoped.analyze("Q460C \u03b4=16mm").grade_mentions, ())
        self.assertEqual(scoped.analyze("Q355B \u03b4=16mm").grade_mentions, ("Q355B",))
        # A withdrawn code must not surface as a grade mention anywhere.
        for token in scoped.analyze("Q460C \u03b4=16mm").tokens:
            self.assertNotEqual(token.kind, TokenKind.GRADE_CODE)


if __name__ == "__main__":
    unittest.main()
