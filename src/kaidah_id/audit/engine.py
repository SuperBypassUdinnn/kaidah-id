# Purpose: Audit engine orchestrating parsing, section filtering, rule execution, and producing AuditResult with gate exit code.
# Data & Logic Flow: Entry points audit_file(path, repo, config, profile, online, client) and audit_text(text, repo, format_name, ...) -> parse, filter sections, build RuleContext, run all rules, aggregate Findings into AuditResult with counts, gate_passed, exit_code, skipped_sections, warnings.
# Key Components: AuditResult, audit_file, audit_text, RULES

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules import (
    Rule,
    RuleContext,
    build_rule_context,
)
from kaidah_id.audit.rules.capitalization_pleonasm import CapitalizationPleonasmRule
from kaidah_id.audit.rules.italics import ItalicsRule
from kaidah_id.audit.rules.nonstandard import NonstandardWordRule
from kaidah_id.audit.rules.particles_numbers import ParticlesNumbersRule
from kaidah_id.audit.rules.prepositions import PrepositionRule
from kaidah_id.audit.rules.punctuation import PunctuationRule
from kaidah_id.audit.sections import apply_section_filters
from kaidah_id.config import AuditConfig, load_project_config
from kaidah_id.db.repository import KaidahRepository
from kaidah_id.parsers.ir import Document
from kaidah_id.parsers.registry import parse_file, parse_text

# All deterministic rules in execution order
RULES: tuple[Rule, ...] = (
    NonstandardWordRule(),
    PunctuationRule(),
    PrepositionRule(),
    ParticlesNumbersRule(),
    ItalicsRule(),
    CapitalizationPleonasmRule(),
)


@dataclass(frozen=True)
class AuditResult:
    """Complete audit result with findings, gate status, and exit code."""

    file_path: str
    profile: str
    offline: bool
    findings: tuple[Finding, ...] = ()
    skipped_sections: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    gate_passed: bool = False
    exit_code: int = 0

    def __post_init__(self) -> None:
        # Compute counts if not provided
        if not self.counts:
            counts: dict[str, int] = {
                "error": 0,
                "warning": 0,
                "ambiguous": 0,
                "info": 0,
            }
            for finding in self.findings:
                counts[finding.severity] = counts.get(finding.severity, 0) + 1
            object.__setattr__(self, "counts", counts)

        # Compute gate_passed and exit_code if not set
        if self.exit_code == 0 and self.gate_passed is False:
            has_blocking = any(
                f.severity in ("error", "warning") for f in self.findings
            )
            object.__setattr__(self, "gate_passed", not has_blocking)
            object.__setattr__(self, "exit_code", 1 if has_blocking else 0)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "file_path": self.file_path,
            "profile": self.profile,
            "offline": self.offline,
            "findings": [f.to_dict() for f in self.findings],
            "skipped_sections": list(self.skipped_sections),
            "warnings": list(self.warnings),
            "counts": self.counts,
            "gate_passed": self.gate_passed,
            "exit_code": self.exit_code,
        }


def _collect_skipped_sections(doc: Document) -> tuple[str, ...]:
    """Extract unique skip reasons from document blocks."""
    reasons: set[str] = set()
    for block in doc.blocks:
        if block.skip_audit and block.skip_reason:
            reasons.add(block.skip_reason)
    return tuple(sorted(reasons))


def _run_rules(
    doc: Document, ctx: RuleContext
) -> tuple[tuple[Finding, ...], tuple[str, ...]]:
    """Execute all rules on document and return findings and warnings."""
    all_findings: list[Finding] = []
    warnings: list[str] = []

    for block in doc.blocks:
        for rule in RULES:
            try:
                findings = rule.check(block, ctx)
                all_findings.extend(findings)
            except Exception as e:
                warnings.append(
                    f"Rule {rule.__class__.__name__} failed on {block.locator.format_short()}: {e}"
                )

    # Also collect parser warnings
    warnings.extend(doc.warnings)

    return tuple(all_findings), tuple(warnings)


def audit_text(
    text: str,
    repo: str,
    format_name: str = "markdown",
    config: AuditConfig | None = None,
    profile: str | None = None,
    online: bool = False,
    client: Any = None,  # KBBI/PASTI client for online lookups
    db_repo: KaidahRepository | None = None,
) -> AuditResult:
    """Audit an in-memory text document.

    Args:
        text: Document text content.
        repo: Repository identifier (for locator context).
        format_name: Document format (markdown, txt, typst, genoffice).
        config: Optional explicit AuditConfig.
        profile: Optional profile override (akademik-teknis, formal-ketat, umum).
        online: Whether to allow live KBBI/PASTI lookups (default False).
        client: Optional client for online lookups.
        db_repo: Optional explicit KaidahRepository for DB-backed lookups and EYD URLs.

    Returns:
        AuditResult with findings, counts, gate status, and exit code.
    """
    # Determine effective profile without reading CWD .kaidah.toml (Tier A safe)
    effective_profile = profile or (config.profile if config else "akademik-teknis")

    if config is None:
        config = AuditConfig(profile=effective_profile)  # type: ignore[arg-type]
    elif profile is not None:
        from dataclasses import replace

        config = replace(config, profile=profile)  # type: ignore[assignment]
        effective_profile = profile

    # Parse document
    try:
        doc = parse_text(text, format_name=format_name, virtual_path=f"{repo}/<stdin>")
    except Exception as e:
        return AuditResult(
            file_path=f"{repo}/<stdin>",
            profile=effective_profile,
            offline=not online,
            exit_code=2,
            warnings=(f"Parse error: {e}",),
        )

    # Apply section filters
    filtered_doc = apply_section_filters(doc, config)

    # Build rule context with explicitly injected repository (if any)
    pdf_style_limited = format_name == "pdf" and any(
        w == "pdf_style_limited" for w in doc.warnings
    )
    ctx = build_rule_context(
        config=config,
        repo=db_repo,
        pdf_style_limited=pdf_style_limited,
        online=online,
        client=client,
    )

    # Run all rules
    findings, warnings = _run_rules(filtered_doc, ctx)

    # Collect skipped sections
    skipped_sections = _collect_skipped_sections(filtered_doc)

    # Add pdf_style_limited advisory warning if applicable
    final_warnings = list(warnings)
    if pdf_style_limited:
        final_warnings.append(
            "pdf_style_limited: italic rules suppressed — embedded fonts lack italic/oblique metadata"
        )

    # Compute counts
    counts: dict[str, int] = {"error": 0, "warning": 0, "ambiguous": 0, "info": 0}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1

    # Determine gate status and exit code
    has_blocking = any(f.severity in ("error", "warning") for f in findings)
    gate_passed = not has_blocking
    exit_code = 1 if has_blocking else 0

    return AuditResult(
        file_path=f"{repo}/<stdin>",
        profile=effective_profile,
        offline=not online,
        findings=findings,
        skipped_sections=skipped_sections,
        warnings=tuple(final_warnings),
        counts=counts,
        gate_passed=gate_passed,
        exit_code=exit_code,
    )


def audit_file(
    path: Path,
    repo: str,
    config: AuditConfig | None = None,
    profile: str | None = None,
    online: bool = False,
    client: Any = None,
    db_repo: KaidahRepository | None = None,
) -> AuditResult:
    """Audit a document file.

    Args:
        path: Path to document file.
        repo: Repository identifier (for locator context).
        config: Optional explicit AuditConfig.
        profile: Optional profile override.
        online: Whether to allow live KBBI/PASTI lookups (default False).
        client: Optional client for online lookups.
        db_repo: Optional explicit KaidahRepository (prevents falling back to global data dir).

    Returns:
        AuditResult with findings, counts, gate status, and exit code.
    """
    target = Path(path)

    # Load project config if not provided
    if config is None:
        config = load_project_config(target, profile_override=profile)
    elif profile is not None:
        from dataclasses import replace

        config = replace(config, profile=profile)  # type: ignore[assignment]

    # Determine effective profile from resolved config
    effective_profile = profile or config.profile

    # Parse document
    try:
        doc = parse_file(target, explicit_format=None)
    except FileNotFoundError:
        return AuditResult(
            file_path=str(target),
            profile=effective_profile,
            offline=not online,
            exit_code=2,
            warnings=(f"File not found: {target}",),
        )
    except IsADirectoryError:
        return AuditResult(
            file_path=str(target),
            profile=effective_profile,
            offline=not online,
            exit_code=2,
            warnings=(f"Expected file, got directory: {target}",),
        )
    except Exception as e:
        return AuditResult(
            file_path=str(target),
            profile=effective_profile,
            offline=not online,
            exit_code=2,
            warnings=(f"Parse error: {e}",),
        )

    # Apply section filters
    filtered_doc = apply_section_filters(doc, config)

    # Check for pdf_style_limited warning
    pdf_style_limited = target.suffix.lower() == ".pdf" and any(
        w == "pdf_style_limited" for w in doc.warnings
    )

    # Build rule context with explicitly injected SQLite repo, falling back to XDG data dir only if omitted
    repo_obj = db_repo
    if repo_obj is None:
        try:
            from kaidah_id.paths import get_data_dir

            data_dir = get_data_dir()
            db_path = data_dir / "kaidah.db"
            if db_path.exists():
                repo_obj = KaidahRepository(db_path)
        except Exception:
            pass

    ctx = build_rule_context(
        config=config,
        repo=repo_obj,
        pdf_style_limited=pdf_style_limited,
        online=online,
        client=client,
    )

    # Run all rules
    findings, warnings = _run_rules(filtered_doc, ctx)

    # Collect skipped sections
    skipped_sections = _collect_skipped_sections(filtered_doc)

    # Add pdf_style_limited advisory warning if applicable
    final_warnings = list(warnings)
    if pdf_style_limited:
        final_warnings.append(
            "pdf_style_limited: italic rules suppressed — embedded fonts lack italic/oblique metadata"
        )

    # Compute counts
    counts: dict[str, int] = {"error": 0, "warning": 0, "ambiguous": 0, "info": 0}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1

    # Determine gate status and exit code
    has_blocking = any(f.severity in ("error", "warning") for f in findings)
    gate_passed = not has_blocking
    exit_code = 1 if has_blocking else 0

    return AuditResult(
        file_path=str(target),
        profile=effective_profile,
        offline=not online,
        findings=findings,
        skipped_sections=skipped_sections,
        warnings=tuple(final_warnings),
        counts=counts,
        gate_passed=gate_passed,
        exit_code=exit_code,
    )
