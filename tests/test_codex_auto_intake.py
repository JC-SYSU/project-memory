"""Exercise the two installed Codex hook entry points against disposable projects."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import codex_precompact_hook_runner as compact
import codex_sessionend_hook_runner as end


EVENTS = (
    (compact, {"hook_event_name": "PreCompact", "trigger": "auto", "turn_id": "t", "model": "m"}),
    (end, {"hook_event_name": "SessionEnd", "reason": "other"}),
)


def event(project, fields, meta, *, compressed=False):
    transcript = project / ("test.jsonl.zst" if compressed else "test.jsonl")
    header = {"type": "session_meta", "payload": {"id": "s", "cwd": str(project), **meta}}
    message = {"type": "event_msg", "payload": {"source": "exec", "message": "subagent"}}
    data = ("\n" + json.dumps(header) + "\n" + json.dumps(message) + "\n").encode()
    if compressed:
        try:
            from compression import zstd
            data = zstd.compress(data)
        except ImportError:
            import zstandard
            data = zstandard.ZstdCompressor().compress(data)
    transcript.write_bytes(data)
    return dict(fields, cwd=str(project), transcript_path=str(transcript), session_id="s")


class AdmissionTests(unittest.TestCase):
    def test_explicit_exclusions_have_no_side_effects(self):
        for hook, fields in EVENTS:
            for meta in ({"source": "exec", "thread_source": "user"}, {"thread_source": "subagent"},
                         {"source": "subagent"}, {"source": {"subagent": {"other": "guardian"}}},
                         {"source": {"subagent": {"thread_spawn": {}}}}):
                with self.subTest(event=fields, meta=meta), tempfile.TemporaryDirectory() as d:
                    p = Path(d)
                    payload = event(p, fields, meta, compressed=isinstance(meta.get("source"), dict))
                    with patch.object(hook, "_wake_drainer") as wake:
                        self.assertEqual(hook.process_payload(payload), "ignored")
                        wake.assert_not_called()
                    self.assertFalse((p / ".memory-palace").exists())

    def test_later_exclusion_leaves_an_existing_job_and_capture_untouched(self):
        for hook, fields in EVENTS:
            with self.subTest(event=fields), tempfile.TemporaryDirectory() as d:
                p = Path(d)
                with patch.object(hook, "_wake_drainer") as wake:
                    self.assertEqual(hook.process_payload(event(p, fields, {})), "accepted")
                    palace = p / ".memory-palace"
                    capture, = (palace / "captures").iterdir()
                    frozen = capture.read_bytes()
                    with closing(sqlite3.connect(palace / "memory-palace.sqlite3")) as db:
                        old = db.execute("SELECT * FROM extraction_jobs").fetchall()
                        self.assertEqual(hook.process_payload(event(p, fields, {"source": "exec"})), "ignored")
                        self.assertEqual(db.execute("SELECT * FROM extraction_jobs").fetchall(), old)
                    self.assertEqual(list((palace / "captures").iterdir()), [capture])
                    self.assertEqual(capture.read_bytes(), frozen)
                    wake.assert_called_once()

    def test_normal_and_unknown_sources_still_enqueue_idempotently(self):
        for hook, fields in EVENTS:
            for meta in ({"source": "vscode"}, {"source": "cli"}, {"source": "future"}, {}):
                with self.subTest(event=fields, meta=meta), tempfile.TemporaryDirectory() as d:
                    p = Path(d)
                    payload = event(p, fields, meta)
                    with patch.object(hook, "_wake_drainer"):
                        self.assertEqual(hook.process_payload(payload), "accepted")
                        self.assertEqual(hook.process_payload(payload), "duplicate")
                    with closing(sqlite3.connect(p / ".memory-palace/memory-palace.sqlite3")) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM extraction_jobs").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()
