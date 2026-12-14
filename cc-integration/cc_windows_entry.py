"""Native Python entry points for the Windows Claude Code registration."""
import json
import os
from pathlib import Path
import runpy
import sys

REMINDER = "本项目配有记忆宫殿库（.memory-palace/）。问题涉及过往裁决、约束、偏好或实验结果时，先调用 memory_recall（恰好四组同方向关键词）。"


def main(mode):
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if mode == "mcp":
        if project:
            os.chdir(project)
        src = Path(__file__).resolve().parents[1] / "src"
        sys.path.insert(0, str(src))
        sys.argv = [str(src / "memory_palace_recall_mcp_server.py")]
        runpy.run_path(sys.argv[0], run_name="__main__")
    elif mode == "reminder":
        try:
            event = json.load(sys.stdin.buffer)
        except (ValueError, UnicodeError):
            return
        if not isinstance(event, dict) or event.get("source") == "resume":
            return
        cwd = project or event.get("cwd")
        if isinstance(cwd, str) and Path(cwd).is_absolute() and (Path(cwd) / ".memory-palace/memory-palace.sqlite3").is_file():
            sys.stdout.buffer.write((REMINDER + "\n").encode("utf-8"))
    else:
        raise SystemExit("Expected mcp or reminder")


if __name__ == "__main__":
    main(sys.argv[1])
