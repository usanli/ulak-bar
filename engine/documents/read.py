"""Print a document as Markdown. Usage: python3 -I read.py FILE

Runs as a process of its own, so that a damaged or hostile document can harm
neither ulak nor the folder. Exit status 3 comes with the reason on stderr.
"""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
DAMAGED = "the file is damaged, or not what its name says"
# Kinds that macOS itself turns into HTML.
BY_MACOS = (".doc", ".rtf", ".odt")
TEXTUTIL = "/usr/bin/textutil"
sys.path[:0] = [str(HERE / "lib"), str(HERE / f"lib-{sys.version_info[0]}.{sys.version_info[1]}")]


def reason(error: BaseException) -> str:
    """One line for people, from the innermost cause."""
    names = set()
    text = ""
    seen: BaseException | None = error
    while seen is not None:
        names.add(type(seen).__name__)
        text = str(seen).strip() or text
        for attempt in getattr(seen, "attempts", None) or []:
            if attempt.exc_info:
                names.add(attempt.exc_info[0].__name__)
                text = str(attempt.exc_info[1]).strip() or text
        seen = seen.__cause__ or seen.__context__
    if names & {"PDFPasswordIncorrect", "PDFEncryptionError"} or "encrypted" in text.lower():
        return "it is protected with a password"
    if "CalledProcessError" in names:
        return "macOS could not read it; is it protected or damaged?"
    if names & {"BadZipFile", "PSEOF", "PDFSyntaxError", "NotOleFileError"}:
        return DAMAGED
    if "UnsupportedFormatException" in names:
        return "this kind of document cannot be read"
    line = text.splitlines()[-1] if text else type(error).__name__
    return line[:300]


def main(path: str) -> int:
    warnings.simplefilter("ignore")
    logging.disable(logging.CRITICAL)
    sys.setrecursionlimit(5000)
    try:
        from markitdown import MarkItDown, StreamInfo
        from markitdown._markitdown import signature

        if path.lower().endswith(BY_MACOS) and os.path.exists(TEXTUTIL):
            command = [TEXTUTIL, "-convert", "html", "-encoding", "UTF-8", "-stdout", path]
            page = subprocess.run(command, capture_output=True, check=True).stdout
            info = StreamInfo(extension=".html", charset="utf-8")
            text = MarkItDown().convert_stream(io.BytesIO(page), stream_info=info).markdown
        else:
            with open(path, "rb") as stream:
                known = signature(stream)
            # Many programs export a web page or plain text under the name .xls.
            if known is None and not path.lower().endswith(".xls"):
                raise ValueError(DAMAGED)
            text = MarkItDown().convert_local(path).markdown
    except (Exception, RecursionError) as error:
        print(reason(error), file=sys.stderr)
        return 3
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
