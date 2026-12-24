<p align="center"><a href="README.tr.md">Türkçe</a> · <b>English</b></p>

<p align="center"><img src="docs/images/hero-en.svg" width="880" alt="Ulak Bar: a pigeon carries letters between a Copilot chat and a folder on your Mac"></p>

<p align="center">
<a href="https://github.com/usanli/ulak-bar/releases/latest"><img src="https://img.shields.io/github/v/release/usanli/ulak-bar" alt="Latest release"></a>
<a href="LICENSE"><img src="https://img.shields.io/github/license/usanli/ulak-bar" alt="License: MIT"></a>
<a href="#install"><img src="https://img.shields.io/badge/macOS-14%2B-blue" alt="Requires macOS 14 or later"></a>
<img src="https://img.shields.io/badge/Apple%20silicon-%2B%20Intel-blue" alt="Apple silicon and Intel">
</p>

**Ulak Bar** lives in your menu bar and turns the Copilot chat in your browser into a coding assistant for a folder on your Mac. Copilot reads your files, changes them and runs commands, and you never leave the chat. The pigeon tells you when to paste.

*Ulak* is Turkish for messenger.

- **No API key, no browser extension.** It works with the chat you already use.
- **One place.** Paste, copy, paste. No terminal, no second window.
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

<p align="center"><img src="docs/images/steps-en.svg" width="880" alt="Four steps: choose a folder, paste and type, copy the reply, paste again"></p>

1. **Choose a folder.** Click the pigeon in the menu bar, then **Choose a folder and start…**. The first text is copied for you.
2. **Paste and type.** When the pigeon says **Paste + type**, paste into a new Copilot chat (<kbd>⌘</kbd><kbd>V</kbd>), write what you want below the pasted text, and send it.
3. **Copy the reply.** When Copilot has finished, press the copy button under its reply. Ulak Bar notices it, does the work in your folder and copies the next text.
4. **Paste again.** When the pigeon turns orange and says **Paste**, paste and send. Repeat 3 and 4 until it turns green.

For the next task, press <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> and start again at step 2.

> [!TIP]
> Try it first on a small folder that is under git, with a task like "Explain what this project does" or "Add a test for calc.py".

### What the pigeon tells you

<p align="center"><img src="docs/images/states-en.svg" width="880" alt="The pigeon's states: resting, working, paste, paste and type, allow, finished, needs a look"></p>

### When it asks for permission

<p align="center"><img src="docs/images/permission-en.png" width="448" alt="The permission panel, with the command and the buttons Deny, Allow for this session and Allow"></p>

A small panel shows exactly what is about to happen. Only a click answers it: pressing Enter in the chat never allows anything.

### Shortcut

| Keys | What they do |
|---|---|
| <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> | After a finished task: prepare the next one. While a text waits: copy it again. |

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
| The pigeon stays orange after you copied | Copy the whole reply with the chat's copy button, not by selecting text. |
| You lost the text to paste | Press <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd>; it is copied again. |
| Yellow with **!** | Click it. The menu says what happened and offers **Go on**. |

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
```

With Homebrew: `brew uninstall --cask ulak-bar`.

## Limitations

- You paste and copy yourself; Ulak Bar does not click in your browser.
- One folder and one task at a time.
- After you open a new chat in the browser, write your task again.

## License

[MIT](LICENSE). Third-party notices are in [NOTICE.md](NOTICE.md).

Ulak Bar is an unofficial tool, not affiliated with or endorsed by Microsoft. Copilot is a trademark of its owner.
