# kaidah-id Database Schema Specification

Single source of truth for database schema design, migrations, and indexing strategies.

- **Database Engine**: `sqlite`
- **File Path**: `${KAIDAH_ID_DATA_DIR:-~/.local/share/kaidah-id}/kaidah.db`
- **Pragmas**: `journal_mode=WAL`, `foreign_keys=ON`

## 1. Migration Discipline
1. Never edit a committed `.sql` migration file; always author a new forward migration.
2. Every migration must provide both `UP` and `DOWN` (or reversible) logic.
3. Keep column naming conventions strictly snake_case (`created_at`, `updated_at`).

## 2. Core Entities & Tables

### `schema_meta`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `key` | TEXT | PRIMARY KEY | Metadata key |
| `value` | TEXT | NOT NULL | Metadata value |

### `eyd_pages`
Raw crawled EYD V pages for content hashing & diff generation.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `slug` | TEXT | PRIMARY KEY | e.g. `eyd/penggunaan-huruf/huruf-miring` |
| `chapter` | TEXT | NOT NULL | e.g. `Penggunaan Huruf` |
| `title` | TEXT | NOT NULL | e.g. `G. Huruf Miring` |
| `source_url` | TEXT | NOT NULL | Normalized `https://ejaan.kemendikdasmen.go.id/...` |
| `content_markdown` | TEXT | NOT NULL | Normalized Markdown content |
| `content_hash` | TEXT | NOT NULL | SHA-256 hex of normalized markdown |
| `synced_at` | TEXT | NOT NULL | ISO-8601 UTC timestamp |

### `eyd_rules`
Granular rule clauses extracted from `eyd_pages`.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `rule_id` | TEXT | PRIMARY KEY | Stable slug e.g. `EYD-HURUF-MIRING-1` |
| `page_slug` | TEXT | NOT NULL, FK | References `eyd_pages(slug)` ON DELETE CASCADE |
| `chapter` | TEXT | NOT NULL | Chapter name |
| `section` | TEXT | NOT NULL | Section name |
| `clause_index` | INTEGER | NOT NULL | 0 for page intro, 1..N for numbered clauses |
| `title` | TEXT | NOT NULL | Clause title |
| `body_markdown` | TEXT | NOT NULL | Clause body in Markdown |
| `examples_json` | TEXT | NOT NULL | JSON array of example strings (preserving `*italic*`/`**bold**`) |
| `notes_markdown` | TEXT | NOT NULL DEFAULT '' | Additional notes in Markdown |
| `anchor_url` | TEXT | NOT NULL | Official URL with anchor |
| `synced_at` | TEXT | NOT NULL | ISO-8601 UTC timestamp |

### `eyd_rules_fts`
Contentless FTS5 virtual table for full-text search over rules.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `rule_id` | TEXT | UNINDEXED | Stable rule ID |
| `chapter` | TEXT | | Chapter name |
| `section` | TEXT | | Section name |
| `title` | TEXT | | Clause title |
| `body_markdown` | TEXT | | Clause body |
| `examples_text` | TEXT | | Concatenated examples |

Configuration: `tokenize='unicode61 remove_diacritics 2'`

### `nonstandard_words`
Local nonstandard → standard dictionary (seed + auto-enriched from KBBI VI live lookups).

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `nonstandard` | TEXT | PRIMARY KEY | Lowercased nonstandard form |
| `standard` | TEXT | NOT NULL | Canonical standard form |
| `note` | TEXT | NOT NULL DEFAULT '' | Source note |
| `eyd_rule_id` | TEXT | NOT NULL DEFAULT '' | Related EYD rule ID |
| `source` | TEXT | NOT NULL | `seed` \| `kbbi_live` \| `user` |
| `verified_at` | TEXT | NOT NULL | ISO-8601 UTC timestamp |

### `kbbi_cache`
KBBI VI Daring lookup cache with 90-day TTL.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `lemma_query` | TEXT | PRIMARY KEY | Lowercased query term |
| `status` | TEXT | NOT NULL | `found` \| `nonstandard_redirect` \| `not_found` |
| `standard_lemma` | TEXT | | Canonical lemma (e.g. `analisis`) |
| `syllabification` | TEXT | | e.g. `a.na.li.sis` |
| `nonstandard_forms_json` | TEXT | NOT NULL DEFAULT `[]` | JSON array of nonstandard forms |
| `definitions_json` | TEXT | NOT NULL DEFAULT `[]` | JSON array of `{pos, meaning}` |
| `source_url` | TEXT | NOT NULL | KBBI VI entry URL |
| `fetched_at` | TEXT | NOT NULL | ISO-8601 UTC timestamp |
| `expires_at` | TEXT | NOT NULL | `fetched_at + 90 days` |

### `pasti_cache`
PASTI lookup cache with 90-day TTL.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `cache_key` | TEXT | PRIMARY KEY | SHA-256 of `(direction\|query\|match_mode\|domain)` |
| `direction` | TEXT | NOT NULL | `foreign_to_id` \| `id_to_foreign` |
| `query` | TEXT | NOT NULL | Normalized query term |
| `match_mode` | TEXT | NOT NULL | `exact` \| `contains` |
| `domain` | TEXT | NOT NULL DEFAULT `0` | Domain/ranah filter |
| `results_json` | TEXT | NOT NULL | JSON array of result entries |
| `fetched_at` | TEXT | NOT NULL | ISO-8601 UTC timestamp |
| `expires_at` | TEXT | NOT NULL | `fetched_at + 90 days` |

### `sync_runs`
Sync audit trail for EYD V synchronization runs.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | INTEGER | PRIMARY KEY AUTOINCREMENT | Auto-incrementing ID |
| `started_at` | TEXT | NOT NULL | ISO-8601 UTC start timestamp |
| `finished_at` | TEXT | | ISO-8601 UTC finish timestamp |
| `status` | TEXT | NOT NULL | `ok` \| `unchanged` \| `error` |
| `pages_checked` | INTEGER | NOT NULL DEFAULT 0 | Pages checked |
| `pages_added` | INTEGER | NOT NULL DEFAULT 0 | Pages added |
| `pages_changed` | INTEGER | NOT NULL DEFAULT 0 | Pages changed |
| `pages_removed` | INTEGER | NOT NULL DEFAULT 0 | Pages removed |
| `report_path` | TEXT | | Path to Markdown diff report |
| `error_message` | TEXT | | Error message if status = `error` |

### `quota_usage`
Daily upstream quota tracker for KBBI and PASTI.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `service` | TEXT | NOT NULL, PK | `kbbi` \| `pasti` |
| `usage_date` | TEXT | NOT NULL, PK | `YYYY-MM-DD` (UTC) |
| `request_count` | INTEGER | NOT NULL DEFAULT 0 | Request count for the day |

Primary Key: `(service, usage_date)`

## 3. Auto-Enrich & Seed Invariants

1. On database initialization, `nonstandard_seed.json` is seeded using `INSERT OR IGNORE` so user overrides and newer `kbbi_live` entries are never downgraded.
2. Whenever `kbbi_client.lookup(word)` receives a live HTTP 200 entry:
   - If the entry is a standard lemma declaring `bentuk tidak baku: X, Y`, each nonstandard form is upserted into `nonstandard_words` with `source='kbbi_live'`.
   - If the entry redirects (`-> <standard>`), `(word, standard)` is upserted with `source='kbbi_live'`.
3. `eyd_rules_fts` is rebuilt atomically inside the same SQLite transaction as `eyd_pages`/`eyd_rules` during `sync`, so readers never see a partially synced index.