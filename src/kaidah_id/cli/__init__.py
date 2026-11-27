# Purpose: CLI package initialization for kaidah-id.
# Data & Logic Flow: Exposes formatters and main entry point.
# Key Components: formatters, main

from kaidah_id.cli.formatters import format_audit_text, render_table
from kaidah_id.cli.main import main

__all__ = ["format_audit_text", "main", "render_table"]
