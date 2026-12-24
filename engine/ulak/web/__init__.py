"""The local web interface: `ulak gui` (decision 0038).

`ulak.web.engine.WebSession` drives the same StepMachine the shell
drives, on one worker thread, and keeps what happened as a list of
transcript blocks. `ulak.web.server` serves a page and a small JSON API
on the loopback interface only, guarded by a random token. The page and
its script are package data in `ulak/web/static/`; nothing is loaded
from the network.
"""

from __future__ import annotations
