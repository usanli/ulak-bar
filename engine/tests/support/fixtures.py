"""Loader for the mangled reply fixtures.

Each fixture is `tests/fixtures/mangled/<name>.txt`, a model reply with one
kind of damage, plus `<name>.expected.json`:

    {"actions": [{"type": "EditFile", "path": "...", "hunks": [...]}],
     "problems": ["truncated"]}

An expected action is the action without `block_index`: the class name under "type" and every other
field of the action, hunks as `[{"search": ..., "replace": ...}]`. Problems
are ParseProblem kinds in the order the parser reports them.

The `real_windows_*` fixtures are replies logged in the Windows trial with
every private value replaced by a fake one of the same shape. Two of them are clean
replies and expect no problems; tests/test_real_windows_replies.py applies
them to the fake files under tests/fixtures/real_windows/.

The reply text is read as bytes and decoded as UTF-8 without newline
translation and without removing a byte order mark, so `crlf_and_bom` reaches
the parser with its CR LF pairs and its BOM. The fixture files are committed
with `* -text` in `.gitattributes`, so checkout never converts them.
"""

from __future__ import annotations

import dataclasses
import json
import typing
from pathlib import Path
from typing import Any, NamedTuple

from ulak.core.types import Action, ProblemKind

__all__ = [
    "MANGLED_DIR",
    "FixtureError",
    "MangledFixture",
    "comparable_action",
    "load_mangled_fixtures",
]

MANGLED_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "mangled"

_EXPECTED_SUFFIX = ".expected.json"
_PROBLEM_KINDS = frozenset(typing.get_args(ProblemKind))


class FixtureError(Exception):
    """A fixture file is missing, unreadable or not in the documented shape."""


class MangledFixture(NamedTuple):
    """One fixture; unpacks as (name, text, actions, problems)."""

    name: str  # file name without ".txt", e.g. "crlf_and_bom"
    text: str  # the raw reply, exact bytes decoded as UTF-8
    actions: list[dict[str, Any]]  # expected actions, as comparable_action returns them
    problems: list[str]  # expected ParseProblem kinds, in order


def comparable_action(action: Action) -> dict[str, Any]:
    """An action as the expected files hold it: the class name and every field but block_index."""
    data = json.loads(json.dumps(dataclasses.asdict(action)))
    del data["block_index"]
    return {"type": type(action).__name__, **data}


def load_mangled_fixtures(directory: Path | None = None) -> list[MangledFixture]:
    """Every fixture in `directory` (default MANGLED_DIR), sorted by name.

    Raises FixtureError naming the file when a reply has no expected file
    (or the reverse), a reply is not UTF-8, or an expected file does not have
    the documented shape.
    """
    folder = MANGLED_DIR if directory is None else directory
    replies = {path.name[: -len(".txt")]: path for path in folder.glob("*.txt")}
    expected = {
        path.name[: -len(_EXPECTED_SUFFIX)]: path for path in folder.glob("*" + _EXPECTED_SUFFIX)
    }
    if not replies:
        raise FixtureError(f"no mangled fixtures found in {folder}")
    unpaired = sorted(set(replies) ^ set(expected))
    if unpaired:
        raise FixtureError(
            "mangled fixtures without a .txt and .expected.json pair: " + ", ".join(unpaired)
        )
    return [_load_one(name, replies[name], expected[name]) for name in sorted(replies)]


def _load_one(name: str, reply_path: Path, expected_path: Path) -> MangledFixture:
    try:
        text = reply_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FixtureError(f"{reply_path.name}: not UTF-8: {exc}") from None
    with open(expected_path, encoding="utf-8") as handle:
        try:
            data = json.load(handle)
        except json.JSONDecodeError as exc:
            raise FixtureError(f"{expected_path.name}: invalid JSON: {exc}") from None
    if not isinstance(data, dict) or set(data) != {"actions", "problems"}:
        raise FixtureError(
            f"{expected_path.name}: expected an object with exactly the keys actions and problems"
        )
    actions, problems = data["actions"], data["problems"]
    if not isinstance(actions, list):
        raise FixtureError(f"{expected_path.name}: actions must be a list")
    if not isinstance(problems, list) or not all(
        isinstance(kind, str) and kind in _PROBLEM_KINDS for kind in problems
    ):
        raise FixtureError(
            f"{expected_path.name}: problems must be a list of ParseProblem kinds "
            f"({', '.join(sorted(_PROBLEM_KINDS))})"
        )
    return MangledFixture(name=name, text=text, actions=actions, problems=problems)
