# Purpose: Cache-first KBBI VI Daring lookup client with HTML parsing, auto-enrichment, and quota/offline fallbacks.
# Data & Logic Flow: Checks SQLite kbbi_cache before calling RateLimitedClient, parses KBBI VI HTML into KbbiResult, caches results with TTL, upserts discovered nonstandard mappings as source='kbbi_live', and falls back to expired cache on quota or network failures.
# Key Components: KbbiStatus, KbbiResult, parse_kbbi_html, lookup_kbbi

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

from bs4 import BeautifulSoup, NavigableString, Tag

from kaidah_id.db.repository import KaidahRepository
from kaidah_id.sources.http_client import (
    QuotaExceededError,
    RateLimitedClient,
    UpstreamNetworkError,
)

KBBI_BASE_URL = "https://kbbi.kemendikdasmen.go.id"

KbbiStatus = Literal[
    "found",
    "nonstandard_redirect",
    "not_found",
    "rate_limited",
    "offline",
]

_WHITESPACE_RE = re.compile(r"\s+")
_SYLLABLE_SEP_RE = re.compile(r"[.·]")
_NONSTANDARD_SPLIT_RE = re.compile(r"[,;]")
_NOT_FOUND_MARKERS = (
    "entri tidak ditemukan",
    "tidak ditemukan dalam kbbi",
)
_RATE_LIMIT_MARKERS = (
    "batas pencarian harian",
    "kuota pencarian",
    "terlalu banyak permintaan",
)


@dataclass(frozen=True)
class KbbiResult:
    """Structured result of a KBBI VI Daring lemma lookup."""

    query: str
    status: KbbiStatus
    standard_lemma: str | None
    syllabification: str | None
    nonstandard_forms: list[str]
    definitions: list[dict[str, str]]
    source_url: str
    from_cache: bool = False
    note: str = ""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_iso_utc(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _normalize_query(word: str) -> str:
    return _WHITESPACE_RE.sub(" ", word.strip().lower())


def _clean_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _strip_syllable_markers(text: str) -> str:
    return _clean_text(_SYLLABLE_SEP_RE.sub("", text))


def _extract_headword_and_nonstandard(heading: Tag) -> tuple[str, list[str]]:
    """Extract syllabification headword and declared nonstandard forms from a KBBI h2."""
    nonstandard_forms: list[str] = []
    seen_ns: set[str] = set()

    for small in heading.find_all("small"):
        small_text = _clean_text(small.get_text(" ", strip=True))
        if "bentuk tidak baku" not in small_text.lower():
            continue
        bold_tags = small.find_all(["b", "strong"])
        raw_candidates: list[str] = []
        if bold_tags:
            for bold in bold_tags:
                raw_candidates.extend(
                    _NONSTANDARD_SPLIT_RE.split(bold.get_text(" ", strip=True))
                )
        else:
            after_label = re.sub(
                r"^.*?bentuk tidak baku\s*:?\s*",
                "",
                small_text,
                flags=re.IGNORECASE,
            )
            raw_candidates.extend(_NONSTANDARD_SPLIT_RE.split(after_label))

        for candidate in raw_candidates:
            cleaned = _strip_syllable_markers(candidate).lower()
            if cleaned and cleaned not in seen_ns:
                seen_ns.add(cleaned)
                nonstandard_forms.append(cleaned)

    headword_parts: list[str] = []
    for child in heading.children:
        if isinstance(child, Tag) and child.name in ("small", "sup", "br"):
            continue
        if isinstance(child, NavigableString):
            headword_parts.append(str(child))
        elif isinstance(child, Tag):
            for nested in child.children:
                if isinstance(nested, Tag) and nested.name in ("small", "sup"):
                    continue
                headword_parts.append(
                    nested.get_text(" ", strip=True)
                    if isinstance(nested, Tag)
                    else str(nested)
                )

    syllabification = _clean_text("".join(headword_parts))
    return syllabification, nonstandard_forms


def _extract_redirect_target(list_item: Tag) -> str | None:
    """Return the canonical lemma if a KBBI list item is a nonstandard redirect."""
    item_text = _clean_text(list_item.get_text(" ", strip=True))
    is_redirect_marker = (
        "→" in item_text
        or "->" in item_text
        or "bentuk tidak baku" in item_text.lower()
    )
    if not is_redirect_marker:
        return None

    for anchor in list_item.find_all("a", href=True):
        href = str(anchor.get("href", ""))
        if "entri/" not in href.lower():
            continue
        target_parts: list[str] = []
        for child in anchor.children:
            if isinstance(child, Tag) and child.name == "sup":
                continue
            target_parts.append(
                child.get_text(" ", strip=True)
                if isinstance(child, Tag)
                else str(child)
            )
        target = _strip_syllable_markers("".join(target_parts))
        if target:
            return target
    return None


def _parse_definition_item(list_item: Tag) -> dict[str, str] | None:
    """Extract part-of-speech badges and definition text from a KBBI list item."""
    pos_tokens: list[str] = []
    meaning_parts: list[str] = []
    saw_meaning = False

    def walk(node: Tag | NavigableString) -> None:
        nonlocal saw_meaning
        if isinstance(node, NavigableString):
            text = str(node)
            if text.strip():
                saw_meaning = True
                meaning_parts.append(text)
            elif saw_meaning and text:
                meaning_parts.append(" ")
            return

        name = (node.name or "").lower()
        if not saw_meaning and name == "span" and node.get("title"):
            token = _clean_text(node.get_text(" ", strip=True))
            if token:
                pos_tokens.append(token)
            return

        if not saw_meaning and name == "font":
            for child in node.children:
                walk(child)
            return

        text = node.get_text(" ", strip=True)
        if text:
            saw_meaning = True
            meaning_parts.append(f" {text} ")

    for child in list_item.children:
        walk(child)

    meaning = _clean_text("".join(meaning_parts))
    if not meaning:
        return None
    return {"pos": " ".join(pos_tokens), "meaning": meaning}


def parse_kbbi_html(query: str, source_url: str, html: str) -> KbbiResult:
    """Parse KBBI VI Daring entry HTML into a structured KbbiResult."""
    normalized_query = _normalize_query(query)
    soup = BeautifulSoup(html, "html.parser")
    content = (
        soup.select_one("div.body-content") or soup.find("main") or soup.body or soup
    )
    for chrome_tag in content.find_all(["nav", "header", "footer", "script", "style"]):
        chrome_tag.decompose()

    body_lower = _clean_text(content.get_text(" ", strip=True)).lower()
    if any(marker in body_lower for marker in _RATE_LIMIT_MARKERS):
        return KbbiResult(
            query=normalized_query,
            status="rate_limited",
            standard_lemma=None,
            syllabification=None,
            nonstandard_forms=[],
            definitions=[],
            source_url=source_url,
            from_cache=False,
            note="KBBI VI reported a daily lookup limit.",
        )

    headings = content.find_all("h2")
    primary_syllabification: str | None = None
    primary_lemma: str | None = None
    nonstandard_forms: list[str] = []
    seen_ns: set[str] = set()
    definitions: list[dict[str, str]] = []
    redirect_target: str | None = None

    for heading in headings:
        syllabification, forms = _extract_headword_and_nonstandard(heading)
        if not syllabification:
            continue
        if primary_syllabification is None:
            primary_syllabification = syllabification
            primary_lemma = _strip_syllable_markers(syllabification)
        for form in forms:
            if form not in seen_ns:
                seen_ns.add(form)
                nonstandard_forms.append(form)

        for sibling in heading.find_next_siblings():
            if not isinstance(sibling, Tag):
                continue
            if sibling.name in ("h2", "hr"):
                break
            if sibling.name not in ("ol", "ul"):
                continue
            for item in sibling.find_all("li", recursive=False):
                target = _extract_redirect_target(item)
                if target is not None:
                    if redirect_target is None:
                        redirect_target = target
                    continue
                parsed_def = _parse_definition_item(item)
                if parsed_def is not None:
                    definitions.append(parsed_def)

    if redirect_target is not None and not definitions:
        return KbbiResult(
            query=normalized_query,
            status="nonstandard_redirect",
            standard_lemma=redirect_target,
            syllabification=primary_syllabification,
            nonstandard_forms=[],
            definitions=[],
            source_url=source_url,
            from_cache=False,
            note=f"Nonstandard form; canonical lemma is '{redirect_target}'.",
        )

    if primary_lemma and definitions:
        return KbbiResult(
            query=normalized_query,
            status="found",
            standard_lemma=primary_lemma,
            syllabification=primary_syllabification,
            nonstandard_forms=nonstandard_forms,
            definitions=definitions,
            source_url=source_url,
            from_cache=False,
            note="",
        )

    if any(marker in body_lower for marker in _NOT_FOUND_MARKERS):
        return KbbiResult(
            query=normalized_query,
            status="not_found",
            standard_lemma=None,
            syllabification=None,
            nonstandard_forms=[],
            definitions=[],
            source_url=source_url,
            from_cache=False,
            note="Entry not found in KBBI VI.",
        )

    return KbbiResult(
        query=normalized_query,
        status="not_found",
        standard_lemma=None,
        syllabification=None,
        nonstandard_forms=[],
        definitions=[],
        source_url=source_url,
        from_cache=False,
        note="No lemma definitions found in KBBI VI response.",
    )


def _result_from_cache_row(
    row: dict[str, Any],
    *,
    status_override: KbbiStatus | None = None,
    note: str = "",
) -> KbbiResult:
    status: KbbiStatus = (
        status_override if status_override is not None else row["status"]
    )
    return KbbiResult(
        query=row["lemma_query"],
        status=status,
        standard_lemma=row["standard_lemma"],
        syllabification=row["syllabification"],
        nonstandard_forms=list(row["nonstandard_forms"]),
        definitions=list(row["definitions"]),
        source_url=row["source_url"],
        from_cache=True,
        note=note,
    )


def _fallback_from_expired_cache(
    repo: KaidahRepository,
    query: str,
    source_url: str,
    *,
    status: Literal["rate_limited", "offline"],
    reason: str,
) -> KbbiResult:
    stale = repo.get_kbbi_cache(query, include_expired=True)
    if stale is not None:
        return _result_from_cache_row(
            stale,
            status_override=status,
            note=(
                f"{reason} Serving expired cache fallback "
                f"(fetched {stale['fetched_at']}; cached status: {stale['status']})."
            ),
        )
    return KbbiResult(
        query=query,
        status=status,
        standard_lemma=None,
        syllabification=None,
        nonstandard_forms=[],
        definitions=[],
        source_url=source_url,
        from_cache=False,
        note=reason,
    )


def _cache_kbbi_result(
    repo: KaidahRepository,
    result: KbbiResult,
    ttl_days: int,
) -> None:
    now = _utc_now()
    expires = now + timedelta(days=max(0, ttl_days))
    repo.put_kbbi_cache(
        {
            "lemma_query": result.query,
            "status": result.status,
            "standard_lemma": result.standard_lemma,
            "syllabification": result.syllabification,
            "nonstandard_forms": result.nonstandard_forms,
            "definitions": result.definitions,
            "source_url": result.source_url,
            "fetched_at": _format_iso_utc(now),
            "expires_at": _format_iso_utc(expires),
        }
    )


def _auto_enrich_nonstandard(repo: KaidahRepository, result: KbbiResult) -> None:
    """Upsert KBBI-discovered nonstandard -> standard pairs without downgrading user entries."""
    if not result.standard_lemma:
        return

    standard_clean = result.standard_lemma.strip()
    if not standard_clean:
        return

    candidates: list[tuple[str, str]] = []
    if result.status == "found":
        for ns_form in result.nonstandard_forms:
            ns_key = ns_form.strip().lower()
            if ns_key and ns_key != standard_clean.lower():
                candidates.append(
                    (ns_key, f"Auto-enriched from KBBI VI ({result.source_url})")
                )
    elif result.status == "nonstandard_redirect":
        ns_key = result.query.strip().lower()
        if ns_key and ns_key != standard_clean.lower():
            candidates.append(
                (ns_key, f"Auto-enriched from KBBI VI redirect ({result.source_url})")
            )

    if not candidates:
        return

    existing_map = repo.get_nonstandard_map()
    for ns_key, note in candidates:
        existing = existing_map.get(ns_key)
        if existing is not None and existing["source"] == "user":
            continue
        eyd_rule_id = existing["eyd_rule_id"] if existing is not None else ""
        repo.upsert_nonstandard(
            nonstandard=ns_key,
            standard=standard_clean,
            note=note,
            source="kbbi_live",
            eyd_rule_id=eyd_rule_id,
        )


def lookup_kbbi(
    word: str,
    repo: KaidahRepository,
    client: RateLimitedClient | None,
    refresh: bool = False,
    offline: bool = False,
    ttl_days: int = 90,
) -> KbbiResult:
    """Look up a lemma in KBBI VI Daring with SQLite cache-first and auto-enrichment."""
    query = _normalize_query(word)
    source_url = f"{KBBI_BASE_URL}/entri/{quote(query, safe='')}"
    if not query:
        return KbbiResult(
            query="",
            status="not_found",
            standard_lemma=None,
            syllabification=None,
            nonstandard_forms=[],
            definitions=[],
            source_url=source_url,
            from_cache=False,
            note="Empty query.",
        )

    repo.init_schema()

    if not refresh:
        cached = repo.get_kbbi_cache(query, include_expired=False)
        if cached is not None:
            return _result_from_cache_row(cached)

    if offline or client is None:
        reason = (
            "Offline mode enabled; live KBBI VI lookup skipped."
            if offline
            else "No HTTP client configured for live KBBI VI lookup."
        )
        return _fallback_from_expired_cache(
            repo,
            query,
            source_url,
            status="offline",
            reason=reason,
        )

    try:
        response = client.get(source_url, service="kbbi")
    except QuotaExceededError as exc:
        return _fallback_from_expired_cache(
            repo,
            query,
            source_url,
            status="rate_limited",
            reason=str(exc),
        )
    except UpstreamNetworkError as exc:
        fallback_status: Literal["rate_limited", "offline"] = (
            "rate_limited" if exc.status_code == 429 else "offline"
        )
        return _fallback_from_expired_cache(
            repo,
            query,
            source_url,
            status=fallback_status,
            reason=str(exc),
        )

    if response.status_code == 404:
        not_found = KbbiResult(
            query=query,
            status="not_found",
            standard_lemma=None,
            syllabification=None,
            nonstandard_forms=[],
            definitions=[],
            source_url=source_url,
            from_cache=False,
            note="KBBI VI returned HTTP 404 (entry not found).",
        )
        _cache_kbbi_result(repo, not_found, ttl_days)
        return not_found

    if response.status_code == 429:
        return _fallback_from_expired_cache(
            repo,
            query,
            source_url,
            status="rate_limited",
            reason="KBBI VI returned HTTP 429 (rate limited).",
        )

    if response.status_code != 200:
        return _fallback_from_expired_cache(
            repo,
            query,
            source_url,
            status="offline",
            reason=f"KBBI VI returned unexpected HTTP {response.status_code}.",
        )

    parsed = parse_kbbi_html(query, source_url, response.text)
    if parsed.status == "rate_limited":
        return _fallback_from_expired_cache(
            repo,
            query,
            source_url,
            status="rate_limited",
            reason=parsed.note or "KBBI VI rate limit reached.",
        )

    _cache_kbbi_result(repo, parsed, ttl_days)
    if parsed.status in ("found", "nonstandard_redirect"):
        _auto_enrich_nonstandard(repo, parsed)
    return parsed
