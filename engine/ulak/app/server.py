"""The local API the menu bar app talks to.

- `GET  /api/poll?after=SEQ&version=V&wait=S` the new blocks and the state
  once something changed (`AppSession.poll`);
- `POST /api/command` `{"name": ..., "payload": {...}}` (`AppSession.submit`);
- `POST /api/answer` `{"id": N, "value": "y"}` the answer to a question;
- `GET  /api/settings` the sizes in force, `POST /api/size`
  `{"what": ..., "value": ...}` saves one;
- `POST /api/measure` `{"what": ...}` the text of a size check, with
  `"reply"` what the chat's answer to it says;
- `GET  /api/memory` the Memory page, `POST /api/memory` what the user does
  there: undo, open, project, tidy, clean_old, settings;
- `GET  /api/review` what the chat changed, `POST /api/review` undoes,
  brings back, commits or reads one diff.

The server listens on 127.0.0.1 only, on a free port. Every request carries
the random token printed with the address in the `X-Ulak-Token` header, and
its Host header must be the loopback address (DNS rebinding). An error has a
status of 400 and above and `{"error": message}`; 409 means that ulak is
busy or that something changed since.
"""

from __future__ import annotations

import hmac
import json
import math
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ulak.app import sizes
from ulak.app.review import ReviewError
from ulak.app.session import AppSession
from ulak.core.types import UlakError

HOST = "127.0.0.1"
MAX_BODY = 16 * 1024 * 1024
# The longest a poll may wait, in seconds.
MAX_WAIT = 25.0


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, session: AppSession, *, token: str | None = None) -> None:
        self.session = session
        self.token = token or secrets.token_urlsafe(32)
        super().__init__((HOST, 0), _Handler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/#t={self.token}"

    def handle_error(self, request: Any, client_address: Any) -> None:
        # An app that quits drops its poll.
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class _Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _Handler(BaseHTTPRequestHandler):
    server: AppServer
    protocol_version = "HTTP/1.1"
    server_version = "ulak"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def _answer(self, handle: Any) -> None:
        try:
            self._check()
            self._send(200, handle(self.path.partition("?")[0]))
        except (_Refused, ReviewError) as error:
            # The body may be unread: the connection cannot carry another request.
            self.close_connection = True
            self._send(error.status, {"error": str(error)})
        except (UlakError, OSError) as error:
            if isinstance(error, (ConnectionError, TimeoutError)):
                raise
            self._send(409, {"error": self.server.session.printable(error)})

    def _send(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _check(self) -> None:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in (f"{HOST}:{self.server.port}", f"localhost:{self.server.port}"):
            raise _Refused(403, "wrong host")
        given = (self.headers.get("X-Ulak-Token") or "").encode("utf-8")
        if not hmac.compare_digest(given, self.server.token.encode("utf-8")):
            raise _Refused(401, "missing or wrong token")

    def _body(self) -> dict[str, Any]:
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            raise _Refused(415, "the body must be JSON")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise _Refused(400, "bad Content-Length") from None
        if not 0 <= length <= MAX_BODY:
            raise _Refused(413, "the body is too large")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise _Refused(400, "the body is not valid JSON") from None
        if not isinstance(value, dict):
            raise _Refused(400, "the body must be a JSON object")
        return value

    def _get(self, path: str) -> Any:
        session = self.server.session
        if path == "/api/poll":
            after, version = int(self._number("after", 0)), int(self._number("version", -1))
            return session.poll(after, version, min(max(self._number("wait", 0), 0), MAX_WAIT))
        if path == "/api/settings":
            return session.settings()
        if path == "/api/review":
            return session.review()
        if path == "/api/memory":
            return session.memory()
        raise _Refused(404, "not found")

    def _post(self, path: str) -> Any:
        session = self.server.session
        body = self._body()
        if path == "/api/command":
            payload = body.get("payload", {})
            if not isinstance(payload, dict):
                raise _Refused(400, "the payload must be an object")
            session.submit(str(body.get("name")), payload)
        elif path == "/api/answer":
            prompt, value = body.get("id"), body.get("value")
            if not isinstance(prompt, int) or not isinstance(value, str | None):
                raise _Refused(400, "id must be a number and value a string")
            if not session.answer(prompt, value):
                raise _Refused(409, "that question is not open")
        elif path == "/api/size":
            session.set_size(str(body.get("what")), str(body.get("value")))
        elif path == "/api/measure":
            what = str(body.get("what"))
            if "reply" not in body:
                return {"text": sizes.build_check(what)}
            measured = sizes.read_check(what, str(body["reply"]))
            return {"measured": measured, "suggested": sizes.suggestion(measured)}
        elif path == "/api/review":
            return session.review_action(body)
        elif path == "/api/memory":
            return session.memory_action(body)
        else:
            raise _Refused(404, "not found")
        return {"ok": True}

    def _number(self, key: str, default: float) -> float:
        """A number of the query; only plain names and numbers are expected there."""
        for pair in self.path.partition("?")[2].split("&"):
            name, _, value = pair.partition("=")
            if name == key:
                try:
                    number = float(value)
                except ValueError:
                    return default
                return number if math.isfinite(number) else default
        return default


def serve(server: AppServer) -> None:
    """Print the address and serve until the app stops the process; no chat ends by that."""
    server.session.start()
    print(f"ulak: {server.url}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.session.close()
        server.server_close()
