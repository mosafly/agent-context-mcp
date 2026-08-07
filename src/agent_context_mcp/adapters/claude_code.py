#!/usr/bin/env python
r"""Read-only FastMCP server exposing local Claude Code conversation context to other agents.

Source files:
    ~/.claude/projects/<encoded-project-dir>/<session-uuid>.jsonl  (override with CLAUDE_PROJECTS_ROOT)

Each line is one JSON event. Relevant envelope types:
    - "user"      -> message.role == "user", content str or block list
    - "assistant" -> message.role == "assistant", content block list
    - "system"    -> local slash-command / hook noise (excluded)
    - "summary", "mode", "permission-mode", "file-history-snapshot",
      "attachment", "last-prompt", "ai-title" -> non-conversational (excluded)

Privacy/safety rules (same contract as codex_context):
- Exclude system/developer records and harness bootstrap blocks
  (<command-*>, <local-command-stdout>, <system-reminder>, AGENTS.md/CLAUDE.md dumps).
- Never import assistant "thinking" reasoning blocks (or their signatures)
  unless include_commentary=true.
- Include tool_use/tool_result only when include_tools=true, and summarize/truncate.
- Redact secrets with the shared patterns used across the three context servers.
- Tolerate JSONL files still being written by ignoring invalid JSON lines.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote

from mcp.server.fastmcp import FastMCP

CLAUDE_PROJECTS_ROOT = Path(
    os.environ.get("CLAUDE_PROJECTS_ROOT", Path.home() / ".claude" / "projects")
)
DEFAULT_MAX_CHARS = 50_000
DEFAULT_TOOL_OUTPUT_CHARS = 1_500

# Shared secret-redaction patterns (kept identical across the three context servers).
SECRET_PATTERNS = [
    re.compile(r"sk_(?:live|test)_[A-Za-z0-9_\-]{12,}"),
    re.compile(r"sbp_[A-Za-z0-9_\-]{12,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|secret)\s*[:=]\s*['\"]?[^\s'\"]{8,}"),
]

# Harness/bootstrap block markers that may be logged under role=user but are
# synthetic context (slash commands, hooks, system reminders, project memory).
SYNTHETIC_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<user-prompt-submit-hook>",
    "<environment_context>",
    "# AGENTS.md instructions",
)

mcp = FastMCP(
    "claude_code_context",
    instructions=(
        "Read-only access to David's local Claude Code JSONL conversations. "
        "Returns structured Markdown with user/assistant context, sanitized by default. "
        "System/developer messages, harness bootstrap blocks, thinking/reasoning, and bulky "
        "tool outputs are excluded unless safely summarized."
    ),
)


@dataclass
class Message:
    role: str
    text: str
    timestamp: str = ""
    kind: str = "message"
    name: str = ""
    phase: str = ""


@dataclass
class Conversation:
    path: Path
    session_id: str
    cwd: str = ""
    timestamp: str = ""
    model: str = ""
    provider: str = "anthropic"
    cli_version: str = ""
    git_branch: str = ""
    source: str = "claude-code"
    invalid_json_lines: int = 0
    messages: list[Message] = field(default_factory=list)
    tools: list[Message] = field(default_factory=list)


def redact(text: Any) -> str:
    out = "" if text is None else str(text)
    for pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out


def truncate_middle(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    text = redact(text)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head = max_chars // 2
    tail = max_chars - head
    omitted = len(text) - max_chars
    return text[:head] + f"\n\n...[truncated {omitted} chars]...\n\n" + text[-tail:]


def truncate_tail(text: str, max_chars: int = DEFAULT_TOOL_OUTPUT_CHARS) -> str:
    text = redact(text)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]..."


def safe_json_loads(line: str) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def iter_jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Return parsed JSON objects and count invalid lines.

    Claude Code appends to the active session file while running, so a partially
    written tail line is expected; invalid JSON is ignored, not fatal.
    """
    rows: list[dict[str, Any]] = []
    invalid = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = safe_json_loads(line)
                if obj is None:
                    invalid += 1
                    continue
                rows.append(obj)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise RuntimeError(f"Could not read Claude Code JSONL file {path}: {exc}") from exc
    return rows, invalid


def session_id_from_path(path: Path) -> str:
    return path.stem


def all_conversation_paths() -> list[Path]:
    if not CLAUDE_PROJECTS_ROOT.exists():
        return []
    # One subdir per project; one <uuid>.jsonl per session (tool-results are nested .txt).
    paths = [p for p in CLAUDE_PROJECTS_ROOT.glob("*/*.jsonl") if p.is_file()]
    paths.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    return paths


def normalize_hint(text: str) -> str:
    return (text or "").replace("\\", "/").lower().strip()


def path_matches_hint(conv: Conversation, cwd_hint: str) -> bool:
    hint = normalize_hint(cwd_hint)
    if not hint:
        return True
    haystacks = [
        normalize_hint(conv.cwd),
        normalize_hint(str(conv.path)),
        normalize_hint(conv.session_id),
    ]
    return any(hint in h for h in haystacks)


def is_synthetic_context_message(text: str) -> bool:
    """Drop harness/bootstrap blocks that Claude Code logs under role=user."""
    stripped = (text or "").lstrip()
    if not stripped:
        return True
    if stripped.startswith(SYNTHETIC_PREFIXES):
        return True
    lowered = stripped[:1_000].lower()
    return (
        "<instructions>" in lowered
        or "# agents.md" in lowered
        or lowered.startswith("caveat:")
    )


def strip_synthetic_tail(text: str) -> str:
    """Remove a trailing <system-reminder>...</system-reminder> block appended by the harness."""
    return re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.DOTALL).strip()


def compact_json(value: Any, max_chars: int = 1_000) -> str:
    """Redacted compact representation for tool arguments only."""
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except Exception:
        text = str(value)
    return truncate_tail(text, max_chars=max_chars)


def text_from_blocks(content: Any) -> str:
    """Extract readable user/assistant text from a content value.

    Drops thinking/tool blocks; replaces images with a placeholder. Tool content
    is handled separately by extract_tools().
    """
    chunks: list[str] = []
    if isinstance(content, str):
        chunks.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict):
                btype = item.get("type")
                if btype == "text":
                    chunks.append(str(item.get("text") or ""))
                elif btype == "image":
                    chunks.append("[image omitted]")
                # thinking / tool_use / tool_result handled elsewhere; skip here.
    return redact("\n".join(c for c in chunks if c).strip())


def thinking_from_blocks(content: Any) -> str:
    """Extract thinking text only (no signatures), for include_commentary mode."""
    if not isinstance(content, list):
        return ""
    chunks = [
        str(item.get("thinking") or "")
        for item in content
        if isinstance(item, dict) and item.get("type") == "thinking"
    ]
    return redact("\n".join(c for c in chunks if c).strip())


def extract_tools(row: dict[str, Any], content: Any, timestamp: str) -> list[Message]:
    """Summarize tool_use (assistant) and tool_result (user) blocks."""
    out: list[Message] = []
    if not isinstance(content, list):
        return out
    for item in content:
        if not isinstance(item, dict):
            continue
        btype = item.get("type")
        if btype == "tool_use":
            name = str(item.get("name") or "tool")
            args = item.get("input") or {}
            args_text = args if isinstance(args, str) else compact_json(args, 1_000)
            text = f"Tool call: `{name}`"
            if args_text:
                text += f"\nArguments summary:\n```json\n{truncate_tail(str(args_text), 1_000)}\n```"
            out.append(Message(role="tool", text=text, timestamp=timestamp, kind="tool_call", name=name))
        elif btype == "tool_result":
            raw = item.get("content")
            if isinstance(raw, list):
                raw = "\n".join(
                    str(b.get("text") or "") if isinstance(b, dict) else str(b) for b in raw
                )
            output = truncate_tail(str(raw or ""), DEFAULT_TOOL_OUTPUT_CHARS)
            status = " (error)" if item.get("is_error") else ""
            out.append(
                Message(
                    role="tool",
                    text=f"Tool result{status}:\n```\n{output}\n```",
                    timestamp=timestamp,
                    kind="tool_output",
                )
            )
    return out


# Envelope types that carry no useful user/assistant conversation text.
NON_CONVERSATION_TYPES = {
    "system",
    "summary",
    "mode",
    "permission-mode",
    "file-history-snapshot",
    "attachment",
    "last-prompt",
    "ai-title",
}


def parse_conversation(path: Path, include_tools: bool = False, include_commentary: bool = False) -> Conversation:
    rows, invalid = iter_jsonl(path)
    conv = Conversation(path=path, session_id=session_id_from_path(path), invalid_json_lines=invalid)
    seen_messages: set[tuple[str, str]] = set()

    for row in rows:
        # Collect safe metadata from any envelope that exposes it.
        if row.get("cwd") and not conv.cwd:
            conv.cwd = str(row.get("cwd"))
        if row.get("version") and not conv.cli_version:
            conv.cli_version = str(row.get("version"))
        if row.get("gitBranch") and not conv.git_branch:
            conv.git_branch = str(row.get("gitBranch"))
        if row.get("sessionId"):
            conv.session_id = str(row.get("sessionId"))

        envelope_type = row.get("type")
        timestamp = str(row.get("timestamp") or "")
        if timestamp and not conv.timestamp:
            conv.timestamp = timestamp

        if envelope_type in NON_CONVERSATION_TYPES:
            continue
        if envelope_type not in {"user", "assistant"}:
            continue
        # Drop harness meta records and subagent sidechains by default.
        if row.get("isMeta") or row.get("isSidechain"):
            continue

        msg = row.get("message")
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").lower()
        if role not in {"user", "assistant"}:
            continue

        content = msg.get("content")
        if role == "assistant" and msg.get("model") and not conv.model:
            conv.model = str(msg.get("model"))

        if include_tools:
            conv.tools.extend(extract_tools(row, content, timestamp))

        text = text_from_blocks(content)
        if include_commentary and role == "assistant":
            thinking = thinking_from_blocks(content)
            if thinking:
                text = (f"_[thinking]_ {thinking}\n\n{text}").strip()

        text = strip_synthetic_tail(text)
        if not text or is_synthetic_context_message(text):
            continue

        key_text = re.sub(r"\s+", " ", text).strip()
        key = (role, key_text)
        if key in seen_messages:
            continue
        seen_messages.add(key)
        conv.messages.append(Message(role=role, text=text, timestamp=timestamp, phase="final"))

    return conv


def resolve_path(session_id: str = "", path: str = "") -> Path:
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = CLAUDE_PROJECTS_ROOT / p
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"Claude Code conversation file not found: {p}")
        return p
    sid = (session_id or "").strip()
    if not sid:
        raise ValueError("Provide either session_id or path.")
    for candidate in all_conversation_paths():
        if session_id_from_path(candidate) == sid or sid in candidate.stem:
            return candidate
    raise FileNotFoundError(f"No Claude Code conversation found for session_id: {sid}")


def latest_conversation(cwd_hint: str = "") -> Optional[Conversation]:
    for p in all_conversation_paths():
        conv = parse_conversation(p, include_tools=False, include_commentary=False)
        if path_matches_hint(conv, cwd_hint):
            return conv
    return None


def format_header(conv: Conversation) -> list[str]:
    return [
        "# Claude Code conversation context",
        f"- session_id: {redact(conv.session_id)}",
        f"- path: {redact(str(conv.path))}",
        f"- cwd: {redact(conv.cwd)}",
        f"- timestamp: {redact(conv.timestamp)}",
        f"- model: {redact(conv.model)}",
        f"- provider: {redact(conv.provider)}",
        f"- git_branch: {redact(conv.git_branch)}",
        f"- cli_version: {redact(conv.cli_version)}",
        f"- invalid_json_lines_ignored: {conv.invalid_json_lines}",
        "",
        "> Sanitization: system/developer messages, harness bootstrap blocks "
        "(<command-*>, <system-reminder>, CLAUDE.md/AGENTS.md) and assistant thinking "
        "are excluded by default; secrets are redacted.",
        "",
    ]


def format_conversation(conv: Conversation, limit: int = 120, include_tools: bool = False, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    msgs = conv.messages[-max(1, int(limit)):] if limit else conv.messages
    parts = format_header(conv)
    parts.append("## Messages")
    if not msgs:
        parts.append("\n_No user/assistant messages matched the current filters._")
    for i, msg in enumerate(msgs, 1):
        parts.append(f"\n### {i}. {msg.role} · {redact(msg.timestamp)}\n{redact(msg.text).strip()}")

    if include_tools:
        parts.append("\n## Tool summaries")
        if not conv.tools:
            parts.append("\n_No tool calls/outputs found._")
        for i, tool in enumerate(conv.tools, 1):
            name = f" `{tool.name}`" if tool.name else ""
            parts.append(f"\n### Tool {i}{name} · {redact(tool.timestamp)}\n{redact(tool.text).strip()}")
    else:
        parts.append("\n## Tool summaries\n_Omitted. Re-run with include_tools=true to include summarized/truncated tool calls and outputs._")

    return truncate_middle("\n".join(parts), max_chars=max_chars)


def format_listing(convs: list[Conversation], title: str) -> str:
    parts = [f"# {title}", f"- root: {CLAUDE_PROJECTS_ROOT}", ""]
    if not convs:
        parts.append("No Claude Code conversations found.")
        return "\n".join(parts)
    for conv in convs:
        preview = ""
        for msg in conv.messages:
            if msg.role == "user" and msg.text.strip():
                preview = truncate_tail(msg.text.replace("\n", " "), 220)
                break
        parts.append(
            "\n".join(
                [
                    f"## {redact(conv.session_id)}",
                    f"- path: {redact(str(conv.path))}",
                    f"- cwd: {redact(conv.cwd)}",
                    f"- timestamp: {redact(conv.timestamp)}",
                    f"- model: {redact(conv.model)}",
                    f"- preview: {preview}",
                ]
            )
        )
    return "\n\n".join(parts)


def searchable_text(conv: Conversation) -> str:
    chunks = [conv.session_id, str(conv.path), conv.cwd, conv.model]
    chunks.extend(m.text for m in conv.messages)
    return redact("\n".join(chunks)).lower()


@mcp.tool()
def claude_code_list_conversations(cwd_hint: str = "", limit: int = 20) -> str:
    """List recent local Claude Code conversations, optionally filtered by cwd/path/session hint."""
    limit = max(1, min(int(limit or 20), 100))
    convs: list[Conversation] = []
    for p in all_conversation_paths():
        conv = parse_conversation(p, include_tools=False, include_commentary=False)
        if path_matches_hint(conv, cwd_hint):
            convs.append(conv)
        if len(convs) >= limit:
            break
    return format_listing(convs, "Claude Code conversations")


@mcp.tool()
def claude_code_search_conversations(query: str, cwd_hint: str = "", limit: int = 10) -> str:
    """Search sanitized local Claude Code user/assistant conversation text."""
    q = (query or "").lower().strip()
    if not q:
        return "query is required"
    limit = max(1, min(int(limit or 10), 50))
    matches: list[tuple[Conversation, str]] = []
    for p in all_conversation_paths():
        conv = parse_conversation(p, include_tools=False, include_commentary=True)
        if not path_matches_hint(conv, cwd_hint):
            continue
        hay = searchable_text(conv)
        idx = hay.find(q)
        if idx < 0:
            continue
        start = max(0, idx - 180)
        end = min(len(hay), idx + len(q) + 280)
        snippet = hay[start:end].replace("\n", " ")
        matches.append((conv, snippet))
        if len(matches) >= limit:
            break
    if not matches:
        return f"# Claude Code search: {redact(query)}\n\nNo matching Claude Code conversations found."
    parts = [f"# Claude Code search: {redact(query)}", f"- cwd_hint: {redact(cwd_hint)}", ""]
    for conv, snippet in matches:
        parts.append(
            "\n".join(
                [
                    f"## {redact(conv.session_id)}",
                    f"- path: {redact(str(conv.path))}",
                    f"- cwd: {redact(conv.cwd)}",
                    f"- timestamp: {redact(conv.timestamp)}",
                    f"- model: {redact(conv.model)}",
                    f"- snippet: …{redact(snippet)}…",
                ]
            )
        )
    return "\n\n".join(parts)


@mcp.tool()
def claude_code_read_conversation(
    session_id: str = "",
    path: str = "",
    limit: int = 120,
    include_tools: bool = False,
    include_commentary: bool = False,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Read one Claude Code conversation as sanitized structured Markdown."""
    p = resolve_path(session_id=session_id, path=path)
    conv = parse_conversation(p, include_tools=include_tools, include_commentary=include_commentary)
    return format_conversation(conv, limit=limit, include_tools=include_tools, max_chars=max_chars)


@mcp.tool()
def claude_code_read_latest_conversation(cwd_hint: str = "", limit: int = 120, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Read the latest Claude Code conversation, optionally filtered by cwd/path/session hint."""
    conv = latest_conversation(cwd_hint=cwd_hint)
    if not conv:
        return f"No Claude Code conversation found for cwd_hint={redact(cwd_hint)!r}."
    return format_conversation(conv, limit=limit, include_tools=False, max_chars=max_chars)


@mcp.tool()
def claude_code_export_context_bundle(session_id: str = "", path: str = "", max_chars: int = 80_000) -> str:
    """Return a sanitized Markdown context bundle for handoff. Read-only: writes no files."""
    if session_id or path:
        target = resolve_path(session_id=session_id, path=path)
    else:
        latest = latest_conversation()
        target = latest.path if latest else None
    if target is None:
        return "No Claude Code conversation found."
    conv = parse_conversation(target, include_tools=True, include_commentary=True)
    bundle = format_conversation(conv, limit=240, include_tools=True, max_chars=max_chars)
    return "\n".join([
        "# Claude Code context bundle",
        "Read-only export returned by MCP; no file was written.",
        "",
        bundle,
    ])


@mcp.resource("claude-code://conversation/latest")
def resource_latest_conversation() -> str:
    """Latest local Claude Code conversation."""
    return claude_code_read_latest_conversation()


@mcp.resource("claude-code://conversation/{session_id}")
def resource_conversation_by_id(session_id: str) -> str:
    """Claude Code conversation by session_id."""
    return claude_code_read_conversation(session_id=unquote(session_id))


@mcp.resource("claude-code://search/{query}")
def resource_search(query: str) -> str:
    """Search local Claude Code conversations by query."""
    return claude_code_search_conversations(unquote(query), limit=10)


if __name__ == "__main__":
    mcp.run(transport="stdio")
