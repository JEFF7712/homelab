import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def setUpModule() -> None:
    os.environ["AGENT_HOUSEKEEPING"] = "0"


def tearDownModule() -> None:
    os.environ.pop("AGENT_HOUSEKEEPING", None)


class AgentHookTest(unittest.TestCase):
    def test_client_hook_configuration_is_valid_json(self) -> None:
        for path in (
            ".claude/settings.json",
            ".codex/hooks.json",
            ".cursor/hooks.json",
            ".mcp.json",
            "opencode.json",
        ):
            self.assertIsInstance(json.loads((ROOT / path).read_text()), dict)

    def test_session_start_returns_client_valid_json_and_recursion_fails_open(
        self,
    ) -> None:
        result = subprocess.run(
            ["bash", str(ROOT / "hooks/session-start")],
            cwd=ROOT,
            input='{"session_id":"fixture","hook_event_name":"SessionStart"}',
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            set(json.loads(result.stdout)),
            {"hookSpecificOutput"},
        )
        self.assertEqual(
            json.loads(result.stdout)["hookSpecificOutput"]["hookEventName"],
            "SessionStart",
        )
        cursor = subprocess.run(
            ["bash", str(ROOT / "hooks/session-start")],
            cwd=ROOT,
            input='{"conversation_id":"fixture","hook_event_name":"sessionStart"}',
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cursor.returncode, 0, cursor.stderr)
        self.assertEqual(set(json.loads(cursor.stdout)), {"additional_context"})
        recursive = subprocess.run(
            ["bash", str(ROOT / "hooks/session-start")],
            cwd=ROOT,
            env={**os.environ, "AGENT_HOOK_ACTIVE": "1"},
            input="{}",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(json.loads(recursive.stdout), {})
        malformed = subprocess.run(
            ["bash", str(ROOT / "hooks/session-start")],
            cwd=ROOT,
            input="not-json",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(malformed.returncode, 0, malformed.stderr)
        self.assertEqual(json.loads(malformed.stdout), {})

    def test_canonical_skills_are_symlinked_across_client_directories(self) -> None:
        canonical = sorted(
            path.name
            for path in (ROOT / "skills").iterdir()
            if (path / "SKILL.md").is_file()
        )
        self.assertTrue(canonical)
        for client_dir in (".claude/skills", ".agents/skills"):
            for name in canonical:
                link = ROOT / client_dir / name
                self.assertTrue(link.is_symlink(), f"missing symlink {link}")
                self.assertEqual(link.resolve(), (ROOT / "skills" / name).resolve())
        claude_md = ROOT / "CLAUDE.md"
        self.assertTrue(claude_md.is_symlink())
        self.assertEqual(claude_md.resolve(), (ROOT / "AGENTS.md").resolve())


class AgentOpencodePluginTest(unittest.TestCase):
    PLUGIN = ROOT / ".opencode/plugins/agent-harness.js"

    def require_node(self) -> str:
        node = shutil.which("node")
        if node is None:
            self.fail("node is required for plugin tests; run nix develop ./flake")
        return node

    def test_context_is_cached_until_idle_compaction_or_deletion(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agent-opencode-") as directory:
            hooks = Path(directory) / "hooks"
            hooks.mkdir()
            (hooks / "session-start").write_text(
                '#!/bin/sh\necho x >> "$(dirname "$0")/calls"\n'
                'echo \'{"hookSpecificOutput":{"additionalContext":"context"}}\'\n'
            )
            harness = f"""
                import assert from 'node:assert/strict';
                import {{ readFileSync }} from 'node:fs';
                const plugin = await import({json.dumps(f"file://{self.PLUGIN}")});
                const hooks = await plugin.AgentHarness({{worktree: {json.dumps(directory)}}});
                const transform = hooks['experimental.chat.system.transform'];
                const calls = () => readFileSync({json.dumps(str(hooks / "calls"))}, 'utf8').length / 2;
                const output = {{system: ['original']}};
                await transform({{sessionID: 'a'}}, output);
                await transform({{sessionID: 'a'}}, output);
                assert.deepEqual(output.system, ['original', 'context']);
                assert.equal(calls(), 1);
                let expected = 1;
                for (const type of ['session.idle', 'session.compacted', 'session.deleted']) {{
                    await hooks.event({{event: {{type, properties: {{sessionID: 'other'}}}}}});
                    await transform({{sessionID: 'a'}}, {{system: []}});
                    assert.equal(calls(), expected);
                    await hooks.event({{event: {{type, properties: {{info: {{id: 'a'}}}}}}}});
                    await transform({{sessionID: 'a'}}, {{system: []}});
                    assert.equal(calls(), ++expected);
                }}
            """
            result = subprocess.run(
                [self.require_node(), "--input-type=module", "-e", harness],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_lifecycle_fails_open_when_shared_hooks_are_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agent-opencode-") as directory:
            harness = f"""
                import assert from 'node:assert/strict';
                const plugin = await import({json.dumps(f"file://{self.PLUGIN}")});
                const hooks = await plugin.AgentHarness({{worktree: {json.dumps(directory)}}});
                const output = {{system: ['original']}};
                await hooks['experimental.chat.system.transform']({{sessionID: 'selected'}}, output);
                assert.deepEqual(output.system, ['original']);
                await hooks.event({{event: {{type: 'session.idle', properties: {{sessionID: 'selected'}}}}}});
                await hooks['experimental.chat.system.transform']({{}}, output);
                assert.deepEqual(output.system, ['original']);
            """
            result = subprocess.run(
                [
                    self.require_node(),
                    "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
                    "--input-type=module",
                    "-e",
                    harness,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "")

    def test_plugin_exports_exactly_one_entrypoint(self) -> None:
        # OpenCode loads every exported function as a plugin entrypoint, so
        # helper exports break startup. This pins the single-export contract.
        node = self.require_node()
        harness = (
            "const plugin = await import("
            + json.dumps(f"file://{self.PLUGIN}")
            + ");"
            + "const names = Object.keys(plugin).filter("
            + " (key) => typeof plugin[key] === 'function');"
            + "if (names.length !== 1 || typeof plugin.AgentHarness !== 'function') {"
            + " console.error('unexpected plugin exports: ' + names.join(','));"
            + " process.exit(1); }"
        )
        result = subprocess.run(
            [node, "--input-type=module", "-e", harness],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
