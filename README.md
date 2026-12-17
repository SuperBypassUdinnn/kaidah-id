# kaidah-id

[![CI](https://github.com/SuperBypassUdinnn/kaidah-id/actions/workflows/ci.yml/badge.svg)](https://github.com/SuperBypassUdinnn/kaidah-id/actions/workflows/ci.yml)
[![CodeQL](https://github.com/SuperBypassUdinnn/kaidah-id/actions/workflows/codeql.yml/badge.svg)](https://github.com/SuperBypassUdinnn/kaidah-id/actions/workflows/codeql.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)

Standalone Indonesian language standards toolkit and deterministic mechanical
document auditor grounded in official Badan Bahasa sources: EYD V, KBBI VI, and
PASTI.

Production project initialized with **project-scaffold**.

## Continuous Integration

Every push to `main` and every pull request runs lint, the test suite on Python
3.12, 3.13, and 3.14, documentation drift and backlog parity gates, a wheel
build with an install smoke test, and CodeQL security analysis. Releases are
produced from `v*.*.*` tags. See [docs/CI.md](docs/CI.md) for the pipeline,
branch protection rules, and release process.

- **Architecture Mode**: `standalone`
- **Active Stacks**: `python`
- **Database**: `sqlite`
- **Infrastructure**: `none`

## Getting Started

### 1. Workstation Setup & Git Hooks
Run the automated git hooks installer:
```bash
bash scripts/install_git_hooks.sh
```

### 2. Verification Pipeline
Verify that all tests, linters, and analysis pass cleanly:
```bash
# Fast iteration check
python3 scripts/verify_pipeline.py --fast

# Full comprehensive check
python3 scripts/verify_pipeline.py
```

### 3. Backlog Status Check
Verify parity between `.planning/README.md` and feature logs in `docs/backlog/features/`:
```bash
python3 scripts/sync_backlog_status.py --check
```

### 4. Documentation Drift Check
Verify that governing documentation stays synchronized with code changes:
```bash
python3 scripts/doc_drift_check.py --check
```

## Markdown Emphasis Handling

The Markdown parser recognizes `*italic*`, `**bold**`, `***bold italic***`, and
nested emphasis such as `**prefix *italic term***`. Audit rules evaluate each
term from its rendered emphasis state, so K-MIRING-01 and K-MIRING-02 do not
depend on positional pairing of delimiter characters.

## Repository Structure

```text
.
├── .github/workflows/        # CI/CD pipeline definitions
├── .githooks/                # Pre-commit quality gate hooks
├── .planning/                # Architectural roadmap and plan catalog
├── docs/
│   ├── ARCHITECTURE.md       # High-level system design
│   ├── api/                  # OpenAPI contracts
│   ├── contracts/            # Documentation drift contract map
│   └── backlog/features/     # Task-level feature execution logs
├── packaging/
│   └── systemd/              # systemd user unit templates (sync service & timer)
├── scripts/                  # Automated verification and sync tools
├── src/kaidah_id/
│   ├── mcp/                  # Thin MCP server (kaidah-id-mcp)
│   └── ...                   # Core modules (db, audit, sources, parsers, cli)
├── AGENTS.md                 # AI agent governance and rules
├── opencode.jsonc            # OpenCode workspace configuration
└── README.md
```

## AI Agent Governance
This project follows strict AI worker invariants documented in [`AGENTS.md`](AGENTS.md).
