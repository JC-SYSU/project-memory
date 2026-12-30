#!/bin/sh
set -eu
source=$1
dest='/Applications/记忆宫殿.app'
mode=${2:-launch}
id='local.memorypalace.reader'
req='identifier "local.memorypalace.reader" and certificate leaf[subject.CN] = "Memory Palace Local Signing"'
verify() { /usr/bin/codesign --verify --strict --deep -R="$req" "$1"; }
verify "$source"
if [ -L "$dest" ]; then echo "不覆盖符号链接：$dest" >&2; exit 1; fi
if [ -e "$dest" ]; then verify "$dest"; fi
stage=$(mktemp -d '/Applications/.memorypalace-reader.XXXXXX')
# This directory contains only our staged bundle (after a swap: the verified prior release).
trap 'rm -rf "$stage"' EXIT
next="$stage/记忆宫殿.app"
/usr/bin/ditto "$source" "$next"
# ditto preserves the incremental build directory timestamp across icon changes.
touch "$next"
verify "$next"
/usr/bin/swift - "$source" "$next" "$dest" "$mode" "$id" <<'SWIFT'
import AppKit
import Darwin
let a=CommandLine.arguments, src=a[1], next=a[2], dst=a[3]
func fail(_ message:String)->Never{FileHandle.standardError.write(Data((message+"\n").utf8));exit(1)}
for app in NSRunningApplication.runningApplications(withBundleIdentifier:a[5]) {
    if a[4]=="install-only" {
        if app.bundleURL?.path==dst{fail("请先正常退出已安装的阅读器。")}
        continue
    }
    guard [src,dst].contains(app.bundleURL?.path ?? "") else{fail("有其他位置的阅读器正在运行；请先正常退出。")}
    guard app.terminate() else{fail("阅读器未同意正常退出。")}
    let deadline=Date(timeIntervalSinceNow:10)
    while !app.isTerminated && Date()<deadline { RunLoop.current.run(until:Date(timeIntervalSinceNow:0.05)) }
    guard app.isTerminated else{fail("阅读器仍在运行，未替换安装。")}
}
let flags=FileManager.default.fileExists(atPath:dst) ? RENAME_SWAP:RENAME_EXCL
guard renamex_np(next,dst,UInt32(flags))==0 else{fail("发布失败："+String(cString:strerror(errno)))}
SWIFT
verify "$dest"
# Register only the installed path, after the atomic swap.
"/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister" -f "$dest"
# Even without arguments, open forwards its caller's environment to a new app.
# Start with the GUI session's defaults so a Codex shell cannot taint child terminals.
if [ "$mode" = launch ]; then /usr/bin/env -i /usr/bin/open "$dest"; fi
