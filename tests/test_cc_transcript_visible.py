"""Claude Code transcript visibility: queued prompts, sidechain, meta, dedupe."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from memory_palace.claude_code_transcript import compile_visible_messages  # noqa: E402


def _user(uuid, parent, text, **extra):
    record = {
        "type": "user", "uuid": uuid, "parentUuid": parent, "isSidechain": False,
        "timestamp": "2026-12-29T09:00:00Z", "cwd": "/tmp/project",
        "origin": {"kind": "human"},
        "message": {"role": "user", "content": text},
    }
    record.update(extra)
    return record


def _assistant(uuid, parent, text, **extra):
    record = {
        "type": "assistant", "uuid": uuid, "parentUuid": parent, "isSidechain": False,
        "timestamp": "2026-12-29T09:00:01Z", "cwd": "/tmp/project",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
    }
    record.update(extra)
    return record


class CcTranscriptVisibleTests(unittest.TestCase):
    def _compile(self, records):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
                encoding="utf-8",
            )
            return compile_visible_messages(path)

    def test_queued_prompt_sidechain_and_meta_rules(self):
        records = [
            _user("u1", None, "第一个问题"),
            _assistant("a1", "u1", "第一个回答"),
            {
                "type": "attachment", "uuid": "q1", "parentUuid": "a1", "isSidechain": False,
                "timestamp": "2026-12-29T09:00:02Z", "cwd": "/tmp/project",
                "attachment": {
                    "type": "queued_command", "commandMode": "prompt", "prompt": "忙时插入的问题",
                },
            },
            _assistant("a2", "q1", "第二个回答"),
            # Claude Code sometimes also writes the human copy of a queued prompt.
            _user("u2", "a2", "忙时插入的问题"),
            _user("s1", "a1", "子代理内部内容", isSidechain=True),
            _user("m1", "a1", "元数据内部内容", isMeta=True),
            {
                "type": "system", "subtype": "turn_duration", "uuid": "t1", "parentUuid": "u2",
                "timestamp": "2026-12-29T09:00:05Z", "cwd": "/tmp/project",
            },
        ]
        messages = self._compile(records)
        texts = [text for _, _, text in messages]
        self.assertEqual(texts, ["第一个问题", "第一个回答", "忙时插入的问题", "第二个回答"])
        self.assertEqual([role for _, role, _ in messages],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(sum(1 for text in texts if text == "忙时插入的问题"), 1)

    def test_command_mode_notification_is_excluded(self):
        records = [
            _user("u1", None, "问题"),
            {
                "type": "attachment", "uuid": "q1", "parentUuid": "u1", "isSidechain": False,
                "timestamp": "2026-12-29T09:00:02Z", "cwd": "/tmp/project",
                "attachment": {
                    "type": "queued_command", "commandMode": "task-notification",
                    "prompt": "机器生成通知",
                },
            },
        ]
        messages = self._compile(records)
        self.assertEqual([text for _, _, text in messages], ["问题"])


if __name__ == "__main__":
    unittest.main()
