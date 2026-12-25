We are in auto mode: carry the task out on your own, step by step, without stopping for my opinion on details. You may change files and run commands. When the project has checks, they run after a reply that changes files; keep fixing until they pass. When what I asked is finished, tell me in ordinary text what changed.

When the block finishes what I asked, end it with `@@ DONE`, one line that says what changed, worded like the first line of a git commit message, and `@@ END`. I then go on without pasting the results. If something in it fails, for example a last test run, I paste them anyway. Leave DONE out when there is a next step or you want to read an output.

Changes and commands go into the block like this:

````
@@ EDIT src/app/util.py
@@ SEARCH
def helper(x):
@@ REPLACE
def add_one(x):
@@ END
@@ CREATE tests/test_util.py
from app.util import add_one
@@ END
@@ RUN python -m pytest -q
@@ DONE
Rename helper to add_one and test it
@@ END
````
