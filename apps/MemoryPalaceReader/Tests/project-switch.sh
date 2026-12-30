#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
build=${BUILD_DIR:-"$PWD/build/rust-reader"}
temp=$(mktemp -d "${TMPDIR:-/tmp}/reader-switch.XXXXXX")
build_test(){
    testfile=$1; binary=$2; shift 2
    swiftc -target "$(uname -m)-apple-macos15.0" -O -D NATIVE_TRANSCRIPT "$@" -lsqlite3 -import-objc-header ../../native/transcript/Native.h \
      "$build/transcript-crate/target/release/libreader_native_transcript.a" Store.swift ../../native/transcript/SessionIndex.swift \
      ../../native/transcript/NativeRead.swift ../../native/transcript/NativeScan.swift "$testfile" -o "$temp/$binary"
}
build_test Tests/LibraryIndexTests.swift index-check
"$temp/index-check"
build_test Tests/ProjectSwitchBench.swift rust
build_test Tests/ProjectSwitchBench.swift swift -D SWITCH_REFERENCE
build_test Tests/ProjectSwitchBench.swift cache -D SWITCH_REFERENCE -D SWITCH_CACHE
python3 - "$temp" <<'PY'
import itertools, statistics, subprocess, sys
from pathlib import Path
d=Path(sys.argv[1]); modes=("swift","cache","rust")
for size in (10000,50000):
    samples={}
    for order in itertools.permutations(modes):
        for mode in order:
            out=subprocess.check_output([d/mode,str(size)],text=True,timeout=90)
            for line in out.splitlines():
                phase,choose,grouped=line.split()
                samples.setdefault((mode,phase),[]).append((int(choose),int(grouped)))
    for phase in ("first","revisit","updated"):
        for mode in modes:
            rows=samples[mode,phase]
            print(size,phase,mode,len(rows),*(f"{statistics.median(col)/1e6:.4f}" for col in zip(*rows)),flush=True)
PY
