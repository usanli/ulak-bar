from __future__ import annotations

import copy
import dataclasses
import pickle
import unittest
from pathlib import Path
from typing import Any

from ulak.core.types import (
    BODY_FIELDS,
    WRITE_ACTIONS,
    Action,
    ActionResult,
    CreateFile,
    DeleteFile,
    EditFile,
    Finish,
    Hunk,
    LedgerEntry,
    ModelReply,
    PolicyRefusal,
    ReadFile,
    RewriteFile,
    RunCommand,
    ToolSpec,
    UlakError,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MISSING = dataclasses.MISSING
FACTORY = "<factory>"


def annotation_text(annotation: object) -> str:
    """An annotation as written, single quotes normalised to double quotes."""
    text = annotation if isinstance(annotation, str) else repr(annotation)
    return text.replace("'", '"')


def field_table(cls: type[Any]) -> list[tuple[str, str, object]]:
    """(name, annotation, default) per field, in declaration order.

    Under `from __future__ import annotations` the annotation is the source
    string; a default factory shows as FACTORY.
    """
    rows: list[tuple[str, str, object]] = []
    for f in dataclasses.fields(cls):
        default = FACTORY if f.default_factory is not MISSING else f.default
        rows.append((f.name, annotation_text(f.type), default))
    return rows


def is_frozen(cls: type[Any]) -> bool:
    params = cls.__dict__["__dataclass_params__"]
    return bool(params.frozen)


def dummy_parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> Action:
    return ReadFile(path=argument)


def dummy_handle(action: Action, ctx: Any) -> ActionResult:
    return ActionResult(action=action, status="ok", summary="ok")


def make_spec(**overrides: Any) -> ToolSpec:
    values: dict[str, Any] = {
        "verb": "READ",
        "kind": "single_line",
        "action_type": ReadFile,
        "modes": frozenset({"ask", "plan", "edit", "auto"}),
        "description": "Read a file.",
        "example": "@@ READ src/a.py",
        "json_schema": {"type": "object"},
        "parse_args": dummy_parse_args,
        "handle": dummy_handle,
    }
    values.update(overrides)
    return ToolSpec(**values)


BASE_FIELDS: list[tuple[str, str, object]] = [
    ("block_index", "int", 0),
]

# Every dataclass with its fields as written
# there: (name, annotation, default). Annotations use double quotes.

# The protocols: class-level attributes and method signatures as
# written there (annotations as strings, quotes removed).
PROTOCOL_ATTRIBUTES: dict[str, dict[str, str]] = {
    "Codec": {"name": "str"},
    "Transport": {},
    "Backend": {"spec": "BackendSpec", "codec": "Codec", "transport": "Transport"},
}

PROTOCOL_METHODS: dict[str, dict[str, str]] = {
    "Codec": {
        "__init__": "(self, specs: Sequence[ToolSpec], estimator: Estimator) -> None",
        "render": "(self, request: TurnRequest) -> RenderedRequest",
        "measure": "(self, request: TurnRequest) -> int",
        "parse": "(self, raw: RawReply, request: TurnRequest | None) -> ModelReply",
    },
    "Transport": {
        "submit": "(self, rendered: RenderedRequest, previous: Submission | None) -> Submission",
        "collect": "(self, submission: Submission) -> RawReply | None",
        "reset": "(self) -> None",
    },
    "Backend": {
        "send": "(self, request: TurnRequest, previous: Submission | None) -> Submission",
        "collect": (
            "(self, submission: Submission, request: TurnRequest | None) -> ModelReply | None"
        ),
        "reset_conversation": "(self) -> None",
        "budget": "(self) -> Budget",
        "calibration_key": "(self) -> str | None",
    },
}


class ActionTests(unittest.TestCase):

    def test_write_actions_tuple(self) -> None:
        self.assertIsInstance(WRITE_ACTIONS, tuple)
        self.assertEqual(WRITE_ACTIONS, (EditFile, CreateFile, RewriteFile, DeleteFile))
        self.assertIsInstance(EditFile(path="a"), WRITE_ACTIONS)
        self.assertNotIsInstance(ReadFile(path="a"), WRITE_ACTIONS)
        self.assertNotIsInstance(RunCommand(command="ls"), WRITE_ACTIONS)

    def test_body_fields_map(self) -> None:
        self.assertEqual(
            dict(BODY_FIELDS),
            {EditFile: ("hunks",), CreateFile: ("content",), RewriteFile: ("content",)},
        )
        for cls, names in BODY_FIELDS.items():
            field_names = {f.name for f in dataclasses.fields(cls)}
            for name in names:
                self.assertIn(name, field_names)
        self.assertNotIn(DeleteFile, BODY_FIELDS)

    def test_body_fields_map_is_read_only(self) -> None:
        with self.assertRaises(TypeError):
            BODY_FIELDS[DeleteFile] = ("path",)  # type: ignore[index]

    def test_actions_compare_and_hash_by_value(self) -> None:
        a = EditFile(path="x.py", hunks=(Hunk(search="a", replace="b"),))
        b = EditFile(path="x.py", hunks=(Hunk(search="a", replace="b"),))
        self.assertEqual(a, b)
        self.assertEqual(hash(a), hash(b))
        self.assertNotEqual(a, dataclasses.replace(b, block_index=1))


class ResultAndRequestTests(unittest.TestCase):

    def test_action_result_defaults(self) -> None:
        result = ActionResult(action=Finish(summary="done"), status="ok", summary="done")
        self.assertEqual(result.detail, "")
        self.assertIsNone(result.detail_ref)
        self.assertEqual(result.changes, ())
        self.assertIsNone(result.exit_code)
        self.assertIsNone(result.duration_s)

    def test_ledger_entry_is_a_plain_dataclass(self) -> None:
        # Not frozen.
        self.assertEqual(
            field_table(LedgerEntry),
            [
                ("sha256", "str", MISSING),
                ("turn_id", "str", MISSING),
                ("partial", "tuple[int, int] | None", MISSING),
            ],
        )
        self.assertFalse(is_frozen(LedgerEntry))
        entry = LedgerEntry(sha256="0" * 64, turn_id="t1", partial=None)
        entry.turn_id = "t2"
        self.assertEqual(entry.turn_id, "t2")


class Refusal(PolicyRefusal):
    """A module-level subclass, so that pickle can find it."""

    extra: str


class ErrorTests(unittest.TestCase):

    def test_policy_refusal_rule(self) -> None:
        err = PolicyRefusal("path is outside the repository", rule="inside_root")
        self.assertEqual(err.rule, "inside_root")
        self.assertEqual(str(err), "path is outside the repository")
        self.assertIsInstance(err, UlakError)

    def test_policy_refusal_pickles(self) -> None:
        err = PolicyRefusal("no", rule="no_parent")
        back = pickle.loads(pickle.dumps(err))
        self.assertIsInstance(back, PolicyRefusal)
        self.assertEqual(back.rule, "no_parent")
        self.assertEqual(str(back), "no")

    def test_policy_refusal_round_trip_keeps_class_and_state(self) -> None:
        err = Refusal("outside", rule="inside_root")
        err.add_note("while reading src/a.py")
        err.extra = "kept"
        for back in (pickle.loads(pickle.dumps(err)), copy.copy(err), copy.deepcopy(err)):
            with self.subTest(back=back):
                self.assertIs(type(back), Refusal)
                self.assertEqual(back.rule, "inside_root")
                self.assertEqual(str(back), "outside")
                self.assertEqual(back.args, ("outside",))
                self.assertEqual(getattr(back, "__notes__", None), ["while reading src/a.py"])
                self.assertEqual(back.extra, "kept")


if __name__ == "__main__":
    unittest.main()
