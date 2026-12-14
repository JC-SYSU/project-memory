#!/bin/sh
set -eu
cd "$(dirname "$0")"
# Build a local copy only. The default ad hoc signature does not assert a publisher.
identity="${MEMORY_PALACE_SIGN_IDENTITY:--}"
build="${BUILD_DIR:-$PWD/build/rust-reader}"
out="$build/记忆宫殿.app/Contents"
# Do not reuse a bundle containing the previous embedded runtime.
if [ -d "$out/Frameworks" ] || [ -e "$out/Resources/reader.py" ]; then
    echo "目标包含旧版运行时；请用独立的 BUILD_DIR 构建。" >&2; exit 1
fi
mkdir -p "$out/MacOS" "$out/Resources" "$out/Helpers"
clang -mmacosx-version-min=15.0 -O2 Handoff.c -o "$out/Helpers/SessionHandoff"
codesign --force --sign "$identity" "$out/Helpers/SessionHandoff"
module="$PWD/NativeTranscript"
crate="$PWD/../../native/transcript"
MACOSX_DEPLOYMENT_TARGET=15.0 cargo build --locked --release --manifest-path "$crate/Cargo.toml" --target-dir "$build/target"
cp "$build/target/release/snapshot-backend" "$out/Helpers/SnapshotBackend"
codesign --force --sign "$identity" "$out/Helpers/SnapshotBackend"
swiftc -D NATIVE_TRANSCRIPT -lsqlite3 "$build/target/release/libreader_native_transcript.a" "$module/SessionIndex.swift" "$module/NativeRead.swift" "$module/NativeScan.swift" "$module/NativeMemory.swift" -import-objc-header "$module/Native.h" -O -target "$(uname -m)-apple-macos15.0" -parse-as-library Store.swift Memory.swift PalaceTitles.swift SessionSearch.swift Launch.swift Appearance.swift MarkdownPane.swift ProjectDossier.swift Reader.swift -o "$out/MacOS/MemoryPalaceReader"
mkdir -p "$out/Resources/Rendering"
cp Rendering/* "$out/Resources/Rendering/"
cp Info.plist "$out/Info.plist"
xcrun actool AppIcons/MemoryPalace.icon --compile "$out/Resources" --platform macosx \
    --minimum-deployment-target 15.0 --target-device mac --app-icon MemoryPalace \
    --output-partial-info-plist "$build/icon-info.plist"
# Keep actool's matching catalogue and fallback ICNS, including its native insets.

/usr/libexec/PlistBuddy -c "Merge '$build/icon-info.plist'" "$out/Info.plist"
codesign --force --sign "$identity" "$out/.."
codesign --verify --strict "$out/.."
