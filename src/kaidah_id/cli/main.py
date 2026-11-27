# Purpose: kaidah-id CLI entry point with argparse, dynamic completions, and subcommands.
# Data & Logic Flow: Parses argv, dispatches to subcommand handlers, supports --help, completions, __complete.
# Key Components: main, build_parser, handle_completions, handle_complete, subcommand handlers

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from kaidah_id.audit.engine import AuditResult, audit_file
from kaidah_id.config import load_project_config
from kaidah_id.db.repository import KaidahRepository
from kaidah_id.paths import get_db_path, get_sync_reports_dir
from kaidah_id.sources.eyd_sync import SyncResult, sync_eyd
from kaidah_id.sources.http_client import RateLimitedClient
from kaidah_id.sources.kbbi_client import lookup_kbbi
from kaidah_id.sources.pasti_client import lookup_pasti

# Valid profiles for completion
VALID_PROFILES = ("akademik-teknis", "formal-ketat", "umum")
VALID_FORMATS = ("text", "json")
VALID_DIRECTIONS = ("foreign", "id")
VALID_MODES = ("exact", "contains")

# Subcommands for completion
SUBCOMMANDS = (
    "sync",
    "status",
    "search",
    "rule",
    "kbbi",
    "pasti",
    "audit",
    "completions",
    "help",
)

# Flags per subcommand for completion
SUBCOMMAND_FLAGS = {
    "sync": ("--force", "--notify", "--history", "--numbered", "--json", "--help"),
    "status": ("--json", "--help"),
    "search": ("--chapter", "--limit", "--numbered", "--json", "--help"),
    "rule": ("--json", "--help"),
    "kbbi": ("--refresh", "--offline", "--json", "--help"),
    "pasti": (
        "--direction",
        "--mode",
        "--domain",
        "--refresh",
        "--offline",
        "--json",
        "--help",
    ),
    "audit": ("--profile", "--online", "--config", "--format", "--numbered", "--help"),
    "completions": ("bash", "fish", "install", "--help"),
    "help": (*SUBCOMMANDS, "--help"),
}


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser with all subcommands."""
    parser = argparse.ArgumentParser(
        prog="kaidah-id",
        description="Indonesian language standards (EYD V, KBBI VI, PASTI) toolkit and mechanical document auditor",
        add_help=False,  # We handle -h/--help manually for side-effect-free behavior
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # Global help flags (side-effect free)
    parser.add_argument("-h", "--help", action="store_true", help="Show help and exit")

    # Note: __complete is handled in main() before parsing to avoid REMAINDER conflict with subparsers

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    # sync
    p_sync = subparsers.add_parser(
        "sync", add_help=False, help="Sync EYD V pages from Badan Bahasa"
    )
    p_sync.add_argument(
        "--force", action="store_true", help="Force re-sync even if content unchanged"
    )
    p_sync.add_argument(
        "--notify",
        action="store_true",
        help="Send desktop notification on change/error",
    )
    p_sync.add_argument("--history", action="store_true", help="Show sync history")
    p_sync.add_argument("--numbered", action="store_true", help="Number output rows")
    p_sync.add_argument("--json", action="store_true", help="Output as JSON")
    p_sync.add_argument("-h", "--help", action="store_true", help="Show help for sync")

    # status
    p_status = subparsers.add_parser(
        "status", add_help=False, help="Show database and sync status"
    )
    p_status.add_argument("--json", action="store_true", help="Output as JSON")
    p_status.add_argument(
        "-h", "--help", action="store_true", help="Show help for status"
    )

    # search
    p_search = subparsers.add_parser(
        "search", add_help=False, help="Search EYD V rules via FTS5"
    )
    p_search.add_argument("query", nargs="?", help="Search query")
    p_search.add_argument("--chapter", help="Filter by chapter name")
    p_search.add_argument(
        "--limit", type=int, default=10, help="Maximum results (default: 10)"
    )
    p_search.add_argument("--numbered", action="store_true", help="Number output rows")
    p_search.add_argument("--json", action="store_true", help="Output as JSON")
    p_search.add_argument(
        "-h", "--help", action="store_true", help="Show help for search"
    )

    # rule
    p_rule = subparsers.add_parser(
        "rule", add_help=False, help="Show full rule clause by ID"
    )
    p_rule.add_argument("rule_id", nargs="?", help="Rule ID (e.g., EYD-HURUF-MIRING-1)")
    p_rule.add_argument("--json", action="store_true", help="Output as JSON")
    p_rule.add_argument("-h", "--help", action="store_true", help="Show help for rule")

    # kbbi
    p_kbbi = subparsers.add_parser(
        "kbbi", add_help=False, help="Look up word in KBBI VI Daring"
    )
    p_kbbi.add_argument("word", nargs="?", help="Word to look up")
    p_kbbi.add_argument(
        "--refresh", action="store_true", help="Force live lookup, bypass cache"
    )
    p_kbbi.add_argument(
        "--offline", action="store_true", help="Offline mode, no network requests"
    )
    p_kbbi.add_argument("--json", action="store_true", help="Output as JSON")
    p_kbbi.add_argument("-h", "--help", action="store_true", help="Show help for kbbi")

    # pasti
    p_pasti = subparsers.add_parser(
        "pasti", add_help=False, help="Look up term in PASTI (Padanan Istilah)"
    )
    p_pasti.add_argument("term", nargs="?", help="Term to look up")
    p_pasti.add_argument(
        "--direction",
        choices=VALID_DIRECTIONS,
        default="foreign",
        help="Search direction (default: foreign)",
    )
    p_pasti.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="exact",
        help="Match mode (default: exact)",
    )
    p_pasti.add_argument(
        "--domain", default="0", help="Domain/ranah filter (default: 0 = all)"
    )
    p_pasti.add_argument(
        "--refresh", action="store_true", help="Force live lookup, bypass cache"
    )
    p_pasti.add_argument(
        "--offline", action="store_true", help="Offline mode, no network requests"
    )
    p_pasti.add_argument("--json", action="store_true", help="Output as JSON")
    p_pasti.add_argument(
        "-h", "--help", action="store_true", help="Show help for pasti"
    )

    # audit
    p_audit = subparsers.add_parser(
        "audit", add_help=False, help="Run mechanical audit on document"
    )
    p_audit.add_argument("path", nargs="?", help="Path to document file")
    p_audit.add_argument(
        "--profile",
        choices=VALID_PROFILES,
        default=None,
        help="Audit profile override (default: from .kaidah.toml or akademik-teknis)",
    )
    p_audit.add_argument(
        "--online", action="store_true", help="Allow live KBBI/PASTI verification"
    )
    p_audit.add_argument("--config", help="Explicit .kaidah.toml config file")
    p_audit.add_argument(
        "--format",
        choices=VALID_FORMATS,
        default="text",
        help="Output format (default: text)",
    )
    p_audit.add_argument("--numbered", action="store_true", help="Number findings")
    p_audit.add_argument(
        "-h", "--help", action="store_true", help="Show help for audit"
    )

    # completions
    p_comp = subparsers.add_parser(
        "completions", add_help=False, help="Generate shell completions"
    )
    p_comp.add_argument(
        "-h", "--help", action="store_true", help="Show help for completions"
    )
    # Positional: bash | fish | install
    p_comp.add_argument(
        "shell_pos",
        nargs="?",
        choices=("bash", "fish", "install"),
        help="Shell type (bash|fish) or 'install' to install completions",
    )
    # Flags meaningful only when shell_pos == "install"
    p_comp.add_argument(
        "--bash",
        action="store_true",
        dest="install_bash",
        help="Install bash completions",
    )
    p_comp.add_argument(
        "--fish",
        action="store_true",
        dest="install_fish",
        help="Install fish completions",
    )
    p_comp.add_argument(
        "--uninstall", action="store_true", help="Uninstall completions"
    )

    # help
    p_help = subparsers.add_parser(
        "help", add_help=False, help="Show help for a command"
    )
    p_help.add_argument(
        "help_command", nargs="?", choices=SUBCOMMANDS, help="Command to show help for"
    )
    p_help.add_argument("-h", "--help", action="store_true", help="Show help for help")

    return parser


def print_help(parser: argparse.ArgumentParser, command: str | None = None) -> int:
    """Print help for the given command or top-level help."""
    if command is None:
        parser.print_help()
        return 0

    # Re-parse with just that command to show its help
    subparsers_actions = [
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    for subparsers_action in subparsers_actions:
        if command in subparsers_action.choices:
            subparsers_action.choices[command].print_help()
            return 0

    # If command not found, show top-level help
    parser.print_help()
    return 0


def get_completions(words: list[str], partial: str) -> list[str]:
    """Generate completion candidates for the given words and partial."""
    if not words:
        # Top-level: return all subcommands
        return [cmd for cmd in SUBCOMMANDS if cmd.startswith(partial)]

    first = words[0]

    if first == "help":
        if len(words) == 1:
            return [cmd for cmd in SUBCOMMANDS if cmd.startswith(partial)]
        return []

    if first == "completions":
        if len(words) == 1:
            return [s for s in ("bash", "fish", "install") if s.startswith(partial)]
        if len(words) >= 2 and words[1] == "install":
            return [
                opt
                for opt in ("--bash", "--fish", "--uninstall")
                if opt.startswith(partial)
            ]
        return []

    if first not in SUBCOMMANDS:
        return []

    # Get flags for this subcommand
    flags = SUBCOMMAND_FLAGS.get(first, ())

    # Check if we're completing a flag value (highest priority)
    # The last word in words is the flag being completed (e.g., --profile)
    if len(words) >= 1:
        prev = words[-1]
        if prev == "--profile":
            return [p for p in VALID_PROFILES if p.startswith(partial)]
        if prev == "--format":
            return [f for f in VALID_FORMATS if f.startswith(partial)]
        if prev == "--config":
            return ["__FILE_COMPLETION__"]
        if prev == "--direction":
            return [d for d in VALID_DIRECTIONS if d.startswith(partial)]
        if prev == "--mode":
            return [m for m in VALID_MODES if m.startswith(partial)]
        if prev == "--chapter":
            return []
        if prev == "--domain":
            return []
        if prev == "--limit":
            return []

    # If partial starts with -, complete flags
    if partial.startswith("-"):
        return [flag for flag in flags if flag.startswith(partial)]

    # For empty partial (user pressing TAB after command), return flags + positional
    if partial == "":
        # Count non-flag arguments after the command
        pos_args = [w for w in words[1:] if not w.startswith("-")]
        results = list(flags)  # Start with all flags
        if first == "audit":
            if len(pos_args) == 0:
                results.append("__FILE_COMPLETION__")
        return results

    # For positional arguments - only complete file for audit path if no positional args yet
    pos_args = [w for w in words[1:] if not w.startswith("-")]

    if first == "audit":
        if len(pos_args) == 0:
            return ["__FILE_COMPLETION__"]
        return []

    if first == "kbbi" and len(pos_args) == 0:
        return []
    if first == "pasti" and len(pos_args) == 0:
        return []
    if first == "rule" and len(pos_args) == 0:
        return []
    if first == "search" and len(pos_args) == 0:
        return []

    return []


def handle_complete(parser: argparse.ArgumentParser, argv: list[str]) -> int:
    """Handle __complete protocol."""
    # argv format: ["__complete", "word1", "word2", ..., "partial"]
    # or: ["__complete", "partial"] when no words yet
    if len(argv) < 2:
        return 0

    # Last argument is the partial word being completed
    partial = argv[-1]
    # Words before that are already completed words (skip __complete which is argv[0])
    words = argv[1:-1] if len(argv) > 2 else []

    completions = get_completions(words, partial)
    for comp in completions:
        print(comp)
    return 0


def generate_bash_completions() -> str:
    """Generate bash completion script."""
    return """# kaidah-id bash completions
_kaidah_id_complete() {
    local cur prev words cword
    _get_comp_words_by_ref -n : cur prev words cword 2>/dev/null || {
        cur="${COMP_WORDS[COMP_CWORD]}"
        prev="${COMP_WORDS[COMP_CWORD-1]}"
        words=("${COMP_WORDS[@]}")
        cword=$COMP_CWORD
    }

    # Completed words only (exclude command name at index 0 and current word at cword)
    local cmd_words=()
    if (( cword > 1 )); then
        cmd_words=("${words[@]:1:cword-1}")
    fi

    local raw_completions
    raw_completions=$(kaidah-id __complete "${cmd_words[@]}" "$cur" 2>/dev/null)

    local opts=()
    local want_files=0
    local line
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        if [[ "$line" == "__FILE_COMPLETION__" ]]; then
            want_files=1
        else
            opts+=("$line")
        fi
    done <<< "$raw_completions"

    COMPREPLY=()
    if (( ${#opts[@]} > 0 )); then
        mapfile -t COMPREPLY < <(compgen -W "${opts[*]}" -- "$cur")
    fi
    if (( want_files == 1 )); then
        compopt -o filenames 2>/dev/null
        local file_matches=()
        mapfile -t file_matches < <(compgen -f -- "$cur")
        COMPREPLY+=("${file_matches[@]}")
    fi
}

complete -F _kaidah_id_complete kaidah-id
"""


def generate_fish_completions() -> str:
    """Generate fish completion script."""
    return """# kaidah-id fish completions
function __fish_kaidah_id_complete
    set -l cmd (commandline -opc)
    set -l partial (commandline -ct)
    set -l args
    if test (count $cmd) -ge 2
        set args $cmd[2..-1]
    end

    for line in (kaidah-id __complete $args "$partial" 2>/dev/null)
        if test "$line" = "__FILE_COMPLETION__"
            __fish_complete_path "$partial"
        else if test -n "$line"
            printf '%s\\n' "$line"
        end
    end
end

complete -c kaidah-id -f -a "(__fish_kaidah_id_complete)"
"""


def install_completions(shell: str, uninstall: bool = False) -> int:
    """Install or uninstall completions for the given shell."""
    if shell == "bash":
        if uninstall:
            # Remove from bash_completion.d
            for path in [
                Path.home() / ".local/share/bash-completion/completions/kaidah-id",
                Path("/etc/bash_completion.d/kaidah-id"),
            ]:
                if path.exists():
                    path.unlink()
            print("Bash completions uninstalled.")
            return 0
        # Install to user directory
        comp_dir = Path.home() / ".local/share/bash-completion/completions"
        comp_dir.mkdir(parents=True, exist_ok=True)
        comp_file = comp_dir / "kaidah-id"
        comp_file.write_text(generate_bash_completions())
        print(f"Bash completions installed to {comp_file}")
        return 0

    if shell == "fish":
        if uninstall:
            for path in [
                Path.home() / ".config/fish/completions/kaidah-id.fish",
                Path("/etc/fish/completions/kaidah-id.fish"),
            ]:
                if path.exists():
                    path.unlink()
            print("Fish completions uninstalled.")
            return 0
        comp_dir = Path.home() / ".config/fish/completions"
        comp_dir.mkdir(parents=True, exist_ok=True)
        comp_file = comp_dir / "kaidah-id.fish"
        comp_file.write_text(generate_fish_completions())
        print(f"Fish completions installed to {comp_file}")
        return 0

    print(f"Unknown shell: {shell}", file=sys.stderr)
    return 1


def handle_completions(args: argparse.Namespace) -> int:
    """Handle completions subcommand.

    Usage:
      completions bash            -- emit bash completion script to stdout
      completions fish            -- emit fish completion script to stdout
      completions install         -- install for detected primary shell (bash fallback)
      completions install --bash  -- install bash completions
      completions install --fish  -- install fish completions
      completions install --uninstall -- uninstall completions
    """
    shell_pos = getattr(args, "shell_pos", None)
    install_fish = getattr(args, "install_fish", False)
    uninstall = getattr(args, "uninstall", False)

    if shell_pos == "bash":
        print(generate_bash_completions())
        return 0
    if shell_pos == "fish":
        print(generate_fish_completions())
        return 0
    if shell_pos == "install":
        if install_fish:
            return install_completions("fish", uninstall=uninstall)
        return install_completions("bash", uninstall=uninstall)

    # Default: show help
    return print_help(build_parser(), "completions")


def get_repo(data_dir: Path | None = None) -> KaidahRepository:
    """Get repository instance with optional custom data dir."""
    if data_dir:
        db_path = data_dir / "kaidah.db"
    else:
        db_path = get_db_path()
    return KaidahRepository(db_path)


def get_client(repo: KaidahRepository) -> RateLimitedClient:
    """Create a quota-guarded HTTP client bound to the given repository."""
    return RateLimitedClient(repo=repo)


def handle_sync(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle sync subcommand."""
    if args.history:
        db_path = get_db_path()
        if not db_path.exists():
            print("DB not initialized; run kaidah-id sync")
            return 0
        runs = repo.list_sync_runs()
        if args.json:
            print(json.dumps(runs, ensure_ascii=False, indent=2))
            return 0
        if not runs:
            print("No sync history recorded.")
            return 0
        from kaidah_id.cli.formatters import render_table

        headers = ["ID", "Started", "Status", "Checked", "Added", "Changed", "Removed"]
        rows = [
            [
                str(r["id"]),
                str(r["started_at"]),
                str(r["status"]),
                str(r["pages_checked"]),
                str(r["pages_added"]),
                str(r["pages_changed"]),
                str(r["pages_removed"]),
            ]
            for r in runs
        ]
        print(render_table(headers, rows, numbered=args.numbered))
        return 0

    repo.init_schema()
    repo.seed_defaults()
    reports_dir = get_sync_reports_dir()
    with get_client(repo) as client:
        result: SyncResult = sync_eyd(
            repo=repo,
            client=client,
            reports_dir=reports_dir,
            force=args.force,
            notify=args.notify,
        )

    if args.json:
        output = {
            "status": result.status,
            "pages_checked": result.pages_checked,
            "pages_added": result.pages_added,
            "pages_changed": result.pages_changed,
            "pages_removed": result.pages_removed,
            "rules_count": result.rules_count,
            "report_path": str(result.report_path) if result.report_path else None,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "error_message": result.error_message,
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f"Status: {result.status}")
        print(f"Pages checked: {result.pages_checked}")
        print(f"Pages added: {result.pages_added}")
        print(f"Pages changed: {result.pages_changed}")
        print(f"Pages removed: {result.pages_removed}")
        print(f"Total rules: {result.rules_count}")
        if result.report_path:
            print(f"Report: {result.report_path}")

    if result.status == "error":
        return 1
    return 0


def handle_status(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle status subcommand."""
    # Check if DB exists
    db_path = get_db_path()
    if not db_path.exists():
        print("DB not initialized; run kaidah-id sync")
        return 0

    status = repo.get_status()

    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print(f"Database: {status['db_path']}")
        print(f"EYD V pages: {status['eyd_pages_count']}")
        print(f"EYD V rules: {status['eyd_rules_count']}")
        print(
            f"Nonstandard words: {status['nonstandard_total']} (seed: {status['nonstandard_seed']}, KBBI live: {status['nonstandard_kbbi_live']}, user: {status['nonstandard_user']})"
        )
        print(f"KBBI cache entries: {status['kbbi_cache_count']}")
        print(f"PASTI cache entries: {status['pasti_cache_count']}")
        if status["last_sync"]:
            ls = status["last_sync"]
            print(
                f"Last sync: {ls['finished_at']} ({ls['status']}, {ls['pages_checked']} pages)"
            )
        print(
            f"Quota today ({status['quota_today']['date']}): KBBI={status['quota_today']['kbbi']}, PASTI={status['quota_today']['pasti']}"
        )

    return 0


def handle_search(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle search subcommand."""
    if not args.query:
        print("Error: search requires a query", file=sys.stderr)
        return 2

    db_path = get_db_path()
    if not db_path.exists():
        print("DB not initialized; run kaidah-id sync")
        return 0

    results = repo.search_eyd(args.query, chapter=args.chapter, limit=args.limit)

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        if not results:
            print("No results found.")
            return 0

        headers = ["Rule ID", "Chapter", "Section", "Title"]
        rows = []
        for r in results:
            rows.append([r["rule_id"], r["chapter"], r["section"], r["title"]])

        from kaidah_id.cli.formatters import render_table

        print(render_table(headers, rows, numbered=args.numbered))

    return 0


def handle_rule(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle rule subcommand."""
    if not args.rule_id:
        print("Error: rule requires a rule ID", file=sys.stderr)
        return 2

    db_path = get_db_path()
    if not db_path.exists():
        print("DB not initialized; run kaidah-id sync")
        return 0

    rule = repo.get_eyd_rule(args.rule_id)

    if rule is None:
        print(f"Rule not found: {args.rule_id}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(rule, ensure_ascii=False, indent=2))
    else:
        print(f"# {rule['title']}")
        print(f"**Rule ID:** {rule['rule_id']}")
        print(f"**Chapter:** {rule['chapter']}")
        print(f"**Section:** {rule['section']}")
        print(f"**Clause:** {rule['clause_index']}")
        print(f"**URL:** {rule['anchor_url']}")
        print()
        if rule["body_markdown"]:
            print(rule["body_markdown"])
            print()
        if rule["examples"]:
            print("## Misalnya")
            for ex in rule["examples"]:
                print(f"- {ex}")
            print()
        if rule["notes_markdown"]:
            print("## Catatan")
            print(rule["notes_markdown"])

    return 0


def handle_kbbi(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle kbbi subcommand."""
    if not args.word:
        print("Error: kbbi requires a word", file=sys.stderr)
        return 2

    repo.init_schema()
    if args.offline:
        result = lookup_kbbi(
            word=args.word,
            repo=repo,
            client=None,
            refresh=args.refresh,
            offline=True,
        )
    else:
        with get_client(repo) as client:
            result = lookup_kbbi(
                word=args.word,
                repo=repo,
                client=client,
                refresh=args.refresh,
                offline=False,
            )

    if args.json:
        output = {
            "query": result.query,
            "status": result.status,
            "standard_lemma": result.standard_lemma,
            "syllabification": result.syllabification,
            "nonstandard_forms": result.nonstandard_forms,
            "definitions": result.definitions,
            "source_url": result.source_url,
            "from_cache": result.from_cache,
            "note": result.note,
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f"Query: {result.query}")
        print(f"Status: {result.status}")
        if result.standard_lemma:
            print(f"Standard lemma: {result.standard_lemma}")
        if result.syllabification:
            print(f"Syllabification: {result.syllabification}")
        if result.nonstandard_forms:
            print(f"Nonstandard forms: {', '.join(result.nonstandard_forms)}")
        if result.definitions:
            print("Definitions:")
            for d in result.definitions:
                pos = d.get("pos", "")
                meaning = d.get("meaning", "")
                if pos:
                    print(f"  [{pos}] {meaning}")
                else:
                    print(f"  {meaning}")
        print(f"Source: {result.source_url}")
        if result.from_cache:
            print("(from cache)")
        if result.note:
            print(f"Note: {result.note}")

    return 0


def handle_pasti(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle pasti subcommand."""
    if not args.term:
        print("Error: pasti requires a term", file=sys.stderr)
        return 2

    repo.init_schema()
    if args.offline:
        result = lookup_pasti(
            term=args.term,
            repo=repo,
            client=None,
            direction=args.direction,
            match_mode=args.mode,
            domain=args.domain,
            refresh=args.refresh,
            offline=True,
        )
    else:
        with get_client(repo) as client:
            result = lookup_pasti(
                term=args.term,
                repo=repo,
                client=client,
                direction=args.direction,
                match_mode=args.mode,
                domain=args.domain,
                refresh=args.refresh,
                offline=False,
            )

    if args.json:
        output = {
            "query": result.query,
            "direction": result.direction,
            "match_mode": result.match_mode,
            "domain": result.domain,
            "status": result.status,
            "entries": [
                {
                    "entry_id": e.entry_id,
                    "foreign_term": e.foreign_term,
                    "indonesian_term": e.indonesian_term,
                    "domain": e.domain,
                    "detail_url": e.detail_url,
                }
                for e in result.entries
            ],
            "from_cache": result.from_cache,
            "note": result.note,
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f"Query: {result.query}")
        print(f"Direction: {result.direction}")
        print(f"Match mode: {result.match_mode}")
        print(f"Domain: {result.domain}")
        print(f"Status: {result.status}")
        if result.entries:
            print(f"Results ({len(result.entries)}):")
            for e in result.entries:
                print(f"  - [{e.domain}] {e.foreign_term} -> {e.indonesian_term}")
        else:
            print("No results found.")
        if result.from_cache:
            print("(from cache)")
        if result.note:
            print(f"Note: {result.note}")

    return 0


def handle_audit(args: argparse.Namespace, repo: KaidahRepository) -> int:
    """Handle audit subcommand."""
    if not args.path:
        print("Error: audit requires a file path", file=sys.stderr)
        return 2

    path = Path(args.path)
    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        return 2

    # Load project config
    config_path = Path(args.config).expanduser() if args.config else None
    try:
        config = load_project_config(
            path, explicit_config=config_path, profile_override=args.profile
        )
    except (FileNotFoundError, ValueError, OSError, tomllib.TOMLDecodeError) as exc:
        print(f"Error loading config: {exc}", file=sys.stderr)
        return 2

    # Run audit with explicitly injected repo (avoids falling back to global data dir)
    try:
        if args.online:
            repo.init_schema()
            with get_client(repo) as client:
                result: AuditResult = audit_file(
                    path=path,
                    repo=str(path.parent.resolve()),
                    config=config,
                    profile=args.profile,
                    online=True,
                    client=client,
                    db_repo=repo,
                )
        else:
            result = audit_file(
                path=path,
                repo=str(path.parent.resolve()),
                config=config,
                profile=args.profile,
                online=False,
                client=None,
                db_repo=repo,
            )
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"Error running audit: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        from kaidah_id.cli.formatters import format_audit_text

        print(format_audit_text(result, numbered=args.numbered))

    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    """Main CLI entry point."""
    if argv is None:
        argv = sys.argv[1:]

    # Handle __complete protocol early (before normal parsing to avoid REMAINDER conflict)
    if argv and argv[0] == "__complete":
        parser = build_parser()
        return handle_complete(parser, argv)

    parser = build_parser()

    # Parse arguments
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return e.code if e.code != 0 else 2

    # Handle global -h/--help (side-effect free)
    if getattr(args, "help", False):
        if getattr(args, "command", None):
            return print_help(parser, args.command)
        return print_help(parser)

    # Handle no command
    if not getattr(args, "command", None):
        parser.print_help()
        return 0

    # Handle help subcommand
    if args.command == "help":
        help_cmd = getattr(args, "help_command", None)
        if help_cmd:
            return print_help(parser, help_cmd)
        return print_help(parser)

    # Handle completions
    if args.command == "completions":
        return handle_completions(args)

    # Create repository
    repo = get_repo()

    # Dispatch to subcommand handler
    handlers: dict[str, Callable[[argparse.Namespace, KaidahRepository], int]] = {
        "sync": handle_sync,
        "status": handle_status,
        "search": handle_search,
        "rule": handle_rule,
        "kbbi": handle_kbbi,
        "pasti": handle_pasti,
        "audit": handle_audit,
    }

    handler = handlers.get(args.command)
    if handler is None:
        print(f"Unknown command: {args.command}", file=sys.stderr)
        return 2

    return handler(args, repo)


if __name__ == "__main__":
    sys.exit(main())
