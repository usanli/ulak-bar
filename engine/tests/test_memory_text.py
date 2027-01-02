"""Memory in the texts of a chat, and replies that only change memory."""

from __future__ import annotations

import re
import unittest

from tests.support.machine import (
    MachineRepo,
    MachineTestCase,
    default_config,
    give,
    raw,
    sizes,
)
from ulak.core import prompts
from ulak.core.loop import Finished, Prepared
from ulak.core.memory import render
from ulak.core.text import split_parts

DONE = "@@ DONE\nDone\n@@ END\n"
ADD = "@@ MEM ADD tools/a.md one fact\n"


class FirstTextTests(MachineTestCase):
    def put(self, rel: str, text: str) -> None:
        path = self.home / "memory" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")

    def many(self, count: int = 200) -> dict[str, str]:
        return {
            f"src{n // 10:02}/part{n:03}.py": f"def first_function_{n}():\n    pass\n" for n in range(count)
        }

    def test_sizes_of_the_fixed_texts(self) -> None:
        self.assertEqual(len(render.guide(300, "t1")), 1802)
        self.assertEqual(len(render.commands(300)), 466)
        self.assertEqual(len(render.again(300)), 1498)
        change = prompts.render("short_change", turn_id="t12", reply_chars="7,000")
        self.assertEqual(len(change), 297)
        look = prompts.render("short_look", turn_id="t12", reply_chars="7,000")
        self.assertEqual(len(look), 192)

    def test_empty(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"}, project="demo")
        repo.start()
        whole = repo.text()
        for part in (
            "`project/` this project (`projects/demo/`)", "### core/profile.md\n(empty;",
            "### core/rules.md\n(empty:", "### project/project.md: demo\n(new;",
            "### Other files\nNothing else yet.", "### Upkeep\nWhen my task allows, tidy memory:\n- ",
        ):  # fmt: skip
            self.assertIn(part, whole)
        plain = self.repo(files={"a.py": "x = 1\n"})
        plain.start()
        self.assertIn("for this folder, which has no project in memory", plain.text())
        self.assertNotIn("### project/", plain.text())

    def test_off(self) -> None:
        repo = self.repo(
            files=self.many(), config=sizes(default_config(**{"memory.enabled": False}), message=7200)
        )
        machine = repo.start()
        whole = repo.text()
        for word in ("MEM", "## Memory", "What memory holds", "NOTE", "## Notes"):
            self.assertNotIn(word, whole)
        self.assertEqual(len(split_parts([whole], 7200, "t1")), 1)
        give(machine, ADD)
        self.assertIn("memory is off", repo.text())
        self.assertNotIn("MEM FIND", repo.text())

    def test_parts_and_the_map(self) -> None:
        full = "- " + "Likes short words and plain answers a lot. " * 12
        cases = (
            ("edit", 7200, False, 2), ("ask", 7200, False, 1),
            ("edit", 7200, True, 2), ("ask", 7200, True, 2), ("edit", 5000, True, 3),
        )  # fmt: skip
        for mode, message, filled, parts in cases:
            with self.subTest(mode=mode, message=message, filled=filled):
                if filled:
                    self.put("core/profile.md", f"{full}\n{full.replace('Likes', 'Wants')}\n")
                    self.put("core/rules.md", "- Never push to the remote repository.\n" * 1)
                    self.put("projects/demo/project.md", f"## Status\n{full}\n{full}\n")
                repo = self.repo(
                    files=self.many(), mode=mode, project="demo",  # type: ignore[arg-type]
                    config=sizes(default_config(), message=message),
                )  # fmt: skip
                machine = repo.start()
                sent = machine.state.submission
                assert sent is not None
                self.assertEqual(len(sent.parts), parts)
                self.assertTrue(all(len(part) <= message for part in sent.parts))
                whole = repo.text()
                shown = re.search(r"^## Files\n.*?(?=\n\n## )", whole, re.M | re.S)
                assert shown is not None
                self.assertGreater(len(shown.group()), 600 if parts == 1 else 1000)
                if filled:
                    self.assertEqual(whole.count(full.strip()), 3)

    def test_secrets_are_not_sent(self) -> None:
        self.put("core/profile.md", "- token ghp_" + "a1B2c3D4e5" * 4 + "\n")
        repo = self.repo(files={"a.py": "x = 1\n"}, project="demo")
        repo.start()
        self.assertNotIn("ghp_a1B2", repo.text())


class LaterTextTests(MachineTestCase):
    def chat(self, mode: str = "edit", **more: object) -> MachineRepo:
        return self.repo(files={"a.py": "x = 1\n"}, mode=mode, project="demo", **more)

    def test_a_reply_of_only_memory_ends_the_message(self) -> None:
        for mode in ("edit", "auto", "ask"):
            with self.subTest(mode=mode):
                repo = self.chat(mode)
                name = f"tools/{mode}.md"
                change = f"@@ MEM CHANGE {name} one\nanother fact\n@@ END\n"
                ended = give(repo.start(), f"@@ MEM ADD {name} one fact\n{change}")
                assert isinstance(ended, Finished)
                self.assertEqual(ended.by, "memory")
                self.assertRegex(ended.summary, r"^memory: 2 changes$")
                again = repo.reload().tick()
                self.assertEqual(again, ended)

    def test_in_a_look_around_too_but_not_in_a_task(self) -> None:
        for mode, ends in (("ask", True), ("plan", True), ("edit", False), ("auto", False)):
            with self.subTest(mode=mode):
                repo = self.chat(mode)
                machine = repo.start()
                give(machine, "@@ READ a.py\n")
                found = give(machine, f"@@ MEM ADD tools/{mode}.md one fact\n")
                self.assertIsInstance(found, Finished if ends else Prepared)

    def test_done_with_memory(self) -> None:
        for block, ends in (
            (ADD + DONE, True),
            ("@@ MEM ADD project/project.md#status x is out\n" + DONE, True),
            ("@@ MEM ADD nowhere/x.md a fact\n" + DONE, False),
            ("@@ MEM ADD tools/b.md a fact\n@@ MEM READ tools/b.md\n", False),
        ):
            with self.subTest(block=block):
                found = give(self.chat().start(), block)
                if ends:
                    assert isinstance(found, Finished)
                    self.assertEqual(found.by, "done")
                else:
                    self.assertIsInstance(found, Prepared)

    def test_wrong_forms_get_the_memory_commands_only(self) -> None:
        lines = render.commands(300)
        for block in (
            "@@ MEM_ADD tools/a.md x\n", "@@ MEM ADD nowhere/x.md a fact\n",
            "@@ MEM CHANGE tools/a.md x\n",
        ):  # fmt: skip
            with self.subTest(block=block):
                repo = self.chat()
                give(repo.start(), block)
                self.assertIn(lines, repo.text())
                self.assertNotIn("## Commands", repo.text())
        repo = self.chat()
        give(repo.start(), f"@@ MEM ADD tools/a.md {'x' * 301}\n")
        self.assertNotIn(lines, repo.text())

    def test_the_same_broken_memory_command_does_not_stop_a_task(self) -> None:
        repo = self.chat()
        machine = repo.start()
        for _ in range(4):
            found = give(machine, "@@ MEM REWRITE tools/a.md\n- x\n")
            self.assertIsInstance(found, Prepared)
            self.assertIn("MEM REWRITE", repo.text())

    def test_a_refused_memory_block_does_not_hold_up_files(self) -> None:
        repo = self.chat()
        give(
            repo.start(),
            "@@ MEM REWRITE tools/x.md\n@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ REPLACE\nx = 2\n@@ END\n",
        )
        self.assertEqual(repo.read("a.py"), "x = 2\n")

    def test_a_placeholder_is_not_kept(self) -> None:
        repo = self.chat()
        machine = repo.start()
        give(machine, "@@ MEM ADD tools/a.md the key is __REDACTED_github_1__\n")
        self.assertIn("MEM ADD tools/a.md", repo.text())
        self.assertIn("refused", repo.text())
        self.assertFalse((self.home / "memory/tools/a.md").exists())

    def test_the_guide_again(self) -> None:
        repo = self.chat(max_turns=60)
        machine = repo.start()
        again = render.again(300)
        give(machine, ADD + "@@ READ a.py\n")
        seen, rules = [], []
        for turn in range(3, 23):
            give(machine, "@@ MEM READ tools/a.md\n" if turn == 21 else "@@ READ a.py\n")
            if again in repo.text():
                seen.append(turn)
            if "## Commands" in repo.text():
                rules.append(turn)
        self.assertEqual(seen, [11])
        self.assertEqual(rules, [22])

    def test_reading(self) -> None:
        repo = self.chat()
        machine = repo.start()
        give(machine, ADD + "@@ READ a.py\n")
        give(machine, "@@ MEM READ tools/a.md\n")
        self.assertRegex(repo.text(), r"MEM READ tools/a.md: 1 line, updated \d{4}-\d\d-\d\d\n````\n")
        self.assertIn("one fact", repo.text())

    def test_reading_in_parts(self) -> None:
        text = "\n".join(f"- line {n} {'words ' * 20}" for n in range(120)) + "\n"
        path = self.home / "memory/knowledge/long.md"
        path.parent.mkdir(parents=True)
        path.write_text(text)
        repo = self.chat(config=sizes(default_config(), message=7200))
        machine = repo.start()
        found: list[str] = []
        for part in range(1, 9):
            give(machine, f"@@ MEM READ knowledge/long.md {part}\n" if part > 1 else "@@ MEM READ knowledge/long.md\n")
            sent = machine.state.submission
            assert sent is not None
            self.assertEqual(len(sent.parts), 1)
            found += re.findall(r"^- line (\d+) ", repo.text(), re.M)
            if "Go on with" not in repo.text():
                break
        self.assertEqual(found, [str(n) for n in range(120)])
        give(machine, "@@ MEM READ knowledge/long.md 99\n")
        self.assertIn(f"{part}", repo.text())
        self.assertIn("refused", repo.text())

    def test_memory_and_file_in_one_text(self) -> None:
        path = self.home / "memory/knowledge/x.md"
        path.parent.mkdir(parents=True)
        path.write_text("".join(f"- {n} {'word ' * 18}\n" for n in range(30)))
        repo = self.chat(config=sizes(default_config(), message=7200))
        repo.write({"b.py": "".join(f"value_{n} = {n}  # {'note ' * 8}\n" for n in range(55))})
        machine = repo.start()
        give(machine, "@@ MEM READ knowledge/x.md\n@@ READ b.py\n")
        sent = machine.state.submission
        assert sent is not None
        self.assertEqual(len(sent.parts), 1)

    def test_a_file_command_for_memory_is_pointed_there(self) -> None:
        repo = self.chat()
        machine = repo.start()
        give(machine, "@@ READ core/profile.md\n@@ FIND tools/ word\n@@ READ nothing.md\n")
        self.assertIn("; for memory, use @@ MEM READ core/profile.md", repo.text())
        self.assertEqual(repo.text().count("for memory, use @@ MEM READ"), 1)

    def test_lines_taken_back_are_told_once(self) -> None:
        repo = self.chat()
        machine = repo.start()
        give(machine, ADD + "@@ READ a.py\n")
        with machine.memory.locked():
            machine.memory.history.set_up()
        give(machine, "@@ MEM ADD tools/a.md a second fact\n@@ READ a.py\n")
        with machine.memory.locked():
            lines = machine.memory.history.undo(repo.session.id, "t2")
            render.keep_note(machine.memory, repo.session.id, lines)
        give(machine, "@@ READ a.py\n")
        self.assertIn('gone from tools/a.md: a second fact', repo.text())
        give(machine, "@@ READ a.py\n")
        self.assertNotIn("gone from", repo.text())

    def test_unfenced(self) -> None:
        repo = self.chat()
        raw(repo.start(), "Fine.\n\n@@ REPLY t1\n@@ MEM ADD tools/a.md one fact\n")
        self.assertTrue((self.home / "memory/tools/a.md").exists())


if __name__ == "__main__":
    unittest.main()
