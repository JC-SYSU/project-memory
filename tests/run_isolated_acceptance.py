#!/usr/bin/env python3
"""One-command isolated acceptance for the snapshot-recall Memory Palace.

Rebuilds the NativeTranscript release binaries from the current sources, runs
its Rust unit tests, then runs all tests in tests/ (including
test_isolated_acceptance.py) against a fresh temporary HOME, a repo
snapshot-backend binary, and temporary export/TMP directories. Never reads or
writes real project memory, real client config, or the network.

Usage:
    python3 -B tests/run_isolated_acceptance.py
    python3 -B tests/run_isolated_acceptance.py -v
    python3 -B tests/run_isolated_acceptance.py --only tests/test_isolated_acceptance.py
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native/transcript"
BINARY = NATIVE / "target/release/snapshot-backend"


def _cargo() -> str | None:
    found = shutil.which("cargo")
    if found:
        return found
    fallback = Path.home() / ".cargo/bin/cargo"
    return str(fallback) if fallback.is_file() else None


def _step(title: str, command: list[str]) -> int:
    print(f"== {title}")
    print("   " + " ".join(command))
    result = subprocess.run(command, cwd=str(ROOT))
    if result.returncode != 0:
        print(f"ERROR: {title} failed with exit code {result.returncode}", file=sys.stderr)
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--only", nargs="+", metavar="TEST_MODULE",
                        help="run only these test modules instead of discovering tests/")
    args = parser.parse_args()

    cargo = _cargo()
    if cargo is None:
        print("ERROR: cargo not found; cannot rebuild the snapshot backend", file=sys.stderr)
        return 2
    manifest = str(NATIVE / "Cargo.toml")
    if _step("build NativeTranscript (release)", [cargo, "build", "--release",
                                                   "--manifest-path", manifest]) != 0:
        return 2
    if _step("test NativeTranscript (release)", [cargo, "test", "--release",
                                                 "--manifest-path", manifest]) != 0:
        return 2
    if not BINARY.is_file():
        print(f"ERROR: snapshot-backend not found after build: {BINARY}", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="mp-isolated-acceptance-") as home:
        temp = Path(home)
        tmpdir = temp / "tmp"
        exports = temp / "exports"
        tmpdir.mkdir()
        env = os.environ.copy()
        # The temporary HOME hides the rustup toolchain; keep the real toolchain homes.
        for name, default in (("RUSTUP_HOME", Path.home() / ".rustup"), ("CARGO_HOME", Path.home() / ".cargo")):
            if name not in env and default.is_dir():
                env[name] = str(default)
        env.update({
            "HOME": home,
            "TMPDIR": str(tmpdir),
            "MEMORY_SNAPSHOT_BACKEND": str(BINARY),
            "MEMORY_PALACE_EXPORT_DIR": str(exports),
            "MEMORY_PALACE_DIAG_DIR": str(temp / "diag-logs"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(ROOT / "src"),
        })
        for name in ("MEMORY_RECALL_BRANCH",):
            env.pop(name, None)
        command = [sys.executable, "-B", "-m", "unittest"]
        if args.only:
            if args.verbose:
                command.append("-v")
            command.extend(Path(name).stem.replace("-", "_") if name.endswith(".py") else name
                           for name in args.only)
            cwd = str(ROOT / "tests")
        else:
            command.extend(["discover", "-s", str(ROOT / "tests"), "-t", str(ROOT / "tests"),
                            "-p", "test_*.py"])
            if args.verbose:
                command.append("-v")
            cwd = str(ROOT)
        print(f"isolated HOME: {home}")
        print("command: " + " ".join(command))
        result = subprocess.run(command, cwd=cwd, env=env)
        return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
