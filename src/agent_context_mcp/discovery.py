"""Read-only local harness discovery. Never returns secret values or writes config."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

HOME = Path.home()
LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", HOME / ".local"))

HARNESS_PATHS: dict[str, dict[str, list[Path]]] = {
    "Hermes": {
        "roots": [LOCAL_APP_DATA / "hermes"],
        "skills": [LOCAL_APP_DATA / "hermes" / "profiles"],
        "mcp": [LOCAL_APP_DATA / "hermes" / "profiles"],
    },
    "Codex": {
        "roots": [HOME / ".codex"],
        "skills": [],
        "mcp": [HOME / ".codex" / "config.toml"],
    },
    "Claude Code": {
        "roots": [HOME / ".claude"],
        "skills": [HOME / ".claude" / "skills"],
        "mcp": [HOME / ".claude.json", HOME / ".claude" / "mcp.json"],
    },
    "OpenCode": {
        "roots": [HOME / ".config" / "opencode"],
        "skills": [HOME / ".config" / "opencode" / "skills"],
        "mcp": [HOME / ".config" / "opencode" / "opencode.json", HOME / ".config" / "opencode" / "mcp.json"],
    },
    "Gemini": {
        "roots": [HOME / ".gemini"],
        "skills": [HOME / ".gemini" / "skills"],
        "mcp": [HOME / ".gemini" / "antigravity" / "mcp_config.json"],
    },
    "Cursor": {
        "roots": [HOME / ".cursor"],
        "skills": [],
        "mcp": [HOME / ".cursor" / "mcp.json", HOME / ".cursor" / "mcp_config.json"],
    },
}

RUNTIMES = {
    "Claude Code CLI": "claude",
    "Codex CLI": "codex",
    "Hermes CLI": "hermes",
    "OpenCode CLI": "opencode",
    "Gemini CLI": "gemini",
}


def _clamp(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[: max_chars - 48] + "\n\n… output truncated …"


def _redact_value(_: Any) -> str:
    return "[REDACTED_SECRET]"


def _safe_config(path: Path) -> Any:
    try:
        if path.suffix == ".toml" and tomllib:
            return tomllib.loads(path.read_text(encoding="utf-8"))
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _server_names(config: Any) -> list[str]:
    if not isinstance(config, dict):
        return []
    for key in ("mcpServers", "mcp_servers", "mcp"):
        value = config.get(key)
        if isinstance(value, dict):
            return sorted(str(name) for name in value)
    return []


def detect_harnesses(max_chars: int = 50000) -> str:
    lines = ["# Local AI harnesses", "", "> Read-only detection. Paths are local and are never uploaded.", ""]
    for name, locations in HARNESS_PATHS.items():
        root_exists = any(path.exists() for path in locations["roots"])
        skill_dirs = [str(path) for path in locations["skills"] if path.exists()]
        lines.extend([f"## {name}", f"- detected: {'yes' if root_exists else 'no'}", f"- skill directories: {', '.join(skill_dirs) if skill_dirs else 'none detected'}", ""])
    return _clamp("\n".join(lines), max_chars)


def detect_mcps(max_chars: int = 50000) -> str:
    lines = ["# MCP configuration discovery", "", "> Credentials are never returned; only server names and config file paths are shown.", ""]
    for harness, locations in HARNESS_PATHS.items():
        found = False
        for path in locations["mcp"]:
            if not path.is_file():
                continue
            found = True
            names = _server_names(_safe_config(path))
            lines.append(f"## {harness}")
            lines.append(f"- config: `{path}`")
            lines.append(f"- servers: {', '.join(names) if names else 'none detected'}")
            lines.append("")
        if not found:
            lines.extend([f"## {harness}", "- config: none detected", ""])
    return _clamp("\n".join(lines), max_chars)


def detect_runtimes(include_missing: bool = False, max_chars: int = 50000) -> str:
    lines = ["# Local AI runtimes", "", "> CLI discovery uses PATH only; desktop applications are never launched for detection.", ""]
    for name, executable in RUNTIMES.items():
        resolved = shutil.which(executable)
        if resolved or include_missing:
            lines.append(f"- {name}: `{resolved}`" if resolved else f"- {name}: not found")
    return _clamp("\n".join(lines), max_chars)


def propose_skill_installs(target_harness: str = "", skill_names: str = "", include_installed: bool = False, max_chars: int = 50000) -> str:
    target = target_harness or "a selected harness"
    requested = skill_names or "all requested skills"
    text = f"# Skill installation proposal\n\n- target: {target}\n- requested: {requested}\n- include installed: {include_installed}\n\nThis is a dry-run only. Review source, destination, license and conflicts before copying files. No files were changed."
    return _clamp(text, max_chars)


def propose_mcp_installs(target_harness: str = "", mcp_names: str = "", source_harness: str = "", include_installed: bool = False, max_chars: int = 50000) -> str:
    target = target_harness or "a selected harness"
    requested = mcp_names or "all requested MCP servers"
    origin = source_harness or "detected configuration"
    text = f"# MCP installation proposal\n\n- source: {origin}\n- target: {target}\n- requested: {requested}\n- include installed: {include_installed}\n\nThis is a sanitized dry-run only. Credentials, auth headers and environment values are never copied or returned. No configuration was changed."
    return _clamp(text, max_chars)
