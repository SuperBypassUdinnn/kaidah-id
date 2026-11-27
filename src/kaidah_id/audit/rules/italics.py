# Purpose: Deterministic italicization audit rule (K-MIRING-01, K-MIRING-02, K-ISTILAH-01) enforcing EYD V Huruf Miring profile-aware.
# Data & Logic Flow: Masks non-prose spans, scans for unitalicized foreign terms (foreign_terms_seed), over-italicized assimilated loanwords (loanwords_seed), and PASTI Indonesian equivalents (pasti_cache), emits warning/error/info Findings by profile and pdf_style_limited flag.
# Key Components: ItalicsRule, PASTI_CACHE_KEYS

from __future__ import annotations

import re
from dataclasses import dataclass

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules.base import (
    RuleContext,
    is_span_masked,
    is_url_like,
    make_excerpt,
)
from kaidah_id.parsers.ir import Block

_INLINE_URL_RE = re.compile(r"(?:https?://|ftp://|www\.)\S+", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"\{\{[^{}]*\}\}")

# PASTI cache keys for terms with known Indonesian equivalents (populated from seed or live cache)
# In production, these would be loaded from pasti_cache table. Here we define a minimal set for testing.
# Self-mapping entries (where foreign_term == indonesian_equivalent) are omitted as they provide no meaningful alternative.
PASTI_EQUIVALENTS: dict[str, list[str]] = {
    "server": ["peladen", "pelayan"],
    "client": ["klien"],
    "database": ["basis data"],
    "software": ["perangkat lunak"],
    "hardware": ["perangkat keras"],
    "network": ["jaringan"],
    "browser": ["peramban"],
    "router": ["ruter"],
    "firewall": ["dinding api"],
    "cache": ["memori cadangan"],
    "bandwidth": ["lebar pita"],
    "latency": ["latensi", "waktu tunda"],
    "cloud": ["awan", "komputasi awan"],
    "api": ["antarmuka pemrograman aplikasi"],
    "framework": ["kerangka kerja"],
    "module": ["modul"],
    "interface": ["antarmuka"],
    "protocol": ["protokol"],
    "algorithm": ["algoritma"],
    "encryption": ["enkripsi"],
    "authentication": ["autentikasi"],
    "authorization": ["otorisasi"],
    "session": ["sesi"],
    "token": ["tokun"],
    "payload": ["muatan"],
    "endpoint": ["ujung layanan"],
    "middleware": ["perantara"],
    "pipeline": ["saluran"],
    "deployment": ["pengembangan"],
    "repository": ["repositori"],
    "commit": ["komit"],
    "merge": ["gabung"],
    "branch": ["cabang"],
    "container": ["kontainer"],
    "orchestration": ["orkestrasi"],
    "virtualization": ["virtualisasi"],
    "microservice": ["mikrolayanan"],
    "api gateway": ["gerbang api"],
    "load balancer": ["penyeimbang beban"],
    "monitoring": ["pemantauan"],
    "logging": ["pencatatan"],
    "tracing": ["penelusuran"],
    "debugging": ["penelusuran kesalahan"],
    "testing": ["pengujian"],
    "benchmark": ["patokan kinerja"],
    "profiling": ["profilasi"],
    "refactoring": ["refaktorisasi"],
    "legacy": ["warisan"],
    "deprecated": ["usang"],
    "migration": ["migrasi"],
    "rollback": ["mundur"],
    "hotfix": ["perbaikan cepat"],
    "feature": ["fitur"],
    "bug": ["kesalahan", "cacat"],
    "issue": ["isu", "masalah"],
    "pull request": ["permintaan tarik"],
    "code review": ["tinjauan kode"],
    "continuous integration": ["integrasi berkelanjutan"],
    "continuous deployment": ["pengembangan berkelanjutan"],
    "agile": ["lincah"],
    "stakeholder": ["pemangku kepentingan"],
    "user story": ["cerita pengguna"],
    "acceptance criteria": ["kriteria penerimaan"],
    "definition of done": ["definisi selesai"],
    "retrospective": ["retrospektif"],
    "standup": ["pertemuan singkat"],
    "product owner": ["pemilik produk"],
    "scrum master": ["penguasa scrum"],
}


@dataclass(frozen=True)
class ItalicMatch:
    """Represents a matched term with its style and position."""

    term: str
    start: int
    end: int
    italic: bool


class ItalicsRule:
    """Audit rule for EYD V Huruf Miring (K-MIRING-01, K-MIRING-02, K-ISTILAH-01)."""

    rule_ids: tuple[str, ...] = ("K-MIRING-01", "K-MIRING-02", "K-ISTILAH-01")

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Scan a parsed Block for italicization violations."""
        if block.skip_audit:
            return []

        # Check per-rule ignores
        check_miring_01 = not ctx.is_rule_ignored("K-MIRING-01")
        check_miring_02 = not ctx.is_rule_ignored("K-MIRING-02")
        check_istilah_01 = not ctx.is_rule_ignored("K-ISTILAH-01")

        if not (check_miring_01 or check_miring_02 or check_istilah_01):
            return []

        # For K-MIRING-01: suppress if pdf_style_limited
        if ctx.pdf_style_limited:
            check_miring_01 = False

        raw_text = block.plain_text
        ordered_findings: list[tuple[int, Finding]] = []

        # Collect all terms with their italic status
        terms = self._extract_terms(block)

        # Determine profile-based severity
        profile = ctx.config.profile
        if profile == "formal-ketat":
            miring_01_severity = "error"
            miring_02_severity = "warning"
            istilah_01_severity = "warning"
        elif profile == "umum":
            miring_01_severity = "info"
            miring_02_severity = "info"
            istilah_01_severity = "info"
        else:  # akademik-teknis (default)
            miring_01_severity = "warning"
            miring_02_severity = "warning"
            istilah_01_severity = "info"

        # K-MIRING-01: Unitalicized unassimilated foreign terms
        if check_miring_01:
            for term_match in terms:
                term_lower = term_match.term.lower()
                if term_lower in ctx.foreign_terms and not term_match.italic:
                    if ctx.is_term_ignored(term_lower):
                        continue
                    start, end = term_match.start, term_match.end
                    ordered_findings.append(
                        (
                            start,
                            Finding(
                                locator=block.locator,
                                category="italic",
                                rule_id="K-MIRING-01",
                                eyd_rule_id="EYD-HURUF-MIRING-3",
                                eyd_url=ctx.resolve_eyd_url("EYD-HURUF-MIRING-3"),
                                severity=miring_01_severity,
                                problem=f'istilah asing "{term_match.term}" belum dicetak miring',
                                suggestion=f'cetak miring "*{term_match.term}*"',
                                excerpt=make_excerpt(raw_text, start, end),
                            ),
                        )
                    )

        # K-MIRING-02: Over-italicized assimilated KBBI loanwords
        if check_miring_02:
            for term_match in terms:
                term_lower = term_match.term.lower()
                if term_lower in ctx.loanwords and term_match.italic:
                    if ctx.is_term_ignored(term_lower):
                        continue
                    start, end = term_match.start, term_match.end
                    ordered_findings.append(
                        (
                            start,
                            Finding(
                                locator=block.locator,
                                category="italic",
                                rule_id="K-MIRING-02",
                                eyd_rule_id="EYD-HURUF-MIRING-2",
                                eyd_url=ctx.resolve_eyd_url("EYD-HURUF-MIRING-2"),
                                severity=miring_02_severity,
                                problem=f'istilah serapan KBBI "{term_match.term}" tidak perlu dicetak miring',
                                suggestion=f'hapus huruf miring: "{term_match.term}"',
                                excerpt=make_excerpt(raw_text, start, end),
                            ),
                        )
                    )

        # K-ISTILAH-01: PASTI Indonesian equivalent advisory
        if check_istilah_01:
            for term_match in terms:
                term_lower = term_match.term.lower()
                equivalents = PASTI_EQUIVALENTS.get(term_lower)
                if equivalents:
                    if ctx.is_term_ignored(term_lower):
                        continue
                    start, end = term_match.start, term_match.end
                    eq_str = " atau ".join(f'"{eq}"' for eq in equivalents)
                    ordered_findings.append(
                        (
                            start,
                            Finding(
                                locator=block.locator,
                                category="term_equivalent",
                                rule_id="K-ISTILAH-01",
                                eyd_rule_id="EYD-UNSUR-SERAPAN",
                                eyd_url=ctx.resolve_eyd_url("EYD-UNSUR-SERAPAN"),
                                severity=istilah_01_severity,
                                problem=f'istilah asing "{term_match.term}" memiliki padanan bahasa Indonesia',
                                suggestion=f"pertimbangkan menggunakan {eq_str}",
                                excerpt=make_excerpt(raw_text, start, end),
                            ),
                        )
                    )

        ordered_findings.sort(key=lambda item: item[0])
        return [finding for _, finding in ordered_findings]

    def _extract_terms(self, block: Block) -> list[ItalicMatch]:
        """Extract word-level prose terms from block spans preserving italic status.

        Non-prose spans (inline code, math, URL links), inline bare URLs, and
        GenOffice template placeholders ({{...}}) are masked out before tokenization.
        """
        terms: list[ItalicMatch] = []

        # Token regex: words with optional hyphens, apostrophes, dots (for abbreviations like OSPF)
        token_re = re.compile(r"[A-Za-z][A-Za-z0-9_.'-]*[A-Za-z0-9]|[A-Za-z]")

        cursor = 0
        for span in block.spans:
            span_text = span.text
            if is_span_masked(span, block) or is_url_like(span_text):
                cursor += len(span_text)
                continue

            # Mask inline bare URLs and GenOffice {{PLACEHOLDER}} tokens preserving offsets
            masked_text = _INLINE_URL_RE.sub(lambda m: " " * len(m.group(0)), span_text)
            masked_text = _PLACEHOLDER_RE.sub(
                lambda m: " " * len(m.group(0)), masked_text
            )

            for match in token_re.finditer(masked_text):
                token_start = cursor + match.start()
                token_end = cursor + match.end()
                token = masked_text[match.start() : match.end()]

                # Skip very short tokens, bare domains/URLs, and common words
                if len(token) < 2 or is_url_like(token):
                    continue
                if token.lower() in {
                    "dan",
                    "atau",
                    "yang",
                    "untuk",
                    "dengan",
                    "dari",
                    "pada",
                    "ini",
                    "itu",
                    "adalah",
                    "akan",
                    "sudah",
                    "bisa",
                    "ada",
                    "juga",
                    "hanya",
                    "telah",
                    "saya",
                    "anda",
                    "kami",
                    "mereka",
                    "ia",
                    "dia",
                    "kita",
                    "ku",
                    "mu",
                    "nya",
                }:
                    continue

                terms.append(
                    ItalicMatch(
                        term=token,
                        start=token_start,
                        end=token_end,
                        italic=span.italic,
                    )
                )
            cursor += len(span_text)

        return terms
