"""Step 1 of the tick and the next request of step 5 (DESIGN.md 6.2).

Build, send and log a request, place the next part of a request in parts,
and rebuild the history a replaying backend gets.
"""

from __future__ import annotations

import dataclasses
import json
import re
import typing
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from ulak.backends.base import RawReply
from ulak.core.context.builder import (
    LABEL_PROGRESS,
    LABEL_PROTOCOL,
    LABEL_RESULTS,
    LABEL_STATUS,
    OUTLINE_PARTIAL,
    escape_content,
    redaction_report,
)
from ulak.core.session import TURNS_DIR
from ulak.core.step_core import MachineCore, _one_line, _refused_text
from ulak.core.step_types import (
    PLAN_FILE,
    REFUSALS_TO_STOP,
    REFUSALS_TO_WARN,
    TURN_IMAGES,
    BackendFailed,
    Prepared,
    TickOutcome,
)
from ulak.core.types import (
    Action,
    ActionResult,
    BackendError,
    ContextItem,
    HistoryEntry,
    ModelReply,
    Status,
    TurnRequest,
    UlakError,
)
from ulak.tools import ToolRegistry

if TYPE_CHECKING:
    from ulak.backends.base import RenderedRequest, Submission
    from ulak.core.session import Session


# The label of the user's next message in a conversation session (ADR 0029):
# the heading turn.md gives the `${task}` slot of an incremental request,
# and the heading the text codec writes when a template has no such slot.
LABEL_MESSAGE = "Next request from the user"

_OUTLINE_HINT = "This file is too large for one part of this message"
_HTML = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})

# Per turn: what the request carried, item by item, without the text (G10).
TURN_CONTENTS = "contents.json"
_CONTENT_META = ("section", "shown", "range", "lines", "redacted", "blocked", "related", "stage")
_TURN_ID = re.compile(r"t\d{1,9}")


def read_contents(session: Session, turn_id: str) -> dict[str, Any] | None:
    """The `contents.json` of `turn_id` (G10), or None.

    None when the turn id is not a `t<N>` id, the turn has no record (a
    session from before G10) or the file cannot be read as a JSON object.
    Nothing is created: a missing turn directory stays missing.
    """
    if not _TURN_ID.fullmatch(turn_id):
        return None
    path = session.dir / TURNS_DIR / turn_id / TURN_CONTENTS
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def omitted_items(contents: Mapping[str, Any] | None) -> list[str]:
    """The lines of `contents["omitted"]` that are strings: what the request left out."""
    if contents is None:
        return []
    omitted = contents.get("omitted")
    if not isinstance(omitted, list):
        return []
    return [line for line in omitted if isinstance(line, str) and line]


def _results_from_log(
    actions: Sequence[Action], logged: Mapping[int, Mapping[str, Any]]
) -> tuple[ActionResult, ...]:
    """The results of the native actions of a history turn, from its logged events."""
    results: list[ActionResult] = []
    for action in actions:
        event = logged.get(action.block_index)
        if not action.call_id or event is None:
            continue
        status = event.get("status")
        summary = event.get("summary")
        detail = event.get("detail", "")
        if not isinstance(status, str) or status not in typing.get_args(Status):
            continue
        results.append(
            ActionResult(
                action=action,
                status=cast(Status, status),
                summary=summary if isinstance(summary, str) else "",
                detail=detail if isinstance(detail, str) else "",
            )
        )
    return tuple(results)


def _request_text(rendered: RenderedRequest) -> str:
    if rendered.text is not None:
        return rendered.text
    payload = {"messages": rendered.messages, "tools": rendered.tools}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _contents(
    request: TurnRequest, size: int, parts: int, redact: Callable[[str], str]
) -> dict[str, Any]:
    """What `request` carries (G10): per item its kind, label, size and file details.

    No item text is kept, only `len(text)`; labels (file paths) go through
    the redactor as a file name in a request header does. The lines of the
    `omitted` item are listed apart.
    """
    items: list[dict[str, Any]] = []
    omitted: list[str] = []
    for item in request.items:
        if item.kind == "omitted":
            omitted.extend(
                redact(line.removeprefix("omitted for space: "))
                for line in item.text.split("\n")
                if line
            )
            continue
        entry: dict[str, Any] = {
            "kind": item.kind,
            "label": redact(item.label),
            "chars": len(item.text),
            "priority": item.priority,
        }
        for key in _CONTENT_META:
            if key in item.meta:
                entry[key] = item.meta[key]
        items.append(entry)
    return {
        "turn": request.turn_id,
        "bootstrap": request.bootstrap,
        "size": size,
        "parts": parts,
        "history": len(request.history),
        "items": items,
        "omitted": omitted,
    }


def _redaction_counts(items: Sequence[ContextItem]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        for part in item.meta.get("redacted", "").split(","):
            rule, _, count = part.rpartition(":")
            if rule and count.isdigit():
                counts[rule] = counts.get(rule, 0) + int(count)
    return counts


class RequestMixin(MachineCore):
    """Building and sending requests (step 1); a part of StepMachine."""

    # Step 1 and the "otherwise" branch: build and send a request

    def _prepare(self) -> TickOutcome:
        state = self.state
        bootstrap = state.chat_turns == 0
        turn_id = f"t{state.turn + 1}"
        spec = self.backend.spec
        progress = bootstrap and state.turns_total > 0
        view = state
        if bootstrap and state.user_message is not None:
            # A conversation's new chat: the current message is the task.
            view = dataclasses.replace(state, task=state.user_message)
        request = self.builder.request(
            view,
            bootstrap=bootstrap,
            turn_id=turn_id,
            budget=self.backend.budget(),
            tools=self.tools.for_mode(state.mode),
            history=self._history() if spec.history == "replay" else (),
            history_mode=spec.history,
            changed_files=self._changed_files() if progress else (),
            plan=self._plan_text() if progress else "",
        )
        if not bootstrap:
            request = self._with_problems(request)
            request = self._with_message(request)
        if state.rewind_note:
            # G5: said once, in the first request after a rewind.
            note = ContextItem(
                kind="progress",
                label=LABEL_PROGRESS,
                text=escape_content(self._redact(state.rewind_note)),
                priority=0,
                meta={"section": "progress"},
            )
            request = dataclasses.replace(request, items=(note, *request.items))
            state.rewind_note = None
        sending_images = list(state.pending_images)
        if sending_images:
            request = dataclasses.replace(request, images=self._images(sending_images))
        request = self.builder.fit(request, self.backend.codec.measure)
        for line in redaction_report(request.items):
            self.io.notify(line)
        for item in request.items:
            if item.kind == "warning":
                # The model reads these in the request; the user sees them too
                # (an instructions file that was not sent, a pinned file missing).
                self.io.notify(f"warning: {_one_line(item.text)}")
        blocked = [item.label for item in request.items if item.meta.get("blocked") == "true"]
        if blocked:
            self._save()
            raise UlakError(
                f"the request for {turn_id} was not sent: [redact] mode is block and "
                f"{', '.join(dict.fromkeys(blocked))} holds a detected secret"
            )
        # The placeholders of this request must be restorable in a later
        # process before they leave this one.
        self._save_map()
        try:
            submission = self.backend.send(request, None)
        except BackendError as error:
            self._save()
            return BackendFailed(error)
        if submission.turn_id != turn_id:
            submission = dataclasses.replace(submission, turn_id=turn_id)
        rendered = self.backend.codec.render(request)
        self.builder.record_sent(request)
        self._record_outlined_files(request, submission)
        state.turn += 1
        state.submission = submission
        state.chat_turns += 1
        state.state = "AWAITING_REPLY"
        state.message_pending = False
        state.chat_mode = state.mode
        if sending_images:
            self.session.write_text_artifact(turn_id, TURN_IMAGES, json.dumps(sending_images))
            state.pending_images = []
        ref = self.session.write_text_artifact(turn_id, "request.txt", _request_text(rendered))
        contents = _contents(request, rendered.size, len(submission.parts), self._redact)
        self.session.write_text_artifact(
            turn_id, TURN_CONTENTS, json.dumps(contents, ensure_ascii=False)
        )
        self.session.append_event(
            "turn_prepared",
            turn=turn_id,
            bootstrap=bootstrap,
            parts=len(submission.parts),
            size=rendered.size,
            request=ref,
        )
        counts = _redaction_counts(request.items)
        if counts:
            self.session.append_event("redaction", turn=turn_id, rules=counts)
        if spec.asynchronous:
            self._placed(turn_id, submission)
        self._save()
        return Prepared(turn_id, len(submission.parts), rendered.size, submission.part_index)

    def _with_message(self, request: TurnRequest) -> TurnRequest:
        """Add the user's next message and a mode change to an incremental request.

        The message (already redacted) goes into the `task` slot, which
        turn.md heads "Next request from the user", and the files it names
        that the model has not seen whole in this chat go with it. A mode
        that differs from the one the chat was last told adds a note to the
        status and the reply protocol of the new mode to the reminder (the
        tools codec drops the protocol and sends the new mode's functions).
        """
        state = self.state
        message = state.user_message if state.message_pending else None
        changed = state.chat_mode is not None and state.chat_mode != state.mode
        if message is None and not changed:
            return request
        items = list(request.items)
        if message is not None:
            last = max(
                (
                    i
                    for i, item in enumerate(items)
                    if item.meta.get("section") in ("results", "files")
                ),
                default=-1,
            )
            items[last + 1 : last + 1] = self._message_files(message, items)
        if changed:
            note = self.builder.templates.render(f"mode_{state.mode}.md").strip("\n")
            status = ContextItem(
                kind="status",
                label=LABEL_STATUS,
                text=f"From this message on we work in {state.mode} mode.\n{note}",
                priority=0,
                meta={"section": "status"},
            )
            last = max(
                (i for i, item in enumerate(items) if item.meta.get("section") == "status"),
                default=len(items) - 1,
            )
            items.insert(last + 1, status)
        tail: list[ContextItem] = []
        if changed:
            registry = ToolRegistry(self.tools.for_mode(state.mode))
            protocol = self.builder.templates.render_protocol(registry, full=True)
            tail.append(
                ContextItem(
                    kind="protocol",
                    label=LABEL_PROTOCOL,
                    text=protocol.rstrip("\n"),
                    priority=0,
                    meta={"section": "reminder"},
                )
            )
        if message is not None:
            tail.append(
                ContextItem(
                    kind="task",
                    label=LABEL_MESSAGE,
                    text=message,
                    priority=0,
                    meta={"section": "task"},
                )
            )
        position = next((i for i, item in enumerate(items) if item.kind == "reminder"), len(items))
        items[position:position] = tail
        return dataclasses.replace(request, items=tuple(items))

    def _message_files(self, message: str, items: Sequence[ContextItem]) -> list[ContextItem]:
        """Items for the files `message` names that the model has not seen whole in this chat."""
        present = {item.label for item in items if item.kind in ("file", "file_range")}
        found: list[ContextItem] = []
        for rel in self.builder.task_paths(message):
            if rel in present:
                continue
            seen = self.builder.ledger.seen(rel)
            if seen is not None and seen.partial in (None, OUTLINE_PARTIAL):
                continue
            try:
                found.append(self.builder.file_item(rel))
            except (UlakError, OSError, ValueError):
                continue
        return found

    def _changed_files(self) -> list[str]:
        """The files the session wrote or deleted, in the order first changed."""
        found: dict[str, None] = {}
        for event in self.session.events():
            if event.get("type") in ("file_written", "file_deleted"):
                path = event.get("path")
                if isinstance(path, str) and path:
                    found[path] = None
        return list(found)

    def _plan_text(self) -> str:
        """The session's plan.md (DESIGN.md 6.4), or "" when there is none."""
        try:
            return (self.session.dir / PLAN_FILE).read_bytes().decode("utf-8", "replace")
        except OSError:
            return ""

    def _place_next_part(self, submission: Submission) -> TickOutcome:
        """Place the next part of the current request (DESIGN.md 6.2 step 2)."""
        state = self.state
        turn_id = submission.turn_id
        # A relay transport places the next part of `previous` and does not
        # use the request, so a request without items stands in for it.
        request = TurnRequest(
            session_id=state.session_id,
            turn_id=turn_id,
            mode=state.mode,
            bootstrap=False,
            items=(),
            history=(),
            budget=self.backend.budget(),
            tools=(),
        )
        try:
            placed = self.backend.send(request, submission)
        except BackendError as error:
            return BackendFailed(error)
        if placed.turn_id != turn_id:
            placed = dataclasses.replace(placed, turn_id=turn_id)
        state.submission = placed
        self._placed(turn_id, placed)
        self._save()
        return Prepared(turn_id, len(placed.parts), self._prepared_size(turn_id), placed.part_index)

    def _prepared_size(self, turn_id: str) -> int:
        """The size of the turn's request as `Prepared` gave it for part 1.

        Read from the turn's `turn_prepared` event, so every part reports the
        same request size in the backend's unit; 0 when that event is
        missing.
        """
        size = 0
        for event in self.session.events():
            if event.get("type") == "turn_prepared" and event.get("turn") == turn_id:
                found = event.get("size")
                size = found if isinstance(found, int) else size
        return size

    def _placed(self, turn_id: str, submission: Submission) -> None:
        """Keep the part just placed as `part-<k>.txt` and log `part_placed`."""
        number = submission.part_index
        if not 1 <= number <= len(submission.parts):
            return
        ref = self.session.write_text_artifact(
            turn_id, f"part-{number}.txt", submission.parts[number - 1]
        )
        self.session.append_event(
            "part_placed", turn=turn_id, part=number, of=len(submission.parts), file=ref
        )

    def _with_problems(self, request: TurnRequest) -> TurnRequest:
        """Add one result line per parse problem of the last reply (docs/protocol.md 1.7).

        A block refused REFUSALS_TO_WARN or more times in a row also gets a
        line that says so (R1), so the model knows its block did not work.
        """
        problems = [f"### {problem}" for problem in self._last_problems()]
        problems.extend(self._repeat_warnings())
        if not problems:
            return request
        items = list(request.items)
        extra = [
            ContextItem(
                kind="results",
                label=LABEL_RESULTS,
                text=escape_content(self._redact(problem)),
                priority=0,
                meta={"section": "results"},
            )
            for problem in problems
        ]
        last = max((i for i, item in enumerate(items) if item.kind == "results"), default=-1)
        items[last + 1 : last + 1] = extra
        return dataclasses.replace(request, items=tuple(items))

    def _repeat_warnings(self) -> list[str]:
        """The lines that tell the model a block was refused again (R1)."""
        lines: list[str] = []
        for block in self.state.refused_blocks:
            if not REFUSALS_TO_WARN <= block.times < REFUSALS_TO_STOP:
                continue
            lines.append(
                f"### Note: {_refused_text(block)} was refused {block.times} times in a row, "
                "so the block I received does not work. Please READ the current file "
                "again and send a corrected, complete block, or a smaller change. "
                f"After {REFUSALS_TO_STOP} refusals in a row I stop and ask the user."
            )
        return lines

    def _last_problems(self) -> list[str]:
        turn_id = f"t{self.state.turn}"
        if self._problems is not None and self._problems[0] == turn_id:
            return self._problems[1]
        problems: list[str] = []
        for event in self.session.events():
            if (
                event.get("type") == "reply_received"
                and event.get("turn") == turn_id
                and not event.get("dry_run")
            ):
                found = event.get("problems")
                problems = [str(p) for p in found] if isinstance(found, list) else []
        return problems

    def _record_outlined_files(self, request: TurnRequest, submission: Submission) -> None:
        """Record a file the parts replaced by its outline as an outline (ADR 0023).

        `record_sent` records every full file item as sent whole; when the
        request went out in parts and a file section was too large for one
        part, the model got only its outline (the hint names the file).
        """
        if len(submission.parts) < 2:
            return
        for item in request.items:
            sha = item.meta.get("sha256", "")
            if item.kind != "file" or item.meta.get("shown") != "full" or not sha:
                continue
            ask = f"`READ {item.label} <start>-<end>`"
            asks = (ask, ask.translate(_HTML))
            for part in submission.parts:
                if _OUTLINE_HINT in part and any(ask in part for ask in asks):
                    self.builder.ledger.record(item.label, sha, request.turn_id, OUTLINE_PARTIAL)
                    break

    def _history(self) -> list[HistoryEntry]:
        """The earlier turns of the current chat, from the session's turn files.

        A native reply, whose `reply.txt` is the logged message (DESIGN.md
        12.1), is parsed again with the backend's codec, so the entry carries
        the message (`raw` is "") and its actions with their call ids, and
        `results` holds the results of those actions: for the last turn
        `pending_results`, for earlier ones the `action_result` events
        (which carry the detail of such results) and the user's answer to
        an ASK. The tools codec sends them as `tool` messages.
        """
        state = self.state
        entries: list[HistoryEntry] = []
        first = max(1, state.turn - state.chat_turns + 1)
        last = f"t{state.turn}"
        logged: dict[str, dict[int, Mapping[str, Any]]] | None = None
        for number in range(first, state.turn + 1):
            turn_id = f"t{number}"
            folder = self.session.dir / "turns" / turn_id
            try:
                request_text = (folder / "request.txt").read_bytes().decode("utf-8")
                reply_text = (folder / "reply.txt").read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            reply = ModelReply(
                raw=reply_text,
                prose="",
                actions=(),
                problems=(),
                reply_to=turn_id,
                has_sentinels=True,
            )
            results: tuple[ActionResult, ...] = ()
            message = self._logged_message(reply_text)
            parsed = None
            if message is not None:
                parsed = self.backend.codec.parse(
                    RawReply(text=None, message=message, usage=None), None
                )
            if parsed is not None and parsed.message is not None:
                # A native codec gives the logged message back (DESIGN.md
                # 5.2); a text codec replays the logged text as it is.
                reply = dataclasses.replace(
                    reply,
                    raw="",
                    prose=parsed.prose,
                    actions=parsed.actions,
                    message=parsed.message,
                )
                if turn_id == last:
                    results = tuple(r for r in state.pending_results if r.action.call_id)
                else:
                    if logged is None:
                        logged = self._logged_results()
                    results = _results_from_log(parsed.actions, logged.get(turn_id, {}))
            images = self._images(self._turn_image_names(turn_id))
            entries.append(HistoryEntry(turn_id, request_text, reply, results, images))
        return entries

    def _logged_results(self) -> dict[str, dict[int, Mapping[str, Any]]]:
        """turn -> block -> the last `action_result` event of that block (answers merged in)."""
        found: dict[str, dict[int, Mapping[str, Any]]] = {}
        answers: dict[str, str] = {}
        for event in self.session.events():
            turn = event.get("turn")
            if not isinstance(turn, str):
                continue
            kind = event.get("type")
            block = event.get("block")
            if kind == "action_result" and isinstance(block, int) and block > 0:
                found.setdefault(turn, {})[block] = event
            elif kind == "user_answer" and isinstance(event.get("answer"), str):
                answers[turn] = event["answer"]
        for turn, answer in answers.items():
            for block, entry in found.get(turn, {}).items():
                if entry.get("verb") == "ASK" and entry.get("status") == "ok":
                    found[turn][block] = {
                        **entry,
                        "summary": "answered",
                        "detail": f"the user answered:\n{answer}",
                    }
        return found
