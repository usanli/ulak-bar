#!/bin/sh
# Runs the app's tests, some of them with the engine of this repository.
# ULAK_BAR_TEST_ULAK=/path/to/launcher takes another engine.
# With only the Command Line Tools, Swift does not always find the macro
# plugin of its Testing library, so its folder is named here.
set -e
cd "$(dirname "$0")"
# See build.sh for why the cache is elsewhere.
cache="${ULAK_BAR_CACHE:-$HOME/Library/Caches/ulak-bar-build}/test"
if [ -z "${ULAK_BAR_TEST_ULAK:-}" ]; then
    for name in python3.13 python3.14 python3.12 python3.11 python3.15; do
        python="$(command -v "$name" || true)"
        if [ -n "$python" ]; then break; fi
    done
    if [ -z "$python" ]; then
        echo "Python 3.11 or newer is needed" >&2
        exit 1
    fi
    mkdir -p "$cache"
    ULAK_BAR_TEST_ULAK="$cache/engine"
    printf '#!/bin/sh\nPYTHONPATH="%s" PYTHONDONTWRITEBYTECODE=1 exec "%s" -m ulak\n' \
        "$(cd ../engine && pwd)" "$python" > "$ULAK_BAR_TEST_ULAK"
    chmod +x "$ULAK_BAR_TEST_ULAK"
    export ULAK_BAR_TEST_ULAK
fi
plugins="$(xcode-select -p)/usr/lib/swift/host/plugins/testing"
if [ -d "$plugins" ]; then
    exec swift test --scratch-path "$cache" -Xswiftc -plugin-path -Xswiftc "$plugins" "$@"
fi
exec swift test --scratch-path "$cache" "$@"
