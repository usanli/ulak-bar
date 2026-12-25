from __future__ import annotations

import hashlib
import os
import stat
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core import undo as undo_module
from ulak.core.policy import PathPolicy
from ulak.core.session import Session
from ulak.core.textfile import TextFileError, TextFileStore
from ulak.core.types import FileChange, UlakError
from ulak.core.undo import UndoOutcome, UndoStore
from ulak.platform.fileops import FileOpError

PROTECTED = (".git", ".ulak", "ulak.toml", ".ulakignore")
SECRET_PATTERNS = (".env", "*.pem")

# Bytes that a text round trip could change: BOM, CRLF, a lone CR, Turkish
# letters and no final newline.
ORIGINAL = b"\xef\xbb\xbfdef f():\r\n    return '\xc5\x9fey'\r\n\rlast"
EDITED = b"\xef\xbb\xbfdef f():\r\n    return 'yeni'\r\n\rlast"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def steps(store: UndoStore) -> list[str]:
    """Ids of the steps that changed files, ordered by their last change."""
    last = {change.step: change.seq for change in store._log().changes}
    return sorted(last, key=last.__getitem__)


class UndoTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        self.session = Session.create(
            self.root,
            mode="edit",
            backend="fake",
            task="Rename the helper",
            max_iterations=10,
            max_turns=20,
        )
        self.files = self._store()
        self.undo = UndoStore(self.session, self.files)

    def _store(self) -> TextFileStore:
        policy = PathPolicy(self.root, PROTECTED, SECRET_PATTERNS)
        return TextFileStore(self.root, policy, "", 60000)

    # Helpers that do what the applier does: snapshot, write, record.

    def put(self, rel: str, data: bytes) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def read(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def apply(self, turn: str, rel: str, data: bytes | None, level: int | None = None) -> None:
        before = self.undo.snapshot(rel)
        if data is None:
            os.unlink(self.root / rel)
            after = None
        else:
            self.put(rel, data)
            after = _sha(data)
        self.undo.record(
            turn, FileChange(path=rel, before_sha=before, after_sha=after, level=level)
        )

    def events(self, type: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.session.events() if type is None or e["type"] == type]


class SnapshotAndRecordTests(UndoTestCase):
    def test_snapshot_stores_bytes_and_returns_sha(self) -> None:
        self.put("a.py", ORIGINAL)
        sha = self.undo.snapshot("a.py")
        self.assertEqual(sha, _sha(ORIGINAL))
        assert sha is not None
        self.assertEqual(self.session.read_object(sha), ORIGINAL)

    def test_snapshot_of_missing_file_is_none(self) -> None:
        self.assertIsNone(self.undo.snapshot("new.py"))

    def test_snapshot_of_binary_file_keeps_bytes(self) -> None:
        data = b"\x00\x01\xff\r\n"
        self.put("img.bin", data)
        sha = self.undo.snapshot("img.bin")
        assert sha is not None
        self.assertEqual(self.session.read_object(sha), data)

    def test_record_logs_file_written_event(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED, level=2)
        [event] = self.events("file_written")
        self.assertEqual(event["turn"], "t1")
        self.assertEqual(event["path"], "a.py")
        self.assertEqual(event["before"], _sha(ORIGINAL))
        self.assertEqual(event["after"], _sha(EDITED))
        self.assertEqual(event["level"], 2)

    def test_record_logs_file_deleted_event(self) -> None:
        self.put("old.py", ORIGINAL)
        self.apply("t1", "old.py", None)
        [event] = self.events("file_deleted")
        self.assertEqual(event["turn"], "t1")
        self.assertEqual(event["before"], _sha(ORIGINAL))
        self.assertIsNone(event["after"])
        self.assertEqual(self.events("file_written"), [])

    def test_file_deleted_event_carries_diff_ref(self) -> None:
        # `ulak show --diff` finds the diff of a deletion through the event.
        self.put("old.py", ORIGINAL)
        before = self.undo.snapshot("old.py")
        os.unlink(self.root / "old.py")
        change = FileChange(path="old.py", before_sha=before, after_sha=None, note="n")
        self.undo.record("t1", change, diff_ref="turns/t1/diff-1.patch")
        [event] = self.events("file_deleted")
        self.assertEqual(event["diff_ref"], "turns/t1/diff-1.patch")
        self.assertIsNone(event["level"])
        self.assertEqual(event["note"], "n")

    def test_record_carries_diff_ref(self) -> None:
        self.put("a.py", ORIGINAL)
        before = self.undo.snapshot("a.py")
        self.put("a.py", EDITED)
        change = FileChange(path="a.py", before_sha=before, after_sha=_sha(EDITED))
        self.undo.record("t1", change, diff_ref="turns/t1/diff-1.patch")
        [event] = self.events("file_written")
        self.assertEqual(event["diff_ref"], "turns/t1/diff-1.patch")

    def test_record_refuses_turn_id_that_is_not_t_n(self) -> None:
        change = FileChange(path="a.py", before_sha=None, after_sha=_sha(b"x"))
        for bad in ("", "1", "u1", "t", "t1/x"):
            with self.subTest(turn=bad), self.assertRaises(UlakError):
                self.undo.record(bad, change)
        self.assertEqual(self.events("file_written"), [])

    def test_steps_with_changes_in_log_order(self) -> None:
        self.assertEqual(steps(self.undo), [])
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.apply("t3", "b.py", b"new\n")
        self.session.append_event("command_run", turn="t4", command="true")
        self.assertEqual(steps(self.undo), ["t1", "t3"])

    def test_duplicate_file_events_count_once(self) -> None:
        # An applier that also logs its own file_written event for the same
        # change must not make undo reverse the change twice.
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.session.append_event(
            "file_written",
            turn="t1",
            path="a.py",
            before=_sha(ORIGINAL),
            after=_sha(EDITED),
            level=0,
            diff_ref="turns/t1/diff-1.patch",
        )
        outcomes = self.undo.undo_step("t1", force=False)
        self.assertEqual([o.status for o in outcomes], ["restored"])
        self.assertEqual(self.read("a.py"), ORIGINAL)


class UndoStepTests(UndoTestCase):
    def test_undo_step_restores_bytes(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        outcomes = self.undo.undo_step("t1", force=False)
        self.assertEqual(len(outcomes), 1)
        outcome = outcomes[0]
        self.assertIsInstance(outcome, UndoOutcome)
        self.assertEqual((outcome.turn, outcome.path, outcome.status), ("t1", "a.py", "restored"))
        self.assertEqual(self.read("a.py"), ORIGINAL)
        self.assertEqual(sorted(os.listdir(self.root)), [".ulak", "a.py"])

    def test_undo_step_restores_every_file_of_the_step(self) -> None:
        self.put("a.py", ORIGINAL)
        self.put("src/b.txt", b"one\ntwo\n")
        self.apply("t1", "a.py", EDITED)
        self.apply("t1", "src/b.txt", b"one\n2\n")
        self.apply("t2", "c.txt", b"c\n")
        outcomes = self.undo.undo_step("t1", force=False)
        self.assertEqual(
            [(o.turn, o.path, o.status) for o in outcomes],
            [("t1", "src/b.txt", "restored"), ("t1", "a.py", "restored")],
        )
        self.assertEqual(self.read("a.py"), ORIGINAL)
        self.assertEqual(self.read("src/b.txt"), b"one\ntwo\n")
        self.assertEqual(self.read("c.txt"), b"c\n")

    def test_undo_created_file_deletes_it(self) -> None:
        self.apply("t1", "pkg/new.py", b"print('x')\n")
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "deleted")
        self.assertFalse((self.root / "pkg" / "new.py").exists())

    def test_undo_deleted_file_recreates_it(self) -> None:
        self.put("docs/old.md", ORIGINAL)
        self.apply("t1", "docs/old.md", None)
        self.assertFalse((self.root / "docs" / "old.md").exists())
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.read("docs/old.md"), ORIGINAL)

    def test_undo_deleted_file_recreates_missing_directory(self) -> None:
        self.put("gone/old.md", ORIGINAL)
        self.apply("t1", "gone/old.md", None)
        os.rmdir(self.root / "gone")
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.read("gone/old.md"), ORIGINAL)

    @unittest.skipIf(sys.platform == "win32", "POSIX file mode bits")
    def test_undo_deleted_file_keeps_mode(self) -> None:
        self.put("run.sh", b"#!/bin/sh\necho hi\n")
        os.chmod(self.root / "run.sh", 0o750)
        self.apply("t1", "run.sh", None)
        self.undo.undo_step("t1", force=False)
        self.assertEqual(stat.S_IMODE(os.stat(self.root / "run.sh").st_mode), 0o750)

    @unittest.skipIf(sys.platform == "win32", "POSIX file mode bits")
    def test_undo_restore_keeps_mode_of_existing_file(self) -> None:
        self.put("run.sh", b"#!/bin/sh\necho hi\n")
        os.chmod(self.root / "run.sh", 0o750)
        self.apply("t1", "run.sh", b"#!/bin/sh\necho bye\n")
        self.undo.undo_step("t1", force=False)
        self.assertEqual(stat.S_IMODE(os.stat(self.root / "run.sh").st_mode), 0o750)

    def test_undo_conflict_when_user_edited(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.put("a.py", b"user edit\n")
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "conflict")
        self.assertIn("t1", outcome.detail)
        self.assertEqual(self.read("a.py"), b"user edit\n")

    def test_undo_conflict_when_user_deleted_the_file(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        os.unlink(self.root / "a.py")
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "conflict")
        self.assertFalse((self.root / "a.py").exists())

    def test_undo_conflict_when_created_file_was_edited(self) -> None:
        self.apply("t1", "new.py", b"x = 1\n")
        self.put("new.py", b"x = 2\n")
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "conflict")
        self.assertEqual(self.read("new.py"), b"x = 2\n")

    def test_undo_conflict_when_deleted_file_came_back(self) -> None:
        self.put("old.py", ORIGINAL)
        self.apply("t1", "old.py", None)
        self.put("old.py", b"recreated by the user\n")
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "conflict")
        self.assertEqual(self.read("old.py"), b"recreated by the user\n")

    def test_undo_force_overwrites(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.put("a.py", b"user edit\n")
        [outcome] = self.undo.undo_step("t1", force=True)
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.read("a.py"), ORIGINAL)

    def test_undo_force_deletes_edited_created_file(self) -> None:
        self.apply("t1", "new.py", b"x = 1\n")
        self.put("new.py", b"x = 2\n")
        [outcome] = self.undo.undo_step("t1", force=True)
        self.assertEqual(outcome.status, "deleted")
        self.assertFalse((self.root / "new.py").exists())

    def test_undo_force_recreates_file_the_user_deleted(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        os.unlink(self.root / "a.py")
        [outcome] = self.undo.undo_step("t1", force=True)
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.read("a.py"), ORIGINAL)

    def test_undo_force_on_created_file_already_gone(self) -> None:
        self.apply("t1", "new.py", b"x = 1\n")
        os.unlink(self.root / "new.py")
        [outcome] = self.undo.undo_step("t1", force=True)
        self.assertEqual(outcome.status, "deleted")
        self.assertFalse((self.root / "new.py").exists())

    def test_undo_missing_snapshot_reported_and_file_left(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        os.unlink(self.session.dir / "objects" / _sha(ORIGINAL))
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "missing")
        self.assertEqual(self.read("a.py"), EDITED)

    def test_undo_step_without_changes_noop(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        count = len(self.events())
        self.assertEqual(self.undo.undo_step("t2", force=False), [])
        self.assertEqual(self.undo.undo_step("t2", force=True), [])
        self.assertEqual(len(self.events()), count)
        self.assertEqual(self.read("a.py"), EDITED)
        self.assertEqual(steps(self.undo), ["t1"])

    def test_undo_step_refuses_malformed_step_id(self) -> None:
        for bad in ("", "1", "x1", "t1 "):
            with self.subTest(step=bad), self.assertRaises(UlakError):
                self.undo.undo_step(bad, force=False)

    def test_undo_works_from_a_reloaded_session(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        loaded = Session.load(self.root, self.session.id)
        store = UndoStore(loaded, self._store())
        self.assertEqual(steps(store), ["t1"])
        [outcome] = store.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.read("a.py"), ORIGINAL)

    def test_undo_write_failure_raises_and_keeps_earlier_files_reversed(self) -> None:
        self.put("a.py", b"a0\n")
        self.put("b.py", b"b0\n")
        self.apply("t1", "a.py", b"a1\n")
        self.apply("t1", "b.py", b"b1\n")
        real = undo_module.fileops.atomic_write_bytes

        def fail_on_a(path: Any, data: bytes, *, mode: int | None = None) -> None:
            if Path(path).name == "a.py":
                raise FileOpError("read-only", reason="read_only", hint="clear it")
            real(path, data, mode=mode)

        patch = mock.patch.object(undo_module.fileops, "atomic_write_bytes", fail_on_a)
        with patch, self.assertRaises(TextFileError) as caught:
            self.undo.undo_step("t1", force=False)
        self.assertEqual(caught.exception.reason, "read_only")
        self.assertEqual(self.read("b.py"), b"b0\n")
        self.assertEqual(self.read("a.py"), b"a1\n")
        [event] = self.events("undo")
        self.assertEqual((event["path"], event["status"]), ("b.py", "restored"))

    def test_undo_twice_second_is_conflict(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.undo.undo_step("t1", force=False)
        [outcome] = self.undo.undo_step("t1", force=False)
        self.assertEqual(outcome.status, "conflict")
        self.assertEqual(self.read("a.py"), ORIGINAL)


class UndoSessionTests(UndoTestCase):
    def test_repeated_transition_in_one_turn_counts_each_time(self) -> None:
        a, b = b"A\n", b"B\n"
        self.put("x.py", a)
        self.apply("t1", "x.py", b)
        self.apply("t1", "x.py", a)
        self.apply("t1", "x.py", b)
        outcomes = self.undo.undo_step("t1", force=False)
        self.assertEqual([o.status for o in outcomes], ["restored"] * 3)
        self.assertEqual(self.read("x.py"), a)


class UndoLogTests(UndoTestCase):
    def test_undo_is_logged_and_undoable(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.apply("t1", "new.py", b"n\n")
        outcomes = self.undo.undo_step("t1", force=False)
        self.assertEqual({o.undo_id for o in outcomes}, {"u1"})
        logged = self.events("undo")
        self.assertEqual(len(logged), 2)
        by_path = {e["path"]: e for e in logged}
        self.assertEqual(by_path["a.py"]["step"], "u1")
        self.assertEqual(by_path["a.py"]["undone"], "t1")
        self.assertEqual(by_path["a.py"]["status"], "restored")
        self.assertEqual(by_path["a.py"]["before"], _sha(EDITED))
        self.assertEqual(by_path["a.py"]["after"], _sha(ORIGINAL))
        self.assertEqual(by_path["new.py"]["status"], "deleted")
        self.assertEqual(by_path["new.py"]["before"], _sha(b"n\n"))
        self.assertIsNone(by_path["new.py"]["after"])
        self.assertEqual(steps(self.undo), ["t1", "u1"])

        # Undo of the undo puts the step's result back, byte for byte.
        redo = self.undo.undo_step("u1", force=False)
        self.assertEqual(
            sorted((o.turn, o.path, o.status, o.undo_id) for o in redo),
            [("u1", "a.py", "restored", "u2"), ("u1", "new.py", "restored", "u2")],
        )
        self.assertEqual(self.read("a.py"), EDITED)
        self.assertEqual(self.read("new.py"), b"n\n")
        self.assertEqual(steps(self.undo), ["t1", "u1", "u2"])

        # And t1 can be undone again after the redo.
        self.undo.undo_step("t1", force=False)
        self.assertEqual(self.read("a.py"), ORIGINAL)
        self.assertFalse((self.root / "new.py").exists())

    def test_conflict_is_logged_but_is_not_a_change(self) -> None:
        self.put("a.py", ORIGINAL)
        self.apply("t1", "a.py", EDITED)
        self.put("a.py", b"user\n")
        self.undo.undo_step("t1", force=False)
        [event] = self.events("undo")
        self.assertEqual(event["status"], "conflict")
        self.assertEqual(event["before"], event["after"])
        self.assertEqual(steps(self.undo), ["t1"])

    def test_undo_ids_increase_across_stores(self) -> None:
        self.put("a.py", b"0\n")
        self.apply("t1", "a.py", b"1\n")
        self.put("a.py", b"user\n")
        self.undo.undo_step("t1", force=False)  # u1, conflict only
        store = UndoStore(Session.load(self.root, self.session.id), self._store())
        [outcome] = store.undo_step("t1", force=True)
        self.assertEqual(outcome.undo_id, "u2")

    def test_undo_events_hold_no_file_content(self) -> None:
        secret = "tok" + "en_" + "abcdef0123456789"
        self.put("a.py", f"key = '{secret}'\n".encode())
        self.apply("t1", "a.py", b"key = None\n")
        self.undo.undo_step("t1", force=False)
        log = (self.session.dir / "events.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(secret, log)


if __name__ == "__main__":
    unittest.main()
