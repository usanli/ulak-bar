"""Which project a folder belongs to, and the settings of projects."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path
from unittest import mock

from tests.support.memory import MemoryTestCase, git
from ulak.core import home as homes
from ulak.core.config import load_config, settings_hashes
from ulak.core.memory import projects, settings
from ulak.core.memory.history import History
from ulak.core.memory.projects import Projects, address, find
from ulak.core.types import UlakError

CHECK = '[[checks]]\nname = "x"\ncmd = "make x"\n'


class ProjectsTestCase(MemoryTestCase):
    """An empty memory in `ulak`, and folders next to it."""

    def setUp(self) -> None:
        super().setUp()
        self.base = self.home
        self.home = self.base / "ulak"
        self.mem = self.home / "memory"
        self.home.mkdir()
        for name in ("HOME", "USERPROFILE"):
            patch = mock.patch.dict(os.environ, {name: str(self.base / "user")})
            patch.start()
            self.addCleanup(patch.stop)
        (self.base / "user").mkdir()
        patch = mock.patch.dict(os.environ, {"ULAK_HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        homes.set_up()
        self.history = History(self.home)
        self.history.set_up()
        self.work = Projects(self.home, self.history)
        self.asked: list[tuple[str, tuple[str, ...], dict[str, str], str]] = []

    def folder(self, name: str, origin: str = "", **others: str) -> Path:
        path = self.base / name
        path.mkdir(parents=True)
        if origin or others:
            git(path, "init", "-q")
            for remote, url in {**({"origin": origin} if origin else {}), **others}.items():
                git(path, "remote", "add", remote, url)
        return path

    def attach(self, root: Path, *answers: str) -> tuple[projects.Found, list[str]]:
        """Open a folder; every answer has to be asked for."""
        left = list(answers)
        store = self.store(project=None, set_up=False)

        def ask(text: str, letters: tuple[str, ...], titles: dict[str, str], title: str) -> str:
            self.asked.append((text, letters, titles, title))
            return left.pop(0)

        self.asked = []
        found = projects.attach(self.home, root, self.work, ask, lock=store.locked)
        self.assertEqual(left, [])
        self.assertEqual(len(self.asked), len(answers))
        return found

    def slug(self, root: Path) -> str | None:
        project = find(self.home, root).project
        return project.slug if project else None


class AddressTests(ProjectsTestCase):
    def test_one_form(self) -> None:
        for url, wanted in (
            ("https://github.com/Me/Repo.git", "github.com/Me/Repo"),
            ("git@GitHub.com:Me/Repo.git", "github.com/Me/Repo"),
            ("ssh://git@github.com:22/Me/Repo/", "github.com/Me/Repo"),
            ("https://user:secret@example.org:8443/a/b.git?x=1", "example.org/a/b"),
            ("/srv/git/repo.git", ""),
            ("../repo", ""),
            ("C:/repos/x", ""),
            ("C:\\repos\\x", ""),
            ("file:///srv/repo", ""),
            ("", ""),
        ):
            with self.subTest(url=url):
                self.assertEqual(address(url), wanted)

    def test_azure(self) -> None:
        for url in (
            "https://dev.azure.com/acme/My%20Shop/_git/web",
            "https://acme@dev.azure.com/acme/My%20Shop/_git/web",
            "git@ssh.dev.azure.com:v3/acme/My%20Shop/web",
            "https://acme.visualstudio.com/My%20Shop/_git/web",
            "https://acme.visualstudio.com/DefaultCollection/My%20Shop/_git/web",
            "acme@vs-ssh.visualstudio.com:v3/acme/My%20Shop/web",
        ):
            with self.subTest(url=url):
                self.assertEqual(address(url), "dev.azure.com/acme/my shop/_git/web")
        self.assertEqual(
            address("https://dev.azure.com/acme/_git/web"), "dev.azure.com/acme/web/_git/web"
        )


class MatchTests(ProjectsTestCase):
    def test_by_path_and_by_address(self) -> None:
        url = "https://github.com/me/shop.git"
        first = self.folder("shop", url)
        found, told = self.attach(first, "o")
        self.assertEqual((found.by, told), ("new", []))
        titles = {"o": "New project", "h": "No memory"}
        self.assertEqual(self.asked[0][1:], (("o", "h"), titles, "Project memory"))
        self.assertEqual(self.attach(first)[0].by, "path")
        clone = self.folder("elsewhere", "git@github.com:me/shop.git")
        found, told = self.attach(clone)
        self.assertEqual((found.by, self.slug(clone)), ("remote", "shop"))
        self.assertIn("linked to shop", told[0])
        self.assertEqual(self.attach(clone)[0].by, "path")
        (first / "src").mkdir()
        self.assertEqual(self.attach(first / "src")[0].by, "remote")
        git(first, "-c", "user.name=x", "-c", "user.email=x@example.org", "commit", "-q",
            "--allow-empty", "-m", "x")  # fmt: skip
        git(first, "worktree", "add", "-q", str(self.base / "tree"))
        self.assertEqual(self.attach(self.base / "tree")[0].by, "remote")
        self.assertEqual(len(settings.read(self.home, "shop").paths), 4)

    def test_another_remote_is_only_offered(self) -> None:
        self.attach(self.folder("shop", "https://github.com/me/shop"), "o")
        fork = self.folder(
            "fork", "https://github.com/you/shop", upstream="https://github.com/me/shop"
        )
        self.attach(fork, "b")
        self.assertIn("b: Link it to shop", self.asked[0][0])
        self.assertEqual(self.slug(fork), "shop")
        self.assertIn("github.com/you/shop", settings.read(self.home, "shop").remotes)

    def test_a_list_of_projects(self) -> None:
        for n in range(12):
            self.attach(self.folder(f"p{n:02}"), "o")
        root = self.folder("plain")
        found, _ = self.attach(root, "b", "2")
        text, letters, titles, _ = self.asked[1]
        self.assertEqual(letters, tuple("123456789"))
        self.assertTrue(text.endswith("Not listed: `memory link <slug> <folder>`"))
        assert found.project is not None
        self.assertEqual(titles["2"], found.project.name)

    def test_no_answer_changes_nothing(self) -> None:
        root = self.folder("plain")
        found, _ = projects.attach(
            self.home, root, self.work, lambda *_: None, lock=self.store(set_up=False).locked
        )
        self.assertEqual((found.by, homes.read_folder(root)), ("none", {}))

    def test_a_repository_in_the_home_folder_is_nobodys(self) -> None:
        user = self.base / "user"
        git(user, "init", "-q")
        git(user, "remote", "add", "origin", "https://github.com/me/dotfiles")
        notes, other = self.folder("user/notes"), self.folder("user/other")
        self.attach(notes, "o")
        self.assertEqual(settings.read(self.home, "notes").remotes, ())
        self.attach(other, "h")

    def test_below_a_known_folder(self) -> None:
        root = self.folder("plain")
        self.attach(root, "o")
        (root / "sub").mkdir()
        self.attach(root / "sub", "h")
        self.assertEqual(self.attach(root / "sub")[0].by, "none")

    def test_without_memory_stays_so(self) -> None:
        self.attach(self.folder("shop", "https://github.com/me/shop"), "o")
        root = self.folder("copy")
        self.attach(root, "h")
        git(root, "init", "-q")
        git(root, "remote", "add", "origin", "https://github.com/me/shop")
        self.assertEqual(self.attach(root)[0].by, "none")

    def test_a_folder_ulak_knows_is_not_asked_about(self) -> None:
        for name, file in (("a", ".ulak/notes.md"), ("b", "ulak.toml"), ("c", ".ulak/sessions/x")):
            path = self.folder(name) / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        (self.base / "c/.ulak/sessions/x").unlink()
        for name in "abc":
            found, told = self.attach(self.base / name)
            self.assertEqual((found.by, len(told)), ("new", 1))

    def test_names(self) -> None:
        odd = self.folder("\u015eirket_Portal\u0131")
        self.attach(odd, "o")
        self.assertEqual(self.slug(odd), "sirket-portali")
        if os.path.exists(str(odd).upper()):  # a file system without case
            other = Path(unicodedata.normalize("NFD", str(odd)).swapcase())
            self.assertEqual(self.slug(other), "sirket-portali")
        again = self.folder("x/\u015eirket_Portal\u0131")
        self.attach(again, "o")
        self.assertEqual(self.slug(again), "sirket-portali-2")
        long = self.folder("y" * 60)
        self.attach(long, "o")
        self.assertEqual(self.slug(long), "y" * 40)

    def test_a_broken_settings_file_is_named(self) -> None:
        self.attach(self.folder("plain"), "o")
        (self.home / "project-settings" / "bad.toml").write_text("[", encoding="utf-8")
        found = find(self.home, self.base / "plain")
        self.assertEqual((found.by, len(found.warnings)), ("path", 1))
        self.assertIn("bad.toml", found.warnings[0])


class ChangeTests(ProjectsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.folder("plain")
        self.attach(self.root, "o")

    def line(self, text: str, **who: str) -> None:
        self.ok(self.store(set_up=False, **who), f"@@ MEM ADD inbox.md {text}")  # type: ignore[arg-type]

    def test_rename(self) -> None:
        self.line("A fact.", project="plain")
        before = len(self.history.log())
        renamed = self.work.rename("plain", "My shop")
        self.assertEqual((renamed.slug, renamed.name), ("my-shop", "My shop"))
        self.assertEqual(self.slug(self.root), "my-shop")
        self.assertIn("## my-shop\n", self.read("inbox.md"))
        self.assertNotIn("## plain", self.read("inbox.md"))
        self.assertIn("description: My shop project", self.read("projects/my-shop/project.md"))
        self.assertFalse((self.mem / "projects/plain").exists())
        self.assertEqual(homes.read_folder(self.root)["project"], "my-shop")
        self.assertEqual(len(self.history.log()), before + 1)
        self.assertEqual(self.history.dirty(), [])
        self.assertEqual(list(homes.read_json(settings_hashes(self.home))), ["my-shop"])
        with self.assertRaises(UlakError):
            self.work.rename("nobody", "x")

    def test_forget_and_make_again(self) -> None:
        self.line("A fact.", project="plain")
        self.assertEqual(self.work.forget_folder(self.root), "plain")
        self.assertIsNone(self.slug(self.root))
        self.assertIn("## folder-plain\n- [", self.read("inbox.md"))
        self.assertTrue((self.mem / "projects/plain/project.md").exists())
        self.assertEqual(self.work.link(self.root, "plain").slug, "plain")
        self.assertEqual(self.slug(self.root), "plain")
        self.assertIn("## plain\n- [", self.read("inbox.md"))
        self.assertNotIn("folder-plain", self.read("inbox.md"))

    def test_a_folder_has_one_project(self) -> None:
        self.attach(self.folder("other"), "o")
        self.work.link(self.root, "other")
        self.assertEqual(settings.read(self.home, "plain").paths, ())
        self.assertEqual(len(settings.read(self.home, "other").paths), 2)

    def test_folders_that_are_gone(self) -> None:
        gone = self.folder("gone")
        self.work.link(gone, "plain")
        gone.rmdir()
        self.assertEqual(self.work.clean_paths("plain"), [str(gone)])
        self.assertEqual(settings.read(self.home, "plain").paths, (str(self.root),))


class TrustTests(ProjectsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.folder("plain")
        self.attach(self.root, "o")
        self.file = settings.settings_path(self.home, "plain")
        self.questions: list[str] = []

    def load(self, answer: bool | None = True) -> list[str]:
        """Read the settings; the questions that were asked."""
        self.questions = []

        def confirm(text: str) -> bool | None:
            self.questions.append(text)
            return answer

        self.config = load_config(
            self.root, global_dir=self.home, env={}, cli={}, confirm=confirm, settings=self.file
        )
        return self.questions

    def add(self, text: str) -> None:
        self.file.write_text(self.file.read_text(encoding="utf-8") + "\n" + text, encoding="utf-8")

    def test_ulak_writes_without_a_question(self) -> None:
        self.assertEqual(self.load(), [])
        text = self.file.read_text(encoding="utf-8") + "\n[context]\nmax_file_chars = 5000\n"
        settings.write_text(self.home, "plain", text)
        self.assertEqual(self.load(), [])
        self.assertEqual(self.config.context.max_file_chars, 5000)
        self.assertEqual(
            self.config.origins["context.max_file_chars"], "project:project-settings/plain.toml"
        )

    def test_a_check_from_outside_is_asked_about_once(self) -> None:
        self.add(CHECK)
        self.assertEqual(len(self.load(False)), 1)
        self.assertEqual(self.config.checks, ())
        self.assertIn("make x", self.questions[0])
        self.assertIn("was changed outside ulak", self.questions[0])
        self.assertEqual(len(self.load()), 1)
        self.assertEqual([check.name for check in self.config.checks], ["x"])
        self.assertEqual(self.load(), [])
        # What ulak writes later keeps the approval.
        self.work.link(self.folder("more"), "plain")
        self.assertEqual(self.load(), [])
        self.assertEqual(len(self.config.checks), 1)

    def test_ulak_does_not_vouch_for_what_others_wrote(self) -> None:
        self.add(CHECK)
        self.work.link(self.folder("more"), "plain")
        self.assertEqual(len(self.load(False)), 1)
        self.assertEqual(self.config.checks, ())

    def test_what_weakens_nothing_is_not_asked_about(self) -> None:
        kept = ".git", ".ulak", "ulak.toml", ".ulakignore"
        self.add(f"[core]\nprotected_paths = {[*kept, 'secret/']}\n")
        self.assertEqual(self.load(), [])
        self.assertIn("secret/", self.config.core.protected_paths)

    def test_keys_of_the_user_are_ignored(self) -> None:
        self.add('[commands]\napproval = "auto"\n')
        self.load()
        self.assertEqual(self.config.commands.approval, "ask")
        self.assertTrue(any("commands.approval" in text for text in self.config.warnings))

    def test_the_table_changes_and_the_rest_stays(self) -> None:
        self.add("# mine\n[context]\n# why\nmax_file_chars = 5000 # so\n")
        self.work.link(self.folder("more"), "plain")
        text = self.file.read_text(encoding="utf-8")
        self.assertIn("# mine\n[context]\n# why\nmax_file_chars = 5000 # so\n", text)
        self.assertEqual(len(settings.read(self.home, "plain").paths), 2)
