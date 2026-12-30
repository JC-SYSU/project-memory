"""Session evidence for memory_recall. See docs/MEMORY_RECALL_SNAPSHOT.md."""

from __future__ import annotations

import time

from .diag_log import log_event, short_error
from .project_paths import ProjectPaths
from .recall_common import RECALL_LIMIT, SAFE_DATABASE_ERROR, normalize_query_groups, recall_instructions
from .session_snapshot_recall import (
    MESSAGE_CAP,
    READ_BUDGET,
    SnapshotNotReady,
    SnapshotRecallError,
    recall,
)

INSTRUCTIONS = recall_instructions(
    trigger=(
        "需要当前上下文缺失的过往会话证据（如用户原话、决定及其变更、实验经过或已完成工作）时，"
        "先调用 memory_recall 查命中消息。辨明说话人和时间，区分提议与最终裁决。"
    ),
    contract=(
        "memory_recall 当前检索整篇会话快照（snapshot），返回命中消息，不是整场会话。"
        "组内分词后按 OR 检索，另有对象词通道；四组分别排序、轮流合并去重。"
        f"仅索引每条消息开头约 {MESSAGE_CAP} tokens；首读单条最多 {MESSAGE_CAP}、合计最多 {READ_BUDGET} 估算 tokens。"
        "record_id 是消息地址，title 是角色和时间，as_of 是消息时间；summary 是可能截断的消息正文，"
        "status 固定为 active（兼容占位）。total_matches 统计四组主词面检索去重命中的消息数。"
        "补查按 record_id 的会话 ID 和消息地址识别重叠；已读内容不是独立佐证，不据此重开会话。"
    ),
)


def search(paths: ProjectPaths, query_groups: list[str]) -> dict:
    started = time.perf_counter()
    try:
        groups = normalize_query_groups(query_groups)
    except Exception as exc:
        log_event("recall_branch", "search_error", branch="snapshot",
                  error_code="invalid_query_groups", error_type=type(exc).__name__,
                  error=short_error(exc), duration_ms=round((time.perf_counter() - started) * 1000, 1))
        raise
    try:
        raw = recall(paths.project_path, "；".join(groups), groups=groups, result_limit=RECALL_LIMIT)
    except SnapshotNotReady as exc:
        log_event("recall_branch", "search_error", branch="snapshot",
                  error_code="snapshot_not_ready; retry", error_type=type(exc).__name__,
                  error=short_error(exc), query_groups_count=len(groups),
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        raise RuntimeError("snapshot_not_ready; retry") from None
    except SnapshotRecallError as exc:
        log_event("recall_branch", "search_error", branch="snapshot",
                  error_code="memory_recall_unavailable", detail=str(exc)[:200],
                  error_type=type(exc).__name__, error=short_error(exc),
                  query_groups_count=len(groups),
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        raise RuntimeError(SAFE_DATABASE_ERROR) from None
    log_event("recall_branch", "search_ok", branch="snapshot",
              query_groups_count=len(groups), returned_count=raw["returned_count"],
              total_matches=raw["total_matches"], has_more=raw["has_more"],
              duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return {
        "query_groups": groups,
        "returned_count": raw["returned_count"],
        "total_matches": raw["total_matches"],
        "has_more": raw["has_more"],
        "results": [{
            "record_id": row["address"],
            "title": f"{row['role']} · {row['timestamp']}",
            "summary": row["body"],
            "status": "active",
            "as_of": row["timestamp"],
        } for row in raw["messages"]],
    }
