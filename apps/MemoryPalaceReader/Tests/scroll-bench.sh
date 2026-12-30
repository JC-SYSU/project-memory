#!/bin/sh
# Build an isolated UI harness. Open the returned .app; results appear in the adjacent .tsv.
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d "${TMPDIR:-/tmp}/reader-scroll-bench.XXXXXX")
bundle="$work/ScrollBench.app/Contents"
mkdir -p "$bundle/MacOS"
ui=${BENCH_UI_DIR:-$PWD}
sed '/^@main struct PalaceApp/,$d;s/\.onAppear{lib.start()}//' "$ui/Reader.swift" >"$work/BenchWindow.swift"
# Counters exist only in the standalone test executable, never in the reader.
sed -e 's/^            hover=over$/            ScrollProbe.hits+=1;ScrollProbe.paints+=1;hover=over/' \
    -e 's/hoverGate.hit(hoverID,over){hover=\$0}/ScrollProbe.hits+=1;hoverGate.hit(hoverID,over){ScrollProbe.paints+=1;hover=$0}/' \
    -e 's/scrolling=value;update()/ScrollProbe.phases+=1;scrolling=value;update()/' \
    "$ui/Appearance.swift" >"$work/BenchAppearance.swift"
cp Info.plist "$bundle/Info.plist"
/usr/libexec/PlistBuddy -c "Set CFBundleIdentifier local.memorypalace.scrollbench.$(basename "$work" | cut -d. -f2)" "$bundle/Info.plist"
/usr/libexec/PlistBuddy -c 'Set CFBundleExecutable ScrollBench' "$bundle/Info.plist"
/usr/libexec/PlistBuddy -c 'Set CFBundleDisplayName ScrollBench' "$bundle/Info.plist"
if [ -n "${BENCH_MANUAL:-}" ]; then
    /usr/libexec/PlistBuddy -c "Add ScrollBenchManual string $BENCH_MANUAL" "$bundle/Info.plist"
fi
swiftc -D NATIVE_TRANSCRIPT -O -target "$(uname -m)-apple-macos15.0" -lsqlite3 -import-objc-header ../../native/transcript/Native.h \
 "${BUILD_DIR:-$PWD/build/rust-reader}/transcript-crate/target/release/libreader_native_transcript.a" ../../native/transcript/SessionIndex.swift ../../native/transcript/NativeRead.swift ../../native/transcript/NativeScan.swift \
 Store.swift "$work/BenchAppearance.swift" "$ui/ProjectDossier.swift" MarkdownPane.swift Launch.swift "$work/BenchWindow.swift" Tests/ScrollBench.swift -o "$bundle/MacOS/ScrollBench"
codesign --force --sign - "$work/ScrollBench.app"
echo "$work/ScrollBench.app"
