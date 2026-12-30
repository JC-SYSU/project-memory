"""Visible-text cleaning used by session list, export and slice indexing."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from memory_palace.visible_text import clean_assistant_text, clean_user_text  # noqa: E402


class VisibleTextTests(unittest.TestCase):
    def test_attachment_wrapper_unwraps_to_typed_request(self):
        wrapper = (
            "# Files mentioned by the user:\n- a.py\n# Images mentioned by the user:\n- x.png\n"
            "## My request:\n修复这个 bug\n"
        )
        self.assertEqual(clean_user_text(wrapper), "修复这个 bug\n")

    def test_attachment_list_without_request_is_dropped(self):
        self.assertIsNone(clean_user_text("# Files mentioned by the user:\n- a.py\n"))

    def test_injected_messages_are_dropped(self):
        self.assertIsNone(clean_user_text("<codex_internal_context>hidden</codex_internal_context>"))
        self.assertIsNone(clean_user_text("The following is the Codex agent history:\n..."))

    def test_injected_blocks_are_removed_but_request_kept(self):
        text = "请改这里 <system-reminder>系统提示</system-reminder>"
        cleaned = clean_user_text(text)
        self.assertIsNotNone(cleaned)
        self.assertIn("请改这里", cleaned)
        self.assertNotIn("system-reminder", cleaned)
        self.assertNotIn("系统提示", cleaned)

    def test_base64_payloads_are_replaced(self):
        data_uri = "看这张图 data:text/plain;base64," + "QUJD" * 20
        cleaned = clean_user_text(data_uri)
        self.assertIn("看这张图", cleaned)
        self.assertIn("[text/plain base64 已省略]", cleaned)
        self.assertNotIn("QUJD", cleaned)
        raw = "结果 " + "A" * 1200
        cleaned = clean_assistant_text(raw)
        self.assertIn("结果", cleaned)
        self.assertIn("[base64 已省略]", cleaned)
        self.assertNotIn("A" * 100, cleaned)

    def test_empty_or_whitespace_only_is_none(self):
        self.assertIsNone(clean_user_text("   \n"))
        self.assertIsNone(clean_assistant_text("   "))


if __name__ == "__main__":
    unittest.main()
