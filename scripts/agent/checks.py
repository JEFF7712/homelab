from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.ci.scope import classify, nix_readers, reading_tests
from scripts.ci.validate import UNIT_TEST_JOBS, lanes

from .git_state import GitState, collect_git_state
from .redact import redact


@dataclass(frozen=True)
class SelectedCheck:
    name: str
    command: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CheckSelection:
    paths: tuple[str, ...]
    checks: tuple[SelectedCheck, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "paths": list(self.paths),
            "checks": [
                {
                    "name": item.name,
                    "command": list(item.command),
                    "reasons": list(item.reasons),
                }
                for item in self.checks
            ],
        }


# Unit test workers beside the other sessions sharing the agent VM's memory.
LOCAL_TEST_JOBS = "2"
# Every lane without the flake check builds or the full unit suite: both
# evaluate the whole fleet, which outgrows the shared agent workspace memory
# (evaluations were killed on 2026-11-10 and 2026-11-11). Main runs them.
FULL = (
    "env",
    "SKIP_FLAKE_CHECK=1",
    "CI_UNIT_TESTS_EXTERNAL=1",
    "bash",
    "scripts/checks/all.sh",
)
# Enough to act on without opening the evidence file.
FAILURE_LINES = 60
# Left to CI, which scans every push for secrets.
CI_ONLY = {"secrets", "topology"}


def select_checks(state: GitState) -> CheckSelection:
    """The lanes CI would run for the changed paths, sized for the agent VM."""
    paths = state.affected_paths
    if not paths:
        return CheckSelection(paths, ())
    scope = classify(paths, reading_tests(state.root), nix_readers(state.root))
    if scope.mode == "full":
        return CheckSelection(paths, (SelectedCheck("full", FULL, (scope.reason,)),))
    checks = []
    for lane in lanes(scope):
        if lane.name in CI_ONLY:
            continue
        command, env = lane.command, lane.env
        if lane.name == "flake":
            command, env = "bash scripts/checks/nix.sh all", {}
        command = command.replace(
            f"--jobs {UNIT_TEST_JOBS}", f"--jobs {LOCAL_TEST_JOBS}"
        )
        if "CI_UNIT_TEST_JOBS" in env:
            env = {**env, "CI_UNIT_TEST_JOBS": LOCAL_TEST_JOBS}
        assignments = [f"{key}={value}" for key, value in env.items()]
        checks.append(
            SelectedCheck(
                lane.name,
                ("env", *assignments, "bash", "-euo", "pipefail", "-c", command),
                (scope.reason,),
            )
        )
    return CheckSelection(paths, tuple(checks))


def render_check_changed_text(
    selection: CheckSelection, payload: dict[str, Any]
) -> str:
    lines = [f"{item.name}: {'; '.join(item.reasons)}" for item in selection.checks]
    for outcome in payload.get("results", []):
        lines.append(
            f"result {outcome['name']}: exit {outcome['exit_code']}, "
            f"evidence {outcome['evidence_path']}"
        )
        if outcome["exit_code"]:
            log = Path(outcome["evidence_path"]).read_text(encoding="utf-8")
            lines.extend(log.splitlines()[-FAILURE_LINES:])
    return "".join(f"{line}\n" for line in lines)


def run_selection(root: Path, selection: CheckSelection) -> dict[str, Any]:
    evidence_dir = root / ".agent-state" / "evidence" / "checks"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for item in selection.checks:
        before = collect_git_state(root)
        started_at = datetime.now(UTC).isoformat()
        result = subprocess.run(
            item.command, cwd=root, capture_output=True, text=True, check=False
        )
        after = collect_git_state(root)
        finished_at = datetime.now(UTC).isoformat()
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f"{item.name}-",
            suffix=".log",
            dir=evidence_dir,
            delete=False,
        ) as handle:
            handle.write(redact(result.stdout + result.stderr)[-65536:])
            evidence = Path(handle.name)
        outcome = {
            "name": item.name,
            "exit_code": result.returncode,
            "evidence_path": str(evidence),
            "started_at": started_at,
            "finished_at": finished_at,
            "current_fingerprint": after.fingerprint,
            "verification": {
                "command": redact(shlex.join(item.command)),
                "exit_code": result.returncode,
                "time": finished_at,
                "source_fingerprint": before.fingerprint,
                "evidence_path": str(evidence),
                "stale": before.fingerprint != after.fingerprint,
            },
        }
        report = evidence.with_suffix(".json")
        outcome["report_path"] = str(report)
        report.write_text(
            json.dumps(outcome, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        results.append(outcome)
        if result.returncode:
            break
    return {
        "selection": selection.to_dict(),
        "results": results,
        "status": "fail"
        if any(item["exit_code"] != 0 for item in results)
        else (
            "stale"
            if any(item["verification"]["stale"] for item in results)
            else "pass"
        ),
    }
