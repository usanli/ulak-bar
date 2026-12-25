"""The step machine: from a reply to the next text."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

from tests.support.machine import (
    MachineRepo,
    MachineTestCase,
    ScriptedIO,
    check,
    default_config,
    give,
    raw,
    sizes,
)
from ulak.core.loop import (
    REPEATED_REFUSAL,
    Finished,
    Prepared,
    StepMachine,
    Stopped,
    WaitingForReply,
)
from ulak.core.types import UlakError

PY = f'"{sys.executable}"' if " " in sys.executable else sys.executable
PASS = f"{PY} --version"
FAIL = f"{PY} fail.py"
SECRET = "AKIA" + "IOSFODNN7EXAMPLF"
FILES = {"calc.py": "def add(a, b):\n    return a - b\n", "notes.txt": "one\ntwo\n"}
FAILING = {"fail.py": "raise SystemExit('boom %d' % 1)\n", **FILES}
READ = "@@ READ calc.py\n"
DONE = "@@ DONE\nFix add\n@@ END\n"


def edit(search: str, replace: str, path: str = "calc.py") -> str:
    return f"@@ EDIT {path}\n@@ SEARCH\n{search}\n@@ REPLACE\n{replace}\n@@ END\n"


FIX = edit("    return a - b", "    return a + b")
WRONG = edit("    return a * b", "    return a + b")


class ReplyTests(MachineTestCase):
    """Which replies are taken."""

    def refused(self, outcome: Any, *words: str) -> str:
        self.assertIsInstance(outcome, WaitingForReply)
        assert isinstance(outcome, WaitingForReply)
        for word in words:
            self.assertIn(word, outcome.message)
        return outcome.message

    def reasons(self, repo: MachineRepo) -> list[str]:
        return [e["reason"] for e in repo.events() if e["type"] == "reply_rejected"]

    def test_first_text_then_the_results(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.machine()
        self.assertEqual(machine.tick(), Prepared("t1", 1))
        self.assertTrue(repo.text().startswith(f"# ulak t1 (session {repo.session.id}, mode edit)"))
        self.assertEqual(give(machine, READ), Prepared("t2", 1))
        self.assertTrue(repo.text().startswith("# ulak t2\n\nREAD calc.py: 2 lines\n"))
        self.assertIn("    return a - b", repo.text())
        assert machine.applied is not None
        self.assertEqual([r.status for r in machine.applied.results], ["ok"])

    def test_no_reply_and_empty_reply(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        self.refused(machine.tick(), "ulak's own text t1")
        self.refused(raw(machine, "  \n "), "empty")
        self.assertEqual(self.reasons(repo), ["empty"])
        self.assertEqual(repo.load().state.state, "AWAITING_REPLY")

    def test_ulaks_own_text_is_never_carried_out(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        text = repo.text()
        for copied in (
            text,
            "\n" + text.replace("\n", "\r\n"),
            text.replace("# ulak", "ulak"),
            "You said: " + text,
            text[text.index("## Commands") :],
        ):
            with self.subTest(copied=copied[:30]):
                self.refused(raw(machine, copied), "own text")
        both = f"{text}\n@@ REPLY t1\n{FIX}"
        self.refused(raw(machine, both), "copy only the reply")
        self.assertEqual(repo.read("calc.py"), FILES["calc.py"])

    def test_text_of_another_chat(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        text = repo.text().replace(repo.session.id, "20260101T000000Z-0000")
        self.refused(raw(machine, text), "another chat")

    def test_a_text_title_inside_a_body_is_content(self) -> None:
        repo = self.repo(files=FILES)
        give(repo.start(), "@@ CREATE a.md\n# ulak t1 (session x, mode edit)\n@@ END\n")
        self.assertEqual(repo.read("a.md"), "# ulak t1 (session x, mode edit)\n")

    def test_reply_for_another_turn(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, READ)
        self.refused(give(machine, FIX, turn=1), "for t1", "t2 is open")
        self.assertEqual(self.reasons(repo), ["wrong_turn"])
        self.assertEqual(repo.read("calc.py"), FILES["calc.py"])

    def test_the_same_reply_twice(self) -> None:
        repo = self.repo(files=FILES, io=ScriptedIO(confirms=[False, True]))
        machine = repo.start()
        raw(machine, READ)  # without a REPLY line there is no turn to tell them apart
        self.refused(raw(machine, READ), "carried out already (t1)")
        self.assertEqual(self.reasons(repo), ["duplicate"])
        self.assertIsInstance(raw(machine, READ), Prepared)
        self.assertEqual(len(repo.io.confirm_prompts), 2)

    def test_text_without_commands_is_asked_about(self) -> None:
        repo = self.repo(files=FILES, io=ScriptedIO(confirms=[False, True]))
        machine = repo.start()
        message = self.refused(raw(machine, "The answer is 42."), "no commands", "The answer is 42")
        self.assertIn("Nothing was carried out", message)
        outcome = raw(machine, "The answer is 42.")
        self.assertEqual(outcome, Finished("The answer is 42."))
        self.assertEqual(repo.load().state.state, "IDLE")

    def test_a_reply_that_is_not_taken_is_not_stored(self) -> None:
        repo = self.repo(files=FILES, io=ScriptedIO(confirms=[False]))
        machine = repo.start()
        before = repo.session.redaction_map_path.read_bytes()
        raw(machine, f"private words {SECRET}")
        self.assertNotIn("private words", repo.session_files_text())
        self.assertEqual(repo.session.redaction_map_path.read_bytes(), before)

    def test_reply_another_session_took(self) -> None:
        repo = self.repo(files=FILES, io=ScriptedIO(confirms=[False, True]))
        machine = repo.start()
        give(machine, READ)
        digest = repo.load().state.consumed_reply_hashes[0]
        repo.session.state.consumed_reply_hashes.clear()
        machine.foreign_replies = {digest: "the chat of 10:00"}
        repo.session.state.submission = dataclasses.replace(
            repo.session.state.submission, turn_id="t1"
        )
        self.refused(give(machine, READ, turn=1), "the chat of 10:00")
        self.assertIsInstance(give(machine, READ, turn=1), Prepared)

    def test_damaged_blocks_are_reported_with_the_rules(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, "@@ EDIT calc.py\n@@ SEARCH\n    return a - b\n")
        text = repo.text()
        self.assertIn("block 1 (EDIT calc.py): truncated", text)
        self.assertIn("## Commands\n", text)
        self.assertEqual(repo.read("calc.py"), FILES["calc.py"])
        self.assertTrue(any("truncated" in note for note in repo.io.notes))

    def test_a_refused_block_holds_back_the_others_for_its_file(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        damaged = "@@ EDIT ./calc.py\n@@ SEARCH\ndef add(a, b):\n@@ END\n"
        give(machine, FIX, edit("one", "1", "notes.txt"), damaged)
        self.assertEqual(repo.read("calc.py"), FILES["calc.py"])
        self.assertEqual(repo.read("notes.txt"), "1\ntwo\n")
        self.assertIn("resend every block for this file", repo.text())


class PartTests(MachineTestCase):
    def start(self, **kwargs: Any) -> tuple[MachineRepo, StepMachine]:
        files = {"AGENTS.md": "a line of instructions\n" * 200, **FILES}
        repo = self.repo(files=files, config=sizes(default_config(), message=4000), **kwargs)
        machine = repo.machine()
        first = machine.tick()
        assert isinstance(first, Prepared)
        self.assertGreater(first.parts, 1)
        self.parts = first.parts
        return repo, machine

    def test_parts_go_one_by_one(self) -> None:
        repo, machine = self.start()
        for number in range(2, self.parts + 1):
            self.assertEqual(raw(machine, "@@ WAITING"), Prepared("t1", self.parts, number))
        submission = repo.load().state.submission
        assert submission is not None
        self.assertTrue(submission.parts[-1].startswith(f"# ulak t1, part {self.parts} of"))
        self.assertTrue(all(len(part) <= 4000 for part in submission.parts))
        self.assertIsInstance(raw(machine, "@@ WAITING"), WaitingForReply)
        self.assertEqual(give(machine, READ).turn_id, "t2")  # type: ignore[union-attr]

    def test_an_early_reply_is_ignored(self) -> None:
        repo, machine = self.start()
        self.assertEqual(give(machine, FIX), Prepared("t1", self.parts, 2))
        self.assertEqual(repo.read("calc.py"), FILES["calc.py"])
        self.assertIn("before all parts arrived", repo.io.notes[-1])

    def test_other_text_between_parts_is_asked_about(self) -> None:
        _, machine = self.start(io=ScriptedIO(confirms=[False, True]))
        self.assertIsInstance(raw(machine, "Sorry, I cannot."), WaitingForReply)
        self.assertEqual(raw(machine, "Understood."), Prepared("t1", self.parts, 2))


class ApplyTests(MachineTestCase):
    def test_edit_run_and_done_end_the_message(self) -> None:
        repo = self.repo(files=FILES, io=ScriptedIO(answers=["y"]))
        machine = repo.start()
        self.assertEqual(give(machine, FIX, f"@@ RUN {PASS}\n", DONE), Finished("Fix add"))
        self.assertEqual(repo.read("calc.py"), "def add(a, b):\n    return a + b\n")
        self.assertEqual(repo.load().state.state, "IDLE")
        self.assertEqual(repo.load().state.turn, 1)
        self.assertEqual(machine.tick(), Finished("Fix add"))
        self.assertEqual(repo.reload().tick(), Finished("Fix add"))

    def test_done_waits_for_what_the_model_must_see(self) -> None:
        for name, blocks, words in (
            ("failed command", (f"@@ RUN {FAIL}\n",), "boom 1"),
            ("refused edit", (WRONG,), "not_found"),
            ("asked for a file", (READ,), "return a - b"),
        ):
            with self.subTest(name=name):
                self.setUp()
                repo = self.repo(files=FAILING, io=ScriptedIO(answers=["y"]))
                self.assertEqual(give(repo.start(), *blocks, DONE), Prepared("t2", 1))
                self.assertIn(words, repo.text())
                self.assertNotIn("DONE:", repo.text())

    def test_run_answers(self) -> None:
        io = ScriptedIO(answers=["n", "a"])
        repo = self.repo(files=FILES, io=io)
        machine = repo.start()
        command = f"@@ RUN {PASS}\n"
        give(machine, command)
        self.assertIn("not run", repo.text())
        give(machine, command)
        self.assertIn("exit 0", repo.text())
        give(machine, command)
        self.assertEqual(len(io.ask_prompts), 2)
        self.assertTrue(io.ask_prompts[0].startswith(f"RUN {PASS}: "))
        self.assertEqual(repo.load().state.session_allow, [PASS])
        # Allowed for the session, so also in a new process.
        give(repo.reload(io=ScriptedIO()), command)
        self.assertIn("exit 0", repo.text())

    def test_nobody_to_ask(self) -> None:
        repo = self.repo(files=FILES)
        give(repo.start(), f"@@ RUN {PASS}\n@@ DELETE notes.txt\n")
        self.assertEqual(repo.text().count("not run"), 2)
        self.assertEqual(repo.read("notes.txt"), FILES["notes.txt"])

    def test_approval(self) -> None:
        delete, rewrite = "@@ DELETE big.txt\n", "@@ REWRITE big.txt\nx\n@@ END\n"
        big = {"big.txt": "line\n" * 600}
        for approval, block, asked in (
            ("ask", delete, 1),
            ("ask", rewrite, 1),
            ("ask", f"@@ RUN {PASS}\n", 1),
            ("most", delete, 1),
            ("most", rewrite, 0),
            ("most", f"@@ RUN {PASS}\n", 0),
            ("most", "@@ RUN rm big.txt\n", 1),
            ("auto", delete, 0),
            ("auto", rewrite, 0),
            ("auto", f"@@ RUN {PASS}\n", 0),
            ("auto", "@@ RUN git push --force\n", 0),
        ):
            with self.subTest(approval=approval, block=block):
                self.setUp()
                repo = self.repo(files=big)
                machine = repo.start()
                machine.approval = approval  # type: ignore[assignment]
                give(machine, block)
                prompts = repo.io.confirm_prompts + repo.io.ask_prompts
                self.assertEqual(len(prompts), asked)
                self.assertTrue(all(p.startswith(block[3:].split(" ")[0]) for p in prompts))

    def test_approval_never_opens_the_sandbox(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        machine.approval = "auto"
        outside = self.root.parent / f"{self.root.name}-outside.txt"
        give(
            machine,
            f"@@ CREATE ../{outside.name}\nx\n@@ END\n",
            "@@ CREATE .git/hooks/pre-commit\nx\n@@ END\n",
            "@@ CREATE .ulak/x\nx\n@@ END\n",
        )
        self.assertEqual(repo.text().count(": refused"), 3)
        self.assertFalse(outside.exists())
        self.assertFalse((self.root / ".git").exists())

    def test_modes_that_change_nothing(self) -> None:
        for mode in ("ask", "plan"):
            with self.subTest(mode=mode):
                self.setUp()
                repo = self.repo(files=FILES, mode=mode)
                machine = repo.start()
                self.assertNotIn("@@ EDIT", repo.text())
                give(machine, FIX, f"@@ RUN {PASS}\n", READ)
                self.assertIn(f"EDIT calc.py: not allowed in {mode} mode", repo.text())
                self.assertIn(f"RUN {PASS}: not allowed in {mode} mode", repo.text())
                self.assertIn("return a - b", repo.text())
                self.assertEqual(repo.read("calc.py"), FILES["calc.py"])
                self.assertEqual(give(machine, DONE), Finished("Fix add"))

    def test_checks_after_a_change(self) -> None:
        checks = (check("good", PASS), check("bad", FAIL), check("never", PASS))
        repo = self.repo(files=FAILING, checks=checks)
        machine = repo.start()
        self.assertIn("by itself", repo.text())
        give(machine, READ)
        self.assertNotIn("check_run", repo.event_types())
        self.assertIsInstance(give(machine, FIX, DONE), Prepared)
        names = [e["name"] for e in repo.events() if e["type"] == "check_run"]
        self.assertEqual(names, ["good", "bad"])
        self.assertIn("(check bad)", repo.text())
        self.assertIn("boom 1", repo.text())
        self.assertIs(repo.load().state.last_check_passed, False)

    def test_passing_checks_do_not_hold_back_done(self) -> None:
        repo = self.repo(files=FILES, checks=(check("good", PASS),))
        self.assertEqual(give(repo.start(), FIX, DONE), Finished("Fix add"))

    def test_chat_markup_in_a_write_is_pointed_out(self) -> None:
        repo = self.repo(files=FILES)
        give(repo.start(), edit("    return a - b", "    return a &lt; b"))
        self.assertIn("&lt;", repo.text().split("(Commands:")[0])
        self.assertTrue(any("adds" in note for note in repo.io.notes))


class LimitTests(MachineTestCase):
    def test_changes_since_the_last_message(self) -> None:
        for answer, outcome in ((True, Prepared), (False, Stopped), (None, Stopped)):
            with self.subTest(answer=answer):
                self.setUp()
                io = ScriptedIO(confirms=[answer])
                repo = self.repo(files=FILES, max_iterations=1, io=io)
                machine = repo.start()
                self.assertIsInstance(give(machine, READ), Prepared)
                self.assertIsInstance(give(machine, FIX), outcome)
                self.assertIn("1 replies changed files", io.confirm_prompts[0])

    def test_replies_since_the_last_message(self) -> None:
        repo = self.repo(files=FILES, max_turns=2)
        machine = repo.start()
        give(machine, READ)
        outcome = give(machine, READ, "@@ TREE\n")
        self.assertIsInstance(outcome, Stopped)
        # The next message has the whole allowance again.
        machine.add_user_message("go on")
        machine.tick()
        self.assertIn("return a - b", repo.text())
        self.assertIsInstance(give(machine, READ), Prepared)

    def test_the_same_refusal_again_and_again(self) -> None:
        repo = self.repo(files=FILES, max_iterations=20)
        machine = repo.start()
        give(machine, WRONG)
        self.assertNotIn("in a row", repo.text())
        give(machine, WRONG + "\n")
        self.assertIn("EDIT calc.py: not_found was refused 2 times in a row", repo.text())
        machine = repo.reload()
        give(machine, edit("    return a * b", "x", "./calc.py"))
        outcome = give(machine, WRONG + "\n\n")
        assert isinstance(outcome, Stopped)
        self.assertTrue(outcome.reason.startswith(REPEATED_REFUSAL), outcome.reason)
        ref = next(e["results"] for e in repo.events() if e["type"] == "refusal_repeated")
        self.assertIn("not_found", (repo.session.dir / ref).read_text(encoding="utf-8"))
        # Another message starts the count again.
        machine.add_user_message("try again")
        machine.tick()
        self.assertIsInstance(give(machine, WRONG), Prepared)
        self.assertNotIn("in a row", repo.text())

    def test_success_and_other_refusals_reset_the_count(self) -> None:
        repo = self.repo(files=FILES, max_iterations=20)
        machine = repo.start()
        for block in (WRONG, WRONG, FIX, WRONG, edit("nope", "x", "notes.txt"), WRONG, WRONG):
            self.assertIsInstance(give(machine, block), Prepared)


class ConversationTests(MachineTestCase):
    def test_next_message_goes_on_in_the_same_chat(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, FIX, DONE)
        machine.add_user_message("now\r\nthe notes")
        machine.add_user_message("please")
        machine = repo.reload()
        self.assertEqual(machine.tick(), Prepared("t2", 1))
        text = repo.text()
        self.assertTrue(text.startswith("# ulak t2\n\nEDIT calc.py: ok"))
        self.assertTrue(text.endswith("## My message\nnow\nthe notes\n\nplease\n"))
        self.assertNotIn("## Files", text)

    def test_when_a_message_is_refused(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        with self.assertRaisesRegex(UlakError, "finished with the current one"):
            machine.add_user_message("wait")
        give(machine, DONE)
        with self.assertRaisesRegex(UlakError, "empty"):
            machine.add_user_message(" \n")

    def test_a_secret_in_a_message(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, DONE)
        machine.add_user_message(f"use {SECRET}")
        machine.tick()
        self.assertNotIn(SECRET, repo.session_files_text())
        self.assertIn("__REDACTED_", repo.text())
        self.assertIn("redacted 1 value in your message", repo.io.notes[0])

    def test_mode_change_between_messages(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, DONE)
        machine.add_user_message("plan it", mode="plan")
        machine.tick()
        text = repo.text()
        self.assertTrue(text.startswith(f"# ulak t2 (session {repo.session.id}, mode plan)"))
        self.assertIn("We are in plan mode", text)
        self.assertNotIn("edit mode", text)
        self.assertNotIn("@@ EDIT", text)
        give(machine, READ)
        self.assertNotIn("plan mode", repo.text())

    def test_mode_change_while_a_text_waits(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        with self.assertRaises(UlakError):
            machine.set_mode("ask")
        give(machine, READ)
        machine.switch_mode("ask")
        self.assertEqual(machine.tick(), Prepared("t3", 1))
        text = repo.text()
        self.assertIn(", mode ask)", text)
        # What the dropped text held goes along.
        self.assertIn("return a - b", text)
        self.assertNotIn("## Files", text)

    def test_mode_change_before_the_first_reply(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        machine.switch_mode("ask")
        machine.tick()
        self.assertIn("## Files", repo.text())
        self.assertIn("mode ask)", repo.text().split("\n")[0])

    def test_new_chat(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, FIX, READ)
        machine.new_chat()
        self.assertEqual(machine.tick(), Prepared("t3", 1))
        text = repo.text()
        for part in ("## Files", "## So far", "Changed there: calc.py", "EDIT calc.py: ok"):
            self.assertIn(part, text)
        self.assertIn("return a + b", text)
        self.assertTrue(text.endswith("## My message\ndo the task\n"))

    def test_new_chat_while_a_message_waits_for_its_reply(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, DONE)
        machine.add_user_message("second message")
        machine.tick()
        machine.new_chat()
        machine.tick()
        self.assertTrue(repo.text().endswith("## My message\nsecond message\n"))
        self.assertIn("## So far", repo.text())


class StorageTests(MachineTestCase):
    def test_every_tick_can_go_on_in_a_new_process(self) -> None:
        repo = self.repo(files=FILES)
        repo.start()
        give(repo.reload(), READ)
        give(repo.reload(), FIX)
        self.assertEqual(repo.read("calc.py"), "def add(a, b):\n    return a + b\n")
        self.assertEqual(give(repo.reload(), DONE), Finished("Fix add"))

    def test_an_interrupted_reply_is_not_carried_out_twice(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()

        def crash() -> Any:
            raise KeyboardInterrupt

        machine._decide = crash  # type: ignore[method-assign]
        with self.assertRaises(KeyboardInterrupt):
            give(machine, FIX)
        self.assertEqual(repo.load().state.state, "APPLIED")
        self.assertEqual(repo.reload().tick(), Prepared("t2", 1))
        self.assertIn("EDIT calc.py: ok", repo.text())

    def test_events(self) -> None:
        repo = self.repo(files=FILES)
        give(repo.start(), FIX, DONE)
        wanted = (
            "turn_prepared", "part_placed", "reply_received", "file_written", "action_result",
            "state_changed",
        )  # fmt: skip
        types = [t for t in repo.event_types() if t in wanted]
        self.assertEqual([t for t in dict.fromkeys(types)][:3], list(wanted[:2]) + [types[2]])
        self.assertEqual(set(types), set(wanted))
        self.assertEqual(types[-1], "state_changed")

    def test_a_file_the_model_knows(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, READ, "@@ READ notes.txt\n")
        give(machine, FIX)
        self.assertNotIn("Not as you last saw", repo.text())
        repo.write({"notes.txt": "three\n"})
        give(machine, "@@ TREE\n")
        self.assertIn("READ before you EDIT: notes.txt", repo.text())
        give(machine, "@@ TREE\n", "\n")
        self.assertNotIn("READ before you EDIT", repo.text())


class RedactionTests(MachineTestCase):
    FILES = {"conf.py": f'KEY = "{SECRET}"\nPORT = 1\n'}

    def placeholder(self, repo: MachineRepo) -> str:
        line = next(line for line in repo.text().split("\n") if line.startswith("KEY = "))
        return line[len('KEY = "') : -1]

    def test_a_secret_goes_out_as_a_placeholder_and_comes_back(self) -> None:
        repo = self.repo(files=self.FILES)
        machine = repo.start()
        give(machine, "@@ READ conf.py\n")
        mark = self.placeholder(repo)
        self.assertTrue(mark.startswith("__REDACTED_"), mark)
        self.assertIn("redaction", repo.event_types())
        old = f'KEY = "{mark}"\nPORT = 1'
        give(repo.reload(), edit(old, old.replace("PORT = 1", "PORT = 2"), "conf.py"))
        self.assertEqual(repo.read("conf.py"), f'KEY = "{SECRET}"\nPORT = 2\n')
        self.assertNotIn(SECRET, repo.session_files_text())

    def test_a_placeholder_outside_a_body_is_refused(self) -> None:
        repo = self.repo(files=self.FILES)
        machine = repo.start()
        give(machine, "@@ READ conf.py\n")
        machine.approval = "auto"
        give(machine, f"@@ RUN echo {self.placeholder(repo)}\n")
        self.assertIn("placeholder", repo.text())
        self.assertNotIn("command_run", repo.event_types())

    def test_a_secret_in_a_reply_and_in_output(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        machine.approval = "auto"
        give(machine, f"@@ RUN echo {SECRET}\n", f"@@ CREATE a.txt\n{SECRET}\n@@ END\n")
        self.assertEqual(repo.read("a.txt"), f"{SECRET}\n")
        self.assertNotIn(SECRET, repo.session_files_text())
        self.assertIn("exit 0", repo.text())

    def test_block_mode_makes_no_text(self) -> None:
        config = default_config(**{"redact.mode": "block"})
        repo = self.repo(files=self.FILES, config=config)
        machine = repo.start()
        with self.assertRaisesRegex(UlakError, "conf.py holds a detected secret"):
            give(machine, "@@ READ conf.py\n")
        self.assertNotIn(SECRET, repo.session_files_text())

    def test_secret_files_are_not_sent(self) -> None:
        config = default_config(**{"redact.extra_secret_files": ["*.vault"]})
        files = {".env": "A=1\n", "x.vault": "hidden\n", **FILES}
        repo = self.repo(files=files, config=config)
        machine = repo.start()
        self.assertNotIn("x.vault", repo.text())
        give(machine, "@@ READ x.vault\n@@ READ .env\n@@ FIND ** hidden\n")
        self.assertNotIn("A=1", repo.text())
        self.assertNotIn("1: hidden", repo.text())

    def test_the_map_is_private(self) -> None:
        repo = self.repo(files=self.FILES)
        give(repo.start(), "@@ READ conf.py\n")
        path: Path = repo.session.redaction_map_path
        self.assertTrue(json.loads(path.read_text(encoding="utf-8")))
        if sys.platform != "win32":
            self.assertEqual(path.stat().st_mode & 0o077, 0)
