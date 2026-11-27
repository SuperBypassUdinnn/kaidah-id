# Purpose: SQLite DDL definitions and schema initialization for kaidah-id.
# Data & Logic Flow: Enables WAL mode and foreign keys, creates core tables and FTS5 index idempotently, and records schema version metadata.
# Key Components: SCHEMA_VERSION, SCHEMA_DDL, apply_schema

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = "1"

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eyd_pages (
    slug TEXT PRIMARY KEY,
    chapter TEXT NOT NULL,
    title TEXT NOT NULL,
    source_url TEXT NOT NULL,
    content_markdown TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eyd_rules (
    rule_id TEXT PRIMARY KEY,
    page_slug TEXT NOT NULL REFERENCES eyd_pages(slug) ON DELETE CASCADE,
    chapter TEXT NOT NULL,
    section TEXT NOT NULL,
    clause_index INTEGER NOT NULL,
    title TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    examples_json TEXT NOT NULL,
    notes_markdown TEXT NOT NULL DEFAULT '',
    anchor_url TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_eyd_rules_page_slug ON eyd_rules(page_slug);
CREATE INDEX IF NOT EXISTS idx_eyd_rules_chapter ON eyd_rules(chapter);

CREATE VIRTUAL TABLE IF NOT EXISTS eyd_rules_fts USING fts5(
    rule_id UNINDEXED,
    chapter,
    section,
    title,
    body_markdown,
    examples_text,
    content='',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS nonstandard_words (
    nonstandard TEXT PRIMARY KEY,
    standard TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    eyd_rule_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    verified_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kbbi_cache (
    lemma_query TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    standard_lemma TEXT,
    syllabification TEXT,
    nonstandard_forms_json TEXT NOT NULL DEFAULT '[]',
    definitions_json TEXT NOT NULL DEFAULT '[]',
    source_url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pasti_cache (
    cache_key TEXT PRIMARY KEY,
    direction TEXT NOT NULL,
    query TEXT NOT NULL,
    match_mode TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT '0',
    results_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    pages_checked INTEGER NOT NULL DEFAULT 0,
    pages_added INTEGER NOT NULL DEFAULT 0,
    pages_changed INTEGER NOT NULL DEFAULT 0,
    pages_removed INTEGER NOT NULL DEFAULT 0,
    report_path TEXT,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS quota_usage (
    service TEXT NOT NULL,
    usage_date TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (service, usage_date)
);
"""


def apply_schema(conn: sqlite3.Connection) -> None:
    """Initialize WAL mode, foreign keys, all tables, and schema version metadata."""
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(SCHEMA_DDL)
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (SCHEMA_VERSION,),
    )
    conn.commit()
