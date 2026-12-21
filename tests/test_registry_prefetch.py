from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from scripts.registry import prefetch
from scripts.registry.ordering import prefetched

DIGEST = "sha256:" + "a" * 64
REPOSITORY = "upstream/docker.io/library/busybox"
REFERENCE = f"registry.rupan.dev/{REPOSITORY}@{DIGEST}"


class PrefetchTest(unittest.TestCase):
    def run_main(self, container: dict) -> tuple[int, str, str, list[tuple]]:
        calls: list[tuple] = []

        def kubectl(*args: str, stdin: str | None = None) -> str:
            calls.append(args)
            return json.dumps({"status": {"containerStatuses": [container]}})

        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(prefetch, "kubectl", side_effect=kubectl),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = prefetch.main([REFERENCE, "--timeout", "0"])
        return code, out.getvalue(), err.getvalue(), calls

    def test_a_pulled_image_prints_the_trailer_the_check_reads(self) -> None:
        code, out, _, calls = self.run_main(
            {"imageID": REFERENCE, "state": {"terminated": {"reason": "StartError"}}}
        )
        self.assertEqual(code, 0)
        self.assertEqual(prefetched(out), {(REPOSITORY, DIGEST)})
        self.assertEqual(calls[-1][0], "delete")

    def test_a_failed_pull_reports_why_and_still_removes_the_pod(self) -> None:
        code, out, err, calls = self.run_main(
            {
                "imageID": "",
                "state": {"waiting": {"reason": "ErrImagePull", "message": "404"}},
            }
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("ErrImagePull: 404", err)
        self.assertEqual(calls[-1][0], "delete")

    def test_the_image_never_runs_its_own_program(self) -> None:
        spec = prefetch.pod(REPOSITORY, DIGEST)["spec"]
        self.assertEqual(spec["containers"][0]["command"], ["/registry-prefetch"])
        self.assertFalse(spec["automountServiceAccountToken"])

    def test_only_mirror_digest_references_are_accepted(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            prefetch.main(["docker.io/library/busybox:1"])


if __name__ == "__main__":
    unittest.main()
