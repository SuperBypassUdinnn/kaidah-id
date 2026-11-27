# Purpose: Thin MCP stdio server exposing 5 tools for Indonesian language standards (EYD V, KBBI VI, PASTI) and mechanical document audit.
# Data & Logic Flow: Creates MCPServer instance, registers 5 tools that delegate to existing service layer (KaidahRepository, lookup_kbbi, lookup_pasti, audit_text, audit_file), returns structured JSON in tool content strings for Code Mode compatibility.
# Key Components: create_mcp_server, main, _get_repo, _get_client, _json_result, _error_result

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from kaidah_id.audit.engine import AuditResult, audit_file, audit_text
from kaidah_id.db.repository import KaidahRepository
from kaidah_id.paths import get_data_dir
from kaidah_id.sources.http_client import RateLimitedClient
from kaidah_id.sources.kbbi_client import lookup_kbbi
from kaidah_id.sources.pasti_client import lookup_pasti


def _json_result(data: Any) -> str:
    """Serialize data to compact JSON string for tool content."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _error_result(message: str) -> str:
    """Return structured error JSON for tool content."""
    return _json_result({"error": message})


def _get_repo(data_dir: Path | None = None) -> KaidahRepository:
    """Get KaidahRepository instance with optional custom data directory."""
    if data_dir is None:
        data_dir = get_data_dir()
    db_path = data_dir / "kaidah.db"
    return KaidahRepository(db_path)


def _get_client(repo: KaidahRepository) -> RateLimitedClient:
    """Create a quota-guarded HTTP client bound to the given repository."""
    return RateLimitedClient(repo=repo)


def create_mcp_server(data_dir: Path | None = None) -> MCPServer:
    """Create and configure the MCP server with 5 Indonesian language tools.

    Args:
        data_dir: Optional custom data directory for SQLite database. Uses XDG default if not provided.

    Returns:
        Configured MCPServer instance.
    """
    mcp = MCPServer("kaidah-id")

    @mcp.tool()
    def eyd_search(query: str, chapter: str | None = None, limit: int = 8) -> str:
        """Search EYD V rules via local FTS5 index.

        Args:
            query: Search query text.
            chapter: Optional chapter name filter.
            limit: Maximum number of results (default 8).

        Returns:
            JSON array of rule objects with rule_id, chapter, section, title, body_markdown, examples, anchor_url.
        """
        if not query or not query.strip():
            return _json_result([])

        repo = _get_repo(data_dir)
        try:
            repo.init_schema()
            results = repo.search_eyd(query.strip(), chapter=chapter, limit=limit)
            # Convert to JSON-serializable format
            output = []
            for r in results:
                output.append(
                    {
                        "rule_id": r["rule_id"],
                        "page_slug": r["page_slug"],
                        "chapter": r["chapter"],
                        "section": r["section"],
                        "clause_index": r["clause_index"],
                        "title": r["title"],
                        "body_markdown": r["body_markdown"],
                        "examples": r["examples"],
                        "notes_markdown": r["notes_markdown"],
                        "anchor_url": r["anchor_url"],
                        "synced_at": r["synced_at"],
                    }
                )
            return _json_result(output)
        except Exception as e:
            return _error_result(f"eyd_search failed: {e}")

    @mcp.tool()
    def eyd_get(rule_id: str) -> str:
        """Get a single EYD V rule clause by its stable rule_id.

        Args:
            rule_id: Stable rule identifier (e.g., "EYD-HURUF-MIRING-1").

        Returns:
            JSON object with full rule clause, Markdown examples, notes, and official URL.
        """
        if not rule_id or not rule_id.strip():
            return _error_result("rule_id is required")

        repo = _get_repo(data_dir)
        try:
            repo.init_schema()
            rule = repo.get_eyd_rule(rule_id.strip())
            if rule is None:
                return _error_result(f"Rule not found: {rule_id}")
            return _json_result(
                {
                    "rule_id": rule["rule_id"],
                    "page_slug": rule["page_slug"],
                    "chapter": rule["chapter"],
                    "section": rule["section"],
                    "clause_index": rule["clause_index"],
                    "title": rule["title"],
                    "body_markdown": rule["body_markdown"],
                    "examples": rule["examples"],
                    "notes_markdown": rule["notes_markdown"],
                    "anchor_url": rule["anchor_url"],
                    "synced_at": rule["synced_at"],
                }
            )
        except Exception as e:
            return _error_result(f"eyd_get failed: {e}")

    @mcp.tool()
    def kbbi_lookup(word: str, refresh: bool = False, offline: bool = False) -> str:
        """Look up a word in KBBI VI Daring with cache-first strategy.

        Args:
            word: Word to look up.
            refresh: Force live lookup, bypass cache.
            offline: Offline mode, no network requests.

        Returns:
            JSON object with query, status, standard_lemma, syllabification, nonstandard_forms, definitions, source_url, from_cache, note.
        """
        if not word or not word.strip():
            return _error_result("word is required")

        repo = _get_repo(data_dir)
        try:
            repo.init_schema()
            if offline:
                result = lookup_kbbi(
                    word=word.strip(),
                    repo=repo,
                    client=None,
                    refresh=refresh,
                    offline=True,
                )
            else:
                with _get_client(repo) as client:
                    result = lookup_kbbi(
                        word=word.strip(),
                        repo=repo,
                        client=client,
                        refresh=refresh,
                        offline=False,
                    )
            return _json_result(
                {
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
            )
        except Exception as e:
            return _error_result(f"kbbi_lookup failed: {e}")

    @mcp.tool()
    def pasti_lookup(
        term: str,
        direction: str = "foreign",
        match_mode: str = "exact",
        domain: str = "0",
        refresh: bool = False,
        offline: bool = False,
    ) -> str:
        """Look up a technical term in PASTI (Padanan Istilah) with cache-first strategy.

        Args:
            term: Term to look up.
            direction: Search direction ("foreign" for foreign-to-Indonesian, "id" for Indonesian-to-foreign).
            match_mode: Match mode ("exact" or "contains").
            domain: Domain/ranah filter (default "0" for all).
            refresh: Force live lookup, bypass cache.
            offline: Offline mode, no network requests.

        Returns:
            JSON object with query, direction, match_mode, domain, status, entries, from_cache, note.
        """
        if not term or not term.strip():
            return _error_result("term is required")
        if direction not in ("foreign", "id"):
            return _error_result(
                f"Invalid direction '{direction}': must be 'foreign' or 'id'"
            )
        if match_mode not in ("exact", "contains"):
            return _error_result(
                f"Invalid match_mode '{match_mode}': must be 'exact' or 'contains'"
            )

        pasti_direction: Literal["foreign", "id"] = (
            "foreign" if direction == "foreign" else "id"
        )
        pasti_mode: Literal["exact", "contains"] = (
            "exact" if match_mode == "exact" else "contains"
        )

        repo = _get_repo(data_dir)
        try:
            repo.init_schema()
            if offline:
                result = lookup_pasti(
                    term=term.strip(),
                    repo=repo,
                    client=None,
                    direction=pasti_direction,
                    match_mode=pasti_mode,
                    domain=domain,
                    refresh=refresh,
                    offline=True,
                )
            else:
                with _get_client(repo) as client:
                    result = lookup_pasti(
                        term=term.strip(),
                        repo=repo,
                        client=client,
                        direction=pasti_direction,
                        match_mode=pasti_mode,
                        domain=domain,
                        refresh=refresh,
                        offline=False,
                    )
            return _json_result(
                {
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
            )
        except Exception as e:
            return _error_result(f"pasti_lookup failed: {e}")

    @mcp.tool()
    def bahasa_audit(
        path: str | None = None,
        text: str | None = None,
        format_name: str = "markdown",
        profile: str | None = None,
        online: bool = False,
    ) -> str:
        """Run mechanical Indonesian language audit on a document.

        Args:
            path: Path to document file (mutually exclusive with text).
            text: Document text content (mutually exclusive with path).
            format_name: Document format for text input (markdown, txt, typst, genoffice).
            profile: Audit profile override (akademik-teknis, formal-ketat, umum).
            online: Allow live KBBI/PASTI verification for unknown tokens.

        Returns:
            JSON object with file_path, profile, offline, findings, skipped_sections, warnings, counts, gate_passed, exit_code.
        """
        # Validate input: exactly one of path or text must be provided
        if path is not None and text is not None:
            return _error_result("Provide either 'path' or 'text', not both")
        if path is None and text is None:
            return _error_result("Either 'path' or 'text' must be provided")

        try:
            repo = _get_repo(data_dir)
            if online:
                repo.init_schema()
                with _get_client(repo) as client:
                    if path is not None:
                        result: AuditResult = audit_file(
                            path=Path(path),
                            repo=str(Path(path).parent.resolve()),
                            config=None,
                            profile=profile,
                            online=True,
                            client=client,
                            db_repo=repo,
                        )
                    else:
                        result = audit_text(
                            text=text or "",
                            repo="mcp-stdin",
                            format_name=format_name,
                            config=None,
                            profile=profile,
                            online=True,
                            client=client,
                            db_repo=repo,
                        )
            else:
                if path is not None:
                    result = audit_file(
                        path=Path(path),
                        repo=str(Path(path).parent.resolve()),
                        config=None,
                        profile=profile,
                        online=False,
                        client=None,
                        db_repo=repo,
                    )
                else:
                    result = audit_text(
                        text=text or "",
                        repo="mcp-stdin",
                        format_name=format_name,
                        config=None,
                        profile=profile,
                        online=False,
                        client=None,
                        db_repo=repo,
                    )

            return _json_result(result.to_dict())

        except Exception as e:
            return _error_result(f"bahasa_audit failed: {e}")

    return mcp


def main() -> int:
    """Main entry point for the MCP server (stdio transport)."""
    mcp = create_mcp_server()
    mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
