"""Public service facade for steel procurement query lexical analysis."""

from __future__ import annotations

from typing import Any

from steel_grade_query.alloy_lexer.contracts import AlloyToken, LexerResult
from steel_grade_query.alloy_lexer.tokenizer import tokenize_alloy_query


class AlloyLexerService:
    """Stateless lexical analyzer with strict raw-string character offset guarantees."""

    def analyze(self, raw_query: str) -> LexerResult:
        """Tokenize a raw steel procurement query and enforce offset alignment invariants."""
        result = tokenize_alloy_query(raw_query)
        self.verify_offset_invariants(result)
        return result

    def analyze_batch(self, raw_queries: list[str]) -> list[LexerResult]:
        """Analyze a batch of raw queries in deterministic order."""
        return [self.analyze(query) for query in raw_queries]

    @staticmethod
    def verify_offset_invariants(result: LexerResult) -> None:
        """Verify that every token span slices back identically to the raw query string."""
        raw = result.raw_query
        prev_end = -1
        for token in result.tokens:
            if token.start < 0 or token.end > len(raw) or token.start >= token.end:
                raise AssertionError(
                    f"Invalid token bounds ({token.start}, {token.end}) for length {len(raw)}"
                )
            sliced = raw[token.start : token.end]
            if sliced != token.raw_text:
                raise AssertionError(
                    f"Offset drift detected: raw[{token.start}:{token.end}]={sliced!r} "
                    f"!= token.raw_text={token.raw_text!r}"
                )
            if token.start < prev_end:
                raise AssertionError(
                    f"Overlapping tokens detected at {token.start} < {prev_end}"
                )
            prev_end = token.end

    @staticmethod
    def extract_highlight_spans(result: LexerResult) -> list[dict[str, Any]]:
        """Produce character-offset highlight descriptors for downstream diagnostics."""
        spans: list[dict[str, Any]] = []
        for token in result.tokens:
            spans.append(
                {
                    "kind": token.kind.value,
                    "start": token.start,
                    "end": token.end,
                    "raw_text": token.raw_text,
                    "normalized": token.normalized,
                    "exact_slice_matches": result.raw_query[token.start : token.end]
                    == token.raw_text,
                }
            )
        return spans

    @staticmethod
    def find_token_by_normalized(result: LexerResult, normalized: str) -> AlloyToken | None:
        """Look up the first token matching a normalized value."""
        for token in result.tokens:
            if token.normalized == normalized:
                return token
        return None
