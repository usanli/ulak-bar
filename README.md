<p align="center"><a href="README.tr.md">Türkçe</a> · <b>English</b></p>

<p align="center"><img src="docs/images/hero-en.svg" width="880" alt="Ulak Bar: a pigeon carries letters between a Copilot chat and a folder on your Mac"></p>

<p align="center">
<a href="https://github.com/usanli/ulak-bar/releases/latest"><img src="https://img.shields.io/github/v/release/usanli/ulak-bar" alt="Latest release"></a>
<a href="LICENSE"><img src="https://img.shields.io/github/license/usanli/ulak-bar" alt="License: MIT"></a>
<a href="#install"><img src="https://img.shields.io/badge/macOS-14%2B-blue" alt="Requires macOS 14 or later"></a>
<img src="https://img.shields.io/badge/Apple%20silicon-%2B%20Intel-blue" alt="Apple silicon and Intel">
<a href="#contributing"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen" alt="Pull requests are welcome"></a>
</p>

**Ulak Bar** lives in your menu bar and turns the Copilot chat in your browser into a coding assistant for a folder on your Mac. Copilot reads your files, changes them and runs commands, and you never leave the chat. The pigeon tells you when to paste.

<p align="center"><img src="docs/images/panel-en.png" width="880" alt="The Ulak Bar panel: status, changed files, memory, modes, folders and settings"></p>

*Ulak* is Turkish for messenger.

- **No API key, no browser extension.** It works with the chat you already use.
- **One place.** Paste, copy, paste. No terminal, no second window.
- **The chat stays a chat.** Copilot talks in ordinary text and adds one command block only when something has to happen on your Mac.
- **Nothing happens behind your back.** See every change in green and red, undo it with one click, commit it with another.
- **You decide.** Five modes, from one that asks at every step to **Mad Bird**, which never asks.
- **It remembers.** What you tell Copilot to keep, and where the work stands, is there in the next chat. Notes are plain files on your Mac, and every change can be undone.
- **It reads documents too.** Word, Excel, PowerPoint, PDF and Outlook files reach Copilot as text. The reader is inside the app and works without a network.
- **Open.** A native app with all of its source here. The download is about 32 MB, nearly all of it the document reader.

## Install

You need macOS 14 or later and Python 3.11 or later.

### Install script

First Python, if you don't have it (or get it from [python.org](https://www.python.org/downloads/)):

```sh
brew install python@3.13
```

Then:

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh
```

The [script](install.sh) downloads the latest release, checks its SHA-256, installs it into `/Applications` (or `~/Applications` without admin rights) and opens it. To read it first: `curl -fsSLO https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh`, then `sh install.sh`.

**To update**, click **Update** in the panel. When a new version is out, a line there says so. It is downloaded, its SHA-256 is checked, and the app opens again where you were. Nothing is installed without that click. Running the same command again updates too; versions up to 0.4.0 have no such button and need it once.

### Homebrew

This repository is its own tap, and Homebrew asks you to trust a new tap once:

```sh
brew tap usanli/ulak-bar https://github.com/usanli/ulak-bar
brew trust --cask usanli/ulak-bar/ulak-bar
brew install --cask usanli/ulak-bar/ulak-bar
```

This installs Python too. macOS blocks the first launch, as it does for a [download](#download).

### Download

Get `Ulak-Bar.zip` from the **[latest release](https://github.com/usanli/ulak-bar/releases/latest)**, open it and drag Ulak Bar onto Applications.

> [!IMPORTANT]
> Ulak Bar is **not notarized by Apple**, so macOS blocks the first launch of a copy from Homebrew or the browser. Try to open it once, then choose **System Settings → Privacy & Security → Open Anyway**. The install script doesn't have this step.

<details>
<summary>Build from source</summary>

With the Command Line Tools (`xcode-select --install`) and Python 3.11 or later:

```sh
git clone https://github.com/usanli/ulak-bar.git && cd ulak-bar
./build.sh
open "build/Ulak Bar.app"
```

`./app/test.sh` runs the tests.

</details>

## How to use it

<p align="center"><img src="docs/images/steps-en.svg" width="880" alt="Four steps: choose a folder, paste and type, copy the command block, paste the result"></p>

1. **Choose a folder.** Click the pigeon in the menu bar, then **Choose a folder and start**. The first text is copied for you.
2. **Paste and type.** When the pigeon says **Paste + type**, paste into a new Copilot chat (<kbd>⌘</kbd><kbd>V</kbd>), write what you want at the very end, and send it.
3. **Copy the command block.** When Copilot needs something from your Mac, its reply ends with a code block. Copy the block or the whole reply. Ulak Bar notices it, does the work in your folder and copies the result.
4. **Paste the result.** When the pigeon turns orange and says **Paste**, paste and send. Copilot goes on from there.
5. **Keep writing.** When the pigeon is green, there is nothing to paste. Write your next wish straight to Copilot in the same chat, and go on from step 3.

### An example chat

**You** paste the first text and write at the very end:

> Why do the tests fail? Find out and fix it.

**Copilot** says in ordinary text what it is going to do and adds a command block:

`````text
I'll run the tests first and look at the file they use.

````
@@ REPLY t1
@@ CHECK
@@ READ calc.py
````
`````

**You** copy the block. When the pigeon turns orange, go back to the chat, paste with <kbd>⌘</kbd><kbd>V</kbd> and send; you need not write anything.

**Copilot** sees the result and sends the fix in another block. Copy and paste once more. If that finishes the work and all went well, the pigeon turns green and says **Ready**, and you need not paste either. Copilot tells you in ordinary text what it did:

> `add` subtracted instead of adding. I fixed it, and all three tests pass.

**You** write the next wish straight into the same chat: "Now add multiplication." There is no need to go back to the panel or to copy a new text.

Lines that start with `@@` are Copilot's commands to your Mac. You never have to write them.

The first text is the long one: it explains the commands to Copilot and shows it a map of your folder. After that, texts hold what Copilot asked for and little else, so the chat fills up slowly. If your project has tests, Copilot can run them after a change with one short command.

### What Copilot can ask for

You never write these yourself; you only tell Copilot in your own words what you want. The table shows what it can do with that.

| Command | What it does | You say, for example |
|---|---|---|
| `READ` | Reads a file, some of its lines, or only one function, class or heading by its name. | "Look at the `add` function." |
| `READ` on a document | Reads Word, Excel, PowerPoint, PDF and the like as text. | "Read analysis.docx and build the screen it describes." |
| `FIND`, `TREE` | Searches files, or lists a folder. | "Where is the tax calculated?" |
| `EDIT`, `CREATE`, `REWRITE`, `DELETE` | Changes, makes, rewrites or deletes a file. | "Add an amount field to the form." |
| `RUN` | Runs a command. In a folder under git, Copilot also sees which project files the command changed. It does not run when an edit before it in the same reply failed. | "Install the packages." |
| `CHECK` | Runs the project's tests or checks. If they pass, Copilot gets one line that says how many, otherwise only the errors and the code they point to. | "Make sure the tests pass." |
| `UNDO` | Takes back Copilot's last change, or the last one of a single file. | "That was worse, undo it." |
| `MEM` | Finds, reads and changes its [memory](#memory): adds a line, corrects it or drops it. | "Remember: never touch the `legacy` folder." |
| `NOTE` | The short form: keeps a line in the memory of this project, or forgets one. | "Note what is left for tomorrow." |
| `REPORT` | Gathers what was tried: the changes that stand, what was refused and why, the last errors and the tests that last passed. | "You're going round in circles, get a report." |
| `DONE` | Says that the work is finished. | |

### Documents

Put the document into the project folder and name it in the chat: "Read analysis.docx." Copilot asks for it by itself.

| Kind | Files |
|---|---|
| Word | .docx, .docm, .dotx, .doc, .rtf, .odt |
| Excel | .xlsx, .xlsm, .xltx, .xls |
| PowerPoint | .pptx, .pptm, .ppsx |
| Others | .pdf, .msg (Outlook), .epub, .zip |

- **Long ones come in parts.** Copilot first gets a list of what the document holds, such as its headings, pages or sheets, and its beginning. Then it asks for the part it needs. What it reads at once never exceeds one message of your chat. The same goes for long code files.
- **Nothing leaves your Mac for this.** The document is read by a part of the app that has no network and cannot write files. What Copilot asks for goes into the text you paste, with secrets masked, as with any file.
- **Documents are only read.** Copilot does not change them. Scanned pages, pictures and files that ask for a password cannot be read.

### Memory

Copilot forgets everything when a chat ends. Ulak Bar keeps what matters and gives it to the next one.

**Just say it in the chat:** "Remember that our screens follow the pattern in `OrderForm`", "From now on write commit messages in English", "Forget the line about the screens". Copilot also keeps by itself what you decided and, after a task that changed files, what is done and what is left. It does not ask first; the panel shows each change, and lines about you and your rules stand out.

<p align="center"><img src="docs/images/memory-en.png" width="880" alt="On the left the panel with the line Copilot just kept, on the right the Memory page with an Undo button beside each change"></p>
<p align="center"><sub>Left: the panel shows what Copilot just kept. Right: the Memory page, with <b>Undo</b> beside every change.</sub></p>

| It keeps | Where | Who gets it |
|---|---|---|
| Who you are and how you like to work | `core/profile.md` | Every chat |
| Your rules, such as "never push to main" | `core/rules.md` | Every chat |
| The project: what it is, its commands, where the work stands, decisions | `projects/<name>/` | Chats about that project |
| People, tools and other things that hold in any project | folders such as `people/` and `tools/` | A chat that looks for them |

- **The first time you open a folder, Ulak asks** whether it is a new project, part of one it knows, or should have no memory. Another clone or a git worktree of the same repository is recognised.
- **Undo.** The brain in the panel opens the Memory page: what changed in this chat and lately, with **Undo** beside it. If the open chat made the change, a short note for it is copied, so that Copilot does not write it again.
- **Plain files.** Everything is Markdown in `~/.config/ulak/memory` on your Mac. **Open the folder** takes you there, and you can edit it yourself. Ulak keeps the history in a git repository of its own, which is never pushed.
- **Tidy.** When files get long or lines lie in the wrong place, the page says so. **Tidy** copies a text that lets Copilot put them in order.
- **Switch it off** with the switch at the top of the page. The files stay.

**[The memory guide](docs/memory.md)** explains all of it with examples: the files, what a chat gets, projects, undo, limits and privacy.

What your whole team should know belongs in `AGENTS.md` in the project, not in memory.

> [!NOTE]
> Notes of earlier versions in `.ulak/notes.md` are taken over when you open the folder. The old `.ulak` folder is no longer used; delete it on the Memory page when you like.

### Going on with the chat

**Just keep writing in the same chat.** A finished task does not end the chat: write your next wish to Copilot as you always do. There is no button to press.

| Situation | Do this |
|---|---|
| Copilot answered in ordinary text | Nothing to copy. Write your question or the next task straight into the chat. |
| The reply has a command block | Copy it, and paste when the pigeon turns orange. |
| The pigeon is green and says **Ready** | The work is done and all went well; do not paste. Write your next wish straight into the same chat. |
| You quit the app or restarted the Mac | Pick the same folder in the panel and go on in the same Copilot chat. |
| The chat got very long | **Move chat**: paste the text, which sums up the progress, into a new Copilot chat and write what you want. |
| You start something unrelated | **Start afresh**: paste the text into a new Copilot chat and write your new task. |

### See, undo and commit the changes

When Copilot has changed files, the panel shows a row such as **3 files changed +17 −2**. Click it:

<p align="center"><img src="docs/images/changes-en.png" width="880" alt="The changes window: the files on the left, the diff on the right, the commit message and button below"></p>

| You want to | Do this |
|---|---|
| See what changed | Choose a file on the left. Green lines are new, red ones are gone. A blue dot marks the files of the last step. |
| Undo | **Undo this file**, or **Undo** at the top for the last step or for everything. |
| Undo without leaving the chat | Tell Copilot: "Undo your last change." It uses `UNDO`, and the window shows the result. |
| Take the undo back | **Bring back**, in the bar that appears after an undo. |
| Commit | Tick the files, look at the message and press **Commit** (<kbd>⌘</kbd><kbd>⏎</kbd>). Copilot has usually written the message for you. |

- **After an undo, Copilot has to know.** A short note is copied for you: paste it into the chat and write below it what you want instead.
- **Your own work is safe.** If you changed a file after Copilot did, undo leaves it alone and tells you. Files that already had changes of yours before the chat are not ticked for the commit.
- **A commit stays on your Mac.** Nothing is pushed, and nothing is committed unless you press the button. What you had staged yourself stays staged.
- **Did a check of the project refuse the commit?** **Let Copilot fix it** copies the error for the chat.
- Undo works without git too. The commit needs a folder under git.

> [!NOTE]
> Undo covers the files that Copilot wrote or deleted with its own edits. What a **command** deleted or changed, such as `rm`, cannot be brought back here.

### Modes and permissions

The mode decides what Copilot can do and when it has to ask you. Change it in the panel whenever you like.

| Mode | What it does | When it asks |
|---|---|---|
| **Ask** | Only reads, and answers. | It cannot run commands or change files. |
| **Plan** | Reads and makes a plan. | It cannot run commands or change files. |
| **Edit** | Changes files and runs commands. | For every command except a few safe ones such as `git status`, for deleting a file and for rewriting a long one. |
| **Auto** | The same, without asking you about details. | Only for commands that delete, cannot be undone or use the network: `rm`, `sudo`, `git push`, `gh pr merge`, `kubectl delete`, `git reset`, `curl`, `ssh` and the like. Tests, builds and package installs just run. |
| **Mad Bird** | Works like Auto. | **Never.** It runs every command and deletes files too. |

> [!WARNING]
> In **Mad Bird**, a command that Copilot wrote runs on your Mac before you have seen it. Use it only on a folder that is under git or has a backup.

- Not sure? Start with **Edit**.
- When you change the mode in the middle of a chat, a text with the new rules is copied: paste it and write what you want at the very end. Only between **Auto** and **Mad Bird** this is not needed.
- Your choice is remembered, for the next folder too.

### Settings

The gear in the panel:

- **Input length**: the longest text the chat takes in one message. A longer one is split into parts, and you have to paste more than once.
- **Output length**: the longest reply Copilot can write without being cut off.
- Not sure about either? Leave them as they are, or let **Choose or measure → Measure this chat…** find the real limit of your chat.
- **Limits for outputs and files**: left on, they are set from the input length and there is nothing to choose. Switch it off to give the two numbers yourself:

  | Limit | What it means | Raise it | Lower it |
  |---|---|---|---|
  | **Output of one command** | At most this much of what a command such as a test or a build prints goes to Copilot. Of a longer output the start and the end stay and the middle is left out. Automatic: a fifth of the input. | When Copilot misses the error. | When texts are split into parts. |
  | **One file** | Of a longer file Copilot gets a list of what is in it and asks for the parts it needs. Automatic: three quarters of the input. | When large files take many rounds; keep it below the input length. | When the chat fills up quickly. |

- Notifications, and opening at login.

> [!TIP]
> Try it first on a small folder that is under git, with a task like "Explain what this project does" or "Add a test for calc.py".

### What the pigeon tells you

<p align="center"><img src="docs/images/states-en.svg" width="880" alt="The pigeon's states: resting, working, paste, paste and type, allow, go on with the chat, ready, needs a look"></p>

### When it asks for permission

<p align="center"><img src="docs/images/permission-en.png" width="448" alt="The permission window: the command and the buttons Refuse, Never ask (Mad Bird), Always this one and Allow"></p>

A small window shows exactly what is about to happen. You can answer in the menu bar panel too. Only a click answers it: pressing Enter in the chat never allows anything.

| Button | What happens |
|---|---|
| **Allow** | The command runs once. |
| **Always this one** | The same command is not asked about again in this session. A different one still is. |
| **Never ask (Mad Bird)** | The command runs, and nothing is asked from now on. Choose another mode in the panel to go back. |
| **Refuse** | The command does not run. Copilot learns that you refused and tries another way. |

### Shortcut

| Keys | What they do |
|---|---|
| <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> | Copy the text to paste again. |

## Security and privacy

- **What you paste goes to the chat.** The texts contain the parts of your files Copilot asks for. Use a chat your organization allows for that code.
- **Ulak Bar itself sends nothing about you or your files.** It has no account, no telemetry and no server. Its two halves talk over `127.0.0.1` only. A command you allow can use the network, as in a terminal.
- **It asks GitHub for new versions.** When the app starts, and when you open the panel, at most once an hour, it looks at the page of this repository's latest release. GitHub sees that request as it sees any visit. To switch it off: `defaults write app.ulak.bar updates -bool false`.
- **Your clipboard is left alone.** Copied text is looked at only while a reply is awaited, and used only if it is one.
- **Files outside the folder are out of reach.** Copilot's file changes stay in the folder you chose. Commands have no such limit; that is what the permissions are for.
- **Memory goes to the chat too.** Your profile, your rules and the summary of the project are part of the first text of every chat, other memory files when Copilot asks for them. What belongs to other projects is not shown unless Copilot names that project. Something that looks like a password is not kept.
- **Nothing of Ulak's is put into your project.** Memory, settings, chats and the earlier versions of your files that the undo needs are in `~/.config/ulak` on your Mac. Chats older than 90 days are deleted, and so are all but the last 50 of a folder.
- **Secrets are masked.** Text that looks like a password or key is replaced before it is copied. This is a safety net, not a guarantee.

## Questions

**Which Copilot does it work with?** Any chat you can paste text into and copy a reply from. The app does not touch your browser; it only uses the clipboard.

**Does Copilot get all my files?** No. The first text has a map: the names of the files, what the code files define, such as functions and classes, and the project's instruction file, if there is one. After that go the files Copilot asks to read and the output of commands. When a command fails, the lines its error points to go along.

**How do I undo what Copilot did?** Click **files changed** in the panel, then **Undo**. See [above](#see-undo-and-commit-the-changes) for what it covers. Only git or a backup helps against a command that deleted something, which is why we suggest a folder under git.

**Can I work on two folders at once?** No, but you can switch folders in the panel. Each one remembers its own chat. When Copilot has made a git worktree, choose that folder in the panel: it has a chat of its own and shares the memory of the project.

**What do I do while the pigeon is green?** Go on with the chat, and copy a command block when Copilot writes one.

**The work is done, but the pigeon still says Paste. Why?** A command failed, Copilot wanted to see an output, or it forgot to say that it was done. Paste and send; Copilot sees how it went and answers.

## If something is wrong

| You see | Do this |
|---|---|
| No pigeon in the menu bar | The menu bar may be full: quit another menu bar app, or open Ulak Bar again. |
| A pigeon in the room | Close the window. |
| "Python was not found" | Run `brew install python@3.13`, then start again. |
| You copied a command block and the pigeon did not change | Use the copy button of the block or the reply, not a text selection. |
| Copilot forgot to write a command block | Press <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> and paste the text again; it names the commands. |
| It asks for permission too often | Choose **Auto** or **Mad Bird**. |
| Replies are cut off | Make the output length smaller in Settings, or measure it. |
| You lost the text to paste | Press <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd>; it is copied again. |
| Undo left a file as it is | It changed after Copilot, by you or by a command such as a formatter. Open the file in the window and choose **Undo this file**, then **Undo anyway**. |
| "could not be installed" after **Update** | Run the [install command](#install-script) again. |
| A document "cannot be read" | The reason is in the result: a password, damage, or a kind that is not supported. Save it again without a password, or as .docx or .pdf. |
| No update line in the panel | Quit Ulak Bar and open it again; it looks for a new version at the start. |
| Yellow with **!** | Click it. The panel says what happened and offers **Go on**. |

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
```

With Homebrew: `brew uninstall --cask ulak-bar`.

Your memory and settings stay in `~/.config/ulak`; delete that folder if you don't want them any more.

## Limitations

- You paste and copy yourself; Ulak Bar does not click in your browser.
- One folder at a time.
- Documents are read, not changed, and text in pictures and scans is not seen.
- Undo does not cover what commands did, and a commit made in the window is undone with git.
- Ulak Bar does not see what you write in the chat. A move to a new chat takes along the work it did, not your messages.
- With a clipboard manager, your paste may go unnoticed: the pigeon stays orange, and copying still works.

## Contributing

Ulak Bar gets better with the people who use it. **Please don't hesitate to open an issue or a pull request**, in English or Turkish. No question is too small, and nothing has to be perfect.

| You want to | Do this |
|---|---|
| Report a problem | [Open an issue](https://github.com/usanli/ulak-bar/issues/new). "It got stuck here" is enough to start with. |
| Suggest an idea or ask something | [Open an issue](https://github.com/usanli/ulak-bar/issues/new) too. Half an idea is welcome. |
| Fix a typo or a sentence | Edit the file on GitHub with the pencil button and send the pull request, no issue needed. |
| Change the code | Send a pull request. For something large, open an issue first, so that no work is wasted. An unfinished one is fine: open it as a draft and ask. |

For a problem, these help if you have them: what you did, what the pigeon said, a screenshot, and your macOS and Ulak Bar versions.

> [!IMPORTANT]
> Issues and pull requests are public. Leave out passwords, company code, internal names and private chats.

To try a change on your Mac:

```sh
git clone https://github.com/usanli/ulak-bar.git && cd ulak-bar
./build.sh && open "build/Ulak Bar.app"
./app/test.sh
(cd engine && python3.13 -m unittest discover -s tests -t .)
```

- `app/` is the menu bar app, in Swift.
- `engine/` is the part that reads files and runs commands, in Python without other packages; its `documents/` folder reads documents, with the packages listed there.
- The words of the app are in both languages, side by side in the code. If you know only one, write that one; the other can be added later.

## License

[MIT](LICENSE). Third-party notices are in [NOTICE.md](NOTICE.md).

Ulak Bar is an unofficial tool, not affiliated with or endorsed by Microsoft. Copilot is a trademark of its owner.
