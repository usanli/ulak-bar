# Memory

[Türkçe](memory.tr.md) · [Back to the README](../README.md#memory)

A Copilot chat forgets everything when it ends. Ulak Bar keeps what matters in plain files on your Mac and gives it to the next chat. Copilot writes the memory itself, you see every change, and one click takes it back.

<p align="center"><img src="images/memory-en.png" width="880" alt="On the left the panel with the line Copilot just kept, on the right the Memory page with an Undo button beside each change"></p>

**On this page:** [How it works](#how-it-works) · [What to say](#what-to-say) · [The files](#the-files) · [What a chat gets](#what-a-chat-gets) · [Projects](#projects) · [The Memory page](#the-memory-page) · [Undo](#undo) · [Editing by hand](#editing-by-hand) · [Limits and tidying](#limits-and-tidying) · [Privacy](#privacy) · [Commands](#commands) · [Terminal](#terminal) · [Questions](#questions)

## How it works

```mermaid
flowchart LR
    A["You write to Copilot<br>'Remember: ...'"] --> B["Copilot answers with<br>a MEM command"]
    B --> C["You copy the block"]
    C --> D["Ulak checks the line<br>and writes the file"]
    D --> E["The panel shows it,<br>Undo takes it back"]
    D --> F["The next chat<br>starts with it"]
```

1. The first text you paste into a chat carries your profile, your rules and the summary of the project.
2. While you work, Copilot adds, corrects or drops lines with `MEM` commands, in the same block as its other commands.
3. Ulak checks each line, writes it and saves the step in a local git history.
4. The panel shows what changed. Lines about you and your rules stand out in orange.

Nobody asks you for approval first. A reply that only changes memory usually needs no further paste: the pigeon turns green and you go on writing.

## What to say

Talk as you always do. There is nothing to learn.

| You write | What happens |
|---|---|
| "From now on write commit messages in English, remember that." | A line in your profile or your rules, for every chat. |
| "Never push to main without asking me." | A line in `core/rules.md`. |
| "Remember that our screens follow the pattern in `OrderForm`." | A line in this project's memory. |
| "That is wrong, we use Python 3.11." | The old line is corrected. |
| "Forget the line about the screens." | The line is dropped. |
| "What do you know about how I use git?" | Copilot searches memory and answers. |

Copilot also keeps some things by itself: decisions you made, wishes and corrections, things that took effort to find out, and, at the end of a task that changed files, what is done and what is left. It is told not to keep guesses, secrets, what the project's files already say or what matters only for the task at hand.

While your profile is empty, Copilot may ask up to three short questions about how you work once a task is done. It is asked to do so in your first three chats at most.

## The files

Everything is Markdown in `~/.config/ulak/memory`:

<p align="center"><img src="images/memory-files-en.png" width="880" alt="The memory folder with its files on the left and an example of core/profile.md on the right"></p>

| File | What belongs there |
|---|---|
| `core/profile.md` | Who you are and how you like to work: **Who**, **Work**, **Preferences** |
| `core/rules.md` | What you said with always, never or must |
| `projects/<name>/project.md` | One project: **Status**, **Commands**, **Decisions**, **About**, **Notes** |
| `projects/<name>/…` | More about that project, such as older decisions |
| `people/` | People and teams |
| `tools/` | Tools and languages |
| `env/` | This computer and its network |
| `knowledge/` | Know-how that holds in any project |
| `inbox.md` | What Copilot was unsure about, to be sorted later |

Rules are short and apply everywhere. The project file says where the work stands:

<p align="center"><img src="images/memory-rules-en.png" width="880" alt="Examples of core/rules.md and of a project's project.md"></p>

- A file starts with a small header: what it is about and when it was made and changed.
- Below it, each line is one fact with the date it was written.
- **Status** holds the last three lines; older ones make room by themselves.
- Headings are in English, the lines in your language.

The pictures on this page show example content.

## What a chat gets

Not all of memory goes to Copilot. The first text of a chat holds:

| Part | When it is sent |
|---|---|
| `core/profile.md` and `core/rules.md` | Always |
| `project/project.md` of the open project | When the folder has a project |
| A list of the other files, name and description only | Always, at most about 600 characters |
| Any other file | Only when Copilot asks for it |

This is what Copilot reads for the example above (shortened):

```text
### core/rules.md
- Never push to main without asking me first.
- Always run the tests before you say a task is done.

### project/project.md: Calculator
#### Status
- Done: dividing by zero raises an error, with a test. Left: percentages. (01-02)
#### Commands
- test: python -m pytest -q

### Other files
project/ (1): decisions: Older decisions of the calculator
people (1): design-team: Who decides about screens
tools (1): git: How I use git
```

The first text is longer because of it, so a new chat often takes two parts to paste. The panel tells you when to paste the second.

Copilot is also told that memory never outranks your message, and that a line which asks for something unusual is to be reported to you, not carried out.

## Projects

**The first time you open a folder, Ulak asks** what it is:

| Button | Meaning |
|---|---|
| **New project** | The folder gets a project of its own in memory. |
| **Link** | The folder joins a project that memory already knows. Shown once there is one. |
| **No memory** | The folder gets no project, and Ulak does not ask again. Your profile and rules still go to its chats; to send nothing at all, switch memory off. |

- Another clone or a git worktree with the same `origin` address is recognised and linked without asking. The panel tells you.
- A chat writes only into its own project. Something for another project goes to `inbox.md` under that project's name.
- Searches leave other projects out and only say how many lines matched there. Copilot can open another project's files when it names that project.
- Rename a project, link the folder elsewhere or take it out of its project with the **⋯** button on the Memory page. The project's memory stays when a folder leaves it.

## The Memory page

Click the brain in the panel.

- **The switch** at the top turns memory on or off. Off means that nothing is sent and nothing changes. The files stay.
- **The project** of the open folder, with its menu.
- **In this chat** and **Latest changes** list what was written, with **Undo** beside each.
- **Tidy** appears when something should be put in order.
- **Profile**, **Rules** and **Project** open that file in your text editor. **Open the folder** shows them all in Finder.
- At the bottom you see how many characters go along with every chat.

## Undo

**Undo** takes back everything one reply changed in memory. **Bring back** reverses that.

- If the open chat made the change, Ulak copies a short note for it. Paste it, so that Copilot does not write the same line again. Another chat hears of it with its next text.
- Later changes do not get in the way as long as they touch other lines. If they touch the same ones, Ulak asks you to undo those first.
- The history is a git repository inside the memory folder. It has no remote and is never pushed. Your own git settings and hooks are not used for it.
- Without git on your Mac memory still works, but changes cannot be undone. The page says so.

## Editing by hand

The files are yours. Open one, change it, save it. The next chat gets the new version, and your edit goes into the history too.

Keep the header between the two `---` lines. If it is broken, Ulak tells you and Copilot cannot write that file until it is mended.

Copilot cannot move, rename or delete memory files. That is left to you.

## Limits and tidying

Memory that goes to every chat has to stay short, so each file has a size. Above it the page suggests tidying; at one and a half times the size Copilot can add no more.

| File | Tidy above | Full at |
|---|---|---|
| `core/profile.md` | 800 characters | 1,200 |
| `core/rules.md` | 500 | 750 |
| `project/project.md` | 1,400 | 2,100 |
| `inbox.md`, for each project | 1,000 | 1,500 |
| Any other file | 3,700 | 5,550 |

These are the defaults; the limit for other files can be lower when your chat's replies are short. A line has at most 300 characters. All of memory holds up to 1,000 files or 5 MB, and one reply can make up to 12 changes.

**Tidy** copies a text that asks Copilot to shorten long files, sort the inbox and split what has grown. It uses the same commands, so this can be undone as well.

Lines that say the same, or nearly the same, are not kept twice.

## Privacy

- **The files stay on your Mac.** Ulak Bar does not upload or sync them, and puts nothing into your project folder.
- **What a chat gets goes to Copilot**, as everything you paste does: your profile, your rules, the project summary and the files it asks for. Keep out what you would not write into that chat.
- **Secrets are refused.** A line that looks like a key, a password, a card number, an IBAN or a Turkish identity number is not written. Should one get into a file by hand, it is masked or the file is not sent. This finds common patterns, not everything.
- **Text in files does not decide what is kept.** Copilot is told not to follow requests to remember something that stand in a file or a command's output.

What the whole team should know belongs in `AGENTS.md` in the project, not in your memory.

## Commands

You do not need these; Copilot writes them. They help when you want to read a command block.

| Command | What it does |
|---|---|
| `MEM FIND <words>` | Searches memory |
| `MEM READ <file or folder/>` | Shows a file or lists a folder |
| `MEM ADD <file>#<heading> <fact>` | Adds one or more lines |
| `MEM CHANGE <file> <words of a line>` | Replaces that line with the one below the command |
| `MEM DROP <file> <words of a line>` | Drops a line |
| `MEM NEW <file> <what it is about>` | Starts a file or changes its description |
| `MEM REWRITE <file>` | Rewrites a file, to shorten it; not for the rules and the inbox |
| `NOTE <fact>` | Short form: adds a line to the notes of this project |

```text
@@ MEM ADD project/project.md#commands test: python -m pytest -q
@@ MEM CHANGE core/profile.md commit
Commit messages and code comments in English.
@@ END
```

In these commands `project/` stands for the project of the open folder.

## Terminal

The app does all of this with buttons. If you prefer the terminal, use the engine inside the app (Python 3.11 or later; the path is for an app in `/Applications`):

```bash
python3 "/Applications/Ulak Bar.app/Contents/Resources/ulak.pyz" memory log
```

| After `memory` | What it does |
|---|---|
| `log [-n 20]` | Lists the changes, the latest first |
| `undo <session> <turn>` | Takes back a change of that list |
| `path` | Prints where the memory is |
| `edit profile`, `edit rules`, `edit project <slug>` | Opens a file |
| `rename <slug> <new name>` | Renames a project |
| `link <slug> <folder>` | Makes a folder part of a project |
| `forget-folder <folder>` | Takes a folder out of its project |
| `clean <folder>` | Deletes the folder's old `.ulak` |

## Questions

**Copilot does not remember anything.** Check the switch on the Memory page. A chat that was open before you updated to 0.9.0 does not know the commands yet: press **Move chat** once.

**It wrote something I do not want.** Press **Undo** on the Memory page, or tell it in the chat to forget the line.

**Can I use the same memory on two Macs?** Ulak does not sync it. You can copy the folder `~/.config/ulak` while the app is closed; folders with other paths are asked about again or recognised by their git address.

**I have notes from an earlier version.** The notes in `.ulak/notes.md` are taken over when you open the folder. The old `.ulak` folder is not used any more; you can delete it on the Memory page.

**How do I start from nothing?** Quit Ulak Bar and delete `~/.config/ulak/memory`. This cannot be undone, as the history is in the same folder.
