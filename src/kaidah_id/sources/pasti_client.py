# Purpose: Cache-first PASTI (Padanan Istilah) two-step session lookup client with detail parsing and quota/offline fallbacks.
# Data & Logic Flow: Computes deterministic cache key from (direction, query, match_mode, domain), checks SQLite pasti_cache, executes POST search -> PHPSESSID capture -> GET result list -> GET stateless detail pages, persists results with TTL, and serves expired cache fallback on quota or network failures.
# Key Components: PastiDirection, PastiMatchMode, PastiStatus, PastiEntry, PastiResult, build_pasti_cache_key, parse_pasti_result_ids, parse_pasti_detail_html, lookup_pasti

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import parse_qs, quote, urlsplit

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

from kaidah_id.db.repository import KaidahRepository
from kaidah_id.sources.http_client import (
    QuotaExceededError,
    RateLimitedClient,
    UpstreamNetworkError,
)

PASTI_BASE_URL = "https://pasti.kemendikdasmen.go.id"

PastiDirection = Literal["foreign", "id"]
PastiMatchMode = Literal["exact", "contains"]
PastiStatus = Literal["found", "not_found", "rate_limited", "offline"]

_DIRECTION_TO_CACHE: dict[str, str] = {
    "foreign": "foreign_to_id",
    "id": "id_to_foreign",
}
_MATCH_MODE_TO_PILIH: dict[str, str] = {
    "exact": "1",
    "contains": "3",
}
_WHITESPACE_RE = re.compile(r"\s+")
_PHPSESSID_RE = re.compile(r"PHPSESSID=([^;\s]+)", flags=re.IGNORECASE)
_DETAIL_HREF_RE = re.compile(
    r"istilah_(?:resultdet[12]?|newdetail)\.php", flags=re.IGNORECASE
)


@dataclass(frozen=True)
class PastiEntry:
    """A single structured PASTI terminology mapping entry."""

    entry_id: str
    foreign_term: str
    indonesian_term: str
    domain: str
    detail_url: str


@dataclass(frozen=True)
class PastiResult:
    """Structured result of a PASTI terminology lookup."""

    query: str
    direction: PastiDirection
    match_mode: PastiMatchMode
    domain: str
    status: PastiStatus
    entries: list[PastiEntry]
    from_cache: bool = False
    note: str = ""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_iso_utc(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _clean_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _normalize_query(term: str) -> str:
    return _clean_text(term).lower()


def _normalize_domain(domain: str) -> str:
    cleaned = _clean_text(domain)
    return cleaned if cleaned else "0"


def build_pasti_cache_key(
    direction: PastiDirection,
    query: str,
    match_mode: PastiMatchMode,
    domain: str = "0",
) -> str:
    """Compute the canonical SHA-256 cache key for a normalized PASTI lookup tuple."""
    cache_direction = _DIRECTION_TO_CACHE.get(direction)
    if cache_direction is None:
        raise ValueError(
            f"Unsupported PASTI direction '{direction}'; expected 'foreign' or 'id'."
        )
    if match_mode not in _MATCH_MODE_TO_PILIH:
        raise ValueError(
            f"Unsupported PASTI match_mode '{match_mode}'; expected 'exact' or 'contains'."
        )
    payload = "|".join(
        (
            cache_direction,
            _normalize_query(query),
            match_mode,
            _normalize_domain(domain),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _extract_phpsessid(response: httpx.Response) -> str | None:
    cookie_val = response.cookies.get("PHPSESSID")
    if cookie_val:
        return cookie_val.strip()
    for header_val in response.headers.get_list("set-cookie"):
        match = _PHPSESSID_RE.search(header_val)
        if match:
            return match.group(1).strip()
    return None


def parse_pasti_result_ids(html: str) -> list[str]:
    """Extract ordered, deduplicated PASTI entry IDs from the #hasil result section."""
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("#hasil") or soup
    entry_ids: list[str] = []
    seen: set[str] = set()

    for anchor in container.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not _DETAIL_HREF_RE.search(href):
            continue
        query_params = parse_qs(urlsplit(href).query)
        raw_ids = query_params.get("id")
        if not raw_ids:
            continue
        entry_id = raw_ids[0].strip()
        if entry_id and entry_id not in seen:
            seen.add(entry_id)
            entry_ids.append(entry_id)
    return entry_ids


def _extract_label_value(label_tag: Tag) -> str:
    """Extract the associated field value following a bold label in PASTI detail HTML."""
    cell = label_tag.find_parent(["td", "th"])
    if cell is not None:
        row = cell.find_parent("tr")
        if row is not None:
            cells = row.find_all(["td", "th"], recursive=False)
            try:
                idx = cells.index(cell)
            except ValueError:
                idx = -1
            if idx >= 0:
                for sibling_cell in cells[idx + 1 :]:
                    candidate = _clean_text(sibling_cell.get_text(" ", strip=True))
                    if candidate and candidate != ":":
                        return candidate.lstrip(":").strip()

    dt = label_tag.find_parent("dt")
    if dt is not None:
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            return _clean_text(dd.get_text(" ", strip=True)).lstrip(":").strip()

    inline_parts: list[str] = []
    for sib in label_tag.next_siblings:
        if isinstance(sib, NavigableString):
            inline_parts.append(str(sib))
        elif isinstance(sib, Tag):
            if sib.name == "br":
                inline_parts.append(" ")
            elif sib.name in ("b", "strong"):
                break
            else:
                inline_parts.append(sib.get_text(" ", strip=True))
    inline_val = _clean_text("".join(inline_parts)).lstrip(":").strip()
    if inline_val:
        return inline_val

    parent = label_tag.parent
    if isinstance(parent, Tag):
        next_block = parent.find_next_sibling()
        if isinstance(next_block, Tag):
            return _clean_text(next_block.get_text(" ", strip=True)).lstrip(":").strip()
    return ""


def parse_pasti_detail_html(
    entry_id: str,
    detail_url: str,
    html: str,
) -> PastiEntry | None:
    """Parse a stateless PASTI istilah_newdetail.php page into a PastiEntry."""
    soup = BeautifulSoup(html, "html.parser")
    foreign_term = ""
    indonesian_term = ""
    domain = ""

    for bold in soup.find_all(["b", "strong"]):
        label = _clean_text(bold.get_text(" ", strip=True)).rstrip(":").lower()
        if label == "bentuk asing" and not foreign_term:
            foreign_term = _extract_label_value(bold)
        elif label == "padanan dalam bahasa indonesia" and not indonesian_term:
            indonesian_term = _extract_label_value(bold)
        elif label == "ranah" and not domain:
            domain = _extract_label_value(bold)

    if not foreign_term and not indonesian_term:
        return None
    return PastiEntry(
        entry_id=entry_id,
        foreign_term=foreign_term,
        indonesian_term=indonesian_term,
        domain=domain,
        detail_url=detail_url,
    )


def _entries_from_cache_list(raw_results: list[dict[str, Any]]) -> list[PastiEntry]:
    entries: list[PastiEntry] = []
    for item in raw_results:
        entry_id = str(item.get("id") or item.get("entry_id") or "")
        entries.append(
            PastiEntry(
                entry_id=entry_id,
                foreign_term=str(item.get("foreign_term", "")),
                indonesian_term=str(item.get("indonesian_term", "")),
                domain=str(item.get("domain", "")),
                detail_url=str(item.get("detail_url", "")),
            )
        )
    return entries


def _entries_to_cache_list(entries: list[PastiEntry]) -> list[dict[str, str]]:
    return [
        {
            "id": entry.entry_id,
            "foreign_term": entry.foreign_term,
            "indonesian_term": entry.indonesian_term,
            "domain": entry.domain,
            "detail_url": entry.detail_url,
        }
        for entry in entries
    ]


def _cache_pasti_result(
    repo: KaidahRepository,
    cache_key: str,
    result: PastiResult,
    ttl_days: int,
) -> None:
    now = _utc_now()
    expires = now + timedelta(days=max(0, ttl_days))
    repo.put_pasti_cache(
        {
            "cache_key": cache_key,
            "direction": _DIRECTION_TO_CACHE[result.direction],
            "query": result.query,
            "match_mode": result.match_mode,
            "domain": result.domain,
            "results": _entries_to_cache_list(result.entries),
            "fetched_at": _format_iso_utc(now),
            "expires_at": _format_iso_utc(expires),
        }
    )


def _fallback_from_expired_cache(
    repo: KaidahRepository,
    cache_key: str,
    *,
    query: str,
    direction: PastiDirection,
    match_mode: PastiMatchMode,
    domain: str,
    status: Literal["rate_limited", "offline"],
    reason: str,
) -> PastiResult:
    stale = repo.get_pasti_cache(cache_key, include_expired=True)
    if stale is not None:
        entries = _entries_from_cache_list(stale["results"])
        return PastiResult(
            query=query,
            direction=direction,
            match_mode=match_mode,
            domain=domain,
            status=status,
            entries=entries,
            from_cache=True,
            note=(
                f"{reason} Serving expired cache fallback "
                f"(fetched {stale['fetched_at']})."
            ),
        )
    return PastiResult(
        query=query,
        direction=direction,
        match_mode=match_mode,
        domain=domain,
        status=status,
        entries=[],
        from_cache=False,
        note=reason,
    )


def lookup_pasti(
    term: str,
    repo: KaidahRepository,
    client: RateLimitedClient | None,
    direction: PastiDirection = "foreign",
    match_mode: PastiMatchMode = "exact",
    domain: str = "0",
    refresh: bool = False,
    offline: bool = False,
    ttl_days: int = 90,
    *,
    max_entries: int = 20,
) -> PastiResult:
    """Look up technical term equivalents in PASTI with SQLite cache-first and two-step sessions."""
    if direction not in _DIRECTION_TO_CACHE:
        raise ValueError(
            f"Unsupported PASTI direction '{direction}'; expected 'foreign' or 'id'."
        )
    if match_mode not in _MATCH_MODE_TO_PILIH:
        raise ValueError(
            f"Unsupported PASTI match_mode '{match_mode}'; expected 'exact' or 'contains'."
        )

    query = _normalize_query(term)
    normalized_domain = _normalize_domain(domain)
    if not query:
        return PastiResult(
            query="",
            direction=direction,
            match_mode=match_mode,
            domain=normalized_domain,
            status="not_found",
            entries=[],
            from_cache=False,
            note="Empty query.",
        )

    repo.init_schema()
    cache_key = build_pasti_cache_key(direction, query, match_mode, normalized_domain)

    if not refresh:
        cached = repo.get_pasti_cache(cache_key, include_expired=False)
        if cached is not None:
            entries = _entries_from_cache_list(cached["results"])
            cached_status: PastiStatus = "found" if entries else "not_found"
            return PastiResult(
                query=query,
                direction=direction,
                match_mode=match_mode,
                domain=normalized_domain,
                status=cached_status,
                entries=entries,
                from_cache=True,
                note="",
            )

    if offline or client is None:
        reason = (
            "Offline mode enabled; live PASTI lookup skipped."
            if offline
            else "No HTTP client configured for live PASTI lookup."
        )
        return _fallback_from_expired_cache(
            repo,
            cache_key,
            query=query,
            direction=direction,
            match_mode=match_mode,
            domain=normalized_domain,
            status="offline",
            reason=reason,
        )

    if direction == "foreign":
        post_url = f"{PASTI_BASE_URL}/istilah_res1.php"
        result_url = f"{PASTI_BASE_URL}/istilah_result1.php"
        form_field = "fasing"
    else:
        post_url = f"{PASTI_BASE_URL}/istilah_res2.php"
        result_url = f"{PASTI_BASE_URL}/istilah_result2.php"
        form_field = "findo"

    form_data = {
        form_field: query,
        "pilih": _MATCH_MODE_TO_PILIH[match_mode],
        "ran": normalized_domain,
    }

    try:
        post_resp = client.post(
            post_url,
            data=form_data,
            service="pasti",
            follow_redirects=False,
        )
        if post_resp.status_code == 429:
            return _fallback_from_expired_cache(
                repo,
                cache_key,
                query=query,
                direction=direction,
                match_mode=match_mode,
                domain=normalized_domain,
                status="rate_limited",
                reason="PASTI returned HTTP 429 (rate limited).",
            )
        if post_resp.status_code >= 400:
            return _fallback_from_expired_cache(
                repo,
                cache_key,
                query=query,
                direction=direction,
                match_mode=match_mode,
                domain=normalized_domain,
                status="offline",
                reason=f"PASTI search returned unexpected HTTP {post_resp.status_code}.",
            )

        phpsessid = _extract_phpsessid(post_resp)
        session_headers = {"Cookie": f"PHPSESSID={phpsessid}"} if phpsessid else None

        list_resp = client.get(result_url, service="pasti", headers=session_headers)
        if list_resp.status_code == 429:
            return _fallback_from_expired_cache(
                repo,
                cache_key,
                query=query,
                direction=direction,
                match_mode=match_mode,
                domain=normalized_domain,
                status="rate_limited",
                reason="PASTI result page returned HTTP 429 (rate limited).",
            )
        if list_resp.status_code != 200:
            return _fallback_from_expired_cache(
                repo,
                cache_key,
                query=query,
                direction=direction,
                match_mode=match_mode,
                domain=normalized_domain,
                status="offline",
                reason=f"PASTI result page returned unexpected HTTP {list_resp.status_code}.",
            )

        entry_ids = parse_pasti_result_ids(list_resp.text)[: max(0, max_entries)]
        entries: list[PastiEntry] = []
        for entry_id in entry_ids:
            detail_url = (
                f"{PASTI_BASE_URL}/istilah_newdetail.php?id={quote(entry_id, safe='')}"
            )
            detail_resp = client.get(detail_url, service="pasti")
            if detail_resp.status_code == 404:
                continue
            if detail_resp.status_code == 429:
                return _fallback_from_expired_cache(
                    repo,
                    cache_key,
                    query=query,
                    direction=direction,
                    match_mode=match_mode,
                    domain=normalized_domain,
                    status="rate_limited",
                    reason="PASTI detail page returned HTTP 429 (rate limited).",
                )
            if detail_resp.status_code != 200:
                return _fallback_from_expired_cache(
                    repo,
                    cache_key,
                    query=query,
                    direction=direction,
                    match_mode=match_mode,
                    domain=normalized_domain,
                    status="offline",
                    reason=(
                        f"PASTI detail page returned unexpected HTTP "
                        f"{detail_resp.status_code}."
                    ),
                )
            parsed_entry = parse_pasti_detail_html(
                entry_id, detail_url, detail_resp.text
            )
            if parsed_entry is not None:
                entries.append(parsed_entry)

    except QuotaExceededError as exc:
        return _fallback_from_expired_cache(
            repo,
            cache_key,
            query=query,
            direction=direction,
            match_mode=match_mode,
            domain=normalized_domain,
            status="rate_limited",
            reason=str(exc),
        )
    except UpstreamNetworkError as exc:
        fallback_status: Literal["rate_limited", "offline"] = (
            "rate_limited" if exc.status_code == 429 else "offline"
        )
        return _fallback_from_expired_cache(
            repo,
            cache_key,
            query=query,
            direction=direction,
            match_mode=match_mode,
            domain=normalized_domain,
            status=fallback_status,
            reason=str(exc),
        )

    final_status: PastiStatus = "found" if entries else "not_found"
    result = PastiResult(
        query=query,
        direction=direction,
        match_mode=match_mode,
        domain=normalized_domain,
        status=final_status,
        entries=entries,
        from_cache=False,
        note="" if entries else "No matching PASTI terms found.",
    )
    _cache_pasti_result(repo, cache_key, result, ttl_days)
    return result
