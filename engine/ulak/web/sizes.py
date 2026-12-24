"""Message sizes of the gui session (R2): the limits and the size check.

`SizesMixin` stores a request or reply size (`ulak.cli.limits`) and runs
the size check: a check text goes on the clipboard, the model's reply
to it is measured and a size is suggested.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from ulak.cli import limits
from ulak.core.types import UlakError
from ulak.web.core import SessionCore


class SizesMixin(SessionCore):
    """Message sizes (R2): the limits and the size check through the clipboard."""

    def _measurable(self) -> bool:
        return self.backend.spec.name == "clipboard" and self.clipboard is not None

    def _measure_json(self) -> dict[str, Any] | None:
        found = self._measure
        if found is None:
            return None
        result = found.get("result")
        return {
            "what": found["what"],
            "chars": len(found["check"]),
            "amount": found["amount"],
            "result": dataclasses.asdict(result) if result is not None else None,
        }

    def _limit_set(self, payload: Mapping[str, Any]) -> None:
        what = str(payload.get("what", ""))
        if what not in limits.KEYS and what not in limits.OTHER_KEYS:
            names = ", ".join([*limits.KEYS, *limits.OTHER_KEYS])
            raise UlakError(f"unknown size {what!r}; one of {names}")
        value = limits.resolve_value(str(payload.get("value", "")))
        if what in limits.KEYS:
            label = limits.LABELS[what]
            config, path, warning = limits.apply_setting(
                self.config, self.backend, self.global_dir, self.root, what, value
            )
        else:
            label = limits.OTHER_KEYS[what]
            config, path, warning = limits.apply_other(
                self.config, self.global_dir, self.root, what, value
            )
        with self.cond:
            self.config = config
            self._measure = None
            self.settings_version += 1
            self._changed()
        self._reload()
        self.add(
            "command",
            f"{label}: {value:,} characters, saved in {path}",
            command="limits",
        )
        if warning is not None:
            self.add("warning", f"warning: {warning}")

    def _measure_start(self, payload: Mapping[str, Any]) -> None:
        what = str(payload.get("what", ""))
        if what not in limits.KEYS:
            raise UlakError(f"unknown size {what!r}; request or reply")
        if not self._measurable() or self.clipboard is None:
            raise UlakError(
                "the size check goes through the clipboard relay; choose it in Settings, "
                "Connection first"
            )
        machine = self._active()
        if machine is not None and machine.state.state == "AWAITING_REPLY":
            raise UlakError(
                "a request of this chat waits for its reply on the clipboard; answer it or "
                "start a new chat first"
            )
        raw = payload.get("size")
        size = limits.resolve_value(str(raw)) if raw not in (None, "") else None
        check, amount = limits.build_check(what, size)
        self.clipboard.write_text(check)
        with self.cond:
            self._measure = {"what": what, "check": check, "amount": amount, "result": None}
            self._changed()
        self.add(
            "notice",
            f"the size check ({len(check):,} characters) is on the clipboard: paste it into the "
            "model's chat as a new message and send it, then copy the model's whole reply and "
            "press Check in Settings, Message size",
        )

    def _measure_check(self, payload: Mapping[str, Any]) -> None:
        found = self._measure
        if found is None:
            raise UlakError("no size check is open; press Measure first")
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            if self.clipboard is None:
                raise UlakError("paste the model's reply into the box")
            text = self.clipboard.read_text()
        result = limits.measure_result(found["what"], found["check"], found["amount"], text)
        with self.cond:
            found["result"] = result
            self._changed()
        key = limits.KEYS[found["what"]]
        self.add("notice", f"{result.message}; suggested {key} = {result.suggested:,}")
