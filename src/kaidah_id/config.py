# Purpose: Project configuration discovery and profile validation for kaidah-id audits.
# Data & Logic Flow: Walks upward from an audited path to locate .kaidah.toml and .kaidahignore, parses both, applies CLI overrides, and returns an immutable AuditConfig.
# Key Components: ProfileName, AuditConfig, load_project_config

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

ProfileName = Literal["akademik-teknis", "formal-ketat", "umum"]

DEFAULT_PROFILE: ProfileName = "akademik-teknis"
VALID_PROFILES: frozenset[str] = frozenset({"akademik-teknis", "formal-ketat", "umum"})
CONFIG_FILENAME = ".kaidah.toml"
IGNORE_FILENAME = ".kaidahignore"


@dataclass(frozen=True)
class AuditConfig:
    """Normalized configuration governing rule severities and audit exclusions."""

    profile: ProfileName = DEFAULT_PROFILE
    ignore_terms: frozenset[str] = field(default_factory=frozenset)
    ignore_rules: frozenset[str] = field(default_factory=frozenset)
    ignore_sections: frozenset[str] = field(default_factory=frozenset)


def _iter_search_dirs(start_dir: Path) -> list[Path]:
    """Return directories from start_dir up to the nearest repository or filesystem root."""
    dirs: list[Path] = []
    current = start_dir.resolve()
    while True:
        dirs.append(current)
        if (current / ".git").exists() or current.parent == current:
            break
        current = current.parent
    return dirs


def _find_upward(search_dirs: list[Path], filename: str) -> Path | None:
    """Return the first matching file in search_dirs, or None if absent."""
    for directory in search_dirs:
        candidate = directory / filename
        if candidate.is_file():
            return candidate
    return None


def _parse_string_list(data: dict[str, Any], key: str, source: Path) -> list[str]:
    """Validate and extract an optional list of strings from parsed TOML data."""
    raw = data.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"Expected '{key}' to be a list of strings in {source}")
    return raw


def _parse_kaidahignore(path: Path) -> set[str]:
    """Parse newline-delimited ignored terms, skipping blank lines and '#' comments."""
    terms: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        terms.add(stripped.lower())
    return terms


def _validate_profile(value: str) -> ProfileName:
    """Validate that a profile string belongs to the supported ProfileName set."""
    if value not in VALID_PROFILES:
        allowed = ", ".join(sorted(VALID_PROFILES))
        raise ValueError(f"Invalid profile {value!r}; expected one of: {allowed}")
    return cast(ProfileName, value)


def load_project_config(
    target_path: Path | None,
    explicit_config: Path | None = None,
    profile_override: str | None = None,
) -> AuditConfig:
    """Discover and merge .kaidah.toml, .kaidahignore, and explicit overrides."""
    search_dirs: list[Path] = []
    if target_path is not None:
        resolved = target_path.resolve()
        start_dir = resolved if resolved.is_dir() else resolved.parent
        search_dirs = _iter_search_dirs(start_dir)

    toml_path: Path | None
    if explicit_config is not None:
        toml_path = explicit_config.expanduser()
        if not toml_path.is_file():
            raise FileNotFoundError(f"Configuration file not found: {toml_path}")
    else:
        toml_path = _find_upward(search_dirs, CONFIG_FILENAME)

    raw_toml: dict[str, Any] = {}
    if toml_path is not None:
        raw_toml = tomllib.loads(toml_path.read_text(encoding="utf-8"))

    raw_profile = (
        profile_override if profile_override is not None else raw_toml.get("profile")
    )
    if raw_profile is None:
        profile: ProfileName = DEFAULT_PROFILE
    elif isinstance(raw_profile, str):
        profile = _validate_profile(raw_profile)
    else:
        raise ValueError(f"Expected 'profile' to be a string in {toml_path}")

    ignore_terms: set[str] = set()
    ignore_rules: set[str] = set()
    ignore_sections: set[str] = set()

    if toml_path is not None:
        for term in _parse_string_list(raw_toml, "ignore_terms", toml_path):
            cleaned = term.strip().lower()
            if cleaned:
                ignore_terms.add(cleaned)
        for rule_id in _parse_string_list(raw_toml, "ignore_rules", toml_path):
            cleaned = rule_id.strip()
            if cleaned:
                ignore_rules.add(cleaned)
        for section in _parse_string_list(raw_toml, "ignore_sections", toml_path):
            cleaned = section.strip().lower()
            if cleaned:
                ignore_sections.add(cleaned)

    ignore_path = _find_upward(search_dirs, IGNORE_FILENAME)
    if ignore_path is None and explicit_config is not None:
        sibling_ignore = explicit_config.expanduser().resolve().parent / IGNORE_FILENAME
        if sibling_ignore.is_file():
            ignore_path = sibling_ignore

    if ignore_path is not None:
        ignore_terms.update(_parse_kaidahignore(ignore_path))

    return AuditConfig(
        profile=profile,
        ignore_terms=frozenset(ignore_terms),
        ignore_rules=frozenset(ignore_rules),
        ignore_sections=frozenset(ignore_sections),
    )
