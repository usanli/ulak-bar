from __future__ import annotations

import sys

from ulak import python_too_old

if __name__ == "__main__":
    problem = python_too_old()
    if problem is not None:
        sys.stderr.write(problem + "\n")
        sys.exit(1)
    # Imported only now: the CLI needs Python 3.11 (`python_too_old`).
    from ulak.cli import main

    sys.exit(main())
