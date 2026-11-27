# Purpose: Deterministic nonstandard-word audit rule (K-BAKU-01) backed by seed and KBBI-enriched dictionaries.
# Data & Logic Flow: Masks code, math, URL-like links, and direct-quote spans, tokenizes remaining prose case-insensitively, skips terms owned by PrepositionRule or excluded by AuditConfig, and emits error Findings citing canonical standard forms and EYD V/KBBI references.
# Key Components: NonstandardWordRule

from __future__ import annotations

import re

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules.base import (
    RuleContext,
    make_excerpt,
    mask_non_prose_spans,
)
from kaidah_id.audit.rules.prepositions import DEFINITE_JOINED_PREPOSITIONS
from kaidah_id.parsers.ir import Block

_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]+(?:-[A-Za-z]+)*)(?![A-Za-z0-9_])")
_PREPOSITION_EYD_ID = "EYD-KATA-DEPAN-1"


class NonstandardWordRule:
    """Audit rule detecting nonstandard Indonesian spellings (K-BAKU-01)."""

    rule_ids: tuple[str, ...] = ("K-BAKU-01",)

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Scan a parsed Block for nonstandard words outside skipped/quoted/ignored spans."""
        if block.skip_audit or ctx.is_rule_ignored("K-BAKU-01"):
            return []
        if not ctx.nonstandard_map:
            return []

        masked = mask_non_prose_spans(block, mask_quotes=True)
        raw_text = block.plain_text
        findings: list[Finding] = []

        for match in _TOKEN_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            entry = ctx.nonstandard_map.get(token_lower)
            suggestion_word: str | None = None

            if entry is not None:
                if (
                    token_lower in DEFINITE_JOINED_PREPOSITIONS
                    or entry.get("eyd_rule_id") == _PREPOSITION_EYD_ID
                ):
                    continue
                suggestion_word = entry["standard"]
            elif "-" in token_lower:
                parts = token_lower.split("-")
                if len(parts) == 2 and parts[0] == parts[1]:
                    stem = parts[0]
                    if ctx.is_term_ignored(stem):
                        continue
                    stem_entry = ctx.nonstandard_map.get(stem)
                    if stem_entry is None:
                        continue
                    if (
                        stem in DEFINITE_JOINED_PREPOSITIONS
                        or stem_entry.get("eyd_rule_id") == _PREPOSITION_EYD_ID
                    ):
                        continue
                    entry = stem_entry
                    std = stem_entry["standard"]
                    suggestion_word = f"{std}-{std}"

            if entry is None or suggestion_word is None:
                continue

            eyd_rule_id = entry.get("eyd_rule_id") or "KBBI VI"
            eyd_url = ctx.resolve_eyd_url(eyd_rule_id)

            findings.append(
                Finding(
                    locator=block.locator,
                    category="nonstandard",
                    rule_id="K-BAKU-01",
                    eyd_rule_id=eyd_rule_id,
                    eyd_url=eyd_url,
                    severity="error",
                    problem=f'"{raw_token}" tidak baku',
                    suggestion=f'gunakan "{suggestion_word}"',
                    excerpt=make_excerpt(raw_text, start, end),
                )
            )

        return findings
