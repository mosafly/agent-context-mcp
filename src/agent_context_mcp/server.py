"""The single public MCP surface for agent-context-mcp."""
from __future__ import annotations

import argparse
import os
from typing import Literal

from mcp.server.fastmcp import FastMCP

from . import discovery
from .adapters import claude_code, codex, hermes

mcp = FastMCP("agent_context")
Source = Literal["hermes", "codex", "claude_code"]


def _header(source: str, body: str) -> str:
    return (
        "# Agent context\n"
        f"- source: `{source}`\n"
        "- access: read-only\n\n"
        "> Sanitization: hidden instructions, internal reasoning and secrets are excluded before output.\n\n"
        + body
    )


@mcp.tool()
def agent_list_conversations(source: Source, cwd_hint: str = "", limit: int = 20) -> str:
    """List sanitized local conversations from one selected agent source."""
    if source == "hermes":
        return _header(source, hermes.list_hermes_conversations(limit=limit))
    if source == "codex":
        return _header(source, codex.codex_list_conversations(cwd_hint=cwd_hint, limit=limit))
    return _header(source, claude_code.claude_code_list_conversations(cwd_hint=cwd_hint, limit=limit))


@mcp.tool()
def agent_search_conversations(source: Source, query: str, cwd_hint: str = "", limit: int = 10) -> str:
    """Search sanitized local conversation text from one selected agent source."""
    if not query.strip():
        raise ValueError("query is required")
    if source == "hermes":
        return _header(source, hermes.search_hermes_conversations(query=query, limit=limit))
    if source == "codex":
        return _header(source, codex.codex_search_conversations(query=query, cwd_hint=cwd_hint, limit=limit))
    return _header(source, claude_code.claude_code_search_conversations(query=query, cwd_hint=cwd_hint, limit=limit))


@mcp.tool()
def agent_read_conversation(source: Source, session_id: str, limit: int = 120, include_tools: bool = False, max_chars: int = 50000) -> str:
    """Read one conversation. Tool output is opt-in and bounded; reasoning stays excluded."""
    if not session_id.strip():
        raise ValueError("session_id is required")
    if source == "hermes":
        body = hermes.get_hermes_conversation_context(session_id, max_messages=limit, max_chars=max_chars, include_tools=include_tools, include_reasoning=False)
    elif source == "codex":
        body = codex.codex_read_conversation(session_id=session_id, limit=limit, include_tools=include_tools, include_commentary=False, max_chars=max_chars)
    else:
        body = claude_code.claude_code_read_conversation(session_id=session_id, limit=limit, include_tools=include_tools, include_commentary=False, max_chars=max_chars)
    return _header(source, body)


@mcp.tool()
def agent_read_latest_conversation(source: Source, cwd_hint: str = "", limit: int = 120, max_chars: int = 50000) -> str:
    """Read the latest sanitized conversation from one selected agent source."""
    if source == "hermes":
        body = hermes.get_latest_hermes_conversation_context(max_messages=limit, max_chars=max_chars, include_tools=False, include_reasoning=False)
    elif source == "codex":
        body = codex.codex_read_latest_conversation(cwd_hint=cwd_hint, limit=limit, max_chars=max_chars)
    else:
        body = claude_code.claude_code_read_latest_conversation(cwd_hint=cwd_hint, limit=limit, max_chars=max_chars)
    return _header(source, body)


@mcp.tool()
def agent_export_context_bundle(source: Source, session_id: str, max_chars: int = 80000) -> str:
    """Return a bounded sanitized handoff bundle; no file is written."""
    return agent_read_conversation(source=source, session_id=session_id, limit=200, include_tools=False, max_chars=max_chars)


@mcp.tool()
def agent_detect_harnesses(max_chars: int = 50000) -> str:
    """Detect local AI harnesses and their skill locations. Read-only."""
    return discovery.detect_harnesses(max_chars)


@mcp.tool()
def agent_detect_harness_mcps(max_chars: int = 50000) -> str:
    """Detect MCP configuration names without returning credential values."""
    return discovery.detect_mcps(max_chars)


@mcp.tool()
def agent_detect_harness_runtimes(include_missing: bool = False, max_chars: int = 50000) -> str:
    """Locate local CLI runtimes using PATH without launching desktop apps."""
    return discovery.detect_runtimes(include_missing, max_chars)


@mcp.tool()
def agent_propose_skill_installs(target_harness: str = "", skill_names: str = "", include_installed: bool = False, max_chars: int = 50000) -> str:
    """Generate a dry-run skill install plan. Never copies files."""
    return discovery.propose_skill_installs(target_harness, skill_names, include_installed, max_chars)


@mcp.tool()
def agent_propose_mcp_installs(target_harness: str = "", mcp_names: str = "", source_harness: str = "", include_installed: bool = False, max_chars: int = 50000) -> str:
    """Generate a sanitized dry-run MCP plan. Never changes configuration."""
    return discovery.propose_mcp_installs(target_harness, mcp_names, source_harness, include_installed, max_chars)


@mcp.resource("agent://harnesses")
def harnesses_resource() -> str:
    return agent_detect_harnesses()


@mcp.resource("agent://mcps")
def mcps_resource() -> str:
    return agent_detect_harness_mcps()


@mcp.resource("agent://runtimes")
def runtimes_resource() -> str:
    return agent_detect_harness_runtimes(include_missing=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Privacy-first local agent context MCP")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.transport == "streamable-http":
        if os.environ.get("AGENT_CONTEXT_ALLOW_HTTP") != "1":
            raise SystemExit("HTTP is disabled by default. Set AGENT_CONTEXT_ALLOW_HTTP=1 only behind an authenticated HTTPS gateway.")
        mcp.settings.host, mcp.settings.port = args.host, args.port
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
