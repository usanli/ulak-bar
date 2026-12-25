"""`ulak gui`: the local web interface (decision 0038).

The server listens on 127.0.0.1 only, on a free port unless `--port` is
given. It serves the page and its script from `ulak/web/static/` and a
small JSON API:

- `GET  /api/poll?after=SEQ&version=V&wait=S` the transcript blocks after
  SEQ and the state, once something changed after version V (long poll);
- `GET  /api/sessions` the chats: the stored sessions of every known
  folder with their titles and folders, the last updated first, the
  open one and the folder list (G4);
- `GET  /api/settings` the main settings with their origins, read only
  (never a key);
- `GET  /api/profiles` the saved connections (ADR 0033): names, kinds and
  settings, never a key;
- `GET  /api/i18n` the language of ulak's words, the choices and the
  catalog of the page (ADR 0042), and whether to ask for one;
- `GET  /api/image?n=I` the I-th image (from 0) of the open relay
  request, which the user copies into the chat after the request;
- `POST /api/command` `{"name": ..., "payload": {...}}` a command for the
  worker (`WebSession.submit`); `cancel` and `chat_rename` run at once,
  and a command that leaves the open chat while a request is in flight
  gets 409;
- `POST /api/answer` `{"id": N, "value": "y"}` the answer to a question;
- `POST /api/language` `{"language": "tr"}` use and store a language
  (the page loads itself again afterwards);
- `POST /api/browse` `{"path": "..."}` the subfolders of a folder for
  the folder picker of a new chat (read only; an empty path is the home
  directory);
- `POST /api/tree` `{"path": "src"}` one directory of the open folder
  for the Files tab, through the ignore rules (G7);
- `POST /api/file` `{"path": "src/a.py"}` one file of the open folder
  for the viewer, through the path policy as a READ (G7);
- `GET  /api/changes` the open chat's net changes with a diff per file
  for the Changes tab (G7);
- `GET  /api/review` what the open chat changed since the last commit:
  the files with their diffs, the other changes git sees, a commit
  message to start from (ADR 0051);
- `POST /api/review` `{"action": "undo" | "redo" | "commit" | "diff", ...}`
  (`WebSession.review_action`); 409 while a reply is carried out or when
  a file changed after it was shown;
- `GET  /api/contents` what the open relay request carries, item by
  item without the text (G10), or null;
- `POST /api/update` `{"action": "check"}` or `{"action": "install"}`:
  read the signed release manifest, or download, check and install the
  release the last check offered (ADR 0045).

Every API request carries the token printed with the address in the
`X-Ulak-Token` header. The token is random per run and the page receives
it in the address fragment, which the browser never sends to a server.
A request whose Host header is not the loopback address and port is
refused (DNS rebinding), and so is an API request without the token, a
request body over `MAX_BODY` bytes and a POST that is not JSON. No CORS
header is ever sent, so another site's page cannot read an answer or
send the custom header.
"""

from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import secrets
import sys
import threading
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any

from ulak import brand
from ulak.backends.base import Backend
from ulak.cli import output
from ulak.cli.commands_session import (
    _check_readable,
    _poll_ms,
    approval_values,
    printable_error,
    watch_poll_ms,
)
from ulak.cli.session_terminal import terminal_text
from ulak.core import config as config_module
from ulak.core.config import Config
from ulak.core.types import ConfigError, UlakError
from ulak.web.chats import refused_folder
from ulak.web.engine import Loaded, WebSession, read_folders
from ulak.web.workspace import WorkspaceError

__all__ = ["GuiServer", "add_gui_parser", "run_gui", "serve"]

HOST = "127.0.0.1"
# Eight images of 5 MB (ADR 0034) fit in base64.
MAX_BODY = 64 * 1024 * 1024
# The longest a long poll may wait, in seconds.
MAX_WAIT = 25.0
# Ulak Bar has no page; it uses the API only.
STATIC_FILES: dict[str, tuple[str, str]] = {}
_BRAND_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
# The edition's page files (ulak/brands/<edition>/web/, ADR 0047): its
# colours, mascot, marks and icon, under /static/brand/.
BRAND_FILES = {
    "/static/brand/" + name: (name, _BRAND_TYPES[name[name.rindex(".") :]])
    for name in brand.current().static
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
COMMANDS = frozenset(
    {
        "message",
        "continue",
        "reply",
        "copy",
        "pause",
        "mode",
        "approval",
        "watch",
        "new",
        "new_chat",
        "session",
        "undo",
        "backend",
        "backend_setup",
        "backend_remove",
        "connection_skip",
        "cancel",
        "chat_new",
        "chat_rename",
        "chat_delete",
        "limit_set",
        "measure",
        "measure_check",
        "measure_cancel",
        "rewind",
    }
)


def static_file(name: str) -> bytes:
    """A file of the page, from the package (also inside the zipapp)."""
    return resources.files("ulak.web").joinpath("static", name).read_bytes()


def brand_file(name: str) -> bytes:
    """A page file of the edition's brand, from the package (also inside the zipapp)."""
    package = f"ulak.brands.{brand.edition()}"
    return resources.files(package).joinpath("web", name).read_bytes()


class GuiServer(ThreadingHTTPServer):
    """The HTTP server of one `ulak gui` run."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, session: WebSession, port: int = 0, *, token: str | None = None) -> None:
        self.session = session
        self.token = token or secrets.token_urlsafe(32)
        self.verbose = False
        super().__init__((HOST, port), _Handler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/#t={self.token}"

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A browser that leaves or reloads the page drops its long poll.
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)

    def allowed_hosts(self) -> set[str]:
        return {f"{HOST}:{self.port}", f"localhost:{self.port}"}


class _Handler(BaseHTTPRequestHandler):
    server: GuiServer
    protocol_version = "HTTP/1.1"
    server_version = "ulak"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        if self.server.verbose:
            sys.stderr.write("ulak gui: " + (format % args) + "\n")

    # Responses

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    # Checks

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host in self.server.allowed_hosts()

    def _token_ok(self) -> bool:
        given = self.headers.get("X-Ulak-Token") or ""
        return hmac.compare_digest(given.encode("utf-8"), self.server.token.encode("utf-8"))

    def _body(self) -> Any:
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            raise _BadRequest(415, "the body must be JSON")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise _BadRequest(400, "bad Content-Length") from None
        if length < 0 or length > MAX_BODY:
            raise _BadRequest(413, "the body is too large")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise _BadRequest(400, "the body is not valid JSON") from None

    # Methods

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        if not self._host_ok():
            self._error(403, "wrong host")
            return
        path, query = _split(self.path)
        if path in STATIC_FILES or path in BRAND_FILES:
            name, content_type = STATIC_FILES.get(path) or BRAND_FILES[path]
            try:
                body = static_file(name) if path in STATIC_FILES else brand_file(name)
            except OSError:
                self._error(404, "not found")
                return
            self._send(200, body, content_type)
            return
        if not path.startswith("/api/"):
            self._error(404, "not found")
            return
        if not self._token_ok():
            self._error(401, "missing or wrong token")
            return
        session = self.server.session
        if path == "/api/poll":
            after = _int(query, "after", 0)
            version = _int(query, "version", -1)
            wait = min(max(_float(query, "wait", 0.0), 0.0), MAX_WAIT)
            self._json(200, session.poll(after, version, wait))
            return
        if path == "/api/image":
            found = session.request_image(_int(query, "n", -1))
            if found is None:
                self._error(404, "no such image")
                return
            data, media_type = found
            self._send(200, data, media_type)
            return
        if path == "/api/sessions":
            try:
                self._json(200, session.session_list())
            except (UlakError, OSError) as error:
                self._error(500, printable_error(str(error), session.config))
            return
        if path == "/api/profiles":
            self._json(200, session.profiles())
            return
        if path == "/api/settings":
            self._json(200, session.settings())
            return
        if path == "/api/i18n":
            self._json(200, session.language_json())
            return
        if path == "/api/contents":
            self._json(200, {"contents": session.request_contents()})
            return
        if path in ("/api/changes", "/api/review"):
            try:
                self._json(200, session.changes() if path == "/api/changes" else session.review())
            except WorkspaceError as error:
                self._error(error.status, str(error))
            except (UlakError, OSError) as error:
                self._error(500, printable_error(str(error), session.config))
            return
        self._error(404, "not found")

    def do_POST(self) -> None:
        if not self._host_ok():
            self._error(403, "wrong host")
            return
        if not self._token_ok():
            self._error(401, "missing or wrong token")
            return
        path, _ = _split(self.path)
        try:
            body = self._body()
        except _BadRequest as bad:
            # The body may be unread: the connection cannot carry another request.
            self.close_connection = True
            self._error(bad.status, bad.message)
            return
        if not isinstance(body, dict):
            self._error(400, "the body must be a JSON object")
            return
        session = self.server.session
        if path == "/api/command":
            name = body.get("name")
            payload = body.get("payload", {})
            if not isinstance(name, str) or name not in COMMANDS:
                self._error(400, "unknown command")
                return
            if not isinstance(payload, dict):
                self._error(400, "the payload must be an object")
                return
            try:
                if name == "cancel":
                    # Not queued: the worker is the one to stop.
                    session.cancel()
                else:
                    session.submit(name, payload)
            except UlakError as error:
                self._error(409, str(error))
                return
            self._json(202, {"ok": True})
            return
        if path == "/api/browse":
            where = body.get("path", "")
            if not isinstance(where, str):
                self._error(400, "path must be text")
                return
            try:
                self._json(200, session.browse(where))
            except (UlakError, OSError) as error:
                self._error(404, str(error))
            return
        if path == "/api/review":
            try:
                self._json(200, session.review_action(body))
            except WorkspaceError as error:
                self._error(error.status, str(error))
            except UlakError as error:
                self._error(409, printable_error(str(error), session.config))
            return
        if path in ("/api/tree", "/api/file"):
            where = body.get("path", "")
            if not isinstance(where, str):
                self._error(400, "path must be text")
                return
            try:
                if path == "/api/tree":
                    self._json(200, session.tree(where))
                else:
                    self._json(200, session.read_file(where))
            except WorkspaceError as error:
                self._error(error.status, str(error))
            except (UlakError, OSError) as error:
                self._error(500, printable_error(str(error), session.config))
            return
        if path == "/api/update" and brand.current().updates:
            action = body.get("action")
            try:
                if action == "check":
                    self._json(200, session.update_check())
                elif action == "install":
                    result = session.update_install()
                    self._json(200, result)
                    if result.get("restart"):
                        self.wfile.flush()
                        self.close_connection = True
                        stop = threading.Timer(0.2, self.server.shutdown)
                        stop.daemon = True
                        stop.start()
                else:
                    self._error(400, "action must be check or install")
            except UlakError as error:
                self._error(502, printable_error(str(error), session.config))
            return
        if path == "/api/answer":
            prompt_id = body.get("id")
            value = body.get("value")
            if not isinstance(prompt_id, int) or not (value is None or isinstance(value, str)):
                self._error(400, "id must be a number and value a string")
                return
            if not session.answer(prompt_id, value):
                self._error(409, "that question is not open")
                return
            self._json(200, {"ok": True})
            return
        if path == "/api/language":
            wanted = body.get("language")
            if not isinstance(wanted, str) or not session.set_language(wanted):
                self._error(400, "unknown language")
                return
            self._json(200, {"ok": True})
            return
        self._error(404, "not found")


class _BadRequest(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _split(target: str) -> tuple[str, dict[str, str]]:
    """The path and the query of a request target.

    Only plain names and numbers are expected in the query (`after`,
    `version`, `wait`), so no percent decoding is done; urllib stays out
    of this module (the isolation rule, decision 0038).
    """
    path, _, rest = target.partition("?")
    path = path.split("#", 1)[0]
    query: dict[str, str] = {}
    for pair in rest.split("&"):
        key, sep, value = pair.partition("=")
        if sep and key and key not in query:
            query[key] = value
    return path, query


def _int(query: dict[str, str], key: str, default: int) -> int:
    try:
        return int(query.get(key, str(default)))
    except ValueError:
        return default


def _float(query: dict[str, str], key: str, default: float) -> float:
    try:
        value = float(query.get(key, str(default)))
    except ValueError:
        return default
    return default if math.isnan(value) else value


# Starting a run


def load_backend(name: str, config: Config) -> Backend:
    """The backend `name` (`ulak.backends.load`); tests replace it."""
    from ulak.backends import load

    return load(name, config)


def build_session(
    root: Path,
    args: argparse.Namespace,
    *,
    config: Config | None = None,
    backend: Backend | None = None,
    global_dir: Path | None = None,
    needs_folder: bool = False,
) -> WebSession:
    """The WebSession for `root`, configured as the shell would be.

    Without a given `config` the session can switch connections (ADR
    0033): its `rebuild` loads the configuration and backend again, the
    same way, with the profile now active, and its `load_root` loads them
    for another folder (G4). A project file question that comes up then
    is asked in the page.
    """
    given = config is not None
    if config is None:
        global_dir = config_module.global_config_dir(os.environ, sys.platform)
        loaded = load(root, args, global_dir, confirm=_console_confirm if _interactive() else None)
    else:
        loaded = load(root, args, global_dir, config=config, backend=backend)
    session = WebSession(
        root,
        loaded.config,
        loaded.backend,
        global_dir=global_dir,
        clipboard=loaded.clipboard,
        poll_ms=loaded.poll_ms,
        watch_clipboard=not getattr(args, "no_watch", False),
        notes=loaded.notes,
        needs_folder=needs_folder,
        app_approval=bool(getattr(args, "app_approval", False)),
    )
    if not given:
        found_dir = global_dir

        def rebuild() -> Loaded:
            return load(session.root, args, found_dir, confirm=session.io.confirm_text)

        def load_root(folder: Path) -> Loaded:
            return load(folder, args, found_dir, confirm=session.io.confirm_text)

        session.rebuild = rebuild
        session.load_root = load_root
    return session


def load(
    root: Path,
    args: argparse.Namespace,
    global_dir: Path | None,
    *,
    confirm: Callable[[str], bool | None] | None = None,
    config: Config | None = None,
    backend: Backend | None = None,
) -> Loaded:
    """The configuration, backend and clipboard for `root`, with notes to show."""
    notes: list[str] = []
    if config is None:
        values: dict[str, Any] = {}
        clipboard_file = getattr(args, "clipboard_file", None)
        if clipboard_file:
            values["backends.clipboard.file"] = clipboard_file
        if getattr(args, "plain_replies", False):
            values["backends.clipboard.plain_replies"] = True
        backend_name = getattr(args, "backend", None)
        if backend_name:
            values["core.backend"] = backend_name
        values.update(approval_values(args))
        config = config_module.load_config(
            root, global_dir=global_dir, env=os.environ, cli=values, confirm=confirm
        )
        notes = [f"warning: {warning}" for warning in config.warnings]
    if backend is None:
        backend = load_backend(config.core.backend, config)
    spec = backend.spec
    if spec.experimental and spec.banner:
        notes.append(spec.banner)
    clipboard = None
    poll_ms = 700
    if spec.asynchronous:
        clipboard = getattr(backend.transport, "clipboard", None)
        if clipboard is not None:
            _check_readable(clipboard)
            explicit = config.origins.get(f"backends.{spec.name}.poll_ms", "default")
            poll_ms, note = watch_poll_ms(
                clipboard, _poll_ms(backend), explicit=explicit != "default"
            )
            if note is not None:
                notes.append(note)
    if config.commands.approval == "auto":
        notes.append(
            "warning: approval is auto: commands, deletes and large rewrites are not asked"
        )
    return Loaded(config, backend, clipboard, poll_ms, tuple(notes))


def _interactive() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (OSError, ValueError, AttributeError):
        return False


def _console_confirm(prompt: str) -> bool | None:
    """The approval of the project file (D 14.1), asked in the console before the page opens.

    The question holds text from the project file; `terminal_text` escapes
    every control character in it but the line feeds, as the shell does.
    """
    try:
        answer = input(terminal_text(prompt.rstrip()) + " [y/N] ")
    except EOFError:
        return None
    return answer.strip().lower().startswith("y")


def serve(server: GuiServer, *, open_browser: bool) -> None:
    """Serve until Ctrl+C; the session's worker runs alongside.

    Stopping ends no conversation: every chat stays as it is (a waiting
    relay request stays open, paused) and can be continued after the next
    start.
    """
    session = server.session
    session.start()
    output.say(f"ulak gui: {server.url}")
    output.say("open that address in a browser on this computer; press Ctrl+C to stop")
    sys.stdout.flush()
    if open_browser:
        threading.Thread(target=webbrowser.open, args=(server.url,), daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
        server.server_close()


def run_gui(args: argparse.Namespace) -> int:
    """`ulak gui`: find the folder, build the session, serve the page.

    Outside a repository (G4) the last folder of the chat list is opened;
    without one the page asks for a folder before the first message.
    """
    override = Path(args.root) if getattr(args, "root", None) else None
    cwd = Path.cwd()
    root = config_module.find_root(cwd, override)
    needs_folder = False
    if root is None:
        if override is not None:
            raise ConfigError(f"--root {args.root} is not a directory")
        root = _last_folder(config_module.global_config_dir(os.environ, sys.platform))
        if root is None:
            root = cwd
            needs_folder = True
    session = build_session(root, args, needs_folder=needs_folder)
    port = int(getattr(args, "port", 0) or 0)
    try:
        server = GuiServer(session, port)
    except OSError as error:
        raise UlakError(f"cannot listen on {HOST}:{port}: {error.strerror or error}") from None
    except OverflowError as error:
        raise UlakError(f"cannot listen on {HOST}:{port}: {error}") from None
    server.verbose = bool(getattr(args, "verbose", False))
    serve(server, open_browser=not getattr(args, "no_browser", False))
    return 0


def _last_folder(global_dir: Path) -> Path | None:
    """The newest folder of the stored chat list that still exists.

    The home folder and a drive root without `ulak.toml` or `.git` are
    passed over: the picker refuses them (R3), and a list stored before
    that may still hold one.
    """
    for text in read_folders(global_dir):
        try:
            if Path(text).is_dir() and not refused_folder(Path(text)):
                return Path(text)
        except OSError:
            continue
    return None


def _port(text: str) -> int:
    """`--port`: a TCP port, 0 to 65535 (0 picks a free one)."""
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port {text!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port {port} is not between 0 and 65535")
    return port


def add_gui_parser(subparsers: Any, parents: list[argparse.ArgumentParser]) -> None:
    """Register `ulak gui`."""
    from ulak.cli.commands_session import _guarded

    parser = subparsers.add_parser(
        "gui",
        parents=parents,
        help="open the local web interface in a browser",
        description=(
            "Serve the ulak web interface on 127.0.0.1 and open it in the default browser. "
            "The address carries a random token; nothing is reachable from another computer."
        ),
    )
    parser.add_argument(
        "--port", type=_port, default=0, metavar="N", help="port on 127.0.0.1 (default: a free one)"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="print the address but do not open a browser"
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="do not read replies from the clipboard; paste them into the page instead",
    )
    parser.add_argument(
        "--plain-replies",
        action="store_true",
        help="clipboard: the model answers in ordinary text; only commands have tags",
    )
    parser.add_argument(
        "--app-approval",
        action="store_true",
        help="let the app that starts ulak set which commands ask, while ulak runs",
    )
    parser.set_defaults(handler=_guarded(run_gui))
