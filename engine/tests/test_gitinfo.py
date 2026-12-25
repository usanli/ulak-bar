"""Tests for GitInfo."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core import gitinfo
from ulak.core.gitinfo import GitInfo

GIT = shutil.which("git")
NEEDS_GIT = unittest.skipIf(GIT is None, "git is not installed")


def _test_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    # A temporary directory inside some checkout must not find that
    # repository: git never looks at the temporary directory or above it.
    tmp = tempfile.gettempdir()
    env["GIT_CEILING_DIRECTORIES"] = os.pathsep.join(dict.fromkeys([tmp, os.path.realpath(tmp)]))
    return env


class GitTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            env=_test_env(),
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def init_repo(self) -> None:
        self.git("init")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def commit_all(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-m", message)


@NEEDS_GIT
class GitInfoTests(GitTestCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, _test_env())
        patcher.start()
        self.addCleanup(patcher.stop)

    def _excluded_tree(self) -> None:
        self.init_repo()
        self.write("a.txt", "one\n")
        self.write("gen/out.js", "x\n")
        self.commit_all("first")
        self.write("a.txt", "two\n")
        self.write("gen/out.js", "y\n")
        # A new directory is one `?? build/` entry, its name ending in "/".
        self.write("build/new.js", "x\n")
        self.write("y.txt", "x\n")
        self.write("z.txt", "x\n")

    def test_outside_repo_returns_none(self) -> None:
        info = GitInfo(self.root)
        self.assertFalse(info.available())
        self.assertIsNone(info.changed_paths())
        self.assertEqual(info.recent_files(), {})
        self.assertIsNone(info.changed_paths())
        self.assertIsNone(info.head_file("a.txt", max_bytes=100))

    def test_recent_files_of_a_subfolder(self) -> None:
        self.init_repo()
        self.assertEqual(GitInfo(self.root).recent_files(), {})
        for text in ("one", "two"):
            self.write("sub/günlük.txt", text)
            self.write("sub/.env", text)
            self.write("outside.txt", text)
            self.commit_all(text)
        self.write("sub/once.txt", "x\n")
        self.commit_all("three")
        info = GitInfo(self.root / "sub")
        self.assertTrue(info.available())
        self.assertEqual(info.recent_files(), {"günlük.txt": 2, "once.txt": 1})
        self.write("sub/once.txt", "y\n")
        self.write("outside.txt", "y\n")
        self.assertEqual(info.changed_paths(), [("once.txt", True)])

    def test_changed_paths_for_the_baseline(self) -> None:
        # Decision 0028: what differs from HEAD, and whether HEAD has it.
        self.init_repo()
        self.write("kept.txt", "k\n")
        self.write("changed.txt", "a\n")
        self.write("gone.txt", "g\n")
        self.write("old name.txt", "r\n")
        self.commit_all("first")
        self.write("changed.txt", "b\n")
        (self.root / "gone.txt").unlink()
        self.git("mv", "old name.txt", "new name.txt")
        self.write("günlük.txt", "x\n")
        self.write("staged.txt", "s\n")
        self.git("add", "staged.txt")
        self.write("id_rsa", "not a key\n")  # never-send list
        changed = GitInfo(self.root).changed_paths()
        assert changed is not None
        self.assertEqual(
            dict(changed),
            {
                "changed.txt": True,
                "gone.txt": True,
                "old name.txt": True,
                "new name.txt": False,
                "günlük.txt": False,
                "staged.txt": False,
            },
        )

    def test_changed_paths_below_the_top_level(self) -> None:
        self.init_repo()
        self.write("app/a.txt", "a\n")
        self.write("b.txt", "b\n")
        self.commit_all("first")
        self.write("app/a.txt", "A\n")
        self.write("b.txt", "B\n")
        self.assertEqual(GitInfo(self.root / "app").changed_paths(), [("a.txt", True)])

    def test_head_file_gives_the_blob_bytes(self) -> None:
        self.init_repo()
        self.write("app/a.txt", "one\ntwo\n")
        self.commit_all("first")
        self.write("app/a.txt", "changed\n")
        info = GitInfo(self.root / "app")
        self.assertEqual(info.head_file("a.txt", max_bytes=100), b"one\ntwo\n")
        self.assertIsNone(info.head_file("a.txt", max_bytes=3))
        self.assertIsNone(info.head_file("missing.txt", max_bytes=100))
        self.assertIsNone(info.head_file("../b.txt", max_bytes=100))

    def test_git_missing_returns_empty(self) -> None:
        self.init_repo()
        with mock.patch.object(gitinfo, "find_git", return_value=None):
            info = GitInfo(self.root)
            self.assertFalse(info.available())
            self.assertIsNone(info.changed_paths())
            self.assertEqual(info.recent_files(), {})

    def test_subprocess_environment_disables_pager(self) -> None:
        self.init_repo()
        seen: dict[str, str] = {}
        real = subprocess.run

        def spy(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            env = kwargs.get("env")
            assert isinstance(env, dict)
            seen.update(env)
            return real(cmd, **kwargs)  # type: ignore[call-overload, no-any-return]

        with mock.patch("subprocess.run", side_effect=spy):
            GitInfo(self.root).changed_paths()
        self.assertEqual(seen.get("GIT_PAGER"), "cat")
        self.assertEqual(seen.get("GIT_TERMINAL_PROMPT"), "0")

    def test_git_called_by_absolute_path(self) -> None:
        self.init_repo()
        programs: list[str] = []
        real = subprocess.run

        def spy(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            programs.append(cmd[0])
            return real(cmd, **kwargs)  # type: ignore[call-overload, no-any-return]

        with mock.patch("subprocess.run", side_effect=spy):
            GitInfo(self.root).available()
        self.assertTrue(programs)
        for program in programs:
            self.assertTrue(os.path.isabs(program), program)


def _plant(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


class FindGitTests(unittest.TestCase):
    """find_git never picks a program from the current directory or the root."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.outside = base / "tools"
        cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)

    def test_current_directory_and_relative_entries_skipped(self) -> None:
        for windows in (False, True):
            with self.subTest(windows=windows):
                for name in ("git", "git.exe", "git.bat", "git.cmd", "git.EXE"):
                    _plant(self.root, name)
                _plant(self.root / "bin", "git")
                _plant(self.root / "bin", "git.exe")
                search = os.pathsep.join(["", ".", "bin", "./bin"])
                self.assertIsNone(gitinfo.find_git(self.root, path=search, windows=windows))

    def test_program_inside_root_refused(self) -> None:
        for windows in (False, True):
            with self.subTest(windows=windows):
                _plant(self.root / "bin", "git")
                _plant(self.root / "bin", "git.exe")
                search = os.pathsep.join([str(self.root), str(self.root / "bin")])
                self.assertIsNone(gitinfo.find_git(self.root, path=search, windows=windows))

    def test_absolute_entry_outside_root_found(self) -> None:
        _plant(self.root, "git")
        good = _plant(self.outside, "git")
        search = os.pathsep.join([".", str(self.root), str(self.outside)])
        self.assertEqual(gitinfo.find_git(self.root, path=search, windows=False), str(good))

    def test_windows_accepts_only_git_exe(self) -> None:
        _plant(self.outside, "git.bat")
        _plant(self.outside, "git.cmd")
        _plant(self.outside, "git")
        self.assertIsNone(gitinfo.find_git(self.root, path=str(self.outside), windows=True))
        good = _plant(self.outside, "git.exe")
        self.assertEqual(
            gitinfo.find_git(self.root, path=f'"{self.outside}"', windows=True), str(good)
        )

    def test_planted_git_never_runs(self) -> None:
        marker = self.root / "ran.txt"
        script = f"#!/bin/sh\necho ran > '{marker}'\nexit 0\n".encode()
        for name in ("git", "git.exe", "git.bat", "git.cmd"):
            path = self.root / name
            path.write_bytes(script)
            path.chmod(0o755)
        search = os.pathsep.join(["", ".", str(self.root)])
        with mock.patch.dict(os.environ, {"PATH": search}):
            info = GitInfo(self.root)
            self.assertFalse(info.available())
            self.assertIsNone(info.changed_paths())
        self.assertFalse(marker.exists())


class GitInfoNoGitTests(GitTestCase):
    def test_timeout_returns_empty(self) -> None:
        def boom(*args: object, **kwargs: object) -> object:
            raise subprocess.TimeoutExpired(cmd="git", timeout=1)

        with (
            mock.patch.object(gitinfo, "find_git", return_value="git"),
            mock.patch("subprocess.run", side_effect=boom),
        ):
            info = GitInfo(self.root)
            self.assertFalse(info.available())
            self.assertIsNone(info.changed_paths())
            self.assertEqual(info.recent_files(), {})

    def test_oserror_returns_empty(self) -> None:
        with (
            mock.patch.object(gitinfo, "find_git", return_value="git"),
            mock.patch("subprocess.run", side_effect=OSError("nope")),
        ):
            info = GitInfo(self.root)
            self.assertFalse(info.available())
            self.assertEqual(info.recent_files(), {})


if __name__ == "__main__":
    unittest.main()
