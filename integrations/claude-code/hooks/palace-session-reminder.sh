#!/bin/zsh
# SessionStart（memory-palace）：仅当当前项目存在记忆宫殿库时注入一句召回提醒。
# 每会话一次，非每轮；无库项目与 resume 会话零输出。
# 库路径与 rust-rewrite/src/memory_palace/project_paths.py 绑定逻辑一致：
#   $cwd/.memory-palace/memory-palace.sqlite3
emulate -L zsh
input=$(cat)
source=$(printf '%s' "$input" | /usr/bin/python3 -c 'import json,sys
try:
    print(json.load(sys.stdin).get("source", ""))
except Exception:
    pass')
[ "$source" = "resume" ] && exit 0
dir="${CLAUDE_PROJECT_DIR:-}"
if [ -z "$dir" ]; then
  dir=$(printf '%s' "$input" | /usr/bin/python3 -c 'import json,sys
try:
    print(json.load(sys.stdin).get("cwd", ""))
except Exception:
    pass')
fi
case "$dir" in
  /*) ;;
  *) exit 0 ;;
esac
[ -f "$dir/.memory-palace/memory-palace.sqlite3" ] || exit 0
# 分支只由 MCP 进程选择。提醒与 Codex 共用，不从当前项目加载代码。
reminder="${HOME}/.codex/project-memory/rust-rewrite/src/memory_palace/recall_common.py"
[ -r "$reminder" ] || exit 0
/usr/bin/python3 -I -B "$reminder" || exit 0
