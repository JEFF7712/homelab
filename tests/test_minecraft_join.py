import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gitops.minecraft import join


class Requests(unittest.TestCase):
    def setUp(self) -> None:
        queue = tempfile.TemporaryDirectory()
        self.addCleanup(queue.cleanup)
        self.enterContext(patch.object(join, "QUEUE", Path(queue.name)))
        self.enterContext(patch.object(join, "recent", {}))

    def test_invalid_names_never_reach_disk(self) -> None:
        for name in ("ab", "../hello", "<script>", "x" * 17, "ab\n", "space here"):
            self.assertEqual(join.submit(name, "a"), 400)
        self.assertEqual(list(join.QUEUE.iterdir()), [])

    def test_duplicate_keeps_original_request(self) -> None:
        self.assertEqual(join.submit("Hello_123", "a"), 202)
        self.assertEqual(join.submit("hello_123", "b"), 202)
        self.assertEqual(len(list(join.QUEUE.iterdir())), 1)
        self.assertIn("Hello_123", join.inbox())

    def test_rate_limit_per_source(self) -> None:
        for _ in range(5):
            self.assertEqual(join.submit("TestUser", "a"), 202)
        self.assertEqual(join.submit("Another", "a"), 429)
        self.assertEqual(join.submit("Another", "b"), 202)
