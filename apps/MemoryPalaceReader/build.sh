#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "${1:-}" in
    ''|--build-only|--install-only) ;;
    *) echo "用法：$0 [--build-only | --install-only]" >&2; exit 2 ;;
esac
identity='Memory Palace Local Signing'
keychain="$HOME/Library/Keychains/login.keychain-db"
# Fail before touching the app if the original signing certificate is unavailable.
if ! security find-certificate -c "$identity" -p "$keychain" | cmp -s signing-certificate.pem -; then
    echo "缺少本项目的原签名证书；不会改用临时签名。" >&2
    exit 1
fi
if ! security find-identity -v -p codesigning "$keychain" | grep -Fq "\"$identity\""; then
    echo "登录钥匙串中没有可用的专用代码签名身份。" >&2
    exit 1
fi
build="${BUILD_DIR:-$PWD/build/rust-reader}"
out="$build/记忆宫殿.app/Contents"
# Do not reuse a bundle containing the previous embedded runtime.
if [ -d "$out/Frameworks" ] || [ -e "$out/Resources/reader.py" ]; then
    echo "目标包含旧版运行时；请用独立的 BUILD_DIR 构建。" >&2; exit 1
fi
mkdir -p "$out/MacOS" "$out/Resources" "$out/Helpers"
clang -mmacosx-version-min=15.0 -O2 Handoff.c -o "$out/Helpers/SessionHandoff"
codesign --force --sign "$identity" --keychain "$keychain" "$out/Helpers/SessionHandoff"
module="$(cd "$PWD/../../native/transcript" && pwd)"
crate="$build/transcript-crate"
mkdir -p "$crate"
cp -R "$module/src" "$module/Cargo.toml" "$module/Cargo.lock" "$crate/"
MACOSX_DEPLOYMENT_TARGET=15.0 cargo build --offline --release --manifest-path "$crate/Cargo.toml" --target-dir "$crate/target"
cp "$crate/target/release/snapshot-backend" "$out/Helpers/SnapshotBackend"
codesign --force --sign "$identity" --keychain "$keychain" "$out/Helpers/SnapshotBackend"
swiftc -D NATIVE_TRANSCRIPT -lsqlite3 "$crate/target/release/libreader_native_transcript.a" "$module/SessionIndex.swift" "$module/NativeRead.swift" "$module/NativeScan.swift" -import-objc-header "$module/Native.h" -O -target "$(uname -m)-apple-macos15.0" -parse-as-library Store.swift PalaceTitles.swift SessionSearch.swift Launch.swift Appearance.swift MarkdownPane.swift ProjectDossier.swift Reader.swift -o "$out/MacOS/MemoryPalaceReader"
mkdir -p "$out/Resources/ClientIcons" "$out/Resources/Rendering"
cp ClientIcons/Claude.jpg ClientIcons/ChatGPT.jpg ClientIcons/Claude-mark.png ClientIcons/ChatGPT-mark.png "$out/Resources/ClientIcons/"
cp Rendering/* "$out/Resources/Rendering/"
cp Info.plist "$out/Info.plist"
xcrun actool AppIcons/MemoryPalace.icon --compile "$out/Resources" --platform macosx \
    --minimum-deployment-target 15.0 --target-device mac --app-icon MemoryPalace \
    --output-partial-info-plist "$build/icon-info.plist"
# Keep actool's matching catalogue and fallback ICNS, including its native insets.
rm -f "$out/Resources/A-Doorway.icns" "$out/Resources/MemoryPalace-Night.icns"
/usr/libexec/PlistBuddy -c "Merge '$build/icon-info.plist'" "$out/Info.plist"
codesign --force --sign "$identity" --keychain "$keychain" "$out/.."
codesign --verify --strict "$out/.."
if [ "${1:-}" != --build-only ]; then
    mode=launch
    if [ "${1:-}" = --install-only ]; then mode=install-only; fi
    ./publish.sh "$build/记忆宫殿.app" "$mode"
fi
