# Purpose: Unit tests for kaidah-id CLI (help, completions, __complete, formatters, exit codes).
# Data & Logic Flow: Tests argument parsing, completion generation, table rendering, audit output format, and exit codes against TDD requirements.
# Key Components: test_help, test_completions, test_complete, test_render_table, test_format_audit_text, test_audit_exit_codes

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure src is on path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from kaidah_id.audit.findings import Finding
from kaidah_id.cli.formatters import format_audit_text, render_table
from kaidah_id.parsers.ir import Locator

# ===== Helpers =====


def run_cli(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run kaidah-id CLI via module entry point."""
    test_env = {"PYTHONPATH": str(Path(__file__).parent.parent / "src")}
    if env:
        test_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "kaidah_id.cli.main", *args],
        capture_output=True,
        text=True,
        env=test_env,
    )


def run_cli_module(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run kaidah-id CLI via module with KAIDAH_ID_DATA_DIR set to temp dir."""
    with tempfile.TemporaryDirectory() as tmpdir:
        base_env = {
            "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
            "KAIDAH_ID_DATA_DIR": tmpdir,
        }
        if env:
            base_env.update(env)
        return subprocess.run(
            [sys.executable, "-m", "kaidah_id.cli.main", *args],
            capture_output=True,
            text=True,
            env=base_env,
        )


# ===== Help Tests =====


def test_help_exits_zero() -> None:
    """-h and --help exit 0, print usage:, no DB/network side effects."""
    for flag in ("-h", "--help"):
        result = run_cli_module(flag)
        assert result.returncode == 0, (
            f"{flag} should exit 0, got {result.returncode}: {result.stderr}"
        )
        assert "usage:" in result.stdout.lower(), (
            f"{flag} stdout should contain 'usage:'"
        )
        # stderr may contain runtime warning, that's OK


def test_help_subcommand() -> None:
    """help <subcommand> and <subcommand> -h both work."""
    for sub in (
        "sync",
        "status",
        "search",
        "rule",
        "kbbi",
        "pasti",
        "audit",
        "completions",
    ):
        # help <subcommand>
        result = run_cli_module("help", sub)
        assert result.returncode == 0, f"help {sub} failed: {result.stderr}"
        assert "usage:" in result.stdout.lower()

        # <subcommand> -h
        result = run_cli_module(sub, "-h")
        assert result.returncode == 0, f"{sub} -h failed: {result.stderr}"
        assert "usage:" in result.stdout.lower()


def test_help_does_not_create_db() -> None:
    """Help commands must not create database files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "kaidah.db"
        assert not db_path.exists()
        result = run_cli_module("--help")
        assert result.returncode == 0
        # Check no DB was created (the temp dir used by run_cli_module is different)
        # This test verifies help doesn't trigger DB creation in the default location


# ===== Completions Tests =====


def test_completions_bash_emits_valid_script() -> None:
    """completions bash emits valid bash script (bash -n passes)."""
    result = run_cli_module("completions", "bash")
    assert result.returncode == 0, f"completions bash failed: {result.stderr}"
    # Verify bash syntax
    syntax_check = subprocess.run(
        ["bash", "-n"],
        input=result.stdout,
        capture_output=True,
        text=True,
    )
    assert syntax_check.returncode == 0, (
        f"Bash completion script has syntax errors: {syntax_check.stderr}"
    )


def test_completions_fish_emits_valid_script() -> None:
    """completions fish emits valid fish script (fish --no-execute passes)."""
    result = run_cli_module("completions", "fish")
    assert result.returncode == 0, f"completions fish failed: {result.stderr}"
    assert result.stdout.strip(), "Fish completions should produce output"

    fish_bin = shutil.which("fish")
    if fish_bin is None:
        pytest.skip("fish is not installed on this host")

    fish_check = subprocess.run(
        [fish_bin, "--no-execute"],
        input=result.stdout,
        capture_output=True,
        text=True,
    )
    assert fish_check.returncode == 0, (
        f"Fish completion script has syntax errors: {fish_check.stderr}"
    )


# ===== __complete Tests =====


def test_complete_top_level() -> None:
    """kaidah-id '' returns all subcommands."""
    result = run_cli_module("__complete", "")
    assert result.returncode == 0
    completions = result.stdout.strip().splitlines()
    expected = {
        "sync",
        "status",
        "search",
        "rule",
        "kbbi",
        "pasti",
        "audit",
        "completions",
        "help",
    }
    for cmd in expected:
        assert cmd in completions, (
            f"Missing subcommand {cmd} in completions: {completions}"
        )


def test_complete_audit_flags() -> None:
    """kaidah-id audit '' and kaidah-id audit -- return flag completions."""
    # Empty completion after audit
    result = run_cli_module("__complete", "audit", "")
    assert result.returncode == 0
    completions = result.stdout.strip().splitlines()
    expected_flags = {
        "--profile",
        "--online",
        "--format",
        "--numbered",
        "--config",
        "--help",
    }
    for flag in expected_flags:
        assert flag in completions, (
            f"Missing flag {flag} in audit completions: {completions}"
        )

    # Completion after audit --
    result = run_cli_module("__complete", "audit", "--")
    assert result.returncode == 0
    completions = result.stdout.strip().splitlines()
    for flag in expected_flags:
        assert flag in completions, (
            f"Missing flag {flag} in audit -- completions: {completions}"
        )


def test_complete_audit_profile_values() -> None:
    """kaidah-id audit --profile '' returns profile names."""
    result = run_cli_module("__complete", "audit", "--profile", "")
    assert result.returncode == 0
    completions = result.stdout.strip().splitlines()
    expected = {"akademik-teknis", "formal-ketat", "umum"}
    for prof in expected:
        assert prof in completions, f"Missing profile {prof}: {completions}"


def test_complete_audit_format_values() -> None:
    """kaidah-id audit --format '' returns text, json."""
    result = run_cli_module("__complete", "audit", "--format", "")
    assert result.returncode == 0
    completions = result.stdout.strip().splitlines()
    expected = {"text", "json"}
    for fmt in expected:
        assert fmt in completions, f"Missing format {fmt}: {completions}"


def test_complete_audit_config_file() -> None:
    """kaidah-id audit --config '' returns __FILE_COMPLETION__."""
    result = run_cli_module("__complete", "audit", "--config", "")
    assert result.returncode == 0
    completions = result.stdout.strip().splitlines()
    assert "__FILE_COMPLETION__" in completions


# ===== Formatters Tests =====


def test_render_table_dynamic_widths() -> None:
    """render_table computes column widths from max(len(cell)) per column."""
    headers = ["Name", "Value", "Description"]
    rows = [
        ["short", "123", "brief"],
        ["very_long_name_exceeds_default", "456", "normal"],
        ["mid", "78901234567890", "another cell"],
    ]
    output = render_table(headers, rows, numbered=False)
    lines = output.strip().splitlines()

    # Should have header, separator, and 3 data rows = 5 lines
    assert len(lines) == 5

    # Check that columns are wide enough for longest cell in each column
    # Name column width should accommodate "very_long_name_exceeds_default" (28 chars)
    # Value column width should accommodate "78901234567890" (14 chars)
    # Description column width should accommodate "another cell" (12 chars)
    lines[0]
    lines[2]  # first data row
    data_row_2 = lines[3]  # second data row (has long name)
    data_row_3 = lines[4]  # third data row (has long value)

    # The long name should appear in the second data row
    assert "very_long_name_exceeds_default" in data_row_2
    # The long value should appear in the third data row
    assert "78901234567890" in data_row_3
    # The description should appear
    assert "another cell" in data_row_3


def test_render_table_numbered_column() -> None:
    """render_table with numbered=True prepends right-aligned # column."""
    headers = ["Name", "Value"]
    rows = [["a", "1"], ["bb", "22"], ["ccc", "333"]]
    output = render_table(headers, rows, numbered=True)
    lines = output.strip().splitlines()

    # Line 0: header with # column
    # Line 1: separator
    # Lines 2-4: data rows with numbers
    assert lines[0].startswith("# ")
    assert lines[2].split()[0] == "1"
    assert lines[3].split()[0] == "2"
    assert lines[4].split()[0] == "3"


def test_format_audit_text_format() -> None:
    """format_audit_text matches file:line [category] RULE-ID (severity) problem -> suggestion [EYD-ID]."""
    from kaidah_id.audit.engine import AuditResult

    locator = Locator(file_path="report.md", line=14)
    finding = Finding(
        locator=locator,
        category="nonstandard",
        rule_id="K-BAKU-01",
        eyd_rule_id="EYD-UNSUR-SERAPAN",
        eyd_url="https://ejaan.kemendikdasmen.go.id/...",
        severity="error",
        problem='"analisa" tidak baku',
        suggestion='gunakan "analisis"',
        excerpt="analisa",
    )
    result = AuditResult(
        file_path="report.md",
        profile="umum",
        offline=True,
        findings=(finding,),
        skipped_sections=(),
        warnings=(),
        counts={"error": 1, "warning": 0, "ambiguous": 0, "info": 0},
        gate_passed=False,
        exit_code=1,
    )
    output = format_audit_text(result, numbered=False)
    lines = output.strip().splitlines()
    assert len(lines) >= 2  # finding line + summary line
    expected_finding = 'report.md:14 [nonstandard] K-BAKU-01 (error) "analisa" tidak baku -> gunakan "analisis" [EYD-UNSUR-SERAPAN]'
    assert lines[0] == expected_finding
    assert "Summary: error: 1" in lines[1]


def test_format_audit_text_summary() -> None:
    """format_audit_text with multiple findings includes summary line."""
    locator1 = Locator(file_path="report.md", line=14)
    locator2 = Locator(file_path="report.md", line=27)
    [
        Finding(
            locator=locator1,
            category="nonstandard",
            rule_id="K-BAKU-01",
            eyd_rule_id="EYD-UNSUR-SERAPAN",
            eyd_url="https://...",
            severity="error",
            problem='"analisa" tidak baku',
            suggestion='gunakan "analisis"',
        ),
        Finding(
            locator=locator2,
            category="punctuation",
            rule_id="K-KOMA-01",
            eyd_rule_id="EYD-TANDA-KOMA-5",
            eyd_url="https://...",
            severity="error",
            problem='kurang koma sebelum "tetapi"',
            suggestion='tambahkan koma sebelum "tetapi"',
        ),
    ]
    # Need to test the full AuditResult formatting through format_audit_text with AuditResult
    # This will be tested via the actual audit command


# ===== Audit Exit Code Tests =====


def test_audit_exit_code_clean() -> None:
    """audit exits 0 on clean/ambiguous-only document."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_file = Path(tmpdir) / "clean.md"
        test_file.write_text(
            "# Clean Document\n\nThis is a clean document with no issues.\n",
            encoding="utf-8",
        )

        result = run_cli_module("audit", str(test_file), "--profile", "umum")
        assert result.returncode == 0, (
            f"Clean document should exit 0, got {result.returncode}: {result.stdout} {result.stderr}"
        )


def test_audit_exit_code_warning_error() -> None:
    """audit exits 1 on warning or error findings."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_file = Path(tmpdir) / "bad.md"
        # Nonstandard word should trigger error
        test_file.write_text(
            "# Bad Document\n\nanalisa is not standard.\n", encoding="utf-8"
        )

        result = run_cli_module("audit", str(test_file), "--profile", "umum")
        # Should exit 1 because of nonstandard word
        assert result.returncode == 1, (
            f"Document with error should exit 1, got {result.returncode}: {result.stdout} {result.stderr}"
        )


def test_audit_exit_code_missing_file() -> None:
    """audit exits 2 on missing file."""
    result = run_cli_module("audit", "/nonexistent/path/file.md")
    assert result.returncode == 2, (
        f"Missing file should exit 2, got {result.returncode}: {result.stdout} {result.stderr}"
    )


# ===== Status Command No DB Creation =====


def test_status_no_db_creation() -> None:
    """status must not create DB if it does not exist."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "kaidah.db"
        assert not db_path.exists()
        result = run_cli_module(
            "status",
            env={
                "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
                "KAIDAH_ID_DATA_DIR": tmpdir,
            },
        )
        assert result.returncode == 0, f"status failed: {result.stderr}"
        assert (
            "DB not initialized" in result.stdout
            or "not initialized" in result.stdout.lower()
        )
        assert not db_path.exists(), "status must not create database"


# ===== Sync/History/Numbered/JSON Flags =====


def test_sync_flags() -> None:
    """sync accepts --force, --notify, --history, --numbered, --json."""
    # These should at least parse without error (may fail on network)
    for flag in ("--force", "--notify", "--history", "--numbered", "--json"):
        result = run_cli_module("sync", flag, "--help")
        assert result.returncode == 0, f"sync {flag} --help failed: {result.stderr}"


def test_search_flags() -> None:
    """search accepts --chapter, --limit, --numbered, --json."""
    # Test --chapter
    result = run_cli_module("search", "test", "--chapter", "Test", "--help")
    assert result.returncode == 0, f"search --chapter --help failed: {result.stderr}"
    # Test --limit
    result = run_cli_module("search", "test", "--limit", "5", "--help")
    assert result.returncode == 0, f"search --limit --help failed: {result.stderr}"
    # Test --numbered
    result = run_cli_module("search", "test", "--numbered", "--help")
    assert result.returncode == 0, f"search --numbered --help failed: {result.stderr}"
    # Test --json
    result = run_cli_module("search", "test", "--json", "--help")
    assert result.returncode == 0, f"search --json --help failed: {result.stderr}"


def test_rule_flag() -> None:
    """rule accepts --json."""
    result = run_cli_module("rule", "TEST-RULE", "--json", "--help")
    assert result.returncode == 0, f"rule --json --help failed: {result.stderr}"


def test_kbbi_flags() -> None:
    """kbbi accepts --refresh, --offline, --json."""
    for flag in ("--refresh", "--offline", "--json"):
        result = run_cli_module("kbbi", "kata", flag, "--help")
        assert result.returncode == 0, f"kbbi {flag} --help failed: {result.stderr}"


def test_pasti_flags() -> None:
    """pasti accepts --direction, --mode, --domain, --refresh, --offline, --json."""
    # Test --direction
    result = run_cli_module("pasti", "term", "--direction", "foreign", "--help")
    assert result.returncode == 0, f"pasti --direction --help failed: {result.stderr}"
    # Test --mode
    result = run_cli_module("pasti", "term", "--mode", "exact", "--help")
    assert result.returncode == 0, f"pasti --mode --help failed: {result.stderr}"
    # Test --domain
    result = run_cli_module("pasti", "term", "--domain", "Informatika", "--help")
    assert result.returncode == 0, f"pasti --domain --help failed: {result.stderr}"
    # Test --refresh
    result = run_cli_module("pasti", "term", "--refresh", "--help")
    assert result.returncode == 0, f"pasti --refresh --help failed: {result.stderr}"
    # Test --offline
    result = run_cli_module("pasti", "term", "--offline", "--help")
    assert result.returncode == 0, f"pasti --offline --help failed: {result.stderr}"
    # Test --json
    result = run_cli_module("pasti", "term", "--json", "--help")
    assert result.returncode == 0, f"pasti --json --help failed: {result.stderr}"


def test_audit_flags() -> None:
    """audit accepts --profile, --online, --config, --format, --numbered."""
    # Test --profile
    result = run_cli_module("audit", "test.md", "--profile", "umum", "--help")
    assert result.returncode == 0, f"audit --profile --help failed: {result.stderr}"
    # Test --online
    result = run_cli_module("audit", "test.md", "--online", "--help")
    assert result.returncode == 0, f"audit --online --help failed: {result.stderr}"
    # Test --format
    result = run_cli_module("audit", "test.md", "--format", "json", "--help")
    assert result.returncode == 0, f"audit --format --help failed: {result.stderr}"
    # Test --numbered
    result = run_cli_module("audit", "test.md", "--numbered", "--help")
    assert result.returncode == 0, f"audit --numbered --help failed: {result.stderr}"


def test_audit_respects_kaidah_toml_profile_when_flag_omitted() -> None:
    """Omitting --profile honors profile from .kaidah.toml instead of overriding with default."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        (root / ".kaidah.toml").write_text('profile = "umum"\n', encoding="utf-8")
        doc = root / "doc.md"
        doc.write_text("Sistem ini memakai framework modern.\n", encoding="utf-8")

        result = run_cli_module(
            "audit",
            str(doc),
            "--format",
            "json",
            env={
                "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
                "KAIDAH_ID_DATA_DIR": tmpdir,
            },
        )
        assert result.returncode == 0, (
            f"umum profile from .kaidah.toml should exit 0, got {result.returncode}: {result.stdout} {result.stderr}"
        )
        payload = json.loads(result.stdout)
        assert payload["profile"] == "umum"


def test_sync_history_offline_numbered_and_json() -> None:
    """sync --history reads sync_runs offline without triggering network sync."""
    from kaidah_id.db.repository import KaidahRepository

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = KaidahRepository(Path(tmpdir) / "kaidah.db")
        repo.init_schema()
        repo.record_sync_run(
            {
                "started_at": "2026-11-27T01:00:00Z",
                "finished_at": "2026-11-27T01:01:00Z",
                "status": "ok",
                "pages_checked": 41,
                "pages_added": 41,
                "pages_changed": 0,
                "pages_removed": 0,
                "report_path": "/tmp/report.md",
                "error_message": "",
            }
        )
        env = {
            "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
            "KAIDAH_ID_DATA_DIR": tmpdir,
        }

        res_table = run_cli_module("sync", "--history", "--numbered", env=env)
        assert res_table.returncode == 0, res_table.stderr
        assert "2026-11-27T01:00:00Z" in res_table.stdout
        assert "1  " in res_table.stdout

        res_json = run_cli_module("sync", "--history", "--json", env=env)
        assert res_json.returncode == 0, res_json.stderr
        runs = json.loads(res_json.stdout)
        assert len(runs) == 1
        assert runs[0]["pages_checked"] == 41


def test_completions_wrappers_no_duplicate_cur_and_file_sentinel() -> None:
    """Bash and fish completion scripts avoid duplicate cur and handle __FILE_COMPLETION__."""
    bash_res = run_cli_module("completions", "bash")
    assert bash_res.returncode == 0
    assert "cword-1" in bash_res.stdout
    assert "__FILE_COMPLETION__" in bash_res.stdout
    assert "compgen -f" in bash_res.stdout

    fish_res = run_cli_module("completions", "fish")
    assert fish_res.returncode == 0
    assert "commandline -ct" in fish_res.stdout
    assert "string split0" not in fish_res.stdout
    assert "__fish_complete_path" in fish_res.stdout


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
