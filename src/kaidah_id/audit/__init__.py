# Purpose: Audit pipeline subpackage exporting section-aware filtering, finding models, deterministic rules, and audit engine.
# Data & Logic Flow: Re-exports section filters, immutable Finding/severity types, RuleContext helpers, all deterministic rules, and audit engine entry points.
# Key Components: Finding, Severity, Rule, RuleContext, build_rule_context, NonstandardWordRule, PunctuationRule, PrepositionRule, ParticlesNumbersRule, ItalicsRule, CapitalizationPleonasmRule, AuditResult, audit_file, audit_text, apply_section_filters

from __future__ import annotations

from kaidah_id.audit.engine import AuditResult, audit_file, audit_text
from kaidah_id.audit.findings import BLOCKING_SEVERITIES, Category, Finding, Severity
from kaidah_id.audit.rules import (
    CapitalizationPleonasmRule,
    ItalicsRule,
    NonstandardWordRule,
    ParticlesNumbersRule,
    PrepositionRule,
    PunctuationRule,
    Rule,
    RuleContext,
    build_rule_context,
)
from kaidah_id.audit.sections import (
    ENGLISH_STOPWORDS,
    INDONESIAN_STOPWORDS,
    apply_section_filters,
    is_english_dominant,
)

__all__ = [
    "BLOCKING_SEVERITIES",
    "ENGLISH_STOPWORDS",
    "INDONESIAN_STOPWORDS",
    "AuditResult",
    "CapitalizationPleonasmRule",
    "Category",
    "Finding",
    "ItalicsRule",
    "NonstandardWordRule",
    "ParticlesNumbersRule",
    "PrepositionRule",
    "PunctuationRule",
    "Rule",
    "RuleContext",
    "Severity",
    "apply_section_filters",
    "audit_file",
    "audit_text",
    "build_rule_context",
    "is_english_dominant",
]
