# Purpose: Deterministic capitalization (K-KAP-01) and mechanical pleonasm (K-PLEO-01) audit rules.
# Data & Logic Flow: Masks non-prose spans, detects lowercase sentence starts excluding after abbreviations (dkk., al., dr., dll., a.n., s.d.), proper names, enumerations, and code/math; matches mechanical pleonasms from pleonasm_seed.json; emits error/warning Findings by profile.
# Key Components: CapitalizationPleonasmRule, ABBREVIATIONS_NO_CAP_AFTER, _SENTENCE_END_RE

from __future__ import annotations

import re

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules.base import (
    RuleContext,
    load_pleonasm_seed,
    make_excerpt,
    mask_non_prose_spans,
)
from kaidah_id.parsers.ir import Block

# Abbreviations after which sentence-start capitalization is NOT required
ABBREVIATIONS_NO_CAP_AFTER: frozenset[str] = frozenset(
    {
        "dkk.",
        "dll.",
        "dst.",
        "dsb.",
        "dr.",
        "prof.",
        "ir.",
        "no.",
        "hlm.",
        "hal.",
        "al.",
        "vol.",
        "ed.",
        "cet.",
        "st.",
        "hj.",
        "s.d.",
        "a.n.",
        "u.p.",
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

# Pattern to detect sentence endings: . ! ? followed by space and lowercase letter
# But NOT after known abbreviations
_SENTENCE_END_RE = re.compile(
    r"([.!?])(\s+)([a-z])",
)

# Pattern to detect proper nouns (capitalized words that might be names)
# This is heuristic - we don't flag capitalized words as errors
# We only flag LOWERCASE words at sentence start


class CapitalizationPleonasmRule:
    """Audit rule for capitalization (K-KAP-01) and mechanical pleonasms (K-PLEO-01)."""

    rule_ids: tuple[str, ...] = ("K-KAP-01", "K-PLEO-01")

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Scan a parsed Block for capitalization and pleonasm violations."""
        if block.skip_audit:
            return []

        check_kap = not ctx.is_rule_ignored("K-KAP-01")
        check_pleo = not ctx.is_rule_ignored("K-PLEO-01")

        if not (check_kap or check_pleo):
            return []

        masked = mask_non_prose_spans(block, mask_quotes=True)
        raw_text = block.plain_text
        ordered_findings: list[tuple[int, Finding]] = []

        # Determine severity by profile
        profile = ctx.config.profile
        if profile == "formal-ketat":
            kap_severity = "error"
            pleo_severity = "error"
        elif profile == "umum":
            kap_severity = "warning"
            pleo_severity = "warning"
        else:  # akademik-teknis (default)
            kap_severity = "error"
            pleo_severity = "warning"

        # K-KAP-01: Sentence-start lowercase detection
        if check_kap:
            kap_findings = self._check_capitalization(
                masked, raw_text, block.locator, ctx, kap_severity
            )
            ordered_findings.extend(kap_findings)

        # K-PLEO-01: Mechanical pleonasms
        if check_pleo:
            pleo_findings = self._check_pleonasms(
                masked, raw_text, block.locator, ctx, pleo_severity
            )
            ordered_findings.extend(pleo_findings)

        ordered_findings.sort(key=lambda item: item[0])
        return [finding for _, finding in ordered_findings]

    def _check_capitalization(
        self,
        masked: str,
        raw_text: str,
        locator,
        ctx: RuleContext,
        severity: str,
    ) -> list[tuple[int, Finding]]:
        """Check for lowercase sentence starts."""
        findings: list[tuple[int, Finding]] = []

        # Find all sentence boundaries with lowercase following letter
        for match in _SENTENCE_END_RE.finditer(masked):
            punct_pos = match.start(1)
            match.end(2)
            lower_pos = match.start(3)
            match.group(3)

            # Check if the punctuation is part of an abbreviation
            if self._is_abbreviation(masked, punct_pos):
                continue

            # Check if we're inside a code/math span (already masked, but double-check context)
            # The masked text replaces code/math with placeholder chars
            # If the lowercase char is a placeholder, skip
            if masked[lower_pos] == "\ufffc":
                continue

            # Extract the word starting at lower_pos
            word_match = re.match(r"[a-z]+(?:'[a-z]+)?", masked[lower_pos:])
            if not word_match:
                continue
            word = word_match.group(0)
            word_start = lower_pos
            word_end = lower_pos + len(word)

            # Skip if the word is in ignore_terms
            if ctx.is_term_ignored(word):
                continue

            # Check if this looks like a proper noun (capitalized in original)
            # Actually we want to flag lowercase, so we check if original has it lowercase
            original_word = raw_text[word_start:word_end]
            if original_word and original_word[0].isupper():
                # Already capitalized in original - shouldn't happen with our regex
                continue

            findings.append(
                (
                    word_start,
                    Finding(
                        locator=locator,
                        category="capitalization",
                        rule_id="K-KAP-01",
                        eyd_rule_id="EYD-HURUF-KAPITAL-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-HURUF-KAPITAL-1"),
                        severity=severity,
                        problem=f'awal kalimat harus huruf kapital: "{original_word}"',
                        suggestion=f'gunakan "{original_word.capitalize()}"',
                        excerpt=make_excerpt(raw_text, word_start, word_end),
                    ),
                )
            )

        return findings

    def _is_abbreviation(self, masked: str, punct_pos: int) -> bool:
        """Check if the punctuation at punct_pos is part of a known abbreviation."""
        # Look backwards to find the word before the punctuation
        i = punct_pos - 1
        while i >= 0 and (masked[i].isalpha() or masked[i] == "."):
            i -= 1
        word = masked[i + 1 : punct_pos + 1].lower()
        return word in ABBREVIATIONS_NO_CAP_AFTER

    def _check_pleonasms(
        self,
        masked: str,
        raw_text: str,
        locator,
        ctx: RuleContext,
        severity: str,
    ) -> list[tuple[int, Finding]]:
        """Check for mechanical pleonasms from seed data."""
        findings: list[tuple[int, Finding]] = []

        pleonasms = load_pleonasm_seed()

        for pleo in pleonasms:
            pattern = pleo.get("regex")
            suggestion = pleo.get("suggestion", "")
            pleo.get("note", "")

            if not pattern:
                continue

            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error:
                continue

            for match in regex.finditer(masked):
                start, end = match.span()
                matched_text = raw_text[start:end]

                # Check if any term in the match is ignored
                if ctx.is_term_ignored(matched_text.lower()):
                    continue

                findings.append(
                    (
                        start,
                        Finding(
                            locator=locator,
                            category="pleonasm",
                            rule_id="K-PLEO-01",
                            eyd_rule_id="EYD-GABUNGAN-KATA-1",
                            eyd_url=ctx.resolve_eyd_url("EYD-GABUNGAN-KATA-1"),
                            severity=severity,
                            problem=f'pleonasme: "{matched_text}"',
                            suggestion=suggestion,
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

        return findings
