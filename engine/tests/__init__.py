"""The engine's tests. None of them reaches the user's own ulak folder."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_home = tempfile.mkdtemp(prefix="ulak-tests-home-")
atexit.register(shutil.rmtree, _home, ignore_errors=True)
os.environ["ULAK_HOME"] = _home
os.environ.pop("ULAK_CONFIG_DIR", None)
