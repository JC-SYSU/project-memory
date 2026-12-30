import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

import memory_palace.recall_mcp_server as server_module
from memory_palace import recall_snapshot_branch as snapshot_branch
from memory_palace import session_snapshot_recall as snapshot_module
from memory_palace.recall_common import REMINDER

RETIRED_MODULES = (
    "recall_extracted_records_branch",
    "memory_recall_or_groups",
    "memory_recall_query",
    "memory_recall",
    "upstream_approval",
    "upstream_probe",
    "job_queue",
    "extraction_core",
    "worker_orchestrator",
    "preparation",
    "segmenter",
    "window_commit",
    "candidate_validator",
    "capture_store",
    "capture_job_registration",
    "manual_codex_intake",
    "codex_precompact_adapter",
    "codex_sessionend_adapter",
)


class MemoryRecallBranchSwitchTests(unittest.TestCase):
    def test_tool_contract_is_stable_for_single_snapshot_branch(self):
        contracts = []
        for branch in ("snapshot", "extracted_records"):
            with patch.dict(os.environ, {server_module.RECALL_BRANCH_ENV: branch}):
                server = server_module._build_server("/tmp")
                tools = asyncio.run(server.list_tools())
                contracts.append([tool.model_dump(mode="json") for tool in tools])

        self.assertEqual(contracts[0], contracts[1])
        names = [tool["name"] for tool in contracts[0]]
        self.assertEqual(set(names), {
            "memory_recall", "memory_list_sessions", "memory_read_session",
            "memory_search_slices", "memory_read_slice",
        })
        self.assertNotIn("memory_upstream_check", names)
        recall = contracts[0][names.index("memory_recall")]
        self.assertEqual(recall["inputSchema"]["required"], ["query_groups"])
        self.assertEqual(list(recall["inputSchema"]["properties"]), ["query_groups"])
        self.assertNotIn("branch", str(recall["inputSchema"]))
        groups = recall["inputSchema"]["properties"]["query_groups"]
        self.assertEqual((groups["minItems"], groups["maxItems"]), (4, 4))
        self.assertNotIn("AND", recall["description"] + groups["description"])
        self.assertEqual(set(recall["outputSchema"]["properties"]), {
            "query_groups", "returned_count", "total_matches", "has_more", "results",
        })
        descriptions = "".join(t["description"] for t in contracts[0]
                               if t["name"] in ("memory_recall", "memory_list_sessions"))
        for stale in ("先用 memory_recall", "不确定当前上下文", "抽取摘要", "会话快照中",
                      "上游模型", "抽取端点", "memory_upstream_check"):
            self.assertNotIn(stale, descriptions)

    def test_only_snapshot_branch_is_loaded_in_a_fresh_server(self):
        probe = """
import sys
from memory_palace.recall_mcp_server import _build_server
_build_server('/tmp')
print(' '.join(name for name in sys.modules if name.startswith('memory_palace.')))
"""
        for branch, expected, excluded in (
            ("snapshot", ["recall_snapshot_branch", "session_snapshot_recall"], []),
            ("extracted_records", [], ["recall_snapshot_branch", "session_snapshot_recall"]),
        ):
            with self.subTest(branch=branch):
                process = subprocess.run(
                    [sys.executable, "-B", "-c", probe], cwd=SRC,
                    env={**os.environ, "MEMORY_RECALL_BRANCH": branch},
                    capture_output=True, text=True, check=True, timeout=15,
                )
                loaded = process.stdout.split()
                for name in expected:
                    self.assertIn("memory_palace." + name, loaded)
                for name in (*excluded, *RETIRED_MODULES):
                    self.assertNotIn("memory_palace." + name, loaded)

    def test_hooks_delegate_even_if_their_environment_disagrees_with_mcp(self):
        payload = '{"hook_event_name":"UserPromptSubmit","prompt":"回顾上次决定"}'
        hooks = (
            [str(SRC / "codex_recall_prompt_hook_runner.py")],
            ["-m", "memory_palace.codex_recall_hook"],
        )
        for branch in ("snapshot", "extracted_records", "unknown"):
            env = {**os.environ, "MEMORY_RECALL_BRANCH": branch}
            def run(*args, data=""):
                return subprocess.run(
                    [sys.executable, "-B", "-S", *args],
                    env=env, input=data, capture_output=True, text=True, check=True, timeout=5,
                    cwd=SRC,
                ).stdout

            for hook in hooks:
                result = json.loads(run(*hook, data=payload))["hookSpecificOutput"]
                self.assertEqual(result["additionalContext"], REMINDER)
                self.assertEqual(run(*hook, data='{"hook_event_name":"Stop"}'), "")
                self.assertEqual(run(*hook, data="invalid"), "")
            self.assertEqual(run("memory_palace/recall_common.py").strip(), REMINDER)
        self.assertIn("当前 memory_recall 服务", REMINDER)
        self.assertIn("先走 continue-session", REMINDER)
        for forbidden in ("先调用", "不要调用", "snapshot", "extracted_records", "回顾"):
            self.assertNotIn(forbidden, REMINDER)

    def test_invalid_branch_does_not_advertise_or_run_any_source(self):
        for branch in ("unknown", "extracted_records"):
            with self.subTest(branch=branch), \
                    patch.dict(os.environ, {server_module.RECALL_BRANCH_ENV: branch}):
                server = server_module._build_server("/tmp")
            self.assertIn("分支配置无效", server.instructions)
            self.assertNotIn("先调用 memory_recall", server.instructions)
            self.assertNotIn("snapshot", server.instructions)
            self.assertNotIn("extracted_records", server.instructions)
            self.assertNotIn("memory_upstream_check", server.instructions)
            with self.assertRaisesRegex(ToolError, "memory_recall_branch_invalid"):
                asyncio.run(server.call_tool("memory_recall", {"query_groups": ["a", "b", "c", "d"]}))

    def test_branch_and_policy_are_pinned_after_startup(self):
        groups = ["alpha beta", "甲项目", "decision", "结论"]
        snapshot_result = {
            "returned_count": 1, "total_matches": 1, "has_more": False,
            "messages": [{"address": "sid:0:" + "a" * 64, "role": "assistant",
                          "timestamp": "2026-12-12T00:00:00Z", "body": "结论"}],
        }
        with patch.dict(os.environ, {server_module.RECALL_BRANCH_ENV: "snapshot"}), \
                patch.object(snapshot_branch, "recall", return_value=snapshot_result) as snap:
            server = server_module._build_server("/tmp")
            os.environ[server_module.RECALL_BRANCH_ENV] = "extracted_records"
            self.assertTrue(server.instructions.startswith(snapshot_branch.INSTRUCTIONS))
            self.assertNotIn("memory_upstream_check", server.instructions)
            _, result = asyncio.run(server.call_tool("memory_recall", {"query_groups": groups}))
            snap.assert_called_once()
            self.assertEqual(result["results"][0]["record_id"], snapshot_result["messages"][0]["address"])

    def test_stdio_instructions_match_real_snapshot_search(self):
        # The snapshot source is not mocked: a stale instruction must fail even
        # if tools/list is identical across branch settings.
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            project = home / "project"
            (project / ".memory-palace").mkdir(parents=True)
            source = home / ".claude/projects/test/00000000-0000-0000-0000-000000000001.jsonl"
            source.parent.mkdir(parents=True)
            timestamp = "2026-12-12T00:00:00Z"
            bodies = ("alpha", "beta", "alpha beta", "unrelated")
            source.write_text("".join(json.dumps(dict(
                type="user", origin=dict(kind="human"), cwd=str(project),
                timestamp=timestamp, message=dict(content=body),
            )) + "\n" for body in bodies))
            root = Path(__file__).resolve().parents[1]
            backend = root / "native/transcript/target/release/snapshot-backend"
            groups = ["alpha beta", "alphabeta", "alphabétas", "阿尔法贝塔"]

            async def query(branch=None):
                env = {"HOME": str(home), "MEMORY_SNAPSHOT_BACKEND": str(backend),
                       "MEMORY_PALACE_DIAG_DIR": str(home / "diag-logs"),
                       "PYTHONPATH": str(SRC)}
                if branch is not None:
                    env["MEMORY_RECALL_BRANCH"] = branch
                params = StdioServerParameters(
                    command=sys.executable, args=["-B", "-m", "memory_palace.recall_mcp_server"],
                    cwd=str(project), env=env,
                )
                async with stdio_client(params) as streams, ClientSession(*streams) as client:
                    init = await client.initialize()
                    tools = await client.list_tools()
                    reply = await client.call_tool("memory_recall", {"query_groups": groups})
                return init.instructions, tools.tools, reply

            snapshot, tools, reply = asyncio.run(query())
            explicit, other_tools, explicit_reply = asyncio.run(query("snapshot"))
            invalid, invalid_tools, invalid_reply = asyncio.run(query("extracted_records"))

        self.assertEqual(snapshot, explicit)
        self.assertEqual(tools, other_tools)
        self.assertEqual(tools, invalid_tools)
        self.assertFalse(reply.isError, reply.content)
        self.assertFalse(explicit_reply.isError, explicit_reply.content)
        instructions = snapshot
        self.assertLess(instructions.index("限定只用所给材料"), instructions.index("核验过往项目记录"))
        self.assertLess(instructions.index("先处理全部指定会话"), instructions.index("核验过往项目记录"))
        self.assertIn("不预查或并行查", instructions)
        self.assertIn("目标外历史缺口", instructions)
        self.assertIn("另要求独立核验", instructions)
        self.assertIn("复用本任务已读内容", instructions)
        self.assertNotIn("一律用 memory_read_session 导出", instructions)
        self.assertLess(instructions.index("即使已有答案"), instructions.index("其他任务"))
        self.assertIn("有具体理由", instructions)
        self.assertIn("仅整理当前材料", instructions)
        self.assertIn("最多五轮", instructions)
        for stale in ("只要可能依赖", "回顾时必须", "用户提到之前",
                      "memory_upstream_check", "memory_health", "抽取队列", "提取记录"):
            self.assertNotIn(stale, instructions)
        self.assertIn("snapshot", instructions)
        self.assertIn("先调用 memory_recall 查命中消息", instructions)
        self.assertIn("消息地址识别重叠", instructions)
        self.assertNotIn("抽取记录", instructions)
        self.assertNotIn("抽取摘要", instructions)
        self.assertNotIn("extracted_records", instructions)
        self.assertIn("OR", instructions)
        self.assertNotIn("AND", instructions)
        self.assertIn("消息正文", instructions)
        self.assertIn("分支配置无效", invalid)
        self.assertNotIn("snapshot", invalid)
        self.assertNotIn("memory_upstream_check", invalid)
        self.assertTrue(invalid_reply.isError)
        self.assertIn("memory_recall_branch_invalid", str(invalid_reply.content))

        messages = reply.structuredContent
        self.assertEqual(messages["query_groups"], groups)
        self.assertEqual(messages["total_matches"], 3)
        self.assertEqual(messages["returned_count"], 3)
        self.assertFalse(messages["has_more"])
        for row in messages["results"]:
            self.assertEqual(set(row), {"record_id", "title", "summary", "status", "as_of"})
            self.assertEqual(row["status"], "active")
            self.assertEqual(row["as_of"], timestamp)
        self.assertCountEqual([row["summary"] for row in messages["results"]], bodies[:3])
        for row in messages["results"]:
            self.assertEqual(row["title"], f"user · {timestamp}")
            self.assertRegex(row["record_id"], r"^.+:\d+:[0-9a-f]{64}$")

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
                "native/transcript/target/release/snapshot-backend")
            with patch.dict(os.environ, {"HOME": temporary, "MEMORY_SNAPSHOT_BACKEND": str(backend)}):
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
