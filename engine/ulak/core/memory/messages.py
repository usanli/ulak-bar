"""What memory commands answer, in one place."""

from __future__ import annotations

from ulak.core.types import UlakError

SUBS = ("FIND", "READ", "ADD", "CHANGE", "DROP", "NEW", "REWRITE")
USER_ONLY = ("MOVE", "DELETE", "UNDO", "RENAME")

# Refused for how the command was written: the next text shows the commands again.
FORM_CODES = frozenset(
    {
        "P-SPACE", "R-UNKNOWN", "R-USERONLY", "R-CHANGENEEDS", "R-CHANGEONE", "R-HEADING",
        "R-BADNAME", "R-NOFOLDER", "R-FLAT", "R-BELOW",
    }
)  # fmt: skip

TEXTS = {
    "R-UNKNOWN": "unknown MEM command {x}; one of " + ", ".join(SUBS),
    "R-USERONLY": "{x} is for me to do in the app; tell me what to move, delete or take back",
    "R-BADNAME": "{path} is not a memory file name",
    "R-NOFOLDER": "memory has no folder {x}/; use core, project, projects, people, tools, env, "
    "knowledge or inbox.md",
    "R-FLAT": "no folders below {top}/; name the file {name}",
    "R-CORE": "core/ holds only profile.md and rules.md",
    "R-COREMOVE": "lines moved out of inbox.md or old-notes.md do not go into core/; "
    "ask me about them",
    "R-NOPROJECT": "this folder has no project in memory, so there is no project/ to read",
    "R-NOPROJECTSLUG": "there is no project {slug}; projects are made in the app",
    "R-OTHERPROJECT": "only this chat's project is written here; ADD it to inbox.md#{slug}, "
    "and that project's chat will see it",
    "R-OTHERHEADING": "in inbox.md only the lines under ## {heading} are this chat's",
    "R-NOHEADING": "inbox.md has no heading {x}; leave the heading out to keep it for this chat",
    "R-LINK": "{path} is not a file of its own",
    "R-BROKEN": "{path} has a broken header; ask me to fix it in the memory folder",
    "R-NOFILE": "no such file",
    "R-NOPART": "it has only {n} parts",
    "R-LONG": "a line has at most {n} characters; split it into facts of their own",
    "R-SECRET": "it holds something that looks like a secret or a personal number ({rule}); "
    "keep it without that",
    "R-PLACEHOLDER": "that is a placeholder for a hidden value, not the value; keep it without it",
    "R-NOREWRITE": "{path} changes line by line: ADD, CHANGE or DROP",
    "R-REWRITEHEADS": "the new text has none of the headings or list lines; the chat may have "
    "dropped the block's fence; send it again inside the block",
    "R-SAMEOTHER": "another line says this already; DROP this one instead",
    "R-HARD": "{path} would have {n:,} characters, over its limit of {m:,}; make it shorter "
    "first, or put this in another file",
    "R-FULL": "memory is full (1,000 files or 5 MB); tell me to tidy it",
    "R-NOWORDS": "give words to look for",
    "R-FEWWORDS": "give more words of the line",
    "R-NOLINE": "no line has these words",
    "R-MANYLINES": "{n} lines have these words; give more of the one you mean",
    "R-CHANGENEEDS": "CHANGE needs the new line below it",
    "R-CHANGEONE": "CHANGE takes one new line; ADD the others",
    "R-DESC": "NEW needs a description of 3 to 160 characters",
    "R-REWRITELINE": "line {n}: {why}; nothing was changed",
    "R-HEADING": "a heading goes after the file name, as <file>#<heading>",
    "R-AT": "a line of memory cannot start with @@",
    "R-OFF": "memory is off in the settings",
    "S-TOOMANY": "too many memory changes in one reply; the rest was not done",
    "S-MOVEKEPT": "nothing was dropped: a change above was not done, so the lines stay here; "
    "move them again",
    "F-BUSY": "memory is busy; try again",
    "F-DISK": "cannot write {path}: {why}",
}
BELOW = "lines below it were not kept; end a command of several lines with @@ END"
SPACE = "write @@ MEM ADD, with a space"

# Results that need no answer of the model.
THERE = "ok, it is there already"
NOT_KEPT_HERE = "ok, not kept: this folder has no project"
NOT_DONE = "ok, not done: refused 3 times in this chat"
STAYS = "ok, not dropped: this reply keeps it there"

# For the user
NO_GIT = "Git was not found; memory changes cannot be undone."
BROKEN_GIT = "Memory history is broken: {why}."
RESTARTED = "Memory history was missing; it starts again."
OUTER_REPO = (
    "The ulak folder {home} is inside a git repository; files added there before stay tracked."
)
SENT_CUT = "{path} is too long and is sent cut; tidy it."
NOT_SENT = "{path} holds a secret and was not sent."
BROKEN_FILE = "{path} has a broken header; the model cannot write it."
ODD_NAME = "{path} breaks the naming rule; the model cannot write it."
FULL = "Memory is at 1,000 files or 5 MB."
LINKED = "This folder was linked to {name} by its git address."
MADE = (
    "Made the project {name} for this folder; undo it on the Memory page or with "
    "`memory forget-folder`."
)
NOTES_MOVED = (
    "Moved {n} notes to memory; {m} of them are in old-notes.md and do not go to every chat."
)
OLD_FOLDER = (
    "The old .ulak folder is no longer used; delete it on the Memory page or with "
    "`memory clean <folder>`."
)
TOML_CHANGED = "ulak.toml changed since it was taken over; import it again to use the changes."
UNDO_CLASH = "This change clashes with later ones; undo those first."


class Refusal(UlakError):
    """A memory command that is not carried out; `code` names why."""

    def __init__(self, code: str, *, more: str = "", **values: object) -> None:
        self.code = code
        self.status = {"R": "refused", "S": "skipped", "F": "failed"}[code[0]]
        super().__init__(TEXTS[code].format(**values) + more)
