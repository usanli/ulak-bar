````
@@ REPLY ${turn_id}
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
