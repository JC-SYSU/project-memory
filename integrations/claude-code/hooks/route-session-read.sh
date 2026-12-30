#!/bin/bash
# 会话读取路由硬约束：拦截直接读取 Claude Code / Codex 原始会话文件，引导改用记忆宫殿的
# memory_read_session（输出已去掉工具调用、注入块、图片与 base64 的干净对话）。
# 拦截范围：Bash 命令、Read/Grep/Glob 路径中出现
#   ~/.claude/projects/<目录>/<uuid>.jsonl、…/subagents/、~/.claude/projects 下的 *.jsonl 通配，
#   ~/.codex/sessions/、~/.codex/archived_sessions/。
# 不拦：~/.claude/projects/<目录>/memory/ 下的记忆文件、/tmp/memory-palace-sessions/ 导出文件、
#   只列目录不碰 jsonl 的命令。记忆宫殿开发目录（下方 EXEMPT）放行，便于维护抽取链路。
# 放行时静默 exit 0。
jq '
  def raw_transcript:
    test("\\.codex/(archived_)?sessions(/|\\b)")
    or test("\\.claude/projects/[^\\s\"'"'"']*(\\.jsonl|/subagents)")
    or (test("\\.claude/projects") and test("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))
    or (test("\\.claude/projects") and test("jsonl"));
  # Grep/Glob that search a whole session directory, not a file in memory/.
  def searches_session_dir:
    (.tool_name == "Grep" or .tool_name == "Glob")
    and ((.tool_input.path // "") | test("\\.claude/projects(/[^/]+)?/?$"));
  def exempt:
    (.cwd // "") as $cwd
    | (env.HOME // "") as $home
    | any(("/.codex/project-memory", "/project-memory-public") | ($home + .);
          . as $root | ($cwd == $root) or ($cwd | startswith($root + "/")));
  ( [ .tool_input.command, .tool_input.file_path, .tool_input.path, .tool_input.pattern, .tool_input.glob ]
    | map(select(type == "string")) | join("\n") ) as $text
  | if (($text | raw_transcript) or searches_session_dir) and (exempt | not) then
      {hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "deny",
        permissionDecisionReason: "直接读取原始会话文件（~/.claude/projects 下的 jsonl、~/.codex/sessions）已被会话读取路由规则拦截。读取、查看或总结某个会话：先用 ToolSearch 加载 mcp__memory-palace-recall__memory_read_session，传入 session_id（完整 id 或至少 8 位前缀）；返回 status=other_project 时，先让用户选择是否在当前位置继续，再带 project=<found_in_project> 调用一次。这个选择只是请求，跨项目读取还需本机系统身份验证，且只授权这一会话；拒绝、取消或目标变化时停止，不自动重试。然后用 Read 读取它返回的临时文件 path。要在该会话上继续工作，使用 continue-session skill。不要改用 find、cat、python 或自写脚本绕过。"
      }}
    else empty end
' 2>/dev/null
exit 0
