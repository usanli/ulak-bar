"""A temporary `python` command for fixture RUNs, never installed globally."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

_EXECUTABLE_ENV = "_ULAK_TEST_PYTHON"


class PythonCommand:
    """Own a shim inside a caller-owned temporary directory.

    `env` returns a child environment only; callers driving ulak in process
    must scope any patch of os.environ to that invocation. The owner removes
    the shim with its temporary directory, after every child has exited.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir()
        if os.name == "nt":
            # Expand the Unicode executable path from the environment so the
            # batch file itself needs no assumption about cmd's code page.
            (directory / "python.cmd").write_bytes(
                f'@"%{_EXECUTABLE_ENV}%" %*\r\n'.encode("ascii")
            )
        else:
            shim = directory / "python"
            shim.write_text(
                f'#!/bin/sh\nexec "${_EXECUTABLE_ENV}" "$@"\n', encoding="utf-8"
            )
            shim.chmod(0o755)

    def env(self, base: Mapping[str, str]) -> dict[str, str]:
        """Prepend the shim, preserving the supplied PATH and environment."""
        env = dict(base)
        path = env.get("PATH", "")
        env["PATH"] = str(self.directory) + (os.pathsep + path if path else "")
        env[_EXECUTABLE_ENV] = sys.executable
        return env
