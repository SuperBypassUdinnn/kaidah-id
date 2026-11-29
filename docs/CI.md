# Continuous Integration and Delivery

This document describes the automated quality gates, release flow, and branch
protection for `kaidah-id`. The workflows live in `.github/workflows/`.

## Pipeline overview

| Workflow | Trigger | Purpose |
|---|---|---|
| `CI` | push to `main`, pull request to `main`, manual | Lint, multi-version tests, documentation gates, package build |
| `CodeQL` | push to `main`, pull request to `main`, weekly, manual | Static security analysis (`security-extended`) |
| `Release` | tag `v*.*.*`, manual | Build artifacts, publish a GitHub release, optional PyPI publish |
| Dependabot | weekly | Grouped updates for `uv` dependencies and GitHub Actions |

## CI jobs

`CI` runs on every pull request and on every push to `main`. Jobs share a
`uv` cache keyed on `uv.lock`, and superseded runs are cancelled through a
concurrency group. Every third-party action is pinned to a commit SHA with a
version comment, and Dependabot keeps those pins current.

1. **Lint and format** — `ruff check` and `ruff format --check`.
2. **Test (Python 3.12, 3.13, 3.14)** — the full `pytest` suite with coverage,
   failing below 75 percent total coverage. The 3.12 leg uploads `coverage.xml`.
3. **Docs and backlog parity** — `scripts/doc_drift_check.py --check` and
   `scripts/sync_backlog_status.py --check`. This job checks out the full
   history so drift detection can compare commit timestamps.
4. **Build distribution** — `uv build`, then installs the built wheel into a
   clean virtual environment and runs `kaidah-id --help` and `kaidah-id status`
   as a packaging smoke test. Artifacts are retained for 14 days.
5. **Dependency audit** — `uv audit --locked` checks the locked dependency set
   against the advisory database and fails on known vulnerabilities. It is a
   required check, so a pull request cannot merge with a vulnerable lockfile.
6. **CI Success** — aggregate gate that fails unless every required job above
   reports `success`. Branch protection requires this single check.

## Branch protection

The `main` branch is guarded by the repository ruleset `Protect main`:

- Direct pushes and force pushes are rejected; deletion is blocked.
- History must stay linear, so merge commits are disallowed (squash or rebase).
- A pull request is required, with review-thread resolution enabled.
- `CI Success` and `Dependency audit` must pass before merging.
- Repository administrators may bypass the rules only through a pull request
  (`bypass_mode: pull_request`), which preserves an emergency path without
  allowing direct pushes.
- CodeQL `Analyze Python` runs on the same events but is not a required check,
  so analysis latency cannot block a merge.

Inspect the live configuration with:

```bash
ghx api repos/OWNER/kaidah-id/rulesets
ghx api repos/OWNER/kaidah-id/rulesets/<id>
```

## Repository settings

These settings live in the repository configuration rather than in a file:

- Merge commits are disabled; squash and rebase merges are allowed, and squash
  uses the pull request title as the commit subject.
- Merged branches are deleted automatically, and auto-merge is enabled so a
  pull request can be queued once its required checks pass.
- Secret scanning, secret scanning push protection, Dependabot alerts, and
  Dependabot security updates are enabled.

## Local parity

Run the same checks locally before pushing:

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest -q --cov=kaidah_id --cov-fail-under=75
uv audit --locked
uv run python scripts/doc_drift_check.py --check
uv run python scripts/sync_backlog_status.py --check
uv run python scripts/verify_pipeline.py
```

`scripts/verify_pipeline.py` is the convenience wrapper used by the
`.githooks/pre-commit` hook; it runs lint, tests, and the documentation gate.

## Releasing

1. Bump `version` in `pyproject.toml` and refresh `uv.lock`.
2. Merge the change to `main` through a pull request.
3. Tag the merge commit and push the tag:

   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```

The `Release` workflow verifies that the tag matches the project version,
builds the sdist and wheel, smoke-tests the wheel, and publishes a GitHub
release with generated notes and both artifacts.

### Optional PyPI publishing

PyPI publishing is opt-in. Configure a trusted publisher for the `pypi`
environment in the repository settings, then set the repository variable:

```bash
ghx variable set PYPI_PUBLISH true --repo OWNER/kaidah-id
```

When the variable is `true`, the `pypi` job publishes through PyPI trusted
publishing (OIDC) without storing an API token.
