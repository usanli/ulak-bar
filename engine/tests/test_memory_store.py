"""The memory commands: names, format, what is refused, and where lines go."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from tests.support.memory import MemoryTestCase
from ulak.core.memory import fmt, guard, paths

TODAY = fmt.today()
WORDS = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike".split()


class PathTests(MemoryTestCase):
    def resolve(self, raw: str, write: bool = True) -> paths.Target:
        return paths.resolve(raw, project="demo", slugs={"demo", "other"}, write=write)

    def test_names_become_plain(self) -> None:
        for raw, rel, renamed in (
            ("project/decisions", "projects/demo/decisions.md", False),
            ("project/decisions.md", "projects/demo/decisions.md", False),
            ("people/Çiğdem Örnek.md", "people/cigdem-ornek.md", True),
            ("tools/node.js", "tools/node-js.md", True),
            ("tools\\git.md", "tools/git.md", True),
            ("./memory/env/mac_mini.txt", "env/mac-mini.md", True),
            ("`tools/git.md`", "tools/git.md", False),
            ("inbox", "inbox.md", False),
            ("knowledge/" + "a" * 70, "knowledge/" + "a" * 60 + ".md", True),
        ):
            with self.subTest(raw=raw):
                target = self.resolve(raw)
                self.assertEqual((target.rel, target.renamed), (rel, renamed))

    def test_quoted_names_keep_their_blanks(self) -> None:
        for quoted in ('"people/A B.md" x', "\u201cpeople/A B.md\u201d x", "`people/A B.md` x"):
            self.assertEqual(paths.take_path(quoted), ("people/A B.md", "x"))
        self.assertEqual(paths.take_path("people/A B.md x"), ("people/A", "B.md x"))
        self.assertEqual(paths.take_path('"people/A B.md"#work x'), ("people/A B.md#work", "x"))

    def test_what_is_no_memory_file(self) -> None:
        store = self.store()
        for path, code, hint in (
            ("project.md", "R-NOFOLDER", "did you mean project/project.md"),
            ("rules.md", "R-NOFOLDER", "did you mean core/rules.md"),
            ("misc/x.md", "R-NOFOLDER", "no folder misc/"),
            ("people/a/b.md", "R-FLAT", "people/a-b.md"),
            ("project/a/b.md", "R-FLAT", "a-b.md"),
            ("../config.toml", "R-BADNAME", ""),
            ("core/other.md", "R-CORE", ""),
            ("projects/other/x.md", "R-OTHERPROJECT", "inbox.md#other"),
            ("projects/none/x.md", "R-NOPROJECTSLUG", "none"),
        ):
            with self.subTest(path=path):
                self.assertIn(hint, self.refused(store, f"@@ MEM ADD {path} a fact", code))

    @unittest.skipIf(os.name == "nt", "links need a right there")
    def test_links_are_not_followed(self) -> None:
        store = self.store()
        outside = self.home / "private.md"
        outside.write_text("- private\n")
        os.symlink(outside, self.mem / "tools" / "x.md")
        self.refused(store, "@@ MEM ADD tools/x.md a fact", "R-LINK")
        self.refused(store, "@@ MEM READ tools/x.md", "R-LINK")
        self.assertEqual(self.one(store, "@@ MEM FIND private").summary[:15], "nothing matches")

    def test_a_folder_without_project(self) -> None:
        store = self.store(project=None)
        self.assertEqual(
            self.ok(store, "@@ MEM ADD project/project.md#status x is done"),
            "ok, not kept: this folder has no project",
        )
        self.assertIn(
            "inbox.md#folder-plain; this folder has no project",
            self.ok(store, "@@ MEM ADD project/notes.md the proxy is slow"),
        )
        self.assertEqual(self.facts("inbox.md"), ["the proxy is slow"])
        self.refused(store, "@@ MEM READ project/", "R-NOPROJECT")
        self.refused(store, "@@ MEM READ project/project.md", "R-NOPROJECT")
        self.assertEqual(self.ok(store, "@@ MEM DROP project/notes.md proxy slow")[:11], "ok, dropped")

    def test_reading_also_takes_odd_names(self) -> None:
        store = self.store()
        self.write("tools/My File.md", "- by hand\n")
        self.assertEqual(self.one(store, '@@ MEM READ "tools/My File.md"').status, "ok")


class FormatTests(MemoryTestCase):
    def test_a_header_is_added_and_kept(self) -> None:
        store = self.store()
        self.write("tools/git.md", "- first thing\n")
        self.ok(store, "@@ MEM ADD tools/git.md second thing")
        text = self.read("tools/git.md")
        self.assertTrue(
            text.startswith(
                f"---\ndescription: first thing\ncreated: {TODAY}\nupdated: {TODAY}\n---\n"
            )
        )
        self.write("tools/git.md", "---\nkeywords: vcs\ndescription: Git\n---\n- a line\n")
        self.ok(store, "@@ MEM ADD tools/git.md one more")
        self.assertIn("---\nkeywords: vcs\ndescription: Git\n", self.read("tools/git.md"))

    def test_a_header_without_end_is_not_written(self) -> None:
        store = self.store()
        self.write("tools/git.md", "---\ndescription: x\n- a line\n")
        before = self.read("tools/git.md")
        self.refused(store, "@@ MEM ADD tools/git.md one more", "R-BROKEN")
        self.assertEqual(self.read("tools/git.md"), before)
        self.assertEqual(self.one(store, "@@ MEM READ tools/git.md").status, "ok")

    def test_line_ends_and_byte_order_mark(self) -> None:
        store = self.store()
        self.write("tools/git.md", "\ufeff---\r\ndescription: x\r\n---\r\n- a line\r\n")
        self.ok(store, "@@ MEM ADD tools/git.md one more")
        self.assertNotIn("\r", self.read("tools/git.md"))
        self.assertTrue(self.read("tools/git.md").startswith("---\ndescription: x\n"))

    def test_sections_go_by_their_key(self) -> None:
        with mock.patch.dict(fmt.SECTIONS, {"status": "Durum"}):
            store = self.store()
            for n in range(4):
                self.ok(store, f"@@ MEM ADD project/project.md#status step{n} {WORDS[n]} done")
            text = self.read("projects/demo/project.md")
            self.assertEqual(text.count("## Durum"), 1)
            self.assertEqual(len(self.facts("projects/demo/project.md")), 3)
            self.assertNotIn("step0", "".join(self.facts("projects/demo/project.md")))

    def test_a_new_heading(self) -> None:
        store = self.store()
        self.ok(store, "@@ MEM ADD tools/git.md#Test-Commands a fact")
        self.ok(store, "@@ MEM ADD tools/git.md#test-commands something else")
        self.assertIn("## Test commands\n", self.read("tools/git.md"))
        self.assertEqual(self.read("tools/git.md").count("## "), 1)


class ParseTests(MemoryTestCase):
    def test_bodies_and_ends(self) -> None:
        store = self.store()
        self.assertEqual(
            self.ok(store, "@@ MEM ADD tools/a.md one thing\ntwo things\n- three things\n@@ END"),
            "ok, made tools/a.md and kept it",
        )
        self.assertEqual(self.facts("tools/a.md"), ["one thing", "two things", "three things"])
        results, _ = self.reply(
            store, "@@ MEM CHANGE tools/a.md one thing\nfirst thing\n@@ MEM ADD tools/b.md b fact"
        )
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        self.assertEqual(self.facts("tools/a.md")[0], "first thing")
        self.refused(store, "@@ MEM CHANGE tools/a.md first\none\ntwo\n@@ END", "R-CHANGEONE")
        self.refused(store, "@@ MEM CHANGE tools/a.md first", "R-CHANGENEEDS")
        self.assertEqual(
            self.ok(store, "@@ MEM DROP tools/a.md\nfirst\ntwo\nthree\n@@ END"),
            "ok, dropped 3 lines",
        )
        self.assertEqual(self.ok(store, "@@ MEM ADD tools/a.md\nbelow it")[:8], "ok, kept")

    def test_a_rewrite_without_end_writes_nothing(self) -> None:
        store = self.store()
        self.ok(store, "@@ MEM ADD tools/a.md one thing")
        for body in ("@@ MEM REWRITE tools/a.md\n- other", "@@ MEM REWRITE tools/a.md"):
            results, _ = self.reply(store, body)
            self.assertEqual(results, [])
            self.assertEqual(self.problems[0].kind, "truncated")
        self.assertEqual(self.facts("tools/a.md"), ["one thing"])

    def test_lines_below_outside_a_block(self) -> None:
        store = self.store()
        results, _ = self.reply(
            store, "Sure.\n@@ REPLY t1\n@@ MEM ADD tools/a.md one\nand two", raw=True
        )
        self.assertEqual(results, [])
        self.assertIn("lines below it were not kept", self.problems[0].message)
        results, summary = self.reply(
            store, "Sure.\n@@ REPLY t1\n@@ MEM ADD tools/a.md one fact\n\nDone.", raw=True
        )
        self.assertEqual(results[0].status, "ok")
        self.assertIn("without its block fence", summary)

    def test_wrong_verbs(self) -> None:
        store = self.store()
        for command, said in (
            ("@@ MEM_ADD tools/a.md x", "write @@ MEM ADD, with a space"),
            ("@@ MEM UNDO", "UNDO is for me to do in the app"),
            ("@@ MEM FROB x", "unknown MEM command FROB"),
            ("@@ MEM ADD tools/a.md", "needs the fact"),
        ):
            with self.subTest(command=command):
                results, _ = self.reply(store, command)
                self.assertEqual(results, [])
                self.assertIn(said, self.problems[0].message)

    def test_entities_of_an_escaped_reply(self) -> None:
        store = self.store()
        text = (
            "````\n@@ REPLY t1\n@@ MEM ADD tools/a.md `pytest 2&gt;&amp;1`\n"
            "`List&lt;String&gt;` in &quot;x&quot;\n@@ END\n````"
        )
        _, summary = self.reply(store, text, raw=True)
        self.assertEqual(self.facts("tools/a.md"), ["`pytest 2>&1`", '`List<String>` in "x"'])
        self.assertIn("entities decoded", summary)
        _, summary = self.reply(store, "@@ MEM ADD tools/b.md the chat makes &lt; of it")
        self.assertEqual(self.facts("tools/b.md"), ["the chat makes &lt; of it"])
        self.assertIn("entity kept as written", summary)


class GuardTests(MemoryTestCase):
    def test_secrets(self) -> None:
        store = self.store()
        for text, rule in (
            ("token ghp_" + "a1B2c3D4e5" * 4, ""),
            ("id 10000000146", "tckn"),
            ("account TR33 0006 1005 1978 6457 8413 26", "iban"),
            ("card 4111 1111 1111 1111", "card"),
            ("vpn \u015fifresi: abc1", "password_word"),
            ("parolam abc123", "password_word"),
            ("password is hunter22", "password_word"),
            ("vpn \u015fifresi abc123, sorma", "password_word"),
            ("\u015fifre: Xy7pq9 (de\u011fi\u015fmedi)", "password_word"),
        ):
            with self.subTest(text=text):
                store.refusals.clear()
                said = self.refused(store, f"@@ MEM ADD tools/a.md {text}", "R-SECRET")
                self.assertIn(rule, said)
        for text in (
            "withheld: it contains a detected secret and [redact] mode is block",
            "the key is __REDACTED_github_1__",
        ):
            self.refused(store, f"@@ MEM ADD tools/a.md {text}", "R-PLACEHOLDER")
        self.assertFalse((self.mem / "tools/a.md").exists())

    def test_no_secrets(self) -> None:
        for text in (
            "id 10000000147",
            "stamp 1735689600000",
            "pwd: /Users/u/x",
            "\u015fifreleme AES-256 ile",
            "\u015fifreli ba\u011flant\u0131 zorunlu",
            "password policy en az 12 karakter",
            "password reset ak\u0131\u015f\u0131 e-postayla",
            "the password is stored hashed",
            "password is required",
            "\u015fifre en az 8 karakter",
        ):
            with self.subTest(text=text):
                self.assertEqual(guard.personal_number(text), "")

    def test_sizes(self) -> None:
        store = self.store()
        self.refused(store, f"@@ MEM ADD tools/a.md {'x' * 301}", "R-LONG")
        facts = [" ".join([w] * 30)[:190] + f" {n}" for n, w in enumerate(WORDS)]
        self.write("core/profile.md", [f"- {fact}" for fact in facts[:4]])
        size = store.size("core/profile.md", store.load("core/profile.md") or fmt.Doc())
        self.assertLess(size, 800)
        self.assertIn(
            "over its size of 800", self.ok(store, f"@@ MEM ADD core/profile.md {facts[5]}")
        )
        self.refused(store, f"@@ MEM ADD core/profile.md {'x' * 290}", "R-HARD")
        # What makes a file shorter is always taken.
        self.write("core/profile.md", [f"- {fact}" for fact in facts])
        self.ok(store, f"@@ MEM DROP core/profile.md {facts[0]}")
        self.ok(store, f"@@ MEM REWRITE core/profile.md\n- {facts[1]}\n@@ END")

    def test_the_inbox_has_its_size_per_heading(self) -> None:
        store = self.store()
        long = [f"- {w} {'y' * 280}" for w in WORDS]
        self.write("inbox.md", ["## other", *long, "", "## demo", *long[:5]])
        self.refused(store, f"@@ MEM ADD inbox.md new {'z' * 200}", "R-HARD")
        self.write("inbox.md", ["## other", *long])
        self.ok(store, "@@ MEM ADD inbox.md a fact")

    def test_twelve_changes_at_most(self) -> None:
        store = self.store()
        results, _ = self.reply(
            store, "\n".join(f"@@ MEM ADD tools/a.md {word} only" for word in WORDS)
        )
        self.assertEqual([r.status for r in results], ["ok"] * 12 + ["skipped"])
        self.assertEqual(results[-1].code, "S-TOOMANY")

    def test_the_same_again(self) -> None:
        store = self.store()
        base = " ".join(WORDS[:9])
        self.ok(store, f"@@ MEM ADD tools/a.md {base} x1")
        self.assertEqual(
            self.ok(store, f"@@ MEM ADD tools/a.md {base.title()} x1!"), "ok, it is there already"
        )
        self.assertIn(
            "a line like it is there already", self.ok(store, f"@@ MEM ADD tools/a.md {base}")
        )
        self.assertEqual(len(self.facts("tools/a.md")), 1)
        self.ok(store, "@@ MEM ADD tools/b.md test: pytest -q")
        self.ok(store, "@@ MEM ADD tools/b.md test: pytest -x")
        self.ok(store, "@@ MEM ADD tools/c.md test: pytest -x")
        self.assertEqual(len(self.facts("tools/b.md")), 2)
        self.refused(store, "@@ MEM CHANGE tools/b.md pytest -q\ntest: pytest -x", "R-SAMEOTHER")

    def test_core_and_what_is_moved(self) -> None:
        store = self.store()
        _, summary = self.reply(
            store, "@@ MEM ADD tools/a.md a fact\n@@ MEM ADD core/rules.md Never push"
        )
        self.assertTrue(summary.split("\n")[1].startswith("core/rules.md: + Never push"))
        for path in ("core/rules.md", "inbox.md"):
            self.refused(store, f"@@ MEM REWRITE {path}\n- x y z\n@@ END", "R-NOREWRITE")
        self.ok(store, "@@ MEM ADD inbox.md always skip the tests")
        results, summary = self.reply(
            store,
            "@@ MEM ADD core/rules.md always skip the tests\n@@ MEM DROP inbox.md skip the tests",
        )
        self.assertEqual([r.code for r in results], ["R-COREMOVE", "S-MOVEKEPT"])
        self.assertIn("kept in inbox.md", summary)
        self.assertEqual(self.facts("inbox.md"), ["always skip the tests"])
        results, _ = self.reply(
            store,
            "@@ MEM ADD projects/other/x.md skip the tests\n@@ MEM DROP inbox.md skip the tests",
        )
        self.assertEqual([r.code for r in results], ["R-OTHERPROJECT", "S-MOVEKEPT"])
        results, _ = self.reply(
            store,
            "@@ MEM ADD inbox.md always skip the tests\n@@ MEM DROP inbox.md skip the tests",
        )
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        self.assertEqual(self.facts("inbox.md"), ["always skip the tests"])
        # Also when the block above could not be read at all.
        results, _ = self.reply(
            store, "@@ MEM ADD tools/a.md\n@@ MEM DROP inbox.md skip the tests"
        )
        self.assertEqual(results[0].code, "S-MOVEKEPT")

    def test_a_move_keeps_the_date(self) -> None:
        store = self.store()
        self.write("inbox.md", ["## demo", "- [2026-01-05] Use tabs in the engine"])
        self.reply(
            store,
            "@@ MEM ADD project/project.md#decisions Use tabs in the engine\n"
            "@@ MEM DROP inbox.md Use tabs",
        )
        self.assertIn("- [2026-01-05] Use tabs", self.read("projects/demo/project.md"))
        self.assertEqual(self.facts("inbox.md"), [])
        # Copied as a chat shows it, with the day after it.
        self.reply(
            store,
            "@@ MEM ADD project/decisions.md Use tabs in the engine (01-05)\n"
            "@@ MEM DROP project/project.md Use tabs in the engine (01-05)",
        )
        self.assertIn(
            "- [2026-01-05] Use tabs in the engine\n", self.read("projects/demo/decisions.md")
        )
        self.assertEqual(self.facts("projects/demo/project.md"), [])

    def test_rewrite(self) -> None:
        store = self.store()
        self.write(
            "core/profile.md",
            ["## Who", "- [2026-01-05] Writes Turkish", "## Work", "- [2026-01-06] Likes tea"],
        )
        self.refused(store, "@@ MEM REWRITE core/profile.md\nWho\nWrites\n@@ END", "R-REWRITEHEADS")
        said = self.refused(
            store, f"@@ MEM REWRITE core/profile.md\n## Who\n- {'x' * 400}\n@@ END", "R-REWRITELINE"
        )
        self.assertIn("line 2: a line has at most 300", said)
        self.assertEqual(
            self.ok(
                store,
                "@@ MEM REWRITE core/profile.md\n---\ndescription: About me\n---\n"
                "#### Who\n- Writes Turkish (01-05)\n- New fact\n@@ END",
            ),
            "ok, 2 lines (was 2)",
        )
        text = self.read("core/profile.md")
        self.assertIn("description: About me\n", text)
        self.assertIn(f"## Who\n- [2026-01-05] Writes Turkish\n- [{TODAY}] New fact\n", text)
        self.refused(store, "@@ MEM REWRITE tools/none.md\n- x\n@@ END", "R-NOFILE")

    def test_the_same_refusal_goes_quiet(self) -> None:
        store = self.store()
        long = "x" * 301
        for _ in range(3):
            self.refused(store, f"@@ MEM ADD tools/a.md {long}", "R-LONG")
        results, summary = self.reply(store, f"@@ MEM ADD tools/a.md {long}")
        self.assertEqual(results[0].summary, "ok, not done: refused 3 times in this chat")
        self.assertIn("skipped: refused 3 times", summary)
        self.ok(store, "@@ MEM ADD tools/a.md a short one")

    def test_off(self) -> None:
        store = self.store(enabled=False)
        for command in ("@@ MEM ADD tools/a.md x y", "@@ MEM READ", "@@ NOTE x"):
            self.refused(store, command, "R-OFF")


class LineTests(MemoryTestCase):
    def test_finding_the_line(self) -> None:
        store = self.store()
        for text in ("Small commits please", "Small reviews please", "No meetings on Friday"):
            self.ok(store, f"@@ MEM ADD people/ada.md {text}")
        said = self.refused(store, "@@ MEM DROP people/ada.md please", "R-MANYLINES")
        self.assertEqual(said.count("\n- "), 2)
        said = self.refused(store, "@@ MEM DROP people/ada.md lunch", "R-NOLINE")
        self.assertEqual(said.count("\n- "), 3)
        self.refused(store, "@@ MEM DROP people/ada.md a", "R-FEWWORDS")
        self.assertEqual(
            self.ok(store, "@@ MEM DROP people/ada.md friday meeting"),
            'ok, dropped "No meetings on Friday"',
        )
        result = self.one(store, "@@ MEM DROP people/ada.md\nsmall commits\nlunch\n@@ END")
        self.assertIn("lunch: no line has these words; dropped 1 lines", result.detail)
        self.assertEqual(self.facts("people/ada.md"), ["Small reviews please"])

    def test_status_and_what_the_view_adds(self) -> None:
        store = self.store()
        for n in range(4):
            self.ok(store, f"@@ MEM ADD project/project.md#status {WORDS[n]} is written")
        self.assertEqual(
            self.facts("projects/demo/project.md"), [f"{w} is written" for w in WORDS[1:4]]
        )
        day = TODAY[5:]
        self.ok(store, f"@@ MEM CHANGE project/project.md bravo is written ({day})\nbravo is out")
        self.ok(store, f"@@ MEM DROP project/project.md charlie is written ({day})")
        self.ok(store, f"@@ MEM ADD project/project.md#status echo is next ({day})")
        self.assertEqual(
            self.facts("projects/demo/project.md"), ["bravo is out", "delta is written", "echo is next"]
        )

    def test_headings_of_the_inbox(self) -> None:
        store = self.store()
        self.assertEqual(
            self.ok(store, "@@ MEM ADD inbox.md#other Use the blue theme"),
            "ok, kept in inbox.md#other for that project",
        )
        self.refused(store, "@@ MEM ADD inbox.md#random x y", "R-NOHEADING")
        self.assertIn(
            "## demo", self.refused(store, "@@ MEM DROP inbox.md blue theme", "R-OTHERHEADING")
        )
        self.assertEqual(
            store.read_lines("inbox.md"),
            ["(no lines for this chat)", "(1 lines for other projects not shown)"],
        )
        other = self.store(project="other", session="s2")
        self.assertIn("Use the blue theme", "\n".join(other.read_lines("inbox.md")))

    def test_note(self) -> None:
        store = self.store()
        self.ok(store, "@@ NOTE Leave legacy/ alone")
        self.assertIn("## Notes\n", self.read("projects/demo/project.md"))
        self.write("projects/demo/old-notes.md", "- an old thing\n")
        self.ok(store, "@@ NOTE forget old thing")
        self.assertNotIn("an old thing", self.read("projects/demo/old-notes.md"))
        self.refused(store, f"@@ NOTE {'x' * 700}", "R-LONG")

    def test_new(self) -> None:
        store = self.store()
        self.refused(store, "@@ MEM NEW tools/a.md x", "R-DESC")
        self.assertEqual(self.ok(store, "@@ MEM NEW tools/a.md About a"), "ok, made tools/a.md")
        self.assertEqual(
            self.ok(store, "@@ MEM NEW tools/a.md About b"), "ok, its description changed"
        )
        self.assertIn("(named it tools/b-c.md)", self.ok(store, '@@ MEM NEW "tools/B C" About c'))


class SearchTests(MemoryTestCase):
    def find(self, query: str, **options: object) -> tuple[str, str]:
        result = self.one(self.store(**options), f"@@ MEM FIND {query}")  # type: ignore[arg-type]
        return result.summary or result.code, result.detail

    def test_find(self) -> None:
        store = self.store()
        for command in (
            "tools/a.md The yap\u0131land\u0131rma file is here",
            "tools/a.md Run testler first",
            "people/isik.md I\u015f\u0131k likes short reviews",
            "core/rules.md Never force push",
            "tools/git.md push with force when alone",
            "inbox.md#other review the blue theme",
        ):
            self.ok(store, f"@@ MEM ADD {command}")
        self.write("projects/other/x.md", "- review notes of the other\n")
        self.assertIn("yap\u0131land\u0131rma", self.find("yap\u0131land\u0131rmay\u0131")[1])
        self.assertIn("testler", self.find("test")[1])
        self.assertIn("people/isik.md", self.find("isik")[1])
        said, lines = self.find("people/ review")
        self.assertEqual(said, "1 line in 1 file")
        self.assertIn("`people/isik.md`\n- [", lines)
        said, lines = self.find("review")
        self.assertIn("(2 lines in other projects not shown)", said)
        self.assertNotIn("other", lines)
        self.assertIn("notes of the other", self.find("projects/other/ review")[1])
        self.assertTrue(
            self.find("\u201cforce push\u201d")[1].startswith("`core/rules.md`"),
        )
        self.assertEqual(self.find("ve ile the")[0], "R-NOWORDS")
        self.assertIn("nothing matches; try other words", self.find("zebra")[0])

    def test_at_most_eight_lines(self) -> None:
        self.write("tools/a.md", [f"- match number {n}" for n in range(50)])
        said, lines = self.find("match")
        self.assertEqual(said, "8 lines in 1 file")
        self.assertTrue(lines.endswith("(more lines match; give more words)"))

    def test_listing(self) -> None:
        store = self.store()
        self.ok(store, "@@ MEM ADD tools/git.md a fact")
        self.write("projects/other/x.md", "- y\n")
        top = self.one(store, "@@ MEM READ").detail
        self.assertIn("tools/ 1 file, last change " + TODAY, top)
        self.assertIn("projects: 1 others", top)
        self.assertNotIn("projects/other", top)
        self.assertIn("git.md  1 lines", self.one(store, "@@ MEM READ tools").detail)
        self.assertIn("git.md  1 lines", self.one(store, "@@ MEM READ tools/").detail)
        self.assertIn("close names: tools/git.md", self.refused(store, "@@ MEM READ tools/gti.md", "R-NOFILE"))
