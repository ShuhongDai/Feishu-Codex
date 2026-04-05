"""
Slash command parsing and handling.
Returns the reply text to send back to the user.
"""

import asyncio
import os
import shlex
import subprocess
from typing import Optional, Tuple

from bot_config import CODEX_CLI, DEFAULT_CWD
from session_store import SessionStore, scan_cli_sessions

PLUGINS_DIR = os.path.expanduser("~/.codex/plugins")


VALID_MODES = {
    "default": "只读模式，执行高风险操作前会停下来确认",
    "acceptEdits": "允许在工作区内编辑，危险操作仍会受限",
    "plan": "只规划不执行命令或修改文件",
    "bypassPermissions": "工作区内自动执行，不再询问",
    "dontAsk": "同 bypassPermissions",
}

MODE_ALIASES = {
    "bypass": "bypassPermissions",
    "accept": "acceptEdits",
    "auto": "bypassPermissions",
}

MODEL_ALIASES = {
    "gpt5": "gpt-5.4",
    "mini": "gpt-5.4-mini",
    "codex": "gpt-5-codex",
}

HELP_TEXT = """\
📖 **可用命令**

**Bot 管理：**
`/help` — 显示此帮助
`/stop` — 停止当前正在运行的任务
`/new` 或 `/clear` — 开始新 session
`/resume` — 查看历史 sessions / `/resume [序号]` 恢复
`/model [名称]` — 切换模型（gpt5 / mini / codex 或完整 ID）
`/mode [模式]` — 切换权限模式（default / plan / acceptEdits / bypassPermissions）
`/send [内容]` — 兼容旧接口，将内容作为普通消息发给 Codex
`/status` — 显示当前 session 信息
`/cd [路径]` — 切换工具执行的工作目录
`/ls [路径]` — 查看当前工作目录下的文件/目录
`/workspace` 或 `/ws` — 保存/切换群组工作空间

**查看能力：**
`/skills` — 列出已安装的 Codex Skills
`/mcp` — 列出已配置的 MCP Servers
`/usage` — 查看 Codex CLI 用量说明


**Codex Skills（直接转发给 Codex 执行）：**
`/commit` — 提交代码
其他 `/xxx` — 自动转发给 Codex 处理

**MCP 工具：** 已配置的 MCP servers 自动可用，直接对话即可调用。

**发送任意普通消息即可与 Codex 对话。**\
"""


def parse_command(text: str) -> Optional[Tuple[str, str]]:
    """
    Try to parse a slash command.
    Return (command, args) or None when the input is not a command.
    """
    text = text.strip()
    if not text.startswith("/"):
        return None
    parts = text[1:].split(None, 1)
    cmd = parts[0].lower()
    args = parts[1].strip() if len(parts) > 1 else ""
    return cmd, args


                               
BOT_COMMANDS = {
    "help", "h", "new", "clear", "resume", "model", "mode", "status", "cd", "ls",
    "workspace", "ws", "skills", "mcp", "usage", "stop",
}


async def _build_session_list(user_id: str, chat_id: str, store: SessionStore, cli_all: list[dict] | None = None) -> list[dict]:
    """Build the merged, deduplicated, and sorted session list, excluding the current session.
    Both /resume listing and /resume N selection use this helper so indexing stays consistent."""
    cur_sid = (await store.get_current_raw(user_id, chat_id)).get("session_id")

    if cli_all is None:
        cli_all = scan_cli_sessions(30)
    cli_preview_map = {s["session_id"]: s for s in cli_all}

    feishu_sessions = [
        {**s, "source": "feishu"} for s in await store.list_sessions(user_id, chat_id)
    ]
    for s in feishu_sessions:
        cli_info = cli_preview_map.get(s["session_id"])
        if cli_info and cli_info.get("preview"):
            s["preview"] = cli_info["preview"]

    feishu_ids = {s["session_id"] for s in feishu_sessions}
    cli_sessions = [
        s for s in cli_all
        if s["session_id"] not in feishu_ids and len(s.get("preview", "")) > 5
    ]
    all_sessions = feishu_sessions + cli_sessions

    seen = set()
    if cur_sid:
        seen.add(cur_sid)
    deduped = []
    for s in all_sessions:
        sid = s["session_id"]
        if sid not in seen:
            seen.add(sid)
            deduped.append(s)

    deduped.sort(key=lambda s: s.get("started_at", ""), reverse=True)
    return deduped[:15]


def _strip_md(text: str) -> str:
    """Strip markdown formatting and collapse the text into a single plain-text line."""
    text = " ".join(text.split())
    while text.startswith("#"):
        text = text.lstrip("#").lstrip()
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = text.replace("<", "").replace(">", "")
    return text.strip()


async def _format_session_list(user_id: str, chat_id: str, store: SessionStore):
    """Build the historical session list with one button per session. Return either dict(text, buttons) or str."""
    from session_store import _clean_preview

    cur = await store.get_current_raw(user_id, chat_id)
    cur_sid = cur.get("session_id")

    cli_all = scan_cli_sessions(30)
    cli_preview_map = {s["session_id"]: s for s in cli_all}
    all_sessions = await _build_session_list(user_id, chat_id, store, cli_all=cli_all)

    if not cur_sid and not all_sessions:
        return "暂无历史 sessions。"

                               
    summaries = {}
    missing = []
    all_sids = [cur_sid] if cur_sid else []
    all_sids += [s["session_id"] for s in all_sessions]
    for sid in all_sids:
        cached = store.get_summary(user_id, sid)
        if cached:
            summaries[sid] = cached
        else:
            missing.append(sid)
    if missing:
        for sid in missing[:5]:
            asyncio.create_task(store._bg_generate_summary(user_id, sid))

    def _desc(sid: str, preview_raw: str) -> str:
        s = summaries.get(sid, "")
        if s:
            s = _strip_md(s)
            return s if len(s) <= 30 else s[:28] + ".."
        p = _clean_preview(preview_raw or "")
        if not p:
            return "（无预览）"
        p = _strip_md(p)
        return p if len(p) <= 30 else p[:28] + ".."

    def _fmt_time(raw: str) -> str:
        t = raw[:16].replace("T", " ")
        if len(t) >= 16:
            t = t[5:16].replace("-", "/")
        return t

                   
    lines = []
    if cur_sid:
        cli_info = cli_preview_map.get(cur_sid)
        preview = (cli_info.get("preview") if cli_info and cli_info.get("preview")
                   else cur.get("preview") or "")
        lines.append(f"当前：{_desc(cur_sid, preview)} ({_fmt_time(cur.get('started_at', ''))})")

    lines.append(f"共 {len(all_sessions)} 个历史会话")

                
    buttons = []
    for s in all_sessions[:10]:
        sid = s["session_id"]
        preview = s.get("preview", "")
        desc = _desc(sid, preview)
        time_str = _fmt_time(s.get("started_at", ""))
        buttons.append({
            "text": f"{desc} ({time_str})",
            "value": {"action": "resume_session", "sid": sid, "cid": chat_id},
        })

    if buttons:
        return {"text": "\n".join(lines), "buttons": buttons}
    return "\n".join(lines)


def _list_skills(chat_id: str = ""):
    """Scan skills under ~/.codex/skills and ~/.codex/plugins and return dict(text, buttons) or str."""
    skills = []
                     
    if os.path.isdir(PLUGINS_DIR):
        for root, _, files in os.walk(PLUGINS_DIR):
            for fname in files:
                if fname != "SKILL.md":
                    continue
                fpath = os.path.join(root, fname)
                name = os.path.basename(os.path.dirname(fpath))
                desc = _read_skill_desc(fpath)
                skills.append((name, desc))

    skills_dir = os.path.expanduser("~/.codex/skills")
    if os.path.isdir(skills_dir):
        for entry in os.listdir(skills_dir):
            skill_md = os.path.join(skills_dir, entry, "SKILL.md")
            if os.path.isfile(skill_md):
                desc = _read_skill_desc(skill_md)
                skills.append((entry, desc))

    if not skills:
        return "暂无已安装的 skills。"

    skills.sort(key=lambda x: x[0])
        
    seen = set()
    unique = []
    for name, desc in skills:
        if name not in seen:
            seen.add(name)
            unique.append((name, desc))

    buttons = [
        {"text": f"/{name}", "value": {"action": "reply", "reply": f"/{name}", "cid": chat_id}}
        for name, desc in unique[:15]
    ]
    return {
        "text": f"🛠 **可用 Skills** ({len(unique)} 个)",
        "buttons": buttons,
    }


def _read_skill_desc(fpath: str) -> str:
    """Extract the description field from a skill or command markdown file."""
    try:
        with open(fpath, encoding="utf-8") as f:
            in_frontmatter = False
            for line in f:
                line = line.strip()
                if line == "---" and not in_frontmatter:
                    in_frontmatter = True
                    continue
                if line == "---" and in_frontmatter:
                    break
                if in_frontmatter and line.startswith("description:"):
                    return line[len("description:"):].strip().strip('"')
    except OSError:
        pass
    return ""


def _get_usage() -> str:
    return (
        "📊 **Codex 用量**\n\n"
        "当前版本还没有稳定的本地 `/usage` 接口可直接读取套餐额度。\n"
        "如果后续 Codex CLI 暴露官方用量命令，这里可以再补上。"
    )



def _list_mcp() -> str:
    """Run `codex mcp list` and return the configured MCP servers."""
    try:
        result = subprocess.run(
            [CODEX_CLI, "mcp", "list"],
            capture_output=True, text=True, timeout=10,
        )
        output = result.stdout.strip()
    except Exception as e:
        return f"❌ 获取 MCP 列表失败：{e}"

    if not output:
        return "暂无已配置的 MCP servers。\n\n用 `codex mcp add` 在终端添加。"

    return f"🔌 **已配置的 MCP Servers**\n\n{output}"


async def _list_directory(user_id: str, chat_id: str, store: SessionStore, args: str) -> str:
    cur = await store.get_current_raw(user_id, chat_id)
    base_dir = cur.get("cwd", DEFAULT_CWD)
    raw_target = args.strip()

    if not raw_target:
        target = base_dir
        display_target = "."
    elif os.path.isabs(raw_target):
        target = os.path.expanduser(raw_target)
        display_target = target
    else:
        target = os.path.abspath(os.path.join(base_dir, os.path.expanduser(raw_target)))
        display_target = raw_target

    if not os.path.exists(target):
        return f"❌ 路径不存在：`{display_target}`\n当前工作目录：`{base_dir}`"

    if not os.path.isdir(target):
        return f"❌ 目标不是目录：`{display_target}`"

    try:
        entries = []
        with os.scandir(target) as it:
            for entry in it:
                suffix = "/" if entry.is_dir() else ""
                entries.append((not entry.is_dir(), entry.name.lower(), f"`{entry.name}{suffix}`"))
    except OSError as e:
        return f"❌ 读取目录失败：{e}"

    entries.sort()
    preview = [item[2] for item in entries[:50]]
    hidden_count = max(0, len(entries) - len(preview))

    lines = [
        "📁 **目录内容**",
        f"请求路径：`{display_target}`",
        f"绝对路径：`{target}`",
    ]
    if not preview:
        lines.append("（空目录）")
        return "\n".join(lines)

    lines.append("")
    lines.extend(preview)
    if hidden_count:
        lines.append("")
        lines.append(f"…… 还有 {hidden_count} 项未显示")
    return "\n".join(lines)


async def _format_workspace_list(user_id: str, chat_id: str, store: SessionStore):
    cur = await store.get_current_raw(user_id, chat_id)
    current_name = cur.get("workspace", "")
    current_cwd = cur.get("cwd", "~")
    workspaces = store.list_workspaces(user_id)

    lines = ["🗂 **工作空间**"]
    lines.append(f"当前：`{current_name or '（未命名）'}` → `{current_cwd}`")

    buttons = []
    if workspaces:
        for name, path in workspaces.items():
            marker = " ✓" if name == current_name else ""
            buttons.append({
                "text": f"📁 {name}{marker}",
                "value": {"action": "run_cmd", "cmd": f"/ws use {name}", "cid": chat_id},
            })

    if buttons:
        lines.append(f"已保存 {len(workspaces)} 个，点击切换：")
        return {"text": "\n".join(lines), "buttons": buttons}

    lines.append("还没有已保存的工作空间。")
    lines.append("`/ws save 名称 [路径]` 保存")
    return "\n".join(lines)


async def _restart_session_for_new_cwd(user_id: str, chat_id: str, store: SessionStore) -> str:
    """Codex resume is tied to the previous workspace, so changing directories starts a fresh session automatically."""
    cur = await store.get_current_raw(user_id, chat_id)
    if not cur.get("session_id"):
        return ""
    old_title = await store.new_session(user_id, chat_id)
    if old_title:
        return f"\n已自动开始新 session（上个会话：「{old_title}」）"
    return "\n已自动开始新 session，以匹配新的工作目录。"


async def _handle_workspace_command(
    args: str,
    user_id: str,
    chat_id: str,
    store: SessionStore,
) -> str:
    if not args:
        return await _format_workspace_list(user_id, chat_id, store)

    try:
        parts = shlex.split(args)
    except ValueError as e:
        return f"❌ 参数解析失败：{e}"

    if not parts:
        return await _format_workspace_list(user_id, chat_id, store)

    action = parts[0].lower()

    if action in {"list", "ls"}:
        return await _format_workspace_list(user_id, chat_id, store)

    if action in {"save", "add"}:
        if len(parts) < 2:
            return "⚠️ 用法：`/ws save 名称 [路径]`"
        name = parts[1]
        path = (await store.get_current_raw(user_id, chat_id)).get("cwd", DEFAULT_CWD)
        if len(parts) >= 3:
            path = os.path.expanduser(parts[2])
        if not os.path.isdir(path):
            return f"❌ 路径不存在：`{path}`"
        await store.save_workspace(user_id, name, path)
        return f"✅ 已保存工作空间 `{name}` → `{path}`"

    if action == "use":
        if len(parts) != 2:
            return "⚠️ 用法：`/ws use 名称`"
        name = parts[1]
        path = await store.bind_workspace(user_id, chat_id, name)
        if not path:
            return f"❌ 未找到工作空间：`{name}`，先用 `/ws save {name} 路径` 保存。"
        restart_note = await _restart_session_for_new_cwd(user_id, chat_id, store)
        return (
            f"✅ 当前群组已绑定工作空间 `{name}`\n"
            f"工作目录：`{path}`\n"
            f"{restart_note or '如需清空旧上下文，可继续发送 `/new`。'}"
        )

    if action == "set":
        if len(parts) != 2:
            return "⚠️ 用法：`/ws set 路径`"
        path = os.path.expanduser(parts[1])
        if not os.path.isdir(path):
            return f"❌ 路径不存在：`{path}`"
        old_name = (await store.get_current_raw(user_id, chat_id)).get("workspace", "")
        await store.set_cwd(user_id, chat_id, path)
        restart_note = await _restart_session_for_new_cwd(user_id, chat_id, store)
        suffix = "，并解除原工作空间绑定" if old_name else ""
        return f"✅ 当前群组工作目录已切换为 `{path}`{suffix}{restart_note}"

    if action in {"remove", "delete", "rm"}:
        if len(parts) != 2:
            return "⚠️ 用法：`/ws remove 名称`"
        name = parts[1]
        if not await store.delete_workspace(user_id, name):
            return f"❌ 未找到工作空间：`{name}`"
        return f"✅ 已删除工作空间 `{name}`"

    return (
        f"❌ 未知子命令：`{action}`\n"
        "可用：`list`、`save`、`use`、`set`、`remove`"
    )


async def handle_command(
    cmd: str,
    args: str,
    user_id: str,
    chat_id: str,
    store: SessionStore,
) -> Optional[str]:
    """Handle a command and return reply text. Return None when the command should be forwarded to Codex."""

    if cmd not in BOT_COMMANDS:
        return None                                            

    if cmd == "ws":
        cmd = "workspace"

    if cmd in ("help", "h"):
        return HELP_TEXT

    elif cmd in ("new", "clear"):
                                         
        new_mode = None
        if args:
            alias = MODE_ALIASES.get(args.lower(), args)
            if alias in VALID_MODES:
                new_mode = alias

        old_title = await store.new_session(user_id, chat_id)
        if new_mode:
            await store.set_permission_mode(user_id, chat_id, new_mode)

        cur = await store.get_current(user_id, chat_id)
        parts = []
        if old_title:
            parts.append(f"✅ 已开始新 session。\n上个会话：「{old_title}」")
        else:
            parts.append("✅ 已开始新 session。")
        parts.append(f"当前模式：**{cur.permission_mode}**")
        return {
            "text": "\n".join(parts),
            "buttons": [
                {"text": "📋 规划", "value": {"action": "set_mode", "mode": "plan", "cid": chat_id}},
                {"text": "✏️ 接受编辑", "value": {"action": "set_mode", "mode": "acceptEdits", "cid": chat_id}},
                {"text": "🚀 全自动", "value": {"action": "set_mode", "mode": "bypassPermissions", "cid": chat_id}},
                {"text": "🔒 需确认", "value": {"action": "set_mode", "mode": "default", "cid": chat_id}},
            ],
        }

    elif cmd == "resume":
        if not args:
            return await _format_session_list(user_id, chat_id, store)
                                        
        try:
            idx = int(args) - 1
            all_sessions = await _build_session_list(user_id, chat_id, store)
            if 0 <= idx < len(all_sessions):
                args = all_sessions[idx]["session_id"]
            else:
                return f"❌ 序号 {int(args)} 超出范围（共 {len(all_sessions)} 条）。"
        except ValueError:
            pass                      
        session_id, old_title = await store.resume_session(user_id, chat_id, args)
        if not session_id:
            return f"❌ 未找到 session：`{args}`，用 `/resume` 查看列表。"
                             
        name = store.get_summary(user_id, session_id) or f"#{session_id[:8]}"
        reply = f"✅ 已恢复会话「{name}」，继续对话吧。"
        if old_title:
            reply += f"\n上个会话：「{old_title}」"
        return reply

    elif cmd == "model":
        if not args:
            cur = await store.get_current(user_id, chat_id)
            return {
                "text": f"当前模型：**{cur.model}**",
                "buttons": [
                    {"text": "🧠 GPT-5.4", "value": {"action": "run_cmd", "cmd": "/model gpt5", "cid": chat_id}},
                    {"text": "⚡ Mini", "value": {"action": "run_cmd", "cmd": "/model mini", "cid": chat_id}},
                    {"text": "🛠 Codex", "value": {"action": "run_cmd", "cmd": "/model codex", "cid": chat_id}},
                ],
            }
        model = MODEL_ALIASES.get(args.lower(), args)
        await store.set_model(user_id, chat_id, model)
        return f"✅ 已切换模型为 `{model}`"

    elif cmd == "status":
        cur = await store.get_current_raw(user_id, chat_id)
        sid = cur.get("session_id") or "（新 session）"
        model = cur.get("model", "未知")
        cwd = cur.get("cwd", "~")
        workspace = cur.get("workspace") or "（未绑定）"
        started = cur.get("started_at", "")[:16].replace("T", " ")
        mode = cur.get("permission_mode") or "acceptEdits"
        return (
            f"📊 **当前 Session 状态**\n"
            f"Thread ID: `{sid}`\n"
            f"模型: `{model}`\n"
            f"权限模式: `{mode}`\n"
            f"工作空间: `{workspace}`\n"
            f"工作目录: `{cwd}`\n"
            f"开始时间: {started}"
        )

    elif cmd == "mode":
        if not args:
            cur = await store.get_current(user_id, chat_id)
            return {
                "text": f"当前模式：**{cur.permission_mode}**\n{VALID_MODES.get(cur.permission_mode, '')}",
                "buttons": [
                    {"text": "📋 规划", "value": {"action": "set_mode", "mode": "plan", "cid": chat_id}},
                    {"text": "✏️ 接受编辑", "value": {"action": "set_mode", "mode": "acceptEdits", "cid": chat_id}},
                    {"text": "🚀 全自动", "value": {"action": "set_mode", "mode": "bypassPermissions", "cid": chat_id}},
                    {"text": "🔒 需确认", "value": {"action": "set_mode", "mode": "default", "cid": chat_id}},
                ],
            }
        mode = MODE_ALIASES.get(args.lower(), args)
        if mode not in VALID_MODES:
            return f"❌ 未知模式：`{args}`\n可选：{', '.join(f'`{m}`' for m in VALID_MODES)}"
        await store.set_permission_mode(user_id, chat_id, mode)
        return f"✅ 已切换为 **{mode}** — {VALID_MODES[mode]}"

    elif cmd == "cd":
        if not args:
            return "⚠️ 用法：`/cd [路径]`"
        path = os.path.expanduser(args)
        if not os.path.isdir(path):
            return f"❌ 路径不存在：`{path}`"
        old_name = (await store.get_current_raw(user_id, chat_id)).get("workspace", "")
        await store.set_cwd(user_id, chat_id, path)
        restart_note = await _restart_session_for_new_cwd(user_id, chat_id, store)
        suffix = "，并解除原工作空间绑定" if old_name else ""
        return f"✅ 工作目录已切换为 `{path}`{suffix}{restart_note}"

    elif cmd == "ls":
        return await _list_directory(user_id, chat_id, store, args)

    elif cmd == "workspace":
        return await _handle_workspace_command(args, user_id, chat_id, store)

    elif cmd == "skills":
        return _list_skills(chat_id)

    elif cmd == "mcp":
        return _list_mcp()

    elif cmd == "usage":
        return _get_usage()

    elif cmd == "stop":
        return "⏹ /stop 命令在消息队列外处理，如果看到这条说明当前没有运行中的任务。"

    else:
        return None                       
