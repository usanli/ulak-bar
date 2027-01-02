from __future__ import annotations

import errno
import json
import os
import sys
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core.session import (
    Session,
    SessionState,
    SessionSummary,
    prune,
    sessions_dir,
)
from ulak.core.types import (
    ActionResult,
    CheckProject,
    CreateFile,
    DeleteFile,
    EditFile,
    FileChange,
    FindInFiles,
    Finish,
    Hunk,
    LedgerEntry,
    ListTree,
    ReadFile,
    ReportProgress,
    RewriteFile,
    RunCommand,
    SaveNote,
    Submission,
    UndoChange,
    UlakError,
)
from ulak.platform import fileops

T0 = datetime(2026, 10, 17, 10, 12, 33, tzinfo=UTC)


def _create(root: Path, now: datetime | None = T0, **overrides: Any) -> Session:
    args: dict[str, Any] = {
        "mode": "edit",
        "backend": "fake",
        "task": "Rename the helper",
        "max_iterations": 10,
        "max_turns": 20,
        "now": now,
    }
    args.update(overrides)
    return Session.create(root, **args)


def _all_actions() -> list[Any]:
    return [
        ReadFile(path="src/a.py", line_range=(3, 9)),
        ReadFile(block_index=2, path="b.py"),
        FindInFiles(scope="**/*.py", pattern=r"def \w+\("),
        ListTree(path="src", depth=2),
        ListTree(),
        RunCommand(command="python -m unittest"),
        EditFile(
            path="a.py",
            hunks=(Hunk(search="x = 1", replace="x = 2"), Hunk(search="", replace="y\r\nz")),
        ),
        CreateFile(path="n\u00fc.txt", content="\u015fey\n"),
        RewriteFile(path="r.txt", content=""),
        DeleteFile(path="old.txt"),
        CheckProject(),
        UndoChange(path="a.py"),
        SaveNote(text="use tabs"),
        ReportProgress(),
        ReadFile(path="a.py", part="add"),
        Finish(summary="done"),
    ]


def _rich_state(session_id: str) -> SessionState:
    results = [
        ActionResult(
            action=action,
            status="applied",
            summary=f"result {i}",
            detail="line 1\nline 2",
            detail_ref="turns/t1/run-1.txt" if i == 0 else None,
            changes=(
                FileChange(path="a.py", before_sha="0" * 64, after_sha="1" * 64, level=2, note="n"),
                FileChange(path="b.py", before_sha=None, after_sha=None),
            ),
            exit_code=0 if i == 0 else None,
            duration_s=1.25 if i == 0 else None,
        )
        for i, action in enumerate(_all_actions())
    ]
    return SessionState(
        session_id=session_id,
        mode="auto",
        backend="openai",
        task="Fix the \u00e7 bug",
        state="AWAITING_REPLY",
        turn=3,
        submission=Submission(
            turn_id="t3",
            parts=("part one", "part two"),
            part_index=1,
            fingerprint="f" * 64,
        ),
        iteration=2,
        turns_total=3,
        max_iterations=10,
        max_turns=20,
        pending_results=results,
        ledger={
            "a.py": LedgerEntry(sha256="2" * 64, turn_id="t1", partial=None),
            "b.py": LedgerEntry(sha256="3" * 64, turn_id="t2", partial=(10, 20)),
        },
        chat_turns=2,
        consumed_reply_hashes=["4" * 64],
        session_allow=["git status"],
        last_check_passed=False,
    )


def _permission_error(winerror: int) -> PermissionError:
    """A PermissionError that carries `winerror` on every platform."""
    if sys.platform == "win32":
        return PermissionError(None, "simulated", None, winerror)
    error = PermissionError(errno.EACCES, "simulated")
    error.winerror = winerror
    return error


class SessionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class CreateTests(SessionTestCase):
    def test_create_makes_layout(self) -> None:
        session = _create(self.root)
        self.assertEqual(session.dir, sessions_dir(self.root) / session.id)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(session.root, self.root)
        self.assertTrue((session.dir / "turns").is_dir())
        self.assertTrue((session.dir / "objects").is_dir())
        self.assertTrue((session.dir / "state.json").is_file())
        self.assertTrue((session.dir / "events.jsonl").is_file())
        state = json.loads((session.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["session_id"], session.id)
        self.assertEqual(state["state"], "NEW")
        self.assertEqual(session.state.mode, "edit")
        self.assertEqual(session.state.backend, "fake")
        self.assertEqual(session.state.task, "Rename the helper")
        self.assertEqual(session.state.max_iterations, 10)
        self.assertEqual(session.state.max_turns, 20)
        self.assertEqual(session.state.turn, 0)
        self.assertIsNone(session.state.submission)

    def test_session_id_format(self) -> None:
        session = _create(self.root)
        self.assertRegex(session.id, r"^\d{8}T\d{6}Z-[0-9a-f]{4}$")
        self.assertTrue(session.id.startswith("20261017T101233Z-"))

    def test_session_id_uses_utc(self) -> None:
        plus3 = timezone(timedelta(hours=3))
        session = _create(self.root, now=datetime(2026, 10, 17, 13, 12, 33, tzinfo=plus3))
        self.assertTrue(session.id.startswith("20261017T101233Z-"))

    def test_session_id_without_now(self) -> None:
        session = _create(self.root, now=None)
        self.assertRegex(session.id, r"^\d{8}T\d{6}Z-[0-9a-f]{4}$")

    def test_two_sessions_same_second_get_distinct_ids(self) -> None:
        ids = {_create(self.root).id for _ in range(5)}
        self.assertEqual(len(ids), 5)

    def test_failed_create_leaves_no_directory(self) -> None:
        real_write = fileops.atomic_write_bytes

        def fail_on_state(path: Path, data: bytes, **kwargs: Any) -> None:
            if path.name == "state.json":
                raise OSError("disk full")
            real_write(path, data, **kwargs)

        with (
            mock.patch.object(fileops, "atomic_write_bytes", side_effect=fail_on_state),
            self.assertRaises(OSError),
        ):
            Session.create(
                self.root,
                mode="edit",
                backend="fake",
                task="x",
                max_iterations=1,
                max_turns=1,
                now=T0,
            )
        sessions = sessions_dir(self.root)
        self.assertEqual(list(sessions.iterdir()) if sessions.exists() else [], [])

    def test_lone_surrogate_task_roundtrips(self) -> None:
        # A POSIX argv byte decoded with surrogateescape, and a broken UTF-16 pair.
        task = b"fix caf\xe9".decode("utf-8", "surrogateescape") + " \ud800"
        session = _create(self.root, task=task)
        loaded = Session.load(self.root, session.id)
        self.assertEqual(loaded.state.task, task)
        self.assertEqual([s.id for s in Session.list_sessions(self.root)], [session.id])
        (session.dir / "state.json").read_bytes().decode("utf-8")

    def test_created_event_logged(self) -> None:
        session = _create(self.root)
        events = list(session.events())
        self.assertEqual(events[0]["type"], "session_created")
        self.assertEqual(events[0]["seq"], 1)
        self.assertEqual(events[0]["ts"], "2026-10-17T10:12:33Z")


class StateTests(SessionTestCase):
    def test_state_roundtrip_with_submission(self) -> None:
        state = _rich_state("20261017T101233Z-abcd")
        data = state.to_json()
        text = json.dumps(data)
        rebuilt = SessionState.from_json(json.loads(text))
        self.assertEqual(rebuilt, state)
        self.assertIsInstance(rebuilt.submission, Submission)
        assert rebuilt.submission is not None
        self.assertEqual(rebuilt.submission.parts, ("part one", "part two"))
        self.assertIsInstance(rebuilt.pending_results[6].action, EditFile)
        self.assertIsInstance(rebuilt.ledger["b.py"], LedgerEntry)
        self.assertEqual(rebuilt.ledger["b.py"].partial, (10, 20))

    def test_state_roundtrip_through_disk(self) -> None:
        session = _create(self.root)
        session.state = _rich_state(session.id)
        session.save_state()
        loaded = Session.load(self.root, session.id)
        self.assertEqual(loaded.state, session.state)

    def test_state_roundtrip_minimal(self) -> None:
        session = _create(self.root)
        self.assertEqual(SessionState.from_json(session.state.to_json()), session.state)

    def test_unknown_action_type_rejected(self) -> None:
        data = _rich_state("20261017T101233Z-abcd").to_json()
        self.assertEqual(data["pending_results"][0]["action"]["type"], "ReadFile")
        data["pending_results"][0]["action"]["type"] = "Nope"
        with self.assertRaises(UlakError):
            SessionState.from_json(data)

    def test_a_chat_of_an_earlier_version_opens(self) -> None:
        state = _rich_state("20261017T101233Z-abcd")
        data = json.loads(json.dumps(state.to_json()))
        old_result = {
            "action": {"type": "AskUser", "call_id": "", "block_index": 3, "question": "Which?"},
            "status": "ok", "summary": "", "detail": "", "detail_ref": None, "changes": [],
            "exit_code": None, "duration_s": None,
        }  # fmt: skip
        for result in data["pending_results"]:
            result["action"]["call_id"] = ""
        data["pending_results"].append(old_result)
        data["submission"]["extra"] = {"kept": 1}
        data.update(
            state="NEEDS_USER", pending_question="Which?", dry_run=False, usage_total={},
            pinned=[], conversation=True, pending_images=[], rewind_note=None,
        )  # fmt: skip
        state.state = "APPLIED"
        self.assertEqual(SessionState.from_json(data), state)

    def test_from_json_rejects_bad_data(self) -> None:
        data = _rich_state("20261017T101233Z-abcd").to_json()
        missing = dict(data)
        del missing["turn"]
        with self.assertRaises(UlakError):
            SessionState.from_json(missing)
        wrong = dict(data)
        wrong["turn"] = "three"
        with self.assertRaises(UlakError):
            SessionState.from_json(wrong)
        bad_state = dict(data)
        bad_state["state"] = "RUNNING"
        with self.assertRaises(UlakError):
            SessionState.from_json(bad_state)

    def test_save_state_is_atomic(self) -> None:
        session = _create(self.root)
        session.state.turn = 1
        session.save_state()
        before = (session.dir / "state.json").read_bytes()

        real_replace = os.replace
        calls = {"n": 0}

        def failing_replace(src: Any, dst: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated failure")
            real_replace(src, dst)

        session.state.turn = 2
        with (
            mock.patch("os.replace", side_effect=failing_replace),
            self.assertRaises((OSError, UlakError)),
        ):
            session.save_state()
        self.assertEqual((session.dir / "state.json").read_bytes(), before)
        json.loads(before.decode("utf-8"))
        leftovers = [p.name for p in session.dir.iterdir() if "tmp" in p.name]
        self.assertEqual(leftovers, [])
        self.assertFalse((session.dir / "state.json.tmp").exists())

        with mock.patch("os.replace", side_effect=failing_replace):
            session.save_state()
        loaded = json.loads((session.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded["turn"], 2)
        self.assertEqual([p.name for p in session.dir.iterdir() if "tmp" in p.name], [])

    def test_save_state_retries_through_fileops(self) -> None:
        session = _create(self.root)
        real_replace = os.replace
        calls = {"n": 0}

        def busy_once(src: Any, dst: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise _permission_error(32)
            real_replace(src, dst)

        session.state.turn = 5
        with (
            mock.patch("os.replace", side_effect=busy_once),
            mock.patch.object(fileops, "_sleep") as sleeper,
        ):
            session.save_state()
        self.assertEqual(calls["n"], 2)
        sleeper.assert_called_once()
        loaded = json.loads((session.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded["turn"], 5)

    def test_state_json_is_utf8(self) -> None:
        session = _create(self.root, task="\u0130stanbul \u00e7a\u011f")
        raw = (session.dir / "state.json").read_bytes()
        self.assertIn("\u0130stanbul \u00e7a\u011f".encode(), raw)


class LoadTests(SessionTestCase):
    def test_load_roundtrip(self) -> None:
        session = _create(self.root)
        loaded = Session.load(self.root, session.id)
        self.assertEqual(loaded.id, session.id)
        self.assertEqual(loaded.dir, session.dir)
        self.assertEqual(loaded.state, session.state)

    def test_load_missing_session(self) -> None:
        with self.assertRaises(UlakError):
            Session.load(self.root, "20261017T101233Z-abcd")

    def test_load_rejects_bad_id(self) -> None:
        _create(self.root)
        for bad in ("..", "../x", "20261017T101233Z-ABCD", "x", ""):
            with self.assertRaises(UlakError):
                Session.load(self.root, bad)

    def test_load_corrupt_state(self) -> None:
        session = _create(self.root)
        (session.dir / "state.json").write_bytes(b"{not json")
        with self.assertRaises(UlakError):
            Session.load(self.root, session.id)


class EventTests(SessionTestCase):
    def test_events_sequence_and_order(self) -> None:
        session = _create(self.root)
        first = session.append_event("turn_prepared", turn="t1", parts=2)
        second = session.append_event("warning", message="\u015f\u00fc")
        third = session.append_event("sizes", turn="t1", sizes={"input": 5})
        self.assertEqual((first, second, third), (2, 3, 4))
        events = list(session.events())
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4])
        self.assertEqual(
            [e["type"] for e in events],
            ["session_created", "turn_prepared", "warning", "sizes"],
        )
        self.assertEqual(list(events[1])[:4], ["seq", "ts", "turn", "type"])
        self.assertEqual(events[1]["turn"], "t1")
        self.assertEqual(events[1]["parts"], 2)
        self.assertNotIn("turn", events[2])
        self.assertEqual(events[2]["message"], "\u015f\u00fc")
        self.assertEqual(events[3]["sizes"]["input"], 5)
        for event in events:
            self.assertRegex(event["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        raw = (session.dir / "events.jsonl").read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(len(raw.splitlines()), 4)

    def test_seq_continues_across_processes(self) -> None:
        session = _create(self.root)
        session.append_event("warning", message="a")
        loaded = Session.load(self.root, session.id)
        self.assertEqual(loaded.append_event("warning", message="b"), 3)
        self.assertEqual([e["seq"] for e in loaded.events()], [1, 2, 3])

    def test_two_session_objects_never_reuse_a_seq(self) -> None:
        # The gui and the shell can hold the same chat: each Session object
        # takes the seq after the last line on disk, not after its own last.
        session = _create(self.root)
        first = Session.load(self.root, session.id)
        second = Session.load(self.root, session.id)
        seqs = [
            (first if n % 2 == 0 else second).append_event("warning", message=str(n))
            for n in range(6)
        ]
        self.assertEqual(seqs, [2, 3, 4, 5, 6, 7])
        self.assertEqual([e["seq"] for e in second.events()], [1, 2, 3, 4, 5, 6, 7])
        # The object that created the session last appended seq 1.
        self.assertEqual(session.append_event("warning", message="x"), 8)
        self.assertEqual(first.append_event("warning", message="y"), 9)

    def test_stale_object_after_a_torn_tail_takes_the_next_seq(self) -> None:
        session = _create(self.root)
        stale = Session.load(self.root, session.id)
        session.append_event("warning", message="a")
        session.append_event("warning", message="b")
        with open(session.dir / "events.jsonl", "ab") as handle:
            handle.write(b'{"seq": 4, "ts": "2026')
        self.assertEqual(stale.append_event("warning", message="c"), 4)
        self.assertEqual([e["seq"] for e in stale.events()], [1, 2, 3, 4])
        self.assertEqual(session.append_event("warning", message="d"), 5)

    def test_seq_of_a_long_last_line_is_read(self) -> None:
        # The last line is longer than one block of the backward read.
        session = _create(self.root)
        stale = Session.load(self.root, session.id)
        self.assertEqual(session.append_event("warning", message="x" * 20000), 2)
        self.assertEqual(stale.append_event("warning", message="y"), 3)

    def test_unreadable_last_line_keeps_the_own_seq(self) -> None:
        session = _create(self.root)
        session.append_event("warning", message="a")
        with open(session.dir / "events.jsonl", "ab") as handle:
            handle.write(b"garbage\n")
        self.assertEqual(session.append_event("warning", message="b"), 3)

    def test_stale_object_after_an_unreadable_last_line_takes_the_next_seq(self) -> None:
        # The last line gives no seq, so the append scans the whole file
        # instead of falling back to the stale object's own last seq.
        for tail in (b"\n", b"garbage\n", b'{"seq": "x"}\n'):
            with self.subTest(tail=tail):
                session = _create(self.root)
                stale = Session.load(self.root, session.id)
                for name in ("a", "b", "c"):
                    session.append_event("warning", message=name)
                with open(session.dir / "events.jsonl", "ab") as handle:
                    handle.write(tail)
                self.assertEqual(stale.append_event("warning", message="d"), 5)
                self.assertEqual(session.append_event("warning", message="e"), 6)

    def test_reserved_field_names_rejected(self) -> None:
        session = _create(self.root)
        with self.assertRaises(ValueError):
            session.append_event("warning", seq=5)
        with self.assertRaises(ValueError):
            session.append_event("warning", ts="x")

    def test_torn_last_line_is_ignored_and_repaired(self) -> None:
        session = _create(self.root)
        with open(session.dir / "events.jsonl", "ab") as handle:
            handle.write(b'{"seq": 2, "ts": "2026')
        loaded = Session.load(self.root, session.id)
        self.assertEqual([e["seq"] for e in loaded.events()], [1])
        self.assertEqual(loaded.append_event("warning", message="x"), 2)
        self.assertEqual([e["seq"] for e in loaded.events()], [1, 2])

    def test_complete_json_tail_without_newline_is_torn(self) -> None:
        # An append cut just before its newline leaves a complete JSON object.
        session = _create(self.root)
        with open(session.dir / "events.jsonl", "ab") as handle:
            handle.write(b'{"seq": 2, "ts": "2026-10-17T10:12:33Z", "type": "warning"}')
        loaded = Session.load(self.root, session.id)
        self.assertEqual([e["seq"] for e in loaded.events()], [1])
        self.assertEqual(loaded.append_event("warning", message="x"), 2)
        self.assertEqual([e["seq"] for e in loaded.events()], [1, 2])

    def test_lone_surrogate_in_event_roundtrips(self) -> None:
        session = _create(self.root)
        seq = session.append_event("warning", message="half \ud800 pair")
        self.assertEqual(seq, 2)
        events = list(session.events())
        self.assertEqual(events[1]["message"], "half \ud800 pair")
        (session.dir / "events.jsonl").read_bytes().decode("utf-8")

    def test_corrupt_middle_line_raises(self) -> None:
        session = _create(self.root)
        with open(session.dir / "events.jsonl", "ab") as handle:
            handle.write(b"garbage\n")
        session.append_event("warning", message="x")
        with self.assertRaises(UlakError):
            list(session.events())


class PruneTests(SessionTestCase):
    def test_old_and_surplus_sessions_go_and_the_open_one_stays(self) -> None:
        made = [_create(self.root, now=T0 + timedelta(hours=n)) for n in range(54)]
        for n, session in enumerate(made):
            os.utime(session.dir / "state.json", (1_000_000 + n, 1_000_000 + n))
        gone = prune(self.root, made[0].id, now=1_000_100)
        self.assertEqual(sorted(gone), sorted(s.id for s in made[1:5]))
        self.assertTrue(made[0].dir.is_dir())
        gone = prune(self.root, made[0].id, now=1_000_050 + 90 * 86_400)
        self.assertEqual(len(gone), 45)
        self.assertEqual(len(Session.list_sessions(self.root)), 5)


class ListTests(SessionTestCase):
    def test_list_sessions_ignores_foreign_entries(self) -> None:
        a = _create(self.root)
        (sessions_dir(self.root) / "notes").mkdir()
        (sessions_dir(self.root) / "README.txt").write_bytes(b"x")
        # Shaped like an id but with an impossible date, holding a readable state.
        b = _create(self.root, now=T0 + timedelta(hours=1))
        bad_id = "20261399T999999Z-abcd"
        bad_dir = b.dir.parent / bad_id
        os.replace(b.dir, bad_dir)
        data = json.loads((bad_dir / "state.json").read_text(encoding="utf-8"))
        data["session_id"] = bad_id
        (bad_dir / "state.json").write_bytes(json.dumps(data).encode("utf-8"))
        self.assertEqual([s.id for s in Session.list_sessions(self.root)], [a.id])

    def test_same_second_sessions_listed_in_creation_order(self) -> None:
        created = [_create(self.root, now=T0) for _ in range(6)]
        summaries = Session.list_sessions(self.root)
        self.assertEqual([s.id for s in summaries], [c.id for c in reversed(created)])

    def test_list_sessions_sorted_newest_first(self) -> None:
        a = _create(self.root, now=T0)
        c = _create(self.root, now=T0 + timedelta(hours=2))
        b = _create(self.root, now=T0 + timedelta(hours=1))
        summaries = Session.list_sessions(self.root)
        self.assertEqual([s.id for s in summaries], [c.id, b.id, a.id])
        self.assertIsInstance(summaries[0], SessionSummary)
        self.assertEqual(summaries[0].created, T0 + timedelta(hours=2))
        self.assertEqual(summaries[0].mode, "edit")
        self.assertEqual(summaries[0].state, "NEW")
        self.assertEqual(summaries[0].turn, 0)

    def test_list_sessions_empty(self) -> None:
        self.assertEqual(Session.list_sessions(self.root), [])


class StorageTests(SessionTestCase):
    def test_turn_dir_creates(self) -> None:
        session = _create(self.root)
        path = session.turn_dir("t7")
        self.assertEqual(path, session.dir / "turns" / "t7")
        self.assertTrue(path.is_dir())
        self.assertEqual(session.turn_dir("t7"), path)

    def test_turn_dir_rejects_bad_ids(self) -> None:
        session = _create(self.root)
        for bad in ("../t1", "t", "7", "t1/..", ""):
            with self.assertRaises(UlakError):
                session.turn_dir(bad)

    def test_store_object_dedup(self) -> None:
        session = _create(self.root)
        data = b"line 1\r\nline 2\n\xff"
        first = session.store_object(data)
        second = session.store_object(data)
        self.assertEqual(first, second)
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(len(list((session.dir / "objects").iterdir())), 1)
        self.assertEqual(session.read_object(first), data)
        other = session.store_object(b"")
        self.assertNotEqual(other, first)
        self.assertEqual(session.read_object(other), b"")
        self.assertEqual(len(list((session.dir / "objects").iterdir())), 2)

    def test_read_object_rejects_bad_hash(self) -> None:
        session = _create(self.root)
        with self.assertRaises(UlakError):
            session.read_object("../state.json")
        with self.assertRaises(UlakError):
            session.read_object("0" * 64)

    def test_text_artifact_written_utf8(self) -> None:
        session = _create(self.root)
        text = "\u0130stanbul \u015fehri\r\nsecond line\n"
        rel = session.write_text_artifact("t2", "reply.txt", text)
        self.assertEqual(rel, "turns/t2/reply.txt")
        path = session.dir / "turns" / "t2" / "reply.txt"
        self.assertEqual(path.read_bytes(), text.encode("utf-8"))
        self.assertEqual(session.dir.joinpath(*rel.split("/")), path)

    def test_text_artifact_escapes_lone_surrogates(self) -> None:
        session = _create(self.root)
        rel = session.write_text_artifact("t1", "reply.txt", "a \ud800 b \u015f")
        raw = (session.dir / rel).read_bytes()
        self.assertEqual(raw.decode("utf-8"), "a \\ud800 b \u015f")

    def test_text_artifact_rejects_bad_names(self) -> None:
        session = _create(self.root)
        for bad in ("", ".", "..", "a/b.txt", "a\\b.txt", "../x.txt"):
            with self.assertRaises(UlakError):
                session.write_text_artifact("t1", bad, "x")


if __name__ == "__main__":
    unittest.main()
