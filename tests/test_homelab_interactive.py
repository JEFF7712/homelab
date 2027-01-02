import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "gitops/homelab-ops/app"
with patch.dict(sys.modules), patch.object(sys, "path", [str(APP), *sys.path]):
    sys.modules.pop("server", None)
    interactive = importlib.import_module("server")


class Combined(unittest.TestCase):
    def test_discovery(self) -> None:
        read = {"name": "alerts_active", "annotations": {"readOnlyHint": True}}
        with patch.object(interactive, "reader", return_value={"tools": [read]}):
            result = interactive.dispatch("owner", "jwt", "tools/list", {})
            self.assertEqual(
                [read, interactive.ACTIONS],
                [t for t in result["tools"] if t["annotations"]["readOnlyHint"]],
            )
            self.assertEqual(
                {t["name"] for t in result["tools"][2:]}, set(interactive.OPS)
            )
            read["name"] = "scale"
            with self.assertRaises(ValueError):
                interactive.dispatch("owner", "jwt", "tools/list", {})

    def test_allowed_actions_match_what_validates(self) -> None:
        result = interactive.allowed_actions({"namespace": "media"})
        self.assertIn("jellyfin", result["rollout_restart"])
        self.assertNotIn("scale", result)
        self.assertEqual(interactive.allowed_actions({"namespace": "identity"}), {})
        call = {"name": "allowed_actions", "arguments": {"host": "x"}}
        self.assertTrue(
            interactive.dispatch("owner", "jwt", "tools/call", call)["isError"]
        )

    def test_dispatch(self) -> None:
        with (
            patch.object(interactive, "reader") as reader,
            patch.object(interactive, "invoke") as invoke,
        ):
            interactive.dispatch(
                "owner",
                "jwt",
                "tools/call",
                {"name": "alerts_active", "_meta": {"ignored": True}},
            )
            reader.assert_called_once_with(
                "tools/call", {"name": "alerts_active", "arguments": {}}, "jwt"
            )
            invoke.assert_not_called()
            for name in interactive.OPS:
                interactive.dispatch(
                    "owner",
                    "jwt",
                    "tools/call",
                    {"name": name, "arguments": {"reason": "test"}},
                )
                invoke.assert_called_with("owner", name, {"reason": "test"})
            self.assertEqual(reader.call_count, 1)
