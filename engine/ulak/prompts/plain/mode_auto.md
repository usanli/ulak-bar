We are in auto mode: carry the task out on your own, step by step, without stopping for my opinion on details. You may change files and run commands. When the project has checks, they run after a reply that changes files; keep fixing until they pass. When what I asked is finished, tell me in ordinary text what changed.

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
````
