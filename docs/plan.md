# kaidah-id Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `kaidah-id`, a standalone Python (`uv`) + SQLite FTS5 Indonesian language standards toolkit and deterministic mechanical auditor grounded in official Badan Bahasa sources (EYD V, KBBI VI, PASTI), exposed via CLI, a Tier A OpenCode MCP server, and a report-pipeline skill.

**Architecture:** A single Python core library (`src/kaidah_id/`) owns SQLite FTS5 persistence, upstream sync/lookup clients, five style-aware document parsers (Markdown/TXT, Typst, DOCX, GenOffice JSON, PDF), a section-aware deterministic rule engine with configurable profiles, a `script-authoring`-compliant CLI, and a thin 5-tool FastMCP server. All tests run offline against local fixtures and `httpx.MockTransport` using env-overridable data directories (`KAIDAH_ID_DATA_DIR`).

**Tech Stack:** Python 3.12+, `uv`, SQLite 3 (FTS5), `httpx`, `beautifulsoup4`, `python-docx`, `pdfminer.six`, `mcp` (FastMCP), `pytest`, `ruff`.

**Spec:** `docs/design.md`

## Global Constraints

- Repository root: `~/.clone/Github/SuperBypassUdinnn/kaidah-id`.
- Active orthographic authority is EYD V only (`https://ejaan.kemendikdasmen.go.id/`); PUEBI is never indexed as an active rule source.
- All code, docs, comments, tests, and skills are authored in formal technical English with Clean Text (no decorative icons or emojis); Indonesian appears only inside linguistic rule strings, examples, and audit diagnostics.
- Paths resolve lazily via `KAIDAH_ID_DATA_DIR` / `KAIDAH_ID_CONFIG_DIR` / XDG env vars; tests must never mutate `HOME` or touch `~/.local/share/kaidah-id`.
- `audit` is strictly report-only (never mutates target files) and offline-first by default (`--online` opt-in).
- Gate exit codes: `0` when zero `error` and zero `warning` findings; `1` when any `error` or `warning` finding exists (`ambiguous` and `info` are non-blocking); `2` on usage, I/O, or corrupt-DB error.
- CLI must satisfy `~/.scripts/tests/script-conformance` in `full` and `--numbered` modes; tables must compute column widths dynamically at runtime.
- No git commits in `kaidah-id` and no systemd timer enablement without explicit user instruction/approval.
- Mandatory verification after every task: `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`.

## Review Focus

1. **EYD V sitemap host drift & HTML formatting:** `sitemap.xml` emits legacy `ejaan.kemdikbud.go.id` URLs and MkDocs admonitions contain `<em>`/`<strong>` tags; syncing must normalize hosts to `ejaan.kemendikdasmen.go.id` and preserve `*italic*`/`**bold**` markers verbatim (pinned in Task 2).
2. **KBBI VI daily quota exhaustion & offline resilience:** Anonymous KBBI Daring lookups are quota-capped per IP; hitting the daily cap or network errors must return structured `rate_limited`/`offline` responses with stale-cache fallback and never crash or exceed `daily_cap` (pinned in Task 3).
3. **Zero false positives on non-prose and project jargon:** Code blocks, inline code, URLs, Typst directives/math, GenOffice `{{PLACEHOLDER}}` tokens, English `Abstract`, `Daftar Pustaka`, direct quotes, and `.kaidah.toml`/`.kaidahignore` terms (`OSPF`, `MikroTik`) must never emit blocking findings (pinned in Tasks 4, 5, 7).
4. **Style-aware italic fidelity and PDF graceful degradation:** Unitalicized foreign terms warn under `akademik-teknis`, over-italicized assimilated KBBI loanwords (`*analisis*`) warn, italicized foreign terms pass, and PDFs without font style metadata degrade cleanly with a `pdf_style_limited` warning instead of flooding false positives (pinned in Tasks 5, 7).
5. **CLI completion grammar & gate exit codes:** Dynamic `__complete` must answer both bare and `-` partials for every subcommand and value flag, `--numbered` must align dynamically, and `audit` must exit `1` on `warning` as well as `error` while exiting `0` on `ambiguous`/`info` only (pinned in Task 8).

---

### Task 1: Project Packaging, Paths, Config, Seed Data, and SQLite + FTS5 Repository

**Files:**
- Create: `pyproject.toml`
- Create: `src/kaidah_id/__init__.py`
- Create: `src/kaidah_id/paths.py`
- Create: `src/kaidah_id/config.py`
- Create: `src/kaidah_id/db/__init__.py`
- Create: `src/kaidah_id/db/schema.py`
- Create: `src/kaidah_id/db/repository.py`
- Create: `src/kaidah_id/data/nonstandard_seed.json`
- Create: `src/kaidah_id/data/loanwords_seed.json`
- Create: `src/kaidah_id/data/foreign_terms_seed.json`
- Create: `src/kaidah_id/data/pleonasm_seed.json`
- Test: `tests/test_db_and_config.py`

**Interfaces:**
- Consumes: Python stdlib (`sqlite3`, `tomllib`, `pathlib`, `json`, `os`).
- Produces:
  - `get_data_dir() -> Path`, `get_db_path() -> Path`, `get_sync_reports_dir() -> Path` in `kaidah_id.paths`.
  - `ProfileName = Literal["akademik-teknis", "formal-ketat", "umum"]` and `AuditConfig(profile, ignore_terms, ignore_rules, ignore_sections)` with `load_project_config(target_path: Path | None, explicit_config: Path | None = None, profile_override: str | None = None) -> AuditConfig` in `kaidah_id.config`.
  - `KaidahRepository(db_path: Path)` with methods `init_schema()`, `seed_defaults()`, `upsert_eyd_page(...)`, `replace_eyd_rules(page_slug, rules)`, `rebuild_fts()`, `search_eyd(query, chapter=None, limit=10) -> list[dict]`, `get_eyd_rule(rule_id) -> dict | None`, `get_nonstandard_map() -> dict[str, dict]`, `upsert_nonstandard(nonstandard, standard, note, source, eyd_rule_id="")`, `get_kbbi_cache(lemma, include_expired=False) -> dict | None`, `put_kbbi_cache(entry: dict)`, `get_pasti_cache(cache_key, include_expired=False) -> dict | None`, `put_pasti_cache(entry: dict)`, `increment_quota(service, date_str) -> int`, `get_quota(service, date_str) -> int`, `record_sync_run(run: dict) -> int`, `get_status() -> dict`.

- [ ] **Step 1: Create `pyproject.toml` and initialize `uv` environment**

Declare package `kaidah-id` (version matching `VERSION`), Python `>=3.12`, dependencies (`httpx`, `beautifulsoup4`, `python-docx`, `pdfminer.six`, `mcp`), dev dependencies (`pytest`, `ruff`), console scripts `kaidah-id = "kaidah_id.cli.main:main"` and `kaidah-id-mcp = "kaidah_id.mcp.server:main"`, and hatchling/src layout bundling `src/kaidah_id/data/*.json`.

- [ ] **Step 2: Write failing tests in `tests/test_db_and_config.py`**

```python
def test_paths_respect_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIDAH_ID_DATA_DIR", str(tmp_path / "data"))
    assert get_db_path() == tmp_path / "data" / "kaidah.db"

def test_repository_schema_seed_and_fts_search(tmp_path):
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.seed_defaults()
    ns = repo.get_nonstandard_map()
    assert ns["analisa"]["standard"] == "analisis"
    assert ns["aktifitas"]["standard"] == "aktivitas"
    assert ns["resiko"]["standard"] == "risiko"
    # Seed must not overwrite kbbi_live entries
    repo.upsert_nonstandard("analisa", "analisis", "updated live", "kbbi_live")
    repo.seed_defaults()
    assert repo.get_nonstandard_map()["analisa"]["source"] == "kbbi_live"
    # FTS search round-trip
    repo.upsert_eyd_page("eyd/penggunaan-huruf/huruf-miring", "Penggunaan Huruf", "G. Huruf Miring", "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/", "body", "hash1", "2026-11-26T00:00:00Z")
    repo.replace_eyd_rules("eyd/penggunaan-huruf/huruf-miring", [{
        "rule_id": "EYD-HURUF-MIRING-3", "chapter": "Penggunaan Huruf", "section": "G. Huruf Miring",
        "clause_index": 3, "title": "3. Huruf miring untuk bahasa asing",
        "body_markdown": "Huruf miring digunakan untuk menuliskan kata bahasa asing.",
        "examples": ["Nama ilmiah *Oryza sativa*."], "notes_markdown": "",
        "anchor_url": "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/#3",
        "synced_at": "2026-11-26T00:00:00Z",
    }])
    repo.rebuild_fts()
    hits = repo.search_eyd("bahasa asing")
    assert hits and hits[0]["rule_id"] == "EYD-HURUF-MIRING-3"

def test_load_project_config_merges_toml_and_kaidahignore(tmp_path):
    (tmp_path / ".kaidah.toml").write_text('profile = "formal-ketat"\nignore_terms = ["OSPF", "USK"]\n', encoding="utf-8")
    (tmp_path / ".kaidahignore").write_text("# comment\nMikroTik\nRouterOS\n", encoding="utf-8")
    sub = tmp_path / "chapters"
    sub.mkdir()
    target = sub / "bab1.md"
    target.write_text("Halo", encoding="utf-8")
    cfg = load_project_config(target)
    assert cfg.profile == "formal-ketat"
    assert {"ospf", "usk", "mikrotik", "routeros"}.issubset(cfg.ignore_terms)
```

- [ ] **Step 3: Run tests to verify failure**

Run: `uv run pytest tests/test_db_and_config.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'kaidah_id'`).

- [ ] **Step 4: Implement `paths.py`, `config.py`, seed JSONs, `db/schema.py`, and `db/repository.py`**

Create curated KBBI-verified `nonstandard_seed.json` (at least 150 high-frequency Indonesian report pairs: `analisa->analisis`, `aktifitas->aktivitas`, `resiko->risiko`, `praktek->praktik`, `sistim->sistem`, `tehnik->teknik`, `metoda->metode`, `hipotesa->hipotesis`, `sintesa->sintesis`, `obyek->objek`, `subyek->subjek`, `kwalitas->kualitas`, `kwantitas->kuantitas`, `standart->standar`, `efektifitas->efektivitas`, `produktifitas->produktivitas`, `konkrit->konkret`, `komplek->kompleks`, `kontek->konteks`, `sekedar->sekadar`, `nasehat->nasihat`, `ijin->izin`, `jadual->jadwal`, `rubah->ubah`, `merubah->mengubah`, `diatas->di atas`, etc.), `loanwords_seed.json` (common assimilated IT/academic KBBI loanwords like `algoritma`, `analisis`, `latensi`, `komputasi`, `sistem`, `server` excluded because unassimilated, `jaringan`, `digital`, `protokol`, `enkripsi`, `konfigurasi`, `simulasi`, `topologi`, `modul`, `parameter`, `verifikasi`, `validasi`, `arsitektur`, `implementasi`, `optimalisasi`, `evaluasi`), `foreign_terms_seed.json` (common unassimilated technical English terms like `throughput`, `jitter`, `bandwidth`, `latency`, `dataset`, `framework`, `router`, `switch`, `firewall`, `failover`, `gateway`, `server`, `client`, `payload`, `packet`, `streaming`, `machine learning`, `deep learning`, `open source`, `cloud computing`, `benchmark`, `overhead`, `pipeline`, `workflow`, `backend`, `frontend`, `deployment`, `container`, `endpoint`, `middleware`), and `pleonasm_seed.json` (`agar supaya`, `demi untuk`, `para hadirin`, `adalah merupakan`, `sangat ... sekali`, `banyak ... -nya`, `sejak dari`, `hanya ... saja`, `naik ke atas`, `turun ke bawah`, `mundur ke belakang`, `maju ke depan`).

- [ ] **Step 5: Run tests and linters**

Run: `uv run pytest tests/test_db_and_config.py -v && uv run ruff check .`
Expected: PASS and zero ruff errors.

---

### Task 2: HTTP Client (Rate Limiter & Quota Guard) and EYD V Sync & Diff Engine

**Files:**
- Create: `src/kaidah_id/sources/__init__.py`
- Create: `src/kaidah_id/sources/http_client.py`
- Create: `src/kaidah_id/sources/eyd_sync.py`
- Create: `tests/fixtures/eyd_sitemap.xml`
- Create: `tests/fixtures/eyd_huruf_miring.html`
- Test: `tests/test_eyd_sync.py`

**Interfaces:**
- Consumes: `KaidahRepository`, `get_sync_reports_dir()`.
- Produces:
  - `RateLimitedClient(repo: KaidahRepository, min_interval_s: float = 1.5, daily_caps: dict[str, int] | None = None, transport: httpx.BaseTransport | None = None)` with `get(url, service=None, headers=None)` and `post(url, data, service=None, headers=None)`, raising `QuotaExceededError` or `UpstreamNetworkError`.
  - `normalize_eyd_url(raw_url: str) -> str` (rewrites `ejaan.kemdikbud.go.id` -> `ejaan.kemendikdasmen.go.id`).
  - `parse_eyd_page_html(slug: str, source_url: str, html: str, synced_at: str) -> tuple[dict, list[dict]]` (returns page record and clause list with stable `EYD-<SECTION>-<N>` IDs and `*italic*`/`**bold**` preserved).
  - `sync_eyd(repo: KaidahRepository, client: RateLimitedClient, reports_dir: Path, force: bool = False, notify: bool = False, notifier: Callable[[str, str], None] | None = None) -> SyncResult`.

- [ ] **Step 1: Capture sanitized test fixtures (`eyd_sitemap.xml` with `kemdikbud` host + `eyd_huruf_miring.html` with `<em>` admonitions) and write failing tests in `tests/test_eyd_sync.py`**

```python
def test_normalize_eyd_url_rewrites_legacy_host():
    assert normalize_eyd_url("https://ejaan.kemdikbud.go.id/eyd/penggunaan-huruf/huruf-miring/") == (
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/"
    )

def test_parse_eyd_page_preserves_italics_and_clause_ids(eyd_huruf_miring_html):
    page, rules = parse_eyd_page_html(
        "eyd/penggunaan-huruf/huruf-miring",
        "https://ejaan.kemendikdasmen.go.id/eyd/penggunaan-huruf/huruf-miring/",
        eyd_huruf_miring_html,
        "2026-11-26T00:00:00Z",
    )
    assert page["title"] == "G. Huruf Miring"
    assert any(r["rule_id"] == "EYD-HURUF-MIRING-1" for r in rules)
    r1 = next(r for r in rules if r["rule_id"] == "EYD-HURUF-MIRING-1")
    assert any("*Salah Asuhan*" in ex for ex in r1["examples"])

def test_sync_eyd_writes_diff_and_notifies_only_on_change(tmp_path, mock_eyd_transport):
    # First sync: added -> writes report, calls notifier
    # Second identical sync: unchanged -> does not call notifier
    # Third sync with modified clause: changed -> writes diff report, calls notifier
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_eyd_sync.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `http_client.py` and `eyd_sync.py`**

Implement host normalization, `<article>` parsing with BeautifulSoup converting `<em>`/`<i>` -> `*...*` and `<strong>`/`<b>` -> `**...**`, deterministic `rule_id` derivation (`EYD-<SLUG_TAIL>-<N>`), atomic SQLite upsert + `rebuild_fts()`, Markdown diff report under `sync-reports/YYYY-MM-DD-sync.md`, and `notify-send` invocation only when `added + changed + removed > 0` or `status == 'error'`.

- [ ] **Step 4: Run tests and linters**

Run: `uv run pytest tests/test_eyd_sync.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 3: KBBI VI Client (with Auto-Enrich) and PASTI Two-Step Client

**Files:**
- Create: `src/kaidah_id/sources/kbbi_client.py`
- Create: `src/kaidah_id/sources/pasti_client.py`
- Create: `tests/fixtures/kbbi_analisis.html`
- Create: `tests/fixtures/kbbi_analisa.html`
- Create: `tests/fixtures/kbbi_not_found.html`
- Create: `tests/fixtures/pasti_result1.html`
- Create: `tests/fixtures/pasti_detail_51078.html`
- Test: `tests/test_kbbi_and_pasti.py`

**Interfaces:**
- Consumes: `KaidahRepository`, `RateLimitedClient`.
- Produces:
  - `KbbiResult(query, status, standard_lemma, syllabification, nonstandard_forms, definitions, source_url, from_cache, note)` where `status` is `"found" | "nonstandard_redirect" | "not_found" | "rate_limited" | "offline"`.
  - `lookup_kbbi(word: str, repo: KaidahRepository, client: RateLimitedClient | None, refresh: bool = False, offline: bool = False, ttl_days: int = 90) -> KbbiResult`.
  - `PastiEntry(entry_id, foreign_term, indonesian_term, domain, detail_url)` and `PastiResult(query, direction, match_mode, domain, status, entries, from_cache, note)`.
  - `lookup_pasti(term: str, repo: KaidahRepository, client: RateLimitedClient | None, direction: Literal["foreign", "id"] = "foreign", match_mode: Literal["exact", "contains"] = "exact", domain: str = "0", refresh: bool = False, offline: bool = False, ttl_days: int = 90) -> PastiResult`.

- [ ] **Step 1: Add HTML fixtures and write failing tests in `tests/test_kbbi_and_pasti.py`**

Cover:
1. Standard KBBI entry (`analisis`) parses syllabification `a.na.li.sis`, definitions, `bentuk tidak baku: ['analisa']`, caches in `kbbi_cache`, and auto-enriches `nonstandard_words` with `source='kbbi_live'`.
2. Nonstandard KBBI redirect (`analisa` -> `analisis`) returns `status='nonstandard_redirect'`, `standard_lemma='analisis'`, and auto-enriches `nonstandard_words`.
3. Cache hit serves offline without touching `httpx`.
4. Daily quota cap exceeded (`QuotaExceededError`) or `httpx.ConnectError` returns `status='rate_limited'` / `'offline'` (and serves expired cache as fallback with a note if present) without crashing.
5. PASTI two-step flow (`POST istilah_res1.php` -> capture `PHPSESSID` -> `GET istilah_result1.php` -> extract `id` -> `GET istilah_newdetail.php?id=...`) parses `foreign_term`, `indonesian_term`, `domain` and caches by `(direction, query, match_mode, domain)`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_kbbi_and_pasti.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `kbbi_client.py` and `pasti_client.py`**

- [ ] **Step 4: Run tests and linters**

Run: `uv run pytest tests/test_kbbi_and_pasti.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 4: Style-Aware Document IR, Section Filter, and Markdown/TXT + Typst Parsers

**Files:**
- Create: `src/kaidah_id/parsers/__init__.py`
- Create: `src/kaidah_id/parsers/ir.py`
- Create: `src/kaidah_id/parsers/markdown_parser.py`
- Create: `src/kaidah_id/parsers/typst_parser.py`
- Create: `src/kaidah_id/audit/__init__.py`
- Create: `src/kaidah_id/audit/sections.py`
- Test: `tests/test_text_parsers_and_sections.py`

**Interfaces:**
- Consumes: `AuditConfig` (for `ignore_sections`).
- Produces:
  - `Locator`, `Span`, `Block`, `Document(file_path, format_name, blocks, warnings)` in `kaidah_id.parsers.ir`, with helper `Block.plain_text` and `Block.span_at(offset) -> Span | None`.
  - `parse_markdown(text: str, file_path: str) -> Document` in `kaidah_id.parsers.markdown_parser`.
  - `parse_typst(text: str, file_path: str) -> Document` in `kaidah_id.parsers.typst_parser`.
  - `apply_section_filters(doc: Document, config: AuditConfig) -> Document` in `kaidah_id.audit.sections` (marks `skip_audit=True` + `skip_reason` on `code_block`, `Daftar Pustaka`/`References`, `Abstract` English sections, English-dominant paragraphs, `config.ignore_sections`, and tags direct quotation spans).

- [ ] **Step 1: Write failing tests in `tests/test_text_parsers_and_sections.py`**

Cover:
1. Markdown parser skips YAML frontmatter, fenced code blocks (`` ``` ``), inline code `` `analisa` ``, math `$a + b$`, and link targets `(https://example.com/analisa)`, preserves 1-based line numbers, and sets `Span.italic=True` on `*throughput*` and `_router_`.
2. Typst parser skips `//` and `/* */` comments, `#import`/`#set`/`#show`/`#let` directives, raw code blocks, math `$...$`, and `@citation` tokens; extracts headings (`= Bab 1`), paragraphs, and marks `_throughput_` and `#emph[latency]` with `Span.italic=True`.
3. `apply_section_filters` skips blocks under `# Abstract` (English), `# Daftar Pustaka`, and `config.ignore_sections`, while keeping Indonesian body paragraphs audited (`skip_audit=False`).

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_text_parsers_and_sections.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `ir.py`, `markdown_parser.py`, `typst_parser.py`, and `sections.py`**

- [ ] **Step 4: Run tests and linters**

Run: `uv run pytest tests/test_text_parsers_and_sections.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 5: Rich Document Parsers (DOCX, GenOffice JSON, PDF) and Parser Registry

**Files:**
- Create: `src/kaidah_id/parsers/docx_parser.py`
- Create: `src/kaidah_id/parsers/genoffice_parser.py`
- Create: `src/kaidah_id/parsers/pdf_parser.py`
- Create: `src/kaidah_id/parsers/registry.py`
- Test: `tests/test_rich_parsers.py`

**Interfaces:**
- Consumes: `Document`, `Block`, `Span`, `Locator`, `parse_markdown`, `parse_typst`.
- Produces:
  - `parse_docx(path: Path) -> Document`
  - `parse_genoffice_json(path: Path) -> Document`
  - `parse_pdf(path: Path) -> Document`
  - `parse_file(path: Path, explicit_format: str | None = None) -> Document` and `parse_text(text: str, format_name: str = "markdown", virtual_path: str = "<stdin>") -> Document` in `kaidah_id.parsers.registry` (raises `UnsupportedFormatError` on unknown format).

- [ ] **Step 1: Write failing tests in `tests/test_rich_parsers.py`**

Cover:
1. DOCX generated on the fly with `python-docx`: heading, body paragraph with italic run (`throughput`), bold run, and table cell -> `parse_docx` preserves `Span.italic=True` and `file:paragraph N` locator.
2. GenOffice JSON fixture modeled after `ops/blocks.json` (`insert_content` / `replace_blocks` with `html` containing `<p>Pengujian <i>throughput</i> pada {{NAMA}}</p>` and `<code>analisa()</code>`) -> `parse_genoffice_json` preserves `Span.italic=True`, strips/skips `{{NAMA}}` placeholders and `<code>` spans, and records JSON line numbers.
3. PDF parser unit tests: (a) minimal real PDF or mocked `pdfminer.six` layout elements with `TimesNewRomanPS-ItalicMT` font yields `Span.italic=True` and `file:page 1 para 1`; (b) PDF whose font names carry no italic/oblique metadata emits `pdf_style_limited` in `Document.warnings` so italic rules degrade gracefully without false-positive storms.
4. `parse_file` dispatches `.md`, `.txt`, `.typ`, `.docx`, `.json`, `.pdf` and rejects `.png` with `UnsupportedFormatError`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_rich_parsers.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `docx_parser.py`, `genoffice_parser.py`, `pdf_parser.py`, and `registry.py`**

- [ ] **Step 4: Run tests and linters**

Run: `uv run pytest tests/test_rich_parsers.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 6: Deterministic Rule Engine Core & Spelling, Punctuation, and Preposition Rules

**Files:**
- Create: `src/kaidah_id/audit/findings.py`
- Create: `src/kaidah_id/audit/rules/__init__.py`
- Create: `src/kaidah_id/audit/rules/base.py`
- Create: `src/kaidah_id/audit/rules/nonstandard.py`
- Create: `src/kaidah_id/audit/rules/punctuation.py`
- Create: `src/kaidah_id/audit/rules/prepositions.py`
- Test: `tests/test_rules_core.py`

**Interfaces:**
- Consumes: `Document`, `Block`, `Span`, `AuditConfig`, `KaidahRepository`.
- Produces:
  - `Severity = Literal["error", "warning", "ambiguous", "info"]`
  - `Finding(locator, category, rule_id, eyd_rule_id, eyd_url, severity, problem, suggestion, excerpt)` with `to_text_line() -> str` and `to_dict() -> dict`.
  - `RuleContext(config, repo, nonstandard_map, loanwords, foreign_terms, pleonasms, eyd_url_lookup, pdf_style_limited)` and `Rule` protocol (`check(block: Block, ctx: RuleContext) -> list[Finding]`).
  - Rules: `NonstandardWordRule` (`K-BAKU-01`), `PunctuationRule` (`K-TANDA-01` spacing before punctuation/double spaces, `K-KOMA-01` missing comma before `tetapi`/`melainkan`/`sedangkan`, `K-KOMA-02` stray comma before `dan`/`atau` in simple two-item pairs), `PrepositionRule` (`K-DI-01` definite wrong joined forms `dimana`/`disini`/`disana`/`diatas`/`dibawah`/`didalam`/`diluar`/`kesini`/`kesana`, `K-DI-02` ambiguous separated `di <verb-stem>` candidates flagged `ambiguous`).

- [ ] **Step 1: Write failing tests in `tests/test_rules_core.py`**

Cover:
1. `NonstandardWordRule`: catches `analisa`, `aktifitas`, `resiko`, `praktek` as `error` citing `analisis`, `aktivitas`, `risiko`, `praktik`; ignores tokens inside `code`/`math`/`quote` spans and `config.ignore_terms`.
2. `PunctuationRule`: catches space before comma/period (`hasil , ini .`), missing comma before `tetapi`/`melainkan`/`sedangkan` (`Jaringan cepat tetapi tidak stabil.`), and passes `Jaringan cepat, tetapi tidak stabil.`.
3. `PrepositionRule`: catches `dimana`, `disini`, `diatas`, `dibawah`, `didalam` as `error` (`K-DI-01`), passes `di atas`, `di dalam`, `diubah`; flags separated passive-verb candidate `di ubah` / `di buat` as `ambiguous` (`K-DI-02`), never `error`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_rules_core.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `findings.py`, `rules/base.py`, `nonstandard.py`, `punctuation.py`, and `prepositions.py`**

- [ ] **Step 4: Run tests and linters**

Run: `uv run pytest tests/test_rules_core.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 7: Particles/Numbers, Style-Aware Italics, Capitalization/Pleonasm Rules & Audit Engine

**Files:**
- Create: `src/kaidah_id/audit/rules/particles_numbers.py`
- Create: `src/kaidah_id/audit/rules/italics.py`
- Create: `src/kaidah_id/audit/rules/capitalization_pleonasm.py`
- Create: `src/kaidah_id/audit/engine.py`
- Test: `tests/test_rules_extended_and_engine.py`

**Interfaces:**
- Consumes: `parse_file`, `parse_text`, `apply_section_filters`, `RuleContext`, all rules, `lookup_kbbi`, `lookup_pasti`.
- Produces:
  - `ParticlesNumbersRule` (`K-ANGKA-01` currency `Rp 50.000` -> `Rp50.000`, `10 %` -> `10%`, `s/d` -> `s.d.`, `dkk` without period, `a/n` -> `a.n.`, wrong joined `pun` such as `apapun`/`siapapun`/`kapanpun`/`dimanapun` -> `apa pun`/`siapa pun`/`kapan pun`/`di mana pun`, excluding the 13 EYD V fused conjunctions `adapun`, `andaipun`, `ataupun`, `bagaimanapun`, `biarpun`, `jikapun`, `kalaupun`, `kendatipun`, `maupun`, `meskipun`, `sekalipun`, `sungguhpun`, `walaupun`).
  - `ItalicsRule` (`K-MIRING-01` unitalicized unassimilated foreign term, `K-MIRING-02` over-italicized assimilated KBBI loanword like `*analisis*`, `K-ISTILAH-01` PASTI equivalent advisory under `akademik-teknis` / `warning` under `formal-ketat`; automatically suppresses `K-MIRING-01` when `ctx.pdf_style_limited` is True).
  - `CapitalizationPleonasmRule` (`K-KAP-01` lowercase sentence start, `K-PLEO-01` mechanical pleonasms like `agar supaya`, `para hadirin`, `sangat ... sekali`, `adalah merupakan`).
  - `AuditResult(file_path, profile, offline, findings, skipped_sections, warnings, counts, gate_passed, exit_code)` and `audit_file(path, repo, config=None, profile=None, online=False, client=None) -> AuditResult` + `audit_text(text, repo, format_name="markdown", ...) -> AuditResult` in `kaidah_id.audit.engine`.

- [ ] **Step 1: Write failing tests in `tests/test_rules_extended_and_engine.py`**

Cover:
1. `ParticlesNumbersRule`: flags `Rp 50.000`, `15 %`, `s/d`, `a/n`, `apapun` (EYD V: `apa pun`), passes `Rp50.000`, `15%`, `s.d.`, `a.n.`, `walaupun`, `meskipun`.
2. `ItalicsRule`:
   - `akademik-teknis`: unitalicized `throughput` -> `warning`; italicized `*throughput*` -> pass; over-italicized `*analisis*` -> `warning`; project-ignored `OSPF`/`MikroTik` -> pass.
   - `formal-ketat`: unitalicized `throughput` -> `error`; cached PASTI term `server` -> `warning` suggesting `peladen`/`pelayan`.
   - `pdf_style_limited=True`: suppresses `K-MIRING-01` false positives and preserves warning in `AuditResult.warnings`.
3. `CapitalizationPleonasmRule`: flags `agar supaya` and `adalah merupakan` as `warning` (`error` in `formal-ketat`).
4. `audit_file` exit code contract:
   - Clean Indonesian Markdown with English `Abstract`, `Daftar Pustaka`, fenced code containing `analisa`, and italicized `*throughput*` -> `gate_passed=True`, `exit_code=0`.
   - Document with only `ambiguous` (`di ubah`) and `info` -> `gate_passed=True`, `exit_code=0`.
   - Document with 1 `warning` (unitalicized `throughput` or `agar supaya`) and 0 `error` -> `gate_passed=False`, `exit_code=1`.
   - Offline default never invokes HTTP client even if unknown words appear; `--online` invokes `lookup_kbbi` with bounded budget.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_rules_extended_and_engine.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `particles_numbers.py`, `italics.py`, `capitalization_pleonasm.py`, and `engine.py`**

- [ ] **Step 4: Run tests and linters**

Run: `uv run pytest tests/test_rules_extended_and_engine.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 8: CLI (`kaidah-id`), Runtime-Measured Tables, `--numbered`, and Dynamic Completions

**Files:**
- Create: `src/kaidah_id/cli/__init__.py`
- Create: `src/kaidah_id/cli/formatters.py`
- Create: `src/kaidah_id/cli/main.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `KaidahRepository`, `sync_eyd`, `lookup_kbbi`, `lookup_pasti`, `audit_file`, `audit_text`, `get_db_path`, `get_sync_reports_dir`.
- Produces:
  - `render_table(headers: list[str], rows: list[list[str]], numbered: bool = False) -> str` in `kaidah_id.cli.formatters` (computes column widths dynamically from `max(len(cell))`).
  - `format_audit_text(result: AuditResult, numbered: bool = False) -> str` matching `file:line [category] RULE-ID (severity) problem -> suggestion [EYD-ID]` plus summary line.
  - `main(argv: list[str] | None = None) -> int` in `kaidah_id.cli.main` supporting:
    - `-h` / `--help` (exit 0, `Usage:` on stdout, zero DB/network side effects)
    - `help <subcommand>` and `<subcommand> -h`
    - `completions bash|fish` and `completions install [--fish|--bash|--uninstall]` (primary shell detection via `$SHELL` / `passwd`)
    - `__complete <completed-words...> <partial>` (full per-position grammar for BOTH bare and `-` partials, returning `__FILE_COMPLETION__` for file path positions)
    - `sync [--force] [--notify] [--history] [--numbered] [--json]`
    - `status [--json]`
    - `search <query> [--chapter <name>] [--limit N] [--numbered] [--json]`
    - `rule <rule_id> [--json]`
    - `kbbi <word> [--refresh] [--offline] [--json]`
    - `pasti <term> [--direction foreign|id] [--mode exact|contains] [--domain <ranah>] [--refresh] [--offline] [--json]`
    - `audit <path> [--profile akademik-teknis|formal-ketat|umum] [--online] [--config <file>] [--format text|json] [--numbered]`

- [ ] **Step 1: Write failing tests in `tests/test_cli.py`**

Cover:
1. `-h`, `--help`, `help audit`, `audit -h` exit `0`, print `Usage:`, and do not create DB files.
2. `completions bash` and `completions fish` emit valid scripts (verify fish script syntax with `fish --no-execute` when `fish` is available, bash with `bash -n`).
3. `__complete` candidate matrix:
   - `kaidah-id ""` -> includes `sync`, `status`, `search`, `rule`, `kbbi`, `pasti`, `audit`, `completions`, `help`.
   - `kaidah-id audit ""` and `kaidah-id audit --` -> includes `--profile`, `--online`, `--format`, `--numbered`, `--config`.
   - `kaidah-id audit --profile ""` -> `akademik-teknis`, `formal-ketat`, `umum`.
   - `kaidah-id audit --format ""` -> `text`, `json`.
   - `kaidah-id audit --config ""` -> `__FILE_COMPLETION__`.
4. `render_table` widens columns dynamically when a cell exceeds default width and prepends right-aligned `#` column when `numbered=True`.
5. `audit` CLI exits `0` on clean/ambiguous-only doc, `1` on `warning` or `error`, `2` on missing file.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `formatters.py` and `main.py`**

- [ ] **Step 4: Run tests, linters, and `script-conformance`**

Run: `uv run pytest tests/test_cli.py -v && uv run ruff check .`
Expected: PASS.

---

### Task 9: Thin MCP Server (`kaidah-id-mcp`), Packaging Assets, and Repo Governance Sync

**Files:**
- Create: `src/kaidah_id/mcp/__init__.py`
- Create: `src/kaidah_id/mcp/server.py`
- Create: `packaging/systemd/kaidah-id-sync.service`
- Create: `packaging/systemd/kaidah-id-sync.timer`
- Modify: `README.md`
- Modify: `docs/ARCHITECTURE.md`
- Modify: `docs/DATABASE_SCHEMA.md`
- Modify: `docs/contracts/doc-contracts.json`
- Modify: `scripts/verify_pipeline.py`
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `KaidahRepository`, `lookup_kbbi`, `lookup_pasti`, `audit_file`, `audit_text`.
- Produces:
  - FastMCP server `kaidah-id` with 5 tools:
    1. `eyd_search(query: str, chapter: str | None = None, limit: int = 8) -> str`
    2. `eyd_get(rule_id: str) -> str`
    3. `kbbi_lookup(word: str, refresh: bool = False, offline: bool = False) -> str`
    4. `pasti_lookup(term: str, direction: str = "foreign", match_mode: str = "exact", domain: str = "0", refresh: bool = False, offline: bool = False) -> str`
    5. `bahasa_audit(path: str | None = None, text: str | None = None, format_name: str = "markdown", profile: str | None = None, online: bool = False) -> str`
  - Every tool returns structured JSON text in tool content (never relying on metadata, compatible with OpenCode Code Mode).
  - Systemd user unit templates in `packaging/systemd/` gating on `After=internet-online.target` and `Wants=internet-online.target`.

- [ ] **Step 1: Write failing tests in `tests/test_mcp_server.py`**

Cover:
1. All 5 MCP tools are registered with expected names and schemas.
2. `eyd_search` and `eyd_get` return JSON strings with rule clauses and URLs from an isolated `tmp_path` DB.
3. `bahasa_audit` works on both `text` input and file `path` input, returning JSON with `gate_passed`, `counts`, and `findings`.
4. `bahasa_audit` with neither `path` nor `text` returns structured error JSON (never unhandled traceback).

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/test_mcp_server.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `mcp/server.py`, systemd unit templates, and update scaffold governance docs (`README.md`, `docs/ARCHITECTURE.md`, `docs/DATABASE_SCHEMA.md`, `docs/contracts/doc-contracts.json`, `scripts/verify_pipeline.py`)**

- [ ] **Step 4: Run full repo verification**

Run: `uv run pytest && uv run ruff check . && uv run ruff format --check . && python3 scripts/verify_pipeline.py && project-scaffold audit .`
Expected: All tests green, ruff clean, pipeline PASS, scaffold audit clean.

---

### Task 10: Host Integration (CLI on PATH, Gateway MCP Registration, Report Pipeline Skill, Live EYD V Smoke Sync)

**Files:**
- Modify (in `~/.config/opencode` worktree): `mcp-gateway/config.json`
- Modify (in `~/.config/opencode` worktree): `opencode.jsonc`
- Create (in `~/.agents` worktree): `skills/auditing-indonesian-standards/SKILL.md`
- Symlink: `~/.config/opencode/skills/auditing-indonesian-standards -> ~/.agents/skills/auditing-indonesian-standards`
- Modify (in `~/.config/opencode` worktree): `skills/reviewing-report-semantics/SKILL.md` (add mechanical language gate reference to Gate Order)
- Modify (in `~/.scripts` worktree): `docs/custom-scripts.md` (register `kaidah-id` CLI entry)

**Interfaces:**
- Consumes: Installed `kaidah-id` and `kaidah-id-mcp` binaries from `~/.clone/Github/SuperBypassUdinnn/kaidah-id/.venv/bin/`.
- Produces:
  - `~/.local/bin/kaidah-id` symlink -> repo `.venv/bin/kaidah-id`, verified with `script-conformance --script ~/.local/bin/kaidah-id full` and `--numbered`, plus `kaidah-id completions install`.
  - Tier A entry `kaidah-id` in `mcp-gateway/config.json` and `opencode.jsonc` (`type: "remote"`, `url: "http://127.0.0.1:4190/mcp/kaidah-id"`), kept opt-in via `mcp-profiles` (NOT added to core default).
  - Live `kaidah-id sync` populating `~/.local/share/kaidah-id/kaidah.db` with all 41 EYD V pages, verified via `kaidah-id status` and `kaidah-id search "huruf miring"`.
  - Report pipeline skill `auditing-indonesian-standards` wired between layout check and `reviewing-report-semantics`.
  - Systemd timer installation (`packaging/systemd/kaidah-id-sync.{service,timer}`) prepared and presented for explicit user approval before enabling.

- [ ] **Step 1: Install CLI symlink, completions, and run `script-conformance`**

Run:
```bash
ln -sf ~/.clone/Github/SuperBypassUdinnn/kaidah-id/.venv/bin/kaidah-id ~/.local/bin/kaidah-id
kaidah-id completions install
~/.scripts/tests/script-conformance --script ~/.local/bin/kaidah-id full
~/.scripts/tests/script-conformance --numbered --script ~/.local/bin/kaidah-id
```
Expected: Both conformance checks exit `0`.

- [ ] **Step 2: Run live EYD V sync smoke verification**

Run: `kaidah-id sync && kaidah-id status && kaidah-id search "huruf miring" --numbered`
Expected: 41 pages synced from `https://ejaan.kemendikdasmen.go.id/`, non-zero EYD V rules indexed, `huruf miring` returns `EYD-HURUF-MIRING-*`.

- [ ] **Step 3: Wire Tier A MCP server in `~/.config/opencode` worktree and validate JSONC**

Add `kaidah-id` server command (`~/.clone/Github/SuperBypassUdinnn/kaidah-id/.venv/bin/kaidah-id-mcp`) to `mcp-gateway/config.json` and `type: "remote"` entry to `opencode.jsonc`. Verify with `~/.config/opencode/scripts/jsonc-check`.

- [ ] **Step 4: Author `auditing-indonesian-standards` skill in `~/.agents` worktree, symlink it, and update `reviewing-report-semantics/SKILL.md`**

- [ ] **Step 5: Pause for explicit user approval before enabling `kaidah-id-sync.timer` and before any git commit in `kaidah-id`**


