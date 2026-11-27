# kaidah-id Architecture & Design Specification

**Status:** Approved (via `grill-me`, 2026-11-26)
**Repository:** `~/.clone/Github/SuperBypassUdinnn/kaidah-id`
**Runtime:** Python 3.12+ (`uv`) + SQLite 3 (FTS5)
**Data Directory:** `${XDG_DATA_HOME:-~/.local/share}/kaidah-id/` (overridable via `KAIDAH_ID_DATA_DIR`)

---

## 1. Overview and Goals

`kaidah-id` is a standalone Indonesian language standards toolkit and mechanical auditor built for both human writers and AI coding/writing agents. It solves two recurring problems when auditing formal Indonesian reports (academic, engineering, and institutional documents):

1. **Unverified model memory:** LLMs frequently mix obsolete PUEBI conventions with current EYD V rules, misremember standard vs non-standard KBBI forms, or guess official technical equivalents.
2. **Inconsistent full-document LLM audits:** Asking an agent to proofread a 30-page report purely through RAG lookups is slow, token-heavy, and prone to missing mechanical punctuation, spacing, italicization, and non-standard spelling defects.

`kaidah-id` addresses both through a **hybrid architecture**:

- **Official Knowledge Lookup:** Local SQLite FTS5 index of EYD V synced from Badan Pengembangan dan Pembinaan Bahasa, paired with cache-first live lookup to KBBI VI Daring and PASTI (Padanan Istilah).
- **Deterministic Mechanical Auditor:** Offline-first, style-aware document linter supporting Markdown/TXT, Typst, DOCX, GenOffice JSON, and PDF. Every finding cites a stable EYD V rule ID, official rule excerpt/URL, and concrete suggestion. Ambiguous context-dependent cases are explicitly flagged (`ambiguous`) and handed off to the agent rather than guessed.
- **Report Pipeline Gate:** Plugs into the existing report quality pipeline between layout verification and semantic review:
  `layout (audit-docx.py / Typst compile) -> kaidah-id -> reviewing-report-semantics -> visual render-read`.

### Explicit Non-Goals (v1)

- **No active PUEBI indexing:** PUEBI (2015) was formally superseded by EYD Edisi V (SK Kepala Badan Bahasa 2022). Indexing both as active rules creates direct contradictions. EYD V is the single source of truth for orthography.
- **No bulk crawling of KBBI VI or PASTI:** Bulk scraping 120,000+ KBBI lemmas or 172,000+ PASTI terms risks rate-limit blocks, violates reasonable-use expectations for public agency servers, and goes stale between official updates.
- **No automatic file mutation (`--fix`):** v1 is strictly report-only with structured suggestions to protect complex DOCX/Typst/GenOffice formatting and prevent context errors.
- **No full NLP syntactic parser:** Sentence effectiveness, paragraph unity, and inter-paragraph coherence belong to `reviewing-report-semantics` (`rules-id.md`), not `kaidah-id`.

---

## 2. Verified Upstream Sources and Protocols

All upstream endpoints were verified live against Badan Bahasa servers on 2026-11-26. Note that legacy `*.kemdikbud.go.id` subdomains no longer resolve (`ERR_NAME_NOT_RESOLVED`); all active endpoints live under `*.kemendikdasmen.go.id`.

### 2.1 EYD Edisi V (`https://ejaan.kemendikdasmen.go.id/`)

- **Platform:** MkDocs Material static site, 41 pages total.
- **Discovery:** `https://ejaan.kemendikdasmen.go.id/sitemap.xml` lists all 41 pages.
  - **Verified quirk:** `<loc>` entries in `sitemap.xml` still emit the retired host `https://ejaan.kemdikbud.go.id/...`. The sync client MUST rewrite the scheme/host to `https://ejaan.kemendikdasmen.go.id` before fetching.
- **Content structure:** Each page renders rule content inside `<article>`:
  - Section heading: `<h1 id="...">` (e.g., `G. Huruf Miring`).
  - Individual rule clauses: `<h2>`, `<h3>`, or `<h4>` with slugified `id` attributes (e.g., `<h4 id="1-huruf-miring-...">1. Huruf miring digunakan...</h4>`).
  - Official examples: `<div class="admonition example">` containing `<ul><li>` items with preserved `<em>` (italic) and `<strong>` (bold) tags, plus tables and `<div class="admonition note">`/`warning` callouts.
- **Why HTML over `search/search_index.json`:** Although `search/search_index.json` exists (~135 KB), it strips HTML formatting (`<em>`, `<strong>`, tables), which destroys examples for italicization, bolding, and spelling tables. The sync engine therefore crawls all 41 HTML pages and converts each clause to normalized Markdown while preserving inline `*italic*` and `**bold**` markers.

### 2.2 KBBI VI Daring (`https://kbbi.kemendikdasmen.go.id/`)

- **Endpoint:** `GET https://kbbi.kemendikdasmen.go.id/entri/<urlencoded_word>` (public HTML, no API key).
- **Verified DOM structure:**
  - Standard lemma: `<h2>a.na.li.sis <br/><small>bentuk tidak baku: <b>analisa</b></small></h2>`, definitions in `<ol><li>` with part-of-speech `<span title="Nomina: kata benda">n</span>`.
  - Non-standard lemma: `<h2>a.na.li.sa</h2>` followed by `<ul class="adjusted-par"><li>... &rarr; <a href="../../entri/analisis">analisis</a></li></ul>`.
- **Operational constraint:** Anonymous queries have a daily per-IP quota (~100 lookups/day) enforced by KBBI Daring. Therefore:
  1. `kbbi_lookup` is strictly cache-first (SQLite TTL: 90 days) with a local token-bucket rate limiter (default max 1 request per 1.5s, configurable daily safety cap default 80/day).
  2. When a lookup returns a `bentuk tidak baku` list or redirects (`-> <standard>`), the engine automatically upserts the `(nonstandard, standard)` pair into the local `nonstandard_words` table tagged with `source='kbbi_live'` and timestamp (**auto-enrich**).
  3. Quota exhaustion or network failure returns a structured `rate_limited` or `offline` status instead of crashing.

### 2.3 PASTI — Padanan Istilah (`https://pasti.kemendikdasmen.go.id/`)

- **Catalog size:** 172,931 technical terms across academic/engineering domains (including `Informatika`, `Teknologi Informasi`, `Matematika`, `Teknik Elektro`, etc.).
- **Verified two-step session flow:**
  1. Foreign-to-Indonesian search: `POST https://pasti.kemendikdasmen.go.id/istilah_res1.php` with form fields `fasing=<term>&pilih=<1|2|3|4>&ran=<0|domain>` (`pilih=1` exact, `pilih=3` contains). Capture `PHPSESSID` from `Set-Cookie`.
  2. Fetch result list: `GET https://pasti.kemendikdasmen.go.id/istilah_result1.php` with that `PHPSESSID` cookie. Extract entry IDs from `<a href="istilah_resultdet1.php?id=<ID>...">` inside the `#hasil` section.
  3. Fetch clean structured entry (stateless): `GET https://pasti.kemendikdasmen.go.id/istilah_newdetail.php?id=<ID>`, which contains `<b>Bentuk Asing</b>`, `<b>Padanan dalam Bahasa Indonesia</b>`, and `<b>Ranah</b>`.
  4. Indonesian-to-foreign search mirrors steps 1-2 via `istilah_res2.php` (`findo=<term>`) and `istilah_result2.php`.
- **Caching:** Cached in SQLite `pasti_cache` (TTL: 90 days) keyed by normalized `(direction, query, match_mode, domain)`.

---

## 3. System Architecture

```text
                       +------------------------------+
                       |   Upstream Badan Bahasa      |
                       | EYD V | KBBI VI | PASTI      |
                       +--------------+---------------+
                                      |
                         (monthly timer / on-demand)
                                      v
+-------------------------------------------------------------------------+
|                           kaidah_id (Python)                            |
|                                                                         |
|  +------------------+   +-------------------+   +--------------------+  |
|  | Ingestion & Sync |-->| SQLite + FTS5 DB  |<--| Seed Dictionaries  |  |
|  | eyd / kbbi /pasti|   | (kaidah.db)       |   | (curated JSON)     |  |
|  +------------------+   +---------+---------+   +--------------------+  |
|                                   |                                     |
|        +--------------------------+--------------------------+          |
|        v                                                     v          |
|  +---------------------+                         +-------------------+  |
|  | Knowledge Service   |                         | Audit Pipeline    |  |
|  | search / get /      |                         | 1. Format Parsers |  |
|  | kbbi / pasti        |                         |    (MD/TXT/Typst/ |  |
|  +----------+----------+                         |     DOCX/JSON/PDF)|  |
|             |                                    | 2. Section Filter |  |
|             |                                    | 3. Rule Engine    |  |
|             |                                    |    + Profiles     |  |
|             +-----------------+------------------+-------------------+  |
|                               |                                         |
|                 +-------------+-------------+                           |
|                 v                           v                           |
|       +--------------------+     +-----------------------+              |
|       | CLI (kaidah-id)    |     | Thin MCP Server       |              |
|       | help + completions |     | (Tier A Gateway, 5    |              |
|       | + --json/--numbered|     |  tools, opt-in)       |              |
|       +--------------------+     +-----------------------+              |
+-------------------------------------------------------------------------+
```

### Package Layout

```text
kaidah-id/
├── pyproject.toml
├── src/kaidah_id/
│   ├── __init__.py
│   ├── paths.py              # XDG data/cache/config path resolution (env-overridable)
│   ├── config.py             # .kaidah.toml & .kaidahignore loader + profile presets
│   ├── db/
│   │   ├── schema.py         # SQLite DDL, FTS5 triggers, migrations
│   │   └── repository.py     # Typed queries for EYD, KBBI/PASTI cache, nonstandard words, sync logs
│   ├── data/
│   │   ├── nonstandard_seed.json   # Curated KBBI-verified nonstandard -> standard pairs
│   │   ├── loanwords_seed.json     # Common assimilated KBBI loanwords (do not italicize)
│   │   ├── foreign_terms_seed.json # Common unassimilated foreign/IT terms (italicize per EYD V)
│   │   └── pleonasm_seed.json      # Mechanical pleonasms and fixed wrong patterns
│   ├── sources/
│   │   ├── http_client.py    # httpx wrapper, retry/backoff, local rate-limiter & daily quota guard
│   │   ├── eyd_sync.py       # Sitemap host normalization, HTML parser, clause chunker, diff builder
│   │   ├── kbbi_client.py    # KBBI VI lookup + HTML parser + auto-enrich hook
│   │   └── pasti_client.py   # PASTI two-step session search + detail parser
│   ├── parsers/
│   │   ├── ir.py             # Style-aware IR: Document, Block, Span, SpanStyle, Locator
│   │   ├── registry.py       # Extension/content dispatcher
│   │   ├── markdown_parser.py# MD/TXT parser (fenced code, inline code, math, links, *italic*, **bold**)
│   │   ├── typst_parser.py   # Typst parser (raw blocks, math $...$, comments, _italic_, #emph, headings)
│   │   ├── docx_parser.py    # python-docx paragraph/table runs (run.italic, run.bold, styles)
│   │   ├── genoffice_parser.py # GenOffice JSON ops/blocks HTML fragment parser
│   │   └── pdf_parser.py     # pypdfium2/pdfminer span extractor with page/italic detection
│   ├── audit/
│   │   ├── findings.py       # Finding dataclass, severity/confidence enums, text/JSON formatters
│   │   ├── sections.py       # Section-aware skipper (Abstract EN, Daftar Pustaka, quotes, English blocks)
│   │   ├── rules/
│   │   │   ├── base.py       # Rule protocol & RuleContext
│   │   │   ├── nonstandard.py# Nonstandard word detection (seed + auto-enriched KBBI)
│   │   │   ├── punctuation.py# Spacing before/after punctuation, contrastive commas, dashes
│   │   │   ├── prepositions.py # Definite di-/ke- errors + ambiguous di/ke flagging
│   │   │   ├── particles_numbers.py # pun/-lah/-kah, Rp, %, s.d., dkk., a.n., standard abbreviations
│   │   │   ├── italics.py    # Profile-aware EYD V Huruf Miring checks (unitalicized foreign / over-italicized assimilated)
│   │   │   └── capitalization_pleonasm.py # Sentence-start caps + mechanical pleonasm
│   │   └── engine.py         # Orchestrates parsing, section filtering, rule execution, exit status
│   ├── cli/
│   │   ├── main.py           # argparse CLI entry point, subcommands, dynamic __complete, completions
│   │   └── formatters.py     # Runtime-measured tables, --numbered support, gate output format
│   └── mcp/
│       └── server.py         # Thin FastMCP stdio server exposing 5 tools
├── packaging/
│   └── systemd/
│       ├── kaidah-id-sync.service
│       └── kaidah-id-sync.timer
└── tests/
```

---

## 4. Database Schema (SQLite + FTS5)

Database path: `${KAIDAH_ID_DATA_DIR:-~/.local/share/kaidah-id}/kaidah.db` (WAL mode enabled, `foreign_keys = ON`).

```sql
CREATE TABLE schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Raw crawled pages for content hashing & diff generation
CREATE TABLE eyd_pages (
    slug TEXT PRIMARY KEY,              -- e.g. 'eyd/penggunaan-huruf/huruf-miring'
    chapter TEXT NOT NULL,              -- e.g. 'Penggunaan Huruf'
    title TEXT NOT NULL,                -- e.g. 'G. Huruf Miring'
    source_url TEXT NOT NULL,           -- normalized https://ejaan.kemendikdasmen.go.id/...
    content_markdown TEXT NOT NULL,
    content_hash TEXT NOT NULL,         -- sha256 hex of normalized markdown
    synced_at TEXT NOT NULL             -- ISO-8601 UTC
);

-- Granular rule clauses extracted from eyd_pages
CREATE TABLE eyd_rules (
    rule_id TEXT PRIMARY KEY,           -- stable slug e.g. 'EYD-HURUF-MIRING-1'
    page_slug TEXT NOT NULL REFERENCES eyd_pages(slug) ON DELETE CASCADE,
    chapter TEXT NOT NULL,
    section TEXT NOT NULL,
    clause_index INTEGER NOT NULL,      -- 0 for page intro/overview, 1..N for numbered clauses
    title TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    examples_json TEXT NOT NULL,        -- JSON array of example strings (preserving *italic*/**bold**)
    notes_markdown TEXT NOT NULL DEFAULT '',
    anchor_url TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE eyd_rules_fts USING fts5(
    rule_id UNINDEXED,
    chapter,
    section,
    title,
    body_markdown,
    examples_text,
    content='',
    tokenize='unicode61 remove_diacritics 2'
);

-- Local nonstandard -> standard dictionary (seed + auto-enriched from KBBI VI live lookups)
CREATE TABLE nonstandard_words (
    nonstandard TEXT PRIMARY KEY,       -- lowercased
    standard TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    eyd_rule_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,               -- 'seed' | 'kbbi_live' | 'user'
    verified_at TEXT NOT NULL
);

-- KBBI VI Daring lookup cache
CREATE TABLE kbbi_cache (
    lemma_query TEXT PRIMARY KEY,       -- lowercased query term
    status TEXT NOT NULL,               -- 'found' | 'nonstandard_redirect' | 'not_found'
    standard_lemma TEXT,                -- canonical lemma (e.g. 'analisis')
    syllabification TEXT,               -- e.g. 'a.na.li.sis'
    nonstandard_forms_json TEXT NOT NULL DEFAULT '[]',
    definitions_json TEXT NOT NULL DEFAULT '[]', -- [{pos, meaning}]
    source_url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL            -- fetched_at + 90 days
);

-- PASTI lookup cache
CREATE TABLE pasti_cache (
    cache_key TEXT PRIMARY KEY,         -- sha256(direction|query|match_mode|domain)
    direction TEXT NOT NULL,            -- 'foreign_to_id' | 'id_to_foreign'
    query TEXT NOT NULL,
    match_mode TEXT NOT NULL,           -- 'exact' | 'contains' | 'prefix' | 'suffix'
    domain TEXT NOT NULL DEFAULT '0',
    results_json TEXT NOT NULL,         -- [{id, foreign_term, indonesian_term, domain, detail_url}]
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

-- Sync audit trail and daily upstream quota tracker
CREATE TABLE sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,               -- 'ok' | 'unchanged' | 'error'
    pages_checked INTEGER NOT NULL DEFAULT 0,
    pages_added INTEGER NOT NULL DEFAULT 0,
    pages_changed INTEGER NOT NULL DEFAULT 0,
    pages_removed INTEGER NOT NULL DEFAULT 0,
    report_path TEXT,
    error_message TEXT
);

CREATE TABLE quota_usage (
    service TEXT NOT NULL,              -- 'kbbi' | 'pasti'
    usage_date TEXT NOT NULL,           -- YYYY-MM-DD (UTC)
    request_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (service, usage_date)
);
```

### Auto-Enrich & Seed Invariants

1. On database initialization, `nonstandard_seed.json` is seeded using `INSERT OR IGNORE` so user overrides and newer `kbbi_live` entries are never downgraded.
2. Whenever `kbbi_client.lookup(word)` receives a live HTTP 200 entry:
   - If the entry is a standard lemma declaring `bentuk tidak baku: X, Y`, each nonstandard form is upserted into `nonstandard_words` with `source='kbbi_live'`.
   - If the entry redirects (`-> <standard>`), `(word, standard)` is upserted with `source='kbbi_live'`.
3. `eyd_rules_fts` is rebuilt atomically inside the same SQLite transaction as `eyd_pages`/`eyd_rules` during `sync`, so readers never see a partially synced index.

---

## 5. Document Parser & Style-Aware Span Model

Every supported format converts into one uniform intermediate representation (`parsers/ir.py`) so all rules operate identically regardless of document source:

```python
@dataclass(frozen=True)
class Locator:
    file_path: str
    line: int | None = None          # 1-based line for MD/TXT/Typst/GenOffice JSON
    page: int | None = None          # 1-based page for PDF
    paragraph: int | None = None     # 1-based paragraph index for DOCX/PDF/JSON
    column: int | None = None        # 1-based char offset within line/block

    def format_short(self) -> str:
        # e.g. "report.md:42", "report.docx:paragraph 14", "report.pdf:page 3 para 2"
        ...

@dataclass(frozen=True)
class Span:
    text: str
    italic: bool = False
    bold: bool = False
    code: bool = False               # skipped by prose rules
    math: bool = False               # skipped by prose rules
    link: bool = False               # URL target skipped; link text audited unless URL-like
    quote: bool = False              # direct quotation span
    start_offset: int = 0            # char offset inside parent Block.plain_text
    end_offset: int = 0

@dataclass(frozen=True)
class Block:
    kind: Literal["heading", "paragraph", "list_item", "table_cell", "caption", "code_block", "quote_block"]
    locator: Locator
    spans: tuple[Span, ...]
    heading_level: int | None = None
    section_title: str = ""
    skip_audit: bool = False
    skip_reason: str | None = None   # e.g. 'code_block', 'english_abstract', 'bibliography'
```

### Format Parsers (v1)

| Format | Parser Strategy | Style Fidelity (`italic`/`bold`) | Locator Basis |
|---|---|---|---|
| Markdown / TXT (`.md`, `.markdown`, `.txt`) | Custom line-preserving lexer skipping fenced code blocks (` ``` ` / `~~~`), YAML frontmatter, HTML comments, inline code `` `...` ``, display/inline math (`$$...$$`, `$...$`), and link URLs | Full (`*text*`, `_text_`, `**text**`, `***text***`, `<em>`, `<i>`) | `file:line` |
| Typst (`.typ`) | Line-preserving Typst scanner skipping `//`/`/* */` comments, raw code blocks (`` ``` `` / `` ` ``), math `$...$`, `#import`/`#set`/`#show`/`#let` directives, and citations `@key` | Full (`_text_`, `#emph[...]`, `*text*`, `#strong[...]`) | `file:line` |
| DOCX (`.docx`) | `python-docx` walking body paragraphs (including heading styles) and table cells in document order; ignores XML fields (`TOC`, `PAGEREF`) and hyperlinks' URL targets | Full (`run.italic`, `run.bold`, plus inherited character style) | `file:paragraph N` (and `table T row R col C`) |
| GenOffice JSON (`.json`) | Walks GenOffice op arrays/objects (`insert_content`, `replace_blocks`, etc.) containing `html` fragments, parses each HTML fragment with BeautifulSoup (`<h1>`-`<h6>`, `<p>`, `<li>`, `<td>`, `<em>`/`<i>`, `<strong>`/`<b>`, `<code>`) and ignores `{{PLACEHOLDER}}` template tokens | Full (`<em>`, `<i>`, `<strong>`, `<b>`) | `file:line` (JSON line where the op resides, fallback `op N`) |
| PDF (`.pdf`) | `pdfminer.six` (or `pypdfium2` fallback) extracting text lines per page with font-name italic/bold detection (`Italic`, `Oblique`, `Bold` in font descriptor), grouping into visual paragraphs while de-hyphenating line-end wraps | Font-derived (`italic`/`bold` when font metadata exposes it; gracefully degrades to `italic=False` with a `pdf_style_limited` warning if fonts are embedded without style names) | `file:page P para N` |

### Section-Aware Skipping & Project Config

`audit/sections.py` tags blocks with `skip_audit=True` before rules execute:
- **Code blocks & math blocks:** always skipped (`code_block`).
- **Bibliography / References:** headings matching `^(daftar pustaka|references|bibliography|daftar rujukan)$` (case-insensitive) skip prose/italic rules until the next major heading (bibliographies have their own citation formatting conventions).
- **English sections:** headings matching `^(abstract|keywords)$` or blocks whose detected English stopword ratio exceeds a conservative threshold (`>= 0.35` with `< 0.05` Indonesian stopwords across `>= 12` tokens) are tagged `skip_reason='english_section'`.
- **Direct quotations:** `quote_block` and double-quoted passages (`"..."`) skip nonstandard-word errors (to avoid altering verbatim quotes) while still reporting optional advisory notes if requested.
- **Project configuration (`.kaidah.toml` & `.kaidahignore`):** Discovered upward from the audited file to repository root:
  ```toml
  profile = "akademik-teknis"   # akademik-teknis | formal-ketat | umum
  ignore_terms = ["OSPF", "MikroTik", "RouterOS", "USK", "OpenCode"]
  ignore_rules = []
  ignore_sections = ["Lampiran Kode"]
  ```
  `.kaidahignore` supports one ignored term per line (comments `#` allowed), merged with `ignore_terms`.

---

## 6. Deterministic Rule Engine, Profiles, and Severity Contract

### 6.1 Severity & Confidence Model

Every audit finding carries:
- `locator`: `Locator` (`file:line`, `file:paragraph N`, or `file:page P para N`)
- `category`: `nonstandard` | `punctuation` | `preposition` | `particle_number` | `italic` | `capitalization` | `pleonasm` | `term_equivalent`
- `rule_id`: internal rule code mapped to canonical EYD V clause ID (e.g., `K-BAKU-01` -> `EYD-UNSUR-SERAPAN`, `K-KOMA-01` -> `EYD-TANDA-KOMA-5`, `K-MIRING-01` -> `EYD-HURUF-MIRING-3`)
- `eyd_rule_id`: canonical `eyd_rules.rule_id` (queried from SQLite when synced, with built-in fallback metadata if DB not yet synced)
- `eyd_url`: official `https://ejaan.kemendikdasmen.go.id/...` reference URL
- `severity`:
  - `error` (blocking) — definite mechanical violations
  - `warning` (blocking per gate contract) — profile-governed mechanical violations (e.g., missing italics on foreign terms, clear pleonasms)
  - `ambiguous` (non-blocking) — context-dependent candidates handed off to the agent (e.g., `di` + word that could be either locative preposition or passive verb prefix)
  - `info` (non-blocking) — advisory suggestions (e.g., PASTI Indonesian equivalents in `akademik-teknis` profile)
- `problem`: concise description of the defect and offending token/excerpt
- `suggestion`: concrete fix or verification guidance

### 6.2 Gate Exit Code Contract

| Condition | Exit Code | Pipeline Verdict |
|---|---|---|
| Zero `error` and zero `warning` (may still have `ambiguous` or `info`) | `0` | PASS (hand off any `ambiguous` items to agent) |
| One or more `error` or `warning` findings | `1` | FAIL (blocking mechanical language gate) |
| CLI usage error, unreadable file, corrupt DB | `2` | ERROR |

### 6.3 Profiles

| Rule Behavior | `akademik-teknis` (default) | `formal-ketat` | `umum` |
|---|---|---|---|
| Nonstandard words (`nonstandard_words` + KBBI cache) | `error` | `error` | `error` |
| Punctuation spacing & mandatory contrastive comma (`tetapi`, `melainkan`, `sedangkan`) | `error` | `error` | `error` |
| Definite wrong `di-`/`ke-` (`dimana`, `disini`, `diatas`, `dibawah`, `didalam`, `diluar`, `kesini`, `kesana`, `keluar` locative, etc.) | `error` | `error` | `error` |
| Ambiguous `di`/`ke` candidates | `ambiguous` | `ambiguous` | `ambiguous` |
| Particles & numbers (`pun`, `Rp50.000`, `10%`, `s.d.`, `dkk.`, `a.n.`) | `error` | `error` | `warning` |
| Unitalicized unassimilated foreign term (e.g. `throughput`, `router`, `framework`) | `warning` | `error` | `info` |
| Over-italicized assimilated KBBI loanword (e.g. `*analisis*`, `*algoritma*`, `*latensi*`, `*sistem*`) | `warning` | `warning` | `info` |
| Foreign term has PASTI Indonesian equivalent | `info` (advisory) | `warning` (blocking) | `info` |
| Mechanical pleonasms (`agar supaya`, `para hadirin`, `sangat ... sekali`, `adalah merupakan`, `demi untuk`) | `warning` | `error` | `warning` |
| Sentence-start lowercase (outside code/proper lowercase names) | `error` | `error` | `warning` |

### 6.4 Output Contract (Report Pipeline Compatible)

Default text format matches the `reviewing-report-semantics` convention so humans and agents can read both gates uniformly:

```text
report.md:14 [nonstandard] K-BAKU-01 (error) "analisa" tidak baku -> gunakan "analisis" [KBBI VI]
report.md:27 [punctuation] K-KOMA-01 (error) kurang koma sebelum konjungsi pertentangan "tetapi" -> tambahkan koma sebelum "tetapi" [EYD-TANDA-KOMA-5]
report.md:33 [italic] K-MIRING-01 (warning) istilah asing "throughput" belum dicetak miring -> cetak miring "*throughput*" [EYD-HURUF-MIRING-3]
report.md:41 [preposition] K-DI-02 (ambiguous) "di ubah" kemungkinan imbuhan pasif -> verifikasi konteks; jika verba pasif tulis "diubah" [EYD-KATA-DEPAN-1]

Summary: error: 2, warning: 1, ambiguous: 1, info: 0 (gate: FAIL, exit=1)
```

`--json` emits a deterministic JSON envelope (`file`, `profile`, `offline`, `gate_passed`, `counts`, `findings[]`, `skipped_sections[]`, `warnings[]`).

---

## 7. Interfaces, Integration, and Automation

### 7.1 CLI (`kaidah-id`)

Implemented in Python `argparse`, installed on `PATH` (via `uv tool install --editable` or symlink into `~/.local/bin/kaidah-id`), strictly conforming to the local `script-authoring` standard:

- Mandatory flags & help: `-h`/`--help` (exit 0, `Usage:` on stdout, side-effect free), `kaidah-id help <subcommand>`, `<subcommand> -h`.
- Dynamic completions: `kaidah-id completions bash|fish`, `kaidah-id completions install [--fish|--bash|--uninstall]`, and `kaidah-id __complete <words...> <partial>`.
- Runtime-measured table column widths (`max(len(cell))` per column, never hard-coded padding).
- `--numbered` flag on every listing/search subcommand (`search`, `sync --history`, `audit` plain/table listing).

Subcommands:
1. `kaidah-id sync [--force] [--notify] [--json]` — syncs all 41 EYD V pages from `ejaan.kemendikdasmen.go.id`, writes a Markdown diff report to `~/.local/share/kaidah-id/sync-reports/YYYY-MM-DD-sync.md` when pages change or fail, and optionally sends `notify-send` only on change or error.
2. `kaidah-id status [--json]` — reports DB path, EYD V page/rule counts, last sync timestamp/age, curated + auto-enriched nonstandard count, KBBI/PASTI cache counts, and today's quota usage.
3. `kaidah-id search <query> [--chapter <name>] [--limit N] [--numbered] [--json]` — FTS5 search over local EYD V rules.
4. `kaidah-id rule <rule_id_or_index> [--json]` — prints full rule clause, formatted Markdown examples, notes, and official URL.
5. `kaidah-id kbbi <word> [--refresh] [--offline] [--json]` — cache-first KBBI VI lookup with auto-enrich on live hit.
6. `kaidah-id pasti <term> [--direction foreign|id] [--mode exact|contains] [--domain <ranah>] [--refresh] [--offline] [--json]` — cache-first PASTI lookup.
7. `kaidah-id audit <path> [--profile akademik-teknis|formal-ketat|umum] [--online] [--config <file>] [--format text|json] [--numbered]` — runs mechanical audit; offline-first by default (`--online` allows bounded live KBBI verification for unknown candidate tokens).

### 7.2 Thin MCP Server (`kaidah-id-mcp`)

- Runs over stdio via `FastMCP` (`kaidah_id.mcp.server`), sharing the exact same Python service layer as the CLI.
- **4-Gate MCP Classification:** Stateless regarding working directory (accepts explicit `path` or `text` parameters), no project-local writable state (shared read/cache SQLite under XDG data dir), no interactive session state, lightweight Python process (~40-60 MB RSS) -> **Tier A (gateway candidate)**.
- Registered once in `~/.config/opencode/mcp-gateway/config.json` and wired in `opencode.jsonc` as `type: "remote"` at `http://127.0.0.1:4190/mcp/kaidah-id`.
- **Opt-in via `mcp-profiles`:** Not added to the global core default (`memory` + `codegraph`); enabled on demand with `mcp_connect` when working on Indonesian reports or documents.
- **5 compact tools (~900-1100 tokens total `tools/list`):**
  1. `eyd_search(query, chapter?, limit?)`
  2. `eyd_get(rule_id)`
  3. `kbbi_lookup(word, refresh?, offline?)`
  4. `pasti_lookup(term, direction?, match_mode?, domain?, refresh?, offline?)`
  5. `bahasa_audit(path?, text?, format?, profile?, online?)`

### 7.3 Report Pipeline Skill Integration

- Create a new skill `~/.agents/skills/auditing-indonesian-standards/SKILL.md` (symlinked into `~/.config/opencode/skills/`):
  - Defines the blocking mechanical language gate placed between layout verification and `reviewing-report-semantics`.
  - Procedure: run `kaidah-id audit <file> --profile akademik-teknis` (or via `bahasa_audit` MCP tool) -> fix all `error` and `warning` findings -> verify each `ambiguous` finding with `eyd_get` / `kbbi_lookup` / `pasti_lookup` -> re-run until `exit=0` -> proceed to `reviewing-report-semantics`.
- Update `reviewing-report-semantics/SKILL.md` gate sequence note to reference the mechanical language gate between layout PASS and semantic Pass 1.

### 7.4 Monthly Automated Sync (`systemd --user`)

Unit templates live in `packaging/systemd/`:
- `kaidah-id-sync.service`: `Type=oneshot`, `After=internet-online.target`, `Wants=internet-online.target`, `ExecStart=%h/.local/bin/kaidah-id sync --notify`.
- `kaidah-id-sync.timer`: `OnCalendar=monthly`, `Persistent=true`, `RandomizedDelaySec=1h`.
- Diff reports are written to `~/.local/share/kaidah-id/sync-reports/YYYY-MM-DD-sync.md`.
- `notify-send` fires **only** when `pages_added + pages_changed + pages_removed > 0` or `status == 'error'`. Silent on `unchanged`.
- Actual installation/enabling of the user timer requires explicit user approval at deployment time.

---

## 8. Error Handling, Resilience, and Testing Strategy

- **Fail-closed on corrupt inputs/DB, fail-open on optional upstream network:**
  - Unreadable/unsupported audit target -> clear error message and exit `2`.
  - Missing EYD V sync (empty `eyd_rules`) -> `audit` still runs using built-in rule metadata + seed dictionaries and emits a warning advising `kaidah-id sync`.
  - KBBI daily quota reached or network offline -> returns structured `status: "rate_limited" | "offline"` with cached fallback if present; never crashes.
- **No `HOME` mutation in tests:** All paths resolve lazily from `KAIDAH_ID_DATA_DIR` / `KAIDAH_ID_CONFIG_DIR` / `XDG_DATA_HOME` so pytest isolates completely in `tmp_path`.
- **No live network dependency in unit tests:** All EYD V, KBBI VI, and PASTI parsers and clients are tested against captured sanitized HTML fixtures via `httpx.MockTransport`.
- **Verification commands:** `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `script-conformance --script ~/.local/bin/kaidah-id full`, `script-conformance --numbered --script ~/.local/bin/kaidah-id`, and `python3 scripts/verify_pipeline.py`.


