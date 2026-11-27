# kaidah-id

Production project initialized with **project-scaffold**.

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
