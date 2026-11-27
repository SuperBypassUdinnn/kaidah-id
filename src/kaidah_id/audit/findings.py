# Purpose: Finding data model, severity/category types, and pipeline output formatters for kaidah-id audits.
# Data & Logic Flow: Encapsulates immutable mechanical audit findings emitted by deterministic rules and serializes them into Section 6.4 text lines and JSON-compatible dictionaries.
# Key Components: Severity, Category, BLOCKING_SEVERITIES, Finding

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from kaidah_id.parsers.ir import Locator

Severity = Literal["error", "warning", "ambiguous", "info"]
Category = Literal[
    "nonstandard",
    "punctuation",
    "preposition",
    "particle_number",
    "italic",
    "capitalization",
    "pleonasm",
    "term_equivalent",
]

BLOCKING_SEVERITIES: frozenset[Severity] = frozenset({"error", "warning"})


@dataclass(frozen=True)
class Finding:
    """Single deterministic language audit finding linked to a document locator and EYD V rule."""

    locator: Locator
    category: Category
    rule_id: str
    eyd_rule_id: str
    eyd_url: str
    severity: Severity
    problem: str
    suggestion: str
    excerpt: str = ""

    def is_blocking(self) -> bool:
        """Return True when this finding fails the mechanical language gate."""
        return self.severity in BLOCKING_SEVERITIES

    def to_text_line(self) -> str:
        """Render the finding in the pipeline-compatible single-line text format."""
        loc = self.locator.format_short()
        rule_ref = f" [{self.eyd_rule_id}]" if self.eyd_rule_id else ""
        return (
            f"{loc} [{self.category}] {self.rule_id} ({self.severity}) "
            f"{self.problem} -> {self.suggestion}{rule_ref}"
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize the finding into a JSON-compatible dictionary."""
        return {
            "locator": self.locator.format_short(),
            "file_path": self.locator.file_path,
            "line": self.locator.line,
            "page": self.locator.page,
            "paragraph": self.locator.paragraph,
            "column": self.locator.column,
            "detail": self.locator.detail,
            "category": self.category,
            "rule_id": self.rule_id,
            "eyd_rule_id": self.eyd_rule_id,
            "eyd_url": self.eyd_url,
            "severity": self.severity,
            "problem": self.problem,
            "suggestion": self.suggestion,
            "excerpt": self.excerpt,
        }
