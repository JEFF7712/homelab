from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# The guard runs before every shell command and falls open after 3 s, so this
# module imports only what the guard needs; the other hooks import their own.


def record_receipt(root: Path, payload: dict[str, Any], phase: str) -> None:
    from datetime import UTC, datetime

    directory = root / ".agent-state" / "evidence" / "hook-integration"
    directory.mkdir(parents=True, exist_ok=True)
    identity = (
        re.sub(
            r"[^A-Za-z0-9._-]",
            "",
            str(payload.get("session_id", payload.get("conversation_id", "unknown"))),
        )[:64]
        or "unknown"
    )
    record = {
        "schema_version": 1,
        "timestamp": datetime.now(UTC).isoformat(),
        "client": os.environ.get("AGENT_HOOK_CLIENT", "unspecified"),
        "session_id": identity,
        "event": payload.get("hook_event_name", payload.get("event")),
        "phase": phase,
        "input_keys": sorted(payload),
        "tool_response_type": type(payload.get("tool_response")).__name__,
        "tool_name": payload.get("tool_name"),
    }
    with (directory / f"{identity}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def guard_response(payload: dict[str, Any]) -> dict[str, Any]:
    from .guard import assess, explain

    event = payload.get("hook_event_name", payload.get("event"))
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    command = command if command is not None else payload.get("command")
    verdict = assess(command) if isinstance(command, str) else None
    if event == "beforeShellExecution":
        if verdict is None:
            return {"permission": "allow"}
        message = explain(verdict)
        return {"permission": "deny", "user_message": message, "agent_message": message}
    if verdict is None:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": explain(verdict),
        }
    }


def record_guard(root: Path, payload: dict[str, Any], response: dict[str, Any]) -> None:
    decision = response.get("permission") or response.get("hookSpecificOutput", {}).get(
        "permissionDecision"
    )
    if decision != "deny":
        return
    from datetime import UTC, datetime

    from .redact import redact

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    command = command if command is not None else payload.get("command")
    identity = str(payload.get("session_id", payload.get("conversation_id", "unknown")))
    identity = re.sub(r"[^A-Za-z0-9._-]", "", identity)[:64] or "unknown"
    directory = root / ".agent-state" / "evidence" / "guard"
    directory.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": 1,
        "timestamp": datetime.now(UTC).isoformat(),
        "client": os.environ.get("AGENT_HOOK_CLIENT", "unspecified"),
        "command": redact(str(command))[:200],
    }
    with (directory / f"{identity}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True) + "\n")


def main() -> None:
    try:
        if sys.argv[1] == "guard":
            payload = json.load(sys.stdin)
            response = guard_response(payload) if isinstance(payload, dict) else {}
            print(json.dumps(response))
            if isinstance(payload, dict):
                try:
                    record_guard(Path.cwd(), payload, response)
                except OSError:
                    pass
        elif sys.argv[1] == "trace":
            payload = json.load(sys.stdin)
            if isinstance(payload, dict):
                record_receipt(Path.cwd(), payload, sys.argv[2])
    except (OSError, ValueError, TypeError, RuntimeError):
        return


if __name__ == "__main__":
    main()
