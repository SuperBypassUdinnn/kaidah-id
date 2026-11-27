# Purpose: Offline unit and integration tests for KBBI VI and PASTI lookup clients.
# Data & Logic Flow: Uses sanitized HTML fixtures, httpx.MockTransport, and tmp_path SQLite repositories to verify parsing, caching, auto-enrichment, two-step PASTI sessions, and quota/network fallbacks.
# Key Components: test_kbbi_standard_entry_parses_caches_and_auto_enriches, test_kbbi_nonstandard_redirect_parses_and_auto_enriches, test_kbbi_cache_hit_serves_offline_without_network, test_kbbi_quota_429_and_connect_error_fallbacks, test_pasti_two_step_foreign_to_id_flow_and_caching

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from kaidah_id.db.repository import KaidahRepository
from kaidah_id.sources.http_client import RateLimitedClient
from kaidah_id.sources.kbbi_client import KbbiResult, lookup_kbbi
from kaidah_id.sources.pasti_client import (
    PastiEntry,
    PastiResult,
    build_pasti_cache_key,
    lookup_pasti,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"

PASTI_RESULT2_HTML = """<!doctype html>
<html lang="id">
<body>
  <div id="hasil">
    <table>
      <tr>
        <td>1</td>
        <td><a href="istilah_resultdet2.php?id=51078&amp;pilih=1">daya lalu</a></td>
        <td>Teknologi Informasi</td>
      </tr>
    </table>
  </div>
</body>
</html>
"""

PASTI_EMPTY_RESULT_HTML = """<!doctype html>
<html lang="id">
<body>
  <div id="hasil">
    <p>Data tidak ditemukan.</p>
  </div>
</body>
</html>
"""


@pytest.fixture
def kbbi_analisis_html() -> str:
    return (FIXTURES_DIR / "kbbi_analisis.html").read_text(encoding="utf-8")


@pytest.fixture
def kbbi_analisa_html() -> str:
    return (FIXTURES_DIR / "kbbi_analisa.html").read_text(encoding="utf-8")


@pytest.fixture
def kbbi_not_found_html() -> str:
    return (FIXTURES_DIR / "kbbi_not_found.html").read_text(encoding="utf-8")


@pytest.fixture
def pasti_result1_html() -> str:
    return (FIXTURES_DIR / "pasti_result1.html").read_text(encoding="utf-8")


@pytest.fixture
def pasti_detail_51078_html() -> str:
    return (FIXTURES_DIR / "pasti_detail_51078.html").read_text(encoding="utf-8")


def _past_iso(days_ago: int = 2) -> str:
    return (
        (datetime.now(UTC) - timedelta(days=days_ago))
        .isoformat()
        .replace("+00:00", "Z")
    )


def test_kbbi_standard_entry_parses_caches_and_auto_enriches(
    tmp_path: Path,
    kbbi_analisis_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.seed_defaults()

    requests_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(str(request.url))
        assert str(request.url) == "https://kbbi.kemendikdasmen.go.id/entri/analisis"
        return httpx.Response(200, text=kbbi_analisis_html)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = lookup_kbbi("Analisis", repo, client)

    assert isinstance(result, KbbiResult)
    assert result.query == "analisis"
    assert result.status == "found"
    assert result.standard_lemma == "analisis"
    assert result.syllabification == "a.na.li.sis"
    assert result.nonstandard_forms == ["analisa"]
    assert len(result.definitions) == 3
    assert result.definitions[0]["pos"] == "n"
    assert "penyelidikan terhadap suatu peristiwa" in result.definitions[0]["meaning"]
    assert result.definitions[1]["pos"] == "n Man"
    assert result.source_url == "https://kbbi.kemendikdasmen.go.id/entri/analisis"
    assert result.from_cache is False
    assert len(requests_seen) == 1

    # Verify SQLite kbbi_cache persistence
    cached = repo.get_kbbi_cache("analisis")
    assert cached is not None
    assert cached["status"] == "found"
    assert cached["syllabification"] == "a.na.li.sis"
    assert cached["nonstandard_forms"] == ["analisa"]

    # Verify auto-enrich upgraded/inserted nonstandard_words with source='kbbi_live'
    # while preserving seeded eyd_rule_id
    ns_map = repo.get_nonstandard_map()
    assert ns_map["analisa"]["standard"] == "analisis"
    assert ns_map["analisa"]["source"] == "kbbi_live"
    assert ns_map["analisa"]["eyd_rule_id"] == "EYD-UNSUR-SERAPAN"


def test_kbbi_nonstandard_redirect_parses_and_auto_enriches(
    tmp_path: Path,
    kbbi_analisa_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://kbbi.kemendikdasmen.go.id/entri/analisa"
        return httpx.Response(200, text=kbbi_analisa_html)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = lookup_kbbi("analisa", repo, client)

    assert result.status == "nonstandard_redirect"
    assert result.standard_lemma == "analisis"
    assert result.syllabification == "a.na.li.sa"
    assert result.from_cache is False

    ns_map = repo.get_nonstandard_map()
    assert ns_map["analisa"]["standard"] == "analisis"
    assert ns_map["analisa"]["source"] == "kbbi_live"

    cached = repo.get_kbbi_cache("analisa")
    assert cached is not None
    assert cached["status"] == "nonstandard_redirect"
    assert cached["standard_lemma"] == "analisis"


def test_kbbi_user_override_is_preserved_during_auto_enrich(
    tmp_path: Path,
    kbbi_analisa_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.upsert_nonstandard("analisa", "analisis", "custom user note", "user")

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text=kbbi_analisa_html)
        ),
    ) as client:
        result = lookup_kbbi("analisa", repo, client)

    assert result.status == "nonstandard_redirect"
    ns_entry = repo.get_nonstandard_map()["analisa"]
    assert ns_entry["source"] == "user"
    assert ns_entry["note"] == "custom user note"


def test_kbbi_not_found_html_and_http_404(
    tmp_path: Path,
    kbbi_not_found_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/katatidakada"):
            return httpx.Response(200, text=kbbi_not_found_html)
        return httpx.Response(404, text="Not Found")

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        res_html = lookup_kbbi("katatidakada", repo, client)
        res_404 = lookup_kbbi("hilangempatratus", repo, client)

    assert res_html.status == "not_found"
    assert res_html.standard_lemma is None
    assert res_html.definitions == []
    assert repo.get_kbbi_cache("katatidakada") is not None

    assert res_404.status == "not_found"
    assert res_404.standard_lemma is None
    assert repo.get_kbbi_cache("hilangempatratus") is not None


def test_kbbi_cache_hit_serves_offline_without_network(
    tmp_path: Path,
    kbbi_analisis_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    call_count = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        call_count[0] += 1
        return httpx.Response(200, text=kbbi_analisis_html)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        first = lookup_kbbi("analisis", repo, client)
        assert first.from_cache is False
        assert call_count[0] == 1

        # Second call serves from cache without hitting httpx
        second = lookup_kbbi("analisis", repo, client)
        assert second.from_cache is True
        assert second.status == "found"
        assert second.syllabification == "a.na.li.sis"
        assert call_count[0] == 1

        # Offline mode with client=None also serves cached entry
        offline_hit = lookup_kbbi("analisis", repo, None, offline=True)
        assert offline_hit.from_cache is True
        assert offline_hit.status == "found"
        assert offline_hit.standard_lemma == "analisis"

        # refresh=True bypasses cache
        refreshed = lookup_kbbi("analisis", repo, client, refresh=True)
        assert refreshed.from_cache is False
        assert call_count[0] == 2


def test_kbbi_quota_429_and_connect_error_fallbacks(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    # 1. Daily quota exceeded without cache -> rate_limited
    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        daily_caps={"kbbi": 0},
        transport=httpx.MockTransport(
            lambda _req: pytest.fail("Should not call transport when quota exceeded")
        ),
    ) as capped_client:
        res_no_cache = lookup_kbbi("sistem", repo, capped_client)
        assert res_no_cache.status == "rate_limited"
        assert res_no_cache.from_cache is False
        assert res_no_cache.standard_lemma is None
        assert res_no_cache.note

        # Seed expired cache entry for 'analisis'
        expired_ts = _past_iso(5)
        repo.put_kbbi_cache(
            {
                "lemma_query": "analisis",
                "status": "found",
                "standard_lemma": "analisis",
                "syllabification": "a.na.li.sis",
                "nonstandard_forms": ["analisa"],
                "definitions": [{"pos": "n", "meaning": "penyelidikan"}],
                "source_url": "https://kbbi.kemendikdasmen.go.id/entri/analisis",
                "fetched_at": expired_ts,
                "expires_at": expired_ts,
            }
        )
        res_stale_quota = lookup_kbbi("analisis", repo, capped_client)
        assert res_stale_quota.status == "rate_limited"
        assert res_stale_quota.from_cache is True
        assert res_stale_quota.standard_lemma == "analisis"
        assert res_stale_quota.syllabification == "a.na.li.sis"
        assert "expired" in res_stale_quota.note.lower()

    # 2. HTTP 429 from upstream -> rate_limited (and serves expired cache fallback)
    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        max_retries=0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(429, text="Too Many Requests")
        ),
    ) as rl_client:
        res_429 = lookup_kbbi("analisis", repo, rl_client)
        assert res_429.status == "rate_limited"
        assert res_429.from_cache is True
        assert res_429.standard_lemma == "analisis"
        assert "expired" in res_429.note.lower()

    # 3. httpx.ConnectError -> offline (with and without expired cache)
    def raise_connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network unreachable", request=request)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        max_retries=0,
        transport=httpx.MockTransport(raise_connect_error),
    ) as offline_client:
        res_conn_stale = lookup_kbbi("analisis", repo, offline_client)
        assert res_conn_stale.status == "offline"
        assert res_conn_stale.from_cache is True
        assert res_conn_stale.standard_lemma == "analisis"
        assert "expired" in res_conn_stale.note.lower()

        res_conn_miss = lookup_kbbi("belumada", repo, offline_client)
        assert res_conn_miss.status == "offline"
        assert res_conn_miss.from_cache is False
        assert res_conn_miss.standard_lemma is None
        assert res_conn_miss.note

    # 4. Explicit offline=True with no fresh cache serves expired cache or offline miss
    res_flag_stale = lookup_kbbi("analisis", repo, None, offline=True)
    assert res_flag_stale.status == "offline"
    assert res_flag_stale.from_cache is True
    assert res_flag_stale.standard_lemma == "analisis"

    res_flag_miss = lookup_kbbi("belumada", repo, None, offline=True)
    assert res_flag_miss.status == "offline"
    assert res_flag_miss.from_cache is False


def test_pasti_two_step_foreign_to_id_flow_and_caching(
    tmp_path: Path,
    pasti_result1_html: str,
    pasti_detail_51078_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    steps: list[tuple[str, str]] = []
    seen_form_data: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        steps.append((request.method, str(request.url)))
        if request.url.path == "/istilah_res1.php":
            assert request.method == "POST"
            form = parse_qs(request.content.decode("utf-8"))
            seen_form_data.append(form)
            return httpx.Response(
                302,
                headers={
                    "Set-Cookie": "PHPSESSID=sess-pasti-001; path=/",
                    "Location": "istilah_result1.php",
                },
            )
        if request.url.path == "/istilah_result1.php":
            assert request.method == "GET"
            assert "PHPSESSID=sess-pasti-001" in request.headers.get("cookie", "")
            return httpx.Response(200, text=pasti_result1_html)
        if request.url.path == "/istilah_newdetail.php":
            assert request.method == "GET"
            assert request.url.params.get("id") == "51078"
            return httpx.Response(200, text=pasti_detail_51078_html)
        return httpx.Response(404, text="Not Found")

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = lookup_pasti("Throughput", repo, client)

        assert isinstance(result, PastiResult)
        assert result.query == "throughput"
        assert result.direction == "foreign"
        assert result.match_mode == "exact"
        assert result.domain == "0"
        assert result.status == "found"
        assert result.from_cache is False
        assert result.entries == [
            PastiEntry(
                entry_id="51078",
                foreign_term="throughput",
                indonesian_term="daya lalu",
                domain="Teknologi Informasi",
                detail_url="https://pasti.kemendikdasmen.go.id/istilah_newdetail.php?id=51078",
            )
        ]
        assert seen_form_data == [
            {"fasing": ["throughput"], "pilih": ["1"], "ran": ["0"]}
        ]
        assert len(steps) == 3

        # Cache hit on same (direction, query, match_mode, domain) makes zero HTTP calls
        cached_result = lookup_pasti("throughput", repo, client)
        assert cached_result.from_cache is True
        assert cached_result.status == "found"
        assert cached_result.entries == result.entries
        assert len(steps) == 3

        # Different match_mode ("contains" -> pilih=3) uses a distinct cache key
        contains_result = lookup_pasti(
            "throughput",
            repo,
            client,
            match_mode="contains",
            domain="12",
        )
        assert contains_result.from_cache is False
        assert contains_result.match_mode == "contains"
        assert contains_result.domain == "12"
        assert seen_form_data[-1] == {
            "fasing": ["throughput"],
            "pilih": ["3"],
            "ran": ["12"],
        }
        assert len(steps) == 6


def test_pasti_id_to_foreign_direction(
    tmp_path: Path,
    pasti_detail_51078_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/istilah_res2.php":
            form = parse_qs(request.content.decode("utf-8"))
            assert form == {"findo": ["daya lalu"], "pilih": ["1"], "ran": ["0"]}
            return httpx.Response(
                200,
                headers={"Set-Cookie": "PHPSESSID=sess-id-002; path=/"},
                text="ok",
            )
        if request.url.path == "/istilah_result2.php":
            assert "PHPSESSID=sess-id-002" in request.headers.get("cookie", "")
            return httpx.Response(200, text=PASTI_RESULT2_HTML)
        if request.url.path == "/istilah_newdetail.php":
            return httpx.Response(200, text=pasti_detail_51078_html)
        return httpx.Response(404, text="Not Found")

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = lookup_pasti("daya lalu", repo, client, direction="id")

    assert result.status == "found"
    assert result.direction == "id"
    assert len(result.entries) == 1
    assert result.entries[0].foreign_term == "throughput"
    assert result.entries[0].indonesian_term == "daya lalu"


def test_pasti_not_found_quota_429_and_offline_fallbacks(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    # 1. Empty #hasil -> not_found and cached
    def empty_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/istilah_res1.php":
            return httpx.Response(
                200, headers={"Set-Cookie": "PHPSESSID=empty-1; path=/"}
            )
        if request.url.path == "/istilah_result1.php":
            return httpx.Response(200, text=PASTI_EMPTY_RESULT_HTML)
        return httpx.Response(404, text="Not Found")

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(empty_handler),
    ) as client:
        empty_res = lookup_pasti("nonexistentterm", repo, client)
        assert empty_res.status == "not_found"
        assert empty_res.entries == []
        assert empty_res.from_cache is False

    # 2. HTTP 404 on PASTI search or result endpoint -> offline (not cached as not_found)
    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(lambda _req: httpx.Response(404)),
    ) as client_404:
        res_404 = lookup_pasti("missing404", repo, client_404)
        assert res_404.status == "offline"
        assert res_404.from_cache is False
        assert res_404.entries == []
        assert (
            repo.get_pasti_cache(
                build_pasti_cache_key("foreign", "missing404", "exact", "0"),
                include_expired=True,
            )
            is None
        )

    def result_404_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/istilah_res1.php":
            return httpx.Response(
                200, headers={"Set-Cookie": "PHPSESSID=res404; path=/"}
            )
        return httpx.Response(404, text="Not Found")

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(result_404_handler),
    ) as client_res_404:
        res_list_404 = lookup_pasti("missinglist404", repo, client_res_404)
        assert res_list_404.status == "offline"
        assert res_list_404.from_cache is False
        assert (
            repo.get_pasti_cache(
                build_pasti_cache_key("foreign", "missinglist404", "exact", "0"),
                include_expired=True,
            )
            is None
        )

    # Seed expired PASTI cache for fallback tests
    expired_ts = _past_iso(3)
    cache_key = build_pasti_cache_key("foreign", "throughput", "exact", "0")
    repo.put_pasti_cache(
        {
            "cache_key": cache_key,
            "direction": "foreign_to_id",
            "query": "throughput",
            "match_mode": "exact",
            "domain": "0",
            "results": [
                {
                    "id": "51078",
                    "foreign_term": "throughput",
                    "indonesian_term": "daya lalu",
                    "domain": "Teknologi Informasi",
                    "detail_url": "https://pasti.kemendikdasmen.go.id/istilah_newdetail.php?id=51078",
                }
            ],
            "fetched_at": expired_ts,
            "expires_at": expired_ts,
        }
    )

    # 2b. HTTP 404 on PASTI endpoint serves expired cache as fallback when present
    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(lambda _req: httpx.Response(404)),
    ) as client_404_stale:
        res_404_stale = lookup_pasti("throughput", repo, client_404_stale)
        assert res_404_stale.status == "offline"
        assert res_404_stale.from_cache is True
        assert res_404_stale.entries[0].indonesian_term == "daya lalu"
        assert "expired" in res_404_stale.note.lower()

    # 3. QuotaExceededError -> rate_limited with expired cache fallback
    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        daily_caps={"pasti": 0},
        transport=httpx.MockTransport(lambda _req: pytest.fail("Quota should block")),
    ) as capped_client:
        res_quota = lookup_pasti("throughput", repo, capped_client)
        assert res_quota.status == "rate_limited"
        assert res_quota.from_cache is True
        assert len(res_quota.entries) == 1
        assert res_quota.entries[0].indonesian_term == "daya lalu"
        assert "expired" in res_quota.note.lower()

    # 4. HTTP 429 -> rate_limited with expired cache fallback
    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        max_retries=0,
        transport=httpx.MockTransport(lambda _req: httpx.Response(429)),
    ) as rl_client:
        res_429 = lookup_pasti("throughput", repo, rl_client)
        assert res_429.status == "rate_limited"
        assert res_429.from_cache is True
        assert "expired" in res_429.note.lower()

    # 5. httpx.ConnectError -> offline with expired cache fallback and miss
    def raise_connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        max_retries=0,
        transport=httpx.MockTransport(raise_connect),
    ) as err_client:
        res_conn = lookup_pasti("throughput", repo, err_client)
        assert res_conn.status == "offline"
        assert res_conn.from_cache is True
        assert res_conn.entries[0].entry_id == "51078"
        assert "expired" in res_conn.note.lower()

        res_miss = lookup_pasti("uncachedterm", repo, err_client)
        assert res_miss.status == "offline"
        assert res_miss.from_cache is False
        assert res_miss.entries == []
        assert res_miss.note


def test_kbbi_and_pasti_parser_and_input_edge_cases(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    # Empty queries return not_found without touching network
    assert lookup_kbbi("   ", repo, None).status == "not_found"
    assert lookup_pasti("   ", repo, None).status == "not_found"

    # Invalid PASTI parameters raise ValueError
    with pytest.raises(ValueError, match=r"Unsupported PASTI direction"):
        lookup_pasti("router", repo, None, direction="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"Unsupported PASTI match_mode"):
        lookup_pasti("router", repo, None, match_mode="regex")  # type: ignore[arg-type]

    # KBBI homonym superscripts + multiple nonstandard forms
    multi_ns_html = """<!doctype html>
    <html><body><div class="container body-content">
      <h2>a.po.tek<sup>1</sup> <br/><small>bentuk tidak baku: <b>apotik</b>, <b>a.po.tik</b></small></h2>
      <ol><li><span title="Nomina">n</span> toko tempat meramu dan menjual obat</li></ol>
    </div></body></html>
    """
    quota_page_html = """<!doctype html>
    <html><body><div class="container body-content">
      <p>Maaf, batas pencarian harian Anda telah tercapai.</p>
    </div></body></html>
    """

    def kbbi_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apotek"):
            return httpx.Response(200, text=multi_ns_html)
        return httpx.Response(200, text=quota_page_html)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(kbbi_handler),
    ) as client:
        apotek = lookup_kbbi("apotek", repo, client)
        assert apotek.status == "found"
        assert apotek.standard_lemma == "apotek"
        assert apotek.syllabification == "a.po.tek"
        assert apotek.nonstandard_forms == ["apotik"]
        assert repo.get_nonstandard_map()["apotik"]["standard"] == "apotek"

        limited = lookup_kbbi("kuotahabis", repo, client)
        assert limited.status == "rate_limited"
        assert repo.get_kbbi_cache("kuotahabis") is None

    # PASTI inline detail layout and deduplicated multiple IDs
    multi_result_html = """<!doctype html>
    <html><body>
      <div id="hasil">
        <a href="istilah_resultdet1.php?id=101">latency</a>
        <a href="istilah_resultdet1.php?id=101">latency dup</a>
        <a href="istilah_resultdet1.php?id=102">latency alt</a>
      </div>
    </body></html>
    """
    inline_detail_101 = """<!doctype html>
    <html><body>
      <p><b>Bentuk Asing</b>: latency</p>
      <p><b>Padanan dalam Bahasa Indonesia</b>: latensi</p>
      <p><b>Ranah</b>: Informatika</p>
    </body></html>
    """

    def pasti_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/istilah_res1.php":
            return httpx.Response(
                200, headers={"Set-Cookie": "PHPSESSID=multi-sess; path=/"}
            )
        if request.url.path == "/istilah_result1.php":
            return httpx.Response(200, text=multi_result_html)
        if request.url.path == "/istilah_newdetail.php":
            if request.url.params.get("id") == "101":
                return httpx.Response(200, text=inline_detail_101)
            return httpx.Response(404, text="Missing detail")
        return httpx.Response(404)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(pasti_handler),
    ) as client:
        res_multi = lookup_pasti("latency", repo, client)
        assert res_multi.status == "found"
        assert len(res_multi.entries) == 1
        assert res_multi.entries[0] == PastiEntry(
            entry_id="101",
            foreign_term="latency",
            indonesian_term="latensi",
            domain="Informatika",
            detail_url="https://pasti.kemendikdasmen.go.id/istilah_newdetail.php?id=101",
        )


def test_kbbi_auto_enrich_preserves_seeded_eyd_rule_id_on_redirect(
    tmp_path: Path,
    kbbi_analisa_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.seed_defaults()

    assert repo.get_nonstandard_map()["analisa"]["eyd_rule_id"] == "EYD-UNSUR-SERAPAN"

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text=kbbi_analisa_html)
        ),
    ) as client:
        result = lookup_kbbi("analisa", repo, client)

    assert result.status == "nonstandard_redirect"
    enriched = repo.get_nonstandard_map()["analisa"]
    assert enriched["source"] == "kbbi_live"
    assert enriched["standard"] == "analisis"
    assert enriched["eyd_rule_id"] == "EYD-UNSUR-SERAPAN"


def test_kbbi_rate_limit_and_error_pages_with_h2_are_not_misclassified(
    tmp_path: Path,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    rate_limit_with_h2 = """<!doctype html>
    <html><body><div class="container body-content">
      <h2>Pemberitahuan</h2>
      <p>Maaf, batas pencarian harian Anda telah tercapai. Silakan masuk untuk melanjutkan.</p>
    </div></body></html>
    """
    error_with_h2 = """<!doctype html>
    <html><body><div class="container body-content">
      <h2>Entri tidak ditemukan</h2>
      <p>Kata yang Anda cari tidak tersedia di KBBI VI Daring.</p>
    </div></body></html>
    """
    bare_heading_no_defs = """<!doctype html>
    <html><body><div class="container body-content">
      <h2>Gangguan Sementara</h2>
      <p>Halaman tidak menampilkan definisi lema.</p>
    </div></body></html>
    """

    expired_ts = _past_iso(4)
    repo.put_kbbi_cache(
        {
            "lemma_query": "analisis",
            "status": "found",
            "standard_lemma": "analisis",
            "syllabification": "a.na.li.sis",
            "nonstandard_forms": ["analisa"],
            "definitions": [{"pos": "n", "meaning": "penyelidikan"}],
            "source_url": "https://kbbi.kemendikdasmen.go.id/entri/analisis",
            "fetched_at": expired_ts,
            "expires_at": expired_ts,
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/analisis") or request.url.path.endswith(
            "/kuota"
        ):
            return httpx.Response(200, text=rate_limit_with_h2)
        if request.url.path.endswith("/tidakada"):
            return httpx.Response(200, text=error_with_h2)
        return httpx.Response(200, text=bare_heading_no_defs)

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        # Rate-limit HTML with <h2> without cache -> rate_limited and NOT cached
        res_rl = lookup_kbbi("kuota", repo, client)
        assert res_rl.status == "rate_limited"
        assert res_rl.from_cache is False
        assert repo.get_kbbi_cache("kuota", include_expired=True) is None

        # Rate-limit HTML with <h2> and expired cache -> rate_limited with stale fallback
        res_rl_stale = lookup_kbbi("analisis", repo, client)
        assert res_rl_stale.status == "rate_limited"
        assert res_rl_stale.from_cache is True
        assert res_rl_stale.standard_lemma == "analisis"
        assert "expired" in res_rl_stale.note.lower()
        assert repo.get_kbbi_cache("analisis", include_expired=False) is None

        # Error/not-found HTML with <h2> and no definitions -> not_found (never found)
        res_err = lookup_kbbi("tidakada", repo, client)
        assert res_err.status == "not_found"
        assert res_err.standard_lemma is None

        # Bare <h2> with no definitions -> not_found (never found)
        res_bare = lookup_kbbi("gangguan", repo, client)
        assert res_bare.status == "not_found"
        assert res_bare.standard_lemma is None


def test_http_503_fallbacks_for_kbbi_and_pasti(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    expired_ts = _past_iso(6)
    repo.put_kbbi_cache(
        {
            "lemma_query": "analisis",
            "status": "found",
            "standard_lemma": "analisis",
            "syllabification": "a.na.li.sis",
            "nonstandard_forms": ["analisa"],
            "definitions": [{"pos": "n", "meaning": "penyelidikan"}],
            "source_url": "https://kbbi.kemendikdasmen.go.id/entri/analisis",
            "fetched_at": expired_ts,
            "expires_at": expired_ts,
        }
    )
    pasti_key = build_pasti_cache_key("foreign", "throughput", "exact", "0")
    repo.put_pasti_cache(
        {
            "cache_key": pasti_key,
            "direction": "foreign_to_id",
            "query": "throughput",
            "match_mode": "exact",
            "domain": "0",
            "results": [
                {
                    "id": "51078",
                    "foreign_term": "throughput",
                    "indonesian_term": "daya lalu",
                    "domain": "Teknologi Informasi",
                    "detail_url": "https://pasti.kemendikdasmen.go.id/istilah_newdetail.php?id=51078",
                }
            ],
            "fetched_at": expired_ts,
            "expires_at": expired_ts,
        }
    )

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        max_retries=0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(503, text="Service Unavailable")
        ),
    ) as client:
        kbbi_stale = lookup_kbbi("analisis", repo, client)
        assert kbbi_stale.status == "offline"
        assert kbbi_stale.from_cache is True
        assert kbbi_stale.standard_lemma == "analisis"
        assert "expired" in kbbi_stale.note.lower()

        kbbi_miss = lookup_kbbi("serverdown", repo, client)
        assert kbbi_miss.status == "offline"
        assert kbbi_miss.from_cache is False
        assert repo.get_kbbi_cache("serverdown", include_expired=True) is None

        pasti_stale = lookup_pasti("throughput", repo, client)
        assert pasti_stale.status == "offline"
        assert pasti_stale.from_cache is True
        assert pasti_stale.entries[0].indonesian_term == "daya lalu"
        assert "expired" in pasti_stale.note.lower()

        pasti_miss = lookup_pasti("serverdown", repo, client)
        assert pasti_miss.status == "offline"
        assert pasti_miss.from_cache is False
        assert (
            repo.get_pasti_cache(
                build_pasti_cache_key("foreign", "serverdown", "exact", "0"),
                include_expired=True,
            )
            is None
        )
