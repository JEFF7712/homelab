import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gitops.minecraft import join


class Requests(unittest.TestCase):
    def setUp(self) -> None:
        queue = tempfile.TemporaryDirectory()
        self.addCleanup(queue.cleanup)
        self.enterContext(patch.object(join, "QUEUE", Path(queue.name)))
        self.enterContext(patch.object(join, "game_status", side_effect=OSError))

    def test_public_requests_retired_without_queueing_mail(self) -> None:
        handler = Mock(private=False, path="/request")
        join.Handler.do_POST(handler)
        self.assertEqual(handler.reply.call_args.args[0], 410)
        self.assertEqual(list(join.QUEUE.iterdir()), [])

    def test_approval_needs_pending_request_and_confirmed_response(self) -> None:
        with patch.object(join, "urlopen") as fetch:
            self.assertEqual(join.decide("GoopsUser", True)[0], 409)
            fetch.assert_not_called()
            (join.QUEUE / "goopsuser").write_text("GoopsUser")
            fetch.side_effect = TimeoutError()
            self.assertEqual(join.decide("GoopsUser", True)[0], 503)
            self.assertIn("GoopsUser", join.inbox())
            fetch.side_effect = None
            fetch.return_value.__enter__.return_value.status = 200
            self.assertEqual(join.decide("GoopsUser", True)[0], 303)
            self.assertEqual(
                fetch.call_args.args[0].full_url, join.GAME + "/approve/GoopsUser"
            )
            self.assertEqual(join.pending(), [])

    def test_reject_clears_notification_without_touching_game(self) -> None:
        (join.QUEUE / "test_user").write_text("Test_User")
        (join.QUEUE / ".sent-test_user").touch()
        with patch.object(join, "urlopen") as fetch:
            self.assertEqual(join.decide("Test_User", False)[0], 303)
            fetch.assert_not_called()
        self.assertFalse(list(join.QUEUE.iterdir()))

    def test_inbox_shows_owner_only_performance(self) -> None:
        perf = {"tps": 19.96, "mspt": 4.21, "p95": 9.0, "memory": 3100, "pregen": 42.5}
        with patch.object(join, "game_status", return_value={"perf": perf}):
            page = join.inbox()
        self.assertIn("20.0 TPS · 4.2 ms/tick · p95 9.0 ms · 3100 MiB memory", page)
        self.assertIn("terrain pregeneration 42.5%", page)
        self.assertNotIn("pregeneration", join.health({**perf, "pregen": 100.0}))
        self.assertIn("Server unavailable", join.inbox())
