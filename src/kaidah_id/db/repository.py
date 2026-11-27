# Purpose: Typed SQLite and FTS5 repository for EYD V rules, dictionaries, lookup caches, sync logs, and quotas.
# Data & Logic Flow: Opens per-operation SQLite connections with WAL and foreign keys, executes parameterized CRUD/FTS5 queries, and returns normalized dictionaries.
# Key Components: KaidahRepository

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from kaidah_id.db.schema import apply_schema

_FTS_TOKEN_RE = re.compile(r"\w+", flags=re.UNICODE)


def _utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as ISO-8601 with trailing Z."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _utc_today_str() -> str:
    """Return the current UTC date formatted as YYYY-MM-DD."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _parse_iso_utc(timestamp: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string (supporting trailing Z)."""
    normalized = timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _build_fts_match(query: str, *, operator: str = " ") -> str:
    """Convert raw user query text into a safe FTS5 MATCH expression."""
    tokens = _FTS_TOKEN_RE.findall(query)
    if not tokens:
        return ""
    quoted = [f'"{token}"' for token in tokens]
    return operator.join(quoted)


def _row_to_rule_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a joined or direct eyd_rules SQLite row into a plain dictionary."""
    result: dict[str, Any] = {
        "rule_id": row["rule_id"],
        "page_slug": row["page_slug"],
        "chapter": row["chapter"],
        "section": row["section"],
        "clause_index": row["clause_index"],
        "title": row["title"],
        "body_markdown": row["body_markdown"],
        "examples": json.loads(row["examples_json"]),
        "notes_markdown": row["notes_markdown"],
        "anchor_url": row["anchor_url"],
        "synced_at": row["synced_at"],
    }
    if "rank" in row.keys():
        result["rank"] = float(row["rank"])
    return result


class KaidahRepository:
    """Persistence gateway for EYD V content, nonstandard dictionaries, caches, and sync metadata."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        """Create database tables, indexes, and FTS5 virtual table if absent."""
        with self._connection() as conn:
            apply_schema(conn)

    def seed_defaults(self) -> int:
        """Load curated nonstandard seed pairs using INSERT OR IGNORE to protect live/user entries."""
        seed_resource = resources.files("kaidah_id").joinpath(
            "data", "nonstandard_seed.json"
        )
        entries: list[dict[str, str]] = json.loads(
            seed_resource.read_text(encoding="utf-8")
        )
        now_iso = _utc_now_iso()
        rows = [
            (
                entry["nonstandard"].strip().lower(),
                entry["standard"].strip(),
                entry.get("note", ""),
                entry.get("eyd_rule_id", ""),
                "seed",
                now_iso,
            )
            for entry in entries
        ]
        with self._connection() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO nonstandard_words (
                    nonstandard, standard, note, eyd_rule_id, source, verified_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return conn.total_changes - before

    @staticmethod
    def _upsert_eyd_page_conn(
        conn: sqlite3.Connection,
        slug: str,
        chapter: str,
        title: str,
        source_url: str,
        content_markdown: str,
        content_hash: str,
        synced_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO eyd_pages (
                slug, chapter, title, source_url, content_markdown, content_hash, synced_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                chapter = excluded.chapter,
                title = excluded.title,
                source_url = excluded.source_url,
                content_markdown = excluded.content_markdown,
                content_hash = excluded.content_hash,
                synced_at = excluded.synced_at
            """,
            (
                slug,
                chapter,
                title,
                source_url,
                content_markdown,
                content_hash,
                synced_at,
            ),
        )

    @staticmethod
    def _replace_eyd_rules_conn(
        conn: sqlite3.Connection,
        page_slug: str,
        rules: list[dict[str, Any]],
    ) -> None:
        rows = []
        for rule in rules:
            if "examples_json" in rule:
                examples_json = str(rule["examples_json"])
            else:
                examples_json = json.dumps(rule.get("examples", []), ensure_ascii=False)
            rows.append(
                (
                    rule["rule_id"],
                    page_slug,
                    rule["chapter"],
                    rule["section"],
                    int(rule["clause_index"]),
                    rule["title"],
                    rule["body_markdown"],
                    examples_json,
                    rule.get("notes_markdown", ""),
                    rule["anchor_url"],
                    rule["synced_at"],
                )
            )
        conn.execute("DELETE FROM eyd_rules WHERE page_slug = ?", (page_slug,))
        conn.executemany(
            """
            INSERT INTO eyd_rules (
                rule_id, page_slug, chapter, section, clause_index,
                title, body_markdown, examples_json, notes_markdown,
                anchor_url, synced_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    @staticmethod
    def _rebuild_fts_conn(conn: sqlite3.Connection) -> None:
        conn.execute("INSERT INTO eyd_rules_fts(eyd_rules_fts) VALUES('delete-all')")
        rows = conn.execute(
            """
            SELECT rowid, rule_id, chapter, section, title, body_markdown, examples_json
            FROM eyd_rules
            """
        ).fetchall()
        fts_rows = []
        for row in rows:
            examples = json.loads(row["examples_json"])
            examples_text = "\n".join(str(item) for item in examples)
            fts_rows.append(
                (
                    row["rowid"],
                    row["rule_id"],
                    row["chapter"],
                    row["section"],
                    row["title"],
                    row["body_markdown"],
                    examples_text,
                )
            )
        conn.executemany(
            """
            INSERT INTO eyd_rules_fts (
                rowid, rule_id, chapter, section, title, body_markdown, examples_text
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            fts_rows,
        )

    def list_eyd_pages(self) -> list[dict[str, Any]]:
        """Return all stored EYD V pages ordered by slug."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT slug, chapter, title, source_url, content_markdown, content_hash, synced_at
                FROM eyd_pages
                ORDER BY slug ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_eyd_page(
        self,
        slug: str,
        chapter: str,
        title: str,
        source_url: str,
        content_markdown: str,
        content_hash: str,
        synced_at: str,
    ) -> None:
        """Insert or update a crawled EYD V page without triggering cascade deletes."""
        with self._connection() as conn:
            self._upsert_eyd_page_conn(
                conn,
                slug,
                chapter,
                title,
                source_url,
                content_markdown,
                content_hash,
                synced_at,
            )

    def replace_eyd_rules(self, page_slug: str, rules: list[dict[str, Any]]) -> None:
        """Replace all extracted rule clauses belonging to a single EYD V page."""
        with self._connection() as conn:
            self._replace_eyd_rules_conn(conn, page_slug, rules)

    def rebuild_fts(self) -> None:
        """Atomically rebuild the contentless FTS5 index from eyd_rules."""
        with self._connection() as conn:
            self._rebuild_fts_conn(conn)

    def apply_eyd_sync(
        self,
        upserts: list[tuple[dict[str, Any], list[dict[str, Any]]]],
        deleted_slugs: list[str] | None = None,
    ) -> None:
        """Apply EYD V page/rule updates, deletions, and FTS5 rebuild in one atomic transaction."""
        with self._connection() as conn:
            for slug in deleted_slugs or ():
                conn.execute("DELETE FROM eyd_pages WHERE slug = ?", (slug,))
            for page, rules in upserts:
                self._upsert_eyd_page_conn(
                    conn,
                    page["slug"],
                    page["chapter"],
                    page["title"],
                    page["source_url"],
                    page["content_markdown"],
                    page["content_hash"],
                    page["synced_at"],
                )
                self._replace_eyd_rules_conn(conn, page["slug"], rules)
            self._rebuild_fts_conn(conn)

    def search_eyd(
        self,
        query: str,
        chapter: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search indexed EYD V rules via FTS5 with BM25 ranking and optional chapter filter."""
        if limit <= 0:
            return []
        and_match = _build_fts_match(query, operator=" ")
        if not and_match:
            return []

        rows = self._run_fts_query(and_match, chapter=chapter, limit=limit)
        if not rows:
            or_match = _build_fts_match(query, operator=" OR ")
            if or_match != and_match:
                rows = self._run_fts_query(or_match, chapter=chapter, limit=limit)
        return [_row_to_rule_dict(row) for row in rows]

    def _run_fts_query(
        self,
        match_expr: str,
        *,
        chapter: str | None,
        limit: int,
    ) -> list[sqlite3.Row]:
        sql = """
            SELECT
                r.rule_id, r.page_slug, r.chapter, r.section, r.clause_index,
                r.title, r.body_markdown, r.examples_json, r.notes_markdown,
                r.anchor_url, r.synced_at, bm25(eyd_rules_fts) AS rank
            FROM eyd_rules_fts
            JOIN eyd_rules AS r ON r.rowid = eyd_rules_fts.rowid
            WHERE eyd_rules_fts MATCH ?
        """
        params: list[Any] = [match_expr]
        if chapter is not None:
            sql += " AND LOWER(r.chapter) = LOWER(?)"
            params.append(chapter.strip())
        sql += " ORDER BY rank ASC, r.clause_index ASC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            return conn.execute(sql, params).fetchall()

    def get_eyd_rule(self, rule_id: str) -> dict[str, Any] | None:
        """Fetch a single EYD V rule by its stable rule_id."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT
                    rule_id, page_slug, chapter, section, clause_index,
                    title, body_markdown, examples_json, notes_markdown,
                    anchor_url, synced_at
                FROM eyd_rules
                WHERE UPPER(rule_id) = UPPER(?)
                """,
                (rule_id.strip(),),
            ).fetchone()
        return _row_to_rule_dict(row) if row is not None else None

    def get_nonstandard_map(self) -> dict[str, dict[str, str]]:
        """Return all nonstandard -> standard dictionary entries keyed by lowercased nonstandard form."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT nonstandard, standard, note, eyd_rule_id, source, verified_at
                FROM nonstandard_words
                """
            ).fetchall()
        return {
            row["nonstandard"]: {
                "nonstandard": row["nonstandard"],
                "standard": row["standard"],
                "note": row["note"],
                "eyd_rule_id": row["eyd_rule_id"],
                "source": row["source"],
                "verified_at": row["verified_at"],
            }
            for row in rows
        }

    def upsert_nonstandard(
        self,
        nonstandard: str,
        standard: str,
        note: str,
        source: str,
        eyd_rule_id: str = "",
    ) -> None:
        """Insert or update a nonstandard -> standard mapping."""
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO nonstandard_words (
                    nonstandard, standard, note, eyd_rule_id, source, verified_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(nonstandard) DO UPDATE SET
                    standard = excluded.standard,
                    note = excluded.note,
                    eyd_rule_id = excluded.eyd_rule_id,
                    source = excluded.source,
                    verified_at = excluded.verified_at
                """,
                (
                    nonstandard.strip().lower(),
                    standard.strip(),
                    note,
                    eyd_rule_id,
                    source,
                    _utc_now_iso(),
                ),
            )

    def get_kbbi_cache(
        self,
        lemma: str,
        include_expired: bool = False,
    ) -> dict[str, Any] | None:
        """Fetch a cached KBBI VI entry, honoring expiry unless include_expired is True."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT
                    lemma_query, status, standard_lemma, syllabification,
                    nonstandard_forms_json, definitions_json, source_url,
                    fetched_at, expires_at
                FROM kbbi_cache
                WHERE lemma_query = ?
                """,
                (lemma.strip().lower(),),
            ).fetchone()
        if row is None:
            return None
        if not include_expired and _parse_iso_utc(row["expires_at"]) <= datetime.now(
            UTC
        ):
            return None
        return {
            "lemma_query": row["lemma_query"],
            "status": row["status"],
            "standard_lemma": row["standard_lemma"],
            "syllabification": row["syllabification"],
            "nonstandard_forms": json.loads(row["nonstandard_forms_json"]),
            "definitions": json.loads(row["definitions_json"]),
            "source_url": row["source_url"],
            "fetched_at": row["fetched_at"],
            "expires_at": row["expires_at"],
        }

    def put_kbbi_cache(self, entry: dict[str, Any]) -> None:
        """Insert or update a KBBI VI lookup cache entry."""
        if "nonstandard_forms_json" in entry:
            nonstandard_forms_json = str(entry["nonstandard_forms_json"])
        else:
            nonstandard_forms_json = json.dumps(
                entry.get("nonstandard_forms", []), ensure_ascii=False
            )
        if "definitions_json" in entry:
            definitions_json = str(entry["definitions_json"])
        else:
            definitions_json = json.dumps(
                entry.get("definitions", []), ensure_ascii=False
            )

        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO kbbi_cache (
                    lemma_query, status, standard_lemma, syllabification,
                    nonstandard_forms_json, definitions_json, source_url,
                    fetched_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lemma_query) DO UPDATE SET
                    status = excluded.status,
                    standard_lemma = excluded.standard_lemma,
                    syllabification = excluded.syllabification,
                    nonstandard_forms_json = excluded.nonstandard_forms_json,
                    definitions_json = excluded.definitions_json,
                    source_url = excluded.source_url,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (
                    entry["lemma_query"].strip().lower(),
                    entry["status"],
                    entry.get("standard_lemma"),
                    entry.get("syllabification"),
                    nonstandard_forms_json,
                    definitions_json,
                    entry["source_url"],
                    entry["fetched_at"],
                    entry["expires_at"],
                ),
            )

    def get_pasti_cache(
        self,
        cache_key: str,
        include_expired: bool = False,
    ) -> dict[str, Any] | None:
        """Fetch a cached PASTI lookup entry, honoring expiry unless include_expired is True."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT
                    cache_key, direction, query, match_mode, domain,
                    results_json, fetched_at, expires_at
                FROM pasti_cache
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        if not include_expired and _parse_iso_utc(row["expires_at"]) <= datetime.now(
            UTC
        ):
            return None
        return {
            "cache_key": row["cache_key"],
            "direction": row["direction"],
            "query": row["query"],
            "match_mode": row["match_mode"],
            "domain": row["domain"],
            "results": json.loads(row["results_json"]),
            "fetched_at": row["fetched_at"],
            "expires_at": row["expires_at"],
        }

    def put_pasti_cache(self, entry: dict[str, Any]) -> None:
        """Insert or update a PASTI lookup cache entry."""
        if "results_json" in entry:
            results_json = str(entry["results_json"])
        else:
            results_json = json.dumps(entry.get("results", []), ensure_ascii=False)

        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO pasti_cache (
                    cache_key, direction, query, match_mode, domain,
                    results_json, fetched_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    direction = excluded.direction,
                    query = excluded.query,
                    match_mode = excluded.match_mode,
                    domain = excluded.domain,
                    results_json = excluded.results_json,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (
                    entry["cache_key"],
                    entry["direction"],
                    entry["query"],
                    entry["match_mode"],
                    entry.get("domain", "0"),
                    results_json,
                    entry["fetched_at"],
                    entry["expires_at"],
                ),
            )

    def increment_quota(self, service: str, date_str: str) -> int:
        """Atomically increment daily request counter for an upstream service and return new count."""
        with self._connection() as conn:
            row = conn.execute(
                """
                INSERT INTO quota_usage (service, usage_date, request_count)
                VALUES (?, ?, 1)
                ON CONFLICT(service, usage_date)
                DO UPDATE SET request_count = request_count + 1
                RETURNING request_count
                """,
                (service, date_str),
            ).fetchone()
        return int(row["request_count"])

    def get_quota(self, service: str, date_str: str) -> int:
        """Return the recorded daily request count for an upstream service."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT request_count
                FROM quota_usage
                WHERE service = ? AND usage_date = ?
                """,
                (service, date_str),
            ).fetchone()
        return int(row["request_count"]) if row is not None else 0

    def record_sync_run(self, run: dict[str, Any]) -> int:
        """Persist an EYD V sync audit record and return its autoincremented id."""
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO sync_runs (
                    started_at, finished_at, status,
                    pages_checked, pages_added, pages_changed, pages_removed,
                    report_path, error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run["started_at"],
                    run.get("finished_at"),
                    run["status"],
                    int(run.get("pages_checked", 0)),
                    int(run.get("pages_added", 0)),
                    int(run.get("pages_changed", 0)),
                    int(run.get("pages_removed", 0)),
                    run.get("report_path"),
                    run.get("error_message"),
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def list_sync_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent EYD V sync runs ordered newest first."""
        safe_limit = max(1, int(limit))
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    id, started_at, finished_at, status,
                    pages_checked, pages_added, pages_changed, pages_removed,
                    report_path, error_message
                FROM sync_runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_status(self) -> dict[str, Any]:
        """Return a summary of database counts, sync state, and today's upstream quota usage."""
        today = _utc_today_str()
        with self._connection() as conn:
            pages_count = int(
                conn.execute("SELECT COUNT(*) FROM eyd_pages").fetchone()[0]
            )
            rules_count = int(
                conn.execute("SELECT COUNT(*) FROM eyd_rules").fetchone()[0]
            )
            kbbi_count = int(
                conn.execute("SELECT COUNT(*) FROM kbbi_cache").fetchone()[0]
            )
            pasti_count = int(
                conn.execute("SELECT COUNT(*) FROM pasti_cache").fetchone()[0]
            )

            source_rows = conn.execute(
                "SELECT source, COUNT(*) AS cnt FROM nonstandard_words GROUP BY source"
            ).fetchall()
            source_counts = {row["source"]: int(row["cnt"]) for row in source_rows}

            last_sync_row = conn.execute(
                """
                SELECT
                    id, started_at, finished_at, status,
                    pages_checked, pages_added, pages_changed, pages_removed,
                    report_path, error_message
                FROM sync_runs
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()

            quota_rows = conn.execute(
                "SELECT service, request_count FROM quota_usage WHERE usage_date = ?",
                (today,),
            ).fetchall()
            quota_map = {
                row["service"]: int(row["request_count"]) for row in quota_rows
            }

        last_sync = dict(last_sync_row) if last_sync_row is not None else None
        nonstandard_seed = source_counts.get("seed", 0)
        nonstandard_kbbi_live = source_counts.get("kbbi_live", 0)
        nonstandard_user = source_counts.get("user", 0)

        return {
            "db_path": str(self.db_path),
            "db_exists": self.db_path.exists(),
            "eyd_pages_count": pages_count,
            "eyd_rules_count": rules_count,
            "nonstandard_total": sum(source_counts.values()),
            "nonstandard_seed": nonstandard_seed,
            "nonstandard_kbbi_live": nonstandard_kbbi_live,
            "nonstandard_user": nonstandard_user,
            "kbbi_cache_count": kbbi_count,
            "pasti_cache_count": pasti_count,
            "last_sync": last_sync,
            "quota_today": {
                "date": today,
                "kbbi": quota_map.get("kbbi", 0),
                "pasti": quota_map.get("pasti", 0),
            },
        }
