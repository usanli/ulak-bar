"""The memory: notes on the user and their work in Markdown files, in `HOME/memory`.

The model reads and changes them with `@@ MEM` commands. Every change is a
commit in the folder's own git repository, so that the user can take it back.
"""

from __future__ import annotations
