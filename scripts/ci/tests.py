import argparse
import io
import json
import math
import multiprocessing
import os
import re
import sys
import time
import traceback
import unittest
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path


class ReportResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.cases: list[ET.Element] = []
        self.current: ET.Element | None = None
        self.started = 0.0

    def startTest(self, test) -> None:
        super().startTest(test)
        identity = test.id()
        classname, _, name = identity.rpartition(".")
        self.current = ET.Element("testcase", classname=classname, name=name)
        self.cases.append(self.current)
        self.started = time.monotonic()

    def stopTest(self, test) -> None:
        if self.current is not None:
            self.current.set("time", str(time.monotonic() - self.started))
        self.current = None
        super().stopTest(test)

    def record(self, kind: str, text: str, test) -> None:
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "?", text)
        case = self.current
        if case is None:
            classname, _, name = test.id().rpartition(".")
            case = ET.Element("testcase", classname=classname, name=name)
            self.cases.append(case)
        ET.SubElement(
            case, kind, message=text.splitlines()[-1] if text else kind
        ).text = text

    def addFailure(self, test, err) -> None:
        super().addFailure(test, err)
        self.record("failure", "".join(traceback.format_exception(*err)), test)

    def addError(self, test, err) -> None:
        super().addError(test, err)
        self.record("error", "".join(traceback.format_exception(*err)), test)

    def addSkip(self, test, reason) -> None:
        super().addSkip(test, reason)
        self.record("skipped", reason, test)

    def addExpectedFailure(self, test, err) -> None:
        super().addExpectedFailure(test, err)
        self.record("skipped", "expected failure", test)

    def addUnexpectedSuccess(self, test) -> None:
        super().addUnexpectedSuccess(test)
        self.record("failure", "unexpected success", test)

    def addSubTest(self, test, subtest, err) -> None:
        super().addSubTest(test, subtest, err)
        if err is not None:
            kind = "failure" if isinstance(err[1], test.failureException) else "error"
            self.record(kind, "".join(traceback.format_exception(*err)), test)


def write_report(cases: Iterable[ET.Element], output: Path) -> None:
    cases = list(cases)
    suite = ET.Element(
        "testsuite",
        name="repository",
        tests=str(len(cases)),
        failures=str(sum(case.find("failure") is not None for case in cases)),
        errors=str(sum(case.find("error") is not None for case in cases)),
        skipped=str(sum(case.find("skipped") is not None for case in cases)),
        time=str(sum(float(case.get("time", "0")) for case in cases)),
    )
    suite.extend(cases)
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suite).write(output, encoding="utf-8", xml_declaration=True)


# repository-contract runs the suite in the Nix sandbox, which has no `nix`
# binary, so modules that evaluate the flake gate on shutil.which("nix") and
# skip there. This marker selects them for the lane that has a real Nix.
NIX_MARKER = re.compile(r"""shutil\.which\(\s*["']nix["']\s*\)""")


def nix_integration(suite: unittest.TestSuite) -> unittest.TestSuite:
    """Keep the tests whose module needs a real `nix`, and import failures."""
    selected = unittest.TestSuite()
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            selected.addTest(nix_integration(test))
            continue
        module = sys.modules.get(type(test).__module__)
        source = getattr(module, "__file__", None)
        # A module that fails to import becomes a loader _FailedTest; keep
        # it so the failure is reported rather than silently deselected.
        if type(test).__module__ == "unittest.loader" or (
            source and NIX_MARKER.search(Path(source).read_text())
        ):
            selected.addTest(test)
    return selected


def exclude_module(suite: unittest.TestSuite, module: str) -> unittest.TestSuite:
    selected = unittest.TestSuite()
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            selected.addTest(exclude_module(test, module))
        elif type(test).__module__ != module:
            selected.addTest(test)
    return selected


# Module suites the forked workers run, by index. Workers inherit them from
# the parent, so each test module is imported once.
_PARTS: list[unittest.TestCase | unittest.TestSuite] = []


def _run_part(index: int) -> tuple[int, str, str, list[bytes], int, bool]:
    _module_name = _module(_PARTS[index])
    started = time.monotonic()
    stream = io.StringIO()
    result = ReportResult(unittest.runner._WritelnDecorator(stream), True, 2)
    result.startTestRun()
    try:
        _PARTS[index](result)
    finally:
        result.stopTestRun()
    log = stream.getvalue()
    # Tracebacks go to their own buffer so they print together at the end,
    # where a truncated build log tail still shows them.
    errors = io.StringIO()
    result.stream = unittest.runner._WritelnDecorator(errors)
    result.printErrors()
    cases = [ET.tostring(case) for case in result.cases]
    passed = result.wasSuccessful()
    log += f"CI module {_module_name} {time.monotonic() - started:.3f}s\n"
    return index, log, errors.getvalue(), cases, result.testsRun, passed


# Modules that take longest, started first: alphabetical order began the
# website verifier last, and one worker ran it for 50 s while the rest idled.
SLOW_MODULES = (
    "test_verifier_websites",
    "test_verifier_service",
    "test_music_studio",
    "test_offsite_backup",
    "test_host_log_shipping",
    "test_uptime_monitor",
    "test_cloudflare_ingress_parity",
    "test_nas_activation",
)


def _module(part: unittest.TestCase | unittest.TestSuite) -> str:
    while isinstance(part, unittest.TestSuite):
        part = next(iter(part))
    return type(part).__module__.removeprefix("tests.")


def start_order(parts: list[unittest.TestCase | unittest.TestSuite]) -> list[int]:
    """Part indexes with the slow modules first, otherwise as discovered."""
    estimates = {name: 1.0 for name in SLOW_MODULES}
    try:
        history = json.loads(os.environ.get("CI_MODULE_SECONDS", "{}"))
        if isinstance(history, dict):
            for name, seconds in history.items():
                if (
                    isinstance(seconds, (float, int))
                    and 0 < seconds < 10800
                    and math.isfinite(seconds)
                ):
                    estimates[name] = seconds
    except ValueError:
        pass
    return sorted(
        range(len(parts)), key=lambda index: -estimates.get(_module(parts[index]), 0)
    )


def run_parallel(suite: unittest.TestSuite, jobs: int) -> tuple[list[ET.Element], bool]:
    """Run each top-level (per-module) suite in a pool of forked workers.

    Modules are the unit of distribution, so module and class fixtures run
    as they do serially. Each module's log prints when it finishes; the
    report keeps discovery order.
    """
    _PARTS[:] = [part for part in suite if part.countTestCases()]
    started = time.perf_counter()
    reported: dict[int, list[bytes]] = {}
    errors: dict[int, str] = {}
    ran = 0
    success = True
    # Fork so workers reuse the parent's imported modules; flush first so
    # buffered parent output is not repeated by every worker.
    sys.stdout.flush()
    sys.stderr.flush()
    context = multiprocessing.get_context("fork")
    with ProcessPoolExecutor(max_workers=jobs, mp_context=context) as pool:
        futures = [pool.submit(_run_part, index) for index in start_order(_PARTS)]
        for future in as_completed(futures):
            index, log, failed, cases, count, passed = future.result()
            sys.stderr.write(log)
            sys.stderr.flush()
            reported[index] = cases
            errors[index] = failed
            ran += count
            success = success and passed
    elapsed = time.perf_counter() - started
    cases = [
        ET.fromstring(case) for index in sorted(reported) for case in reported[index]
    ]
    # Name failing tests on the summary's last lines: a build log tail cut
    # short of the tracebacks still shows them (pipeline #12524 did not).
    failing = "".join(
        f"  {case.get('classname')}.{case.get('name')}\n"
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    )
    sys.stderr.write(
        "".join(errors[index] for index in sorted(errors))
        + f"{'-' * 70}\nRan {ran} tests in {elapsed:.3f}s with {jobs} workers\n\n"
        + ("OK\n" if success else f"FAILED\n{failing}")
    )
    sys.stderr.flush()
    return cases, success


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", default="tests")
    parser.add_argument("--pattern", default="test*.py")
    parser.add_argument("--exclude-module")
    parser.add_argument(
        "--nix-integration",
        action="store_true",
        help='only modules that need a real nix (shutil.which("nix"))',
    )
    parser.add_argument(
        "--jobs", type=int, default=1, help="worker processes; 0 uses every CPU"
    )
    parser.add_argument("modules", nargs="*", help="run only these test modules")
    args = parser.parse_args(argv)
    loader = unittest.defaultTestLoader
    suite = (
        loader.loadTestsFromNames(args.modules)
        if args.modules
        else loader.discover(args.start, pattern=args.pattern)
    )
    if args.exclude_module:
        suite = exclude_module(suite, args.exclude_module)
    if args.nix_integration:
        suite = nix_integration(suite)
    jobs = args.jobs if args.jobs > 0 else len(os.sched_getaffinity(0))
    if jobs > 1:
        cases, success = run_parallel(suite, jobs)
    else:
        result = unittest.TextTestRunner(verbosity=2, resultclass=ReportResult).run(
            suite
        )
        assert isinstance(result, ReportResult)
        cases, success = result.cases, result.wasSuccessful()
    write_report(cases, args.output)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
