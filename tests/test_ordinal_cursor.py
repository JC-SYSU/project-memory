"""Thread-global ordinal cursor for paginated Codex rollouts."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from memory_palace.codex_normalizer import normalize_capture  # noqa: E402
from memory_palace.contracts import NormalizedMessage, Window  # noqa: E402
from memory_palace.job_queue import enqueue_job  # noqa: E402
from memory_palace.preparation import prepare_codex_capture  # noqa: E402
from memory_palace.window_commit import commit_window_result  # noqa: E402
from memory_palace.extraction_core import RuntimeConfig  # noqa: E402
from memory_palace.worker_orchestrator import (  # noqa: E402
    _capture_cursor_mode,
    _read_cursor,
    initialize_worker_database,
    run_once,
)
import memory_palace.worker_orchestrator as worker  # noqa: E402
from tools.migrate_ordinal_cursors import migrate_state_dir  # noqa: E402


def _write_capture(path: str, ordinals: list[int]) -> None:
    records = [
        {
            "timestamp": "2026-12-10T00:00:00Z",
            "type": "session_meta",
            "payload": {"id": "thread-1", "cwd": "/tmp/project"},
        }
    ]
    for ordinal in ordinals:
        records.append(
            {
                "timestamp": f"2026-12-10T00:00:{ordinal % 60:02d}Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": f"m{ordinal}"},
                "ordinal": ordinal,
            }
        )
    with open(path, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


class OrdinalPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def test_start_ordinal_skips_consumed_records(self) -> None:
        capture = os.path.join(self.tmp, "capture.jsonl")
        _write_capture(capture, [1, 2, 3, 4, 5])
        messages = normalize_capture(capture, start_ordinal=3)
        self.assertEqual([message.body for message in messages], ["m4", "m5"])
        self.assertEqual([message.ordinal for message in messages], [4, 5])

    def test_new_segment_shorter_than_line_cursor_is_not_skipped(self) -> None:
        capture = os.path.join(self.tmp, "segment.jsonl")
        _write_capture(capture, [101, 102, 103])
        windows = prepare_codex_capture(
            capture,
            start_line=1,
            start_ordinal=100,
            cursor_mode="ordinal",
        )
        self.assertEqual(
            [message.body for window in windows for message in window.messages],
            ["m101", "m102", "m103"],
        )
        self.assertEqual(windows[0].consumed_through_ordinal, 103)
        self.assertEqual(windows[0].cursor_mode, "ordinal")

    def test_first_job_mode_uses_visible_ordinals(self) -> None:
        codex = os.path.join(self.tmp, "codex.jsonl")
        _write_capture(codex, [1])
        self.assertEqual(_capture_cursor_mode(codex, "thread-1"), "ordinal")
        self.assertEqual(
            _capture_cursor_mode(codex, "claude-code-v1:thread-1"), "line"
        )


class CommitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.db = os.path.join(self.tmp, "db.sqlite3")
        initialize_worker_database(self.db)

    def test_commit_advances_ordinal_cursor_and_evidence(self) -> None:
        window = Window(
            messages=(
                NormalizedMessage(
                    source_line=5,
                    timestamp="t",
                    role="user",
                    body="m4",
                    ordinal=4,
                ),
            ),
            consumed_through_line=5,
            body_chars=2,
            consumed_through_ordinal=4,
            cursor_mode="ordinal",
        )
        validation = {
            "response_errors": [],
            "valid_candidates": [
                {
                    "index": 0,
                    "normalized_candidate": {
                        "title": "t",
                        "summary": "s",
                        "evidence_lines": [5],
                    },
                }
            ],
            "invalid_candidates": [],
            "response_warnings": [],
        }
        commit_window_result(
            self.db,
            project_id="p",
            source_session_id="s",
            window_run_id="r1",
            window=window,
            validation=validation,
            model="m",
            reasoning_effort="low",
            usage=None,
            duration_ms=1,
            clock=lambda: "now",
            id_factory=lambda: "id1",
        )
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(
                conn.execute(
                    "SELECT consumed_through_line, consumed_through_ordinal,"
                    " cursor_mode FROM session_cursor"
                ).fetchone(),
                (5, 4, "ordinal"),
            )
            self.assertEqual(
                conn.execute("SELECT source_line, source_ordinal FROM evidence").fetchone(),
                (5, 4),
            )
        finally:
            conn.close()


class WorkerOrdinalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.db = os.path.join(self.tmp, "db.sqlite3")
        initialize_worker_database(self.db)
        self.capture = os.path.join(self.tmp, "segment.jsonl")
        _write_capture(self.capture, [101, 102, 103, 104])
        enqueue_job(
            self.db,
            job_id="job-new-segment",
            project_id="p",
            source_session_id="thread-1",
            capture_path=self.capture,
            queued_at_epoch=0,
            not_before_epoch=0,
        )
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT INTO session_cursor"
                " (source_session_id, consumed_through_line,"
                "  consumed_through_ordinal, cursor_mode, window_run_id, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                ("thread-1", 999, 100, "ordinal", "old-cursor", "now"),
            )
            conn.commit()
        finally:
            conn.close()

    def test_worker_ignores_stale_line_cursor_in_ordinal_mode(self) -> None:
        def fake_extract(window, runtime_config, **kwargs):
            line = window.messages[0].source_line
            return {
                "validation": {
                    "response_errors": [],
                    "response_warnings": [],
                    "valid_candidates": [
                        {
                            "index": 0,
                            "normalized_candidate": {
                                "title": "t",
                                "summary": "s",
                                "evidence_lines": [line],
                            },
                        }
                    ],
                    "invalid_candidates": [],
                },
                "usage": None,
            }

        original = worker.extract_window
        worker.extract_window = fake_extract
        try:
            result = run_once(
                self.db,
                now_epoch=0,
                runtime_config=RuntimeConfig(
                    base_url="http://127.0.0.1:1",
                    api_key="k",
                    model="m",
                    reasoning_effort="low",
                ),
                transport=object(),
                commit_clock=lambda: "now",
                id_factory=lambda: "id",
            )
        finally:
            worker.extract_window = original

        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["windows_committed"], 1)
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(
                conn.execute(
                    "SELECT consumed_through_line, consumed_through_ordinal,"
                    " cursor_mode FROM session_cursor"
                ).fetchone(),
                (5, 104, "ordinal"),
            )
            self.assertEqual(
                conn.execute("SELECT source_ordinal FROM evidence").fetchone()[0],
                101,
            )
        finally:
            conn.close()


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.state = os.path.join(self.tmp, ".memory-palace")
        self.captures = os.path.join(self.state, "captures")
        os.makedirs(self.captures)
        self.db = os.path.join(self.state, "memory-palace.sqlite3")
        initialize_worker_database(self.db)
        self.capture = os.path.join(self.captures, "parent.jsonl")
        _write_capture(self.capture, [1, 2, 3, 4, 5])
        self.job_id = "job-1"
        enqueue_job(
            self.db,
            job_id=self.job_id,
            project_id="p",
            source_session_id="thread-1",
            capture_path=self.capture,
            queued_at_epoch=0,
            not_before_epoch=0,
        )
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT INTO session_cursor"
                " (source_session_id, consumed_through_line, window_run_id, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    "thread-1",
                    6,
                    json.dumps(["w01", self.job_id, "thread-1", 6]),
                    "now",
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def test_line_cursor_is_mapped_to_ordinal(self) -> None:
        cursor = _read_cursor(self.db, "thread-1")
        self.assertEqual(cursor["mode"], "line")
        report = migrate_state_dir(self.state, apply=True)
        self.assertEqual(report["mapped_sessions"], 1)
        cursor = _read_cursor(self.db, "thread-1")
        self.assertEqual(cursor["mode"], "ordinal")
        self.assertEqual(cursor["ordinal"], 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
