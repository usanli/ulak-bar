"""ulak's own folder and the lock on it."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core import home
from ulak.core.project import refused_folder
from ulak.platform.lock import FileLock


class HomeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "config" / "ulak"
        env = mock.patch.dict(os.environ, {"ULAK_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)


class PathTests(HomeTestCase):
    def test_fold_path(self) -> None:
        nfd = "/a/Cafe\u0301"
        self.assertEqual(home.fold_path(nfd, "darwin"), "/a/caf\u00e9")
        self.assertEqual(home.fold_path("/a/B/../C/", "linux"), "/a/C")
        self.assertEqual(home.fold_path("/a/C", "darwin"), "/a/c")

    def test_within(self) -> None:
        self.assertTrue(home.within("c:/a", "c:/"))
        self.assertTrue(home.within("/a/b", "/a"))
        self.assertFalse(home.within("/ab", "/a"))

    def test_state_of_a_folder_is_below_the_home(self) -> None:
        root = self.base / "repo"
        root.mkdir()
        self.assertEqual(home.state_dir(root).parent, self.home / "state" / "folders")
        self.assertRegex(home.state_dir(root).name, r"^[0-9a-f]{16}$")
        home.update_folder(root, project="x", memoryless=True)
        home.update_folder(root, project=None)
        self.assertEqual(home.read_folder(root), {"root": str(root), "memoryless": True})

    def test_case_is_measured_without_writing(self) -> None:
        root = self.base / "repo"
        root.mkdir()
        (root / "Readme").write_bytes(b"")
        home.update_folder(root)
        expected = (root / "rEADME").exists()
        self.assertEqual(home.ignores_case(root), expected)
        self.assertEqual(home.read_folder(root)["case_insensitive"], expected)
        self.assertEqual([p.name for p in root.iterdir()], ["Readme"])


class RefusedFolderTests(HomeTestCase):
    def test_the_home_what_is_in_it_and_what_holds_it(self) -> None:
        (self.home / "memory" / ".git").mkdir(parents=True)
        (self.base / ".git").mkdir()
        other = self.base / "repo"
        other.mkdir()
        for folder in (self.home, self.home / "memory", self.base / "config", self.base):
            with self.subTest(folder=folder):
                self.assertIn("ulak's own folder", refused_folder(folder))
        self.assertEqual(refused_folder(other), "")

    def test_a_link_to_the_home(self) -> None:
        self.home.mkdir(parents=True)
        link = self.base / "link"
        link.symlink_to(self.home)
        self.assertIn("ulak's own folder", refused_folder(link))


class SetUpTests(HomeTestCase):
    def test_gitignore_is_written_once(self) -> None:
        home.set_up()
        self.assertEqual((self.home / ".gitignore").read_bytes(), b"*\n")
        (self.home / ".gitignore").write_bytes(b"mine\n")
        home.set_up()
        self.assertEqual((self.home / ".gitignore").read_bytes(), b"mine\n")

    def test_windows_settings_are_copied_from_roaming(self) -> None:
        roaming, local = self.base / "Roaming", self.base / "Local"
        (roaming / "ulak").mkdir(parents=True)
        (roaming / "ulak" / "config.toml").write_bytes(b"a = 1\n")
        (roaming / "ulak" / "trusted.json").write_bytes(b"{}")
        env = {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}
        self.assertEqual(len(home.set_up(env, "win32")), 1)
        self.assertEqual((local / "ulak" / "config.toml").read_bytes(), b"a = 1\n")
        self.assertTrue((roaming / "ulak" / "config.toml").exists())
        self.assertEqual(home.set_up(env, "win32"), [])


class LockTests(HomeTestCase):
    def test_two_locks_exclude_each_other(self) -> None:
        path = self.base / "x.lock"
        one, two = FileLock(path), FileLock(path)
        self.assertTrue(one.acquire(1))
        self.assertFalse(two.acquire(0.1))
        one.release()
        self.assertTrue(two.acquire(1))
        two.release()

    def test_the_lock_of_a_killed_process_is_free(self) -> None:
        path = self.base / "x.lock"
        code = (
            "import sys,time;from pathlib import Path;from ulak.platform.lock import FileLock;"
            "l=FileLock(Path(sys.argv[1]));l.acquire(1);print('ok',flush=True);time.sleep(60)"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE,
            cwd=Path(__file__).parents[1],
        )
        assert child.stdout is not None
        self.addCleanup(child.stdout.close)
        child.stdout.readline()
        lock = FileLock(path)
        self.assertFalse(lock.acquire(0.1))
        child.kill()
        child.wait()
        self.assertTrue(lock.acquire(1))
        lock.release()


if __name__ == "__main__":
    unittest.main()
