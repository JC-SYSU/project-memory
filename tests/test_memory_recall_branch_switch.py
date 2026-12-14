import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import memory_palace_recall_mcp_server as server_module
from memory_palace import session_snapshot_recall as snapshot_module


class MemoryRecallBranchSwitchTests(unittest.TestCase):
    def test_tool_contract_is_identical_for_both_internal_branches(self):
        contracts = []
        for branch in ("snapshot", "extracted_records"):
            with patch.dict(os.environ, {server_module.RECALL_BRANCH_ENV: branch}):
                server = server_module._build_server(tempfile.gettempdir())
                tools = asyncio.run(server.list_tools())
                contracts.append([tool.model_dump(mode="json") for tool in tools])

        self.assertEqual(contracts[0], contracts[1])
        names = [tool["name"] for tool in contracts[0]]
        self.assertEqual(names.count("memory_recall"), 1)
        recall = contracts[0][names.index("memory_recall")]
        self.assertEqual(recall["inputSchema"]["required"], ["query_groups"])
        self.assertEqual(list(recall["inputSchema"]["properties"]), ["query_groups"])
        self.assertNotIn("branch", str(recall["inputSchema"]))

    def test_switch_changes_only_internal_callable(self):
        groups = ["alpha beta", "甲项目", "decision", "结论"]
        snapshot_result = {
            "returned_count": 1, "total_matches": 1, "has_more": False,
            "messages": [{"address": "sid:0:" + "a" * 64, "role": "assistant",
                          "timestamp": "2026-12-12T00:00:00Z", "body": "结论"}],
        }
        records_result = {
            "query_groups": groups, "returned_count": 1, "total_matches": 1,
            "has_more": False,
            "results": [{"record_id": "old-id", "title": "旧记忆", "summary": "旧正文",
                         "status": "active", "as_of": "2026-12-11"}],
        }
        with patch.dict(os.environ, {server_module.RECALL_BRANCH_ENV: "snapshot"}), \
                patch.object(server_module, "recall_snapshot", return_value=snapshot_result) as snap, \
                patch.object(server_module, "recall_memories_or_groups") as records:
            server = server_module._build_server(tempfile.gettempdir())
            _, result = asyncio.run(server.call_tool("memory_recall", {"query_groups": groups}))
            snap.assert_called_once()
            records.assert_not_called()
            self.assertEqual(result["results"][0]["record_id"], snapshot_result["messages"][0]["address"])

        with patch.dict(os.environ, {server_module.RECALL_BRANCH_ENV: "extracted_records"}), \
                patch.object(server_module, "recall_memories_or_groups", return_value=records_result) as records, \
                patch.object(server_module, "recall_snapshot") as snap:
            server = server_module._build_server(tempfile.gettempdir())
            _, result = asyncio.run(server.call_tool("memory_recall", {"query_groups": groups}))
            records.assert_called_once()
            snap.assert_not_called()
            self.assertEqual(result["results"][0]["record_id"], "old-id")

    def test_snapshot_recall_caps_records_and_skips_unchanged_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary) / "project"
            (project / ".memory-palace").mkdir(parents=True)
            source = Path(temporary) / ".claude/projects/test/00000000-0000-0000-0000-000000000001.jsonl"
            source.parent.mkdir(parents=True)
            records = [dict(type="user", origin=dict(kind="human"), cwd=str(project),
                            timestamp="2026-12-12T00:00:00Z",
                            message=dict(content=f"预算检索词 alpha item{index}"))
                       for index in range(15)]
            source.write_text("".join(json.dumps(row) + "\n" for row in records))
            backend = Path(__file__).resolve().parents[1] / (
                "native/transcript/target/release/snapshot-backend" + (".exe" if os.name == "nt" else ""))
            with patch.dict(os.environ, {"HOME": temporary, "USERPROFILE": temporary, "MEMORY_SNAPSHOT_BACKEND": str(backend)}):
                result = snapshot_module.recall(str(project), "预算检索词", groups=[
                    "预算检索词", "预算查找词", "预算回忆词", "预算检索内容"])
                again = snapshot_module.recall(str(project), "预算检索词", groups=[
                    "预算检索词", "预算查找词", "预算回忆词", "预算检索内容"])
                report = snapshot_module.refresh(str(project))

            self.assertEqual(result["returned_count"], 10)
            self.assertEqual(result["total_matches"], 15)
            self.assertTrue(result["has_more"])
            self.assertLessEqual(result["estimated_tokens"], snapshot_module.READ_BUDGET)
            self.assertEqual(again["snapshot_id"], result["snapshot_id"])
            self.assertEqual(report["updated_messages"], 0)
            self.assertEqual(report["updated_sessions"], 0)


if __name__ == "__main__":
    unittest.main()
