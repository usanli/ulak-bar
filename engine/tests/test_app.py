"""The app's session and its local API."""

from __future__ import annotations

import http.client
import json
import re
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.app import AppTestCase
from tests.support.machine import default_config, sizes
from ulak.app import server as server_module
from ulak.app.server import AppServer
from ulak.app.session import AppSession
from ulak.core.config import load_config
from ulak.core.types import UlakError

EDIT = "@@ EDIT util.py\n@@ SEARCH\ndef helper(x):\n@@ REPLACE\ndef add_one(x):\n@@ END\n"
READ = "@@ READ util.py\n"
DONE = "@@ DONE\nRename helper\n@@ END\n"
SECRET = "AKIA" + "IOSFODNN7EXAMPLF"
TAG = re.compile(r"@@ ([A-Z]+)")


class ChatTests(AppTestCase):
    def text(self, path: str = "util.py") -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def test_a_task_from_the_first_text_to_the_next_message(self) -> None:
        session = self.make()
        self.assertEqual(session.poll(0, -1, 0)["state"]["phase"], "ready")
        first = self.ask(session, "rename helper")
        self.assertIn("## My message\nrename helper\n", first)
        self.give(session, "t1", "I will rename it.\n" + EDIT + READ)
        self.assertIn("def add_one(x):", self.request(session, "t2"))
        self.assertIn("def add_one(x):", self.text())
        self.give(session, "t2", "That was it.\n" + DONE)
        data = self.wait(session, lambda s: not s["busy"] and s["phase"] == "ready")
        self.assertEqual(self.texts(data, "prose"), ["I will rename it.", "That was it."])
        self.assertEqual(self.texts(data, "error") + self.texts(data, "notice"), [])
        self.assertTrue(self.ask(session, "and now?", "t3").endswith("## My message\nand now?\n"))

    def test_the_commands_each_mode_names(self) -> None:
        session = self.make()
        self.ask(session, "hello")
        for mode in ("ask", "plan", "edit", "auto"):
            with self.subTest(mode=mode):
                session.submit("mode", {"mode": mode, "now": "1"})
                data = self.wait(
                    session,
                    lambda s, m=mode: s["waiting"] and s["session"]["mode"] == m,
                )
                text = data["state"]["request"]
                self.assertIn(f", mode {mode})", text.split("\n")[0])
                tags = set(TAG.findall(text))
                self.assertTrue({"REPLY", "READ", "FIND", "TREE"} <= tags)
                self.assertFalse(tags & {"ASK", "PLAN"})
                self.assertEqual({"EDIT", "DONE"} <= tags, mode in ("edit", "auto"))
                self.assertIn("hello", text)

    def test_a_reply_that_is_refused_leaves_a_notice(self) -> None:
        session = self.make()
        first = self.ask(session, "go")
        session.submit("reply", {"text": first})
        data = self.idle(session)
        self.assertEqual(len(self.texts(data, "notice")), 1)
        self.assertTrue(data["state"]["waiting"])
        self.give(session, "t9", READ)
        self.assertIn("for t9", self.texts(self.idle(session), "notice")[-1])

    def test_a_question_and_its_answer(self) -> None:
        session = self.make()
        self.ask(session, "go")
        self.give(session, "t1", "Shall I?\n@@ DELETE util.py\n@@ RUN echo hello\n")
        data = self.wait(session, lambda s: s["prompt"] is not None)
        self.assertEqual(data["state"]["phase"], "awaiting_approval")
        self.assertEqual(self.texts(data, "prose"), ["Shall I?"])
        self.assertFalse(session.answer(99, "y"))
        self.assertTrue(self.answer(session, "n").startswith("DELETE util.py"))
        self.assertTrue(self.answer(session, "y").startswith("RUN echo hello: "))
        text = self.request(session, "t2")
        self.assertIn("DELETE util.py: not run: I said no", text)
        self.assertIn("\nhello\n", text)
        self.assertTrue((self.root / "util.py").exists())

    def test_approval_changes_within_a_reply(self) -> None:
        session = self.make()
        self.ask(session, "go")
        self.give(session, "t1", "@@ RUN echo one\n@@ RUN echo two\n@@ DELETE util.py\n")
        data = self.wait(session, lambda s: s["prompt"] is not None)
        session.submit("approval", {"approval": "auto"})
        session.answer(data["state"]["prompt"]["id"], "y")
        self.request(session, "t2")
        self.assertFalse((self.root / "util.py").exists())
        session.submit("approval", {"approval": "ask"})
        self.give(session, "t2", "@@ RUN echo three\n")
        self.answer(session, "n")
        with self.assertRaises(UlakError):
            session.submit("approval", {"approval": "always"})

    def test_closing_answers_an_open_question(self) -> None:
        session = self.make()
        self.ask(session, "go")
        self.give(session, "t1", "@@ DELETE util.py\n")
        self.wait(session, lambda s: s["prompt"] is not None)
        session.close()
        self.assertTrue((self.root / "util.py").exists())
        with self.assertRaises(UlakError):
            session.submit("continue", {})

    def test_another_mode_while_a_text_waits(self) -> None:
        session = self.make()
        self.ask(session, "go")
        self.give(session, "t1", READ)
        self.request(session, "t2")
        session.submit("mode", {"mode": "plan", "now": "1"})
        text = self.request(session, "t3")
        self.assertIn(", mode plan)", text)
        self.assertNotIn("@@ EDIT", text)
        self.give(session, "t3", EDIT)
        self.assertIn("not allowed in plan mode", self.request(session, "t4"))
        self.assertIn("def helper(x):", self.text())

    def test_new_chat(self) -> None:
        session = self.make()
        self.ask(session, "go")
        self.give(session, "t1", EDIT)
        self.request(session, "t2")
        session.submit("new_chat", {})
        text = self.request(session, "t3")
        self.assertIn("## So far", text)
        self.assertIn("## My message\ngo\n", text)

    def test_a_message_or_reply_at_the_wrong_time(self) -> None:
        session = self.make()
        session.submit("reply", {"text": READ})
        self.assertIn("no text is waiting", self.texts(self.idle(session), "error")[0])
        self.ask(session, "go")
        session.submit("message", {"text": "more"})
        data = self.idle(session)
        self.assertIn("t1 is still open", self.texts(data, "error")[-1])
        self.assertTrue(data["state"]["waiting"])
        for name in ("chat_new", "session"):
            with self.assertRaises(UlakError):
                session.submit(name, {"root": str(self.root)})
        with self.assertRaises(UlakError):
            session.submit("limit_set", {})

    def test_an_error_inside_ulak_does_not_end_the_worker(self) -> None:
        session = self.make()
        self.ask(session, "go")
        with mock.patch("ulak.core.loop.StepMachine._collect", side_effect=ValueError(SECRET)):
            self.give(session, "t1", READ)
            found = self.texts(self.idle(session), "error")
        self.assertIn("internal error", found[0])
        self.assertNotIn(SECRET, found[0])
        self.give(session, "t1", READ)
        self.request(session, "t2")

    def test_a_reply_two_chats_could_take(self) -> None:
        # Within one second only the reply of a newer chat counts.
        second, first = self.make(), self.make()
        self.ask(second, "go")
        self.ask(first, "go")
        self.give(first, "t1", EDIT)
        self.request(first, "t2")
        self.give(second, "t1", EDIT)
        self.assertIn("another chat of this folder", self.answer(second, "n"))
        self.assertTrue(self.idle(second)["state"]["waiting"])

    def test_parts(self) -> None:
        (self.root / "AGENTS.md").write_text("a line of rules\n" * 300, encoding="utf-8")
        session = self.make(sizes(default_config(), message=3000))
        self.assertIn("part 1", self.ask(session, "go")[:200])
        session.submit("reply", {"text": "@@ WAITING"})
        data = self.wait(session, lambda s: s["waiting"] and s["relay"]["part"] == 2)
        self.assertIn("part 2", data["state"]["request"][:200])

    def test_sizes_change_while_a_text_waits(self) -> None:
        session = self.make()
        before = self.ask(session, "go")
        for what, value in (("reply", "9000"), ("output", "5000"), ("file", "20000")):
            session.set_size(what, value)
        found = session.settings()["limits"]
        self.assertEqual(found["values"]["reply"], {"value": 9000})
        self.assertEqual(found["other"], {"output": 5000, "file": 20000})
        self.assertEqual(session.poll(0, -1, 0)["state"]["request"], before)
        self.give(session, "t1", READ)
        self.assertIn("under 9,000 characters", self.request(session, "t2"))
        stored = (self.global_dir / "config.toml").read_text(encoding="utf-8")
        self.assertIn("output_max_chars = 5000", stored)
        self.assertIn("max_file_chars = 20000", stored)


class FolderTests(AppTestCase):
    def app(self) -> AppSession:
        """As the app starts it: no folder yet, the configuration read with each folder."""

        def load(root: Path, confirm: Any, settings: Any) -> Any:
            return load_config(
                root, global_dir=self.global_dir, env={}, cli={}, confirm=confirm,
                settings=settings,
            )

        return self.make(load=load, needs_folder=True)

    def test_a_folder_first(self) -> None:
        session = self.app()
        session.submit("message", {"text": "go"})
        self.assertEqual(self.texts(self.idle(session), "error"), ["no folder is open"])
        for folder in ("", str(self.root / "none"), str(Path.home())):
            session.submit("chat_new", {"root": folder})
            self.assertTrue(self.idle(session)["state"]["needs_folder"])
        session.submit("chat_new", {"root": str(self.root)})
        state = self.idle(session)["state"]
        self.assertEqual((state["needs_folder"], state["root"]), (False, str(self.root)))
        self.ask(session, "go")

    def test_a_chat_opened_again(self) -> None:
        session = self.app()
        session.submit("chat_new", {"root": str(self.root)})
        self.idle(session)
        session.submit("mode", {"mode": "plan"})
        text = self.ask(session, "go")
        name = session.poll(0, -1, 0)["state"]["session"]["id"]
        session.close()
        again = self.app()
        again.submit("session", {"root": str(self.root), "id": name})
        state = self.idle(again)["state"]
        self.assertEqual((state["phase"], state["waiting"]), ("paused", False))
        self.assertEqual(state["session"], {"id": name, "mode": "plan"})
        again.submit("continue", {})
        self.assertEqual(self.request(again, "t1"), text)
        self.give(again, "t1", READ)
        self.assertIn("return x + 1", self.request(again, "t2"))
        third = self.app()
        third.submit("session", {"root": str(self.root), "id": "20260101T000000Z-0000"})
        self.assertEqual(len(self.texts(self.idle(third), "error")), 1)

    def test_a_project_file_that_wants_more_is_asked_about(self) -> None:
        (self.root / "ulak.toml").write_text('[commands]\nallow = ["make x"]\n', encoding="utf-8")
        session = self.app()
        session.submit("approval", {"approval": "most"})
        session.submit("chat_new", {"root": str(self.root)})
        self.assertIn("make x", self.answer(session, "n"))
        data = self.idle(session)
        self.assertEqual(len(self.texts(data, "warning")), 1)
        self.assertNotIn("make x", session.config.commands.allow)
        self.assertEqual(session.config.commands.approval, "most")


class ServerTests(AppTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.session = self.make()
        self.server = AppServer(self.session)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(
        self, method: str, path: str, body: Any = None, **headers: str | None
    ) -> tuple[int, Any]:
        sent = {"X-Ulak-Token": self.server.token, "Content-Type": "application/json"}
        for name, value in headers.items():
            sent.pop(name.replace("_", "-"), None)
            if value is not None:
                sent[name.replace("_", "-")] = value
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        try:
            connection.request(method, path, data, sent)
            answer = connection.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    def test_address(self) -> None:
        self.assertRegex(self.server.url, r"^http://127\.0\.0\.1:\d+/#t=[\w-]{40,}$")

    def test_who_may_call(self) -> None:
        for headers, status in (
            ({"X_Ulak_Token": None}, 401),
            ({"X_Ulak_Token": "x"}, 401),
            ({"X_Ulak_Token": "\u00fc"}, 401),
            ({"Host": "example.invalid"}, 403),
            ({"Host": f"localhost:{self.server.port}"}, 200),
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.call("GET", "/api/settings", **headers)[0], status)

    def test_bad_requests(self) -> None:
        with mock.patch.object(server_module, "MAX_BODY", 50):
            self.assertEqual(self.call("POST", "/api/command", {"name": "x" * 60})[0], 413)
        for path, body, headers, status in (
            ("/api/command", b"{", {}, 400),
            ("/api/command", [1], {}, 400),
            ("/api/command", {"name": "message", "payload": 3}, {}, 400),
            ("/api/command", {}, {"Content_Type": "text/plain"}, 415),
            ("/api/command", {"name": "nope"}, {}, 409),
            ("/api/answer", {"id": "1", "value": "y"}, {}, 400),
            ("/api/answer", {"id": 1, "value": "y"}, {}, 409),
            ("/api/size", {"what": "output", "value": "3"}, {}, 409),
            ("/api/measure", {"what": "output"}, {}, 409),
            ("/api/review", {"action": "undo", "what": "all"}, {}, 409),
            ("/api/other", {}, {}, 404),
        ):
            with self.subTest(path=path, body=body):
                found, answer = self.call("POST", path, body, **headers)  # type: ignore[arg-type]
                self.assertEqual(found, status)
                self.assertTrue(answer["error"])
        self.assertEqual(self.call("GET", "/")[0], 404)

    def test_a_chat(self) -> None:
        ok = (200, {"ok": True})
        message = {"name": "message", "payload": {"text": "go"}}
        self.assertEqual(self.call("POST", "/api/command", message), ok)
        self.wait(self.session, lambda s: s["waiting"])
        status, data = self.call("GET", "/api/poll?after=0&version=-1&wait=0")
        self.assertEqual((status, data["state"]["phase"]), (200, "waiting"))
        self.assertEqual(data["state"]["relay"], {"turn_id": "t1", "part": 1, "parts": 1})
        again = self.call("GET", f"/api/poll?after=0&version={data['version']}&wait=0.05")
        self.assertEqual(again, (200, data))
        self.assertEqual(self.call("GET", "/api/review")[1]["files"], [])

    def test_sizes(self) -> None:
        self.assertEqual(
            self.call("POST", "/api/size", {"what": "request", "value": 16000}),
            (200, {"ok": True}),
        )
        limits = self.call("GET", "/api/settings")[1]["limits"]
        self.assertEqual(limits["values"]["request"], {"value": 16000})
        text = self.call("POST", "/api/measure", {"what": "request"})[1]["text"]
        self.assertTrue(text.startswith("ulak size check (request)"))
        line = text.split("\n")[3]
        reply = "ULAK-LAST " + " ".join(line.split()[:2])
        found = self.call("POST", "/api/measure", {"what": "request", "reply": reply})[1]
        self.assertEqual(found["measured"], text.index(line) + len(line) + 1)
        self.assertIn("suggested", found)


if __name__ == "__main__":
    unittest.main()
