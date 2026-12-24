"""Pack engine/ulak into one file. Usage: python3 engine/build.py OUT.pyz"""

from __future__ import annotations

import shutil
import sys
import tempfile
import zipapp
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit(__doc__)
with tempfile.TemporaryDirectory() as folder:
    shutil.copytree(
        Path(__file__).parent / "ulak",
        Path(folder) / "ulak",
        ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"),
    )
    shutil.copyfile(Path(folder) / "ulak" / "__main__.py", Path(folder) / "__main__.py")
    zipapp.create_archive(folder, sys.argv[1], compressed=True)
