"""Exercise the shared Codex rollout admission filter."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from memory_palace.codex_auto_intake import excluded_from_auto_intake  # noqa: E402


def _write_rollout(path: Path, records: list[dict], *, compressed: bool = False) -> None:
    data = "".join(json.dumps(record) + "\n" for record in records).encode()
    if compressed:
        try:
            from compression import zstd
            data = zstd.compress(data)
        except ImportError:
            import zstandard
            data = zstandard.ZstdCompressor().compress(data)
    path.write_bytes(data)


def _meta(meta: dict) -> dict:
    return {"type": "session_meta", "payload": {"id": "s", "cwd": "/tmp", **meta}}


class AutoIntakeExclusionTests(unittest.TestCase):
    def test_explicit_exclusions_are_filtered(self):
        cases = (
            ({"source": "exec", "thread_source": "user"}, False),
            ({"thread_source": "subagent"}, False),
            ({"source": "subagent"}, False),
            ({"source": {"subagent": {"other": "guardian"}}}, True),
            ({"source": {"subagent": {"thread_spawn": {}}}}, True),
        )
        for meta, compressed in cases:
            with self.subTest(meta=meta, compressed=compressed), \
                    tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / ("test.jsonl.zst" if compressed else "test.jsonl")
                _write_rollout(path, [
                    _meta(meta),
                    {"type": "event_msg", "payload": {"source": "exec", "message": "subagent"}},
                ], compressed=compressed)
                self.assertTrue(excluded_from_auto_intake(str(path)))

    def test_normal_and_unknown_sources_are_admitted(self):
        for meta in (
            {"source": "vscode"},
            {"source": "cli"},
            {"source": "future"},
            {},
            {"source": {"other": "x"}},
        ):
            with self.subTest(meta=meta), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "test.jsonl"
                _write_rollout(path, [_meta(meta)])
                self.assertFalse(excluded_from_auto_intake(str(path)))

    def test_payload_source_in_dialogue_is_not_used(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.jsonl"
            _write_rollout(path, [
                _meta({}),
                {"type": "event_msg", "payload": {"source": "exec", "message": "subagent"}},
            ])
            self.assertFalse(excluded_from_auto_intake(str(path)))

    def test_headerless_legacy_rollout_is_admitted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.jsonl"
            _write_rollout(path, [
                {"type": "event_msg", "payload": {"source": "exec", "message": "subagent"}},
            ])
            self.assertFalse(excluded_from_auto_intake(str(path)))

    def test_invalid_json_is_admitted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.jsonl"
            path.write_text("{not json\n", encoding="utf-8")
            self.assertFalse(excluded_from_auto_intake(str(path)))


if __name__ == "__main__":
    unittest.main()
