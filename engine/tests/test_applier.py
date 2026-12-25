from __future__ import annotations

import codecs
import hashlib
import os
import subprocess
import sys
import time
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.links import symlink_or_skip
from tests.support.results import result_text
from tests.support.tempdir import TemporaryDirectory
from ulak.core.edit.applier import (
    Applier,
    FilePlan,
    markup_warning,
    unified_diff,
)
from ulak.core.policy import PathPolicy, Policies, ResolvedPath
from ulak.core.redact.redactor import Redactor
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import Session
from ulak.core.textfile import TextFile, TextFileStore
from ulak.core.types import (
    Action,
    ActionResult,
    CreateFile,
    DeleteFile,
    EditFile,
    FileChange,
    Hunk,
    RewriteFile,
)
from ulak.core.undo import UndoStore
from ulak.platform.fileops import FileOpError
from ulak.platform.paths import filesystem_is_case_insensitive

PROTECTED = (".git", ".ulak", "ulak.toml", ".ulakignore")


def _fake_token() -> str:
    # Built at run time so no complete token-shaped literal is in the repository.
    return "gh" + "p_" + "Ab3" * 12


class FakeUndo:
    """Records snapshot and record calls; snapshots read the bytes on disk."""

    def __init__(self, session: Session, files: TextFileStore, log: list[str]) -> None:
        self.session = session
        self.files = files
        self.log = log
        self.snapshots: dict[str, bytes | None] = {}
        self.records: list[tuple[str, FileChange]] = []
        self.diff_refs: list[str | None] = []

    def snapshot(self, rel: str) -> str | None:
        resolved = self.files.policy.resolve(rel)
        self.log.append(f"snapshot {resolved.rel}")
        try:
            data = resolved.abs.read_bytes()
        except FileNotFoundError:
            self.snapshots[resolved.rel] = None
            return None
        self.snapshots[resolved.rel] = data
        return self.session.store_object(data)

    def record(self, turn_id: str, change: FileChange, *, diff_ref: str | None = None) -> None:
        self.log.append(f"record {change.path}")
        self.records.append((turn_id, change))
        self.diff_refs.append(diff_ref)


class SpyStore(TextFileStore):
    """A TextFileStore that logs every write and delete."""

    log: list[str]

    def write(
        self,
        rel: str,
        new_lines: Sequence[str],
        template: TextFile,
        line_map: Sequence[int | None],
    ) -> TextFile:
        self.log.append(f"write {rel}")
        return super().write(rel, new_lines, template, line_map)

    def write_new(self, rel: str, text: str, newline: Any) -> TextFile:
        self.log.append(f"write {rel}")
        return super().write_new(rel, text, newline)

    def delete(self, rel: str) -> None:
        self.log.append(f"delete {rel}")
        super().delete(rel)


class ApplierTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.policy = PathPolicy(self.root, PROTECTED, SECRET_FILE_PATTERNS)
        self.policies = Policies(path=self.policy, command=None, mode=None)
        self.log: list[str] = []
        self.files = SpyStore(self.root, self.policy, "", 1_000_000)
        self.files.log = self.log
        self.session = Session.create(
            self.root,
            mode="edit",
            backend="fake",
            task="test",
            max_iterations=5,
            max_turns=15,
        )
        self.session.state.turn = 3
        self.undo = FakeUndo(self.session, self.files, self.log)
        self.redactor = Redactor(
            enabled=True,
            mode="placeholder",
            disabled=(),
            allow_paths=(),
            entropy=False,
            map_path=None,
        )
        self.prompts: list[str] = []

    # Helpers

    def write(self, rel: str, data: bytes | str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path

    def read(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def applier(
        self,
        *,
        confirm: Callable[[str], bool | None] | None = None,
        confirm_delete: bool = True,
        confirm_rewrite_over: int = 200,
        **extra: Any,
    ) -> Applier:
        answer: Callable[[str], bool | None] = confirm or (lambda prompt: None)

        def recording_confirm(prompt: str) -> bool | None:
            self.prompts.append(prompt)
            return answer(prompt)

        return Applier(
            self.root,
            self.policies,
            self.undo,  # type: ignore[arg-type]
            self.files,
            recording_confirm,
            confirm_delete,
            confirm_rewrite_over,
            redactor=self.redactor,
            **extra,
        )

    def run_actions(self, actions: Sequence[Action], **options: Any) -> list[ActionResult]:
        applier = self.applier(**options)
        return applier.commit(applier.plan(actions))

    @staticmethod
    def edit(path: str, *pairs: tuple[str, str], block: int = 1) -> EditFile:
        hunks = tuple(Hunk(search=s, replace=r) for s, r in pairs)
        return EditFile(path=path, hunks=hunks, block_index=block)

    def events(self, type_: str) -> list[dict[str, Any]]:
        return [e for e in self.session.events() if e["type"] == type_]


class ApplyBasicsTest(ApplierTestCase):
    def test_single_edit_applied_and_result(self) -> None:
        self.write("src/util.py", "import os\n\ndef helper(x):\n    return x + 1\n")
        before_sha = hashlib.sha256(self.read("src/util.py")).hexdigest()
        action = self.edit("src/util.py", ("def helper(x):", "def add_one(x):"))
        results = self.run_actions([action])
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertIs(result.action, action)
        self.assertEqual(result.status, "applied")
        self.assertEqual(result_text(result), "applied, 1 hunk")
        self.assertEqual(
            self.read("src/util.py"), b"import os\n\ndef add_one(x):\n    return x + 1\n"
        )
        after_sha = hashlib.sha256(self.read("src/util.py")).hexdigest()
        self.assertEqual(len(result.changes), 1)
        change = result.changes[0]
        self.assertEqual(change.path, "src/util.py")
        self.assertEqual(change.before_sha, before_sha)
        self.assertEqual(change.after_sha, after_sha)
        self.assertEqual(change.level, 1)
        self.assertEqual(self.undo.records, [("t3", change)])
        self.assertEqual(self.undo.diff_refs, ["turns/t3/diff-1.patch"])

    def test_plan_is_pure(self) -> None:
        self.write("a.txt", "one\ntwo\n")
        applier = self.applier()
        plans = applier.plan([self.edit("a.txt", ("one", "uno"))])
        self.assertEqual(self.read("a.txt"), b"one\ntwo\n")
        self.assertEqual(self.log, [])
        self.assertEqual(len(plans), 1)
        plan = plans[0]
        self.assertIsInstance(plan, FilePlan)
        self.assertEqual(plan.path, "a.txt")
        self.assertIsNotNone(plan.original)
        self.assertEqual(plan.new_lines, ("uno", "two"))
        self.assertEqual(plan.line_map, (None, 1))

    def test_second_hunk_fails_file_untouched(self) -> None:
        original = b"alpha\nbeta\ngamma\n"
        self.write("a.txt", original)
        action = self.edit("a.txt", ("alpha", "ALPHA"), ("delta", "DELTA"))
        [result] = self.run_actions([action])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, not_found")
        self.assertIn("hunk 2", result.detail)
        self.assertIn("search text not found", result.detail)
        self.assertEqual(self.read("a.txt"), original)
        self.assertEqual(self.undo.records, [])
        self.assertNotIn("write a.txt", self.log)

    def test_blank_search_hunk_names_next_step(self) -> None:
        self.write("a.txt", b"alpha\n")
        [result] = self.run_actions([self.edit("a.txt", ("  ", "x"))])
        self.assertEqual(result_text(result), "refused, malformed")
        self.assertIn("the SEARCH has no non-blank line", result.detail)
        self.assertIn("copy at least one non-blank line of the file into it", result.detail)

    def test_two_blocks_same_file_second_refused_first_skipped(self) -> None:
        original = b"alpha\nbeta\n"
        self.write("a.txt", original)
        first = self.edit("a.txt", ("alpha", "ALPHA"), block=1)
        second = self.edit("a.txt", ("missing", "x"), block=2)
        results = self.run_actions([first, second])
        self.assertEqual([r.status for r in results], ["skipped", "refused"])
        self.assertIs(results[0].action, first)
        self.assertIs(results[1].action, second)
        # The exact text of the summary.
        self.assertEqual(results[0].summary, "not written: block 2 for this file was refused")
        self.assertEqual(
            result_text(results[0]), "skipped, not written: block 2 for this file was refused"
        )
        self.assertIn("resend every block", results[0].detail)
        self.assertEqual(self.read("a.txt"), original)
        self.assertEqual(self.undo.records, [])

    def test_two_files_one_refused_other_applied(self) -> None:
        self.write("a.txt", "alpha\n")
        self.write("b.txt", "beta\n")
        results = self.run_actions(
            [
                self.edit("a.txt", ("nothing here", "x"), block=1),
                self.edit("b.txt", ("beta", "BETA"), block=2),
            ]
        )
        self.assertEqual([r.status for r in results], ["refused", "applied"])
        self.assertEqual(self.read("a.txt"), b"alpha\n")
        self.assertEqual(self.read("b.txt"), b"BETA\n")
        self.assertEqual([c.path for _, c in self.undo.records], ["b.txt"])

    def test_results_follow_action_order(self) -> None:
        self.write("a.txt", "alpha\n")
        self.write("b.txt", "beta\n")
        actions = [
            self.edit("b.txt", ("beta", "BETA"), block=1),
            self.edit("a.txt", ("alpha", "ALPHA"), block=2),
            self.edit("b.txt", ("BETA", "B2"), block=3),
        ]
        results = self.run_actions(actions)
        self.assertEqual([r.action for r in results], actions)
        self.assertEqual(self.read("b.txt"), b"B2\n")


class CreateRewriteDeleteTest(ApplierTestCase):
    def test_create_writes_file(self) -> None:
        [result] = self.run_actions(
            [CreateFile(path="pkg/new.py", content="a = 1\nb = 2\n", block_index=1)],
            newline="\r\n",
        )
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("pkg/new.py"), b"a = 1\r\nb = 2\r\n")
        change = result.changes[0]
        self.assertIsNone(change.before_sha)
        self.assertEqual(change.after_sha, hashlib.sha256(self.read("pkg/new.py")).hexdigest())
        self.assertEqual(self.undo.snapshots, {"pkg/new.py": None})

    def test_create_keeps_trailing_blank_line(self) -> None:
        [result] = self.run_actions([CreateFile(path="n.txt", content="a\n\n", block_index=1)])
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("n.txt"), b"a\n\n")

    def test_create_existing_refused(self) -> None:
        self.write("a.txt", "alpha\n")
        [result] = self.run_actions([CreateFile(path="a.txt", content="x\n", block_index=1)])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertEqual(self.read("a.txt"), b"alpha\n")

    def test_create_case_collision_refused(self) -> None:
        if not filesystem_is_case_insensitive(self.root):
            self.skipTest("the file system of the temporary directory is case-sensitive")
        self.write("readme.md", "hello\n")
        [result] = self.run_actions(
            [CreateFile(path="README.md", content="x\n", block_index=1)], case_insensitive=True
        )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertIn(
            "readme.md already exists and differs from README.md only in case", result.detail
        )
        self.assertEqual(self.read("readme.md"), b"hello\n")

    def test_create_case_collision_names_both_when_resolve_gives_disk_case(self) -> None:
        # C1: on Windows realpath returns the case stored on disk, so the
        # resolved path of README.md ends in readme.md. The detail must
        # still name the requested path and the existing one.
        self.write("readme.md", "hello\n")
        real_resolve = self.policy.resolve

        def disk_case(raw: str, *, for_write: bool = False) -> ResolvedPath:
            resolved = real_resolve(raw, for_write=for_write)
            on_disk = resolved.abs.parent / resolved.abs.name.lower()
            return ResolvedPath(rel=resolved.rel, abs=on_disk, warning=resolved.warning)

        with mock.patch.object(self.policy, "resolve", disk_case):
            [result] = self.run_actions(
                [CreateFile(path="README.md", content="x\n", block_index=1)],
                case_insensitive=True,
            )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertIn(
            "readme.md already exists and differs from README.md only in case", result.detail
        )
        self.assertEqual(self.read("readme.md"), b"hello\n")

    def test_create_case_collision_check_uses_listing(self) -> None:
        # The listing check alone, as on a case-insensitive volume of a
        # case-sensitive system: forced on, it refuses a name that differs
        # only in case even where exists() says no.
        self.write("readme.md", "hello\n")
        [result] = self.run_actions(
            [CreateFile(path="README.md", content="x\n", block_index=1)], case_insensitive=True
        )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertIn(
            "readme.md already exists and differs from README.md only in case", result.detail
        )

    def link(self, rel: str, target: str) -> None:
        """A file link at `rel` to `target` (relative to the link's directory)."""
        symlink_or_skip(self, target, self.root / rel)

    def test_create_over_link_to_case_twin_is_plain_exists(self) -> None:
        # C1 round 2: the requested name is a link whose target's name is a
        # case twin of it in another directory. There is no case twin next
        # to the requested name, so the plain exists message applies.
        self.write("sub/Link.md", "hello\n")
        self.link("link.md", os.path.join("sub", "Link.md"))
        [result] = self.run_actions(
            [CreateFile(path="link.md", content="x\n", block_index=1)], case_insensitive=True
        )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertIn("link.md already exists; use EDIT or REWRITE", result.detail)
        self.assertNotIn("only in case", result.detail)
        self.assertEqual(self.read("sub/Link.md"), b"hello\n")

    def test_create_over_link_ignores_case_twin_beside_target(self) -> None:
        # C1 round 2: the link's target directory holds an unrelated case
        # twin of the requested name; only the requested directory counts.
        self.write("sub/target.md", "hello\n")
        self.write("sub/Link.md", "other\n")
        self.link("docs/link.md", os.path.join("..", "sub", "target.md"))
        [result] = self.run_actions(
            [CreateFile(path="docs/link.md", content="x\n", block_index=1)],
            case_insensitive=True,
        )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertIn("docs/link.md already exists; use EDIT or REWRITE", result.detail)
        self.assertNotIn("only in case", result.detail)

    def test_create_case_twin_of_a_link_names_the_link(self) -> None:
        # C1 round 2: the case twin next to the requested name is itself a
        # link; the detail names that entry, not the link's target.
        self.write("sub/x.md", "hello\n")
        self.link("link.md", os.path.join("sub", "x.md"))
        [result] = self.run_actions(
            [CreateFile(path="LINK.md", content="x\n", block_index=1)], case_insensitive=True
        )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, exists")
        self.assertIn("link.md already exists and differs from LINK.md only in case", result.detail)
        self.assertEqual(self.read("sub/x.md"), b"hello\n")

    def test_rewrite_missing_refused(self) -> None:
        [result] = self.run_actions([RewriteFile(path="nope.txt", content="x\n", block_index=1)])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, missing")
        self.assertFalse((self.root / "nope.txt").exists())

    def test_rewrite_keeps_encoding_bom_eol(self) -> None:
        self.write("bom.txt", codecs.BOM_UTF8 + b"one\r\ntwo\r\nthree\r\n")
        [result] = self.run_actions(
            [RewriteFile(path="bom.txt", content="uno\ndos\n", block_index=1)]
        )
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("bom.txt"), codecs.BOM_UTF8 + b"uno\r\ndos\r\n")

    def test_rewrite_keeps_fallback_encoding(self) -> None:
        turkish = "\u015f\u011f\u00fc\u0130\u00f6\u00e7"
        self.files = SpyStore(self.root, self.policy, "cp1254", 1_000_000)
        self.files.log = self.log
        self.undo.files = self.files
        self.write("tr.txt", ("eski " + turkish + "\n").encode("cp1254"))
        [result] = self.run_actions(
            [RewriteFile(path="tr.txt", content="yeni " + turkish + "\n", block_index=1)]
        )
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("tr.txt"), ("yeni " + turkish + "\n").encode("cp1254"))

    def test_edit_unencodable_character_refused(self) -> None:
        self.files = SpyStore(self.root, self.policy, "cp1254", 1_000_000)
        self.files.log = self.log
        self.undo.files = self.files
        original = "eski \u015f\n".encode("cp1254")
        self.write("tr.txt", original)
        [result] = self.run_actions(
            [self.edit("tr.txt", ("eski \u015f", "yeni \u4e2d"))]  # CJK is not in cp1254
        )
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, encoding_error")
        self.assertEqual(self.read("tr.txt"), original)

    def test_rewrite_large_requires_confirmation(self) -> None:
        original = "".join(f"line {i}\n" for i in range(5)).encode()
        self.write("big.txt", original)
        action = RewriteFile(path="big.txt", content="short\n", block_index=1)
        [result] = self.run_actions([action], confirm_rewrite_over=3)
        self.assertEqual(result.status, "needs_confirmation")
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("big.txt", self.prompts[0])
        # The question says what the new content is and where the diff is.
        self.assertIn("replace all 5 lines of this file with 1 new line", self.prompts[0])
        self.assertIn("5 lines removed, 1 added", self.prompts[0])
        self.assertEqual(self.read("big.txt"), original)

        self.prompts.clear()
        [result] = self.run_actions([action], confirm_rewrite_over=3, confirm=lambda p: True)
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("big.txt"), b"short\n")

    def test_rewrite_question_is_fast_for_repetitive_files(self) -> None:
        # The counts of the question took minutes on a long file
        # of changed lines separated by blank lines (a quadratic diff).
        lines = 20000
        original = "".join(f"line {i}\n\n" for i in range(lines)).encode()
        self.write("big.txt", original)
        content = "".join(f"changed {i}\n\n" for i in range(lines))
        action = RewriteFile(path="big.txt", content=content, block_index=1)
        started = time.monotonic()
        [result] = self.run_actions([action], confirm_rewrite_over=3)
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual(result.status, "needs_confirmation")
        self.assertIn(f"{lines} lines removed, {lines} added", self.prompts[0])

    def test_rewrite_small_needs_no_confirmation(self) -> None:
        self.write("small.txt", "a\nb\nc\n")
        [result] = self.run_actions(
            [RewriteFile(path="small.txt", content="x\n", block_index=1)],
            confirm_rewrite_over=3,
        )
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.prompts, [])

    def test_delete_confirmation_none_gives_needs_confirmation(self) -> None:
        self.write("a.txt", "alpha\n")
        [result] = self.run_actions([DeleteFile(path="a.txt", block_index=1)])
        self.assertEqual(result.status, "needs_confirmation")
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("a.txt", self.prompts[0])
        self.assertTrue((self.root / "a.txt").exists())
        self.assertEqual(self.undo.records, [])

    def test_delete_confirmation_no_gives_needs_confirmation(self) -> None:
        self.write("a.txt", "alpha\n")
        [result] = self.run_actions(
            [DeleteFile(path="a.txt", block_index=1)], confirm=lambda p: False
        )
        self.assertEqual(result.status, "needs_confirmation")
        self.assertTrue((self.root / "a.txt").exists())

    def test_delete_confirmed_deletes_and_records(self) -> None:
        self.write("a.txt", "alpha\n")
        sha = hashlib.sha256(b"alpha\n").hexdigest()
        [result] = self.run_actions(
            [DeleteFile(path="a.txt", block_index=1)], confirm=lambda p: True
        )
        self.assertEqual(result.status, "applied")
        self.assertFalse((self.root / "a.txt").exists())
        change = result.changes[0]
        self.assertEqual((change.before_sha, change.after_sha), (sha, None))
        self.assertEqual(self.undo.records, [("t3", change)])

    def test_delete_without_confirm_delete(self) -> None:
        self.write("a.txt", "alpha\n")
        [result] = self.run_actions([DeleteFile(path="a.txt", block_index=1)], confirm_delete=False)
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.prompts, [])
        self.assertFalse((self.root / "a.txt").exists())

    def test_delete_missing_refused(self) -> None:
        [result] = self.run_actions([DeleteFile(path="gone.txt", block_index=1)])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, missing")
        self.assertEqual(self.prompts, [])

    def test_confirmation_not_asked_when_file_refused(self) -> None:
        self.write("a.txt", "alpha\n")
        results = self.run_actions(
            [
                DeleteFile(path="a.txt", block_index=1),
                CreateFile(path="a.txt", content="x\n", block_index=2),
            ]
        )
        self.assertEqual([r.status for r in results], ["skipped", "refused"])
        self.assertEqual(self.prompts, [])

    def test_edit_binary_refused(self) -> None:
        self.write("data.bin", b"\x00\x01\x02")
        [result] = self.run_actions([self.edit("data.bin", ("x", "y"))])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, binary")


class SamePathTest(ApplierTestCase):
    def _blocks(self, first: str, second: str) -> list[Action]:
        def make(kind: str, block: int) -> Action:
            if kind == "EDIT":
                return self.edit("a.txt", ("alpha", "ALPHA"), block=block)
            if kind == "CREATE":
                return CreateFile(path="a.txt", content="new\n", block_index=block)
            if kind == "REWRITE":
                return RewriteFile(path="a.txt", content="whole\n", block_index=block)
            return DeleteFile(path="a.txt", block_index=block)

        return [make(first, 1), make(second, 2)]

    def test_same_path_combinations(self) -> None:
        # EDIT then EDIT is the one allowed combination.
        self.write("a.txt", "alpha\nbeta\n")
        results = self.run_actions(
            [
                self.edit("a.txt", ("alpha", "ALPHA"), block=1),
                self.edit("a.txt", ("beta", "BETA"), block=2),
            ]
        )
        self.assertEqual([r.status for r in results], ["applied", "applied"])
        self.assertEqual(self.read("a.txt"), b"ALPHA\nBETA\n")

        cases = [
            ("CREATE", "EDIT", False),
            ("EDIT", "REWRITE", True),
            ("REWRITE", "EDIT", True),
            ("EDIT", "DELETE", True),
            ("DELETE", "CREATE", True),
            ("CREATE", "CREATE", False),
            ("REWRITE", "REWRITE", True),
            ("DELETE", "EDIT", True),
            ("EDIT", "CREATE", True),
        ]
        for first, second, exists in cases:
            with self.subTest(first=first, second=second):
                path = self.root / "a.txt"
                if exists:
                    self.write("a.txt", "alpha\n")
                elif path.exists():
                    path.unlink()
                before = path.read_bytes() if exists else None
                self.prompts.clear()
                results = self.run_actions(self._blocks(first, second), confirm=lambda p: True)
                self.assertEqual(results[1].status, "refused")
                self.assertEqual(result_text(results[1]), "refused, conflicting")
                self.assertEqual(results[0].status, "skipped")
                self.assertEqual(
                    results[0].summary, "not written: block 2 for this file was refused"
                )
                if exists:
                    self.assertEqual(path.read_bytes(), before)
                else:
                    self.assertFalse(path.exists())

    def test_edit_then_edit_uses_in_memory_result(self) -> None:
        self.write("a.txt", "alpha\nbeta\n")
        results = self.run_actions(
            [
                self.edit("a.txt", ("alpha", "ALPHA"), block=1),
                self.edit("a.txt", ("ALPHA\nbeta", "ALPHA\nBETA"), block=2),
            ]
        )
        self.assertEqual([r.status for r in results], ["applied", "applied"])
        self.assertEqual(self.read("a.txt"), b"ALPHA\nBETA\n")
        # One write and one record for the file.
        self.assertEqual(self.log.count("write a.txt"), 1)
        self.assertEqual(len(self.undo.records), 1)

    def test_same_file_through_different_spellings(self) -> None:
        self.write("src/a.txt", "alpha\n")
        results = self.run_actions(
            [
                self.edit("src/a.txt", ("alpha", "ALPHA"), block=1),
                DeleteFile(path="./src//a.txt", block_index=2),
            ],
            confirm=lambda p: True,
        )
        self.assertEqual([r.status for r in results], ["skipped", "refused"])
        self.assertEqual(result_text(results[1]), "refused, conflicting")

    def test_distinct_files_whose_names_fold_alike_stay_apart(self) -> None:
        # "strasse" and "straße" fold to the same text but are two files on
        # NTFS and on case-sensitive systems; grouping goes by the file.
        self.write("strasse.txt", "plain\n")
        self.write("stra\u00dfe.txt", "sharp\n")
        if os.path.samefile(self.root / "strasse.txt", self.root / "stra\u00dfe.txt"):
            self.skipTest("this file system folds the two names into one file")
        self.write("strasse.txt", "plain\n")
        results = self.run_actions(
            [
                self.edit("strasse.txt", ("plain", "PLAIN"), block=1),
                self.edit("stra\u00dfe.txt", ("sharp", "SHARP"), block=2),
            ],
            case_insensitive=True,
        )
        self.assertEqual([r.status for r in results], ["applied", "applied"])
        self.assertEqual(self.read("strasse.txt"), b"PLAIN\n")
        self.assertEqual(self.read("stra\u00dfe.txt"), b"SHARP\n")

    def test_refused_first_edit_restores_memory_for_second(self) -> None:
        self.write("a.txt", "alpha\nbeta\n")
        results = self.run_actions(
            [
                self.edit("a.txt", ("alpha", "ALPHA"), ("nothing", "x"), block=1),
                self.edit("a.txt", ("alpha", "A2"), block=2),
            ]
        )
        # The second block matched "alpha" in the restored copy; the file is
        # still not written because block 1 was refused.
        self.assertEqual([r.status for r in results], ["refused", "skipped"])
        self.assertEqual(results[1].summary, "not written: block 1 for this file was refused")
        self.assertEqual(self.read("a.txt"), b"alpha\nbeta\n")


class ApplyGuardsTest(ApplierTestCase):
    def test_changed_during_apply_refused(self) -> None:
        self.write("a.txt", "alpha\n")
        self.write("b.txt", "beta\n")
        applier = self.applier()
        plans = applier.plan(
            [
                self.edit("a.txt", ("alpha", "ALPHA"), block=1),
                self.edit("b.txt", ("beta", "BETA"), block=2),
            ]
        )
        self.write("a.txt", "alpha changed by the user\n")
        results = applier.commit(plans)
        self.assertEqual(results[0].status, "refused")
        self.assertEqual(result_text(results[0]), "refused, changed_during_apply")
        self.assertEqual(self.read("a.txt"), b"alpha changed by the user\n")
        self.assertEqual(results[1].status, "applied")
        self.assertEqual(self.read("b.txt"), b"BETA\n")

    def test_changed_during_apply_created_file(self) -> None:
        applier = self.applier()
        plans = applier.plan([CreateFile(path="n.txt", content="x\n", block_index=1)])
        self.write("n.txt", "someone else\n")
        [result] = applier.commit(plans)
        self.assertEqual(result_text(result), "refused, changed_during_apply")
        self.assertEqual(self.read("n.txt"), b"someone else\n")

    def test_overlapping_hunks_refused(self) -> None:
        original = b"a\nb\nc\nd\n"
        self.write("a.txt", original)
        action = self.edit("a.txt", ("b", "x\ny"), ("y\nc", "z"))
        [result] = self.run_actions([action])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, overlapping")
        self.assertIn("hunk 2", result.detail)
        self.assertEqual(self.read("a.txt"), original)

    def test_hunk_after_deletion_point_overlaps(self) -> None:
        self.write("a.txt", "a\nb\nc\nd\n")
        action = self.edit("a.txt", ("b\nc", ""), ("a\nd", "ad"))
        [result] = self.run_actions([action])
        self.assertEqual(result_text(result), "refused, overlapping")

    def test_adjacent_hunks_are_not_overlapping(self) -> None:
        self.write("a.txt", "a\nb\nc\nd\n")
        action = self.edit("a.txt", ("b", "B"), ("c", "C"))
        [result] = self.run_actions([action])
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("a.txt"), b"a\nB\nC\nd\n")

    def test_path_refusal_lists_close_paths(self) -> None:
        for rel in ("src/app/util.py", "src/app/utils.py", "src/app/main.py", "README.md"):
            self.write(rel, "x\n")
        [result] = self.run_actions([self.edit("src/app/utl.py", ("x", "y"))])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result_text(result), "refused, missing")
        self.assertIn("src/app/util.py", result.detail)
        self.assertIn("src/app/utils.py", result.detail)

        [result] = self.run_actions([self.edit("src/app/../app/util.py", ("x", "y"))])
        self.assertEqual(result_text(result), "refused, no_parent")
        self.assertIn("src/app/util.py", result.detail)

    def test_close_paths_skip_secret_and_protected_files(self) -> None:
        self.write("config.env", "A=1\n")
        self.write(".git/config.envx", "x\n")
        self.write("config.py", "x\n")
        [result] = self.run_actions([self.edit("config.en", ("x", "y"))])
        self.assertEqual(result_text(result), "refused, missing")
        self.assertIn("config.py", result.detail)
        self.assertNotIn("config.env", result.detail)
        self.assertNotIn(".git", result.detail)

    def test_close_paths_skip_ignored_files(self) -> None:
        self.write("node_modules/pkg/util.py", "x\n")
        self.write("build/util.py", "x\n")
        self.write(".gitignore", "generated/\n")
        self.write("generated/util.py", "x\n")
        self.write("src/util.py", "x\n")
        [result] = self.run_actions([self.edit("src/utl.py", ("x", "y"))])
        self.assertEqual(result.summary, "missing")
        self.assertIn("src/util.py", result.detail)
        self.assertNotIn("node_modules", result.detail)
        self.assertNotIn("build/", result.detail)
        self.assertNotIn("generated/", result.detail)

    def test_close_paths_do_not_follow_a_linked_directory(self) -> None:
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "util.py").write_bytes(b"x\n")
        symlink_or_skip(self, Path(outside.name), self.root / "linked", is_dir=True)
        self.write("src/main.py", "x\n")
        [result] = self.run_actions([self.edit("linked/utl.py", ("x", "y"))])
        self.assertEqual(result.status, "refused")
        self.assertNotIn("linked/util.py", result.detail)

    @unittest.skipUnless(sys.platform == "win32", "NTFS junctions")
    def test_close_paths_do_not_follow_a_junction(self) -> None:
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "util.py").write_bytes(b"x\n")
        made = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(self.root / "linked"), outside.name],
            capture_output=True,
            check=False,
        )
        if made.returncode != 0:
            self.skipTest("cannot create a junction here")
        self.write("src/main.py", "x\n")
        [result] = self.run_actions([self.edit("linked/utl.py", ("x", "y"))])
        self.assertEqual(result.status, "refused")
        self.assertNotIn("linked/util.py", result.detail)

    def test_close_paths_from_repo_files_callable(self) -> None:
        [result] = self.run_actions(
            [self.edit("lib/aa.py", ("x", "y"))], repo_files=lambda: ["lib/ab.py", "zzz.txt"]
        )
        self.assertIn("lib/ab.py", result.detail)
        self.assertNotIn("zzz.txt", result.detail)

    def test_secret_file_result_has_no_file_lines(self) -> None:
        secret_line = "API_KEY=" + "s3cr3t" + "valueXYZ"
        self.write(".env", secret_line + "\nOTHER=1\n")
        results = self.run_actions(
            [
                self.edit(".env", ("API_KEY", "x"), block=1),
                RewriteFile(path=".env", content="x\n", block_index=2),
                CreateFile(path="sub/.env", content="x\n", block_index=3),
            ]
        )
        for result in results:
            self.assertEqual(result.status, "refused")
            self.assertEqual(result_text(result), "refused, secret_file")
            self.assertNotIn("s3cr3t", result.detail)
            self.assertNotIn("OTHER", result.detail)
            self.assertNotIn("API_KEY", result.detail)
        self.assertFalse((self.root / "sub").exists())

    def test_protected_path_refused(self) -> None:
        [result] = self.run_actions([CreateFile(path=".git/hooks/x", content="x\n")])
        self.assertEqual(result_text(result), "refused, protected")

    def test_result_detail_contains_level_and_note(self) -> None:
        self.write("m.py", "def f(x):\n    return x\n")
        [result] = self.run_actions([self.edit("m.py", ("return x", "return x + 1"))])
        self.assertEqual(result.status, "applied")
        self.assertIn("level 3", result.detail)
        self.assertIn("re-indented by 4 spaces", result.detail)
        self.assertEqual(self.read("m.py"), b"def f(x):\n    return x + 1\n")
        change = result.changes[0]
        self.assertEqual(change.level, 3)
        self.assertIn("re-indented by 4 spaces", change.note)

    def test_dedent_note(self) -> None:
        self.write("m.py", "if a:\n  b\n")
        [result] = self.run_actions(
            [self.edit("m.py", ("    if a:\n      b", "    if a:\n      c"))]
        )
        self.assertEqual(result.status, "applied")
        self.assertIn("dedented by 4 spaces", result.detail)
        self.assertEqual(self.read("m.py"), b"if a:\n  c\n")

    def test_level_is_highest_of_the_file(self) -> None:
        self.write("m.py", "x = 1   \n    y = 2\n")
        [result] = self.run_actions([self.edit("m.py", ("x = 1", "x = 10"), ("y = 2", "y = 20"))])
        self.assertEqual(result.status, "applied")
        self.assertIn("hunk 1: level 2", result.detail)
        self.assertIn("hunk 2: level 3", result.detail)
        self.assertEqual(result.changes[0].level, 3)

    def test_already_applied_block_status_and_mixed(self) -> None:
        self.write("a.py", "def f():\n    return 2\n\nz = 0\n")
        done = self.edit("a.py", ("def f():\n    return 1", "def f():\n    return 2"), block=1)
        [result] = self.run_actions([done])
        self.assertEqual(result.status, "already_applied")
        self.assertEqual(result_text(result), "already applied")
        self.assertIn("line 1", result.detail)
        self.assertNotIn("write a.py", self.log)
        self.assertEqual(self.undo.records, [])

        mixed = self.edit(
            "a.py",
            ("def f():\n    return 1", "def f():\n    return 2"),
            ("z = 0", "z = 1"),
            block=1,
        )
        [result] = self.run_actions([mixed])
        self.assertEqual(result.status, "applied")
        self.assertEqual(result_text(result), "applied, 2 hunks (1 already applied)")
        self.assertEqual(self.read("a.py"), b"def f():\n    return 2\n\nz = 1\n")

    def test_already_applied_block_does_not_skip_others(self) -> None:
        self.write("a.py", "def f():\n    return 2\n\nz = 0\n")
        results = self.run_actions(
            [
                self.edit("a.py", ("def f():\n    return 1", "def f():\n    return 2"), block=1),
                self.edit("a.py", ("z = 0", "z = 1"), block=2),
            ]
        )
        self.assertEqual([r.status for r in results], ["already_applied", "applied"])
        self.assertEqual(self.read("a.py"), b"def f():\n    return 2\n\nz = 1\n")

    def test_snapshot_taken_before_write(self) -> None:
        self.write("a.txt", "alpha\n")
        self.write("b.txt", "beta\n")
        results = self.run_actions(
            [
                self.edit("a.txt", ("alpha", "ALPHA"), block=1),
                CreateFile(path="c.txt", content="gamma\n", block_index=2),
                self.edit("b.txt", ("beta", "BETA"), block=3),
            ]
        )
        self.assertEqual([r.status for r in results], ["applied"] * 3)
        snapshots = [i for i, entry in enumerate(self.log) if entry.startswith("snapshot ")]
        writes = [i for i, entry in enumerate(self.log) if entry.startswith("write ")]
        self.assertEqual(len(snapshots), 3)
        self.assertEqual(len(writes), 3)
        self.assertLess(max(snapshots), min(writes))
        self.assertEqual(self.undo.snapshots["a.txt"], b"alpha\n")
        self.assertEqual(self.undo.snapshots["b.txt"], b"beta\n")
        self.assertIsNone(self.undo.snapshots["c.txt"])

    def test_diff_in_results_is_redacted(self) -> None:
        token = _fake_token()
        self.write("conf.py", f'TOKEN = "{token}"\nlevel = 1\n')
        action = self.edit("conf.py", ("level = 1", "level = 2"))
        [result] = self.run_actions([action])
        self.assertEqual(result.status, "applied")
        self.assertIsNotNone(result.detail_ref)
        assert result.detail_ref is not None
        stored = (self.session.dir / result.detail_ref).read_text(encoding="utf-8")
        self.assertIn("+level = 2", stored)
        self.assertNotIn(token, stored)
        self.assertNotIn(token, result.detail)
        # The file itself keeps the real value.
        self.assertIn(token.encode(), self.read("conf.py"))

    def test_diff_numbers_continue_in_the_same_turn(self) -> None:
        self.write("a.txt", "alpha\n")
        self.run_actions([self.edit("a.txt", ("alpha", "beta"))])
        [result] = self.run_actions([self.edit("a.txt", ("beta", "ALPHA"))])
        self.assertEqual(result.detail_ref, "turns/t3/diff-2.patch")

    def test_not_found_detail_is_redacted(self) -> None:
        token = _fake_token()
        self.write("conf.py", f'TOKEN = "{token}"\n')
        [result] = self.run_actions([self.edit("conf.py", ('TOKEN = "other"', "x"))])
        self.assertEqual(result_text(result), "refused, not_found")
        self.assertIn("TOKEN", result.detail)
        self.assertNotIn(token, result.detail)

    def test_file_written_event_and_diff_artifact(self) -> None:
        self.undo = UndoStore(self.session, self.files)  # type: ignore[assignment]
        self.write("a.txt", "alpha\n")
        before = hashlib.sha256(b"alpha\n").hexdigest()
        [result] = self.run_actions([self.edit("a.txt", ("alpha", "ALPHA"))])
        [event] = self.events("file_written")
        self.assertEqual(event["turn"], "t3")
        self.assertEqual(event["path"], "a.txt")
        self.assertEqual(event["before"], before)
        self.assertEqual(event["after"], hashlib.sha256(b"ALPHA\n").hexdigest())
        self.assertEqual(event["level"], 1)
        self.assertEqual(event["diff_ref"], "turns/t3/diff-1.patch")
        self.assertEqual(result.detail_ref, "turns/t3/diff-1.patch")
        diff = (self.session.dir / "turns" / "t3" / "diff-1.patch").read_text(encoding="utf-8")
        self.assertIn("-alpha", diff)
        self.assertIn("+ALPHA", diff)

    def test_crlf_and_nbsp_kept_on_untouched_lines(self) -> None:
        nbsp_line = "x\u00a0=\u00a01"
        data = ("first\r\n" + nbsp_line + "\r\nthird\r\nlast").encode("utf-8")
        self.write("w.txt", data)
        # The SEARCH uses ordinary spaces, as the normalised reply does.
        results = self.run_actions(
            [self.edit("w.txt", ("x = 1\nthird", "x = 1\nTHIRD"), ("last", "LAST"))]
        )
        self.assertEqual(results[0].status, "applied", results[0].detail)
        # The context line keeps its non-breaking spaces (it was not changed).
        self.assertEqual(
            self.read("w.txt"), ("first\r\n" + nbsp_line + "\r\nTHIRD\r\nLAST").encode("utf-8")
        )

        self.write("w.txt", data)
        [result] = self.run_actions([self.edit("w.txt", ("third", "THIRD"))])
        self.assertEqual(result.status, "applied")
        self.assertEqual(
            self.read("w.txt"), ("first\r\n" + nbsp_line + "\r\nTHIRD\r\nlast").encode("utf-8")
        )

    def test_nbsp_on_context_line_kept(self) -> None:
        self.write("n.txt", "x\u00a0= 1\ny = 2\n")
        [result] = self.run_actions([self.edit("n.txt", ("x = 1\ny = 2", "x = 1\ny = 3"))])
        self.assertEqual(result.status, "applied", result.detail)
        self.assertEqual(self.read("n.txt"), "x\u00a0= 1\ny = 3\n".encode())

    def test_context_lines_keep_their_own_terminators(self) -> None:
        # A mixed-ending file: the kept line keeps its LF, the new line gets
        # the dominant CRLF.
        self.write("m.txt", b"a\r\nb\nc\r\nd\r\n")
        [result] = self.run_actions([self.edit("m.txt", ("b\nc", "b\nC"))])
        self.assertEqual(result.status, "applied", result.detail)
        self.assertEqual(self.read("m.txt"), b"a\r\nb\nC\r\nd\r\n")

    def test_long_repetitive_edit_hunk_is_fast(self) -> None:
        # Aligning the kept lines of a hunk with difflib
        # took minutes when a long SEARCH matched a region of changed lines
        # separated by blank lines (a quadratic or worse alignment).
        count = 4000
        search = "\n".join(f"line {i}\n" for i in range(count))
        replace = "\n".join(f"changed {i}\n" for i in range(count))
        self.write("big.txt", search + "\n")
        started = time.monotonic()
        [result] = self.run_actions([self.edit("big.txt", (search, replace))])
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual(result.status, "applied", result.detail)
        self.assertEqual(self.read("big.txt"), (replace + "\n").encode())

    def test_long_hunk_keeps_terminators_of_kept_lines(self) -> None:
        # Above the alignment limit the kept lines are still taken from the
        # file: the CRLF lines of a mostly LF file keep their CRLF, both in
        # the common first and last lines and between changed lines.
        count = 1500
        old = [f"keep {i}" if i % 3 else f"line {i}" for i in range(count)]
        new = [f"keep {i}" if i % 3 else f"changed {i}" for i in range(count)]
        crlf = {1, 2, 700, 701, count - 1}

        def encode(lines: Sequence[str]) -> bytes:
            return "".join(
                line + ("\r\n" if i in crlf else "\n") for i, line in enumerate(lines)
            ).encode()

        self.write("m.txt", encode(old))
        [result] = self.run_actions([self.edit("m.txt", ("\n".join(old), "\n".join(new)))])
        self.assertEqual(result.status, "applied", result.detail)
        self.assertEqual(self.read("m.txt"), encode(new))

    def test_zero_width_characters_ignored_for_matching(self) -> None:
        data = "a\u200bb = 1\nkeep\u200d\n".encode()
        self.write("z.txt", data)
        [result] = self.run_actions([self.edit("z.txt", ("ab = 1", "ab = 2"))])
        self.assertEqual(result.status, "applied", result.detail)
        self.assertEqual(self.read("z.txt"), "ab = 2\nkeep\u200d\n".encode())

    def test_blank_pass_trims_replace(self) -> None:
        self.write("a.txt", "one\ntwo\nthree\n")
        [result] = self.run_actions([self.edit("a.txt", ("\ntwo\n", "\nTWO\n"))])
        self.assertEqual(result.status, "applied", result.detail)
        self.assertEqual(self.read("a.txt"), b"one\nTWO\nthree\n")

    def test_empty_replace_deletes_region(self) -> None:
        self.write("a.txt", "one\ntwo\nthree\n")
        [result] = self.run_actions([self.edit("a.txt", ("two", ""))])
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("a.txt"), b"one\nthree\n")

    def test_ambiguous_refused(self) -> None:
        self.write("a.txt", "x\ny\nx\n")
        [result] = self.run_actions([self.edit("a.txt", ("x", "z"))])
        self.assertEqual(result_text(result), "refused, ambiguous")
        self.assertIn("lines 1, 3", result.detail)

    def test_write_failure_reported_failed(self) -> None:
        self.write("a.txt", "alpha\n")
        self.write("b.txt", "beta\n")

        def broken_write(*args: Any, **kwargs: Any) -> TextFile:
            from ulak.core.textfile import TextFileError

            raise TextFileError("cannot write a.txt: in use", reason="file_in_use")

        applier = self.applier()
        plans = applier.plan(
            [
                self.edit("a.txt", ("alpha", "ALPHA"), block=1),
                self.edit("b.txt", ("beta", "BETA"), block=2),
            ]
        )
        original_write = self.files.write

        def selective(rel: str, *args: Any, **kwargs: Any) -> TextFile:
            if rel == "a.txt":
                return broken_write()
            return original_write(rel, *args, **kwargs)

        self.files.write = selective  # type: ignore[method-assign]
        results = applier.commit(plans)
        self.assertEqual(results[0].status, "failed")
        self.assertEqual(result_text(results[0]), "failed, file_in_use")
        self.assertEqual(results[1].status, "applied")
        self.assertEqual([c.path for _, c in self.undo.records], ["b.txt"])


class ApplierWithUndoStoreTest(ApplierTestCase):
    """The applier and the real UndoStore together: one step, then undo by bytes."""

    def setUp(self) -> None:
        super().setUp()
        self.undo = UndoStore(self.session, self.files)  # type: ignore[assignment]

    def test_step_undone_byte_for_byte(self) -> None:
        crlf_bom = codecs.BOM_UTF8 + "bir\r\nx = 1\r\nson".encode()
        self.write("w.txt", crlf_bom)
        self.write("gone.txt", "old\n")
        results = self.run_actions(
            [
                self.edit("w.txt", ("son", "SON"), block=1),
                CreateFile(path="pkg/new.py", content="n = 1\n", block_index=2),
                DeleteFile(path="gone.txt", block_index=3),
            ],
            confirm=lambda prompt: True,
        )
        self.assertEqual([r.status for r in results], ["applied"] * 3)
        self.assertEqual(self.read("w.txt"), codecs.BOM_UTF8 + "bir\r\nx = 1\r\nSON".encode())
        store = self.undo
        assert isinstance(store, UndoStore)
        self.assertEqual(len(self.events("file_written")), 2)
        self.assertEqual(len(self.events("file_deleted")), 1)

        outcomes = store.undo_step("t3", force=False)
        self.assertEqual(
            [(o.path, o.status) for o in outcomes],
            [("gone.txt", "restored"), ("pkg/new.py", "deleted"), ("w.txt", "restored")],
        )
        self.assertEqual(self.read("w.txt"), crlf_bom)
        self.assertEqual(self.read("gone.txt"), b"old\n")
        self.assertFalse((self.root / "pkg" / "new.py").exists())

    def test_diff_store_failure_still_recorded_and_undoable(self) -> None:
        self.write("a.txt", "one\n")
        self.write("b.txt", "two\n")

        def locked(*args: Any, **kwargs: Any) -> str:
            raise FileOpError("the session directory is locked", reason="locked")

        self.session.write_text_artifact = locked  # type: ignore[method-assign]
        results = self.run_actions(
            [
                self.edit("a.txt", ("one", "ONE"), block=1),
                self.edit("b.txt", ("two", "TWO"), block=2),
            ]
        )
        self.assertEqual([r.status for r in results], ["applied", "applied"])
        self.assertEqual([r.detail_ref for r in results], [None, None])
        self.assertEqual(self.read("b.txt"), b"TWO\n")
        events = self.events("file_written")
        self.assertEqual([e["path"] for e in events], ["a.txt", "b.txt"])
        self.assertIsNone(events[0]["diff_ref"])
        store = self.undo
        assert isinstance(store, UndoStore)
        outcomes = store.undo_step("t3", force=False)
        self.assertEqual([o.status for o in outcomes], ["restored", "restored"])
        self.assertEqual(self.read("a.txt"), b"one\n")
        self.assertEqual(self.read("b.txt"), b"two\n")

    def test_delete_event_names_its_diff(self) -> None:
        self.write("gone.txt", "old\n")
        [result] = self.run_actions(
            [DeleteFile(path="gone.txt", block_index=1)], confirm=lambda p: True
        )
        self.assertEqual(result.status, "applied")
        [event] = self.events("file_deleted")
        self.assertEqual(event["diff_ref"], result.detail_ref)
        self.assertIsNotNone(result.detail_ref)


class UnifiedDiffTest(unittest.TestCase):
    def test_unified_diff_format(self) -> None:
        diff = unified_diff(["a", "b", "c"], ["a", "B", "c"], "src/x.py")
        self.assertEqual(
            diff,
            "--- a/src/x.py\n+++ b/src/x.py\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n",
        )

    def test_unified_diff_no_change_is_empty(self) -> None:
        self.assertEqual(unified_diff(["a"], ["a"], "x"), "")

    def test_unified_diff_created_file(self) -> None:
        diff = unified_diff([], ["one"], "n.txt")
        self.assertIn("+one", diff)
        self.assertIn("@@ -0,0 +1 @@", diff)


class MarkupWarningTest(unittest.TestCase):
    """`markup_warning`: chat markup a write adds to a file."""

    def test_br_line_added_where_file_had_none_warns(self) -> None:
        before = ["def f():", "    return 1"]
        for line in ("<br>", "<BR/>", "  <br />", "&lt;br&gt;", "&lt;br /&gt;"):
            with self.subTest(line=line):
                action = EditFile(
                    path="a.py",
                    hunks=(Hunk(search="def f():", replace=f"def f():\n{line}"),),
                )
                warning = markup_warning(action, before, entities=False)
                assert warning is not None
                self.assertTrue(warning.startswith("warning: "), warning)
                self.assertIn("`<br>`", warning)
                self.assertIn("empty line", warning)
        created = CreateFile(path="b.md", content="one\n<br>\ntwo\n")
        self.assertIsNotNone(markup_warning(created, [], entities=False))
        rewritten = RewriteFile(path="a.py", content="x = 1\n<br/>\ny = 2\n")
        self.assertIsNotNone(markup_warning(rewritten, before, entities=False))

    def test_br_line_already_in_file_does_not_warn(self) -> None:
        before = ["<p>", "  <br />", "</p>"]
        action = EditFile(path="a.html", hunks=(Hunk(search="<p>", replace="<p>\n<br>"),))
        self.assertIsNone(markup_warning(action, before, entities=False))
        # A `<br>` inside a longer line is not a line that is only `<br>`.
        inline = EditFile(path="a.py", hunks=(Hunk(search="x", replace="s = 'a<br>b'"),))
        self.assertIsNone(markup_warning(inline, ["x"], entities=False))
        # A DELETE adds nothing.
        self.assertIsNone(markup_warning(DeleteFile(path="a.py"), [], entities=True))

    def test_entities_added_warn_only_when_escape_option_off(self) -> None:
        before = ["if a < b and c > d:", "    pass"]
        action = EditFile(
            path="a.py",
            hunks=(Hunk(search="if a < b and c > d:", replace="if a &lt; b &amp;&amp; c:"),),
        )
        warning = markup_warning(action, before, entities=True)
        assert warning is not None
        self.assertTrue(warning.startswith("warning: "), warning)
        self.assertIn("`&lt;`", warning)
        self.assertIn("`&amp;`", warning)
        self.assertNotIn("`&gt;`", warning)
        # With escape_angle_brackets on the reply was unescaped already: no check.
        self.assertIsNone(markup_warning(action, before, entities=False))
        # An entity the file already holds is not new.
        html = ["<a>Tom &amp; Jerry</a>"]
        same = CreateFile(path="b.html", content="Fish &amp; chips\n")
        self.assertIsNone(markup_warning(same, html, entities=True))
        # A `&lt;br&gt;` line gets the `<br>` warning only.
        br = CreateFile(path="c.md", content="&lt;br&gt;\n")
        only = markup_warning(br, [], entities=True)
        assert only is not None
        self.assertIn("`<br>`", only)
        self.assertNotIn("`&lt;`", only)

    def test_both_warnings_are_joined(self) -> None:
        action = RewriteFile(path="a.py", content="<br>\nx = a &gt; b\n")
        warning = markup_warning(action, ["x = a > b"], entities=True)
        assert warning is not None
        self.assertEqual(warning.count("warning: "), 2)
        self.assertIn("; warning: ", warning)


if __name__ == "__main__":
    unittest.main()
