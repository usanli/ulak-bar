"""Tests for the ledger."""

from __future__ import annotations

import json
import unittest

from ulak.core.context.ledger import Ledger
from ulak.core.types import LedgerEntry, UlakError

HASH_A = "a" * 64
HASH_B = "b" * 64


class LedgerTests(unittest.TestCase):
    def test_record_and_seen(self) -> None:
        ledger = Ledger()
        self.assertIsNone(ledger.seen("src/a.py"))
        ledger.record("src/a.py", HASH_A, "t1")
        entry = ledger.seen("src/a.py")
        self.assertEqual(entry, LedgerEntry(sha256=HASH_A, turn_id="t1", partial=None))
        ledger.record("src/a.py", HASH_B, "t3")
        entry = ledger.seen("src/a.py")
        assert entry is not None
        self.assertEqual((entry.sha256, entry.turn_id), (HASH_B, "t3"))
        self.assertIsNone(ledger.seen("src/other.py"))

    def test_changed_since_seen(self) -> None:
        ledger = Ledger()
        ledger.record("a.py", HASH_A, "t1")
        self.assertFalse(ledger.changed_since_seen("a.py", HASH_A))
        self.assertTrue(ledger.changed_since_seen("a.py", HASH_B))
        # Never sent: the model has not seen this content, so it counts as changed.
        self.assertTrue(ledger.changed_since_seen("never.py", HASH_A))

    def test_reset(self) -> None:
        ledger = Ledger()
        ledger.record("a.py", HASH_A, "t1")
        ledger.record("b.py", HASH_B, "t2", (1, 5))
        ledger.reset()
        self.assertIsNone(ledger.seen("a.py"))
        self.assertIsNone(ledger.seen("b.py"))
        self.assertEqual(ledger.paths(), [])
        self.assertTrue(ledger.changed_since_seen("a.py", HASH_A))

    def test_partial_range_recorded(self) -> None:
        ledger = Ledger()
        ledger.record("a.py", HASH_A, "t2", (10, 20))
        entry = ledger.seen("a.py")
        assert entry is not None
        self.assertEqual(entry.partial, (10, 20))
        self.assertFalse(ledger.changed_since_seen("a.py", HASH_A))
        # A later full send replaces the partial entry.
        ledger.record("a.py", HASH_A, "t4")
        entry = ledger.seen("a.py")
        assert entry is not None
        self.assertIsNone(entry.partial)
        self.assertEqual(entry.turn_id, "t4")

    def test_json_roundtrip(self) -> None:
        ledger = Ledger()
        ledger.record("a.py", HASH_A, "t1")
        ledger.record("dir/b.py", HASH_B, "t2", (3, 9))
        data = json.loads(json.dumps(ledger.to_json()))
        self.assertEqual(data["dir/b.py"], {"sha256": HASH_B, "turn_id": "t2", "partial": [3, 9]})
        self.assertIsNone(data["a.py"]["partial"])
        again = Ledger.from_json(data)
        self.assertEqual(again.seen("a.py"), ledger.seen("a.py"))
        self.assertEqual(again.seen("dir/b.py"), ledger.seen("dir/b.py"))
        self.assertEqual(again.paths(), ["a.py", "dir/b.py"])

    def test_from_json_rejects_bad_data(self) -> None:
        bad: list[object] = [
            [],
            {"a.py": "x"},
            {"a.py": {"sha256": 1, "turn_id": "t1", "partial": None}},
            {"a.py": {"sha256": HASH_A, "turn_id": "t1", "partial": [1]}},
            {"a.py": {"sha256": HASH_A, "turn_id": "t1", "partial": ["1", "2"]}},
            {"a.py": {"sha256": HASH_A}},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(UlakError):
                Ledger.from_json(data)  # type: ignore[arg-type]

    def test_shares_the_session_state_mapping(self) -> None:
        entries: dict[str, LedgerEntry] = {}
        ledger = Ledger(entries)
        ledger.record("a.py", HASH_A, "t1")
        self.assertIn("a.py", entries)
        ledger.reset()
        self.assertEqual(entries, {})


if __name__ == "__main__":
    unittest.main()
