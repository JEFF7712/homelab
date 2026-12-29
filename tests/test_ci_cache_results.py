from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.ci.cache_results import build_paths

ROOT = Path(__file__).resolve().parents[1]


def evaluation(index: int) -> dict[str, object]:
    return {
        "type": "EVAL",
        "attr": f"target{index}",
        "success": True,
        "drvPath": f"/nix/store/system{index}.drv",
        "outputs": {"out": f"/nix/store/system{index}"},
    }


class CacheResultsTest(unittest.TestCase):
    def test_collects_outputs_and_derivations_without_requiring_build_events(
        self,
    ) -> None:
        self.assertEqual(
            build_paths({"results": [evaluation(0), evaluation(1)]}, 2),
            (
                ["/nix/store/system0", "/nix/store/system1"],
                ["/nix/store/system0.drv", "/nix/store/system1.drv"],
                [],
            ),
        )

    def test_failed_build_keeps_its_derivation_but_not_its_outputs(self) -> None:
        report = {
            "results": [
                evaluation(0),
                evaluation(1),
                {"type": "BUILD", "attr": "target0", "success": True},
                {"type": "BUILD", "attr": "target1", "success": False},
            ]
        }
        self.assertEqual(
            build_paths(report, 2),
            (
                ["/nix/store/system0"],
                ["/nix/store/system0.drv", "/nix/store/system1.drv"],
                ["target1"],
            ),
        )

    def test_rejects_incomplete_failed_skipped_or_invalid_results(self) -> None:
        valid = evaluation(0)
        invalid = [
            {},
            {"results": []},
            {"results": [valid, valid]},
            {"results": [evaluation(1)]},
            {"results": [valid, {"type": "BUILD", "success": False}]},
            {
                "results": [
                    valid,
                    {"type": "BUILD", "attr": "target9", "success": False},
                ]
            },
            {
                "results": [
                    valid,
                    {"type": "UPLOAD", "attr": "target0", "success": False},
                ]
            },
        ]
        for changes in (
            {"success": False},
            {"skipped": True},
            {"outputs": {}},
            {"outputs": {"out": "/tmp/output"}},
            {"outputs": {"out": "/nix/store/output\nother"}},
            {"drvPath": None},
            {"drvPath": "/nix/store/output"},
        ):
            invalid.append({"results": [{**valid, **changes}]})
        for report in invalid:
            with (
                self.subTest(report=report),
                self.assertRaises((ValueError, TypeError)),
            ):
                build_paths(report, 1)

    def test_default_fleet_builder_bounds_evaluation_and_preserves_publication(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            fast = directory / "nix-fast-build"
            fast.write_text(
                f"#!{sys.executable}\n"
                "import json, os, pathlib, re, sys\n"
                "args = sys.argv[1:]\n"
                "assert args[args.index('--flake') + 1] == './flake#'\n"
                "assert args[args.index('--eval-workers') + 1] == '2'\n"
                "assert args[args.index('--eval-max-memory-size') + 1] == '2048'\n"
                "assert '--skip-cached' not in args\n"
                "selection = args[args.index('--select') + 1]\n"
                "targets = re.findall(r'target(\\d+) = flake\\.([^;]+);', selection)\n"
                "jobs = args[args.index('--max-jobs') + 1]\n"
                "with open(os.environ['CALLS'], 'a') as calls:\n"
                " calls.write(json.dumps([jobs, targets]) + '\\n')\n"
                "failed = [i for i, _ in targets if i in os.environ['FAILED'].split()]\n"
                "results = [{'type': 'EVAL', 'attr': 'target' + i, 'success': True,\n"
                " 'drvPath': '/nix/store/system' + i + '.drv',\n"
                " 'outputs': {'out': '/nix/store/system' + i}} for i, _ in targets]\n"
                "results += [{'type': 'BUILD', 'attr': 'target' + i,\n"
                " 'success': i not in failed} for i, _ in targets]\n"
                "pathlib.Path(args[args.index('--result-file') + 1]).write_text(json.dumps({'results': results}))\n"
                "stray = jobs == '2' and os.environ['STRAY'] == '1'\n"
                "sys.exit(7 if failed or stray else 0)\n"
            )
            nix = directory / "nix"
            nix.write_text(
                f"#!{sys.executable}\n"
                "import json, sys\n"
                "assert sys.argv[1:3] == ['flake', 'archive'], sys.argv\n"
                "print(json.dumps({'path': '/nix/store/source'}))\n"
            )
            nix_store = directory / "nix-store"
            nix_store.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "assert sys.argv[1:4] == ['--query', '--requisites', '--include-outputs']\n"
                "assert len(sys.argv[4:]) == 26\n"
                "print('/nix/store/build-input')\n"
            )
            niks3 = directory / "niks3"
            niks3.write_text(
                f"#!{sys.executable}\n"
                "import json, os, pathlib, sys\n"
                "if sys.argv[1] == 'push':\n"
                " paths = sys.stdin.read()\n"
                " pathlib.Path(os.environ['PUSH_RECEIPT']).write_text(paths)\n"
                " for path in paths.split():\n"
                "  print(json.dumps({'path': path, 'status': 'ok'}))\n"
            )
            evaluate = directory / "nix-eval-jobs"
            evaluate.write_text(
                f"#!{sys.executable}\n"
                "import json, re, sys\n"
                "selection = sys.argv[sys.argv.index('--select') + 1]\n"
                "for name in re.findall(r'(target\\d+) =', selection):\n"
                " print(json.dumps({'attr': name, 'outputs': {'out': '/nix/store/' + name}}))\n"
            )
            for binary in (fast, nix, nix_store, niks3, evaluate):
                binary.chmod(0o755)
            receipt = directory / "pushed"
            environment = dict(os.environ)
            environment.pop("HOMELAB_CACHE_BUILDER", None)
            built = {f"/nix/store/system{i}" for i in range(26)} | {
                "/nix/store/source",
                "/nix/store/build-input",
            }
            calls = directory / "calls.jsonl"
            # (stray exit, failed targets, expected exit, published paths):
            # a failed target in either pass publishes the rest and still
            # fails the run; an exit status its report does not explain
            # publishes nothing.
            cases = (
                ("0", "", 0, built),
                ("0", "14", 7, built - {"/nix/store/system14"}),
                ("0", "3", 7, built - {"/nix/store/system3"}),
                ("1", "", 1, None),
            )
            for stray, failed, expected, published in cases:
                with self.subTest(stray=stray, failed=failed):
                    receipt.unlink(missing_ok=True)
                    calls.unlink(missing_ok=True)
                    result = subprocess.run(
                        ["bash", "scripts/ci/cache.sh"],
                        cwd=ROOT,
                        env={
                            **environment,
                            "PATH": str(directory) + os.pathsep + os.environ["PATH"],
                            "NIKS3_TOKEN": "test-only",
                            # Nothing listens here, so every target is missing.
                            "HOMELAB_CACHE_URL": "http://127.0.0.1:9",
                            "STRAY": stray,
                            "FAILED": failed,
                            "CALLS": str(calls),
                            "PUSH_RECEIPT": str(receipt),
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if published is None:
                        self.assertFalse(receipt.exists())
                    else:
                        self.assertEqual(
                            set(receipt.read_text().splitlines()), published
                        )
                    # VM checks build alone, after the other targets.
                    [(jobs, targets), (serial_jobs, serial)] = [
                        json.loads(line) for line in calls.read_text().splitlines()
                    ]
                    self.assertEqual((jobs, serial_jobs), ("2", "1"))
                    self.assertEqual(
                        [t for _, t in serial],
                        [
                            "checks.x86_64-linux.agent-workspace-packet-flow",
                            "checks.x86_64-linux.agent-workspace-libvirt-normalization",
                            "checks.x86_64-linux.zot-registry-service",
                            "checks.x86_64-linux.gpu-pool-helper",
                            "checks.x86_64-linux.niks3-cache-service",
                        ],
                    )
                    self.assertEqual(len(targets) + len(serial), 26)
                    self.assertEqual(
                        targets[0][1],
                        "nixosConfigurations.nas-01.config.system.build.toplevel",
                    )
                    self.assertEqual(targets[-1][1], "devShells.x86_64-linux.ops")
                    self.assertEqual(
                        sum(".config.system.build.toplevel" in t for _, t in targets),
                        7,
                    )
                    self.assertIn(
                        "checks.x86_64-linux.tofu-config", [t for _, t in targets]
                    )


if __name__ == "__main__":
    unittest.main()
