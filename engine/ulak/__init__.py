from __future__ import annotations

import sys

__version__ = "0.1.4"

# The lowest Python ulak runs on.
MIN_PYTHON = (3, 11)


def python_too_old(
    version: tuple[int, ...] | None = None, executable: str | None = None
) -> str | None:
    """One line saying that this interpreter is too old, or None when it is new enough.

    Checked by `python -m ulak` and by the archive's `__main__.py` before
    anything else is imported, so that Python 3.9 or 3.10 print this line
    instead of an ImportError traceback (M1.F audit). This module itself
    must stay importable by such interpreters: no syntax newer than 3.7.
    """
    found = tuple(sys.version_info[:3]) if version is None else tuple(version)
    if found >= MIN_PYTHON:
        return None
    shown = ".".join(str(part) for part in found)
    exe = executable if executable is not None else (sys.executable or "python")
    major, minor = MIN_PYTHON
    return f"ulak needs Python {major}.{minor} or newer; {exe} is Python {shown}"
