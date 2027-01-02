"""The list of files a chat starts with, and keeping memory short."""

from __future__ import annotations

from tests.support.memory import MemoryTestCase
from ulak.core.memory import messages, render


class CatalogTests(MemoryTestCase):
    def test_many_files(self) -> None:
        store = self.store()
        self.assertEqual(render.catalog(store, store.files()), "projects: 1 other")
        for n in range(200):
            folder = ("people", "tools", "env", "knowledge")[n % 4]
            self.write(
                f"{folder}/file-{n:03}.md",
                ["---", f"description: What there is to say about number {n}", "---", "- x"],
            )
        found = render.catalog(store, store.files())
        self.assertLess(len(found), 600)
        self.assertRegex(found, r"people \(50\): .*; \+\d+ more")

    def test_lines_to_sort(self) -> None:
        store = self.store()
        mine, others = ([f"- [2026-01-0{n % 9 + 1}] {w} {n}" for n in range(c)] for w, c in (("mine", 4), ("theirs", 11)))
        self.write("inbox.md", ["## demo", *mine, "", "## other", *others])
        self.assertIn("inbox.md: 4 lines to sort", render.catalog(store, store.files()))
        for command in ("@@ MEM READ", "@@ MEM READ inbox.md"):
            self.assertNotIn("other.md", self.ok(store, command))


class UpkeepTests(MemoryTestCase):
    def move(self, source: str, count: int) -> int:
        """Do what the item for `source` says until it is gone; how many replies it took."""
        store = self.store(set_up=False)
        replies = 0
        while any(f"`{source}`" in item for item in render.upkeep(store)):
            rel = source.replace("project/", "projects/demo/")
            lines = self.facts(rel)[:8]
            body = "\n".join(
                ["@@ MEM ADD knowledge/moved.md", *lines, "@@ END", f"@@ MEM DROP {source}", *lines, "@@ END"]
            )
            results, _ = self.reply(store, body)
            self.assertEqual([r.status for r in results], ["ok", "ok"], results)
            self.assertNotIn(messages.TEXTS["S-TOOMANY"], [r.detail for r in results])
            replies += 1
        return replies

    def test_moving_a_full_inbox(self) -> None:
        self.store()
        words = ("apple", "bridge", "candle", "desert", "engine", "forest", "garden", "harbor")
        lines = [f"- [2026-01-05] {words[n % 8]} {words[n // 8]} stands at place {n}" for n in range(20)]
        self.write("inbox.md", ["## demo", *lines])
        self.assertEqual(self.move("inbox.md", 20), 2)
        self.assertEqual(len(self.facts("inbox.md")), 4)  # less than what is worth a reply
        self.assertEqual(self.read("knowledge/moved.md").count("[2026-01-05]"), 16)

    def test_moving_old_notes(self) -> None:
        self.store()
        words = ("apple", "bridge", "candle", "desert", "engine", "forest", "garden", "harbor")
        lines = [f"- [2026-01-05] {words[n % 8]} {words[n // 8]} stands at place {n}" for n in range(24)]
        self.write("projects/demo/old-notes.md", lines)
        self.assertEqual(self.move("project/old-notes.md", 24), 3)
        self.assertEqual(self.read("knowledge/moved.md").count("[2026-01-05]"), 24)

    def test_old_decisions_move_with_their_dates(self) -> None:
        store = self.store()
        text = "- [2026-01-05] The api stays as it is, for the reasons given there"
        self.write("projects/demo/project.md", ["## Decisions", text, "- [2026-02-01] Use tabs"])
        shown = "The api stays as it is, for the reasons given there (01-05)"
        results, _ = self.reply(
            store,
            f"@@ MEM ADD project/decisions.md {shown}\n@@ MEM DROP project/project.md {shown}",
        )
        self.assertEqual([r.status for r in results], ["ok", "ok"], results)
        self.assertIn(text + "\n", self.read("projects/demo/decisions.md"))
        self.assertNotIn(text, self.read("projects/demo/project.md"))

    def test_an_empty_profile_is_asked_about_three_times(self) -> None:
        store = self.store()
        for _ in range(3):
            self.assertIn("`core/profile.md` is empty", render.upkeep(store)[0])
            render.count_profile_asked(store)
        self.assertFalse(any("is empty" in item for item in render.upkeep(store)))

    def test_a_shorter_reply(self) -> None:
        lines = [f"- [2026-01-05] line {n} " + "of many words " * 8 for n in range(34)]
        self.store()
        self.write("knowledge/long.md", lines)
        for reply, wanted in ((7_000, "REWRITE"), (5_000, "too long to REWRITE in one reply")):
            store = self.store(set_up=False, reply_chars=reply)
            item = next(i for i in render.upkeep(store) if "knowledge/long.md" in i)
            self.assertIn(wanted, item)
            self.assertEqual("too long" in item, reply == 5_000)
