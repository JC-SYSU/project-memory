"""Fixed isolated acceptance for the surviving snapshot-recall Memory Palace.

Everything runs against a synthetic temporary HOME and project: the real
Rust SnapshotBackend binary and the real MCP stdio server are used, but no
real user data, configuration, network or model service is touched.

Run standalone:
    python3 -B tests/test_isolated_acceptance.py
Or run the whole isolated suite:
    python3 -B tests/run_isolated_acceptance.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from memory_palace import session_slice_index as slice_index  # noqa: E402
from memory_palace import session_snapshot_recall as snapshot_recall  # noqa: E402
from memory_palace.session_browser import _cc_project_dir  # noqa: E402

BINARY = ROOT / "native/transcript/target/release/snapshot-backend"
SERVER_ARGS = ["-B", "-m", "memory_palace.recall_mcp_server"]
EXPECTED_REMINDER = (ROOT / "tests/fixtures/reminder_expected.txt").read_text(encoding="utf-8").strip()

CC_SID = "11111111-0000-0000-0000-000000000001"
CX_SID = "22222222-0000-0000-0000-000000000002"
OTHER_SID = "33333333-0000-0000-0000-000000000003"
ZSTD_SID = "44444444-0000-0000-0000-000000000004"
OBJ_SID = "66666666-0000-0000-0000-000000000006"
CORRUPT_SID = "77777777-0000-0000-0000-000000000007"
EMPTY_SID = "88888888-0000-0000-0000-000000000008"
CC_MARK = "alphakestrel7391"
CX_MARK = "betalantern8425"
OTHER_MARK = "gammaharbor5512"
ZSTD_MARK = "deltacobalt6613"
OBJ_MARK = "epsilondrift7714"
CC_USER = f"决定采用蓝图方案 {CC_MARK}"
CC_ASSISTANT = f"已确认蓝图方案 {CC_MARK}"
CC_EXTRA = "补充一条普通消息用于切片分组"
CX_USER = f"记录接口契约 {CX_MARK}"
CX_ASSISTANT = f"契约已记录 {CX_MARK}"
OTHER_USER = f"另一个项目的记录 {OTHER_MARK}"
OBJECT_TEXT = f"决定采用 R3 方案 {OBJ_MARK}"
EXPECTED_TOOLS = {
    "memory_recall",
    "memory_list_sessions",
    "memory_read_session",
    "memory_search_slices",
    "memory_read_slice",
}


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )


def _write_cc_session(home: Path, project: Path, sid: str, mark: str, extra: bool = False) -> Path:
    directory = Path(_cc_project_dir(str(project)))
    records = [
        {
            "type": "user", "uuid": "u1", "parentUuid": None, "isSidechain": False,
            "timestamp": "2026-12-29T09:00:00Z", "cwd": str(project),
            "origin": {"kind": "human"},
            "message": {"role": "user", "content": CC_USER if mark == CC_MARK else f"决定采用蓝图方案 {mark}"},
        },
        {
            "type": "assistant", "uuid": "a1", "parentUuid": "u1", "isSidechain": False,
            "timestamp": "2026-12-29T09:00:01Z", "cwd": str(project),
            "message": {"role": "assistant", "content": [{"type": "text", "text": f"已确认蓝图方案 {mark}"}]},
        },
        {
            "type": "system", "subtype": "turn_duration", "uuid": "s1", "parentUuid": "a1",
            "timestamp": "2026-12-29T09:00:02Z", "cwd": str(project),
        },
    ]
    if extra:
        records.append({
            "type": "user", "uuid": "u2", "parentUuid": "a1", "isSidechain": False,
            "timestamp": "2026-12-29T09:00:03Z", "cwd": str(project),
            "origin": {"kind": "human"},
            "message": {"role": "user", "content": CC_EXTRA},
        })
    path = directory / f"{sid}.jsonl"
    _write_jsonl(path, records)
    return path


def _codex_records(project: Path, sid: str, user_text: str, assistant_text: str) -> list[dict]:
    return [
        {
            "timestamp": "2026-12-29T09:10:00Z", "type": "session_meta",
            "payload": {"id": sid, "cwd": str(project), "source": "cli"},
        },
        {
            "timestamp": "2026-12-29T09:10:01Z", "type": "event_msg", "ordinal": 1,
            "payload": {"type": "user_message", "message": user_text},
        },
        {
            "timestamp": "2026-12-29T09:10:02Z", "type": "response_item", "ordinal": 2,
            "payload": {
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": assistant_text}],
            },
        },
    ]


def _compress(raw: bytes) -> bytes:
    try:
        from compression import zstd
        return zstd.compress(raw)
    except ImportError:
        import zstandard
        return zstandard.ZstdCompressor().compress(raw)


def _write_codex_session(home: Path, project: Path, sid: str, mark: str, *,
                         compressed: bool = False,
                         user_text: str | None = None,
                         assistant_text: str | None = None) -> Path:
    suffix = ".jsonl.zst" if compressed else ".jsonl"
    path = home / ".codex" / "sessions" / "2026" / "12" / "29" / (
        f"rollout-2026-12-29T09-10-00-{sid}{suffix}"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    records = _codex_records(
        project, sid,
        user_text if user_text is not None else f"记录接口契约 {mark}",
        assistant_text if assistant_text is not None else f"契约已记录 {mark}",
    )
    raw = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode("utf-8")
    path.write_bytes(_compress(raw) if compressed else raw)
    return path


class IsolatedFullAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.project = self.home / "projects" / "甲 & B's"
        self.other = self.home / "other-project"
        self.exports = self.home / "exports"
        self.project.mkdir(parents=True)
        self.other.mkdir(parents=True)
        (self.project / ".memory-palace").mkdir()
        self.assertTrue(
            BINARY.is_file(),
            f"missing snapshot-backend binary: {BINARY} (build NativeTranscript first)",
        )
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "MEMORY_SNAPSHOT_BACKEND": str(BINARY),
                "MEMORY_PALACE_EXPORT_DIR": str(self.exports),
                "MEMORY_PALACE_DIAG_DIR": str(self.home / "diag-logs"),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MEMORY_RECALL_BRANCH", None)
        _write_cc_session(self.home, self.project, CC_SID, CC_MARK, extra=True)
        _write_codex_session(self.home, self.project, CX_SID, CX_MARK)
        _write_cc_session(self.home, self.other, OTHER_SID, OTHER_MARK)

    def _server_env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "MEMORY_SNAPSHOT_BACKEND": str(BINARY),
            "MEMORY_PALACE_EXPORT_DIR": str(self.exports),
            "MEMORY_PALACE_DIAG_DIR": str(self.home / "diag-logs"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(SRC),
        }

    def _run_scenario(self, project: Path, scenario) -> dict:
        async def runner() -> dict:
            params = StdioServerParameters(
                command=sys.executable,
                args=SERVER_ARGS,
                cwd=str(project),
                env=self._server_env(),
            )
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                init = await client.initialize()
                return await scenario(client, init)

        return asyncio.run(runner())

    def test_mcp_tools_end_to_end(self) -> None:
        self.assertEqual(
            slice_index.refresh(str(self.project))["failed_sessions"], []
        )

        async def scenario(client: ClientSession, init) -> dict:
            results: dict = {}

            async def call(name: str, arguments: dict) -> dict:
                reply = await client.call_tool(name, arguments)
                self.assertFalse(reply.isError, reply.content)
                return reply.structuredContent

            tools = await client.list_tools()
            results["instructions"] = init.instructions
            results["tools"] = sorted(tool.name for tool in tools.tools)

            # Group 1 hits user+assistant, group 2 only the extra message,
            # group 3 only the assistant, group 4 nothing: together they prove
            # OR across groups, per-message dedupe and no dropped group.
            results["recall_cc"] = await call("memory_recall", {
                "query_groups": [CC_MARK, CC_EXTRA, "已确认蓝图方案", "无此词zzqq"],
            })
            results["recall_cx"] = await call("memory_recall", {
                "query_groups": [CX_MARK, "接口契约", "契约已记录", "无此词qq"],
            })
            results["recall_other"] = await call("memory_recall", {
                "query_groups": [OTHER_MARK, "不存在甲", "不存在乙", "不存在丙"],
            })
            results["sessions"] = await call("memory_list_sessions", {})
            results["export"] = await call(
                "memory_read_session", {"session_id": CC_SID[:8]}
            )
            results["slice_hits"] = await call(
                "memory_search_slices", {"query": CC_MARK}
            )
            hit = results["slice_hits"]["hits"][0]
            results["slice_read"] = await call(
                "memory_read_slice", {"session_id": CC_SID, "slice": hit["slice"]}
            )
            missing = await client.call_tool(
                "memory_read_slice", {"session_id": CC_SID, "slice": 999}
            )
            results["slice_missing"] = (missing.isError, str(missing.content))
            bad_project = await client.call_tool(
                "memory_read_session", {"session_id": CC_SID, "project": "relative/path"}
            )
            results["read_bad_project"] = (bad_project.isError, str(bad_project.content))
            unknown = await client.call_tool(
                "memory_read_session", {"session_id": "deadbeefdeadbeef"}
            )
            results["read_unknown"] = (unknown.isError, str(unknown.content))
            return results

        results = self._run_scenario(self.project, scenario)
        try:
            self.assertEqual(set(results["tools"]), EXPECTED_TOOLS)
            instructions = results["instructions"]
            self.assertIn("snapshot", instructions)
            for retired in (
                "memory_health", "memory_upstream_check", "extracted_records",
                "抽取队列", "抽取记录", "抽取摘要", "上游模型",
            ):
                self.assertNotIn(retired, instructions)

            recall_cc = results["recall_cc"]
            self.assertEqual(recall_cc["returned_count"], 3)
            self.assertEqual(recall_cc["total_matches"], 3)
            self.assertFalse(recall_cc["has_more"])
            summaries = [row["summary"] for row in recall_cc["results"]]
            self.assertEqual(sorted(summaries), sorted([CC_USER, CC_ASSISTANT, CC_EXTRA]))
            for row in recall_cc["results"]:
                self.assertEqual(set(row), {"record_id", "title", "summary", "status", "as_of"})
                self.assertRegex(row["record_id"], r"^.+:\d+:[0-9a-f]{64}$")
                self.assertEqual(row["status"], "active")
                self.assertRegex(row["title"], r"^(user|assistant) · \d{4}-\d{2}-\d{2}T")
            roles = {row["summary"]: row["title"].split(" · ", 1)[0] for row in recall_cc["results"]}
            self.assertEqual(roles[CC_USER], "user")
            self.assertEqual(roles[CC_ASSISTANT], "assistant")
            self.assertEqual(roles[CC_EXTRA], "user")

            recall_cx = results["recall_cx"]
            self.assertEqual(recall_cx["returned_count"], 2)
            self.assertEqual(recall_cx["total_matches"], 2)
            self.assertFalse(recall_cx["has_more"])
            self.assertEqual(
                sorted(row["summary"] for row in recall_cx["results"]),
                sorted([CX_USER, CX_ASSISTANT]),
            )
            self.assertEqual(results["recall_other"]["returned_count"], 0)
            self.assertEqual(results["recall_other"]["total_matches"], 0)

            shared = snapshot_recall.shared_path()
            self.assertTrue(shared.is_relative_to(self.home), shared)
            self.assertTrue(shared.is_file())
            with sqlite3.connect(shared) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM bodies").fetchone()[0], 2)
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 5
                )
            index_file = snapshot_recall.index_path(str(self.project))
            self.assertTrue(index_file.is_relative_to(self.home), index_file)
            self.assertTrue(index_file.is_file())

            sessions = results["sessions"]
            self.assertEqual(sessions["session_count"], 2)
            self.assertEqual(sessions["unavailable_count"], 0)
            self.assertTrue(all(row["available"] for row in sessions["sessions"]))
            self.assertEqual(
                [row["session_id"] for row in sessions["sessions"]], [CX_SID, CC_SID]
            )
            cc_row = next(row for row in sessions["sessions"] if row["session_id"] == CC_SID)
            self.assertEqual(cc_row["client"], "claude-code")
            self.assertEqual(cc_row["title"], CC_USER)
            self.assertEqual(cc_row["message_count"], 3)
            self.assertEqual(cc_row["user_message_count"], 2)
            self.assertEqual(cc_row["chars"], len(CC_USER) + len(CC_ASSISTANT) + len(CC_EXTRA))
            self.assertEqual(cc_row["started_at"], "2026-12-29T09:00:00Z")
            self.assertEqual(cc_row["updated_at"], "2026-12-29T09:00:03Z")
            cx_row = next(row for row in sessions["sessions"] if row["session_id"] == CX_SID)
            self.assertEqual(cx_row["client"], "codex")
            self.assertEqual(cx_row["title"], CX_USER)
            self.assertEqual(cx_row["message_count"], 2)
            self.assertEqual(cx_row["user_message_count"], 1)
            self.assertEqual(cx_row["chars"], len(CX_USER) + len(CX_ASSISTANT))
            self.assertEqual(cx_row["started_at"], "2026-12-29T09:10:01Z")
            self.assertEqual(cx_row["updated_at"], "2026-12-29T09:10:02Z")

            export = results["export"]
            exported_path = Path(export["path"])
            self.assertTrue(exported_path.is_relative_to(self.home), exported_path)
            self.assertTrue(exported_path.is_relative_to(self.exports), exported_path)
            try:
                self.assertEqual(export["status"], "exported")
                self.assertEqual(export["session"]["session_id"], CC_SID)
                self.assertEqual(export["session"]["message_count"], 3)
                self.assertGreater(export["estimated_tokens"], 0)
                self.assertFalse(export["exceeds_threshold"])
                text = exported_path.read_text(encoding="utf-8")
                self.assertIn(CC_USER, text)
                self.assertIn(CC_ASSISTANT, text)
                self.assertIn(CC_EXTRA, text)
                self.assertNotIn("turn_duration", text)
            finally:
                if exported_path.exists():
                    exported_path.unlink()

            hits = results["slice_hits"]["hits"]
            self.assertTrue(hits)
            self.assertEqual(hits[0]["session_id"], CC_SID)
            self.assertIn(CC_MARK, hits[0]["preview"])
            read = results["slice_read"]
            self.assertEqual(read["session_id"], CC_SID)
            self.assertGreater(read["estimated_tokens"], 0)
            self.assertIn(CC_MARK, "\n".join(message["body"] for message in read["messages"]))
            self.assertTrue(results["slice_missing"][0])
            self.assertIn("slice_not_found", results["slice_missing"][1])

            self.assertTrue(results["read_bad_project"][0])
            self.assertIn("invalid_argument", results["read_bad_project"][1])
            self.assertTrue(results["read_unknown"][0])
            self.assertIn("unknown_session", results["read_unknown"][1])
        finally:
            exported = results.get("export", {}).get("path")
            if exported and Path(exported).exists():
                Path(exported).unlink()

    def test_recall_reminder_hook_and_session_cli(self) -> None:
        self.assertIn("continue-session", EXPECTED_REMINDER)
        self.assertIn("memory_recall", EXPECTED_REMINDER)
        self.assertIn("没有真实工具结果", EXPECTED_REMINDER)

        env = {
            "HOME": str(self.home),
            "PYTHONPATH": str(SRC),
            "PYTHONDONTWRITEBYTECODE": "1",
            "MEMORY_PALACE_DIAG_DIR": str(self.home / "diag-logs"),
        }
        hook = subprocess.run(
            [sys.executable, "-B", "-m", "memory_palace.codex_recall_hook"],
            input=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "回顾"}),
            capture_output=True, text=True, env=env, cwd=str(self.project), timeout=15,
        )
        self.assertEqual(hook.returncode, 0, hook.stderr)
        payload = json.loads(hook.stdout)["hookSpecificOutput"]
        self.assertEqual(payload["additionalContext"], EXPECTED_REMINDER)

        reminder = subprocess.run(
            [sys.executable, "-B", str(SRC / "memory_palace" / "recall_common.py")],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(reminder.returncode, 0, reminder.stderr)
        self.assertEqual(reminder.stdout.strip(), EXPECTED_REMINDER)

        listed = subprocess.run(
            [sys.executable, "-B", "-m", "memory_palace.sessions_cli",
             "list", "--project", str(self.project), "--json"],
            capture_output=True, text=True, env=env, cwd=str(self.project), timeout=15,
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        rows = json.loads(listed.stdout)
        self.assertEqual({row["session_id"] for row in rows}, {CC_SID, CX_SID})
        self.assertEqual({row["client"] for row in rows}, {"claude-code", "codex"})

    def test_zstd_codex_rollout_end_to_end(self) -> None:
        project = self.home / "zstd-project"
        project.mkdir()
        _write_codex_session(
            self.home, project, ZSTD_SID, ZSTD_MARK, compressed=True,
            user_text=f"压缩归档的旧会话 {ZSTD_MARK}",
            assistant_text=f"压缩归档已读回 {ZSTD_MARK}",
        )

        async def scenario(client: ClientSession, _init) -> dict:
            results = {}

            async def call(name: str, arguments: dict) -> dict:
                reply = await client.call_tool(name, arguments)
                self.assertFalse(reply.isError, reply.content)
                return reply.structuredContent

            results["recall"] = await call("memory_recall", {
                "query_groups": [ZSTD_MARK, "压缩归档", "旧会话", "无此词zz"],
            })
            results["sessions"] = await call("memory_list_sessions", {})
            results["export"] = await call("memory_read_session", {"session_id": ZSTD_SID[:8]})
            return results

        results = self._run_scenario(project, scenario)
        exported_path = Path(results["export"]["path"])
        try:
            recall = results["recall"]
            self.assertEqual(recall["returned_count"], 2)
            self.assertIn(ZSTD_MARK, " ".join(row["summary"] for row in recall["results"]))
            sessions = results["sessions"]
            self.assertEqual(sessions["session_count"], 1)
            row = sessions["sessions"][0]
            self.assertEqual(row["session_id"], ZSTD_SID)
            self.assertEqual(row["client"], "codex")
            self.assertTrue(row["available"])
            self.assertEqual(row["message_count"], 2)
            self.assertEqual(row["title"], f"压缩归档的旧会话 {ZSTD_MARK}")
            self.assertEqual(results["export"]["status"], "exported")
            self.assertTrue(exported_path.is_relative_to(self.home))
            self.assertIn(ZSTD_MARK, exported_path.read_text(encoding="utf-8"))
        finally:
            if exported_path.exists():
                exported_path.unlink()

        refreshed = slice_index.refresh(str(project))
        self.assertEqual(refreshed["failed_sessions"], [])
        hits = slice_index.search(str(project), ZSTD_MARK)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["session_id"], ZSTD_SID)

    def test_unavailable_and_empty_sessions(self) -> None:
        directory = Path(_cc_project_dir(str(self.project)))
        corrupt_path = directory / f"{CORRUPT_SID}.jsonl"
        corrupt_path.write_text(
            json.dumps({
                "type": "user", "uuid": "u1", "parentUuid": None, "isSidechain": False,
                "timestamp": "2026-12-29T09:01:00Z", "cwd": str(self.project),
                "origin": {"kind": "human"},
                "message": {"role": "user", "content": "损坏前的消息"},
            }, ensure_ascii=False) + "\n"
            + '{"type": "assistant", "broken\n'
            + json.dumps({
                "type": "assistant", "uuid": "a1", "parentUuid": "u1", "isSidechain": False,
                "timestamp": "2026-12-29T09:01:01Z", "cwd": str(self.project),
                "message": {"role": "assistant", "content": [{"type": "text", "text": "之后"}]},
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        _write_jsonl(directory / f"{EMPTY_SID}.jsonl", [{
            "type": "system", "subtype": "turn_duration", "uuid": "s1", "parentUuid": None,
            "timestamp": "2026-12-29T09:02:00Z", "cwd": str(self.project),
        }])

        async def scenario(client: ClientSession, _init) -> dict:
            results = {}

            async def call(name: str, arguments: dict) -> dict:
                reply = await client.call_tool(name, arguments)
                self.assertFalse(reply.isError, reply.content)
                return reply.structuredContent

            results["sessions"] = await call("memory_list_sessions", {})
            reply = await client.call_tool("memory_read_session", {"session_id": CORRUPT_SID[:8]})
            results["corrupt_read"] = (reply.isError, str(reply.content))
            return results

        results = self._run_scenario(self.project, scenario)
        sessions = results["sessions"]
        self.assertEqual(sessions["session_count"], 3)
        self.assertEqual(sessions["unavailable_count"], 1)
        ids = {row["session_id"] for row in sessions["sessions"]}
        self.assertEqual(ids, {CC_SID, CX_SID, CORRUPT_SID})
        bad = next(row for row in sessions["sessions"] if row["session_id"] == CORRUPT_SID)
        self.assertFalse(bad["available"])
        self.assertEqual(bad["unavailable_reason"], "raw_transcript_unreadable")
        self.assertTrue(results["corrupt_read"][0])
        self.assertIn("session_unavailable", results["corrupt_read"][1])

        env = {
            "HOME": str(self.home), "PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1",
            "MEMORY_PALACE_DIAG_DIR": str(self.home / "diag-logs"),
        }
        base = [sys.executable, "-B", "-m", "memory_palace.sessions_cli",
                "list", "--project", str(self.project), "--json"]
        default_rows = json.loads(subprocess.run(
            base, capture_output=True, text=True, env=env, timeout=15, check=True,
        ).stdout)
        self.assertEqual({row["session_id"] for row in default_rows},
                         {CC_SID, CX_SID, CORRUPT_SID})
        all_rows = json.loads(subprocess.run(
            base + ["--include-empty"], capture_output=True, text=True, env=env, timeout=15,
            check=True,
        ).stdout)
        self.assertEqual({row["session_id"] for row in all_rows},
                         {CC_SID, CX_SID, CORRUPT_SID, EMPTY_SID})
        empty = next(row for row in all_rows if row["session_id"] == EMPTY_SID)
        self.assertEqual(empty["message_count"], 0)

    def test_recall_object_terms(self) -> None:
        directory = Path(_cc_project_dir(str(self.project)))
        _write_jsonl(directory / f"{OBJ_SID}.jsonl", [{
            "type": "user", "uuid": "u1", "parentUuid": None, "isSidechain": False,
            "timestamp": "2026-12-29T09:03:00Z", "cwd": str(self.project),
            "origin": {"kind": "human"},
            "message": {"role": "user", "content": OBJECT_TEXT},
        }])

        async def scenario(client: ClientSession, _init) -> dict:
            reply = await client.call_tool("memory_recall", {
                "query_groups": ["R3", "第三轮", "轮次三", "第三版"],
            })
            self.assertFalse(reply.isError, reply.content)
            return reply.structuredContent

        recall = self._run_scenario(self.project, scenario)
        self.assertEqual(recall["returned_count"], 1)
        self.assertEqual(recall["total_matches"], 1)
        self.assertFalse(recall["has_more"])
        self.assertIn(OBJECT_TEXT, recall["results"][0]["summary"])

    def test_slice_index_unavailable_errors(self) -> None:
        empty_project = self.home / "no-index-project"
        empty_project.mkdir()

        async def scenario(client: ClientSession, _init) -> dict:
            search = await client.call_tool("memory_search_slices", {"query": "anything"})
            read = await client.call_tool(
                "memory_read_slice", {"session_id": CC_SID, "slice": 0}
            )
            return {
                "search": (search.isError, str(search.content)),
                "read": (read.isError, str(read.content)),
            }

        results = self._run_scenario(empty_project, scenario)
        self.assertTrue(results["search"][0])
        self.assertIn("session_index_unavailable", results["search"][1])
        self.assertTrue(results["read"][0])
        self.assertIn("session_index_unavailable", results["read"][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
