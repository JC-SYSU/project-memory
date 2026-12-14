"""Claude Code transcript compiler for the session browser.

Verbatim copy of cc-integration/cc_transcript_compiler.py (the capture hook's
compiler), kept in the palace package so the MCP server does not import the
hook directory.  Keep both copies identical below this header.

Compile one Claude Code session JSONL into the frozen Codex-shaped Capture contract.

逐行函数：每条 CC 源行至多产出一条 Capture 消息行，历史行的行位不变。
/rewind 或编辑重发产生的废弃分支仍保留原行位，以 ``"active": false``
标记；normalizer 跳过这些行。活动链由最新 ``last-prompt.leafUuid`` 沿
``parentUuid`` 回溯确定。输出对 append-only 增长的输入保持行号稳定，
兼容宫殿 §3.3 游标契约。

白名单（全部由 2026-09-06 对 ~/.claude/projects 全量真实样本的普查背书）：
- type=="user"  ∧ origin.kind=="human" ∧ 非 isMeta/isSidechain
  - content 为 str：原样收录；以命令包装标签开头的排除
    （<command-name> ×357、<local-command-caveat>/<local-command-stdout> ×10、<bash-input> ×5）
  - content 为 list：仅提取 text 块并换行拼接（真实存在 human 文本+图片混排 ×14），
    图片块按 §3.4 多媒体排除
- type=="assistant" ∧ 非 isSidechain：每个 text 块产出一行；thinking/tool_use 排除
- type=="attachment" ∧ attachment.type=="queued_command" ∧ commandMode=="prompt"
  ∧ 非 isSidechain：agent 忙时用户插入的消息，按用户消息收录（2026-11-05 补入：
  53 条中 51 条只存在于此，无对应 user 记录）。少数情况下 CC 稍后又写出同文的
  human user 记录，该记录视为重复、跳过，只保留排队时的位置

排除的噪声族（实测计数）：tool_result 伪装的 user 行、isMeta 注入 ×323、
task-notification ×318、其余 attachment、system 全族（含 compact_boundary ×154）、
sdk ×20、sidechain 子代理内部。未见于语料的规则一律不写（蓝图最小排除纪律）。

末行 JSON 解析失败视为未写完的尾巴：丢弃并停止（下次事件自然补齐）。
中间行损坏抛 CompileError，由上层 fail-open 处理，绝不产出半成品。
"""

from __future__ import annotations

import json
from os import PathLike
from typing import Any

SOURCE_SESSION_PREFIX = "claude-code-v1:"

#: 已验证的 CC 命令/输出包装标签：以这些开头的可见用户文本是壳，不是人话。
#: <command-message> 变体由 2026-09-06 全量侧漏审计实证（6 条技能调用壳）。
_EXCLUDED_USER_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<bash-input>",
)


class CompileError(ValueError):
    """A transcript line violates the compile contract (kind + source line)."""

    def __init__(self, kind: str, source_line: int) -> None:
        self.kind = kind
        self.source_line = source_line
        super().__init__(f"{kind} at source line {source_line}")


def dumps(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def source_session_id_for(cc_session_id: str) -> str:
    """Namespaced so palace cursors/records never collide with Codex uuids."""
    return SOURCE_SESSION_PREFIX + cc_session_id


def session_meta_line(*, source_session_id: str, cwd: str, timestamp: str) -> str:
    return dumps(
        {
            "timestamp": timestamp,
            "type": "session_meta",
            "payload": {"id": source_session_id, "cwd": cwd},
        }
    )


def _user_payload(record: dict[str, Any]) -> str | None:
    """Return the visible user text, or None when the line is not admitted."""
    if record.get("isSidechain") or record.get("isMeta"):
        return None
    origin = record.get("origin")
    if not isinstance(origin, dict) or origin.get("kind") != "human":
        return None
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        stripped = content.strip()
        if not stripped or stripped.startswith(_EXCLUDED_USER_PREFIXES):
            return None
        return content
    if isinstance(content, list):
        texts = [
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and block["text"].strip()
        ]
        if not texts:
            return None
        joined = "\n".join(texts).strip()
        if not joined or joined.startswith(_EXCLUDED_USER_PREFIXES):
            return None
        return "\n".join(texts)
    return None


def _queued_prompt_payload(record: dict[str, Any]) -> str | None:
    """User text typed while the agent was busy.

    Claude Code stores such a message as an ``attachment`` of type
    ``queued_command`` with ``commandMode == "prompt"`` and usually writes no
    human ``user`` record for it (2026-11-05 audit: 51 of 53).  Other command
    modes such as ``task-notification`` are machine-generated and excluded.
    """
    if record.get("isSidechain"):
        return None
    attachment = record.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
        return None
    if attachment.get("commandMode") != "prompt":
        return None
    prompt = attachment.get("prompt")
    if not isinstance(prompt, str):
        return None
    stripped = prompt.strip()
    if not stripped or stripped.startswith(_EXCLUDED_USER_PREFIXES):
        return None
    return prompt


def _assistant_payloads(record: dict[str, Any]) -> list[str]:
    """One entry per visible assistant text block in this line."""
    if record.get("isSidechain"):
        return []
    message = record.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
        and block["text"]
    ]


def _parse_records(transcript_path: str | PathLike[str]) -> list[tuple[int, dict[str, Any]]]:
    """Parse the transcript once, keeping the existing tail/error contract."""
    with open(transcript_path, "r", encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    last_nonempty = next(
        (n for n in range(len(lines), 0, -1) if lines[n - 1].strip()), 0
    )

    parsed: list[tuple[int, dict[str, Any]]] = []
    for source_line, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            if source_line == last_nonempty:
                break  # unwritten tail: drop, remain prefix-stable
            raise CompileError("malformed_line", source_line) from exc
        if isinstance(record, dict):
            parsed.append((source_line, record))
    return parsed


def _active_record_ids(records: list[dict[str, Any]]) -> set[str] | None:
    """Return the uuid chain of the current conversation leaf, if determinable.

    /rewind and edited resends append a new branch while the old branch stays
    in the JSONL.  The latest ``last-prompt.leafUuid`` points at the current
    leaf (often a ``turn_duration`` system record); following ``parentUuid``
    from there reaches the visible conversation.  Messages off that chain are
    superseded branches.

    ``None`` means the transcript carries no usable leaf/chain; callers keep
    the legacy behavior (all messages active) instead of guessing.
    """
    by_uuid: dict[str, dict[str, Any]] = {}
    for record in records:
        uuid = record.get("uuid")
        if isinstance(uuid, str) and uuid:
            by_uuid[uuid] = record
    if not by_uuid:
        return None

    leaf: str | None = None
    for record in records:
        if record.get("type") != "last-prompt":
            continue
        candidate = record.get("leafUuid")
        if isinstance(candidate, str) and candidate in by_uuid:
            leaf = candidate
    if leaf is None:
        for record in reversed(records):
            uuid = record.get("uuid")
            if (
                isinstance(uuid, str)
                and uuid
                and record.get("type") in ("user", "assistant", "system")
            ):
                leaf = uuid
                break
    if leaf is None:
        return None

    # A last-prompt may be written before the turn's later records.  Walk the
    # descendants of that leaf and keep the last appended one, so the active
    # chain covers the newest turn instead of stopping at a stale leaf.
    children: dict[str | None, list[str]] = {}
    order: dict[str, int] = {}
    for index, record in enumerate(records):
        uuid = record.get("uuid")
        if not isinstance(uuid, str) or not uuid:
            continue
        parent = record.get("parentUuid")
        children.setdefault(parent if isinstance(parent, str) else None, []).append(uuid)
        order[uuid] = index
    best = leaf
    stack = [leaf]
    seen = {leaf}
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child in seen:
                continue
            seen.add(child)
            stack.append(child)
            if order.get(child, -1) > order.get(best, -1):
                best = child
    leaf = best

    active: set[str] = set()
    missing_parent = False
    current: str | None = leaf
    while current and current in by_uuid and current not in active:
        active.add(current)
        parent = by_uuid[current].get("parentUuid")
        if isinstance(parent, str) and parent and parent not in by_uuid:
            missing_parent = True
        current = parent if isinstance(parent, str) else None
    # A broken ancestry means we cannot tell which old messages are real;
    # keeping everything is safer than dropping a legitimate branch.
    if missing_parent or not active:
        return None

    # Parallel tool calls form sibling branches off the single leaf chain.
    # Keep every visible message whose nearest human/queued turn is on the
    # active chain; only subtrees rooted in an abandoned human turn drop.
    root_cache: dict[str, str | None] = {}

    def human_root(start: str) -> str | None:
        path: list[str] = []
        current: str | None = start
        root: str | None = None
        while current and current in by_uuid:
            if current in root_cache:
                root = root_cache[current]
                break
            path.append(current)
            record = by_uuid[current]
            if (
                _user_payload(record) is not None
                or _queued_prompt_payload(record) is not None
            ):
                root = current
                break
            parent = record.get("parentUuid")
            current = parent if isinstance(parent, str) else None
        for item in path:
            root_cache[item] = root
        return root

    for uuid in list(by_uuid):
        if uuid not in active and human_root(uuid) in active:
            active.add(uuid)
    return active


def compile_capture_messages(
    transcript_path: str | PathLike[str],
) -> list[tuple[str, str, str, bool]]:
    """Return every visible message with its branch status.

    The fourth element is ``False`` for a message on a superseded rewind
    branch.  Every message keeps its file-order position, so the capture's
    line numbers stay stable across append-only growth and the palace cursor
    remains valid; the normalizer drops the inactive lines.
    """
    parsed = _parse_records(transcript_path)
    active_ids = _active_record_ids([record for _, record in parsed])
    messages: list[list[Any]] = []
    # Queued prompts not yet matched by a later human user record carrying the
    # same text (Claude Code occasionally writes both; 2 of 53 on 2026-11-05).
    pending_queued: dict[str, int] = {}
    for _, record in parsed:
        timestamp = record.get("timestamp")
        if not isinstance(timestamp, str) or not timestamp:
            continue
        uuid = record.get("uuid")
        active = True if active_ids is None else uuid in active_ids
        record_type = record.get("type")
        if record_type == "user":
            visible = _user_payload(record)
            if visible is not None:
                key = visible.strip()
                if key in pending_queued:
                    # Keep the queue-time position; the human copy may be on
                    # the active branch even when the queued record is not.
                    index = pending_queued.pop(key)
                    messages[index][3] = messages[index][3] or active
                    continue
                messages.append([timestamp, "user", visible, active])
        elif record_type == "attachment":
            visible = _queued_prompt_payload(record)
            if visible is not None:
                messages.append([timestamp, "user", visible, active])
                pending_queued[visible.strip()] = len(messages) - 1
        elif record_type == "assistant":
            for block_text in _assistant_payloads(record):
                messages.append([timestamp, "assistant", block_text, active])
    return [(m[0], m[1], m[2], m[3]) for m in messages]


def compile_visible_messages(
    transcript_path: str | PathLike[str],
) -> list[tuple[str, str, str]]:
    """Read a live Claude Code transcript and return active visible messages.

    Malformed non-final JSON raises CompileError; a malformed final line is
    treated as an unwritten tail, dropped, and parsing stops there.  Messages
    on a superseded rewind branch are omitted here; the capture compiler keeps
    them as inactive placeholders so line numbers do not shift.
    """
    return [
        (timestamp, role, text)
        for timestamp, role, text, active in compile_capture_messages(transcript_path)
        if active
    ]


def build_capture_lines(
    messages: list[tuple[str, str, str]] | list[tuple[str, str, str, bool]],
    *,
    source_session_id: str,
    cwd: str,
    meta_timestamp: str,
) -> list[str]:
    """Assemble the full Codex-shaped Capture JSONL body (header first).

    Four-element messages carry an explicit active flag; inactive entries keep
    their line position and are marked ``"active": false`` so the normalizer
    can skip them without shifting the cursor's line axis.
    """
    capture = [
        session_meta_line(
            source_session_id=source_session_id, cwd=cwd, timestamp=meta_timestamp
        )
    ]
    for item in messages:
        if len(item) == 4:
            timestamp, role, body, active = item
        else:
            timestamp, role, body = item
            active = True
        if role == "user":
            record = {
                "timestamp": timestamp,
                "type": "event_msg",
                "payload": {"type": "user_message", "message": body},
            }
        else:
            record = {
                "timestamp": timestamp,
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": body}],
                },
            }
        if not active:
            record["active"] = False
        capture.append(dumps(record))
    return capture
