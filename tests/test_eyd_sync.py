# Purpose: Unit and offline integration tests for RateLimitedClient and the EYD V sync and diff engine.
# Data & Logic Flow: Uses sanitized XML/HTML fixtures, httpx.MockTransport, and tmp_path SQLite databases to verify URL normalization, parsing, rate limiting, quota caps, atomic syncs, diff reports, and notifications.
# Key Components: test_normalize_eyd_url_rewrites_legacy_host, test_parse_eyd_page_preserves_italics_and_clause_ids, test_rate_limited_client_enforces_interval_and_quota_cap, test_sync_eyd_writes_diff_and_notifies_only_on_change

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest

from kaidah_id.db.repository import KaidahRepository
from kaidah_id.sources.eyd_sync import (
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

FIXTURES_DIR = Path(__file__).parent / "fixtures"

TANDA_KOMA_HTML_V1 = """<!doctype html>
<html lang="id">
<body>
  <article>
    <h1 id="b-tanda-koma">B. Tanda Koma<a class="headerlink" href="#b-tanda-koma">¶</a></h1>
    <h4 id="5-tanda-koma-sebelum-kata-penghubung">5. Tanda koma digunakan sebelum kata penghubung, seperti <em>tetapi</em>, <em>melainkan</em>, dan <em>sedangkan</em>, dalam kalimat majemuk pertentangan.<a class="headerlink" href="#5-tanda-koma-sebelum-kata-penghubung">¶</a></h4>
    <div class="admonition example">
      <p class="admonition-title">Misalnya</p>
      <ul>
        <li>Saya ingin membeli kamera, <em>tetapi</em> uang saya belum cukup.</li>
      </ul>
    </div>
  </article>
</body>
</html>
"""

HURUF_MIRING_MODIFIED_HTML = """<!doctype html>
<html lang="id">
<body>
  <article>
    <h1 id="g-huruf-miring">G. Huruf Miring<a class="headerlink" href="#g-huruf-miring">¶</a></h1>
    <h4 id="1-huruf-miring-dipakai-untuk-menuliskan-judul">1. Huruf miring dipakai untuk menuliskan judul buku dan media massa (revisi 2026).<a class="headerlink" href="#1-huruf-miring-dipakai-untuk-menuliskan-judul">¶</a></h4>
    <div class="admonition example">
      <p class="admonition-title">Misalnya</p>
      <ul>
        <li>Saya sudah membaca buku <em>Salah Asuhan</em> karangan Abdoel Moeis.</li>
        <li>Artikel itu dimuat dalam jurnal <em>Linguistik Indonesia</em>.</li>
      </ul>
    </div>
  </article>
</body>
</html>
"""


@pytest.fixture
def eyd_sitemap_xml() -> str:
    return (FIXTURES_DIR / "eyd_sitemap.xml").read_text(encoding="utf-8")


@pytest.fixture
def eyd_huruf_miring_html() -> str:
    return (FIXTURES_DIR / "eyd_huruf_miring.html").read_text(encoding="utf-8")


def test_normalize_eyd_url_rewrites_legacy_host() -> None:
    assert (
        normalize_eyd_url(
            "https://ejaan.kemdikbud.go.id/eyd/penggunaan-huruf/huruf-miring/"
        )
        == "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/"
    )
    assert (
        normalize_eyd_url("http://ejaan.kemdikbud.go.id/eyd/tanda-baca/tanda-koma/#5")
        == "https://ejaan.kemendikdasmen.go.id/eyd/tanda-baca/tanda-koma/#5"
    )
    assert (
        normalize_eyd_url(
            "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/"
        )
        == "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/"
    )


def test_parse_eyd_sitemap_normalizes_legacy_hosts(eyd_sitemap_xml: str) -> None:
    urls = parse_eyd_sitemap(eyd_sitemap_xml)
    assert urls == [
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-tanda-baca/tanda-koma/",
    ]


def test_parse_eyd_page_preserves_italics_and_clause_ids(
    eyd_huruf_miring_html: str,
) -> None:
    page, rules = parse_eyd_page_html(
        "eyd/penggunaan-huruf/huruf-miring",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
        eyd_huruf_miring_html,
        "2026-11-26T00:00:00Z",
    )
    assert page["slug"] == "eyd/penggunaan-huruf/huruf-miring"
    assert page["chapter"] == "Penggunaan Huruf"
    assert page["title"] == "G. Huruf Miring"
    assert len(page["content_hash"]) == 64
    assert "¶" not in page["title"]
    assert "¶" not in page["content_markdown"]

    rule_ids = [r["rule_id"] for r in rules]
    assert rule_ids == [
        "EYD-HURUF-MIRING-1",
        "EYD-HURUF-MIRING-2",
        "EYD-HURUF-MIRING-3",
    ]

    r1 = next(r for r in rules if r["rule_id"] == "EYD-HURUF-MIRING-1")
    assert any("*Salah Asuhan*" in ex for ex in r1["examples"])
    assert r1["anchor_url"].endswith("#1-huruf-miring-dipakai-untuk-menuliskan-judul")

    r2 = next(r for r in rules if r["rule_id"] == "EYD-HURUF-MIRING-2")
    assert "**naskah tulisan tangan**" in r2["notes_markdown"]
    assert any("*abad*" in ex and "*d*" in ex for ex in r2["examples"])

    r3 = next(r for r in rules if r["rule_id"] == "EYD-HURUF-MIRING-3")
    assert any("*Garcinia mangostana*" in ex for ex in r3["examples"])
    assert any("*bhinneka tunggal ika*" in ex for ex in r3["examples"])
    assert "*throughput*" in r3["body_markdown"]


def test_rate_limited_client_enforces_interval_quota_and_retries(
    tmp_path: Path,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    now = [100.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    calls: list[tuple[str, str]] = []
    fail_once = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.url.path == "/flaky" and fail_once[0]:
            fail_once[0] = False
            return httpx.Response(503, text="Service Unavailable")
        if request.url.path == "/always-500":
            return httpx.Response(500, text="Internal Server Error")
        if request.url.path == "/conn-err":
            raise httpx.ConnectError("Connection refused", request=request)
        if request.method == "POST":
            return httpx.Response(200, text=request.content.decode("utf-8"))
        return httpx.Response(200, text="ok")

    transport = httpx.MockTransport(handler)
    with RateLimitedClient(
        repo=repo,
        min_interval_s=1.5,
        daily_caps={"kbbi": 2},
        transport=transport,
        max_retries=1,
        backoff_base_s=0.1,
        clock=fake_clock,
        sleep_fn=fake_sleep,
    ) as client:
        r1 = client.get("https://example.test/one", service="kbbi")
        assert r1.status_code == 200
        assert sleeps == []

        # Second call immediately after must sleep for min_interval_s
        r2 = client.post(
            "https://example.test/two",
            data={"fasing": "throughput"},
            service="kbbi",
        )
        assert r2.status_code == 200
        assert "fasing=throughput" in r2.text
        assert sleeps == [pytest.approx(1.5)]

        # Third call exceeds kbbi daily cap of 2 and must not hit transport
        before_calls = len(calls)
        with pytest.raises(QuotaExceededError, match=r"kbbi"):
            client.get("https://example.test/three", service="kbbi")
        assert len(calls) == before_calls

        # Uncapped service retries transient 503 and succeeds
        r_flaky = client.get("https://example.test/flaky")
        assert r_flaky.status_code == 200

        # Persistent 500 raises UpstreamNetworkError
        with pytest.raises(UpstreamNetworkError, match=r"500"):
            client.get("https://example.test/always-500")

        # Transport error raises UpstreamNetworkError
        with pytest.raises(UpstreamNetworkError, match=r"conn-err"):
            client.get("https://example.test/conn-err")


def test_sync_eyd_writes_diff_and_notifies_only_on_change(
    tmp_path: Path,
    eyd_sitemap_xml: str,
    eyd_huruf_miring_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    reports_dir = tmp_path / "sync-reports"

    state = {
        "sitemap": eyd_sitemap_xml,
        "pages": {
            "/eyd/penggunaan-huruf/huruf-miring/": eyd_huruf_miring_html,
            "/eyd/penggunaan-tanda-baca/tanda-koma/": TANDA_KOMA_HTML_V1,
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "ejaan.kemendikdasmen.go.id"
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=state["sitemap"])
        body = state["pages"].get(request.url.path)
        if body is None:
            return httpx.Response(404, text="Not found")
        return httpx.Response(200, text=body)

    notifications: list[tuple[str, str]] = []

    def fake_notifier(title: str, body: str) -> None:
        notifications.append((title, body))

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        # 1. First sync: added -> writes report, calls notifier, populates FTS
        first = sync_eyd(
            repo,
            client,
            reports_dir,
            notify=True,
            notifier=fake_notifier,
        )
        assert isinstance(first, SyncResult)
        assert first.status == "ok"
        assert first.pages_checked == 2
        assert first.pages_added == 2
        assert first.pages_changed == 0
        assert first.pages_removed == 0
        assert first.report_path is not None
        assert first.report_path.exists()
        assert len(notifications) == 1
        assert repo.search_eyd("Salah Asuhan")[0]["rule_id"] == "EYD-HURUF-MIRING-1"
        assert repo.search_eyd("tetapi")[0]["rule_id"] == "EYD-TANDA-KOMA-5"

        # 2. Second identical sync: unchanged -> no report overwrite, does not call notifier
        second = sync_eyd(
            repo,
            client,
            reports_dir,
            notify=True,
            notifier=fake_notifier,
        )
        assert second.status == "unchanged"
        assert second.pages_checked == 2
        assert second.pages_added == 0
        assert second.pages_changed == 0
        assert second.pages_removed == 0
        assert second.report_path is None
        assert len(notifications) == 1

        # 3. Third sync: modified clause + removed page -> writes diff report, calls notifier
        state["sitemap"] = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://ejaan.kemdikbud.go.id/eyd/penggunaan-huruf/huruf-miring/</loc></url>"
            "</urlset>"
        )
        state["pages"]["/eyd/penggunaan-huruf/huruf-miring/"] = (
            HURUF_MIRING_MODIFIED_HTML
        )

        third = sync_eyd(
            repo,
            client,
            reports_dir,
            notify=True,
            notifier=fake_notifier,
        )
        assert third.status == "ok"
        assert third.pages_checked == 1
        assert third.pages_added == 0
        assert third.pages_changed == 1
        assert third.pages_removed == 1
        assert third.report_path is not None
        report_text = third.report_path.read_text(encoding="utf-8")
        assert "eyd/penggunaan-huruf/huruf-miring" in report_text
        assert "eyd/penggunaan-tanda-baca/tanda-koma" in report_text
        assert "revisi 2026" in report_text
        assert "```diff" in report_text
        assert len(notifications) == 2

        # Updated FTS reflects modification and drops removed page
        assert repo.search_eyd("Linguistik Indonesia")[0]["rule_id"] == (
            "EYD-HURUF-MIRING-1"
        )
        assert repo.search_eyd("tetapi") == []


def test_sync_eyd_error_preserves_db_writes_report_and_notifies(
    tmp_path: Path,
    eyd_sitemap_xml: str,
    eyd_huruf_miring_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    reports_dir = tmp_path / "sync-reports"
    should_fail = [False]

    def handler(request: httpx.Request) -> httpx.Response:
        if should_fail[0]:
            raise httpx.ConnectError("DNS lookup failed", request=request)
        if str(request.url) == EYD_SITEMAP_URL:
            return httpx.Response(200, text=eyd_sitemap_xml)
        if request.url.path == "/eyd/penggunaan-huruf/huruf-miring/":
            return httpx.Response(200, text=eyd_huruf_miring_html)
        return httpx.Response(200, text=TANDA_KOMA_HTML_V1)

    notifications: list[tuple[str, str]] = []

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        max_retries=0,
        transport=httpx.MockTransport(handler),
    ) as client:
        ok_res = sync_eyd(repo, client, reports_dir, notify=False)
        assert ok_res.status == "ok"

        should_fail[0] = True
        err_res = sync_eyd(
            repo,
            client,
            reports_dir,
            notify=True,
            notifier=lambda title, body: notifications.append((title, body)),
        )
        assert err_res.status == "error"
        assert err_res.error_message is not None
        assert err_res.report_path is not None
        assert err_res.report_path.exists()
        assert len(notifications) == 1

        # Existing DB index must remain intact after a failed sync
        assert len(repo.list_eyd_pages()) == 2
        assert repo.search_eyd("Salah Asuhan")[0]["rule_id"] == "EYD-HURUF-MIRING-1"
        status = repo.get_status()
        assert status["last_sync"] is not None
        assert status["last_sync"]["status"] == "error"


def test_apply_eyd_sync_rolls_back_atomically_on_failure(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    page_v1 = {
        "slug": "eyd/penggunaan-huruf/huruf-miring",
        "chapter": "Penggunaan Huruf",
        "title": "G. Huruf Miring",
        "source_url": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
        "content_markdown": "v1",
        "content_hash": "hash-v1",
        "synced_at": "2026-11-26T00:00:00Z",
    }
    rule_v1 = {
        "rule_id": "EYD-HURUF-MIRING-1",
        "chapter": "Penggunaan Huruf",
        "section": "G. Huruf Miring",
        "clause_index": 1,
        "title": "1. Huruf miring",
        "body_markdown": "Versi awal stabil.",
        "examples": ["Buku *Salah Asuhan*."],
        "notes_markdown": "",
        "anchor_url": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/#1",
        "synced_at": "2026-11-26T00:00:00Z",
    }
    repo.apply_eyd_sync([(page_v1, [rule_v1])])
    assert repo.search_eyd("Versi awal")[0]["rule_id"] == "EYD-HURUF-MIRING-1"

    # Attempt an update that fails mid-transaction (duplicate rule_id primary key)
    page_v2 = {**page_v1, "content_markdown": "v2", "content_hash": "hash-v2"}
    bad_rules = [
        {**rule_v1, "body_markdown": "Versi rusak."},
        {**rule_v1, "body_markdown": "Duplikat primary key."},
    ]
    with pytest.raises(sqlite3.IntegrityError):
        repo.apply_eyd_sync([(page_v2, bad_rules)])

    # Original page, rule, and FTS5 index must remain completely unchanged
    pages = repo.list_eyd_pages()
    assert len(pages) == 1
    assert pages[0]["content_hash"] == "hash-v1"
    rule = repo.get_eyd_rule("EYD-HURUF-MIRING-1")
    assert rule is not None
    assert rule["body_markdown"] == "Versi awal stabil."
    assert repo.search_eyd("Versi awal")[0]["rule_id"] == "EYD-HURUF-MIRING-1"
    assert repo.search_eyd("rusak") == []


def test_parse_eyd_page_handles_intro_only_and_duplicate_clause_numbers() -> None:
    intro_only_html = """<!doctype html>
    <html><body><article>
      <h1 id="pengantar">Pengantar EYD V</h1>
      <p>Pedoman ini menjadi acuan baku penulisan bahasa Indonesia.</p>
    </article></body></html>
    """
    page, rules = parse_eyd_page_html(
        "eyd/pengantar",
        "https://ejaan.kemendikdasmen.go.id/eyd/pengantar/",
        intro_only_html,
        "2026-11-26T00:00:00Z",
    )
    assert page["title"] == "Pengantar EYD V"
    assert len(rules) == 1
    assert rules[0]["rule_id"] == "EYD-PENGANTAR-0"
    assert rules[0]["clause_index"] == 0

    dup_num_html = """<!doctype html>
    <html><body><article>
      <h1>A. Contoh Ganda</h1>
      <p>Ringkasan awal pasal.</p>
      <h4 id="a">1. Kaidah pertama.</h4>
      <h4 id="b">1. Kaidah kedua dengan nomor sama.</h4>
    </article></body></html>
    """
    _, dup_rules = parse_eyd_page_html(
        "eyd/penggunaan-huruf/contoh-ganda",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/contoh-ganda/",
        dup_num_html,
        "2026-11-26T00:00:00Z",
    )
    assert [r["rule_id"] for r in dup_rules] == [
        "EYD-CONTOH-GANDA-0",
        "EYD-CONTOH-GANDA-1",
        "EYD-CONTOH-GANDA-2",
    ]


def test_sync_eyd_force_and_default_notify_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    eyd_sitemap_xml: str,
    eyd_huruf_miring_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    reports_dir = tmp_path / "sync-reports"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=eyd_sitemap_xml)
        if request.url.path == "/eyd/penggunaan-huruf/huruf-miring/":
            return httpx.Response(200, text=eyd_huruf_miring_html)
        return httpx.Response(200, text=TANDA_KOMA_HTML_V1)

    sent_cmds: list[list[str]] = []
    monkeypatch.setattr(
        "kaidah_id.sources.eyd_sync.shutil.which",
        lambda name: "/usr/bin/notify-send" if name == "notify-send" else None,
    )
    monkeypatch.setattr(
        "kaidah_id.sources.eyd_sync.subprocess.run",
        lambda cmd, **kwargs: sent_cmds.append(list(cmd)),
    )

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        first = sync_eyd(repo, client, reports_dir, notify=True)
        assert first.status == "ok"
        assert len(sent_cmds) == 1
        assert sent_cmds[0][0] == "/usr/bin/notify-send"

        # Force re-sync with identical upstream content stays unchanged and silent
        forced = sync_eyd(repo, client, reports_dir, force=True, notify=True)
        assert forced.status == "unchanged"
        assert forced.report_path is None
        assert len(sent_cmds) == 1


def test_sync_eyd_unexpected_sqlite_error_records_failure_and_notifies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    eyd_sitemap_xml: str,
    eyd_huruf_miring_html: str,
) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    reports_dir = tmp_path / "sync-reports"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=eyd_sitemap_xml)
        if request.url.path == "/eyd/penggunaan-huruf/huruf-miring/":
            return httpx.Response(200, text=eyd_huruf_miring_html)
        return httpx.Response(200, text=TANDA_KOMA_HTML_V1)

    def fail_apply(
        upserts: list[tuple[dict[str, object], list[dict[str, object]]]],
        deleted_slugs: list[str] | None = None,
    ) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(repo, "apply_eyd_sync", fail_apply)
    notifications: list[tuple[str, str]] = []

    with RateLimitedClient(
        repo=repo,
        min_interval_s=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = sync_eyd(
            repo,
            client,
            reports_dir,
            notify=True,
            notifier=lambda title, body: notifications.append((title, body)),
        )

    assert result.status == "error"
    assert result.error_message == "database is locked"
    assert result.report_path is not None
    assert result.report_path.exists()
    assert "database is locked" in result.report_path.read_text(encoding="utf-8")
    assert len(notifications) == 1
    assert "database is locked" in notifications[0][1]

    status = repo.get_status()
    assert status["last_sync"] is not None
    assert status["last_sync"]["status"] == "error"
    assert status["last_sync"]["error_message"] == "database is locked"
