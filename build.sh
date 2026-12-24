#!/bin/sh
# Builds "build/Ulak Bar.app" for Apple silicon and Intel Macs, and the two
# files of a release: build/Ulak-Bar.zip and its SHA-256.
# --release also writes the version and the checksum into Casks/ulak-bar.rb.
# Needs the Command Line Tools (xcode-select --install) and Python 3.11 or newer.
set -eu
cd "$(dirname "$0")"

python=""
for name in python3.13 python3.14 python3.12 python3.11 python3.15; do
    if command -v "$name" >/dev/null 2>&1; then python="$name"; break; fi
done
if [ -z "$python" ]; then
    echo "Python 3.11 or newer is needed" >&2
    exit 1
fi

cache="${ULAK_BAR_CACHE:-$HOME/Library/Caches/ulak-bar-build}/public"
app="build/Ulak Bar.app"
build() {
    swift build -c release --package-path app --scratch-path "$cache" \
        --product UlakBar --arch arm64 --arch x86_64 "$@"
}
build
rm -rf build
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$(build --show-bin-path)/UlakBar" "$app/Contents/MacOS/UlakBar"
cp app/Info.plist "$app/Contents/Info.plist"
cp app/AppIcon.icns LICENSE NOTICE.md "$app/Contents/Resources/"
"$python" engine/build.py "$app/Contents/Resources/ulak.pyz"
codesign --force --sign - "$app"
ditto -c -k --norsrc --keepParent "$app" build/Ulak-Bar.zip
(cd build && shasum -a 256 Ulak-Bar.zip > Ulak-Bar.zip.sha256)
if [ "${1:-}" = --release ]; then
    version="$(plutil -extract CFBundleShortVersionString raw app/Info.plist)"
    sum="$(cut -d' ' -f1 build/Ulak-Bar.zip.sha256)"
    sed -i '' -e "s/^  version .*/  version \"$version\"/" -e "s/^  sha256 .*/  sha256 \"$sum\"/" Casks/ulak-bar.rb
fi
echo "built: $app"
