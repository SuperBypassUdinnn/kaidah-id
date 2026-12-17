# Feature Log: F-002 Markdown Emphasis Parsing

- **Parent Plan**: [`.planning/01-architecture-mvp.md`](../../../.planning/01-architecture-mvp.md)
- **Target Issue**: N/A (global setup proposal `P-20261215-04`)
- **Status**: In Progress
- **Branch**: `fix/markdown-emphasis-parsing`
- **Author**: AI Agent / Developer

## 1. Problem Statement & Scope

The Markdown parser pairs emphasis delimiters positionally. A nested bold-and-italic span such as `**Auto *Scaling***` can therefore consume a later unrelated italic span and report false K-MIRING-01 or K-MIRING-02 findings.

The change is limited to emphasis delimiter handling in the Markdown parser and its regression tests. The audit rule semantics and existing finding counts remain unchanged.

## 2. Acceptance Criteria

- `***term***` parses as bold and italic.
- `**term**` parses as bold only.
- `*term*` parses as italic only.
- `**prefix *term***` parses as bold with one nested italic span.
- The four regression cases preserve K-MIRING-01 for an unitalicized foreign term and K-MIRING-02 for an italicized loanword.
- Existing tests and the full verification pipeline pass.

## 3. Implementation Checklist

- [x] Add failing parser and audit regression tests.
- [x] Fix delimiter-run matching without changing audit rule semantics.
- [x] Run targeted tests, the full pipeline, documentation drift, and backlog parity checks.
- [x] Complete the two-axis code review gate.

## 4. Objective Verification Matrix

| Command | Result | Notes |
| :--- | :--- | :--- |
| `pytest -q tests/test_text_parsers_and_sections.py tests/test_rules_extended_and_engine.py` | PASS | 63 targeted tests passed |
| `pytest -q` | PASS | 150 repository tests passed |
| `python3 scripts/verify_pipeline.py` | PASS | Ruff, formatting, pytest, and documentation drift passed |
| `python3 scripts/doc_drift_check.py --check` | PASS | Documentation consistency verified |
| `python3 scripts/sync_backlog_status.py --check` | PASS | Backlog parity verified |

## 5. Review Results

- **Standards**: 0 hard violations. The reviewer noted one judgement-call duplication smell between the backtick and emphasis run scanners. No shared helper was extracted because the two scans have different semantics, and a generic scanner would broaden this surgical bug fix contrary to the repository's KISS and change-discipline rules.
- **Spec**: 0 missing requirements, 0 incorrect implementations, and 0 scope creep. The two new regression tests and the live CLI probe preserve the required K-MIRING findings without false findings on nested emphasis.
