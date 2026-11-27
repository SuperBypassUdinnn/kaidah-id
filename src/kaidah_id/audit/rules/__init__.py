# Purpose: Deterministic rule registry subpackage exporting all audit rules and shared context helpers.
# Data & Logic Flow: Re-exports the Rule protocol, RuleContext builder, and all deterministic rules for the audit engine and tests.
# Key Components: Rule, RuleContext, build_rule_context, NonstandardWordRule, PunctuationRule, PrepositionRule, ParticlesNumbersRule, ItalicsRule, CapitalizationPleonasmRule

from __future__ import annotations

from kaidah_id.audit.rules.base import (
    DEFAULT_EYD_URLS,
    EYD_BASE_URL,
    Rule,
    RuleContext,
    build_rule_context,
    default_eyd_url_lookup,
    resolve_eyd_url,
)
from kaidah_id.audit.rules.capitalization_pleonasm import CapitalizationPleonasmRule
from kaidah_id.audit.rules.italics import ItalicsRule
from kaidah_id.audit.rules.nonstandard import NonstandardWordRule
from kaidah_id.audit.rules.particles_numbers import ParticlesNumbersRule
from kaidah_id.audit.rules.prepositions import (
    DEFINITE_JOINED_PREPOSITIONS,
    PASSIVE_VERB_CANDIDATES,
    PrepositionRule,
)
from kaidah_id.audit.rules.punctuation import PunctuationRule

__all__ = [
    "DEFAULT_EYD_URLS",
    "DEFINITE_JOINED_PREPOSITIONS",
    "EYD_BASE_URL",
    "PASSIVE_VERB_CANDIDATES",
    "CapitalizationPleonasmRule",
    "ItalicsRule",
    "NonstandardWordRule",
    "ParticlesNumbersRule",
    "PrepositionRule",
    "PunctuationRule",
    "Rule",
    "RuleContext",
    "build_rule_context",
    "default_eyd_url_lookup",
    "resolve_eyd_url",
]
