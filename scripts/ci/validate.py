import argparse
import json
import os
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

from scripts.ci.scope import Scope, determine

MATRIX = (
    "env -u PYTHONPATH uv --directory services/led-matrix sync"
    " --frozen --no-dev --no-install-project"
    " && bash scripts/checks/led-matrix.sh"
)
DOCS = "python -m scripts.checks.docs && python scripts/checks/whitespace.py"

# What the LED matrix gate reads: the service, its check and its tools.
MATRIX_INPUTS = (
    "services/led-matrix/",
    "scripts/checks/led-matrix.sh",
    "scripts/ci/validate.py",
    "flake/flake.nix",
    "flake/flake.lock",
)


def matrix_inputs_changed(scope: Scope) -> bool:
    """Whether a full gate must run the matrix checks.

    A scope without paths (a schedule, a tag, an unknown range) always does.
    """
    return not scope.paths or any(
        path.startswith(MATRIX_INPUTS) for path in scope.paths
    )


# Unit test workers for a lane that runs the whole suite outside the Nix
# sandbox. The modules that evaluate the flake peak near 0.8 GB each, so four
# stay well inside the 8 GiB job container beside pyright.
UNIT_TEST_JOBS = "4"


class Lane(NamedTuple):
    name: str
    command: str
    env: dict[str, str] = {}


def lanes(scope: Scope) -> list[Lane]:
    """The checks a branch change needs; each is one shell command."""
    modules = " ".join(scope.test_modules)
    commands = {
        "agent": Lane("agent", "bash scripts/checks/agent-workflows.sh"),
        "python": Lane(
            "python",
            "bash scripts/checks/python.sh",
            {
                "CI_UNIT_TEST_JOBS": UNIT_TEST_JOBS,
                **({"CI_SCOPED_TEST_MODULES": modules} if modules else {}),
            },
        ),
        "tests": Lane(
            "tests",
            f"python -m scripts.ci.tests --jobs {UNIT_TEST_JOBS}"
            f" --output artifacts/ci/unit-tests.xml {modules}",
        ),
        "registry": Lane("registry", "bash scripts/checks/registry.sh"),
        # The unit suite this check repeats runs in the lanes above, scoped.
        "flake": Lane(
            "flake",
            "bash scripts/checks/flake.sh",
            {"CI_FLAKE_EXCLUDE": "repository-contract"},
        ),
        "gitops": Lane("gitops", "bash scripts/checks/gitops.sh"),
        "tofu": Lane(
            "tofu", "just provision-check-deps && bash scripts/checks/tofu.sh"
        ),
        "home-assistant": Lane(
            "home-assistant",
            "bash scripts/checks/home-assistant.sh",
            {"CHECK_FROM_ALL": "1"},
        ),
        "docs": Lane("docs", DOCS),
    }
    if scope.mode == "matrix":
        selected = [Lane("matrix", MATRIX), commands["docs"]]
    elif scope.mode == "documentation":
        selected = [commands["docs"]]
    else:
        hosts = [c[4:] for c in scope.checks if c.startswith("nix:")]
        selected = []
        for check in scope.checks:
            if not check.startswith("nix:"):
                selected.append(commands[check])
            elif hosts:
                selected.append(
                    Lane(
                        check if len(hosts) == 1 else "nix-hosts",
                        "bash scripts/checks/nix.sh " + shlex.join(hosts),
                    )
                )
                hosts = []
    if "flake" not in scope.checks and any(
        path.startswith(("flake/hosts/", "opnsense_reconciler/", "tofu/opnsense/"))
        for path in scope.paths
    ):
        selected.append(Lane("topology", "just topology"))
    return [*selected, Lane("secrets", "bash scripts/checks/secrets.sh")]


def run_lane(lane: Lane) -> tuple[int, str]:
    env = dict(os.environ)
    # Scoped lanes run their own tests; the full-gate partition flag would
    # otherwise shrink python.sh to the Nix-integration subset. An inherited
    # module scope (this code running inside another scoped lane) would shrink
    # a full suite.
    env.pop("CI_UNIT_TESTS_EXTERNAL", None)
    env.pop("CI_SCOPED_TEST_MODULES", None)
    result = subprocess.run(
        [sys.executable, "-m", "scripts.ci.run", f"check-{lane.name}", "--"]
        + ["bash", "-euo", "pipefail", "-c", lane.command],
        env={**env, **lane.env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    return result.returncode, result.stdout


def run_lanes(selected: list[Lane]) -> int:
    """Run every lane at once, printing each log when its lane finishes.

    Failed lanes print last, where a truncated log tail still shows them.
    """
    failed = []
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        futures = {pool.submit(run_lane, lane): lane for lane in selected}
        for future in as_completed(futures):
            code, output = future.result()
            if code:
                failed.append((futures[future].name, code, output))
            else:
                print(f"===== {futures[future].name} =====\n{output}", flush=True)
    for name, code, output in failed:
        print(f"===== {name} failed with exit {code} =====\n{output}", flush=True)
    return 1 if failed else 0


def full_gate(scope: Scope) -> int:
    # Only repository checks need the OpenTofu providers. The matrix has its
    # own uv environment and can start while those providers are installed.
    checks = [
        Lane(
            "repository",
            "just provision-check-deps && just check",
            {"CI_UNIT_TESTS_EXTERNAL": "1"},
        )
    ]
    if Path("services/led-matrix").is_dir() and matrix_inputs_changed(scope):
        checks.append(Lane("matrix", MATRIX))
    return run_lanes(checks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("gate", choices=("repository",))
    parser.add_argument("--full", action="store_true", help="force full gate")
    args = parser.parse_args(argv)
    if args.full:
        scope = Scope("full", "forced by --full flag")
    else:
        scope = determine(Path.cwd())
    directory = Path(f"artifacts/ci/{os.environ.get('CI_JOB_ID', 'local')}")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{args.gate}-scope.json").write_text(
        json.dumps(scope.report()) + "\n"
    )
    print(f"CI {args.gate}: {scope.mode} ({scope.reason})", flush=True)
    return full_gate(scope) if scope.mode == "full" else run_lanes(lanes(scope))


if __name__ == "__main__":
    raise SystemExit(main())
