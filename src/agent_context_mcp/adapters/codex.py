#!/usr/bin/env python
r"""Read-only FastMCP server exposing local Codex conversation context to other agents.

Source files:
    ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl  (override with CODEX_SESSIONS_ROOT)

Privacy/safety rules:
- Never import session_meta.base_instructions.
- Never import reasoning.encrypted_content.
- Exclude developer/system messages by default.
- Include tool calls/outputs only when explicitly requested, and summarize/truncate outputs.
- Redact secrets with the shared patterns used across the three context servers.
- Tolerate JSONL files still being written by ignoring invalid JSON lines.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import unquote

from mcp.server.fastmcp import FastMCP

CODEX_SESSIONS_ROOT = Path(
    os.environ.get("CODEX_SESSIONS_ROOT", Path.home() / ".codex" / "sessions")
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

mcp = FastMCP(
    "codex_context",
    instructions=(
        "Read-only access to David's local Codex JSONL conversations. "
        "Returns structured Markdown with user/assistant context, sanitized by default. "
        "Developer/system messages, base instructions, encrypted reasoning, and bulky tool outputs are excluded unless safely summarized."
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
    provider: str = ""
    cli_version: str = ""
    source: str = ""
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

    Codex appends to these files while running. A partially written tail line is
    expected, so invalid JSON is ignored instead of failing the whole read.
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
        raise RuntimeError(f"Could not read Codex JSONL file {path}: {exc}") from exc
    return rows, invalid


def session_id_from_path(path: Path) -> str:
    stem = path.stem
    if stem.startswith("rollout-"):
        return stem[len("rollout-") :]
    return stem


def all_conversation_paths() -> list[Path]:
    if not CODEX_SESSIONS_ROOT.exists():
        return []
    paths = [p for p in CODEX_SESSIONS_ROOT.glob("*/*/*/rollout-*.jsonl") if p.is_file()]
    paths.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    return paths


def normalize_hint(text: str) -> str:
    return (text or "").replace("\\", "/").lower().strip()


def path_matches_hint(conv: Conversation, cwd_hint: str) -> bool:
    hint = normalize_hint(cwd_hint)
    if not hint:
        return True
    haystacks = [normalize_hint(conv.cwd), normalize_hint(str(conv.path)), normalize_hint(conv.session_id)]
    return any(hint in h for h in haystacks)


def extract_text_from_content(content: Any) -> str:
    """Extract readable text from Codex content arrays without raw JSON dumps."""
    chunks: list[str] = []
    if isinstance(content, str):
        chunks.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict):
                # Common Codex/OpenAI content item fields.
                value = (
                    item.get("text")
                    or item.get("content")
                    or item.get("message")
                    or item.get("input_text")
                    or item.get("output_text")
                )
                if value:
                    chunks.append(str(value))
    elif isinstance(content, dict):
        value = content.get("text") or content.get("content") or content.get("message")
        if value:
            chunks.append(str(value))
    return redact("\n".join(c for c in chunks if c).strip())


def compact_json(value: Any, max_chars: int = 1_000) -> str:
    """Redacted compact representation for tool arguments only."""
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except Exception:
        text = str(value)
    return truncate_tail(text, max_chars=max_chars)


def is_synthetic_context_message(text: str) -> bool:
    """Drop Codex bootstrap/context blocks that are logged as role=user.

    These often contain AGENTS.md, environment context, or project instructions;
    treating them as normal user conversation would effectively import
    developer/system context, which this server intentionally avoids by default.
    """
    stripped = (text or "").lstrip()
    lowered = stripped[:1_000].lower()
    return (
        stripped.startswith("<environment_context>")
        or stripped.startswith("# AGENTS.md instructions")
        or "<instructions>" in lowered
        or "# agents.md" in lowered
    )


def parse_conversation(path: Path, include_tools: bool = False, include_commentary: bool = False) -> Conversation:
    rows, invalid = iter_jsonl(path)
    conv = Conversation(path=path, session_id=session_id_from_path(path), invalid_json_lines=invalid)
    seen_messages: set[tuple[str, str, str]] = set()

    for row in rows:
        timestamp = str(row.get("timestamp") or "")
        envelope_type = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        ptype = payload.get("type")
        phase = str(payload.get("phase") or "")

        if envelope_type == "session_meta":
            # Deliberately do NOT read/import payload['base_instructions'].
            conv.session_id = str(payload.get("session_id") or payload.get("id") or conv.session_id)
            conv.timestamp = str(payload.get("timestamp") or timestamp or conv.timestamp)
            conv.cwd = str(payload.get("cwd") or conv.cwd)
            conv.provider = str(payload.get("model_provider") or conv.provider)
            conv.cli_version = str(payload.get("cli_version") or conv.cli_version)
            conv.source = str(payload.get("source") or conv.source)
            continue

        if envelope_type == "turn_context":
            conv.cwd = str(payload.get("cwd") or conv.cwd)
            conv.model = str(payload.get("model") or conv.model)
            if not conv.timestamp:
                conv.timestamp = timestamp
            continue

        if not conv.timestamp and timestamp:
            conv.timestamp = timestamp

        # Reasoning records may carry encrypted_content. Ignore reasoning entirely;
        # do not stringify the payload.
        if ptype == "reasoning":
            continue

        if ptype in {"message", "agent_message", "user_message"}:
            role = str(payload.get("role") or ("assistant" if ptype == "agent_message" else "user" if ptype == "user_message" else "")).lower()
            if role in {"developer", "system"}:
                # Excluded by default and still not useful for Codex context bundles.
                continue
            if role not in {"user", "assistant"}:
                continue
            if phase == "commentary" and not include_commentary:
                continue
            text = extract_text_from_content(payload.get("content")) or redact(payload.get("message") or "")
            if not text or is_synthetic_context_message(text):
                continue
            key_text = re.sub(r"\s+", " ", text).strip()
            key = (role, phase, key_text)
            if key in seen_messages:
                continue
            seen_messages.add(key)
            conv.messages.append(Message(role=role, text=text, timestamp=timestamp, phase=phase or "final"))
            continue

        if not include_tools:
            continue

        if ptype in {"function_call", "custom_tool_call", "tool_search_call", "image_generation_call"}:
            name = str(payload.get("name") or ptype)
            args = payload.get("arguments") or payload.get("input") or payload.get("query") or ""
            if isinstance(args, str):
                args_text = truncate_tail(args, 1_000)
            else:
                args_text = compact_json(args, 1_000)
            text = f"Tool call: `{name}`"
            if args_text:
                text += f"\nArguments summary:\n```json\n{args_text}\n```"
            conv.tools.append(Message(role="tool", text=text, timestamp=timestamp, kind="tool_call", name=name))
            continue

        if ptype in {"function_call_output", "custom_tool_call_output", "tool_search_output"}:
            raw_output = payload.get("output") or payload.get("content") or payload.get("result") or ""
            output = raw_output if isinstance(raw_output, str) else compact_json(raw_output, 2_000)
            output = truncate_tail(output, DEFAULT_TOOL_OUTPUT_CHARS)
            call_id = str(payload.get("call_id") or "")
            label = f"Tool output{f' ({call_id})' if call_id else ''}"
            conv.tools.append(Message(role="tool", text=f"{label}:\n```\n{output}\n```", timestamp=timestamp, kind="tool_output"))
            continue

        if ptype in {"mcp_tool_call_end", "patch_apply_end", "image_generation_end"}:
            name = str(payload.get("tool_name") or payload.get("name") or ptype)
            status = payload.get("status") or payload.get("result") or payload.get("message") or "completed"
            conv.tools.append(
                Message(role="tool", text=f"Tool event: `{name}` — {truncate_tail(status, 500)}", timestamp=timestamp, kind="tool_event", name=name)
            )

    return conv


def resolve_path(session_id: str = "", path: str = "") -> Path:
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = CODEX_SESSIONS_ROOT / p
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"Codex conversation file not found: {p}")
        return p
    sid = (session_id or "").strip()
    if not sid:
        raise ValueError("Provide either session_id or path.")
    for candidate in all_conversation_paths():
        if session_id_from_path(candidate) == sid or candidate.stem == sid or sid in candidate.stem:
            return candidate
    raise FileNotFoundError(f"No Codex conversation found for session_id: {sid}")


def latest_conversation(cwd_hint: str = "") -> Optional[Conversation]:
    for p in all_conversation_paths():
        conv = parse_conversation(p, include_tools=False, include_commentary=False)
        if path_matches_hint(conv, cwd_hint):
            return conv
    return None


def format_header(conv: Conversation) -> list[str]:
    return [
        "# Codex conversation context",
        f"- session_id: {redact(conv.session_id)}",
        f"- path: {redact(str(conv.path))}",
        f"- cwd: {redact(conv.cwd)}",
        f"- timestamp: {redact(conv.timestamp)}",
        f"- model: {redact(conv.model)}",
        f"- provider: {redact(conv.provider)}",
        f"- source: {redact(conv.source)}",
        f"- cli_version: {redact(conv.cli_version)}",
        f"- invalid_json_lines_ignored: {conv.invalid_json_lines}",
        "",
        "> Sanitization: session_meta.base_instructions and reasoning.encrypted_content are never imported; developer/system messages are excluded; secrets are redacted.",
        "",
    ]


def format_conversation(conv: Conversation, limit: int = 120, include_tools: bool = False, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    msgs = conv.messages[-max(1, int(limit)) :] if limit else conv.messages
    parts = format_header(conv)
    parts.append("## Messages")
    if not msgs:
        parts.append("\n_No user/assistant messages matched the current filters._")
    for i, msg in enumerate(msgs, 1):
        phase = f" · {msg.phase}" if msg.phase else ""
        parts.append(f"\n### {i}. {msg.role}{phase} · {redact(msg.timestamp)}\n{redact(msg.text).strip()}")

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
    parts = [f"# {title}", f"- root: {CODEX_SESSIONS_ROOT}", ""]
    if not convs:
        parts.append("No Codex conversations found.")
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
                    f"- model/provider: {redact(conv.model)} / {redact(conv.provider)}",
                    f"- preview: {preview}",
                ]
            )
        )
    return "\n\n".join(parts)


def searchable_text(conv: Conversation) -> str:
    chunks = [conv.session_id, str(conv.path), conv.cwd, conv.model, conv.provider]
    chunks.extend(m.text for m in conv.messages)
    return redact("\n".join(chunks)).lower()


@mcp.tool()
def codex_list_conversations(cwd_hint: str = "", limit: int = 20) -> str:
    """List recent local Codex conversations, optionally filtered by cwd/path/session hint."""
    limit = max(1, min(int(limit or 20), 100))
    convs: list[Conversation] = []
    for p in all_conversation_paths():
        conv = parse_conversation(p, include_tools=False, include_commentary=False)
        if path_matches_hint(conv, cwd_hint):
            convs.append(conv)
        if len(convs) >= limit:
            break
    return format_listing(convs, "Codex conversations")


@mcp.tool()
def codex_search_conversations(query: str, cwd_hint: str = "", limit: int = 10) -> str:
    """Search sanitized local Codex user/assistant conversation text."""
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
        return f"# Codex search: {redact(query)}\n\nNo matching Codex conversations found."
    parts = [f"# Codex search: {redact(query)}", f"- cwd_hint: {redact(cwd_hint)}", ""]
    for conv, snippet in matches:
        parts.append(
            "\n".join(
                [
                    f"## {redact(conv.session_id)}",
                    f"- path: {redact(str(conv.path))}",
                    f"- cwd: {redact(conv.cwd)}",
                    f"- timestamp: {redact(conv.timestamp)}",
                    f"- model/provider: {redact(conv.model)} / {redact(conv.provider)}",
                    f"- snippet: …{redact(snippet)}…",
                ]
            )
        )
    return "\n\n".join(parts)


@mcp.tool()
def codex_read_conversation(
    session_id: str = "",
    path: str = "",
    limit: int = 120,
    include_tools: bool = False,
    include_commentary: bool = False,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Read one Codex conversation as sanitized structured Markdown."""
    p = resolve_path(session_id=session_id, path=path)
    conv = parse_conversation(p, include_tools=include_tools, include_commentary=include_commentary)
    return format_conversation(conv, limit=limit, include_tools=include_tools, max_chars=max_chars)


@mcp.tool()
def codex_read_latest_conversation(cwd_hint: str = "", limit: int = 120, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Read the latest Codex conversation, optionally filtered by cwd/path/session hint."""
    conv = latest_conversation(cwd_hint=cwd_hint)
    if not conv:
        return f"No Codex conversation found for cwd_hint={redact(cwd_hint)!r}."
    return format_conversation(conv, limit=limit, include_tools=False, max_chars=max_chars)


@mcp.tool()
def codex_export_context_bundle(session_id: str = "", path: str = "", max_chars: int = 80_000) -> str:
    """Return a sanitized Markdown context bundle for handoff. Read-only: writes no files."""
    p = resolve_path(session_id=session_id, path=path) if (session_id or path) else (latest_conversation() or None)
    if isinstance(p, Conversation):
        conv = parse_conversation(p.path, include_tools=True, include_commentary=True)
    elif isinstance(p, Path):
        conv = parse_conversation(p, include_tools=True, include_commentary=True)
    else:
        return "No Codex conversation found."
    bundle = format_conversation(conv, limit=240, include_tools=True, max_chars=max_chars)
    return "\n".join([
        "# Codex context bundle",
        "Read-only export returned by MCP; no file was written.",
        "",
        bundle,
    ])


@mcp.resource("codex://conversation/latest")
def resource_latest_conversation() -> str:
    """Latest local Codex conversation."""
    return codex_read_latest_conversation()


@mcp.resource("codex://conversation/{session_id}")
def resource_conversation_by_id(session_id: str) -> str:
    """Codex conversation by session_id."""
    return codex_read_conversation(session_id=unquote(session_id))


@mcp.resource("codex://search/{query}")
def resource_search(query: str) -> str:
    """Search local Codex conversations by query."""
    return codex_search_conversations(unquote(query), limit=10)


if __name__ == "__main__":
    mcp.run(transport="stdio")
