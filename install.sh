#!/bin/sh
# Installs Ulak Bar into /Applications, or ~/Applications without admin rights:
#   curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh
# Removes it:
#   curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
set -eu

say() { printf '%s\n' "$*"; }
fail() { printf 'Ulak Bar: %s\n' "$*" >&2; exit 1; }

# Everything runs from main, on the last line, so a cut download runs nothing.
main() {
    from="${ULAK_BAR_FROM:-https://github.com/usanli/ulak-bar/releases/latest/download}"
    if [ -n "${ULAK_BAR_FOLDER:-}" ]; then folder="$ULAK_BAR_FOLDER"
    elif [ -w /Applications ]; then folder=/Applications
    else folder="$HOME/Applications"; fi
    app="$folder/Ulak Bar.app"

    [ "$(uname -s)" = Darwin ] || fail "this is a macOS app."

    if [ "${1:-}" = --uninstall ]; then
        pkill -x UlakBar 2>/dev/null || true
        rm -rf "$app"
        say "Removed $app"
        say "Your projects, and ulak's settings in ~/.config/ulak, were left alone."
        return
    fi

    [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] || fail "macOS 14 or newer is needed."
    if ! has_python; then
        say "Ulak Bar needs Python 3.11 or newer, and this Mac has none."
        say "Install it from https://www.python.org/downloads/ or with:"
        say "    brew install python@3.13"
        fail "then run this command again."
    fi

    work="$(mktemp -d)"
    trap 'rm -rf "$work"' EXIT
    say "Downloading Ulak Bar..."
    curl -fsSL "$from/Ulak-Bar.zip" -o "$work/Ulak-Bar.zip" || fail "the download failed."
    curl -fsSL "$from/Ulak-Bar.zip.sha256" -o "$work/Ulak-Bar.zip.sha256" || fail "the download failed."
    (cd "$work" && shasum -a 256 -c Ulak-Bar.zip.sha256 >/dev/null 2>&1) \
        || fail "the download is damaged; nothing was installed."
    ditto -x -k "$work/Ulak-Bar.zip" "$work/new"
    codesign --verify "$work/new/Ulak Bar.app" || fail "the app is damaged; nothing was installed."

    pkill -x UlakBar 2>/dev/null || true
    mkdir -p "$folder"
    rm -rf "$app"
    mv "$work/new/Ulak Bar.app" "$app"
    say "Installed $app"
    if [ -z "${ULAK_BAR_NO_OPEN:-}" ]; then
        open "$app" && say "Look for the pigeon in your menu bar."
    fi
}

has_python() {
    for name in python3.13 python3.14 python3.12 python3.11 python3.15; do
        for place in "$(command -v "$name" 2>/dev/null || true)" \
            "/opt/homebrew/bin/$name" "/usr/local/bin/$name"; do
            if [ -n "$place" ] && [ -x "$place" ]; then return 0; fi
        done
    done
    return 1
}

main "$@"
