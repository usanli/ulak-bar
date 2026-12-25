"""Pack the document reader into a folder. Usage: python3 engine/documents/build.py OUT

The packages of packages.txt come from PyPI once, are checked against their
SHA-256 and stay in the cache (ULAK_BAR_CACHE, or ~/Library/Caches/ulak-bar-build).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Never needed for reading: tests, headers, and lxml beyond its parser.
UNUSED = re.compile(
    r"(^|/)(tests?|includes|isoschematron)/|\.(pyi|pxd|pxi|h|pyx|c)$"
    r"|^lxml/(objectify|sax|builder|html/|doctestcompare|usedoctest|cssselect|pyclasslookup)"
    r"|\.dist-info/(?!.*(licen[cs]e|copying|notice))|\.data/",
    re.IGNORECASE,
)


def fetch(line: str) -> Path:
    digest, url = line.split()
    base = os.environ.get("ULAK_BAR_CACHE") or Path.home() / "Library/Caches/ulak-bar-build"
    folder = Path(base) / "packages"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / url.rsplit("/", 1)[1]
    if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        part = target.with_suffix(".part")
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(part), url], check=True)
        found = hashlib.sha256(part.read_bytes()).hexdigest()
        if found != digest:
            part.unlink()
            sys.exit(f"{target.name}: the SHA-256 is {found}, not {digest}")
        part.replace(target)
    return target


def unpack(wheel: Path, out: Path) -> None:
    name = wheel.name.split("-")[0]
    python = re.search(r"-cp3(\d+)-", wheel.name)
    lib = out / (f"lib-3.{python[1]}" if python else "lib")
    with zipfile.ZipFile(wheel) as archive:
        for entry in archive.infolist():
            if entry.is_dir() or UNUSED.search(entry.filename):
                continue
            if ".dist-info/" in entry.filename:
                target = out / "licenses" / f"{name}-{Path(entry.filename).name}"
            else:
                target = lib / entry.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(entry))


def main(out: Path) -> None:
    lines = (HERE / "packages.txt").read_text(encoding="utf-8").splitlines()
    with ThreadPoolExecutor(6) as pool:
        wheels = list(pool.map(fetch, [line for line in lines if line and line[0] != "#"]))
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    for wheel in wheels:
        unpack(wheel, out)
    skip = shutil.ignore_patterns("__pycache__", ".DS_Store")
    shutil.copytree(HERE / "markitdown", out / "lib" / "markitdown", ignore=skip)
    shutil.copytree(HERE / "stand_ins", out / "lib", ignore=skip, dirs_exist_ok=True)
    shutil.copyfile(HERE / "markitdown" / "LICENSE", out / "licenses" / "markitdown-LICENSE")
    shutil.copyfile(HERE / "read.py", out / "read.py")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
