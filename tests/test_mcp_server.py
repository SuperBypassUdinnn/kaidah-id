# Purpose: Unit tests for kaidah-id MCP server (tool registration, JSON output, error handling).
# Data & Logic Flow: Tests all 5 MCP tools are registered with expected names/schemas, validates eyd_search/eyd_get return JSON with rule clauses/URLs from isolated tmp_path DB, validates bahasa_audit works on text and file path inputs returning JSON with gate_passed/counts/findings, validates bahasa_audit with neither path nor text returns structured error JSON.
# Key Components: test_mcp_tools_registered, test_eyd_search_get_json, test_bahasa_audit_text_and_path, test_bahasa_audit_error_structured

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure src is on path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))


def _import_mcp_server():
    """Import MCP server module, handling missing dependencies gracefully."""
    try:
        from kaidah_id.mcp import server

        return server
    except ImportError as e:
        pytest.skip(f"MCP server not available: {e}")


class TestMCPServer:
    """Tests for the MCP server tool registration and basic functionality."""

    def test_mcp_tools_registered(self):
        """All 5 MCP tools are registered with expected names and schemas."""
        server = _import_mcp_server()
        if server is None:
            return

        mcp = server.create_mcp_server()
        tools = asyncio.run(mcp.list_tools())

        tool_names = {tool.name for tool in tools}
        expected_names = {
            "eyd_search",
            "eyd_get",
            "kbbi_lookup",
            "pasti_lookup",
            "bahasa_audit",
        }
        assert tool_names == expected_names, (
            f"Expected {expected_names}, got {tool_names}"
        )

        # Verify each tool has the expected parameters
        tool_map = {tool.name: tool for tool in tools}

        # eyd_search
        eyd_search = tool_map["eyd_search"]
        assert "query" in eyd_search.input_schema["properties"]
        assert "chapter" in eyd_search.input_schema["properties"]
        assert "limit" in eyd_search.input_schema["properties"]

        # eyd_get
        eyd_get = tool_map["eyd_get"]
        assert "rule_id" in eyd_get.input_schema["properties"]

        # kbbi_lookup
        kbbi = tool_map["kbbi_lookup"]
        assert "word" in kbbi.input_schema["properties"]
        assert "refresh" in kbbi.input_schema["properties"]
        assert "offline" in kbbi.input_schema["properties"]

        # pasti_lookup
        pasti = tool_map["pasti_lookup"]
        assert "term" in pasti.input_schema["properties"]
        assert "direction" in pasti.input_schema["properties"]
        assert "match_mode" in pasti.input_schema["properties"]
        assert "domain" in pasti.input_schema["properties"]
        assert "refresh" in pasti.input_schema["properties"]
        assert "offline" in pasti.input_schema["properties"]

        # bahasa_audit
        audit = tool_map["bahasa_audit"]
        assert "path" in audit.input_schema["properties"]
        assert "text" in audit.input_schema["properties"]
        assert "format_name" in audit.input_schema["properties"]
        assert "profile" in audit.input_schema["properties"]
        assert "online" in audit.input_schema["properties"]

    def test_eyd_search_get_json(self):
        """eyd_search and eyd_get return JSON strings with rule clauses and URLs from isolated tmp_path DB."""
        server = _import_mcp_server()
        if server is None:
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "kaidah.db"
            # Create a minimal schema and insert test data
            import sqlite3

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")

            # Apply minimal schema
            conn.executescript("""
                CREATE TABLE eyd_pages (
                    slug TEXT PRIMARY KEY,
                    chapter TEXT NOT NULL,
                    title TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    content_markdown TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    synced_at TEXT NOT NULL
                );
                CREATE TABLE eyd_rules (
                    rule_id TEXT PRIMARY KEY,
                    page_slug TEXT NOT NULL REFERENCES eyd_pages(slug) ON DELETE CASCADE,
                    chapter TEXT NOT NULL,
                    section TEXT NOT NULL,
                    clause_index INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    body_markdown TEXT NOT NULL,
                    examples_json TEXT NOT NULL,
                    notes_markdown TEXT NOT NULL DEFAULT '',
                    anchor_url TEXT NOT NULL,
                    synced_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE eyd_rules_fts USING fts5(
                    rule_id UNINDEXED,
                    chapter,
                    section,
                    title,
                    body_markdown,
                    examples_text,
                    content='',
                    tokenize='unicode61 remove_diacritics 2'
                );
            """)

            # Insert test page
            conn.execute("""
                INSERT INTO eyd_pages (slug, chapter, title, source_url, content_markdown, content_hash, synced_at)
                VALUES ('test-page', 'Penggunaan Huruf', 'G. Huruf Miring', 'https://ejaan.kemendikdasmen.go.id/test', 'content', 'hash1', '2024-01-01T00:00:00Z')
            """)

            # Insert test rules
            conn.execute("""
                INSERT INTO eyd_rules (rule_id, page_slug, chapter, section, clause_index, title, body_markdown, examples_json, notes_markdown, anchor_url, synced_at)
                VALUES ('EYD-HURUF-MIRING-1', 'test-page', 'Penggunaan Huruf', 'Huruf Miring', 1, 'Huruf miring digunakan untuk...', 'Istilah asing dicetak miring.', '["*throughput*"]', '', 'https://ejaan.kemendikdasmen.go.id/test#1-huruf-miring', '2024-01-01T00:00:00Z')
            """)
            conn.execute("""
                INSERT INTO eyd_rules (rule_id, page_slug, chapter, section, clause_index, title, body_markdown, examples_json, notes_markdown, anchor_url, synced_at)
                VALUES ('EYD-HURUF-MIRING-2', 'test-page', 'Penggunaan Huruf', 'Huruf Miring', 2, 'Nama ilmiah...', 'Nama genus dan spesies dicetak miring.', '["*Homo sapiens*"]', '', 'https://ejaan.kemendikdasmen.go.id/test#2-nama-ilmiah', '2024-01-01T00:00:00Z')
            """)

            # Rebuild FTS
            conn.execute(
                "INSERT INTO eyd_rules_fts(eyd_rules_fts) VALUES('delete-all')"
            )
            rows = conn.execute("""
                SELECT rowid, rule_id, chapter, section, title, body_markdown, examples_json
                FROM eyd_rules
            """).fetchall()
            for row in rows:
                examples = json.loads(row["examples_json"])
                examples_text = "\n".join(str(item) for item in examples)
                conn.execute(
                    """
                    INSERT INTO eyd_rules_fts (rowid, rule_id, chapter, section, title, body_markdown, examples_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        row["rowid"],
                        row["rule_id"],
                        row["chapter"],
                        row["section"],
                        row["title"],
                        row["body_markdown"],
                        examples_text,
                    ),
                )

            conn.commit()
            conn.close()

            # Create MCP server with custom data dir
            mcp = server.create_mcp_server(data_dir=Path(tmpdir))

            # Test eyd_search
            result = asyncio.run(
                mcp.call_tool("eyd_search", {"query": "huruf miring", "limit": 5})
            )
            assert result is not None
            # Parse the JSON string returned in tool content
            content = (
                result.content[0].text if hasattr(result, "content") else str(result)
            )
            parsed = json.loads(content)
            assert isinstance(parsed, list)
            assert len(parsed) >= 1
            assert "rule_id" in parsed[0]
            assert "anchor_url" in parsed[0]
            assert "examples" in parsed[0]

            # Test eyd_get
            result = asyncio.run(
                mcp.call_tool("eyd_get", {"rule_id": "EYD-HURUF-MIRING-1"})
            )
            assert result is not None
            content = (
                result.content[0].text if hasattr(result, "content") else str(result)
            )
            parsed = json.loads(content)
            assert isinstance(parsed, dict)
            assert parsed["rule_id"] == "EYD-HURUF-MIRING-1"
            assert "body_markdown" in parsed
            assert "anchor_url" in parsed
            assert "examples" in parsed

    def test_bahasa_audit_text_and_path(self):
        """bahasa_audit works on both text input and file path input, returning JSON with gate_passed, counts, and findings."""
        server = _import_mcp_server()
        if server is None:
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a test file
            test_file = Path(tmpdir) / "test.md"
            test_file.write_text(
                "# Test\n\nIni adalah *analisa* yang tidak baku.\n", encoding="utf-8"
            )

            # Create minimal DB for nonstandard word lookup
            db_path = Path(tmpdir) / "kaidah.db"
            import sqlite3

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executescript("""
                CREATE TABLE nonstandard_words (
                    nonstandard TEXT PRIMARY KEY,
                    standard TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    eyd_rule_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL,
                    verified_at TEXT NOT NULL
                );
                CREATE TABLE eyd_rules (
                    rule_id TEXT PRIMARY KEY,
                    page_slug TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    section TEXT NOT NULL,
                    clause_index INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    body_markdown TEXT NOT NULL,
                    examples_json TEXT NOT NULL,
                    notes_markdown TEXT NOT NULL DEFAULT '',
                    anchor_url TEXT NOT NULL,
                    synced_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE eyd_rules_fts USING fts5(
                    rule_id UNINDEXED,
                    chapter,
                    section,
                    title,
                    body_markdown,
                    examples_text,
                    content='',
                    tokenize='unicode61 remove_diacritics 2'
                );
                CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            conn.execute(
                "INSERT INTO nonstandard_words (nonstandard, standard, note, eyd_rule_id, source, verified_at) VALUES ('analisa', 'analisis', 'KBBI VI', 'EYD-UNSUR-SERAPAN', 'seed', '2024-01-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO nonstandard_words (nonstandard, standard, note, eyd_rule_id, source, verified_at) VALUES ('kustomtidakbaku', 'kustombaku', 'Custom isolated DB test', 'EYD-UNSUR-SERAPAN', 'kbbi_live', '2024-01-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO eyd_rules (rule_id, page_slug, chapter, section, clause_index, title, body_markdown, examples_json, notes_markdown, anchor_url, synced_at) VALUES ('EYD-UNSUR-SERAPAN', 'dummy', 'Dummy', 'Dummy', 1, 'Unsur Serapan', 'Unsur serapan ditulis...', '[]', '', 'https://example.com', '2024-01-01T00:00:00Z')"
            )
            conn.commit()
            conn.close()

            test_file.write_text(
                "# Test\n\nIni adalah analisa dan kustomtidakbaku yang tidak baku.\n",
                encoding="utf-8",
            )

            mcp = server.create_mcp_server(data_dir=Path(tmpdir))

            # Test with text input (must use isolated data_dir DB)
            result = asyncio.run(
                mcp.call_tool(
                    "bahasa_audit",
                    {
                        "text": "Ini adalah analisa dan kustomtidakbaku yang tidak baku.",
                        "format_name": "markdown",
                    },
                )
            )
            assert result is not None
            content = (
                result.content[0].text if hasattr(result, "content") else str(result)
            )
            parsed = json.loads(content)
            assert parsed["gate_passed"] is False
            assert parsed["counts"]["error"] >= 2
            assert any("kustomtidakbaku" in f["problem"] for f in parsed["findings"])
            assert "warning" in parsed["counts"]
            assert "ambiguous" in parsed["counts"]
            assert "info" in parsed["counts"]

            # Test with file path input (must use isolated data_dir DB)
            result = asyncio.run(
                mcp.call_tool(
                    "bahasa_audit", {"path": str(test_file), "format_name": "markdown"}
                )
            )
            assert result is not None
            content = (
                result.content[0].text if hasattr(result, "content") else str(result)
            )
            parsed = json.loads(content)
            assert parsed["gate_passed"] is False
            assert parsed["counts"]["error"] >= 2
            assert any("kustomtidakbaku" in f["problem"] for f in parsed["findings"])

    def test_bahasa_audit_error_structured(self):
        """bahasa_audit with neither path nor text returns structured error JSON (never unhandled traceback)."""
        server = _import_mcp_server()
        if server is None:
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "kaidah.db"
            import sqlite3

            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            conn.commit()
            conn.close()

            mcp = server.create_mcp_server(data_dir=Path(tmpdir))

            # Call bahasa_audit with neither path nor text
            result = asyncio.run(mcp.call_tool("bahasa_audit", {}))
            assert result is not None
            content = (
                result.content[0].text if hasattr(result, "content") else str(result)
            )
            parsed = json.loads(content)

            # Should be structured error, not a traceback
            assert "error" in parsed
            assert isinstance(parsed["error"], str)
            assert len(parsed["error"]) > 0

    def test_client_factories_bind_repo(self, tmp_path):
        """Both CLI get_client(repo) and MCP _get_client(repo) construct valid RateLimitedClient instances."""
        from kaidah_id.cli.main import get_client
        from kaidah_id.db.repository import KaidahRepository
        from kaidah_id.sources.http_client import RateLimitedClient

        server = _import_mcp_server()
        assert server is not None

        repo = KaidahRepository(tmp_path / "kaidah.db")
        repo.init_schema()
        with get_client(repo) as cli_client:
            assert isinstance(cli_client, RateLimitedClient)
            assert cli_client.repo is repo
        with server._get_client(repo) as mcp_client:
            assert isinstance(mcp_client, RateLimitedClient)
            assert mcp_client.repo is repo

    def test_pasti_lookup_invalid_direction_returns_error(self, tmp_path):
        """pasti_lookup rejects invalid direction with structured error JSON."""
        server = _import_mcp_server()
        assert server is not None

        mcp = server.create_mcp_server(data_dir=tmp_path)
        result = asyncio.run(
            mcp.call_tool("pasti_lookup", {"term": "cache", "direction": "invalid"})
        )
        content = result.content[0].text if hasattr(result, "content") else str(result)
        parsed = json.loads(content)
        assert "error" in parsed
        assert "direction" in parsed["error"]

        res_mode = asyncio.run(
            mcp.call_tool("pasti_lookup", {"term": "cache", "match_mode": "regex"})
        )
        parsed_mode = json.loads(
            res_mode.content[0].text if hasattr(res_mode, "content") else str(res_mode)
        )
        assert "error" in parsed_mode
        assert "match_mode" in parsed_mode["error"]

    def test_bahasa_audit_uninitialized_data_dir_stays_isolated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Offline bahasa_audit(path=...) with empty data_dir does not create DB or fall back to global data dir."""
        from kaidah_id.db.repository import KaidahRepository

        server = _import_mcp_server()
        assert server is not None

        global_dir = tmp_path / "global_data"
        global_dir.mkdir()
        global_repo = KaidahRepository(global_dir / "kaidah.db")
        global_repo.init_schema()
        global_repo.upsert_nonstandard(
            "globalleakedtoken",
            "globalstandard",
            note="sentinel",
            source="kbbi_live",
        )
        monkeypatch.setenv("KAIDAH_ID_DATA_DIR", str(global_dir))

        isolated_dir = tmp_path / "empty_isolated"
        isolated_dir.mkdir()
        doc = tmp_path / "sample.md"
        doc.write_text("Kata uji globalleakedtoken biasa.\n", encoding="utf-8")

        mcp = server.create_mcp_server(data_dir=isolated_dir)
        res = asyncio.run(
            mcp.call_tool("bahasa_audit", {"path": str(doc), "format_name": "markdown"})
        )
        content = res.content[0].text if hasattr(res, "content") else str(res)
        parsed = json.loads(content)

        assert not (isolated_dir / "kaidah.db").exists()
        assert not any("globalleakedtoken" in f["problem"] for f in parsed["findings"])
