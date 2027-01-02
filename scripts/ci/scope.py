import ast
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from scripts.ci.tests import NIX_MARKER


@dataclass(frozen=True)
class Scope:
    mode: str
    reason: str
    paths: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    test_modules: tuple[str, ...] = ()

    def report(self) -> dict[str, object]:
        return asdict(self)


_DOCUMENTATION = {
    "README.md",
    "HARDWARE.md",
    "AGENT_MAP.md",
    "AGENTS.md",
    "CLAUDE.md",
}

# Validation infrastructure: any change here can weaken every other lane,
# so it always forces the full gate.
_FULL_PREFIXES = ("scripts/checks/", ".woodpecker/", "config/ci/")
_FULL_PATHS = {"flake/flake.nix", "flake/flake.lock", "flake.lock", "justfile"}
# The scripts/ci modules that select, run or report validation, or generate
# and gate pipelines, with everything they import (a test keeps this closed).
# The other scripts/ci modules are deploy and release helpers, covered by the
# Python lane like the rest of scripts/; its shell scripts (cache, mirror,
# publication) run only in the full gate.
_GATE_MODULES = {
    "__init__.py",
    "applications.py",
    "build_users.py",
    "container_release.py",
    "deployment_risk.py",
    "deployment_source.py",
    "development_projects.py",
    "dotnet_release.py",
    "node_release.py",
    "offline.py",
    "oplock.py",
    "operation.py",
    "policy.py",
    "run.py",
    "scope.py",
    "state.py",
    "tests.py",
    "timings_report.py",
    "validate.py",
}


def _gate_path(path: PurePosixPath) -> bool:
    if path.parts[:2] != ("scripts", "ci"):
        return False
    return len(path.parts) != 3 or path.suffix != ".py" or path.name in _GATE_MODULES


# Deterministic report order for scoped checks, mirroring all.sh.
_CHECK_ORDER = (
    "agent",
    "python",
    "tests",
    "registry",
    "nix",
    "flake",
    "gitops",
    "tofu",
    "home-assistant",
    "docs",
)

# The checks a changed path needs besides the unit tests that read or import
# it; the first matching prefix wins. "docs" (links and whitespace) stands
# for paths no other lane reads.
_LANES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("scripts/registry/", ("python", "registry")),
    ("scripts/home_assistant/", ("python", "home-assistant")),
    ("hooks/", ("agent",)),
    (".claude/settings.json", ("agent",)),
    (".codex/", ("agent",)),
    (".cursor/", ("agent",)),
    (".mcp.json", ("agent",)),
    ("opencode.json", ("agent",)),
    (".opencode/", ("agent",)),
    ("gitops/", ("gitops",)),
    ("schemas/", ("gitops",)),
    ("home-assistant/", ("home-assistant",)),
    ("tofu/", ("tofu",)),
    ("registry/", ("registry",)),
    ("inventory/", ("flake", "tofu")),
    ("skills/", ("docs",)),
    (".agents/skills/", ("docs",)),
    (".claude/skills/", ("docs",)),
    ("services/", ("docs",)),
    ("config/", ("docs",)),
    ("scripts/", ("docs",)),
    ("renovate.json", ("docs",)),
)

# Python mounted into workloads from gitops/ (directories, or an exact
# file for an extensionless script) that scripts/checks/python.sh
# lints and type-checks.
_PYTHON_GITOPS_PREFIXES = (
    "gitops/observability/network-monitor/",
    "gitops/media/spotify-sync/",
    "gitops/automation/forgejo-dashboard/",
    "gitops/automation/renovate-reviewer/",
    "gitops/media/arr-queue-hygiene/",
    "gitops/media/arr-secret-sync/",
    "gitops/media/beets/",
    "gitops/media/jellyfin-backup/",
    "gitops/media/navidrome-lookup/",
    "gitops/media/soularr/",
    "gitops/voice/exporter/",
    "gitops/voice/satellite/",
    # An extensionless Python script, routed by its exact path.
    "gitops/media/lidarr-extended/10-render-extended-conf",
)


_RELEASE_RECORDS = frozenset({"registry/images.lock.json"})


def _test_module(name: str) -> str:
    return "tests." + PurePosixPath(name).stem


_STRING = re.compile(r"\"([^\"\n]+)\"|'([^'\n]+)'")
# `ROOT / "flake" / "hosts" / "homelab-05"` names one path in parts.
_JOINED = re.compile(r"([\"'])([^\"'\n]+)\1\s*/\s*([\"'])([^\"'\n]+)\3")


def _path_literals(source: str) -> set[str]:
    """Repository-relative path strings a test source names, joined parts included."""
    previous = None
    while previous != source:
        previous = source
        source = _JOINED.sub(lambda m: f'"{m[2]}/{m[4]}"', source)
    found = set()
    for double, single in _STRING.findall(source):
        literal = (double or single).strip().removeprefix("./").rstrip("/")
        if "/" in literal and " " not in literal:
            found.add(literal)
    return found


# A test that names one of these component directories reads all of it.
_COMPONENT_PREFIXES = ("services/", "skills/", "scripts/")
_IMPORT_ROOTS = ("scripts", "opnsense_reconciler", "tests")


def _module_name(path: PurePosixPath) -> str:
    parts = path.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


_IMPORT = re.compile(
    r"^[ \t]*(?:from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n]+)"
    r"|import[ \t]+([^\n]+))",
    re.MULTILINE,
)


def _imports(source: str, module: str, package: bool) -> set[str]:
    """Dotted names a module imports, relative imports resolved."""
    names: set[str] = set()
    for dots, base, imported, plain in _IMPORT.findall(source):
        if plain:
            names.update(item.split()[0] for item in plain.split(",") if item.split())
            continue
        if dots:
            parents = module.split(".")
            parents = parents[: len(parents) - len(dots) + package]
            base = ".".join([*parents, *filter(None, [base])])
        names.add(base)
        listed = re.sub(r"#.*", "", imported).strip("()")
        names.update(
            f"{base}.{item.split()[0]}" for item in listed.split(",") if item.split()
        )
    return names


_SCANS = {"glob", "rglob", "iterdir"}


def _repository_root(node: ast.expr) -> bool:
    """`Path(__file__).resolve().parents[1]` or `.parent.parent`."""
    text = ast.unparse(node).replace(" ", "").removeprefix("pathlib.")
    return text.startswith("Path(__file__)") and text.endswith(
        (".parents[1]", ".parent.parent")
    )


def _strings(node: ast.expr) -> set[str] | None:
    """The values of a literal string tuple, list or set."""
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return None
    values = {
        item.value
        for item in node.elts
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    }
    return values if len(values) == len(node.elts) else None


# A directory part no literal names: the scan may reach anywhere below.
_UNKNOWN = "\0"


def _scanned_patterns(source: str) -> set[str]:
    """Repository glob patterns a test scans, like "gitops/**/*.yaml".

    Scans of a directory read every file under it, but name none of them,
    so `_path_literals` cannot see them: #2008 added two namespaces under
    gitops/ and skipped the test that classifies every namespace. A scan
    whose directory is only partly known reads from the deepest known part.
    """
    if not any(f".{scan}(" in source for scan in _SCANS):
        return set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.For, ast.comprehension, ast.Call))
    ]
    # Flow-insensitive: a name bound to repository paths keeps them, and a
    # loop over a literal string collection binds each of its values.
    paths: dict[str, set[str]] = {}
    strings: dict[str, set[str]] = {}

    def resolve(node: ast.expr) -> set[str] | None:
        if _repository_root(node):
            return {""}
        if isinstance(node, ast.Name):
            return paths.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = resolve(node.left)
            if left is None:
                return None
            right = node.right
            if isinstance(right, ast.Constant) and isinstance(right.value, str):
                parts: set[str] = {right.value}
            elif isinstance(right, ast.Name) and right.id in strings:
                parts = strings[right.id]
            else:
                parts = {_UNKNOWN}
            return {
                base if _UNKNOWN in base else str(PurePosixPath(base or ".", part))
                for base in left
                for part in parts
            }
        return None

    for _ in range(3):
        for node in nodes:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name):
                    if (resolved := resolve(node.value)) is not None:
                        paths[target.id] = resolved
                    elif (values := _strings(node.value)) is not None:
                        strings[target.id] = values
            elif isinstance(node, (ast.For, ast.comprehension)) and isinstance(
                node.target, ast.Name
            ):
                collection = node.iter
                if isinstance(collection, ast.Name) and collection.id in strings:
                    strings[node.target.id] = strings[collection.id]
                elif (values := _strings(collection)) is not None:
                    strings[node.target.id] = values
    patterns = set()
    for node in nodes:
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _SCANS
        ):
            continue
        for directory in resolve(node.func.value) or ():
            directory = directory.removeprefix("./")
            if _UNKNOWN in directory:
                directory, pattern = directory.partition(_UNKNOWN)[0], "**"
            elif node.func.attr == "iterdir":
                pattern = "**"
            elif node.args and isinstance(node.args[0], ast.Constant):
                pattern = str(node.args[0].value)
                if node.func.attr == "rglob":
                    pattern = "**/" + pattern
            else:
                pattern = "**"
            directory = directory.strip("/").removeprefix(".")
            patterns.add(f"{directory}/{pattern}" if directory else pattern)
    return patterns


def _reads(path: str, literals: set[str]) -> bool:
    """Whether a module naming these paths reads the changed one.

    It reads a path it names exactly, and every file of a directory it names
    that is at least three levels deep (FACE_DIR = ROOT / "home-assistant" /
    "www" / "jarvis") or one component (services/bus-display); a shallower
    directory like gitops/media would select most of the suite.
    """
    return any(
        literal == path
        or (
            path.startswith(literal + "/")
            and (literal.count("/") >= 2 or literal.startswith(_COMPONENT_PREFIXES))
        )
        for literal in literals
    )


def reading_tests(root: Path) -> Callable[[str], set[str]]:
    """Map a changed path to the unit test modules it can affect.

    Every repository Python module is a node. A change touches the module it
    edits, the modules that name its path, and the tests whose directory scans
    match it; the tests to run are the touched ones and those that import a
    touched module, directly or through others.
    """
    literals: dict[str, set[str]] = {}
    scans: dict[str, set[str]] = {}
    evaluating: set[str] = set()
    importers: dict[str, set[str]] = {}
    for directory in _IMPORT_ROOTS:
        for file in (root / directory).rglob("*.py"):
            module = _module_name(PurePosixPath(file.relative_to(root).as_posix()))
            source = file.read_text(errors="replace")
            literals[module] = _path_literals(source)
            if module.startswith("tests.test_"):
                scans[module] = _scanned_patterns(source)
                if NIX_MARKER.search(source):
                    evaluating.add(module)
            for name in _imports(source, module, file.name == "__init__.py"):
                importers.setdefault(name, set()).add(module)

    def readers(path: str) -> set[str]:
        changed = PurePosixPath(path)
        pending = [module for module, names in literals.items() if _reads(path, names)]
        pending += [
            module
            for module, patterns in scans.items()
            if any(changed.full_match(pattern) for pattern in patterns)
        ]
        if changed.suffix == ".py":
            pending.append(_module_name(changed))
        if changed.suffix == ".nix":
            # These evaluate the flake, which names none of its files.
            pending += evaluating
        seen: set[str] = set()
        while pending:
            module = pending.pop()
            if module not in seen:
                seen.add(module)
                pending += importers.get(module, ())
        return {module for module in seen if module in scans}

    return readers


_NIX_PATH = re.compile(r"(?<![\w.\"/])(\.{1,2}/[\w./@+-]*[\w@+-])")


def nix_readers(root: Path) -> dict[str, set[str]]:
    """Map each other file that a Nix file names to the Nix files naming it.

    Evaluation reads these (readFile, importJSON) or a check builds from them,
    so a change needs what its reader needs: #3465 changed a VM definition
    homelab-04 reads, ran no flake check and turned main red. A directory a
    Nix file names is left out; its contents have their own lanes.
    """
    readers: dict[str, set[str]] = {}
    visible = (d for d in root.iterdir() if d.is_dir() and d.name[0] != ".")
    for file in (file for directory in visible for file in directory.rglob("*.nix")):
        name = file.relative_to(root)
        for literal in _NIX_PATH.findall(file.read_text(errors="replace")):
            path = os.path.normpath(name.parent / literal)
            if not path.endswith(".nix") and not (root / path).is_dir():
                readers.setdefault(path, set()).add(name.as_posix())
    return readers


def _checks_for(name: str) -> tuple[str, ...] | None:
    """Checks for one changed path; None when only the full gate covers it."""
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or ".." in path.parts
        or name in _FULL_PATHS
        or name.startswith(_FULL_PREFIXES)
        or _gate_path(path)
    ):
        return None
    if path.suffix == ".md":
        return ("docs",)
    if path.suffix == ".nix":
        # Hosts evaluate alone; every other Nix file can reach several.
        if path.parts[:2] == ("flake", "hosts") and len(path.parts) >= 4:
            return (f"nix:{path.parts[2]}",)
        return ("flake", "tofu") if name.startswith("tofu/") else ("flake",)
    if name.startswith(_PYTHON_GITOPS_PREFIXES) and (
        path.suffix == ".py" or name in _PYTHON_GITOPS_PREFIXES
    ):
        return ("python", "gitops")
    if name.startswith("flake/modules/"):
        return ("python", "flake") if path.suffix == ".py" else ("flake",)
    for prefix, checks in _LANES:
        if name.startswith(prefix):
            python = path.suffix == ".py" and prefix == "scripts/"
            return ("python",) if python else checks
    if path.suffix == ".py" and name.startswith(("opnsense_reconciler/", "tests/test")):
        return ("python",)
    return None


def classify(
    paths: Sequence[str],
    readers: Callable[[str], set[str]] | None = None,
    nix: Mapping[str, set[str]] | None = None,
) -> Scope:
    """Choose the validation lanes for changed paths.

    A branch runs the checks its paths map to and, with `readers` (from
    `reading_tests`), the unit tests that read or import a changed file. With
    `nix` (from `nix_readers`), a file Nix reads also gets its reader's checks.
    """
    if not paths:
        return Scope("full", "no changed paths")
    if any(name.startswith("services/led-matrix/") for name in paths):
        others = [n for n in paths if not n.startswith("services/led-matrix/")]
        if all(_checks_for(name) == ("docs",) for name in others):
            return Scope(
                "matrix", "only matrix service and documentation", tuple(paths)
            )
        return Scope("full", "matrix and other application changes", tuple(paths))
    checks: set[str] = set()
    test_modules: set[str] = set()
    for name in paths:
        mapped = _checks_for(name)
        if mapped is None:
            return Scope("full", "unmapped or infrastructure path", tuple(paths))
        checks.update(mapped)
        for reader in (nix or {}).get(name, ()):
            # flake.nix itself maps to the full gate; its checks are the lane.
            checks.update(_checks_for(reader) or ("flake",))
        if readers is None and re.fullmatch(r"tests/test_\w+\.py", name):
            # With readers, a test module selects itself unless it was deleted.
            test_modules.add(_test_module(name))
        elif name in _RELEASE_RECORDS:
            # Service releases find their inventory and lock records by
            # exact ID; a regenerated inventory renamed them and broke
            # main twice (#570, 2026-11-11).
            test_modules.add("tests.test_service_release")
        if readers is not None:
            test_modules |= readers(name)
    if all(name in _DOCUMENTATION or name.startswith("docs/") for name in paths):
        if checks == {"docs"}:
            return Scope("documentation", "only documentation", tuple(paths))
    if test_modules and "python" not in checks:
        checks.add("tests")
    ordered = tuple(
        sorted(checks, key=lambda c: (_CHECK_ORDER.index(c.partition(":")[0]), c))
    )
    return Scope(
        "scoped",
        "only narrowly mapped paths: " + ", ".join(ordered),
        tuple(paths),
        checks=ordered,
        test_modules=tuple(sorted(test_modules)),
    )


def _file_list(value: str | None) -> list[str] | None:
    if not value:
        return None
    try:
        files = json.loads(value)
    except ValueError:
        return None
    if isinstance(files, list) and all(isinstance(f, str) for f in files):
        return files
    return None


def _checked_out(root: Path, head: str) -> bool:
    try:
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root)
    except (OSError, subprocess.CalledProcessError):
        return False
    return actual.decode().strip() == head


def determine(root: Path, env: Mapping[str, str] | None = None) -> Scope:
    env = os.environ if env is None else env
    scope = _determine(root, env)
    source = env.get("CI_PIPELINE_SOURCE") or env.get("CI_PIPELINE_EVENT", "")
    # A pull request's CI_COMMIT_BRANCH is its target, so only a push counts.
    if source == "push" and env.get("CI_COMMIT_BRANCH") == "main":
        # Branches run only what their change needs; main runs everything, so
        # whatever that selection misses turns main red right after the merge.
        return Scope("full", "main validates the whole tree", scope.paths)
    return scope


def _determine(root: Path, env: Mapping[str, str]) -> Scope:
    source = env.get("CI_PIPELINE_SOURCE") or env.get("CI_PIPELINE_EVENT", "")
    if (
        source not in {"push", "merge_request_event", "pull_request"}
        or env.get("CI_COMMIT_TAG")
        or env.get("CI_FULL_VALIDATION") == "1"
    ):
        return Scope("full", "full validation requested by pipeline source or tag")
    if source in {"merge_request_event", "pull_request"}:
        base = env.get("CI_MERGE_BASE") or env.get("CI_MERGE_REQUEST_DIFF_BASE_SHA", "")
    else:
        base = env.get("CI_COMMIT_BEFORE_SHA") or env.get("CI_PREV_COMMIT_SHA", "")
    head = env.get("CI_COMMIT_SHA", "")
    # The CI policy diffs a branch push against its merge base with main,
    # which the shallow validation clone cannot do and which stays correct
    # for a new branch and for a branch updated from main.
    branch_files = _file_list(env.get("CI_SCOPE_FILES"))
    if (
        source == "push"
        and branch_files is not None
        and re.fullmatch(r"[0-9a-f]{40}", head)
        and _checked_out(root, head)
    ):
        return classify(branch_files, reading_tests(root), nix_readers(root))
    if any(
        not re.fullmatch(r"[0-9a-f]{40}", ref) or set(ref) == {"0"}
        for ref in (base, head)
    ):
        return Scope("full", "missing or invalid commit range")
    try:
        if not _checked_out(root, head):
            return Scope("full", "checkout does not match pipeline commit")
        pipeline_files = _file_list(env.get("CI_PIPELINE_FILES"))
        if pipeline_files is not None:
            return classify(pipeline_files, reading_tests(root), nix_readers(root))
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", base, head],
            cwd=root,
            check=True,
            capture_output=True,
        )
        changes = subprocess.check_output(
            ["git", "diff", "--name-only", "--no-renames", "-z", base, head, "--"],
            cwd=root,
        )
    except (OSError, subprocess.CalledProcessError):
        return Scope("full", "commit range unavailable or unrelated")
    return classify(
        [os.fsdecode(path) for path in changes.split(b"\0") if path],
        reading_tests(root),
        nix_readers(root),
    )
