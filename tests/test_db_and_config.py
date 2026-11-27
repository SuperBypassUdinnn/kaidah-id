# Purpose: Unit tests for path resolution, project configuration, seed data, and SQLite repository.
# Data & Logic Flow: Exercises kaidah_id.paths, kaidah_id.config, seed JSONs, and KaidahRepository against isolated tmp_path fixtures.
# Key Components: test_paths_respect_env_override, test_repository_schema_seed_and_fts_search, test_load_project_config_merges_toml_and_kaidahignore

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path

import pytest

from kaidah_id.config import AuditConfig, load_project_config
from kaidah_id.db.repository import KaidahRepository
from kaidah_id.paths import get_data_dir, get_db_path, get_sync_reports_dir


def test_paths_respect_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAIDAH_ID_DATA_DIR", str(tmp_path / "data"))
    assert get_data_dir() == tmp_path / "data"
    assert get_db_path() == tmp_path / "data" / "kaidah.db"
    assert get_sync_reports_dir() == tmp_path / "data" / "sync-reports"


def test_paths_fallback_to_xdg_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KAIDAH_ID_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert get_data_dir() == tmp_path / "xdg" / "kaidah-id"
    assert get_db_path() == tmp_path / "xdg" / "kaidah-id" / "kaidah.db"
    assert get_sync_reports_dir() == tmp_path / "xdg" / "kaidah-id" / "sync-reports"


def test_repository_schema_seed_and_fts_search(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.seed_defaults()

    ns = repo.get_nonstandard_map()
    assert len(ns) >= 150
    assert ns["analisa"]["standard"] == "analisis"
    assert ns["aktifitas"]["standard"] == "aktivitas"
    assert ns["resiko"]["standard"] == "risiko"
    assert ns["praktek"]["standard"] == "praktik"
    assert ns["sistim"]["standard"] == "sistem"

    # Seed must not overwrite kbbi_live entries
    repo.upsert_nonstandard("analisa", "analisis", "updated live", "kbbi_live")
    repo.seed_defaults()
    assert repo.get_nonstandard_map()["analisa"]["source"] == "kbbi_live"
    assert repo.get_nonstandard_map()["analisa"]["note"] == "updated live"

    # FTS search round-trip
    repo.upsert_eyd_page(
        "eyd/penggunaan-huruf/huruf-miring",
        "Penggunaan Huruf",
        "G. Huruf Miring",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
        "body",
        "hash1",
        "2026-11-26T00:00:00Z",
    )
    repo.replace_eyd_rules(
        "eyd/penggunaan-huruf/huruf-miring",
        [
            {
                "rule_id": "EYD-HURUF-MIRING-3",
                "chapter": "Penggunaan Huruf",
                "section": "G. Huruf Miring",
                "clause_index": 3,
                "title": "3. Huruf miring untuk bahasa asing",
                "body_markdown": "Huruf miring digunakan untuk menuliskan kata bahasa asing.",
                "examples": ["Nama ilmiah *Oryza sativa*."],
                "notes_markdown": "",
                "anchor_url": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/#3",
                "synced_at": "2026-11-26T00:00:00Z",
            }
        ],
    )
    repo.rebuild_fts()

    hits = repo.search_eyd("bahasa asing")
    assert hits and hits[0]["rule_id"] == "EYD-HURUF-MIRING-3"

    # Chapter filtering
    chapter_hits = repo.search_eyd("bahasa asing", chapter="Penggunaan Huruf")
    assert len(chapter_hits) == 1
    assert repo.search_eyd("bahasa asing", chapter="Tanda Baca") == []

    # Direct rule lookup
    rule = repo.get_eyd_rule("EYD-HURUF-MIRING-3")
    assert rule is not None
    assert rule["examples"] == ["Nama ilmiah *Oryza sativa*."]
    assert repo.get_eyd_rule("EYD-NONEXISTENT-99") is None

    # Special characters in FTS query do not raise syntax errors
    assert isinstance(repo.search_eyd("huruf-miring: (asing)? *"), list)

    # Updating page metadata must not cascade-delete existing rules
    repo.upsert_eyd_page(
        "eyd/penggunaan-huruf/huruf-miring",
        "Penggunaan Huruf",
        "G. Huruf Miring",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
        "body updated",
        "hash2",
        "2026-11-26T01:00:00Z",
    )
    assert repo.get_eyd_rule("EYD-HURUF-MIRING-3") is not None

    # Replacing rules and rebuilding FTS drops stale rules from search
    repo.replace_eyd_rules("eyd/penggunaan-huruf/huruf-miring", [])
    repo.rebuild_fts()
    assert repo.search_eyd("bahasa asing") == []

    # Verify WAL journal mode and recorded schema_version
    with sqlite3.connect(tmp_path / "kaidah.db") as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        version = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    assert str(mode).lower() == "wal"
    assert version == "1"


def test_repository_kbbi_and_pasti_cache_expiry(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()

    now = datetime.now(UTC)
    future_iso = (now + timedelta(days=90)).isoformat().replace("+00:00", "Z")
    past_iso = (now - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    now_iso = now.isoformat().replace("+00:00", "Z")

    repo.put_kbbi_cache(
        {
            "lemma_query": "Analisis",
            "status": "found",
            "standard_lemma": "analisis",
            "syllabification": "a.na.li.sis",
            "nonstandard_forms": ["analisa"],
            "definitions": [
                {"pos": "n", "meaning": "penyelidikan terhadap suatu peristiwa"}
            ],
            "source_url": "https://kbbi.kemendikdasmen.go.id/entri/analisis",
            "fetched_at": now_iso,
            "expires_at": future_iso,
        }
    )
    active = repo.get_kbbi_cache("analisis")
    assert active is not None
    assert active["standard_lemma"] == "analisis"
    assert active["nonstandard_forms"] == ["analisa"]

    repo.put_kbbi_cache(
        {
            "lemma_query": "usang",
            "status": "found",
            "standard_lemma": "usang",
            "syllabification": "u.sang",
            "nonstandard_forms": [],
            "definitions": [],
            "source_url": "https://kbbi.kemendikdasmen.go.id/entri/usang",
            "fetched_at": past_iso,
            "expires_at": past_iso,
        }
    )
    assert repo.get_kbbi_cache("usang") is None
    expired = repo.get_kbbi_cache("usang", include_expired=True)
    assert expired is not None
    assert expired["standard_lemma"] == "usang"

    repo.put_pasti_cache(
        {
            "cache_key": "key-active",
            "direction": "foreign_to_id",
            "query": "throughput",
            "match_mode": "exact",
            "domain": "0",
            "results": [
                {
                    "id": "123",
                    "foreign_term": "throughput",
                    "indonesian_term": "daya lalu",
                    "domain": "Teknologi Informasi",
                    "detail_url": "https://pasti.kemendikdasmen.go.id/istilah_newdetail.php?id=123",
                }
            ],
            "fetched_at": now_iso,
            "expires_at": future_iso,
        }
    )
    pasti_hit = repo.get_pasti_cache("key-active")
    assert pasti_hit is not None
    assert pasti_hit["results"][0]["indonesian_term"] == "daya lalu"

    repo.put_pasti_cache(
        {
            "cache_key": "key-expired",
            "direction": "foreign_to_id",
            "query": "latency",
            "match_mode": "exact",
            "domain": "0",
            "results": [],
            "fetched_at": past_iso,
            "expires_at": past_iso,
        }
    )
    assert repo.get_pasti_cache("key-expired") is None
    assert repo.get_pasti_cache("key-expired", include_expired=True) is not None


def test_repository_quota_sync_runs_and_status(tmp_path: Path) -> None:
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.seed_defaults()

    assert repo.get_quota("kbbi", "2026-11-26") == 0
    assert repo.increment_quota("kbbi", "2026-11-26") == 1
    assert repo.increment_quota("kbbi", "2026-11-26") == 2
    assert repo.get_quota("kbbi", "2026-11-26") == 2
    assert repo.get_quota("pasti", "2026-11-26") == 0

    run_id = repo.record_sync_run(
        {
            "started_at": "2026-11-26T00:00:00Z",
            "finished_at": "2026-11-26T00:00:05Z",
            "status": "ok",
            "pages_checked": 41,
            "pages_added": 41,
            "pages_changed": 0,
            "pages_removed": 0,
            "report_path": "/tmp/sync.md",
            "error_message": None,
        }
    )
    assert isinstance(run_id, int)
    assert run_id >= 1

    status = repo.get_status()
    assert status["db_path"] == str(tmp_path / "kaidah.db")
    assert status["eyd_pages_count"] == 0
    assert status["eyd_rules_count"] == 0
    assert status["nonstandard_total"] >= 150
    assert status["nonstandard_seed"] >= 150
    assert status["last_sync"] is not None
    assert status["last_sync"]["status"] == "ok"
    assert status["last_sync"]["pages_checked"] == 41


def test_load_project_config_merges_toml_and_kaidahignore(tmp_path: Path) -> None:
    (tmp_path / ".kaidah.toml").write_text(
        'profile = "formal-ketat"\n'
        'ignore_terms = ["OSPF", "USK"]\n'
        'ignore_rules = ["K-MIRING-02"]\n'
        'ignore_sections = ["Lampiran Kode"]\n',
        encoding="utf-8",
    )
    (tmp_path / ".kaidahignore").write_text(
        "# comment\n\nMikroTik\nRouterOS\n", encoding="utf-8"
    )
    sub = tmp_path / "chapters"
    sub.mkdir()
    target = sub / "bab1.md"
    target.write_text("Halo", encoding="utf-8")

    cfg = load_project_config(target)
    assert isinstance(cfg, AuditConfig)
    assert cfg.profile == "formal-ketat"
    assert {"ospf", "usk", "mikrotik", "routeros"}.issubset(cfg.ignore_terms)
    assert "K-MIRING-02" in cfg.ignore_rules
    assert "lampiran kode" in cfg.ignore_sections

    overridden = load_project_config(target, profile_override="umum")
    assert overridden.profile == "umum"


def test_load_project_config_defaults_and_validation(tmp_path: Path) -> None:
    default_cfg = load_project_config(None)
    assert default_cfg.profile == "akademik-teknis"
    assert default_cfg.ignore_terms == frozenset()
    assert default_cfg.ignore_rules == frozenset()
    assert default_cfg.ignore_sections == frozenset()

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text('profile = "invalid-profile"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"Invalid profile"):
        load_project_config(None, explicit_config=bad_toml)

    with pytest.raises(FileNotFoundError):
        load_project_config(None, explicit_config=tmp_path / "missing.toml")


def test_seed_data_files_integrity() -> None:
    data_pkg = resources.files("kaidah_id").joinpath("data")

    nonstandard = json.loads(
        (data_pkg / "nonstandard_seed.json").read_text(encoding="utf-8")
    )
    loanwords = json.loads(
        (data_pkg / "loanwords_seed.json").read_text(encoding="utf-8")
    )
    foreign_terms = json.loads(
        (data_pkg / "foreign_terms_seed.json").read_text(encoding="utf-8")
    )
    pleonasms = json.loads(
        (data_pkg / "pleonasm_seed.json").read_text(encoding="utf-8")
    )

    assert len(nonstandard) >= 150
    seen_ns: set[str] = set()
    for item in nonstandard:
        ns_key = item["nonstandard"]
        assert ns_key == ns_key.lower()
        assert ns_key != item["standard"].lower()
        assert ns_key not in seen_ns
        seen_ns.add(ns_key)

    loanword_set = {w.lower() for w in loanwords}
    foreign_set = {w.lower() for w in foreign_terms}
    assert {"algoritma", "analisis", "latensi", "sistem"}.issubset(loanword_set)
    assert "server" not in loanword_set
    assert {
        "throughput",
        "jitter",
        "bandwidth",
        "router",
        "framework",
        "server",
    }.issubset(foreign_set)
    assert loanword_set.isdisjoint(foreign_set)

    pleonasm_patterns = {item["pattern"] for item in pleonasms}
    assert {"agar supaya", "demi untuk", "para hadirin", "adalah merupakan"}.issubset(
        pleonasm_patterns
    )
