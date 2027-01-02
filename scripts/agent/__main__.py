from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .checks import render_check_changed_text, run_selection, select_checks
from .context import context_payload, render_context
from .doctor import run_doctor
from .git_state import GitBaseError, collect_git_state
from .redact import redact
from .status import status_payload


def add_json_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="emit structured JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    context = subparsers.add_parser("context", help="show local repository context")
    add_json_option(context)
    doctor = subparsers.add_parser("doctor", help="diagnose local workflow tooling")
    add_json_option(doctor)
    doctor.add_argument(
        "--live",
        action="store_true",
        help="also check Forgejo, Woodpecker, Kubernetes, SOPS, and SSH access",
    )

    check_changed = subparsers.add_parser(
        "check-changed", help="select checks for changed paths"
    )
    check_changed.add_argument("base", nargs="?")
    check_changed.add_argument("--select-only", action="store_true")
    add_json_option(check_changed)

    status = subparsers.add_parser("status", help="run read-only live diagnostics")
    status.add_argument("target", choices=("cluster", "network"))
    add_json_option(status)
    status.add_argument("--timeout", type=float, default=30.0)
    return parser


def _error_payload(command: str, error: BaseException) -> dict[str, object]:
    return {
        "schema_version": 1,
        "command": command,
        "status": "error",
        "error_type": type(error).__name__,
        "message": redact(str(error)),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.command == "context":
        try:
            payload = context_payload()
        except (RuntimeError, OSError) as error:
            if arguments.json:
                print(json.dumps(_error_payload("context", error), sort_keys=True))
            else:
                print(f"context: {redact(str(error))}", file=sys.stderr)
            return 2
        if arguments.json:
            print(json.dumps(payload, sort_keys=True))
        else:
            print(render_context(payload), end="")
        return 0

    if arguments.command == "check-changed":
        try:
            state = collect_git_state(base=arguments.base)
            selection = select_checks(state)
            payload = (
                selection.to_dict()
                if arguments.select_only
                else run_selection(state.root, selection)
            )
            if arguments.json:
                print(
                    json.dumps(
                        {"schema_version": 1, "command": "check-changed", **payload},
                        sort_keys=True,
                    )
                )
            else:
                print(render_check_changed_text(selection, payload), end="")
            return (
                1
                if isinstance(payload, dict)
                and payload.get("status") in {"fail", "stale"}
                else 0
            )
        except (GitBaseError, RuntimeError, OSError) as error:
            if arguments.json:
                print(
                    json.dumps(_error_payload("check-changed", error), sort_keys=True)
                )
            else:
                print(f"check-changed: {redact(str(error))}", file=sys.stderr)
            return 2

    if arguments.command == "doctor":
        payload = run_doctor(Path.cwd(), live=arguments.live)
        if arguments.json:
            print(json.dumps(payload, sort_keys=True))
        else:
            for item in payload["checks"]:
                print(f"{item['status']:11} {item['name']}: {item['detail']}")
                if item["remedy"]:
                    print(f"            remedy: {item['remedy']}")
        return 1 if payload["status"] == "fail" else 0

    if arguments.command == "status":
        payload = status_payload(
            Path.cwd(), arguments.target, total_timeout=arguments.timeout
        )
        if arguments.json:
            print(json.dumps(payload, sort_keys=True))
        else:
            print(f"Target: {payload['selected_targets']}")
            for probe in payload["probes"]:
                print(
                    f"{probe['status']}: {probe.get('name', 'probe')}: {probe['detail']}"
                )
        return 0 if payload["status"] == "pass" else 1

    raise AssertionError(f"unhandled command: {arguments.command}")


if __name__ == "__main__":
    raise SystemExit(main())
