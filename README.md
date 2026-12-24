<p align="center"><a href="README.tr.md">Türkçe</a> · <b>English</b></p>

<p align="center"><img src="docs/images/hero-en.svg" width="880" alt="Ulak Bar: a pigeon carries letters between a Copilot chat and a folder on your Mac"></p>

<p align="center">
<a href="https://github.com/usanli/ulak-bar/releases/latest"><img src="https://img.shields.io/github/v/release/usanli/ulak-bar" alt="Latest release"></a>
<a href="LICENSE"><img src="https://img.shields.io/github/license/usanli/ulak-bar" alt="License: MIT"></a>
<a href="#install"><img src="https://img.shields.io/badge/macOS-14%2B-blue" alt="Requires macOS 14 or later"></a>
<img src="https://img.shields.io/badge/Apple%20silicon-%2B%20Intel-blue" alt="Apple silicon and Intel">
</p>

**Ulak Bar** lives in your menu bar and turns the Copilot chat in your browser into a coding assistant for a folder on your Mac. Copilot reads your files, changes them and runs commands, and you never leave the chat. The pigeon tells you when to paste.

<p align="center"><img src="docs/images/panel-en.png" width="880" alt="The Ulak Bar panel: status, modes, folders and settings"></p>

*Ulak* is Turkish for messenger.

- **No API key, no browser extension.** It works with the chat you already use.
- **One place.** Paste, copy, paste. No terminal, no second window.
- **The chat stays a chat.** Copilot talks in ordinary text and adds one command block only when something has to happen on your Mac.
- **You decide.** Ulak Bar asks before it runs a command that needs your permission or deletes a file.
- **Small and open.** A native app of about 1 MB, with all of its source here.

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

**To update**, run the same command again.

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

### Going on with the chat

**Just keep writing in the same chat.** There is no button to press when a task is finished.

| Situation | Do this |
|---|---|
| Copilot answered in ordinary text | Nothing to copy. Write your question or the next task straight into the chat. |
| The reply has a command block | Copy it, and paste when the pigeon turns orange. |
| You quit the app or restarted the Mac | Pick the same folder in the panel and go on in the same Copilot chat. |
| The chat got very long | **Move to a new chat**: paste the text, which sums up the progress, into a new Copilot chat and write what you want. |
| You start something unrelated | **Start afresh**, then a new Copilot chat. |

### Modes

| Mode | What Copilot can do |
|---|---|
| **Ask** | Only read, and answer. |
| **Plan** | Read and make a plan; change nothing. |
| **Edit** | Change files and run commands; asks for permission when it is needed. |
| **Auto** | The same, without asking you about details. Commands need the same permission. |

If you change the mode in the middle of a chat, a text with the new rules is copied: paste it and write what you want below it.

### Settings

The gear in the panel:

- **Input and output length**: the most characters in a text to Copilot and in Copilot's reply. The **Choose or measure** menu has ready values, and a test that finds the real limit of your chat.
- The length of **command output** and of **one file**.
- Notifications, and opening at login.

> [!TIP]
> Try it first on a small folder that is under git, with a task like "Explain what this project does" or "Add a test for calc.py".

### What the pigeon tells you

<p align="center"><img src="docs/images/states-en.svg" width="880" alt="The pigeon's states: resting, working, paste, paste and type, allow, go on with the chat, needs a look"></p>

### When it asks for permission

<p align="center"><img src="docs/images/permission-en.png" width="448" alt="The permission panel, with the command and the buttons Refuse, Allow this session and Allow"></p>

A small panel shows exactly what is about to happen. You can answer in the menu bar panel too. Only a click answers it: pressing Enter in the chat never allows anything.

### Shortcut

| Keys | What they do |
|---|---|
| <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> | Copy the text to paste again. |

## Security and privacy

- **What you paste goes to the chat.** The texts contain the parts of your files Copilot asks for. Use a chat your organization allows for that code.
- **Ulak Bar itself sends nothing.** It has no account, no telemetry and no server. Its two halves talk over `127.0.0.1` only. A command you allow can use the network, as in a terminal.
- **Your clipboard is left alone.** Copied text is looked at only while a reply is awaited, and used only if it is one.
- **Secrets are masked.** Text that looks like a password or key is replaced before it is copied. This is a safety net, not a guarantee.

## If something is wrong

| You see | Do this |
|---|---|
| No pigeon in the menu bar | The menu bar may be full: quit another menu bar app, or open Ulak Bar again. |
| "Python was not found" | Run `brew install python@3.13`, then start again. |
| You copied a command block and the pigeon did not change | Use the copy button of the block or the reply, not a text selection. |
| Copilot forgot to write a command block | Press <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> and paste the text again; it repeats the rules. |
| Replies are cut off | Make the output length smaller in Settings, or measure it. |
| You lost the text to paste | Press <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd>; it is copied again. |
| Yellow with **!** | Click it. The panel says what happened and offers **Go on**. |

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
```

With Homebrew: `brew uninstall --cask ulak-bar`.

## Limitations

- You paste and copy yourself; Ulak Bar does not click in your browser.
- One folder at a time.
- Ulak Bar does not see what you write in the chat. A move to a new chat takes along the work it did, not your messages.
- With a clipboard manager, your paste may go unnoticed: the pigeon stays orange, and copying still works.

## License

[MIT](LICENSE). Third-party notices are in [NOTICE.md](NOTICE.md).

Ulak Bar is an unofficial tool, not affiliated with or endorsed by Microsoft. Copilot is a trademark of its owner.
