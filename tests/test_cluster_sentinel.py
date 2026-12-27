import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "gitops/automation/cluster-sentinel/cluster-sentinel.sh"
)


def check_change_function() -> str:
    match = re.search(
        r"^check_change\(\) \{\n.*?^\}\n", SCRIPT.read_text(), re.M | re.S
    )
    assert match, "cluster-sentinel has no check_change function"
    return match.group(0)


class CheckChangeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        self.state.mkdir()
        self.notifications = Path(self.temp.name) / "notifications"
        self.notifications.touch()

    def run_check(self, status: str, message: str) -> list[str]:
        before = self.notifications.read_text()
        harness = f"""
set -eu
state_dir={self.state}
state_get() {{ cat "$state_dir/$1" 2>/dev/null || true; }}
state_set() {{ printf '%s' "$2" > "$state_dir/$1"; }}
notify() {{ printf '%s|%s\\n' "$1" "$2" >> {self.notifications}; }}
{check_change_function()}
check_change cronjobs "$1" "CronJob failure" "CronJobs recovered" "$2"
"""
        subprocess.run(["sh", "-c", harness, "sh", status, message], check=True)
        return self.notifications.read_text()[len(before) :].splitlines()

    def test_new_failure_alerts_while_check_is_already_bad(self) -> None:
        first = "immich/backup (backup-1): BackoffLimitExceeded"
        self.assertEqual(self.run_check("bad", first), ["CronJob failure|high"])
        self.assertEqual(
            self.run_check("bad", "immich/backup (backup-2): BackoffLimitExceeded"),
            [],
        )
        both = first + "\nmedia/sync (sync-9): DeadlineExceeded"
        self.assertEqual(self.run_check("bad", both), ["CronJob failure|high"])
        self.assertEqual(self.run_check("bad", both), [])

    def test_recovery_alerts_once_and_clears_items(self) -> None:
        self.run_check("bad", "a/b: Failed")
        self.assertEqual(self.run_check("ok", "fine"), ["CronJobs recovered|default"])
        self.assertEqual(self.run_check("ok", "fine"), [])
        self.assertEqual(self.run_check("bad", "a/b: Failed"), ["CronJob failure|high"])

    def test_previously_latched_state_without_items_alerts_once(self) -> None:
        (self.state / "cronjobs").write_text("bad")
        self.assertEqual(self.run_check("bad", "a/b: Failed"), ["CronJob failure|high"])
        self.assertEqual(self.run_check("bad", "a/b: Failed"), [])


class RenovateVerdictTests(unittest.TestCase):
    """Renovate 44.256.1 aborted every run on a lscr.io 429 while each Job
    succeeded (2026-11-20); only its logged result showed it."""

    def verdict(self, runs: str) -> str:
        match = re.search(
            r"^renovate_verdict\(\) \{\n.*?^\}\n", SCRIPT.read_text(), re.M | re.S
        )
        assert match, "cluster-sentinel has no renovate_verdict function"
        return subprocess.run(
            [
                "sh",
                "-c",
                match.group(0) + 'printf "%s" "$1" | renovate_verdict',
                "sh",
                runs,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def test_two_aborted_runs_in_a_row_alert(self) -> None:
        out = self.verdict(
            "renovate-forgejo-1 done\n"
            "renovate-forgejo-2 external-host-error\n"
            "renovate-forgejo-3 external-host-error\n"
        )
        self.assertTrue(out.startswith("automation/renovate-forgejo: "))
        self.assertIn("external-host-error", out)

    def test_one_bad_run_a_clean_one_or_too_few_runs_do_not(self) -> None:
        for runs in (
            "a external-host-error\nb done\n",
            "a done\nb external-host-error\n",
            "a external-host-error\n",
            "",
        ):
            with self.subTest(runs=runs):
                self.assertEqual(self.verdict(runs), "")


@unittest.skipUnless(shutil.which("jq"), "jq is not installed")
class FailedQueryTests(unittest.TestCase):
    def test_failed_kubectl_keeps_state_and_fails_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "topic").write_text("topic")
            script = root / "sentinel.sh"
            script.write_text(
                SCRIPT.read_text().replace("/config/ntfy-topic", str(root / "topic"))
            )
            kubectl = root / "kubectl"
            kubectl.write_text(
                f"""#!/bin/sh
case "$*" in
  *"get configmap"*) echo '{{"data": {{"flux-resources": "bad"}}}}' ;;
  *patch*) echo "$*" >> {root}/patches ;;
  *) echo "the server is unavailable" >&2; exit 1 ;;
esac
"""
            )
            kubectl.chmod(0o755)
            curl = root / "curl"
            curl.write_text(f'#!/bin/sh\necho "$@" >> {root}/notices\n')
            curl.chmod(0o755)
            result = subprocess.run(
                ["sh", str(script)],
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "NTFY_TOKEN": "t",
                },
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("flux-resources query failed", result.stderr)
            notices = (root / "notices").read_text()
            self.assertNotIn("recovered", notices)
            self.assertNotIn("Flux", notices)
            patches = (root / "patches").read_text()
            self.assertNotIn("flux-resources", patches)


class StateConfigMapTests(unittest.TestCase):
    def test_flux_only_creates_runtime_state(self) -> None:
        # Regression (2026-11-19): a Flux re-apply dropped every key the
        # sentinel had patched into cluster-sentinel-state.
        state = SCRIPT.parents[1] / "state.yaml"
        maps = [doc for doc in yaml.safe_load_all(state.read_text()) if doc]
        self.assertTrue(maps)
        for document in maps:
            with self.subTest(document["metadata"]["name"]):
                self.assertEqual(
                    document["metadata"]["annotations"][
                        "kustomize.toolkit.fluxcd.io/ssa"
                    ],
                    "IfNotPresent",
                )


if __name__ == "__main__":
    unittest.main()
