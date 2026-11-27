# Purpose: Package root for kaidah_id.mcp exposing the FastMCP server factory.
# Data & Logic Flow: Re-exports create_mcp_server for external use and testing.
# Key Components: create_mcp_server

from __future__ import annotations

from kaidah_id.mcp.server import create_mcp_server

__all__ = ["create_mcp_server"]
