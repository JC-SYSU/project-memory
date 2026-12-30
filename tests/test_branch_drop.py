"""Branch dropping for Codex forks and Claude Code rewinds."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from memory_palace.claude_code_transcript import (  # noqa: E402
    compile_capture_messages,
    compile_visible_messages,
)
from memory_palace.codex_normalizer import normalize_capture  # noqa: E402
from memory_palace.fork_registry import load_fork_edge  # noqa: E402


def _write_jsonl(path: str, records: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _cc_user(uuid: str, parent: str | None, text: str, ts: str) -> dict:
    return {
        "type": "user",
        "uuid": uuid,
        "parentUuid": parent,
        "timestamp": ts,
        "message": {"role": "user", "content": text},
        "origin": {"kind": "human"},
        "isSidechain": False,
    }


def _cc_assistant(uuid: str, parent: str | None, text: str, ts: str) -> dict:
    return {
        "type": "assistant",
        "uuid": uuid,
        "parentUuid": parent,
        "timestamp": ts,
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        "isSidechain": False,
    }


def _cc_system(uuid: str, parent: str | None, ts: str) -> dict:
    return {
        "type": "system",
        "subtype": "turn_duration",
        "uuid": uuid,
        "parentUuid": parent,
        "timestamp": ts,
    }


def _cc_last_prompt(leaf: str) -> dict:
    return {"type": "last-prompt", "leafUuid": leaf, "sessionId": "cc-session"}


def _codex_session_meta(session_id: str, cwd: str, **extra) -> dict:
    payload = {"id": session_id, "cwd": cwd, **extra}
    return {"timestamp": "2026-12-10T00:00:00Z", "type": "session_meta", "payload": payload}


def _codex_user(text: str, ordinal: int) -> dict:
    return {
        "timestamp": f"2026-12-10T00:00:{ordinal:02d}Z",
        "type": "event_msg",
        "payload": {"type": "user_message", "message": text},
        "ordinal": ordinal,
    }


def _codex_assistant(text: str, ordinal: int) -> dict:
    return {
        "timestamp": f"2026-12-10T00:01:{ordinal:02d}Z",
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": text}],
        },
        "ordinal": ordinal,
    }


def _codex_task_started(ordinal: int) -> dict:
    return {
        "timestamp": "2026-12-10T00:02:00Z",
        "type": "event_msg",
        "payload": {"type": "task_started"},
        "ordinal": ordinal,
    }


class ClaudeCodeBranchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _rewound_transcript(self) -> str:
        records = [
            _cc_user("a", None, "开始", "2026-12-10T01:00:00Z"),
            _cc_assistant("b", "a", "答复一", "2026-12-10T01:00:01Z"),
            _cc_user("c", "b", "做B", "2026-12-10T01:00:02Z"),
            _cc_assistant("d", "c", "B的产物", "2026-12-10T01:00:03Z"),
            _cc_user("e", "b", "做A", "2026-12-10T01:00:04Z"),
            _cc_assistant("f", "e", "A的产物", "2026-12-10T01:00:05Z"),
            _cc_system("g", "f", "2026-12-10T01:00:06Z"),
            _cc_last_prompt("g"),
        ]
        path = os.path.join(self.tmp, "session.jsonl")
        _write_jsonl(path, records)
        return path

    def test_rewind_branch_is_marked_and_dropped(self) -> None:
        transcript = self._rewound_transcript()
        compiled = compile_capture_messages(transcript)
        self.assertEqual(
            compiled,
            [
                ("2026-12-10T01:00:00Z", "user", "开始", True),
                ("2026-12-10T01:00:01Z", "assistant", "答复一", True),
                ("2026-12-10T01:00:02Z", "user", "做B", False),
                ("2026-12-10T01:00:03Z", "assistant", "B的产物", False),
                ("2026-12-10T01:00:04Z", "user", "做A", True),
                ("2026-12-10T01:00:05Z", "assistant", "A的产物", True),
            ],
        )
        self.assertEqual(
            compile_visible_messages(transcript),
            [
                ("2026-12-10T01:00:00Z", "user", "开始"),
                ("2026-12-10T01:00:01Z", "assistant", "答复一"),
                ("2026-12-10T01:00:04Z", "user", "做A"),
                ("2026-12-10T01:00:05Z", "assistant", "A的产物"),
            ],
        )


class CodexForkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.state = os.path.join(self.tmp, ".memory-palace")
        self.captures = os.path.join(self.state, "captures")
        os.makedirs(self.captures)
        self.parent_id = "parent-session"
        self.child_id = "child-session"

    def _register_fork(self, ordinal: int = 6, child_id: str | None = None) -> None:
        forks = os.path.join(self.state, "forks")
        os.makedirs(forks, exist_ok=True)
        payload = {
            "parent_session_id": self.parent_id,
            "children": [
                {
                    "child_session_id": child_id or self.child_id,
                    "fork_ordinal": ordinal,
                    "forked_at": "2026-12-10T00:00:00Z",
                }
            ],
        }
        with open(os.path.join(forks, self.parent_id + ".json"), "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def _parent_capture(self) -> str:
        path = os.path.join(self.captures, "parent.jsonl")
        _write_jsonl(
            path,
            [
                _codex_session_meta(self.parent_id, self.tmp),
                _codex_user("共享问题", 1),
                _codex_assistant("共享答复", 2),
                _codex_user("旧分支问题", 4),
                _codex_assistant("旧分支产物", 5),
                _codex_user("fork点之后", 8),
                _codex_assistant("fork点之后的产物", 9),
            ],
        )
        return path

    def _child_capture(self) -> str:
        path = os.path.join(self.captures, "child.jsonl")
        _write_jsonl(
            path,
            [
                _codex_session_meta(
                    self.child_id,
                    self.tmp,
                    forked_from_id=self.parent_id,
                    forked_from_ordinal_exclusive=6,
                ),
                _codex_user("纠正后的问题", 6),
                _codex_assistant("纠正后的产物", 7),
            ],
        )
        return path

    def test_parent_tail_is_dropped_and_child_is_kept(self) -> None:
        parent = self._parent_capture()
        child = self._child_capture()
        self._register_fork(6)
        edge = load_fork_edge(self.state, self.parent_id)
        self.assertEqual(edge["fork_ordinal"], 6)

        parent_messages = normalize_capture(parent)
        self.assertEqual(
            [(m.source_line, m.body) for m in parent_messages],
            [
                (2, "共享问题"),
                (3, "共享答复"),
                (4, "旧分支问题"),
                (5, "旧分支产物"),
            ],
        )
        child_messages = normalize_capture(child)
        self.assertEqual(
            [(m.source_line, m.body) for m in child_messages],
            [(2, "纠正后的问题"), (3, "纠正后的产物")],
        )

        from memory_palace.session_browser import _load_messages

        exported = _load_messages(
            "codex", [parent], project=self.tmp, session_id=self.parent_id
        )
        self.assertEqual(
            [message.text for message in exported],
            ["共享问题", "共享答复", "旧分支问题", "旧分支产物"],
        )

    def test_live_parent_tail_is_kept(self) -> None:
        parent = self._parent_capture()
        with open(parent, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(_codex_task_started(10), ensure_ascii=False) + "\n")
        self._register_fork(6)

        messages = normalize_capture(parent)
        self.assertEqual(
            [message.body for message in messages],
            ["共享问题", "共享答复", "旧分支问题", "旧分支产物", "fork点之后", "fork点之后的产物"],
        )

        from memory_palace.session_browser import _load_messages

        exported = _load_messages(
            "codex", [parent], project=self.tmp, session_id=self.parent_id
        )
        self.assertEqual(
            [message.text for message in exported],
            ["共享问题", "共享答复", "旧分支问题", "旧分支产物", "fork点之后", "fork点之后的产物"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
