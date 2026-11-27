# Purpose: Upstream Badan Bahasa source clients and EYD V synchronization package.
# Data & Logic Flow: Re-exports rate-limited HTTP primitives, EYD V sync, KBBI VI lookup, and PASTI lookup entry points for CLI and MCP callers.
# Key Components: RateLimitedClient, QuotaExceededError, UpstreamNetworkError, SyncResult, sync_eyd, KbbiResult, lookup_kbbi, PastiEntry, PastiResult, lookup_pasti

from kaidah_id.sources.eyd_sync import (
    EYD_CANONICAL_HOST,
    EYD_SITEMAP_URL,
    SyncResult,
    normalize_eyd_url,
    parse_eyd_page_html,
    parse_eyd_sitemap,
    sync_eyd,
)
from kaidah_id.sources.http_client import (
    QuotaExceededError,
    RateLimitedClient,
    UpstreamNetworkError,
)
from kaidah_id.sources.kbbi_client import (
    KBBI_BASE_URL,
    KbbiResult,
    KbbiStatus,
    lookup_kbbi,
    parse_kbbi_html,
)
from kaidah_id.sources.pasti_client import (
    PASTI_BASE_URL,
    PastiDirection,
    PastiEntry,
    PastiMatchMode,
    PastiResult,
    PastiStatus,
    build_pasti_cache_key,
    lookup_pasti,
    parse_pasti_detail_html,
    parse_pasti_result_ids,
)

__all__ = [
    "EYD_CANONICAL_HOST",
    "EYD_SITEMAP_URL",
    "KBBI_BASE_URL",
    "PASTI_BASE_URL",
    "KbbiResult",
    "KbbiStatus",
    "PastiDirection",
    "PastiEntry",
    "PastiMatchMode",
    "PastiResult",
    "PastiStatus",
    "QuotaExceededError",
    "RateLimitedClient",
    "SyncResult",
    "UpstreamNetworkError",
    "build_pasti_cache_key",
    "lookup_kbbi",
    "lookup_pasti",
    "normalize_eyd_url",
    "parse_eyd_page_html",
    "parse_eyd_sitemap",
    "parse_kbbi_html",
    "parse_pasti_detail_html",
    "parse_pasti_result_ids",
    "sync_eyd",
]
