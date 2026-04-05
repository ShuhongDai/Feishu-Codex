"""
Feishu x Codex bot.
Receives private and group messages through the Feishu WebSocket connection and answers through the local codex CLI.

Start with: python main.py
"""

import asyncio
import json
import re
import sys
import os
import errno
import threading
import time
import traceback
from http.server import HTTPServer, BaseHTTPRequestHandler
import types

                      
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1.model import P2ImMessageReceiveV1
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        P2CardActionTrigger, P2CardActionTriggerResponse, CallBackToast,
    )
except ModuleNotFoundError:
    class _DummyBuilder:
        def app_id(self, *_args, **_kwargs):
            return self

        def app_secret(self, *_args, **_kwargs):
            return self

        def log_level(self, *_args, **_kwargs):
            return self

        def event_handler(self, *_args, **_kwargs):
            return self

        def register_p2_im_message_receive_v1(self, *_args, **_kwargs):
            return self

        def register_p2_card_action_trigger(self, *_args, **_kwargs):
            return self

        def build(self):
            return self

    class _DummyClient:
        @staticmethod
        def builder():
            return _DummyBuilder()

    class _DummyWsClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return None

    lark = types.SimpleNamespace(
        Client=_DummyClient,
        LogLevel=types.SimpleNamespace(INFO="INFO"),
        ws=types.SimpleNamespace(Client=_DummyWsClient),
        EventDispatcherHandler=types.SimpleNamespace(builder=lambda *_a, **_k: _DummyBuilder()),
    )

    class P2ImMessageReceiveV1:
        pass

    class P2CardActionTrigger:
        pass

    class P2CardActionTriggerResponse:
        def __init__(self):
            self.toast = None

    class CallBackToast:
        def __init__(self):
            self.type = ""
            self.content = ""

import bot_config as config
from feishu_client import FeishuClient
from session_store import SessionStore, generate_summary, _write_custom_title
from commands import parse_command, handle_command
from codex_runner import run_codex
from run_control import ActiveRun, ActiveRunRegistry, stop_run

                                                   

MAX_UPTIME = 4 * 3600                   
_start_time = time.time()
_last_event = time.time()


def _watchdog():
    """Background watchdog that exits on unhealthy states so the supervisor can restart the process."""
    while True:
        time.sleep(300)            
        uptime = time.time() - _start_time
        idle = time.time() - _last_event

        if uptime > MAX_UPTIME:
            print(f"[watchdog] 运行 {uptime/3600:.1f}h，定时重启刷新连接", flush=True)
            os._exit(0)

        print(f"[watchdog] uptime={uptime/3600:.1f}h idle={idle/60:.0f}min", flush=True)


                                                            

_ws_loop = None                                      

lark_client = lark.Client.builder()\
    .app_id(config.FEISHU_APP_ID)\
    .app_secret(config.FEISHU_APP_SECRET)\
    .log_level(lark.LogLevel.INFO)\
    .build()

feishu = FeishuClient(lark_client, app_id=config.FEISHU_APP_ID, app_secret=config.FEISHU_APP_SECRET)
store = SessionStore()
_active_runs = ActiveRunRegistry()
_LAST_TARGET_FILE = os.path.join(os.path.dirname(store.SESSIONS_FILE), "last_target.json")
_recent_target = {
    "open_id": "",
    "chat_id": "",
    "is_group": False,
    "message_id": "",
    "seen_at": 0.0,
}

                                         
_chat_locks: dict[str, asyncio.Lock] = {}
_MAX_CHAT_LOCKS = 200          


                                                           

async def _announce_stopped_run(active_run: ActiveRun):
    try:
        await feishu.update_card(active_run.card_msg_id, "⏹ 已停止当前任务")
    except Exception as exc:
        print(f"[warn] update stopped card failed: {exc}", flush=True)


async def _announce_interrupted(active_run: ActiveRun):
    try:
        await feishu.update_card(active_run.card_msg_id, "⏹ 已被新消息打断")
    except Exception:
        pass


async def _handle_stop_command(sender_open_id: str) -> str:
    active_run = _active_runs.get_run(sender_open_id)
    if active_run is None:
        return "当前没有正在运行的任务"
    if active_run.stop_requested:
        return "正在停止当前任务，请稍候"
    stopped = await stop_run(
        _active_runs,
        sender_open_id,
        on_stopped=_announce_stopped_run,
    )
    if not stopped:
        return "当前没有正在运行的任务"
    return "已发送停止请求"


def _save_recent_target():
    try:
        os.makedirs(os.path.dirname(_LAST_TARGET_FILE), exist_ok=True)
        tmp = _LAST_TARGET_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_recent_target, f, ensure_ascii=False)
        os.replace(tmp, _LAST_TARGET_FILE)
    except OSError:
        pass


def _load_recent_target():
    try:
        with open(_LAST_TARGET_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return

    if not isinstance(data, dict):
        return

    open_id = str(data.get("open_id") or "").strip()
    chat_id = str(data.get("chat_id") or "").strip()
    if not open_id and not chat_id:
        return

    _recent_target.update({
        "open_id": open_id,
        "chat_id": chat_id,
        "is_group": bool(data.get("is_group")),
        "message_id": str(data.get("message_id") or ""),
        "seen_at": float(data.get("seen_at") or 0.0),
    })


def _remember_recent_target(user_id: str, chat_id: str, is_group: bool, message_id: str = ""):
    _recent_target.update({
        "open_id": user_id,
        "chat_id": chat_id,
        "is_group": is_group,
        "message_id": message_id,
        "seen_at": time.time(),
    })
    _save_recent_target()


def _chat_last_activity(chat_data: dict) -> str:
    timestamps = []

    current = chat_data.get("current")
    if isinstance(current, dict):
        started_at = current.get("started_at")
        if isinstance(started_at, str) and started_at:
            timestamps.append(started_at)

    for item in chat_data.get("history", []):
        if not isinstance(item, dict):
            continue
        started_at = item.get("started_at")
        if isinstance(started_at, str) and started_at:
            timestamps.append(started_at)

    return max(timestamps, default="")


def _resolve_target_from_store() -> tuple[str, str] | None:
    env_open_id = str(
        os.getenv("DEFAULT_NOTIFY_OPEN_ID")
        or os.getenv("FEISHU_NOTIFY_OPEN_ID")
        or ""
    ).strip()
    if env_open_id:
        return "open_id", env_open_id

    candidates = []
    for user_id, user_data in getattr(store, "_data", {}).items():
        if not isinstance(user_data, dict):
            continue

        legacy_current = user_data.get("current")
        if isinstance(legacy_current, dict):
            legacy_chat = {
                "current": legacy_current,
                "history": user_data.get("history", []),
            }
            candidates.append((1, _chat_last_activity(legacy_chat), "open_id", user_id))

        for chat_key, chat_data in user_data.items():
            if chat_key in {"current", "history", "summaries", "workspaces"}:
                continue
            if not isinstance(chat_data, dict):
                continue
            if "current" not in chat_data and "history" not in chat_data:
                continue

            target_type = "open_id" if chat_key == "private" else "chat_id"
            target_id = user_id if target_type == "open_id" else chat_key
            candidates.append((1 if target_type == "open_id" else 0, _chat_last_activity(chat_data), target_type, target_id))

    if not candidates:
        return None

    _, _, target_type, target_id = max(candidates, key=lambda item: (item[0], item[1]))
    return target_type, target_id


def _resolve_http_send_target(payload: dict) -> tuple[str, str]:
    open_id = str(payload.get("open_id") or payload.get("user_id") or "").strip()
    chat_id = str(payload.get("chat_id") or "").strip()

    if open_id:
        return "open_id", open_id
    if chat_id:
        return "chat_id", chat_id
    if _recent_target.get("open_id"):
        return "open_id", _recent_target["open_id"]
    store_target = _resolve_target_from_store()
    if store_target:
        return store_target
    raise ValueError("缺少目标。请提供 `open_id` 或 `chat_id`，或先在飞书里和机器人说一句话。")


def _run_async_from_http(coro):
    if _ws_loop and _ws_loop.is_running():
        future = asyncio.run_coroutine_threadsafe(coro, _ws_loop)
        return future.result(timeout=20)
    return asyncio.run(coro)


def _compose_http_send_text(payload: dict) -> str:
    text = str(payload.get("text") or payload.get("content") or "").strip()
    title = str(payload.get("title") or "").strip()
    body = str(payload.get("body") or "").strip()
    as_card = bool(payload.get("card"))

    if text:
        return text
    if title and body:
        if as_card:
            return f"**{title}**\n\n{body}"
        return f"{title}\n\n{body}"
    if body:
        return body
    if title:
        return title
    raise ValueError("缺少 `text` 或 `body` 字段。")


async def _handle_http_send(payload: dict) -> dict:
    text = _compose_http_send_text(payload)
    target_type, target_id = _resolve_http_send_target(payload)
    as_card = bool(payload.get("card"))

    if target_type == "chat_id":
        if as_card:
            message_id = await feishu.send_card_to_chat(target_id, content=text, loading=False)
        else:
            message_id = await feishu.send_text_to_chat(target_id, text)
    else:
        if as_card:
            message_id = await feishu.send_card_to_user(target_id, content=text, loading=False)
        else:
            message_id = await feishu.send_text_to_user(target_id, text)

    return {
        "ok": True,
        "target_type": target_type,
        "target": target_id,
        "message_id": message_id,
    }


_load_recent_target()


                                                   

_COMMAND_MENU_GROUPS = [
    ("**会话**", [
        {"text": "🆕 新会话",      "value": {"action": "run_cmd", "cmd": "/new"}},
        {"text": "📋 新会话(规划)", "value": {"action": "run_cmd", "cmd": "/new plan"}},
        {"text": "📂 恢复会话",    "value": {"action": "run_cmd", "cmd": "/resume"}},
        {"text": "⏹ 停止任务",     "value": {"action": "run_cmd", "cmd": "/stop"}},
    ]),
    ("**配置**", [
        {"text": "🔄 切模型",      "value": {"action": "run_cmd", "cmd": "/model"}},
        {"text": "⚙️ 切模式",      "value": {"action": "run_cmd", "cmd": "/mode"}},
        {"text": "📁 工作空间",    "value": {"action": "run_cmd", "cmd": "/ws"}},
    ]),
    ("**查看**", [
        {"text": "📊 状态",        "value": {"action": "run_cmd", "cmd": "/status"}},
        {"text": "📈 用量",        "value": {"action": "run_cmd", "cmd": "/usage"}},
        {"text": "🛠 Skills",      "value": {"action": "run_cmd", "cmd": "/skills"}},
        {"text": "🔌 MCP",         "value": {"action": "run_cmd", "cmd": "/mcp"}},
        {"text": "📄 目录",        "value": {"action": "run_cmd", "cmd": "/ls"}},
        {"text": "❓ 帮助",        "value": {"action": "run_cmd", "cmd": "/help"}},
    ]),
]


async def _show_command_menu(user_id: str, chat_id: str, is_group: bool, msg_id: str):
    """Show the grouped command menu without going through the queue lock."""
    elements = []
    for title, buttons in _COMMAND_MENU_GROUPS:
        elements.append({"tag": "markdown", "content": title})
        columns = []
        for btn in buttons:
            value = {**btn["value"], "cid": chat_id}
            columns.append({
                "tag": "column",
                "width": "auto",
                "elements": [{
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": btn["text"]},
                    "type": "default",
                    "size": "small",
                    "name": f"menu_{btn['value']['cmd'].replace('/', '').replace(' ', '_')}",
                    "value": value,
                    "behaviors": [{"type": "callback", "value": value}],
                }],
            })
        elements.append({"tag": "column_set", "flex_mode": "flow", "columns": columns})
    try:
        if is_group:
            card_id = await feishu.reply_card(msg_id, content="⚡ 快捷命令", loading=False)
        else:
            card_id = await feishu.send_card_to_user(user_id, content="⚡ 快捷命令", loading=False)
        await feishu.update_card_elements(card_id, elements)
    except Exception as e:
        print(f"[error] 命令菜单发送失败: {e}", flush=True)


                                                       

def extract_chat_info(event: P2ImMessageReceiveV1) -> tuple[str, str, bool]:
    """
    Extract user_id, chat_id, and is_group from message event.

    Returns:
        (user_id, chat_id, is_group)
        - For private chat: chat_id = user_id
        - For group chat: chat_id = group's chat_id
    """
    sender = event.event.sender
    user_id = sender.sender_id.open_id

    message = event.event.message
    chat_type = message.chat_type
    chat_id_raw = message.chat_id

    is_group = (chat_type == "group")

    if is_group:
        chat_id = chat_id_raw
    else:
        chat_id = user_id

    return user_id, chat_id, is_group


async def handle_message_async(event: P2ImMessageReceiveV1):
    """Handle a single Feishu message asynchronously."""
    msg = event.event.message
    print(f"[收到消息] type={msg.message_type} chat={msg.chat_type}", flush=True)

                                                               
    user_id, chat_id, is_group = extract_chat_info(event)
    _remember_recent_target(user_id, chat_id, is_group, getattr(msg, "message_id", ""))
    print(f"[Chat Info] user={user_id[:8]}... chat={chat_id[:8]}... is_group={is_group}", flush=True)

                                   
    if msg.message_type == "text":
        try:
            _text = json.loads(msg.content).get("text", "").strip()
        except Exception:
            _text = ""
                       
        if is_group:
            for m in (getattr(msg, 'mentions', None) or []):
                k = getattr(m, 'key', '')
                if k:
                    _text = _text.replace(k, '').strip()

        if _text.lower() in ("/stop", "/stop") or _text.strip().endswith("/stop"):
            reply = await _handle_stop_command(user_id)
            if is_group:
                await feishu.reply_card(msg.message_id, content=reply, loading=False)
            else:
                await feishu.send_card_to_user(user_id, content=reply, loading=False)
            return

                             
        if _text == "/":
            await _show_command_menu(user_id, chat_id, is_group, msg.message_id)
            return

                    
    if is_group:
        mentions = getattr(msg, 'mentions', None) or []
        if not mentions:
            return                  

                                         
    active = _active_runs.get_run(user_id)
    if active and not active.stop_requested:
        print(f"[打断] 新消息到达，自动停止当前任务", flush=True)
        await stop_run(_active_runs, user_id, on_stopped=_announce_interrupted)

                                    
    if chat_id not in _chat_locks:
                                          
        if len(_chat_locks) >= _MAX_CHAT_LOCKS:
                                           
            idle = [k for k, v in _chat_locks.items() if not v.locked()]
            for k in idle[:len(idle) // 2]:
                del _chat_locks[k]
        _chat_locks[chat_id] = asyncio.Lock()
    lock = _chat_locks[chat_id]

    async with lock:
        try:
            await _process_message(user_id, chat_id, is_group, msg)
        except Exception as e:
            print(f"[error] 消息处理异常: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc(file=sys.stdout)
            sys.stdout.flush()


async def _run_and_display(
    user_id: str, chat_id: str, is_group: bool,
    text: str, card_msg_id: str, session, notify_msg_id: str,
):
    """Run Codex, render the result, and append buttons when choices are detected. Shared by message handling and button replies."""
    active_run = _active_runs.start_run(user_id, card_msg_id)

    accumulated = ""
    tool_history: list[str] = []
    ask_options: list[tuple[str, str]] = []                          
    plan_exited = False                         
    last_push_time = 0.0
    push_failures = 0
    _PUSH_INTERVAL = 0.4
    _MAX_STREAM_DISPLAY = 2500

    async def push(content: str):
        nonlocal push_failures
        if push_failures >= 3:
            return
        try:
            await feishu.update_card(card_msg_id, content)
            push_failures = 0
        except Exception as push_err:
            push_failures += 1
            print(f"[warn] push 失败 ({push_failures}/3): {push_err}", flush=True)

    def _build_display() -> str:
        parts = []
        if tool_history:
            parts.append("\n".join(tool_history[-5:]))
        if accumulated:
            if parts:
                parts.append("")
            d = accumulated
            if len(d) > _MAX_STREAM_DISPLAY:
                d = "...\n\n" + d[-_MAX_STREAM_DISPLAY:]
            parts.append(d)
        return "\n".join(parts) if parts else "⏳ 思考中..."

    async def on_tool_use(name: str, inp: dict):
        nonlocal accumulated, last_push_time, plan_exited
        if name.lower() == "exitplanmode":
            plan_exited = True
            return
        if name.lower() == "enterplanmode":
            if session.permission_mode != "plan":
                print(f"[Plan] EnterPlanMode 检测到，切换为 plan", flush=True)
                await store.set_permission_mode(user_id, chat_id, "plan")
            return
        if name.lower() == "enterworktree" and inp:
            wt_name = inp.get("name", "")
            if wt_name:
                print(f"[Worktree] 进入 worktree: {wt_name}", flush=True)
            return
        if name.lower() == "exitworktree":
            print(f"[Worktree] 退出 worktree", flush=True)
            return
        if name.lower() == "askuserquestion":
            question = inp.get("question", inp.get("text", ""))
            if question:
                accumulated += f"\n\n❓ **等待回复：**\n{question}"
                detected = _extract_options(question)
                if detected:
                    ask_options.clear()
                    ask_options.extend(detected)
                await push(_build_display())
                return
        tool_line = _format_tool(name, inp)
        if inp and tool_history:
            tool_history[-1] = tool_line
        else:
            tool_history.append(tool_line)
        await push(_build_display())
        last_push_time = time.time()

    async def on_text_chunk(chunk: str):
        nonlocal accumulated, last_push_time
        accumulated += chunk
        now = time.time()
        if now - last_push_time >= _PUSH_INTERVAL:
            await push(_build_display())
            last_push_time = now

    codex_msg = text
    try:
        print(f"[run_codex] 开始调用...", flush=True)
        full_text, new_session_id, used_fresh_session_fallback = await run_codex(
            message=codex_msg,
            session_id=session.session_id,
            model=session.model,
            cwd=session.cwd,
            permission_mode=session.permission_mode,
            on_text_chunk=on_text_chunk,
            on_tool_use=on_tool_use,
            on_process_start=lambda proc: _active_runs.attach_process(user_id, proc),
        )
        print(f"[run_codex] 完成, session={new_session_id}", flush=True)
    except Exception as e:
        if active_run.stop_requested:
            return
        print(f"[error] Codex 运行失败: {type(e).__name__}: {e}", flush=True)
        traceback.print_exc()
        try:
            await feishu.update_card(card_msg_id, f"❌ Codex 执行出错：{type(e).__name__}: {e}")
        except Exception:
            pass
        return
    finally:
        _active_runs.clear_run(user_id, active_run)

                      
                                                            
    final = full_text or accumulated or "（无输出）"
    if used_fresh_session_fallback:
        final = (
            "⚠️ 检测到工作目录已变化，旧会话无法继续。"
            "本次已自动切换到新 session。\n\n" + final
        )
    options = _extract_options(final) or ask_options
    card_patched = False
    try:
        if options:
            buttons = [
                {"text": display, "value": {"reply": value, "cid": chat_id}}
                for display, value in options
            ]
                               
            short = all(len(b["text"]) <= 10 for b in buttons)
            await feishu.update_card_with_buttons(card_msg_id, final, buttons, flow=short)
        else:
            await feishu.update_card(card_msg_id, final)
        card_patched = True
    except Exception as e:
        print(f"[error] 卡片更新失败，回退发文本: {e}", flush=True)
        try:
            if is_group and notify_msg_id:
                await feishu.reply_card(notify_msg_id, content=final, loading=False)
            else:
                await feishu.send_text_to_user(user_id, final)
        except Exception as fallback_err:
            print(f"[error] 文本回退也失败: {fallback_err}", flush=True)

    if card_patched:
        try:
            if is_group and notify_msg_id:
                await feishu.reply_text(notify_msg_id, "✅")
            else:
                await feishu.send_text_to_user(user_id, "✅")
        except Exception:
            pass

    if new_session_id:
        await store.on_codex_response(user_id, chat_id, new_session_id, text)

                                
    if plan_exited and session.permission_mode == "plan":
        print(f"[Plan] ExitPlanMode 检测到，切换为 bypassPermissions", flush=True)
        await store.set_permission_mode(user_id, chat_id, "bypassPermissions")
        try:
            notice = "🚀 已退出规划模式，发送任意消息开始执行。"
            if is_group and notify_msg_id:
                await feishu.reply_text(notify_msg_id, notice)
            else:
                await feishu.send_text_to_user(user_id, notice)
        except Exception:
            pass


async def _process_message(user_id: str, chat_id: str, is_group: bool, msg):
    """Handle a message while holding the per-chat lock."""
    print(f"[处理消息] user={user_id[:8]}... chat={chat_id[:8]}... is_group={is_group}", flush=True)
    text = ""
    img_path = None

    if msg.message_type == "text":
        try:
            text = json.loads(msg.content).get("text", "").strip()
        except Exception:
            return
        if not text:
            return

                            
        if is_group:
            mentions = getattr(msg, 'mentions', None) or []
            for mention in mentions:
                key = getattr(mention, 'key', '')
                if key:
                    text = text.replace(key, '').strip()
            if not text:
                return

        print(f"[文本] {text[:50]}", flush=True)

    elif msg.message_type == "image":
        try:
            image_key = json.loads(msg.content).get("image_key", "")
            if not image_key:
                return
            img_path = await feishu.download_image(msg.message_id, image_key)
            text = f"[用户发送了一张图片，路径：{img_path}，请读取并分析这张图片，直接回复用中文]"
        except Exception as e:
            print(f"[error] 下载图片失败: {e}")
            if is_group:
                try:
                    await feishu.reply_card(msg.message_id, content=f"❌ 下载图片失败：{e}", loading=False)
                except Exception:
                    pass
            else:
                await feishu.send_text_to_user(user_id, f"❌ 下载图片失败：{e}")
            return

    else:
        return            

                                                            
    parsed = parse_command(text)
    if parsed:
        cmd, args = parsed
        if cmd == "send":
            if not args:
                reply_text = "⚠️ 用法：`/send [内容]`"
                if is_group:
                    await feishu.reply_card(msg.message_id, content=reply_text, loading=False)
                else:
                    await feishu.send_card_to_user(user_id, content=reply_text, loading=False)
                return
            print("[cmd] /send 兼容命令，转为普通消息", flush=True)
            text = args
        else:
            print(f"[cmd] 执行命令 {cmd}", flush=True)
            reply = await handle_command(cmd, args, user_id, chat_id, store)
            print(f"[cmd] 命令返回 type={type(reply).__name__}", flush=True)
            if reply is not None:
                if isinstance(reply, dict):
                    reply_text, reply_buttons = reply["text"], reply.get("buttons", [])
                else:
                    reply_text, reply_buttons = reply, []

                if reply_buttons:
                    if is_group:
                        card_id = await feishu.reply_card(msg.message_id, content=reply_text, loading=False)
                    else:
                        card_id = await feishu.send_card_to_user(user_id, content=reply_text, loading=False)
                    print(f"[按钮] 卡片已发送 card_id={card_id}, 准备添加 {len(reply_buttons)} 个按钮", flush=True)
                    try:
                        short = all(len(b["text"]) <= 12 for b in reply_buttons)
                        await feishu.update_card_with_buttons(card_id, reply_text, reply_buttons, flow=short)
                        print(f"[按钮] 按钮添加成功", flush=True)
                    except Exception as btn_err:
                        print(f"[按钮] 按钮添加失败: {btn_err}", flush=True)
                else:
                    if is_group:
                        await feishu.reply_card(msg.message_id, content=reply_text, loading=False)
                    else:
                        await feishu.send_card_to_user(user_id, content=reply_text, loading=False)
                return
                                                               

                                                       
    session = await store.get_current(user_id, chat_id)
    print(f"[Codex] session={session.session_id} model={session.model}", flush=True)

                                  
    try:
        if is_group:
            card_msg_id = await feishu.reply_card(msg.message_id, loading=True)
        else:
            card_msg_id = await feishu.send_card_to_user(user_id, loading=True)
        print(f"[卡片] card_msg_id={card_msg_id}", flush=True)
    except Exception as e:
        print(f"[error] 发送占位卡片失败: {e}", flush=True)
        if is_group:
            try:
                await feishu.reply_card(msg.message_id, content=f"❌ 发送消息失败：{e}", loading=False)
            except Exception:
                pass
        else:
            await feishu.send_text_to_user(user_id, f"❌ 发送消息失败：{e}")
        return

    await _run_and_display(user_id, chat_id, is_group, text, card_msg_id, session, msg.message_id)


def _extract_options(text: str) -> list[tuple[str, str]]:
    """Extract reply options from text and return [(button_label, reply_value), ...]."""
    lines = text.strip().split('\n')

                    
    option_lines = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            if option_lines:
                break
            continue
                                                       
        m = re.match(r'^(\d+|[a-zA-Z])[.）\)、]\s*(.+)', line)
        if m:
            option_lines.append((m.group(1), m.group(2).strip()))
        elif option_lines:
            break
        else:
            break
    option_lines.reverse()
    if len(option_lines) >= 2:
        return [
            (f"{key}. {desc}" if len(desc) <= 18 else f"{key}. {desc[:16]}..", key)
            for key, desc in option_lines
        ]

             
    tail = "\n".join(lines[-3:]) if len(lines) >= 3 else text
    if re.search(r'\by\b.*\bn\b|Y/N|yes.*no|是/否|确认/取消', tail, re.IGNORECASE):
        return [("Yes", "yes"), ("No", "no")]

    return []


def _format_tool(name: str, inp: dict) -> str:
    """Format progress text for tool execution events."""
    n = name.lower()
    if n in ("bash", "command_execution"):
        cmd = inp.get("command", "")
        if len(cmd) > 80:
            cmd = cmd[:77] + "..."
        return f"🔧 **执行命令：** `{cmd}`" if cmd else f"🔧 **执行命令...**"
    elif n in ("read_file", "read"):
        return f"📄 **读取：** `{inp.get('file_path', inp.get('path', ''))}`"
    elif n in ("write_file", "write"):
        return f"✏️ **写入：** `{inp.get('file_path', inp.get('path', ''))}`"
    elif n in ("edit_file", "edit"):
        return f"✂️ **编辑：** `{inp.get('file_path', inp.get('path', ''))}`"
    elif n in ("glob",):
        return f"🔍 **搜索文件：** `{inp.get('pattern', '')}`"
    elif n in ("grep",):
        return f"🔎 **搜索内容：** `{inp.get('pattern', '')}`"
    elif n == "task":
        return f"🤖 **子任务：** {inp.get('description', inp.get('prompt', '')[:40])}"
    elif n == "webfetch":
        return f"🌐 **抓取网页...**"
    elif n == "websearch":
        return f"🔍 **搜索：** {inp.get('query', '')}"
    else:
        return f"⚙️ **{name}**"


                                               

                                                 

def on_card_action(data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
    """Handle card button clicks for reply options or mode switches."""
    global _last_event
    _last_event = time.time()

    event = data.event
    user_id = event.operator.open_id
    value = event.action.value or {}
    action_type = value.get("action", "")
    chat_id = value.get("cid", user_id)
    clicked_msg_id = event.context.open_message_id if event.context else None

            
    if action_type == "set_mode":
        mode = value.get("mode", "")
        if mode:
            asyncio.ensure_future(_handle_set_mode(user_id, chat_id, mode, clicked_msg_id))
        resp = P2CardActionTriggerResponse()
        toast = CallBackToast()
        toast.type = "success"
        toast.content = f"已切换: {mode}"
        resp.toast = toast
        return resp

                           
    if action_type == "run_cmd":
        cmd_text = value.get("cmd", "")
        if cmd_text and _ws_loop:
            asyncio.ensure_future(_handle_menu_command(user_id, chat_id, cmd_text, clicked_msg_id))
        resp = P2CardActionTriggerResponse()
        toast = CallBackToast()
        toast.type = "info"
        toast.content = cmd_text
        resp.toast = toast
        return resp

            
    if action_type == "resume_session":
        sid = value.get("sid", "")
        if sid:
            asyncio.ensure_future(_handle_resume_session(user_id, chat_id, sid, clicked_msg_id))
        resp = P2CardActionTriggerResponse()
        toast = CallBackToast()
        toast.type = "info"
        toast.content = "正在恢复..."
        resp.toast = toast
        return resp

                      
    reply_text = value.get("reply", "")
    if reply_text:
        print(f"[按钮] user={user_id[:8]}... reply={reply_text}", flush=True)
        asyncio.ensure_future(_handle_button_reply(user_id, chat_id, reply_text, clicked_msg_id))

    resp = P2CardActionTriggerResponse()
    toast = CallBackToast()
    toast.type = "info"
    toast.content = f"已发送: {reply_text}"
    resp.toast = toast
    return resp


async def _handle_menu_command(user_id: str, chat_id: str, cmd_text: str, card_msg_id: str):
    """Run a command triggered from the command menu and update the card."""
    is_group = (chat_id != user_id)
    parsed = parse_command(cmd_text)
    if not parsed:
        return
    cmd, args = parsed

                
    if cmd == "stop":
        reply_text = await _handle_stop_command(user_id)
        if card_msg_id:
            try:
                await feishu.update_card(card_msg_id, reply_text)
            except Exception:
                pass
        return

    reply = await handle_command(cmd, args, user_id, chat_id, store)
    if reply is None:
        return

    if isinstance(reply, dict):
        reply_text, reply_buttons = reply["text"], reply.get("buttons", [])
    else:
        reply_text, reply_buttons = reply, []

    if card_msg_id:
        try:
            if reply_buttons:
                short = all(len(b["text"]) <= 12 for b in reply_buttons)
                await feishu.update_card_with_buttons(card_msg_id, reply_text, reply_buttons, flow=short)
            else:
                await feishu.update_card(card_msg_id, reply_text)
        except Exception as e:
            print(f"[error] 菜单命令卡片更新失败: {e}", flush=True)


async def _handle_resume_session(user_id: str, chat_id: str, session_id: str, card_msg_id: str):
    """Resume a historical session from a card button."""
    sid, old_title = await store.resume_session(user_id, chat_id, session_id)
    if not sid:
        print(f"[resume] 未找到 session: {session_id[:8]}", flush=True)
        return
    print(f"[resume] 已恢复 session: {sid[:8]}", flush=True)
    if card_msg_id:
        try:
            name = store.get_summary(user_id, sid) or f"#{sid[:8]}"
            text = f"✅ 已恢复会话「{name}」，继续对话吧。"
            if old_title:
                text += f"\n上个会话：「{old_title}」"
            await feishu.update_card(card_msg_id, text)
        except Exception:
            pass


async def _handle_set_mode(user_id: str, chat_id: str, mode: str, card_msg_id: str):
    """Switch the permission mode from a card button."""
    from commands import VALID_MODES
    await store.set_permission_mode(user_id, chat_id, mode)
    desc = VALID_MODES.get(mode, "")
    print(f"[模式切换] user={user_id[:8]}... mode={mode}", flush=True)
    if card_msg_id:
        try:
            await feishu.update_card(card_msg_id, f"✅ 已切换为 **{mode}**\n{desc}")
        except Exception:
            pass


async def _handle_button_reply(user_id: str, chat_id: str, text: str, clicked_msg_id: str):
    """Handle a reply button click using the normal lock and Codex flow."""
    is_group = (chat_id != user_id)

              
    active = _active_runs.get_run(user_id)
    if active and not active.stop_requested:
        await stop_run(_active_runs, user_id, on_stopped=_announce_interrupted)

    if chat_id not in _chat_locks:
        if len(_chat_locks) >= _MAX_CHAT_LOCKS:
            idle = [k for k, v in _chat_locks.items() if not v.locked()]
            for k in idle[:len(idle) // 2]:
                del _chat_locks[k]
        _chat_locks[chat_id] = asyncio.Lock()
    lock = _chat_locks[chat_id]

    async with lock:
        try:
            session = await store.get_current(user_id, chat_id)
            try:
                if is_group and clicked_msg_id:
                    card_msg_id = await feishu.reply_card(clicked_msg_id, loading=True)
                else:
                    card_msg_id = await feishu.send_card_to_user(user_id, loading=True)
            except Exception as e:
                print(f"[error] 按钮回复占位卡片失败: {e}", flush=True)
                return
            await _run_and_display(
                user_id, chat_id, is_group, text,
                card_msg_id, session, clicked_msg_id or "",
            )
        except Exception as e:
            print(f"[error] 按钮回复处理异常: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc(file=sys.stdout)


                                               

def on_message_receive(data: P2ImMessageReceiveV1) -> None:
    """
    Synchronous callback entry from the Feishu SDK.
    ws.Client owns the asyncio loop, so work is scheduled onto that loop here.
    """
    global _last_event, _ws_loop
    _last_event = time.time()
    if _ws_loop is None:
        _ws_loop = asyncio.get_event_loop()
    asyncio.ensure_future(handle_message_async(data))


                                                 

class _CardCallbackHandler(BaseHTTPRequestHandler):
    """HTTP handler for Feishu card action callbacks."""

    def do_POST(self):
        if self.path.rstrip("/") == "/send":
            return self._handle_send()

        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body)
        except Exception:
            self._respond(400, {"error": "bad json"})
            return

                   
        if data.get("type") == "url_verification":
            self._respond(200, {"challenge": data.get("challenge", "")})
            return

        event = data.get("event", {})
        operator = event.get("operator", {})
        user_id = operator.get("open_id", "")
        action = event.get("action", {})
        value = action.get("value", {})
        context = event.get("context", {})

        action_type = value.get("action", "")
        chat_id = value.get("cid", user_id)
        clicked_msg_id = context.get("open_message_id", "")

        print(f"[HTTP回调] user={user_id[:8]}... action={action_type or 'reply'}", flush=True)

        if action_type == "set_mode":
            mode = value.get("mode", "")
            if mode and _ws_loop:
                asyncio.run_coroutine_threadsafe(
                    _handle_set_mode(user_id, chat_id, mode, clicked_msg_id),
                    _ws_loop,
                )
            self._respond(200, {"toast": {"type": "success", "content": f"已切换: {mode}"}})
        elif action_type == "run_cmd":
            cmd_text = value.get("cmd", "")
            if cmd_text and _ws_loop:
                asyncio.run_coroutine_threadsafe(
                    _handle_menu_command(user_id, chat_id, cmd_text, clicked_msg_id),
                    _ws_loop,
                )
            self._respond(200, {"toast": {"type": "info", "content": cmd_text}})
        elif action_type == "resume_session":
            sid = value.get("sid", "")
            if sid and _ws_loop:
                asyncio.run_coroutine_threadsafe(
                    _handle_resume_session(user_id, chat_id, sid, clicked_msg_id),
                    _ws_loop,
                )
            self._respond(200, {"toast": {"type": "info", "content": "正在恢复..."}})
        else:
            reply_text = value.get("reply", "")
            if reply_text and _ws_loop:
                asyncio.run_coroutine_threadsafe(
                    _handle_button_reply(user_id, chat_id, reply_text, clicked_msg_id),
                    _ws_loop,
                )
            self._respond(200, {"toast": {"type": "info", "content": f"已发送: {reply_text}"}})

    def _handle_send(self):
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body or b"{}")
        except Exception:
            self._respond(400, {"error": "bad json"})
            return

        try:
            result = _run_async_from_http(_handle_http_send(data))
        except ValueError as e:
            self._respond(400, {"error": str(e)})
            return
        except Exception as e:
            print(f"[HTTP /send] 失败: {type(e).__name__}: {e}", flush=True)
            self._respond(500, {"error": str(e)})
            return

        print(
            f"[HTTP /send] 已发送 target_type={result['target_type']} target={result['target'][:8]}...",
            flush=True,
        )
        self._respond(200, result)

    def _respond(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass              


                                                       

def _bg_summary_thread():
    """Background worker that scans for unsummarized sessions every 10 minutes and generates summaries."""
    time.sleep(60)                
    while True:
        try:
            unsummarized = store.get_all_unsummarized()
            if unsummarized:
                print(f"[摘要] 发现 {len(unsummarized)} 个未摘要会话", flush=True)
                count = 0
                for user_id, sid in unsummarized[:5]:
                    try:
                        summary = generate_summary(sid)
                        if summary:
                            store._data.setdefault(user_id, {}).setdefault("summaries", {})[sid] = summary
                            _write_custom_title(sid, summary)
                            count += 1
                            print(f"[摘要] #{sid[:8]} → {summary}", flush=True)
                    except Exception as e:
                        print(f"[摘要] #{sid[:8]} 失败: {e}", flush=True)
                    time.sleep(5)                     
                if count:
                    store._save()          
                    print(f"[摘要] 本轮完成 {count}/{len(unsummarized)} 个", flush=True)
        except Exception as e:
            print(f"[摘要] 定时任务异常: {e}", flush=True)
        time.sleep(600)         


class _ReusableHTTPServer(HTTPServer):
    allow_reuse_address = True


def _start_callback_server(port):
    try:
        server = _ReusableHTTPServer(('0.0.0.0', port), _CardCallbackHandler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            raise RuntimeError(
                f"回调端口 {port} 已被占用。"
                f"这通常表示旧的机器人实例还在运行。\n"
                f"先执行 `lsof -nP -iTCP:{port} -sTCP:LISTEN` 找到占用进程，"
                f"停止它后再重启；或者改 `.env` 里的 `CALLBACK_PORT`。"
            ) from e
        raise
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()


def _start_ngrok(port):
    """Start an ngrok tunnel and return the public URL."""
    import subprocess
    import urllib.request

                     
    try:
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=2) as r:
            tunnels = json.loads(r.read())
            for t in tunnels.get("tunnels", []):
                if t.get("proto") == "https":
                    return t["public_url"]
    except Exception:
        pass

                                     
    try:
        ngrok_domain = os.environ.get("NGROK_DOMAIN", "")
        ngrok_cmd = ["ngrok", "http", "--url", ngrok_domain, str(port)] if ngrok_domain else ["ngrok", "http", str(port)]
        subprocess.Popen(
            ngrok_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(3)
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=5) as r:
            tunnels = json.loads(r.read())
            for t in tunnels.get("tunnels", []):
                if t.get("proto") == "https":
                    return t["public_url"]
    except Exception as e:
        print(f"   [warn] ngrok 启动失败: {e}", flush=True)
    return None


                                                              

def main():
    print("🚀 飞书 Codex Bot 启动中...")
    print(f"   App ID      : {config.FEISHU_APP_ID}")
    print(f"   默认模型    : {config.DEFAULT_MODEL}")
    print(f"   默认工作目录: {config.DEFAULT_CWD}")
    print(f"   权限模式    : {config.PERMISSION_MODE}")

                             
    cb_port = config.CALLBACK_PORT
    _start_callback_server(cb_port)
    ngrok_url = _start_ngrok(cb_port)
    if ngrok_url:
        print(f"   卡片回调    : {ngrok_url}/callback")
    else:
        print(f"   卡片回调    : http://localhost:{cb_port}/callback (需启动 ngrok)")

    handler = lark.EventDispatcherHandler.builder("", "")\
        .register_p2_im_message_receive_v1(on_message_receive)\
        .register_p2_card_action_trigger(on_card_action)\
        .build()

    ws_client = lark.ws.Client(
        config.FEISHU_APP_ID,
        config.FEISHU_APP_SECRET,
        event_handler=handler,
        log_level=lark.LogLevel.INFO,
    )

            
    threading.Thread(target=_watchdog, daemon=True).start()
    threading.Thread(target=_bg_summary_thread, daemon=True).start()

    print("✅ 连接飞书 WebSocket 长连接（自动重连）...")
    ws_client.start()                        


if __name__ == "__main__":
    main()
