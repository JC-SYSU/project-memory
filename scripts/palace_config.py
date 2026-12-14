"""Compare-and-swap client registrations. No client files are copied into a release."""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import tempfile
import tomllib
import time
import uuid

from palace_layout import MCP, load, registration, targets, links, root


def digest(raw):
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def raw_file(path):
    if path.is_symlink():
        raise ValueError(f"配置是符号链接，请先核对真实位置 {path}")
    return path.read_bytes() if path.exists() else None


def atomic(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".palace-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def dump(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def merge_hooks(data, desired):
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks 应为对象")
    for event, groups in desired.items():
        existing = hooks.setdefault(event, [])
        if not isinstance(existing, list):
            raise ValueError(f"{event} 配置格式错误")
        for group in groups:
            entry = group["hooks"][0]
            marker = next(
                part
                for part in (
                    "codex_precompact_hook_runner.py",
                    "codex_sessionend_hook_runner.py",
                    "codex_recall_prompt_hook_runner.py",
                    "codex-session-snapshot-compact-hook",
                    "cc_capture_hook_runner.py",
                    "cc_windows_entry.py",
                    "route_session_read",
                )
                if part in entry["command"]
            )
            markers = [marker]
            if marker == "cc_windows_entry.py":
                markers.append("cc_session_start_reminder.zsh")
            if marker == "codex-session-snapshot-compact-hook":
                markers.append("codex_session_snapshot_compact_hook.py")
            found = [
                (g.get("matcher"), h)
                for g in existing
                for h in g["hooks"]
                if any(m in h.get("command", "") for m in markers)
            ]
            if found and found != [(group.get("matcher"), entry)]:
                raise ValueError(
                    f"{event} 已有不同的宫殿规则，先按迁移指南核对，避免重复执行"
                )
            if not found:
                existing.append(group)


def repair_legacy_hooks(current, legacy, desired):
    """Recognize only the four original, unmodified Windows groups as a set."""
    hooks = current.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks 应为对象")
    if not all(
        isinstance(hooks.get(event), list) and hooks[event].count(group) == 1
        for event, (group,) in legacy.items()
    ):
        return False
    for event, (group,) in legacy.items():
        groups = hooks[event]
        groups[groups.index(group)] = desired[event][0]
    return True


def plan_configs(home, options, *, activate=False, render=False):
    changes = {}
    for client in options["clients"]:
        desired, server = registration(home, client, options)
        hp, cp, key = targets(home, client)
        for path in (hp, cp):
            raw = raw_file(path)
            current = load(path)
            if raw_file(path) != raw:
                raise ValueError(f"读取时文件已变化，请重试 {path}")
            before = dump(current) if path.suffix == ".json" else None
            if path == hp:
                if client == "codex" and os.name == "nt":
                    state = load(root(home) / "installed.json")
                    if client in state.get("options", {}).get("clients", []):
                        old = registration(home, client, options, legacy=True)[0]
                        if repair_legacy_hooks(current, old, desired):
                            if state.get("activated") or load(cp).get(
                                "features", {}
                            ).get("token_budget"):
                                raise ValueError(
                                    "检测到旧版四条 Windows 命令且压缩已激活。请暂停压缩，"
                                    "按安装指南核对并撤回旧激活后再升级，避免钩子未受信时丢失上文。"
                                )
                            print(
                                "检测到旧版 Windows 命令。--apply 将更新四条命令，随后需重新信任。"
                            )
                merge_hooks(current, desired)
            else:
                if client == "codex":
                    features = current.get("features", {})
                    if features.get("hooks") is False:
                        raise ValueError("Codex hooks 已关闭，请先在客户端启用")
                    if any(
                        any(
                            "memory-palace" in h.get("command", "")
                            for h in g.get("hooks", [])
                        )
                        for e in desired
                        for g in current.get("hooks", {}).get(e, [])
                    ):
                        raise ValueError("发现已有的 inline 宫殿 hook，请先核对旧注册")
                    budget = features.get("token_budget", False)
                    if isinstance(budget, dict):
                        raise ValueError("保留现有 token_budget 表，请先人工合并")
                    if budget and not (root(home) / "installed.json").exists():
                        raise ValueError(
                            "检测到已有 token_budget，先核对当前压缩方案和回退点"
                        )
                if client == "claude" and load(hp).get("disableAllHooks"):
                    raise ValueError("Claude Code hooks 已禁用")
                servers = current.setdefault(key, {})
                if MCP[client] in servers and servers[MCP[client]] != server:
                    raise ValueError(
                        f"{path} 已注册不同的 {MCP[client]}，按迁移指南核对"
                    )
                if path.suffix == ".toml":
                    need_server = MCP[client] not in servers
                    if need_server or (activate and not budget):
                        new = None
                        if render:
                            import tomlkit

                            doc = tomlkit.parse((raw or b"").decode("utf-8-sig"))
                            if need_server:
                                doc.setdefault(key, tomlkit.table())[MCP[client]] = (
                                    server
                                )
                            if activate:
                                doc.setdefault("features", tomlkit.table())[
                                    "token_budget"
                                ] = True
                            new = tomlkit.dumps(doc).encode()
                            expect = current
                            servers[MCP[client]] = server
                            if activate:
                                expect.setdefault("features", {})["token_budget"] = True
                            if tomllib.loads(new.decode()) != expect:
                                raise ValueError("TOML 合并后校验失败")
                        changes[path] = (raw, new)
                    continue
                servers[MCP[client]] = server
            if dump(current) != before:
                changes[path] = (raw, dump(current))
    return changes


def target_of(link):
    if not os.path.lexists(link):
        return None
    if not link.is_symlink():
        raise ValueError(
            f"已有普通文件或目录，不覆盖 {link}。请按指南先备份并移开旧安装。"
        )
    target = Path(os.readlink(link))
    if os.name == "nt":
        # os.readlink returns a substitution path (often with a verbatim prefix).
        return link.resolve()
    return target


def validate_links(home, desired, old):
    for link in desired:
        before = target_of(link)
        if before is not None and before != old.get(link):
            raise ValueError(f"已有其他软链，不接管 {link}")
        if before is None and link in old:
            raise ValueError(f"已有链接缺失，请核对后再修复 {link}")
        if (
            link.parent.resolve() != link.parent
            and not link.parent.resolve().is_relative_to(home.resolve())
        ):
            raise ValueError(f"链接父目录指向用户目录之外 {link.parent}")


def set_link(path, target, expected):
    if target_of(path) != expected:
        raise ValueError(f"链接已变化，保留原状 {path}")
    if target is None:
        path.unlink()
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if expected is None:
            path.symlink_to(target, target_is_directory=True)
        else:
            # Windows cannot atomically replace a directory symlink.
            if os.name == "nt":
                path.unlink()
                try:
                    path.symlink_to(target, target_is_directory=True)
                except OSError:
                    path.symlink_to(expected, target_is_directory=True)
                    raise
            else:
                tmp = path.with_name(".mp-" + uuid.uuid4().hex)
                tmp.symlink_to(target, target_is_directory=True)
                try:
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            raise ValueError(
                "Windows 无符号链接权限。打开设置 → 搜索「开发人员模式」→ 查看并决定是否启用 → 重新运行安装。受管电脑请联系管理员。"
            ) from error
        raise


def commit(home, options, release, changes, previous, *, activated=False):
    base = root(home)
    desired = links(home, release, options)
    old = (
        links(home, base / previous["release"], previous["options"]) if previous else {}
    )
    validate_links(home, desired, old)
    modified = {p: t for p, t in desired.items() if old.get(p) != t}
    if (
        not changes
        and not modified
        and not (activated and not previous.get("activated"))
    ):
        return
    journal = base / "backups" / uuid.uuid4().hex
    journal.mkdir(mode=0o700, parents=True)
    entries = []
    for i, (p, (before, after)) in enumerate(changes.items()):
        if before is not None:
            atomic(journal / str(i), before)
        entries.append(dict(path=str(p), prior=digest(before), after=digest(after)))
    state = dict(
        schema=1,
        installed_at=time.time(),
        release=str(release.relative_to(base)),
        options=options,
        journal=journal.name,
        activated=activated or bool(previous and previous.get("activated")),
    )
    atomic(journal / "changes.json", dump(dict(previous=previous, files=entries)))
    undo = []
    try:
        for path, target in modified.items():
            if not target.is_dir():
                raise ValueError(f"链接目标缺失 {target}")
            set_link(path, target, old.get(path))
            undo.append((path, old.get(path), target))
        for path, (before, after) in changes.items():
            if raw_file(path) != before:
                raise ValueError(f"配置被其他进程修改，请退出客户端再重试 {path}")
            atomic(path, after)
            undo.append((path, before, after))
            load(path)
        atomic(base / "installed.json", dump(state))
    except BaseException:
        for path, before, after in reversed(undo):
            if isinstance(after, Path):
                set_link(path, before, after)
            elif raw_file(path) == after:
                if before is None:
                    path.unlink()
                else:
                    atomic(path, before)
        raise
    print("变更备份", journal)


def undo_registration(home, path, original, current, state):
    """Undo only entries installed by this transaction. Preserve live client state."""
    if current is None:
        raise ValueError(f"配置已被移除 {path}")
    if path.suffix == ".toml":
        import tomlkit

        doc = tomlkit.parse(current.decode("utf-8-sig"))
        old = tomllib.loads((original or b"").decode("utf-8-sig"))
    else:
        doc = json.loads(current)
        old = json.loads(original or b"{}")
    client = "codex" if path.parent == home / ".codex" else "claude"
    hooks, server = registration(home, client, state["options"])
    hp, cp, key = targets(home, client)
    if path == hp:
        if client == "codex" and os.name == "nt":
            legacy = registration(home, client, state["options"], legacy=True)[0]
            if all(
                group in old.get("hooks", {}).get(event, [])
                for event, (group,) in legacy.items()
            ):
                if not repair_legacy_hooks(doc, hooks, legacy):
                    raise ValueError("Windows 钩子已变化，请核对备份后手动合并")
                return dump(doc)
        for event, groups in hooks.items():
            for group in groups:
                if group in old.get("hooks", {}).get(event, []):
                    continue
                active = doc.get("hooks", {}).get(event, [])
                if active.count(group) != 1:
                    raise ValueError(f"{event} 规则已变化，请核对备份后手动合并")
                active.remove(group)
                if not active and event not in old.get("hooks", {}):
                    doc["hooks"].pop(event)
        if not doc.get("hooks") and "hooks" not in old:
            doc.pop("hooks", None)
    elif path == cp:
        name = MCP[client]
        if name not in old.get(key, {}):
            if doc.get(key, {}).get(name) != server:
                raise ValueError(f"{name} 已被修改，请手动合并备份")
            del doc[key][name]
            if not doc[key] and key not in old:
                del doc[key]
        if client == "codex" and state["activated"]:
            prior = old.get("features", {})
            if doc.get("features", {}).get("token_budget") is not True:
                raise ValueError("token_budget 已被修改，请核对回退点")
            if "token_budget" in prior:
                doc["features"]["token_budget"] = prior["token_budget"]
            else:
                del doc["features"]["token_budget"]
                if not doc["features"] and "features" not in old:
                    del doc["features"]
    if path.suffix == ".toml":
        new = tomlkit.dumps(doc).encode()
        tomllib.loads(new.decode())
        return new
    return dump(doc)


def rollback(home, state):
    base = root(home)
    journal = base / "backups" / state["journal"]
    record = load(journal / "changes.json")
    previous = record["previous"]
    allowed = {p for c in state["options"]["clients"] for p in targets(home, c)[:2]}
    restore = {}
    for i, item in enumerate(record["files"]):
        path = Path(item["path"])
        if path not in allowed:
            raise ValueError("不识别的回退路径")
        current = raw_file(path)
        original = (
            (journal / str(i)).read_bytes() if item["prior"] is not None else None
        )
        if digest(original) != item["prior"]:
            raise ValueError("备份校验失败")
        if digest(current) != item["after"]:
            original = undo_registration(home, path, original, current, state)
        restore[path] = (current, original)
    active = links(home, base / state["release"], state["options"])
    prior = (
        links(home, base / previous["release"], previous["options"]) if previous else {}
    )
    validate_links(home, active, active)
    if not all(t.is_dir() for t in prior.values()):
        raise ValueError("上一版本缺失，取消回退")
    undo = []
    try:
        for path, (current, data) in restore.items():
            if raw_file(path) != current:
                raise ValueError("配置被其他进程修改，请重试")
            if data is None:
                path.unlink()
            else:
                atomic(path, data)
            undo.append((path, current, data))
        for path, target in active.items():
            if prior.get(path) != target:
                set_link(path, prior.get(path), target)
                undo.append((path, target, prior.get(path)))
        if previous:
            atomic(base / "installed.json", dump(previous))
        else:
            (base / "installed.json").unlink()
    except BaseException:
        for path, before, after in reversed(undo):
            if isinstance(before, Path):
                set_link(path, before, after)
            elif raw_file(path) == after:
                atomic(path, before)
        raise
    print("已回退上一批注册，保留版本目录、备份与数据。")
