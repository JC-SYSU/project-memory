"""Map existing Codex line cursors onto thread-global ordinals.

Codex paginated rollouts start a new file at line 1 while their ``ordinal``
continues from the thread.  The old line cursor therefore becomes meaningless
across segments.  This tool resolves each session's last committed capture,
takes the highest record ordinal at or before ``consumed_through_line``, and
switches that session to ordinal mode.

Read-only by default.  ``--apply`` adds the additive schema columns, writes the
mapped cursors, and (optionally) backfills ``evidence.source_ordinal``.
Sessions whose capture has no ordinals stay in line mode and are reported.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from typing import Any

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from memory_palace.worker_orchestrator import initialize_worker_database  # noqa: E402

_CC_PREFIX = "claude-code-v1:"
_CHATGPT_PREFIX = "chatgpt-web-"
_ORDINAL_MODE = "ordinal"
_LINE_MODE = "line"


def _window_job_id(window_run_id: str) -> str | None:
    try:
        value = json.loads(window_run_id)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(value, list) or len(value) < 2:
        return None
    job_id = value[1]
    return job_id if isinstance(job_id, str) else None


def _capture_max_ordinal(
    path: str, through_line: int
) -> tuple[int | None, bool]:
    """Return (max ordinal at/before the line, whether any ordinal exists)."""
    max_ordinal: int | None = None
    has_ordinal = False
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line_no, line in enumerate(handle, start=1):
                if line_no > through_line:
                    break
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                ordinal = record.get("ordinal")
                if not isinstance(ordinal, int) or isinstance(ordinal, bool):
                    continue
                has_ordinal = True
                if line_no <= through_line:
                    max_ordinal = ordinal if max_ordinal is None else max(max_ordinal, ordinal)
    except OSError:
        return None, False
    return max_ordinal, has_ordinal


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _read_cursor_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cursor_columns = _columns(conn, "session_cursor")
    if {"consumed_through_ordinal", "cursor_mode"}.issubset(cursor_columns):
        rows = conn.execute(
            "SELECT source_session_id, consumed_through_line,"
            " consumed_through_ordinal, cursor_mode, window_run_id"
            " FROM session_cursor"
        ).fetchall()
        return [
            {
                "source_session_id": row[0],
                "line": int(row[1]),
                "ordinal": row[2],
                "mode": row[3] or _LINE_MODE,
                "window_run_id": row[4],
            }
            for row in rows
        ]
    rows = conn.execute(
        "SELECT source_session_id, consumed_through_line, window_run_id"
        " FROM session_cursor"
    ).fetchall()
    return [
        {
            "source_session_id": row[0],
            "line": int(row[1]),
            "ordinal": None,
            "mode": _LINE_MODE,
            "window_run_id": row[2],
        }
        for row in rows
    ]


def migrate_state_dir(
    state_dir: str,
    *,
    apply: bool = False,
    backfill_evidence: bool = False,
) -> dict[str, Any]:
    state_dir = os.path.abspath(state_dir)
    database_path = os.path.join(state_dir, "memory-palace.sqlite3")
    if not os.path.lexists(database_path):
        return {"status": "error", "error": "database_missing", "state_dir": state_dir}

    if apply:
        initialize_worker_database(database_path)

    conn = sqlite3.connect(database_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        cursor_rows = _read_cursor_rows(conn)
        captures: dict[str, str | None] = {}
        for job_id, capture_path in conn.execute(
            "SELECT job_id, capture_path FROM extraction_jobs"
        ):
            captures[job_id] = capture_path

        mapped: list[dict[str, Any]] = []
        unmapped: list[dict[str, Any]] = []
        for row in cursor_rows:
            source_session_id = row["source_session_id"]
            if row["mode"] == _ORDINAL_MODE:
                continue
            if source_session_id.startswith((_CC_PREFIX, _CHATGPT_PREFIX)):
                continue
            job_id = _window_job_id(row["window_run_id"])
            capture_path = captures.get(job_id) if job_id else None
            if capture_path is None:
                unmapped.append(
                    {"source_session_id": source_session_id, "reason": "capture_missing"}
                )
                continue
            max_ordinal, has_ordinal = _capture_max_ordinal(
                capture_path, row["line"]
            )
            if not has_ordinal:
                unmapped.append(
                    {"source_session_id": source_session_id, "reason": "no_ordinals"}
                )
                continue
            mapped.append(
                {
                    "source_session_id": source_session_id,
                    "line": row["line"],
                    "ordinal": max_ordinal or 0,
                    "capture_path": capture_path,
                }
            )

        evidence_updated = 0
        if apply:
            line_cache: dict[str, dict[int, int]] = {}

            def ordinal_at(capture_path: str, line_no: int) -> int | None:
                if capture_path not in line_cache:
                    mapping: dict[int, int] = {}
                    try:
                        with open(capture_path, "r", encoding="utf-8", errors="replace") as handle:
                            for current_line, line in enumerate(handle, start=1):
                                try:
                                    record = json.loads(line)
                                except json.JSONDecodeError:
                                    continue
                                ordinal = record.get("ordinal") if isinstance(record, dict) else None
                                if isinstance(ordinal, int) and not isinstance(ordinal, bool):
                                    mapping[current_line] = ordinal
                    except OSError:
                        mapping = {}
                    line_cache[capture_path] = mapping
                return line_cache[capture_path].get(line_no)

            conn.execute("BEGIN IMMEDIATE")
            for item in mapped:
                conn.execute(
                    "UPDATE session_cursor"
                    " SET consumed_through_ordinal = ?, cursor_mode = ?"
                    " WHERE source_session_id = ?",
                    (item["ordinal"], _ORDINAL_MODE, item["source_session_id"]),
                )
            if backfill_evidence and "source_ordinal" in _columns(conn, "evidence"):
                for evidence_id, source_line, window_run_id in conn.execute(
                    "SELECT e.evidence_id, e.source_line, r.window_run_id"
                    " FROM evidence e JOIN records r ON r.record_id = e.record_id"
                    " WHERE e.source_ordinal IS NULL"
                ):
                    job_id = _window_job_id(window_run_id)
                    capture_path = captures.get(job_id) if job_id else None
                    if capture_path is None:
                        continue
                    ordinal = ordinal_at(capture_path, source_line)
                    if ordinal is None:
                        continue
                    conn.execute(
                        "UPDATE evidence SET source_ordinal = ? WHERE evidence_id = ?",
                        (ordinal, evidence_id),
                    )
                    evidence_updated += 1
            conn.execute("COMMIT")
    except Exception:
        if apply:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()

    return {
        "status": "applied" if apply else "dry_run",
        "state_dir": state_dir,
        "mapped_sessions": len(mapped),
        "unmapped_sessions": len(unmapped),
        "evidence_updated": evidence_updated if apply and backfill_evidence else 0,
        "mapped": mapped,
        "unmapped": unmapped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backfill-evidence", action="store_true")
    args = parser.parse_args(argv)
    report = migrate_state_dir(
        args.state_dir,
        apply=args.apply,
        backfill_evidence=args.backfill_evidence,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("status") != "error" else 2


if __name__ == "__main__":
    raise SystemExit(main())
