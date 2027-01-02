# Engine

The Python program inside Ulak Bar. It writes the text you paste into the
chat, reads the reply, changes files, runs commands and asks before anything
risky. It needs Python 3.11 or later and nothing else; only the document reader
brings packages of its own.

| Folder | What is in it |
|---|---|
| `ulak/app/` | The local API the menu bar app talks to, the message sizes, and undo and commit. |
| `ulak/core/` | The flow of a chat, the texts, the parser of replies, permissions, edits, undo and secrets. |
| `ulak/core/memory/` | The memory: its files and limits, search, what each text shows of it, its git history, and which project a folder is part of. |
| `ulak/tools/` | One module per command: READ, FIND, TREE, RUN, EDIT, CREATE, REWRITE, DELETE, CHECK, UNDO, MEM, NOTE, REPORT, DONE. |
| `ulak/prompts/` | The words Copilot reads. |
| `ulak/platform/` | Files, paths and processes on each system. |
| `documents/` | The [document reader](documents/README.md): Word, Excel, PowerPoint, PDF and others to Markdown, in a process of its own. |

Run the tests in this folder; they take about half a minute:

```sh
python3.13 -m unittest discover -s tests -t .
```

Everything of its own is in `~/.config/ulak`, or in the folder `ULAK_HOME` names;
nothing is written into a project. The memory can also be used without the app:

```sh
python3.13 -m ulak memory log
python3.13 -m ulak memory undo <session> <turn>
python3.13 -m ulak memory path
```

`python3.13 build.py ulak.pyz` packs the engine into the one file the app
carries. `./build.sh` in the folder above does that too.
