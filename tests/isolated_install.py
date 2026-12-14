"""Run on a disposable user profile. No account, prompt or cloud model required."""

from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile

repo = Path(__file__).resolve().parents[1]


def run(home, *args, expected=(0,)):
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        PYTHONUTF8="1",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
    )
    for key in list(env):
        if key.startswith(
            ("CODEX_", "ANTHROPIC_", "OPENAI_", "PROJECT_MEMORY_")
        ) or key in ("CLAUDE_CONFIG_DIR", "PYTHONPATH", "MEMORY_SNAPSHOT_BACKEND"):
            env.pop(key)
    for name, default in [("CARGO_HOME", ".cargo"), ("RUSTUP_HOME", ".rustup")]:
        env.setdefault(name, str(Path.home() / default))
    result = subprocess.run(
        [sys.executable, "-B", "scripts/install.py", *args],
        env=env,
        cwd=repo,
        timeout=1800,
    )
    if result.returncode not in expected:
        raise RuntimeError(f"Unexpected status {result.returncode} for {args}")


def check(home):
    flags = ("--client", "both")
    run(home, *flags)
    assert not any(home.iterdir())
    run(home, *flags, "--apply")
    base = home / ".memory-palace-runtime"
    installed = base / "installed.json"
    first = installed.read_bytes()
    release = base / json.loads(first)["release"]
    assert (home / ".codex/memory-palace").samefile(release)
    assert (home / ".claude/memory-palace").samefile(release)
    assert (home / ".claude/skills/session-snapshot-compact").is_symlink()
    assert (release / "apps").exists() == (sys.platform == "darwin")
    if os.name == "nt":
        run(home, "--check-access")
        assert installed.read_bytes() == first
        assert (base / "data/reader").is_dir()
        assert (base / "data/exports").is_dir()
        assert not (base / "data/reader/snapshot-v1.sqlite").exists()
        assert not list((base / "data/exports").iterdir())
    run(home, *flags, "--apply")
    assert installed.read_bytes() == first
    run(home, "--check", expected=(2,))
    run(home, "--activate-codex", expected=(1,))
    assert not json.loads(installed.read_bytes())["activated"]
    run(home, "--rollback")
    assert not installed.exists()
    assert not os.path.lexists(home / ".codex/memory-palace")
    assert not os.path.lexists(home / ".claude/memory-palace")
    assert release.is_dir()
    print(
        "Isolated install, re-apply, pending checks, activation refusal and rollback passed."
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="mp-") as temp:
        home = Path(temp).resolve() / "甲 B"
        home.mkdir()
        check(home)
