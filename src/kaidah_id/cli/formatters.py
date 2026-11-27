# Purpose: Runtime-measured table rendering and audit output formatting for kaidah-id CLI.
# Data & Logic Flow: render_table computes column widths dynamically from max(len(cell)) per column.
# format_audit_text produces pipeline-compatible single-line findings plus summary.
# Key Components: render_table, format_audit_text, format_audit_json

from __future__ import annotations

import json

from kaidah_id.audit.engine import AuditResult


def render_table(
    headers: list[str],
    rows: list[list[str]],
    numbered: bool = False,
) -> str:
    """Render a table with runtime-measured column widths.

    Computes each column's width as max(len(cell)) across header and all rows.
    Never uses hard-coded padding. When numbered=True, prepends a right-aligned
    '#' column with 1-based row numbers.
    """
    if not headers:
        return ""

    # Prepare all rows including headers for width calculation
    all_rows = [headers, *rows]

    # Transpose to get columns
    num_cols = len(headers)
    cols: list[list[str]] = [[] for _ in range(num_cols)]
    for row in all_rows:
        # Pad row to match header count
        padded_row = row + [""] * (num_cols - len(row))
        for i, cell in enumerate(padded_row[:num_cols]):
            cols[i].append(str(cell))

    # Compute width per column
    widths = [max(len(cell) for cell in col) for col in cols]

    # Add numbered column if requested
    if numbered:
        num_width = max(len("#"), len(str(len(rows))))
        widths = [num_width, *widths]
        headers = ["#", *headers]
        rows = [[str(i + 1), *row] for i, row in enumerate(rows)]

    # Build format string
    fmt_parts = [f"{{:<{w}}}" for w in widths]
    row_fmt = "  ".join(fmt_parts)

    # Separator line
    sep_parts = ["-" * w for w in widths]
    separator = "  ".join(sep_parts)

    # Build output lines
    lines = []
    lines.append(row_fmt.format(*headers))
    lines.append(separator)
    for row in rows:
        padded_row = row + [""] * (len(widths) - len(row))
        lines.append(row_fmt.format(*padded_row[: len(widths)]))

    return "\n".join(lines)


def format_audit_text(result: AuditResult, numbered: bool = False) -> str:
    """Format AuditResult as pipeline-compatible text lines.

    Each finding: file:line [category] RULE-ID (severity) problem -> suggestion [EYD-ID]
    Summary: Summary: error: N, warning: N, ambiguous: N, info: N (gate: PASS/FAIL, exit=X)
    """
    lines: list[str] = []

    if numbered:
        for i, finding in enumerate(result.findings, 1):
            lines.append(f"{i}  {finding.to_text_line()}")
    else:
        for finding in result.findings:
            lines.append(finding.to_text_line())

    # Summary line
    counts = result.counts
    gate_status = "PASS" if result.gate_passed else "FAIL"
    summary = (
        f"Summary: error: {counts.get('error', 0)}, "
        f"warning: {counts.get('warning', 0)}, "
        f"ambiguous: {counts.get('ambiguous', 0)}, "
        f"info: {counts.get('info', 0)} "
        f"(gate: {gate_status}, exit={result.exit_code})"
    )
    lines.append(summary)

    # Skipped sections and warnings as comments
    for section in result.skipped_sections:
        lines.append(f"# Skipped section: {section}")
    for warning in result.warnings:
        lines.append(f"# Warning: {warning}")

    return "\n".join(lines)


def format_audit_json(result: AuditResult) -> str:
    """Format AuditResult as JSON."""
    return json.dumps(result.to_dict(), ensure_ascii=False, indent=2)
