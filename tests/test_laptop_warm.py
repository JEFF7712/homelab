import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class LaptopWarmTest(unittest.TestCase):
    def run_warm(self, status, size=10, signature="cache.nixos.org-1:example"):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "flake/modules").mkdir(parents=True)
            (root / "config/ci").mkdir(parents=True)
            shutil.copy("flake/modules/warm_laptop.sh", root / "flake/modules")
            path = "/nix/store/" + "a" * 32 + "-tool"
            (root / "config/ci/laptop-cache-paths.txt").write_text(path + "\n")
            info = {path: {"narSize": size, "signatures": [signature]}}
            (root / "info").write_text(json.dumps(info))
            for name, body in {
                "curl": 'printf %s "$STATUS"',
                "nix": "if [[ $1 == path-info ]]; then cat info; else touch copied; fi",
                "niks3": """cat > pushed; printf '{"status":"ok"}'""",
            }.items():
                exe = root / name
                exe.write_text(f"#!{shutil.which('bash')}\n{body}\n")
                exe.chmod(0o700)
            result = subprocess.run(
                ["bash", "flake/modules/warm_laptop.sh"],
                cwd=root,
                env=dict(
                    os.environ,
                    STATUS=status,
                    NIKS3_TOKEN="test",
                    PATH=f"{root}:{os.environ['PATH']}",
                ),
                capture_output=True,
                check=False,
            )
            return (
                result.returncode,
                (root / "copied").exists(),
                (root / "pushed").exists(),
            )

    def test_only_confirmed_misses_copy(self):
        self.assertEqual(self.run_warm("200"), (0, False, False))
        self.assertEqual(self.run_warm("503"), (1, False, False))
        self.assertEqual(self.run_warm("404"), (0, True, True))

    def test_unsigned_or_oversized_closures_do_not_copy(self):
        for params in [{"signature": "other:example"}, {"size": (5 << 30) + 1}]:
            status, copied, pushed = self.run_warm("404", **params)
            self.assertNotEqual(status, 0)
            self.assertFalse(copied or pushed)
