# Purpose: Deterministic particles and numbers audit rule (K-ANGKA-01) enforcing EYD V spacing, abbreviations, and pun forms.
# Data & Logic Flow: Masks non-prose spans, scans for currency (Rp), percent (%), abbreviations (s.d., dkk., a.n.), and wrong joined pun forms (apapun, siapapun, kapanpun, dimanapun) excluding 13 EYD V fused conjunctions, emits error/warning Findings by profile.
# Key Components: ParticlesNumbersRule, FUSED_CONJUNCTIONS

from __future__ import annotations

import re

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules.base import (
    RuleContext,
    make_excerpt,
    mask_non_prose_spans,
)
from kaidah_id.parsers.ir import Block

# 13 EYD V fused conjunctions that must NEVER be split
FUSED_CONJUNCTIONS: frozenset[str] = frozenset(
    {
        "adapun",
        "andaipun",
        "ataupun",
        "bagaimanapun",
        "biarpun",
        "jikapun",
        "kalaupun",
        "kendatipun",
        "maupun",
        "meskipun",
        "sekalipun",
        "sungguhpun",
        "walaupun",
    }
)

# Currency: Rp 50.000 -> Rp50.000 (no space after Rp)
_CURRENCY_RE = re.compile(
    r"(?<![A-Za-z0-9_])(Rp|rp|RP|Rp\.)[ \t\u00a0]+(\d[\d.,]*)",
    re.IGNORECASE,
)

# Percent: 10 % -> 10% (no space before %)
# Captures the number + space + % as a group
_PERCENT_RE = re.compile(
    r"(\d+)[ \t\u00a0]+(%)",
)

# s/d -> s.d.
_SD_RE = re.compile(
    r"(?<![A-Za-z0-9_])s/d(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

# dkk without period -> dkk.
_DKK_RE = re.compile(
    r"(?<![A-Za-z0-9_])dkk(?![A-Za-z0-9_.])",
    re.IGNORECASE,
)

# a/n -> a.n.
_AN_RE = re.compile(
    r"(?<![A-Za-z0-9_])a/n(?![A-Za-z0-9_.])",
    re.IGNORECASE,
)

# Wrong joined pun forms (must not match fused conjunctions)
# apapun -> apa pun, siapapun -> siapa pun, kapanpun -> kapan pun, dimanapun -> di mana pun
_PUN_JOINED_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:"
    r"apa"
    r"|siapa"
    r"|kapan"
    r"|dimana"
    r")"
    r"pun"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


class ParticlesNumbersRule:
    """Audit rule for particles and numbers (K-ANGKA-01)."""

    rule_ids: tuple[str, ...] = ("K-ANGKA-01",)

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Scan a parsed Block for particles and numbers violations."""
        if block.skip_audit or ctx.is_rule_ignored("K-ANGKA-01"):
            return []

        masked = mask_non_prose_spans(block, mask_quotes=True)
        raw_text = block.plain_text
        ordered_findings: list[tuple[int, Finding]] = []

        # Determine severity by profile
        profile = ctx.config.profile
        if profile == "umum":
            severity = "warning"
        else:  # akademik-teknis, formal-ketat
            severity = "error"

        # Currency: Rp 50.000 -> Rp50.000
        for match in _CURRENCY_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            prefix = match.group(1)
            number = match.group(2)
            suggestion = f"{prefix}{number}"

            ordered_findings.append(
                (
                    start,
                    Finding(
                        locator=block.locator,
                        category="particle_number",
                        rule_id="K-ANGKA-01",
                        eyd_rule_id="EYD-ANGKA-DAN-BILANGAN-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-ANGKA-DAN-BILANGAN-1"),
                        severity=severity,
                        problem=f'spasi tidak diperlukan setelah "{prefix}" pada "{raw_token}"',
                        suggestion=f'gunakan "{suggestion}"',
                        excerpt=make_excerpt(raw_text, start, end),
                    ),
                )
            )

        # Percent: 10 % -> 10%
        for match in _PERCENT_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            number = match.group(1)
            pct = match.group(2)
            suggestion = f"{number}{pct}"

            ordered_findings.append(
                (
                    start,
                    Finding(
                        locator=block.locator,
                        category="particle_number",
                        rule_id="K-ANGKA-01",
                        eyd_rule_id="EYD-ANGKA-DAN-BILANGAN-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-ANGKA-DAN-BILANGAN-1"),
                        severity=severity,
                        problem=f'spasi tidak diperlukan sebelum "%" pada "{raw_token}"',
                        suggestion=f'gunakan "{suggestion}"',
                        excerpt=make_excerpt(raw_text, start, end),
                    ),
                )
            )

        # s/d -> s.d.
        for match in _SD_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            ordered_findings.append(
                (
                    start,
                    Finding(
                        locator=block.locator,
                        category="particle_number",
                        rule_id="K-ANGKA-01",
                        eyd_rule_id="EYD-SINGKATAN-DAN-AKRONIM-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-SINGKATAN-DAN-AKRONIM-1"),
                        severity=severity,
                        problem=f'penulisan singkatan "{raw_token}" tidak baku',
                        suggestion='gunakan "s.d."',
                        excerpt=make_excerpt(raw_text, start, end),
                    ),
                )
            )

        # dkk -> dkk.
        for match in _DKK_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            ordered_findings.append(
                (
                    start,
                    Finding(
                        locator=block.locator,
                        category="particle_number",
                        rule_id="K-ANGKA-01",
                        eyd_rule_id="EYD-SINGKATAN-DAN-AKRONIM-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-SINGKATAN-DAN-AKRONIM-1"),
                        severity=severity,
                        problem=f'penulisan singkatan "{raw_token}" tidak baku (harus diakhiri titik)',
                        suggestion='gunakan "dkk."',
                        excerpt=make_excerpt(raw_text, start, end),
                    ),
                )
            )

        # a/n -> a.n.
        for match in _AN_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            ordered_findings.append(
                (
                    start,
                    Finding(
                        locator=block.locator,
                        category="particle_number",
                        rule_id="K-ANGKA-01",
                        eyd_rule_id="EYD-SINGKATAN-DAN-AKRONIM-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-SINGKATAN-DAN-AKRONIM-1"),
                        severity=severity,
                        problem=f'penulisan singkatan "{raw_token}" tidak baku',
                        suggestion='gunakan "a.n."',
                        excerpt=make_excerpt(raw_text, start, end),
                    ),
                )
            )

        # Wrong joined pun forms (excluding fused conjunctions)
        for match in _PUN_JOINED_RE.finditer(masked):
            start, end = match.span()
            raw_token = raw_text[start:end]
            token_lower = raw_token.lower()

            if ctx.is_term_ignored(token_lower):
                continue

            # Check if this is a fused conjunction that should NOT be flagged
            if token_lower in FUSED_CONJUNCTIONS:
                continue

            # Determine the correct separated form
            suggestion = self._correct_pun_form(token_lower)

            ordered_findings.append(
                (
                    start,
                    Finding(
                        locator=block.locator,
                        category="particle_number",
                        rule_id="K-ANGKA-01",
                        eyd_rule_id="EYD-PARTIKEL-1",
                        eyd_url=ctx.resolve_eyd_url("EYD-PARTIKEL-1"),
                        severity=severity,
                        problem=f'bentuk gabungan "{raw_token}" tidak baku',
                        suggestion=f'gunakan "{suggestion}"',
                        excerpt=make_excerpt(raw_text, start, end),
                    ),
                )
            )

        ordered_findings.sort(key=lambda item: item[0])
        return [finding for _, finding in ordered_findings]

    def _correct_pun_form(self, token: str) -> str:
        """Return the correct separated form for a wrong joined pun token."""
        corrections = {
            "apapun": "apa pun",
            "siapapun": "siapa pun",
            "kapanpun": "kapan pun",
            "dimanapun": "di mana pun",
        }
        return corrections.get(token, token.replace("pun", " pun"))
