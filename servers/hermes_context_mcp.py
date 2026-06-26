from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP


DEFAULT_MAX_CHARS = 80_000
DEFAULT_MESSAGE_LIMIT = 200


def default_hermes_home() -> Path:
    explicit = os.environ.get("HERMES_HOME")
    if explicit:
        return Path(explicit)

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "hermes"
        if candidate.exists():
            return candidate

    return Path.home() / ".hermes"


def db_path_from_home(hermes_home: Path | None = None) -> Path:
    return (hermes_home or default_hermes_home()) / "state.db"


def connect_readonly(db_path: Path | None = None) -> sqlite3.Connection:
    path = (db_path or db_path_from_home()).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Hermes state.db not found: {path}")

    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def unix_to_iso(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def decode_json(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def text_from_content(value: Any) -> str:
    def walk(node: Any) -> list[str]:
        if node is None:
            return []
        if isinstance(node, str):
            return [node]
        if isinstance(node, list):
            out: list[str] = []
            for item in node:
                out.extend(walk(item))
            return out
        if isinstance(node, dict):
            for key in ("text", "content", "output_text", "input_text"):
                if isinstance(node.get(key), str):
                    return [node[key]]
            out = []
            for item in node.values():
                out.extend(walk(item))
            return out
        return [str(node)]

    if value is None:
        return ""
    if not isinstance(value, str):
        return "\n".join(part for part in walk(value) if part).strip()

    parsed = decode_json(value)
    if parsed is None:
        return value

    return "\n".join(part for part in walk(parsed) if part).strip()


def clamp_positive(value: int, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(parsed, maximum))


def truncate_text(value: str, max_chars: int) -> tuple[str, bool]:
    if len(value) <= max_chars:
        return value, False
    suffix = "\n\n[truncated by hermes-context-mcp]"
    return value[: max(0, max_chars - len(suffix))] + suffix, True


def row_to_session(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source": row["source"],
        "title": row["title"],
        "model": row["model"],
        "cwd": row["cwd"],
        "message_count": row["message_count"],
        "tool_call_count": row["tool_call_count"],
        "started_at": unix_to_iso(row["started_at"]),
        "ended_at": unix_to_iso(row["ended_at"]),
        "last_active_at": unix_to_iso(row["last_active_at"]),
        "parent_session_id": row["parent_session_id"],
        "archived": bool(row["archived"]),
    }


def request_dumps_dir() -> Path:
    return default_hermes_home() / "profiles" / "local" / "sessions"


def request_dump_paths(session_id: str | None = None) -> list[Path]:
    directory = request_dumps_dir()
    if not directory.exists():
        return []
    pattern = f"request_dump_{session_id}_*.json" if session_id else "request_dump_*.json"
    return sorted(directory.glob(pattern), key=lambda path: path.stat().st_mtime, reverse=True)


def load_request_dump(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def request_body_from_dump(dump: dict[str, Any]) -> dict[str, Any]:
    body = (dump.get("request") or {}).get("body") or {}
    if isinstance(body, str):
        parsed = decode_json(body)
        return parsed if isinstance(parsed, dict) else {}
    return body if isinstance(body, dict) else {}


def dump_to_session(dump: dict[str, Any], path: Path) -> dict[str, Any]:
    body = request_body_from_dump(dump)
    inputs = body.get("input") if isinstance(body.get("input"), list) else []
    first_user = next((item for item in inputs if item.get("role") == "user"), None)
    title = text_from_content(first_user.get("content")) if first_user else None
    return {
        "id": dump.get("session_id") or path.stem,
        "source": "request_dump",
        "title": (title[:120] if title else "Hermes request dump"),
        "model": body.get("model"),
        "cwd": None,
        "message_count": len(inputs),
        "tool_call_count": len([item for item in inputs if "call" in str(item.get("type"))]),
        "started_at": None,
        "ended_at": dump.get("timestamp"),
        "last_active_at": dump.get("timestamp"),
        "parent_session_id": None,
        "archived": False,
        "dump_path": str(path),
        "dump_reason": dump.get("reason"),
        "dump_error": (dump.get("error") or {}).get("message"),
    }


def fetch_dump_sessions(limit: int = 20, search: str | None = None) -> list[dict[str, Any]]:
    limit = clamp_positive(limit, 20, 200)
    needle = search.lower() if search else None
    sessions: list[dict[str, Any]] = []
    seen: set[str] = set()

    for path in request_dump_paths():
        dump = load_request_dump(path)
        if not dump:
            continue
        session = dump_to_session(dump, path)
        session_id = str(session["id"])
        if session_id in seen:
            continue
        haystack = "\n".join(
            [
                session_id,
                str(session.get("title") or ""),
                str(session.get("model") or ""),
                str(path),
            ]
        ).lower()
        if needle and needle not in haystack:
            body = request_body_from_dump(dump)
            haystack += "\n" + text_from_content(body.get("input")).lower()
            if needle not in haystack:
                continue
        seen.add(session_id)
        sessions.append(session)
        if len(sessions) >= limit:
            break

    return sessions


def fetch_dump_session(session_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    for path in request_dump_paths(session_id):
        dump = load_request_dump(path)
        if dump:
            return dump_to_session(dump, path), dump
    return None


def fetch_dump_messages(
    dump: dict[str, Any],
    limit: int = DEFAULT_MESSAGE_LIMIT,
    include_tools: bool = True,
) -> list[dict[str, Any]]:
    body = request_body_from_dump(dump)
    inputs = body.get("input") if isinstance(body.get("input"), list) else []
    messages: list[dict[str, Any]] = []

    for index, item in enumerate(inputs[: clamp_positive(limit, DEFAULT_MESSAGE_LIMIT, 2_000)]):
        role = item.get("role")
        item_type = item.get("type")
        content = ""
        tool_name = None
        tool_call_id = item.get("call_id")

        if role in {"user", "assistant", "system"}:
            content = text_from_content(item.get("content"))
        elif include_tools and item_type == "function_call":
            role = "tool"
            tool_name = item.get("name")
            content = "Tool call"
            if tool_name:
                content += f": {tool_name}"
            if item.get("arguments"):
                content += f"\nArguments: {item['arguments']}"
        elif include_tools and item_type == "function_call_output":
            role = "tool"
            content = text_from_content(item.get("output"))
        else:
            continue

        messages.append(
            {
                "id": item.get("id") or f"dump-{index}",
                "role": role,
                "content": content,
                "tool_name": tool_name,
                "tool_call_id": tool_call_id,
                "tool_calls": None,
                "timestamp": None,
                "token_count": None,
                "finish_reason": item.get("status"),
                "reasoning": "",
            }
        )

    return messages


def fetch_sessions(limit: int = 20, search: str | None = None) -> list[dict[str, Any]]:
    limit = clamp_positive(limit, 20, 200)
    params: list[Any] = []
    where = ["COALESCE(s.archived, 0) = 0"]

    if search:
        needle = f"%{search}%"
        where.append("(s.id LIKE ? OR s.title LIKE ? OR s.cwd LIKE ? OR s.model LIKE ?)")
        params.extend([needle, needle, needle, needle])

    params.append(limit)
    sql = f"""
        SELECT
            s.id,
            s.source,
            s.title,
            s.model,
            s.cwd,
            s.message_count,
            s.tool_call_count,
            s.started_at,
            s.ended_at,
            COALESCE(MAX(m.timestamp), s.ended_at, s.started_at) AS last_active_at,
            s.parent_session_id,
            s.archived
        FROM sessions s
        LEFT JOIN messages m ON m.session_id = s.id AND COALESCE(m.active, 1) = 1
        WHERE {" AND ".join(where)}
        GROUP BY s.id
        ORDER BY last_active_at DESC
        LIMIT ?
    """
    with connect_readonly() as conn:
        return [row_to_session(row) for row in conn.execute(sql, params)]


def fetch_session(session_id: str) -> dict[str, Any] | None:
    sql = """
        SELECT
            s.id,
            s.source,
            s.title,
            s.model,
            s.cwd,
            s.message_count,
            s.tool_call_count,
            s.started_at,
            s.ended_at,
            COALESCE(MAX(m.timestamp), s.ended_at, s.started_at) AS last_active_at,
            s.parent_session_id,
            s.archived
        FROM sessions s
        LEFT JOIN messages m ON m.session_id = s.id AND COALESCE(m.active, 1) = 1
        WHERE s.id = ?
        GROUP BY s.id
    """
    with connect_readonly() as conn:
        row = conn.execute(sql, (session_id,)).fetchone()
        return row_to_session(row) if row else None


def fetch_messages(
    session_id: str,
    limit: int = DEFAULT_MESSAGE_LIMIT,
    include_tools: bool = True,
) -> list[dict[str, Any]]:
    limit = clamp_positive(limit, DEFAULT_MESSAGE_LIMIT, 2_000)
    where = ["session_id = ?", "COALESCE(active, 1) = 1"]
    params: list[Any] = [session_id]
    if not include_tools:
        where.append("role != 'tool'")

    params.append(limit)
    sql = f"""
        SELECT
            id,
            role,
            content,
            tool_name,
            tool_call_id,
            tool_calls,
            timestamp,
            token_count,
            finish_reason,
            reasoning,
            reasoning_content,
            codex_message_items,
            codex_reasoning_items
        FROM messages
        WHERE {" AND ".join(where)}
        ORDER BY timestamp ASC, id ASC
        LIMIT ?
    """
    with connect_readonly() as conn:
        rows = conn.execute(sql, params).fetchall()

    messages: list[dict[str, Any]] = []
    for row in rows:
        content = text_from_content(row["content"]) or text_from_content(row["codex_message_items"])
        reasoning = text_from_content(row["reasoning_content"] or row["reasoning"] or row["codex_reasoning_items"])
        messages.append(
            {
                "id": row["id"],
                "role": row["role"],
                "content": content,
                "tool_name": row["tool_name"],
                "tool_call_id": row["tool_call_id"],
                "tool_calls": decode_json(row["tool_calls"]) or row["tool_calls"],
                "timestamp": unix_to_iso(row["timestamp"]),
                "token_count": row["token_count"],
                "finish_reason": row["finish_reason"],
                "reasoning": reasoning,
            }
        )
    return messages


def render_context_markdown(
    session: dict[str, Any],
    messages: list[dict[str, Any]],
    include_reasoning: bool = False,
    include_empty: bool = False,
) -> str:
    lines = [
        f"# Hermes conversation: {session.get('title') or session['id']}",
        "",
        f"- id: `{session['id']}`",
        f"- source: `{session.get('source')}`",
        f"- model: `{session.get('model')}`",
        f"- cwd: `{session.get('cwd')}`",
        f"- started_at: `{session.get('started_at')}`",
        f"- last_active_at: `{session.get('last_active_at')}`",
        f"- messages_exported: `{len(messages)}`",
        "",
        "## Messages",
        "",
    ]

    for message in messages:
        content = (message.get("content") or "").strip()
        reasoning = (message.get("reasoning") or "").strip()
        if not content and not reasoning and not include_empty:
            continue

        role = message.get("role") or "unknown"
        ts = message.get("timestamp") or ""
        label = f"### {role}"
        if message.get("tool_name"):
            label += f" ({message['tool_name']})"
        lines.extend([label, ""])
        if ts:
            lines.extend([f"`{ts}`", ""])
        if content:
            lines.extend([content, ""])
        if include_reasoning and reasoning:
            lines.extend(["#### Reasoning", "", reasoning, ""])

    return "\n".join(lines).strip() + "\n"


mcp = FastMCP(
    "hermes-context",
    instructions=(
        "Read-only MCP server for local Hermes Desktop sessions. "
        "Use list_hermes_conversations to find a session, then "
        "get_hermes_conversation_context to import its context."
    ),
)


@mcp.tool()
def list_hermes_conversations(limit: int = 20, search: str | None = None) -> str:
    """List recent local Hermes conversations from state.db and request dumps."""
    limit = clamp_positive(limit, 20, 200)
    conversations = fetch_sessions(limit=limit, search=search)
    seen = {conversation["id"] for conversation in conversations}
    for dump_session in fetch_dump_sessions(limit=limit, search=search):
        if dump_session["id"] not in seen:
            conversations.append(dump_session)
            seen.add(dump_session["id"])
    conversations = sorted(
        conversations,
        key=lambda item: item.get("last_active_at") or item.get("ended_at") or "",
        reverse=True,
    )[:limit]
    return json.dumps(
        {
            "hermes_home": str(default_hermes_home()),
            "count": len(conversations),
            "conversations": conversations,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def search_hermes_conversations(query: str, limit: int = 20) -> str:
    """Search local Hermes conversations by id, title, cwd, model, message text, or request dumps."""
    limit = clamp_positive(limit, 20, 100)
    needle = f"%{query}%"
    sql = """
        SELECT DISTINCT
            s.id,
            s.source,
            s.title,
            s.model,
            s.cwd,
            s.message_count,
            s.tool_call_count,
            s.started_at,
            s.ended_at,
            COALESCE(MAX(m.timestamp), s.ended_at, s.started_at) AS last_active_at,
            s.parent_session_id,
            s.archived
        FROM sessions s
        LEFT JOIN messages m ON m.session_id = s.id AND COALESCE(m.active, 1) = 1
        WHERE
            COALESCE(s.archived, 0) = 0
            AND (
                s.id LIKE ?
                OR s.title LIKE ?
                OR s.cwd LIKE ?
                OR s.model LIKE ?
                OR m.content LIKE ?
            )
        GROUP BY s.id
        ORDER BY last_active_at DESC
        LIMIT ?
    """
    with connect_readonly() as conn:
        sessions = [
            row_to_session(row)
            for row in conn.execute(sql, (needle, needle, needle, needle, needle, limit))
        ]
    seen = {session["id"] for session in sessions}
    for dump_session in fetch_dump_sessions(limit=limit, search=query):
        if dump_session["id"] not in seen:
            sessions.append(dump_session)
            seen.add(dump_session["id"])
    sessions = sorted(
        sessions,
        key=lambda item: item.get("last_active_at") or item.get("ended_at") or "",
        reverse=True,
    )[:limit]
    return json.dumps({"query": query, "count": len(sessions), "conversations": sessions}, ensure_ascii=False, indent=2)


@mcp.tool()
def get_hermes_conversation_context(
    session_id: str,
    max_messages: int = DEFAULT_MESSAGE_LIMIT,
    max_chars: int = DEFAULT_MAX_CHARS,
    include_tools: bool = True,
    include_reasoning: bool = False,
    format: str = "markdown",
) -> str:
    """Return the context of one local Hermes conversation by session id."""
    session = fetch_session(session_id)
    if session is None:
        dump_result = fetch_dump_session(session_id)
        if dump_result is None:
            return json.dumps({"error": f"No Hermes session found for id: {session_id}"}, ensure_ascii=False)
        session, dump = dump_result
        messages = fetch_dump_messages(dump, limit=max_messages, include_tools=include_tools)
    else:
        messages = fetch_messages(session_id, limit=max_messages, include_tools=include_tools)
    if format.lower() == "json":
        payload = {"session": session, "messages": messages}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        text = render_context_markdown(
            session,
            messages,
            include_reasoning=include_reasoning,
        )

    max_chars = clamp_positive(max_chars, DEFAULT_MAX_CHARS, 1_000_000)
    truncated, was_truncated = truncate_text(text, max_chars)
    if was_truncated and format.lower() == "json":
        return json.dumps(
            {
                "session": session,
                "truncated": True,
                "max_chars": max_chars,
                "content": truncated,
            },
            ensure_ascii=False,
            indent=2,
        )
    return truncated


@mcp.tool()
def get_latest_hermes_conversation_context(
    max_messages: int = DEFAULT_MESSAGE_LIMIT,
    max_chars: int = DEFAULT_MAX_CHARS,
    include_tools: bool = True,
    include_reasoning: bool = False,
) -> str:
    """Return context for the most recently active local Hermes conversation."""
    sessions = fetch_sessions(limit=1) + fetch_dump_sessions(limit=1)
    sessions = sorted(
        sessions,
        key=lambda item: item.get("last_active_at") or item.get("ended_at") or "",
        reverse=True,
    )[:1]
    if not sessions:
        return json.dumps({"error": "No local Hermes conversations found"}, ensure_ascii=False)
    return get_hermes_conversation_context(
        session_id=sessions[0]["id"],
        max_messages=max_messages,
        max_chars=max_chars,
        include_tools=include_tools,
        include_reasoning=include_reasoning,
        format="markdown",
    )


def smoke_test() -> None:
    sessions = fetch_sessions(limit=5)
    print(json.dumps({"hermes_home": str(default_hermes_home()), "sessions": sessions}, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only MCP server for local Hermes conversation context.")
    parser.add_argument("--smoke-test", action="store_true", help="Verify local Hermes state.db can be read, then exit.")
    args = parser.parse_args()

    if args.smoke_test:
        smoke_test()
        return

    mcp.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"hermes-context-mcp error: {exc}", file=sys.stderr)
        raise
