"""Looking at, undoing and committing what a chat changed."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from tests.support.app import AppTestCase
from tests.support.machine import default_config
from ulak.app.review import ReviewError
from ulak.app.session import AppSession
from ulak.core.gitcommit import commit_files
from ulak.core.gitinfo import find_git
from ulak.core.types import UlakError

GIT = find_git(None)
EDIT = "@@ EDIT util.py\n@@ SEARCH\n{old}\n@@ REPLACE\n{new}\n@@ END\n"
CREATE = "@@ CREATE {path}\n{text}\n@@ END\n"
DONE = "@@ DONE\n{text}\n@@ END\n"
FIRST, SECOND, THIRD = "def helper(x):", "def add_one(x):", "def plus_one(x):"


class ReviewCase(AppTestCase):
    """A chat in which nothing is asked."""

    def setUp(self) -> None:
        super().setUp()
        self.start = (self.root / "util.py").read_bytes()
        self.turn = 0

    def chat(self) -> AppSession:
        session = self.make(default_config(**{"commands.approval": "auto"}))
        session.submit("message", {"text": "go"})
        self.open_turn(session)
        return session

    def open_turn(self, session: AppSession) -> None:
        self.turn += 1
        self.request(session, f"t{self.turn}")

    def reply(self, session: AppSession, body: str) -> None:
        session.submit("reply", {"text": f"````\n@@ REPLY t{self.turn}\n{body}````\n"})
        if "@@ DONE" in body:
            self.wait(session, lambda s: not s["busy"] and s["phase"] == "ready")
            session.submit("message", {"text": "next"})
        self.open_turn(session)

    def change(self, session: AppSession, old: str, new: str, more: str = "") -> None:
        self.reply(session, EDIT.format(old=old, new=new) + more)

    def files(self, review: dict[str, Any], group: str = "files") -> list[str]:
        return [entry["path"] for entry in review[group]]

    def undo(self, session: AppSession, what: str = "all", **more: Any) -> dict[str, Any]:
        return session.review_action({"action": "undo", "what": what, **more})

    def text(self, path: str = "util.py") -> str:
        return (self.root / path).read_text(encoding="utf-8")


class UndoTest(ReviewCase):
    def test_the_changes_of_a_chat_with_their_diffs(self) -> None:
        session = self.chat()
        self.assertEqual(session.review()["files"], [])
        self.change(session, FIRST, SECOND, CREATE.format(path="new.py", text="x = 1"))
        review = session.review()
        self.assertEqual(self.files(review), ["util.py", "new.py"])
        util, new = review["files"]
        self.assertEqual((util["status"], util["added"], util["removed"]), ("modified", 1, 1))
        self.assertIn("-def helper(x):\n+def add_one(x):", util["diff"])
        self.assertTrue(util["diff"].startswith("@@ "))
        self.assertEqual((new["status"], new["added"]), ("created", 1))
        self.assertTrue(util["undo"] and util["last"] and new["last"])
        self.assertIsNone(review["git"])
        self.assertFalse(util["commit"])

    def test_undo_all_and_bring_back(self) -> None:
        session = self.chat()
        self.change(session, FIRST, SECOND, CREATE.format(path="new.py", text="x = 1"))
        self.change(session, SECOND, THIRD)
        done = self.undo(session)
        self.assertEqual((self.root / "util.py").read_bytes(), self.start)
        self.assertFalse((self.root / "new.py").exists())
        self.assertEqual(done["review"]["files"], [])
        self.assertIn("- new.py (the file is gone)\n- util.py\n", done["note"])
        redo = done["review"]["redo"]
        self.assertEqual(redo["files"], 2)
        back = session.review_action({"action": "redo", "step": redo["step"]})
        self.assertIn(THIRD, self.text())
        self.assertEqual(self.text("new.py"), "x = 1\n")
        self.assertIsNone(back["note"])
        self.assertIsNone(back["review"]["redo"])
        self.assertEqual(self.files(back["review"]), ["util.py", "new.py"])
        # Brought back, it can be undone once more.
        self.undo(session)
        self.assertEqual((self.root / "util.py").read_bytes(), self.start)

    def test_the_last_step_then_the_one_before(self) -> None:
        session = self.chat()
        self.change(session, FIRST, SECOND)
        self.change(session, SECOND, THIRD)
        self.undo(session, "step")
        self.assertIn(SECOND, self.text())
        done = self.undo(session, "step")
        self.assertEqual((self.root / "util.py").read_bytes(), self.start)
        # Two undos in a row are one text for the chat.
        self.assertEqual(done["note"].count("- util.py"), 1)

    def test_one_file_of_several(self) -> None:
        session = self.chat()
        self.change(session, FIRST, SECOND, CREATE.format(path="new.py", text="x = 1"))
        done = self.undo(session, "files", paths=["new.py"])
        self.assertEqual(self.files(done["review"]), ["util.py"])
        self.assertIn(SECOND, self.text())
        self.assertNotIn("util.py", done["note"])

    def test_a_file_changed_afterwards_is_left_alone_unless_forced(self) -> None:
        session = self.chat()
        self.change(session, FIRST, SECOND, CREATE.format(path="new.py", text="x = 1"))
        mine = self.text() + "# mine\n"
        (self.root / "util.py").write_text(mine, encoding="utf-8", newline="\n")
        self.assertTrue(session.review()["files"][0]["later"])
        done = self.undo(session)
        status = {entry["path"]: entry["status"] for entry in done["files"]}
        self.assertEqual(status, {"util.py": "conflict", "new.py": "deleted"})
        self.assertEqual(self.text(), mine)
        done = self.undo(session, "files", paths=["util.py"], force=True)
        self.assertEqual((self.root / "util.py").read_bytes(), self.start)
        # Even that loses nothing.
        session.review_action({"action": "redo", "step": done["review"]["redo"]["step"]})
        self.assertEqual(self.text(), mine)

    def test_the_chat_goes_on_after_an_undo(self) -> None:
        session = self.chat()
        self.change(session, FIRST, SECOND)
        self.undo(session)
        self.assertTrue(session.poll(0, -1, 0)["state"]["waiting"])
        self.change(session, FIRST, THIRD)
        review = session.review()
        self.assertIn(THIRD, self.text())
        self.assertIsNone(review["redo"])
        self.assertIn("+def plus_one", review["files"][0]["diff"])

    def test_bad_requests(self) -> None:
        session = self.chat()
        for payload in ({"action": "x"}, {"action": "undo", "what": "x"}):
            with self.subTest(payload=payload), self.assertRaises(ReviewError):
                session.review_action(payload)
        with self.assertRaises(ReviewError):
            session.review_action({"action": "redo", "step": "u1"})
        self.change(session, FIRST, SECOND)
        with self.assertRaises(ReviewError):
            session.review_action({"action": "commit", "stamps": {"util.py": "x"}, "message": "m"})


@unittest.skipIf(GIT is None, "git is not installed")
class CommitTest(ReviewCase):
    def setUp(self) -> None:
        super().setUp()
        config = self.root.parent / "gitconfig"
        config.write_text(
            "[user]\n\tname = Test\n\temail = test@example.invalid\n"
            "[init]\n\tdefaultBranch = main\n",
            encoding="utf-8",
        )
        os.environ.update(
            GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull
        )

    def git(self, *args: str) -> str:
        done = subprocess.run(
            [str(GIT), *args], cwd=self.root, capture_output=True, encoding="utf-8", check=False
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def repo(self) -> None:
        self.git("init", "-q")
        self.write(".gitignore", ".ulak/\n*.log\n")
        self.write("notes.txt", "one\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")

    def write(self, path: str, text: str) -> None:
        (self.root / path).write_text(text, encoding="utf-8", newline="\n")

    def commit(
        self, session: AppSession, message: str = "", only: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        review = session.review()
        entries = [*review["files"], *review["others"]] if only else review["files"]
        stamps = {e["path"]: e["stamp"] for e in entries if not only or e["path"] in only}
        return session.review_action(
            {"action": "commit", "stamps": stamps, "message": message or review["message"]}
        )

    def test_a_commit_holds_these_files_only_and_empties_the_list(self) -> None:
        self.repo()
        self.write("notes.txt", "one\ntwo\n")
        self.write("staged.txt", "s\n")
        self.git("add", "staged.txt")
        session = self.chat()
        self.change(
            session,
            FIRST,
            SECOND,
            CREATE.format(path='"yeni ğ[1].py"', text="x = 1")
            + DONE.format(text="Rename helper to add_one."),
        )
        review = session.review()
        self.assertEqual(review["git"], {"branch": "main", "merging": False})
        self.assertEqual(review["message"], "Rename helper to add_one")
        self.assertEqual(self.files(review, "others"), ["notes.txt", "staged.txt"])
        self.assertTrue(all(entry["before"] for entry in review["others"]))
        done = self.commit(session)
        self.assertIsNone(done["failed"])
        self.assertEqual(
            self.git("log", "-1", "--format=%h %s"), f"{done['commit']} {review['message']}"
        )
        self.assertEqual(
            self.git("-c", "core.quotepath=off", "show", "--format=", "--name-only").split("\n"),
            ["util.py", "yeni ğ[1].py"],
        )
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "staged.txt")
        self.assertEqual(done["review"]["files"], [])
        self.assertEqual(self.files(done["review"], "others"), ["notes.txt", "staged.txt"])

        # What comes later is shown and undone against the commit.
        self.change(session, SECOND, THIRD)
        self.assertIn("-def add_one", session.review()["files"][0]["diff"])
        self.assertEqual(session.review()["message"], "Update util.py")
        self.undo(session)
        self.assertIn(SECOND, self.text())
        self.assertEqual(self.git("status", "--porcelain", "util.py"), "")

    def test_a_deleted_file_and_one_left_out(self) -> None:
        self.repo()
        session = self.chat()
        self.change(session, FIRST, SECOND, "@@ DELETE notes.txt\n")
        self.assertEqual(session.review()["message"], "Update util.py and 1 more file")
        done = self.commit(session, "Drop the notes", only=("notes.txt",))
        self.assertIsNone(done["failed"])
        self.assertEqual(self.files(done["review"]), ["util.py"])
        self.assertEqual(self.git("ls-files", "notes.txt"), "")

    def test_the_first_commit_of_a_repository(self) -> None:
        self.git("init", "-q")
        session = self.chat()
        self.change(session, FIRST, SECOND)
        self.assertIsNone(self.commit(session, "First")["failed"])
        self.assertEqual(self.git("ls-files"), "util.py")

    @unittest.skipIf(sys.platform == "win32", "the hook is a shell script")
    def test_a_hook_that_refuses(self) -> None:
        self.repo()
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(
            '#!/bin/sh\nprintf "\\033[31mE501\\033[0m line too long\\n"\n'
            'echo "literal=$GIT_LITERAL_PATHSPECS"\nexit 1\n',
            encoding="utf-8",
        )
        hook.chmod(0o755)
        session = self.chat()
        self.change(session, FIRST, SECOND, CREATE.format(path="new.py", text="x = 1"))
        before = self.git("status", "--porcelain")
        done = self.commit(session)
        self.assertIsNone(done["commit"])
        self.assertIn("E501 line too long\nliteral=", done["failed"])
        self.assertNotIn("literal=1", done["failed"])
        self.assertIn("E501", done["note"])
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual(self.files(done["review"]), ["util.py", "new.py"])

    def test_an_unfinished_merge_is_reported_and_not_committed(self) -> None:
        self.repo()
        self.git("checkout", "-qb", "other")
        self.write("notes.txt", "b\n")
        self.git("commit", "-qam", "b")
        self.git("checkout", "-q", "main")
        self.write("notes.txt", "m\n")
        self.git("commit", "-qam", "m")
        merge = [str(GIT), "merge", "other"]
        subprocess.run(merge, cwd=self.root, capture_output=True, check=False)
        session = self.chat()
        self.change(session, FIRST, SECOND)
        self.assertTrue(session.review()["git"]["merging"])
        self.assertIsNone(self.commit(session, "x", only=("util.py",))["commit"])

    @unittest.skipIf(sys.platform == "win32", "the hook is a shell script")
    def test_a_hook_that_hangs_is_stopped_and_a_detached_head_commits(self) -> None:
        self.repo()
        self.git("checkout", "-q", "--detach")
        session = self.chat()
        self.change(session, FIRST, SECOND)
        self.assertEqual(session.review()["git"]["branch"], "")
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nsleep 60\n", encoding="utf-8")
        hook.chmod(0o755)
        result = commit_files(self.root, ["util.py"], "m", timeout=1)
        self.assertIsNone(result.commit)
        self.assertIn("stopped after 1 seconds", result.said)
        hook.unlink()
        self.assertIsNone(self.commit(session, "again")["failed"])

    def test_files_changed_since_they_were_shown_are_not_committed(self) -> None:
        self.repo()
        session = self.chat()
        self.change(session, FIRST, SECOND)
        stamps = {e["path"]: e["stamp"] for e in session.review()["files"]}
        self.write("util.py", "other\n")
        with self.assertRaises(ReviewError) as caught:
            session.review_action({"action": "commit", "stamps": stamps, "message": "x"})
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.git("log", "--format=%s"), "start")

    def test_work_from_before_the_chat_in_the_same_file_is_marked(self) -> None:
        self.repo()
        self.write("util.py", "# mine\n" + self.text())
        session = self.chat()
        self.change(session, FIRST, SECOND)
        entry = session.review()["files"][0]
        self.assertTrue(entry["before"])
        self.assertNotIn("+# mine", entry["diff"].split("\n"))

    def test_a_commit_made_elsewhere_and_an_ignored_file(self) -> None:
        self.repo()
        session = self.chat()
        self.change(session, FIRST, SECOND, CREATE.format(path="run.log", text="x"))
        self.git("commit", "-qam", "by hand")
        review = session.review()
        self.assertEqual(self.files(review), ["run.log"])
        self.assertFalse(review["files"][0]["commit"])

    def test_other_changes_have_a_diff_when_asked(self) -> None:
        self.repo()
        session = self.chat()
        make = "type nul" if sys.platform == "win32" else "printf 2"
        self.reply(session, f"@@ RUN {make} > made.txt\n")
        self.write("notes.txt", "one\ntwo\n")
        self.write("ulak.toml", "")
        self.write(".ulakignore", "")
        self.assertEqual(self.files(session.review(), "others"), ["notes.txt", "made.txt"])
        notes = session.review_action({"action": "diff", "path": "notes.txt"})
        self.assertIn("+two", notes["diff"])
        made = session.review_action({"action": "diff", "path": "made.txt"})
        self.assertEqual(made["status"], "created")
        for path in ("util.py", "../x", str(Path(__file__))):
            with self.subTest(path=path), self.assertRaises(ReviewError):
                session.review_action({"action": "diff", "path": path})

    def test_a_subfolder_of_a_repository(self) -> None:
        self.git("init", "-q", "..")
        session = self.chat()
        self.change(session, FIRST, SECOND)
        self.assertIsNone(self.commit(session, "Sub", only=("util.py",))["failed"])
        self.assertEqual(self.git("ls-files"), "util.py")


class BusyTest(ReviewCase):
    def test_nothing_is_undone_while_a_reply_is_carried_out(self) -> None:
        session = self.chat()
        self.change(session, FIRST, SECOND)
        session.submit("approval", {"approval": "ask"})
        session.submit("reply", {"text": f"@@ REPLY t{self.turn}\n@@ RUN echo x\n"})
        data = self.wait(session, lambda s: s["prompt"] is not None)
        with self.assertRaises(UlakError):
            self.undo(session)
        session.answer(data["state"]["prompt"]["id"], "n")
        self.open_turn(session)
        self.undo(session)
        self.assertEqual((self.root / "util.py").read_bytes(), self.start)


if __name__ == "__main__":
    unittest.main()
