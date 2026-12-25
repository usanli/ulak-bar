"""What the model has already seen.

The ledger maps a repository-relative path to the hash of the content that was
last sent and the turn that carried it. The session keeps the mapping in its
state (`SessionState.ledger`); a `Ledger` built on that mapping updates it in
place, so the session saves whatever the ledger recorded.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.types import LedgerEntry, UlakError


class Ledger:
    """Path to `LedgerEntry`; a file is resent when its hash differs."""

    def __init__(self, entries: dict[str, LedgerEntry] | None = None) -> None:
        # Not `entries or {}`: an empty mapping from the session must stay shared.
        self._entries: dict[str, LedgerEntry] = {} if entries is None else entries

    def seen(self, path: str) -> LedgerEntry | None:
        """The entry for `path`, or None when it was never sent in this chat."""
        return self._entries.get(path)

    def record(
        self,
        path: str,
        sha256: str,
        turn_id: str,
        partial: tuple[int, int] | None = None,
    ) -> None:
        """Note that `path` with hash `sha256` went out in `turn_id`.

        A later record replaces the earlier one, including a partial one by a
        full send. `partial` is the 1-based inclusive line range when only a
        range was sent.
        """
        self._entries[path] = LedgerEntry(sha256=sha256, turn_id=turn_id, partial=partial)

    def changed_since_seen(self, path: str, sha256: str) -> bool:
        """True when `sha256` differs from the recorded hash.

        A path that was never recorded counts as changed: the model has not
        seen this content.
        """
        entry = self._entries.get(path)
        return entry is None or entry.sha256 != sha256

    def forget(self, path: str) -> None:
        """Forget `path`, which the model deleted."""
        self._entries.pop(path, None)

    def forget_turn(self, turn_id: str) -> None:
        """Forget what went out in `turn_id`, a text the user never carried to the chat.

        A file that text named as changed (`partial` is (0, 0)) stays, with a
        hash that no content has, so that the next text names it again.
        """
        for path in [p for p, entry in self._entries.items() if entry.turn_id == turn_id]:
            if self._entries[path].partial == (0, 0):
                self.record(path, "?", turn_id, (0, 0))
            else:
                del self._entries[path]

    def reset(self) -> None:
        """Forget everything (new chat)."""
        self._entries.clear()

    def paths(self) -> list[str]:
        """Every recorded path, sorted."""
        return sorted(self._entries)

    def to_json(self) -> dict[str, Any]:
        """A JSON-ready dict: path to {sha256, turn_id, partial}."""
        return {
            path: {
                "sha256": entry.sha256,
                "turn_id": entry.turn_id,
                "partial": None if entry.partial is None else list(entry.partial),
            }
            for path, entry in sorted(self._entries.items())
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Ledger:
        """Rebuild a ledger from `to_json` output; raises UlakError on bad data."""
        if not isinstance(data, Mapping):
            raise UlakError("invalid ledger: expected an object")
        entries: dict[str, LedgerEntry] = {}
        for path, raw in data.items():
            if not isinstance(path, str) or not isinstance(raw, Mapping):
                raise UlakError("invalid ledger: entries must map a path to an object")
            sha256 = raw.get("sha256")
            turn_id = raw.get("turn_id")
            if not isinstance(sha256, str) or not isinstance(turn_id, str):
                raise UlakError(f"invalid ledger entry for {path}: sha256 and turn_id must be text")
            entries[path] = LedgerEntry(sha256, turn_id, _partial(path, raw.get("partial")))
        return cls(entries)


def _partial(path: str, value: Any) -> tuple[int, int] | None:
    if value is None:
        return None
    if (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(isinstance(n, int) and not isinstance(n, bool) for n in value)
    ):
        return (value[0], value[1])
    raise UlakError(f"invalid ledger entry for {path}: partial must be two integers or null")
