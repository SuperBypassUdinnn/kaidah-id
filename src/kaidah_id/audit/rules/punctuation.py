# Purpose: Deterministic punctuation audit rules (K-TANDA-01 spacing, K-KOMA-01 contrastive commas, K-KOMA-02 pair commas).
# Data & Logic Flow: Masks code, math, and URL-like link spans while preserving sentence structure, evaluates spacing before punctuation/double spaces, missing commas before tetapi/melainkan/sedangkan, and stray commas before dan/atau in simple two-item pairs, and returns position-ordered Findings.
# Key Components: PunctuationRule

from __future__ import annotations

import re

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules.base import (
    RuleContext,
    make_excerpt,
    mask_non_prose_spans,
)
from kaidah_id.parsers.ir import Block

EYD_PUNCTUATION_RULE_ID = "EYD-PENGGUNAAN-TANDA-BACA"
EYD_CONTRASTIVE_COMMA_RULE_ID = "EYD-TANDA-KOMA-2"
EYD_LIST_COMMA_RULE_ID = "EYD-TANDA-KOMA-1"

_SPACE_BEFORE_PUNCT_RE = re.compile(
    r"(?<=\S)[ \t\u00a0]+([,;:?!]|\.(?!\.|[A-Za-z0-9_]))"
)
_DOUBLE_SPACE_RE = re.compile(r"(?<=\S)[ \t\u00a0]{2,}(?=\S)")
_CONTRASTIVE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(tetapi|melainkan|sedangkan)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_PAIR_COMMA_RE = re.compile(
    r",[ \t\u00a0]+(dan|atau)(?![A-Za-z0-9_])(?=[ \t\u00a0]+\S)",
    re.IGNORECASE,
)
_PREV_WORD_RE = re.compile(r"([A-Za-z]+)$")

_CLAUSE_SKIP_PREV_CHARS = frozenset(
    {
        ",",
        ".",
        ";",
        ":",
        "?",
        "!",
        "(",
        "[",
        "{",
        "\u201c",
        "\u2018",
        "\u2014",
        "\u2013",
        "-",
        "/",
    }
)
_OPENING_DELIM_BEFORE_QUOTE = frozenset({"(", "[", "{", "\u201c", "\u2018", "'", '"'})
_NON_SENTENCE_ABBREVS = frozenset(
    {
        "dkk",
        "dll",
        "dst",
        "dsb",
        "dr",
        "prof",
        "ir",
        "no",
        "hlm",
        "hal",
        "al",
        "vol",
        "ed",
        "cet",
        "st",
        "hj",
        "s.d",
        "a.n",
        "u.p",
    }
)


def _is_opening_quote_at(text: str, quote_pos: int) -> bool:
    """Heuristically identify whether an ASCII quote at quote_pos opens a quotation."""
    if quote_pos == 0:
        return True
    before = text[quote_pos - 1]
    return before.isspace() or before in _OPENING_DELIM_BEFORE_QUOTE


def _is_sentence_boundary_dot(text: str, dot_pos: int, limit_pos: int) -> bool:
    """Return True if '.' at dot_pos terminates a sentence rather than a decimal, ellipsis, or abbreviation."""
    if dot_pos > 0 and text[dot_pos - 1] == ".":
        return False
    if dot_pos + 1 < len(text) and text[dot_pos + 1] == ".":
        return False
    if (
        dot_pos > 0
        and dot_pos + 1 < len(text)
        and text[dot_pos - 1].isdigit()
        and text[dot_pos + 1].isdigit()
    ):
        return False
    if dot_pos + 1 >= limit_pos or not text[dot_pos + 1].isspace():
        return False

    token_start = dot_pos
    while token_start > 0 and (
        text[token_start - 1].isalpha() or text[token_start - 1] == "."
    ):
        token_start -= 1
    abbrev = text[token_start:dot_pos].lower()
    if abbrev in _NON_SENTENCE_ABBREVS:
        return False
    return True


def _find_clause_start(text: str, comma_pos: int) -> int:
    """Locate the starting offset of the sentence/clause immediately preceding comma_pos."""
    i = comma_pos - 1
    while i >= 0:
        ch = text[i]
        if ch in {";", ":", "?", "!", "\n"}:
            return i + 1
        if ch == "." and _is_sentence_boundary_dot(text, i, comma_pos):
            return i + 1
        i -= 1
    return 0


class PunctuationRule:
    """Audit rule for punctuation spacing (K-TANDA-01) and EYD V comma usage (K-KOMA-01, K-KOMA-02)."""

    rule_ids: tuple[str, ...] = ("K-TANDA-01", "K-KOMA-01", "K-KOMA-02")

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Scan a parsed Block for punctuation spacing and comma placement violations."""
        if block.skip_audit:
            return []

        check_spacing = not ctx.is_rule_ignored("K-TANDA-01")
        check_contrastive = not ctx.is_rule_ignored("K-KOMA-01")
        check_pair_comma = not ctx.is_rule_ignored("K-KOMA-02")
        if not (check_spacing or check_contrastive or check_pair_comma):
            return []

        masked = mask_non_prose_spans(block, mask_quotes=True)
        raw_text = block.plain_text
        ordered_findings: list[tuple[int, Finding]] = []

        if check_spacing:
            eyd_punct_url = ctx.resolve_eyd_url(EYD_PUNCTUATION_RULE_ID)
            punct_ranges: list[tuple[int, int]] = []

            for match in _SPACE_BEFORE_PUNCT_RE.finditer(masked):
                start, end = match.span()
                punct_ranges.append((start, end))
                mark = match.group(1)
                ordered_findings.append(
                    (
                        start,
                        Finding(
                            locator=block.locator,
                            category="punctuation",
                            rule_id="K-TANDA-01",
                            eyd_rule_id=EYD_PUNCTUATION_RULE_ID,
                            eyd_url=eyd_punct_url,
                            severity="error",
                            problem=f'spasi tidak diperlukan sebelum tanda "{mark}"',
                            suggestion=f'hapus spasi sebelum "{mark}"',
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

            for match in _DOUBLE_SPACE_RE.finditer(masked):
                start, end = match.span()
                if any(
                    not (end <= p_start or start >= p_end)
                    for p_start, p_end in punct_ranges
                ):
                    continue
                ordered_findings.append(
                    (
                        start,
                        Finding(
                            locator=block.locator,
                            category="punctuation",
                            rule_id="K-TANDA-01",
                            eyd_rule_id=EYD_PUNCTUATION_RULE_ID,
                            eyd_url=eyd_punct_url,
                            severity="error",
                            problem="spasi ganda dalam teks prosa",
                            suggestion="gunakan satu spasi saja",
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

        if check_contrastive:
            eyd_contrast_url = ctx.resolve_eyd_url(EYD_CONTRASTIVE_COMMA_RULE_ID)
            for match in _CONTRASTIVE_RE.finditer(masked):
                start, end = match.span()
                word = raw_text[start:end]
                if ctx.is_term_ignored(word):
                    continue
                if block.kind == "heading" and word[0].isupper():
                    continue
                if start == 0 or not masked[start - 1].isspace():
                    continue

                pos = start - 1
                while pos >= 0 and masked[pos].isspace():
                    pos -= 1
                if pos < 0:
                    continue

                prev_ch = masked[pos]
                if prev_ch in _CLAUSE_SKIP_PREV_CHARS:
                    continue
                if prev_ch in {'"', "'"} and _is_opening_quote_at(masked, pos):
                    continue

                if word.lower() == "tetapi":
                    prev_word_match = _PREV_WORD_RE.search(masked[: pos + 1])
                    if (
                        prev_word_match is not None
                        and prev_word_match.group(1).lower() == "akan"
                    ):
                        continue

                ordered_findings.append(
                    (
                        start,
                        Finding(
                            locator=block.locator,
                            category="punctuation",
                            rule_id="K-KOMA-01",
                            eyd_rule_id=EYD_CONTRASTIVE_COMMA_RULE_ID,
                            eyd_url=eyd_contrast_url,
                            severity="error",
                            problem=(
                                f'kurang koma sebelum konjungsi pertentangan "{word}"'
                            ),
                            suggestion=f'tambahkan koma sebelum "{word.lower()}"',
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

        if check_pair_comma:
            eyd_list_url = ctx.resolve_eyd_url(EYD_LIST_COMMA_RULE_ID)
            for match in _PAIR_COMMA_RE.finditer(masked):
                start, end = match.span()
                conj = raw_text[match.start(1) : match.end(1)]
                if ctx.is_term_ignored(conj):
                    continue
                clause_start = _find_clause_start(masked, start)
                clause_before = masked[clause_start:start]
                if "," in clause_before:
                    continue

                ordered_findings.append(
                    (
                        start,
                        Finding(
                            locator=block.locator,
                            category="punctuation",
                            rule_id="K-KOMA-02",
                            eyd_rule_id=EYD_LIST_COMMA_RULE_ID,
                            eyd_url=eyd_list_url,
                            severity="error",
                            problem=(
                                f'tanda koma tidak diperlukan sebelum "{conj}" '
                                "pada pasangan dua unsur"
                            ),
                            suggestion=f'hapus tanda koma sebelum "{conj.lower()}"',
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

        ordered_findings.sort(key=lambda item: item[0])
        return [finding for _, finding in ordered_findings]
