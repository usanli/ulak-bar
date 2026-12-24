"""Budget estimation in the backend's unit (DESIGN.md section 9.5, ADR 0013).

No tokenizer and no network: `chars` backends count characters, `tokens`
backends divide the character count by a ratio that is calibrated from the
prompt token counts the backend reports.

The calibrated ratio is kept between runs in the global state file,
`<global config dir>/state.json` (DESIGN.md 9.5 and 12.4), keyed by the
backend's `calibration_key()`, through `CalibrationStore`:

    {"version": 1,
     "calibration": {"openai/gpt-4.1": {"chars_per_token": 3.9, "start": 3.5,
                                         "samples": 12, "updated": "2026-10-18T10:12:33Z"}}}

`start` is the configured `chars_per_token` the ratio was calibrated from.
A stored ratio is used only while that setting is unchanged, so a user who
sets a new starting value gets it, and calibration starts again from it.
Other top-level keys of the file are kept when it is rewritten.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Literal

from ulak.platform import fileops

MIN_RATIO = 2.0
MAX_RATIO = 6.0
_KEEP = 0.8  # weight of the old ratio in the moving average

STATE_FILE = "state.json"
STATE_VERSION = 1


class Estimator:
    """Measures text in `chars` or in estimated `tokens`."""

    def __init__(self, unit: Literal["chars", "tokens"], chars_per_token: float) -> None:
        if unit not in ("chars", "tokens"):
            raise ValueError(f"unit must be 'chars' or 'tokens', not {unit!r}")
        if not math.isfinite(chars_per_token) or chars_per_token <= 0:
            raise ValueError(f"chars_per_token must be a positive number, not {chars_per_token!r}")
        self.unit: Literal["chars", "tokens"] = unit
        self._ratio = float(chars_per_token)

    @property
    def chars_per_token(self) -> float:
        """The current ratio (the configured start value until calibrated)."""
        return self._ratio

    def measure(self, text: str) -> int:
        """`len(text)` for chars, `ceil(len(text) / ratio)` for tokens."""
        if self.unit == "chars":
            return len(text)
        return math.ceil(len(text) / self._ratio)

    def calibrate(self, chars: int, tokens: int) -> None:
        """Move the ratio toward `chars / tokens` of one reported response.

        `ratio = 0.8 * ratio + 0.2 * (chars / tokens)`, clamped to
        [2.0, 6.0]. Only `tokens` estimators calibrate; a sample with
        non-positive counts is ignored.
        """
        if self.unit != "tokens" or chars <= 0 or tokens <= 0:
            return
        ratio = _KEEP * self._ratio + (1.0 - _KEEP) * (chars / tokens)
        self._ratio = min(MAX_RATIO, max(MIN_RATIO, ratio))


def state_path(global_dir: Path) -> Path:
    """The global state file: `<global config dir>/state.json`."""
    return Path(global_dir) / STATE_FILE


def _usable_ratio(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    ratio = float(value)
    if not math.isfinite(ratio) or not MIN_RATIO <= ratio <= MAX_RATIO:
        return None
    return ratio


class CalibrationStore:
    """Calibrated chars-per-token ratios in the global state file, by calibration key.

    Reading never fails: a missing, unreadable or malformed file, or an
    entry with an unusable value, reads as "no stored ratio". Writing goes
    through `fileops.atomic_write_bytes` (the retrying atomic replace of
    DESIGN.md 7.5) and raises OSError or `fileops.FileOpError`. `save`
    rewrites the file from what it read, so it starts from an empty table
    only when the file is missing or malformed; a file that exists but
    cannot be read (on Windows, another program holding it after the
    retries) raises and is left as it is. Two processes that write at the
    same moment can lose one update; the ratio is a running estimate, so
    the next reply corrects it.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _read(self) -> dict[str, Any]:
        try:
            return self._read_for_update()
        except (OSError, fileops.FileOpError):
            return {}

    def _read_for_update(self) -> dict[str, Any]:
        """The file's table; {} when it is missing or malformed.

        Any other OSError, and FileOpError once Windows keeps reporting the
        file busy after the retries, is raised: rewriting the file from an
        empty table would drop every other key's ratio.
        """
        content: list[bytes] = []
        try:
            fileops.retry_while_busy(
                lambda: content.append(self.path.read_bytes()), self.path, "read"
            )
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(content[0].decode("utf-8"))
        except (ValueError, RecursionError):
            return {}
        return data if isinstance(data, dict) else {}

    def entry(self, key: str) -> dict[str, Any] | None:
        """The stored entry of `key` with a usable ratio, or None."""
        table = self._read().get("calibration")
        if not isinstance(table, dict):
            return None
        entry = table.get(key)
        if not isinstance(entry, dict) or _usable_ratio(entry.get("chars_per_token")) is None:
            return None
        return entry

    def load(self, key: str, start: float | None = None) -> float | None:
        """The stored ratio of `key`; None when there is none.

        With `start`, a ratio calibrated from another starting value is not
        used (the user changed `chars_per_token` since).
        """
        entry = self.entry(key)
        if entry is None:
            return None
        if start is not None:
            stored_start = entry.get("start")
            if not isinstance(stored_start, int | float) or isinstance(stored_start, bool):
                return None
            if not math.isclose(float(stored_start), start, rel_tol=0.0, abs_tol=1e-9):
                return None
        return _usable_ratio(entry.get("chars_per_token"))

    def save(self, key: str, ratio: float, start: float) -> None:
        """Store `ratio` for `key`, calibrated from the configured `start`."""
        usable = _usable_ratio(ratio)
        if usable is None:
            raise ValueError(f"not a usable chars per token ratio: {ratio!r}")
        data = self._read_for_update()
        table = data.get("calibration")
        if not isinstance(table, dict):
            table = {}
        previous = table.get(key)
        samples = previous.get("samples") if isinstance(previous, dict) else None
        count = samples if isinstance(samples, int) and not isinstance(samples, bool) else 0
        table[key] = {
            "chars_per_token": round(usable, 6),
            "start": start,
            "samples": max(0, count) + 1,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        data["version"] = STATE_VERSION
        data["calibration"] = table
        text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fileops.atomic_write_bytes(self.path, text.encode("utf-8"))
