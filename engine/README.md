# Engine

The Python program inside Ulak Bar. It writes the text you paste into the
chat, reads the reply, changes files, runs commands and asks before anything
risky. It needs Python 3.11 or later and nothing else; only the document reader
brings packages of its own.

| Folder | What is in it |
|---|---|
| `ulak/app/` | The local API the menu bar app talks to, the message sizes, and undo and commit. |
| `ulak/core/` | The flow of a chat, the texts, the parser of replies, permissions, edits, undo and secrets. |
| `ulak/tools/` | One module per command: READ, FIND, TREE, RUN, EDIT, CREATE, REWRITE, DELETE, CHECK, UNDO, NOTE, REPORT, DONE. |
| `ulak/prompts/` | The words Copilot reads. |
| `ulak/platform/` | Files, paths and processes on each system. |
| `documents/` | The [document reader](documents/README.md): Word, Excel, PowerPoint, PDF and others to Markdown, in a process of its own. |

Run the tests in this folder; they take about half a minute:

```sh
python3.13 -m unittest discover -s tests -t .
```

`python3.13 build.py ulak.pyz` packs the engine into the one file the app
carries. `./build.sh` in the folder above does that too.
