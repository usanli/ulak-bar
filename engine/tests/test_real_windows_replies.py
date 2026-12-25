"""Real Copilot replies, replayed.

The replies are `tests/fixtures/mangled/real_windows_*.txt`: four replies
from a trial, with every private value replaced by a fake one of the same
shape and the damage kept as it was. The files they were written for are
under `tests/fixtures/real_windows/<fixture>/before/`, and those expected
after the turn under `.../after/`.

Each test brings a chat to the reply's own turn with READ replies and then
gives the real reply. Every file is read and written as bytes, so line
endings never depend on the checkout.
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.support.fixtures import MANGLED_DIR
from tests.support.machine import MachineRepo, MachineTestCase, ScriptedIO, raw
from ulak.core.loop import REPEATED_REFUSAL, Stopped
from ulak.core.types import Mode

REAL_DIR = MANGLED_DIR.parent / "real_windows"

# The non-ASCII characters of each reply; the fake values keep them.
NON_ASCII = {
    "real_windows_cta_labels": "\u0131\u015f",
    "real_windows_test_repair": "\u00e7\u00fc\u011f\u0131\u015f\u2192",
    "real_windows_jsx_missing_replace": "",
    "real_windows_jsx_first_hunk": "",
}


def reply_text(name: str) -> str:
    return (MANGLED_DIR / f"{name}.txt").read_bytes().decode("utf-8")


def tree(name: str, side: str) -> dict[str, bytes]:
    """Every file under REAL_DIR/<name>/<side>/, keyed by its POSIX relative path."""
    base = REAL_DIR / name / side
    files = {
        path.relative_to(base).as_posix(): path.read_bytes()
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }
    if not files:
        raise AssertionError(f"no files under {base}")
    return files


def read_turns(turn: int, path: str) -> list[str]:
    """Scripted replies t1 .. t<turn - 1>, each reading `path`."""
    return [f"@@ REPLY t{n}\n@@ READ {path}\n" for n in range(1, turn)]


class RealWindowsReplyTests(MachineTestCase):
    def replay(
        self, name: str, turn: int, path: str, *, mode: Mode, io: ScriptedIO | None = None
    ) -> MachineRepo:
        """Replay the reply in `mode`, the mode its session used in the trial."""
        before = tree(name, "before")
        self.assertIn(path, before)
        replies = [*read_turns(turn, path), reply_text(name)]
        repo = self.repo(files=before, io=io, mode=mode)
        machine = repo.start()
        for reply in replies:
            raw(machine, reply)
        self.assertEqual(repo.load().state.mode, mode)
        return repo

    def received(self, repo: MachineRepo, turn: str) -> dict[str, Any]:
        events = [
            event
            for event in repo.events()
            if event["type"] == "reply_received" and event["turn"] == turn
        ]
        self.assertEqual(len(events), 1, f"reply_received events for {turn}")
        return events[0]

    def results(self, repo: MachineRepo, turn: str) -> list[tuple[str, str, str]]:
        """(verb, status, summary) of every action_result event of `turn`."""
        return [
            (event["verb"], event["status"], event["summary"])
            for event in repo.events()
            if event["type"] == "action_result" and event["turn"] == turn
        ]

    def commands_run(self, repo: MachineRepo) -> list[dict[str, Any]]:
        return [event for event in repo.events() if event["type"] == "command_run"]

    def assertTreeEqual(self, repo: MachineRepo, expected: dict[str, bytes]) -> None:
        for rel, data in expected.items():
            with self.subTest(file=rel):
                self.assertEqual((repo.root / rel).read_bytes(), data)

    def test_real_windows_cta_labels_applies(self) -> None:
        # Edit mode, turn t4: two hunks in one EDIT block, then a RUN that is
        # declined here, so only the edit reaches the disk.
        repo = self.replay(
            "real_windows_cta_labels",
            4,
            "src/copy.ts",
            mode="edit",
            io=ScriptedIO(confirms=[False]),
        )
        event = self.received(repo, "t4")
        self.assertEqual((event["reply_to"], event["actions"], event["problems"]), ("t4", 2, []))
        self.assertEqual(
            self.results(repo, "t4"),
            [("EDIT", "applied", "2 hunks"), ("RUN", "needs_confirmation", "")],
        )
        self.assertEqual(len(repo.io.confirm_prompts), 1)
        self.assertTrue(repo.io.confirm_prompts[0].startswith("RUN npm run lint: "))
        self.assertEqual(self.commands_run(repo), [])
        expected = tree("real_windows_cta_labels", "after")
        self.assertNotEqual(expected, tree("real_windows_cta_labels", "before"))
        self.assertTreeEqual(repo, expected)

    def test_real_windows_test_repair_applies(self) -> None:
        # Auto session, turn t4: prose with a Turkish sentence, then one hunk.
        repo = self.replay("real_windows_test_repair", 4, "tests/quota.test.mjs", mode="auto")
        event = self.received(repo, "t4")
        self.assertEqual((event["reply_to"], event["actions"], event["problems"]), ("t4", 1, []))
        self.assertEqual(self.results(repo, "t4"), [("EDIT", "applied", "1 hunk")])
        expected = tree("real_windows_test_repair", "after")
        self.assertNotEqual(expected, tree("real_windows_test_repair", "before"))
        self.assertTreeEqual(repo, expected)

    def test_real_windows_jsx_missing_replace_refused_file_unchanged(self) -> None:
        # Edit mode, turn t5: SEARCH without REPLACE; the block is refused by
        # the parser and nothing is written.
        name = "real_windows_jsx_missing_replace"
        before = tree(name, "before")
        self.assertFalse((REAL_DIR / name / "after").exists())
        repo = self.replay(name, 5, "components/Banner.tsx", mode="edit")
        event = self.received(repo, "t5")
        self.assertEqual((event["reply_to"], event["actions"]), ("t5", 0))
        self.assertEqual(len(event["problems"]), 1)
        self.assertIn("malformed", event["problems"][0])
        self.assertIn("`@@ SEARCH` without `@@ REPLACE`", event["problems"][0])
        self.assertIn("components/Banner.tsx", event["problems"][0])
        self.assertTreeEqual(repo, before)
        self.assertEqual(self.results(repo, "t5"), [])

    def test_real_windows_jsx_missing_replace_twice_stops(self) -> None:
        # The trial got this damaged block five times; the fourth refusal in
        # a row stops the work.
        name = "real_windows_jsx_missing_replace"
        before = tree(name, "before")
        first = reply_text(name)
        self.assertTrue(first.startswith("@@ REPLY t5\n"))
        again = "@@ REPLY t6\n" + first.split("\n", 1)[1]
        third = "@@ REPLY t7\n" + first.split("\n", 1)[1]
        fourth = "@@ REPLY t8\n" + first.split("\n", 1)[1]
        replies = [*read_turns(5, "components/Banner.tsx"), first, again, third, fourth]
        repo = self.repo(files=before, mode="edit")
        machine = repo.start()
        for reply in replies:
            last = raw(machine, reply)
        assert isinstance(last, Stopped)
        self.assertTrue(last.reason.startswith(REPEATED_REFUSAL), last.reason)
        self.assertIn("EDIT components/Banner.tsx: malformed", last.reason)
        self.assertNotIn("iteration", last.reason)
        self.assertEqual(repo.load().state.turn, 8)
        self.assertEqual(repo.load().state.state, "IDLE")
        self.assertTreeEqual(repo, before)

    def test_real_windows_jsx_first_hunk_refused_file_unchanged(self) -> None:
        # Edit mode, turn t1 of the same trial session: one complete
        # hunk, then a SEARCH without REPLACE. The parser refuses the whole
        # block, so the complete first hunk is not applied either.
        name = "real_windows_jsx_first_hunk"
        before = tree(name, "before")
        self.assertFalse((REAL_DIR / name / "after").exists())
        repo = self.replay(name, 1, "components/Banner.tsx", mode="edit")
        event = self.received(repo, "t1")
        self.assertEqual((event["reply_to"], event["actions"]), ("t1", 0))
        self.assertEqual(len(event["problems"]), 1)
        problem = event["problems"][0]
        self.assertTrue(problem.startswith("block 1 (EDIT components/Banner.tsx)"), problem)
        self.assertIn("malformed", problem)
        self.assertIn("`@@ SEARCH` without `@@ REPLACE`", problem)
        self.assertTreeEqual(repo, before)
        self.assertEqual(self.results(repo, "t1"), [])

    def test_real_windows_jsx_first_hunk_is_a_no_op(self) -> None:
        # As logged, the complete first hunk replaces its two lines by the
        # same two lines; the refusal loses no change.
        lines = reply_text("real_windows_jsx_first_hunk").split("\n")
        first = lines.index("@@ SEARCH")
        middle = lines.index("@@ REPLACE")
        second = lines.index("@@ SEARCH", middle)
        self.assertEqual(lines[first + 1 : middle], lines[middle + 1 : second])
        self.assertEqual(len(lines[first + 1 : middle]), 2)
        self.assertNotIn("@@ REPLACE", lines[second:])


class RealWindowsSanitisingTests(unittest.TestCase):
    def test_non_ascii_characters_match_the_logged_replies(self) -> None:
        names = sorted(path.stem for path in MANGLED_DIR.glob("real_windows_*.txt"))
        self.assertEqual(names, sorted(NON_ASCII))
        for name, expected in NON_ASCII.items():
            with self.subTest(fixture=name):
                found = {char for char in reply_text(name) if ord(char) > 127}
                self.assertEqual(sorted(found), sorted(expected))


if __name__ == "__main__":
    unittest.main()
