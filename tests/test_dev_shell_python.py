"""The CI shells' Python 3.13 must not see another Python's site-packages.

yamllint's Python 3.14 package put python3-3.14.10's site-packages on
PYTHONPATH. The shell's Python 3.13 then imported its sitecustomize and,
running as root over a CI container's writable store, wrote the .pyc into
that store path, which niks3 published under the original hash (2026-12-16).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELLS = ("ci", "ops", "default")


@unittest.skipUnless(shutil.which("nix"), "Nix required")
class DevShellPythonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        expression = """
          let
            flake = builtins.getFlake __FLAKE__;
            shells = flake.devShells.x86_64-linux;
            python = flake.inputs.nixpkgs.legacyPackages.x86_64-linux.python313;
            # Setup hooks add every propagated input to PYTHONPATH, so follow
            # them transitively: yamllint's own inputs are what leaked.
            node = input: { key = toString input; inherit input; };
            closure = shell: builtins.genericClosure {
              startSet = map node (builtins.filter builtins.isAttrs
                (shell.nativeBuildInputs ++ shell.buildInputs ++ shell.propagatedBuildInputs));
              operator = item: map node (builtins.filter builtins.isAttrs
                (item.input.propagatedBuildInputs or [ ]));
            };
            versions = shell: map (item: {
              name = item.input.name or "?";
              version = item.input.pythonModule.pythonVersion or null;
            }) (closure shell);
          in builtins.listToAttrs (map (name: {
            inherit name;
            value = {
              versions = versions shells.${name};
              bytecode = shells.${name}.PYTHONDONTWRITEBYTECODE or null;
            };
          }) __SHELLS__) // { expected = python.pythonVersion; }
        """.replace("__FLAKE__", json.dumps(f"git+file://{ROOT}?dir=flake")).replace(
            "__SHELLS__", json.dumps(list(SHELLS)).replace(",", " ")
        )
        result = subprocess.run(
            ["nix", "eval", "--impure", "--json", "--expr", expression],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr)
        cls.evaluated = json.loads(result.stdout)

    def test_shells_carry_no_other_python_package(self) -> None:
        expected = self.evaluated["expected"]
        for name in SHELLS:
            with self.subTest(shell=name):
                others = sorted(
                    item["name"]
                    for item in self.evaluated[name]["versions"]
                    if item["version"] not in (None, expected)
                )
                self.assertEqual(others, [])

    def test_ci_shells_write_no_bytecode(self) -> None:
        for name in ("ci", "ops"):
            with self.subTest(shell=name):
                self.assertEqual(self.evaluated[name]["bytecode"], "1")


if __name__ == "__main__":
    unittest.main()
