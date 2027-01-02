"""What Ulak Bar runs: one process per open folder, driven over a local API."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path


def main() -> int:
    """Serve the API until the app stops the process, or run `memory <command>`."""
    from ulak.app.server import AppServer, serve
    from ulak.app.session import AppSession
    from ulak.core.config import Config, global_config_dir, load_config
    from ulak.core.types import UlakError

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # type: ignore[union-attr]
    global_dir = global_config_dir(os.environ, sys.platform)

    if sys.argv[1:2] == ["memory"]:
        from ulak.core.memory.cli import main as memory_main

        return memory_main(sys.argv[2:])

    def load(
        root: Path, confirm: Callable[[str], bool | None], settings: Path | None
    ) -> Config:
        return load_config(
            root, global_dir=global_dir, env=os.environ, cli={}, confirm=confirm,
            settings=settings,
        )  # fmt: skip

    try:
        # The folder comes with the first command; until then only the user's own settings count.
        config = load_config(None, global_dir=global_dir, env=os.environ, cli={}, confirm=None)
        session = AppSession(
            Path.cwd(), config, global_dir=global_dir, load=load, needs_folder=True
        )
        serve(AppServer(session))
    except (UlakError, OSError) as error:
        print(f"ulak: {error}", file=sys.stderr)
        return 1
    return 0
