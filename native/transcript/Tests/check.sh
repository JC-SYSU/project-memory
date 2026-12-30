#!/bin/sh
set -eu
d=$(cd "$(dirname "$0")/../../.." && pwd)
build=${BUILD_DIR:-"$d/apps/MemoryPalaceReader/build/rust-reader"}
release="$build/记忆宫殿.app"
codesign --verify --strict "$release"
for binary in "$release/Contents/MacOS/MemoryPalaceReader" "$release/Contents/Helpers/SessionHandoff" "$release/Contents/Helpers/SnapshotBackend"; do
    if otool -L "$binary" | grep -iq python || nm -u "$binary" | grep -Eq ' _(_?Py[A-Z_]|reader_run|reader_initialize)'; then
        echo "发布包仍依赖 Python: $binary" >&2; exit 1
    fi
done
if [ -n "$(find "$release" \( -name '*.py' -o -name '*.pyc' -o -name 'stdlib.zip' -o -iname '*python*' \) -print -quit)" ]; then
    echo "发布包混入 Python 资源" >&2; exit 1
fi
echo "OK: 签名有效，发布包无 Python 依赖与资源"
