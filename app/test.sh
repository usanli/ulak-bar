#!/bin/sh
# Runs the tests. With only the Command Line Tools, Swift does not always find
# the macro plugin of its Testing library, so its folder is named here.
#   ULAK_BAR_TEST_ULAK=~/.local/bin/ulak ./test.sh    also drives a real ulak
set -e
cd "$(dirname "$0")"
# See build.sh for why the cache is elsewhere.
cache="${ULAK_BAR_CACHE:-$HOME/Library/Caches/ulak-bar-build}/test"
plugins="$(xcode-select -p)/usr/lib/swift/host/plugins/testing"
if [ -d "$plugins" ]; then
    exec swift test --scratch-path "$cache" -Xswiftc -plugin-path -Xswiftc "$plugins" "$@"
fi
exec swift test --scratch-path "$cache" "$@"
