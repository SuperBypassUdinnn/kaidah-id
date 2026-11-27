# Purpose: Shared rule protocol, execution context, seed data loaders, span masking helpers, and built-in EYD V URL fallbacks.
# Data & Logic Flow: Loads curated seed dictionaries, resolves canonical EYD V reference URLs (synced DB first, built-in official kemendikdasmen fallbacks second), masks non-prose IR spans, and exposes RuleContext and the Rule protocol to all deterministic audit rules.
# Key Components: Rule, RuleContext, build_rule_context, mask_non_prose_spans, resolve_eyd_url, DEFAULT_EYD_URLS

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from typing import Any, Protocol, runtime_checkable

from kaidah_id.audit.findings import Finding
from kaidah_id.config import AuditConfig
from kaidah_id.db.repository import KaidahRepository
from kaidah_id.parsers.ir import Block, Span

EYD_BASE_URL = "https://ejaan.kemendikdasmen.go.id/eyd/"

DEFAULT_EYD_URLS: dict[str, str] = {
    "KBBI VI": "https://ejaan.kemendikdasmen.go.id/eyd/unsur-serapan/",
    "EYD-UNSUR-SERAPAN": "https://ejaan.kemendikdasmen.go.id/eyd/unsur-serapan/",
    "EYD-UNSUR-SERAPAN-UMUM": "https://ejaan.kemendikdasmen.go.id/eyd/unsur-serapan/umum/",
    "EYD-UNSUR-SERAPAN-KHUSUS": "https://ejaan.kemendikdasmen.go.id/eyd/unsur-serapan/khusus/",
    "EYD-PENGGUNAAN-TANDA-BACA": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/",
    "EYD-TANDA-TITIK-1": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-titik/",
    "EYD-TANDA-KOMA-1": (
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-koma/"
        "#1-tanda-koma-digunakan-di-antara-unsur-unsur-dalam-perincian-berupa-kata-frasa-atau-bilangan"
    ),
    "EYD-TANDA-KOMA-2": (
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-koma/"
        "#2-tanda-koma-digunakan-sebelum-kata-penghubung-seperti-tetapi-melainkan-dan-sedangkan-dalam-kalimat-majemuk-pertentangan"
    ),
    "EYD-TANDA-KOMA-5": (
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-koma/"
        "#5-tanda-koma-digunakan-di-belakang-kata-atau-ungkapan-penghubung-antarkalimat-seperti-oleh-karena-itu-jadi-dengan-demikian-sehubungan-dengan-itu-dan-meskipun-demikian"
    ),
    "EYD-KATA-DEPAN-1": "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/kata-depan/",
    "EYD-GABUNGAN-KATA-1": "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/",
    "EYD-PARTIKEL-1": "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/partikel/",
    "EYD-ANGKA-DAN-BILANGAN-1": "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/angka-dan-bilangan/",
    "EYD-SINGKATAN-DAN-AKRONIM-1": "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/singkatan-dan-akronim/",
    "EYD-HURUF-MIRING-1": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
    "EYD-HURUF-MIRING-2": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
    "EYD-HURUF-MIRING-3": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
    "EYD-HURUF-KAPITAL-1": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-kapital/",
}

_EYD_PREFIX_URLS: tuple[tuple[str, str], ...] = (
    (
        "EYD-TANDA-KOMA-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-koma/",
    ),
    (
        "EYD-TANDA-TITIK-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-titik/",
    ),
    (
        "EYD-TANDA-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/",
    ),
    (
        "EYD-KATA-DEPAN-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/kata-depan/",
    ),
    (
        "EYD-PARTIKEL-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/partikel/",
    ),
    (
        "EYD-ANGKA-DAN-BILANGAN-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/angka-dan-bilangan/",
    ),
    (
        "EYD-SINGKATAN-DAN-AKRONIM-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/singkatan-dan-akronim/",
    ),
    (
        "EYD-HURUF-MIRING-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
    ),
    (
        "EYD-HURUF-KAPITAL-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-kapital/",
    ),
    (
        "EYD-UNSUR-SERAPAN",
        "https://ejaan.kemendikdasmen.go.id/eyd/unsur-serapan/",
    ),
    (
        "EYD-GABUNGAN-KATA-",
        "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/",
    ),
)

_URL_SCHEME_OR_WWW_RE = re.compile(
    r"^(?:https?://|ftp://|mailto:|www\.)",
    re.IGNORECASE,
)
_URL_DOMAIN_PATH_RE = re.compile(
    r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+/\S*$",
    re.IGNORECASE,
)
_URL_BARE_DOMAIN_RE = re.compile(
    r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:com|org|net|edu|gov|id|go\.id|ac\.id|co\.id|io|dev|ai|app)$",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _cached_nonstandard_entries() -> tuple[tuple[str, str, str, str], ...]:
    seed_file = resources.files("kaidah_id").joinpath("data", "nonstandard_seed.json")
    raw_items: list[dict[str, str]] = json.loads(seed_file.read_text(encoding="utf-8"))
    return tuple(
        (
            item["nonstandard"].strip().lower(),
            item["standard"].strip(),
            item.get("note", ""),
            item.get("eyd_rule_id", ""),
        )
        for item in raw_items
    )


def load_nonstandard_seed() -> dict[str, dict[str, str]]:
    """Return a fresh copy of the curated nonstandard -> standard dictionary."""
    return {
        nonstandard: {
            "nonstandard": nonstandard,
            "standard": standard,
            "note": note,
            "eyd_rule_id": eyd_rule_id,
            "source": "seed",
        }
        for nonstandard, standard, note, eyd_rule_id in _cached_nonstandard_entries()
    }


@lru_cache(maxsize=1)
def load_loanwords_seed() -> frozenset[str]:
    """Return the lowercased set of assimilated KBBI loanwords."""
    seed_file = resources.files("kaidah_id").joinpath("data", "loanwords_seed.json")
    items: list[str] = json.loads(seed_file.read_text(encoding="utf-8"))
    return frozenset(item.strip().lower() for item in items if item.strip())


@lru_cache(maxsize=1)
def load_foreign_terms_seed() -> frozenset[str]:
    """Return the lowercased set of unassimilated foreign technical terms."""
    seed_file = resources.files("kaidah_id").joinpath("data", "foreign_terms_seed.json")
    items: list[str] = json.loads(seed_file.read_text(encoding="utf-8"))
    return frozenset(item.strip().lower() for item in items if item.strip())


@lru_cache(maxsize=1)
def _cached_pleonasm_entries() -> tuple[tuple[tuple[str, str], ...], ...]:
    seed_file = resources.files("kaidah_id").joinpath("data", "pleonasm_seed.json")
    items: list[dict[str, str]] = json.loads(seed_file.read_text(encoding="utf-8"))
    return tuple(tuple(sorted(item.items())) for item in items)


def load_pleonasm_seed() -> tuple[dict[str, str], ...]:
    """Return a fresh tuple of mechanical pleonasm patterns and suggestions."""
    return tuple(dict(pairs) for pairs in _cached_pleonasm_entries())


def default_eyd_url_lookup() -> dict[str, str]:
    """Return a fresh copy of built-in fallback EYD V reference URLs."""
    return dict(DEFAULT_EYD_URLS)


def resolve_eyd_url(
    eyd_rule_id: str,
    url_lookup: Mapping[str, str] | None = None,
    repo: KaidahRepository | None = None,
) -> str:
    """Resolve an EYD V reference URL from lookup map, synced SQLite DB, or built-in fallbacks."""
    cleaned = eyd_rule_id.strip()
    upper_key = cleaned.upper()

    if url_lookup is not None:
        direct = url_lookup.get(cleaned) or url_lookup.get(upper_key)
        if direct:
            return direct

    if repo is not None and cleaned and repo.db_path.exists():
        try:
            rule_row = repo.get_eyd_rule(upper_key)
        except sqlite3.Error:
            rule_row = None
        if rule_row is not None:
            anchor = str(rule_row.get("anchor_url") or "").strip()
            if anchor.startswith("https://"):
                return anchor

    fallback = DEFAULT_EYD_URLS.get(cleaned) or DEFAULT_EYD_URLS.get(upper_key)
    if fallback:
        return fallback

    for prefix, url in _EYD_PREFIX_URLS:
        if upper_key.startswith(prefix):
            return url

    return EYD_BASE_URL


def is_url_like(text: str) -> bool:
    """Return True when a span's text represents a URL, scheme, or bare domain path."""
    cleaned = text.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return False
    if "://" in cleaned or _URL_SCHEME_OR_WWW_RE.match(cleaned):
        return True
    if _URL_DOMAIN_PATH_RE.match(cleaned) or _URL_BARE_DOMAIN_RE.match(cleaned):
        return True
    return False


def is_span_masked(span: Span, block: Block, *, mask_quotes: bool = False) -> bool:
    """Return True if a Span must be excluded from prose scanning."""
    if span.code or span.math:
        return True
    if span.link and is_url_like(span.text):
        return True
    if mask_quotes and (span.quote or block.kind == "quote_block"):
        return True
    return False


_MASK_CHAR = "\ufffc"


def mask_non_prose_spans(block: Block, *, mask_quotes: bool = False) -> str:
    """Return block text with masked spans replaced by non-word placeholder chars of identical length."""
    parts: list[str] = []
    for span in block.spans:
        if is_span_masked(span, block, mask_quotes=mask_quotes):
            parts.append(
                "".join("\n" if ch == "\n" else _MASK_CHAR for ch in span.text)
            )
        else:
            parts.append(span.text)
    return "".join(parts)


def is_rule_ignored(rule_id: str, config: AuditConfig) -> bool:
    """Return True when config.ignore_rules suppresses rule_id."""
    if not config.ignore_rules:
        return False
    if rule_id in config.ignore_rules:
        return True
    target = rule_id.strip().lower()
    return any(item.strip().lower() == target for item in config.ignore_rules)


def is_term_ignored(term: str, config: AuditConfig) -> bool:
    """Return True when config.ignore_terms suppresses term (case-insensitive)."""
    if not config.ignore_terms:
        return False
    cleaned = term.strip().lower()
    if cleaned in config.ignore_terms:
        return True
    return any(item.strip().lower() == cleaned for item in config.ignore_terms)


def make_excerpt(text: str, start: int, end: int, max_len: int = 140) -> str:
    """Extract a clean single-line excerpt centered around [start, end)."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_len:
        return collapsed
    half = max(20, (max_len - (end - start)) // 2)
    win_start = max(0, start - half)
    win_end = min(len(text), end + half)
    snippet = " ".join(text[win_start:win_end].split())
    if win_start > 0:
        snippet = "..." + snippet
    if win_end < len(text):
        snippet = snippet + "..."
    return snippet


@dataclass
class RuleContext:
    """Shared read-only audit state and configuration passed to every Rule.check call."""

    config: AuditConfig = field(default_factory=AuditConfig)
    repo: KaidahRepository | None = None
    nonstandard_map: dict[str, dict[str, str]] = field(
        default_factory=load_nonstandard_seed
    )
    loanwords: frozenset[str] = field(default_factory=load_loanwords_seed)
    foreign_terms: frozenset[str] = field(default_factory=load_foreign_terms_seed)
    pleonasms: tuple[dict[str, str], ...] = field(default_factory=load_pleonasm_seed)
    eyd_url_lookup: dict[str, str] = field(default_factory=default_eyd_url_lookup)
    pdf_style_limited: bool = False
    online: bool = False
    client: Any = None
    _repo_checked: set[str] = field(default_factory=set, init=False, repr=False)

    def resolve_eyd_url(self, eyd_rule_id: str) -> str:
        """Resolve an EYD V URL, checking explicit overrides and synced DB entries before built-in fallbacks."""
        cleaned = eyd_rule_id.strip()
        upper_key = cleaned.upper()
        default_val = DEFAULT_EYD_URLS.get(cleaned) or DEFAULT_EYD_URLS.get(upper_key)
        lookup_val = self.eyd_url_lookup.get(cleaned) or self.eyd_url_lookup.get(
            upper_key
        )
        if lookup_val and lookup_val != default_val:
            return lookup_val

        if (
            self.repo is not None
            and cleaned
            and upper_key not in self._repo_checked
            and self.repo.db_path.exists()
        ):
            self._repo_checked.add(upper_key)
            try:
                rule_row = self.repo.get_eyd_rule(upper_key)
            except sqlite3.Error:
                rule_row = None
            if rule_row is not None:
                anchor = str(rule_row.get("anchor_url") or "").strip()
                if anchor.startswith("https://"):
                    self.eyd_url_lookup[upper_key] = anchor
                    return anchor

        if lookup_val:
            return lookup_val
        return resolve_eyd_url(cleaned, self.eyd_url_lookup, repo=None)

    def is_rule_ignored(self, rule_id: str) -> bool:
        """Return True if rule_id is suppressed in the active AuditConfig."""
        return is_rule_ignored(rule_id, self.config)

    def is_term_ignored(self, term: str) -> bool:
        """Return True if term is listed in config.ignore_terms."""
        return is_term_ignored(term, self.config)

    def online_lookup(self, word: str) -> dict[str, Any] | None:
        """Perform bounded synchronous KBBI lookup for an unknown candidate token.

        Returns a normalized dict when online mode is active and both repo and
        client are wired; returns None if offline, missing client/repo, or lookup fails.
        """
        if not self.online or self.client is None or self.repo is None:
            return None
        try:
            from kaidah_id.sources.kbbi_client import lookup_kbbi

            result = lookup_kbbi(
                word=word,
                repo=self.repo,
                client=self.client,
                offline=False,
            )
            return {
                "query": result.query,
                "status": result.status,
                "standard_lemma": result.standard_lemma,
                "nonstandard_forms": result.nonstandard_forms,
                "definitions": result.definitions,
                "source_url": result.source_url,
                "from_cache": result.from_cache,
                "note": result.note,
            }
        except Exception:
            return None


def build_rule_context(
    config: AuditConfig | None = None,
    repo: KaidahRepository | None = None,
    *,
    pdf_style_limited: bool = False,
    online: bool = False,
    client: Any = None,
) -> RuleContext:
    """Construct a RuleContext populated from seed dictionaries and optional SQLite repository."""
    effective_config = config if config is not None else AuditConfig()
    nonstandard_map = load_nonstandard_seed()
    eyd_url_lookup = default_eyd_url_lookup()

    if repo is not None and repo.db_path.exists():
        try:
            db_nonstandard = repo.get_nonstandard_map()
            if db_nonstandard:
                nonstandard_map.update(db_nonstandard)
            for rule_id in list(eyd_url_lookup):
                if not rule_id.upper().startswith("EYD-"):
                    continue
                row = repo.get_eyd_rule(rule_id)
                if row is not None:
                    anchor = str(row.get("anchor_url") or "").strip()
                    if anchor.startswith("https://"):
                        eyd_url_lookup[rule_id] = anchor
        except sqlite3.Error:
            pass

    return RuleContext(
        config=effective_config,
        repo=repo,
        nonstandard_map=nonstandard_map,
        loanwords=load_loanwords_seed(),
        foreign_terms=load_foreign_terms_seed(),
        pleonasms=load_pleonasm_seed(),
        eyd_url_lookup=eyd_url_lookup,
        pdf_style_limited=pdf_style_limited,
        online=online,
        client=client,
    )


@runtime_checkable
class Rule(Protocol):
    """Protocol implemented by all deterministic prose audit rules."""

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Inspect a parsed Block under ctx and return deterministic Findings."""
        ...
