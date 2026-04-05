"""
Run the local codex CLI via subprocess and parse its --json output.
"""

import asyncio
import json
import os
import shutil
from typing import Callable, Optional

from bot_config import CODEX_CLI, PERMISSION_MODE, SESSIONS_DIR

IDLE_TIMEOUT = 300                 


MODE_ARGS = {
                                                       
                                   
    "default": ["-s", "read-only"],
    "acceptEdits": ["-s", "workspace-write"],
    "plan": ["-s", "read-only"],
    "bypassPermissions": ["-s", "workspace-write"],
    "dontAsk": ["-s", "workspace-write"],
}

PLAN_PREFIX = (
    "当前处于 plan 模式。只做分析和规划，不要运行命令、调用工具、修改文件。"
    "请给出可执行的方案，并等待用户确认后再继续。"
)
TMP_CODEX_HOME = os.path.join("/tmp", "feishu-codex", "codex-home")
SAFE_PROCESS_CWD = os.path.expanduser("~")

SOURCE_CODEX_HOME = os.path.expanduser(
    os.getenv("SOURCE_CODEX_HOME") or os.getenv("CODEX_HOME") or "~/.codex"
)
_RUNTIME_CODEX_HOME = (
    os.path.expanduser(os.getenv("FEISHU_CODEX_HOME"))
    if os.getenv("FEISHU_CODEX_HOME")
    else None
)

SYNC_FILES = [
    "auth.json",
    "config.toml",
    "models_cache.json",
    "session_index.jsonl",
    "history.jsonl",
    "feishu.json",
    "version.json",
]

SYNC_DIRS = [
    "archived_sessions",
    "skills",
    "plugins",
    "vendor_imports",
    "mcp-servers",
    "rules",
]


async def _fire_callback(cb, *args):
    if cb is None:
        return
    if asyncio.iscoroutinefunction(cb):
        await cb(*args)
    else:
        cb(*args)


def _normalize_message(message: str, permission_mode: Optional[str]) -> str:
    if permission_mode == "plan":
        return f"{PLAN_PREFIX}\n\n用户消息：\n{message}"
    return message


def _ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def _runtime_home_root(preferred_path: Optional[str] = None, prefer_tmp: bool = False) -> str:
    candidates = []
    if preferred_path:
        candidates.append(preferred_path)
    else:
        default_candidates = [
            os.path.join(SESSIONS_DIR, "codex-home"),
            TMP_CODEX_HOME,
        ]
        if prefer_tmp:
            default_candidates.reverse()
        candidates.extend(default_candidates)

    seen = set()
    for candidate in candidates:
        normalized = os.path.realpath(os.path.expanduser(candidate))
        if normalized in seen:
            continue
        seen.add(normalized)
        try:
            return _ensure_dir(normalized)
        except OSError:
            continue
    raise RuntimeError("无法创建 Codex 运行目录")


def _sync_if_exists(src: str, dst: str):
    if os.path.isfile(src):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    elif os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)


def _prepare_runtime_codex_home(
    preferred_path: Optional[str] = None,
    prefer_tmp: bool = False,
) -> str:
    target_home = _runtime_home_root(preferred_path=preferred_path, prefer_tmp=prefer_tmp)

    for name in SYNC_FILES:
        _sync_if_exists(
            os.path.join(SOURCE_CODEX_HOME, name),
            os.path.join(target_home, name),
        )

    for name in SYNC_DIRS:
        _sync_if_exists(
            os.path.join(SOURCE_CODEX_HOME, name),
            os.path.join(target_home, name),
        )

                                                  
    for name in ["shell_snapshots", "sqlite", "cache", "logs", "archived_sessions"]:
        os.makedirs(os.path.join(target_home, name), exist_ok=True)

    return target_home


def _is_permission_error(stderr_text: str) -> bool:
    if not stderr_text:
        return False
    lowered = stderr_text.lower()
    return "operation not permitted" in lowered or "permission denied" in lowered


def _is_tmp_runtime_home(path: Optional[str]) -> bool:
    if not path:
        return False
    real = os.path.realpath(path)
    return real == "/private/tmp" or real.startswith("/private/tmp/") or real == "/tmp" or real.startswith("/tmp/")


def _combine_error_detail(stderr_text: str, event_errors: list[str]) -> str:
    parts = []
    seen = set()

    for value in [stderr_text, *event_errors]:
        text = (value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        parts.append(text)

    return "\n".join(parts).strip()


def _build_command(
    session_id: Optional[str],
    model: Optional[str],
    cwd: Optional[str],
    permission_mode: Optional[str],
) -> list[str]:
    mode = permission_mode or PERMISSION_MODE
    cmd = [CODEX_CLI, "exec", "--json", "--skip-git-repo-check"]

    if cwd:
        cmd += ["-C", cwd]
    cmd += MODE_ARGS.get(mode, MODE_ARGS["acceptEdits"])

    if model:
        cmd += ["-m", model]

    if session_id:
        cmd += ["resume", session_id]

    return cmd


async def run_codex(
    message: str,
    session_id: Optional[str] = None,
    model: Optional[str] = None,
    cwd: Optional[str] = None,
    permission_mode: Optional[str] = None,
    on_text_chunk: Optional[Callable[[str], None]] = None,
    on_tool_use: Optional[Callable[[str, dict], None]] = None,
    on_process_start: Optional[Callable[[asyncio.subprocess.Process], None]] = None,
) -> tuple[str, Optional[str], bool]:
    """
    Run the codex CLI and parse JSONL output.

    Returns:
        (full_response_text, new_session_id, used_fresh_session_fallback)
    """

    async def _run_once(
        active_session_id: Optional[str],
        codex_home: Optional[str],
    ) -> tuple[str, Optional[str], int, str]:
        workspace_cwd = cwd or SAFE_PROCESS_CWD
        cmd = _build_command(
            session_id=active_session_id,
            model=model,
            cwd=workspace_cwd,
            permission_mode=permission_mode,
        )

        env = os.environ.copy()
        env.pop("CLAUDECODE", None)
        if codex_home:
            env["CODEX_HOME"] = codex_home

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=SAFE_PROCESS_CWD,
            env=env,
            limit=10 * 1024 * 1024,
        )

        await _fire_callback(on_process_start, proc)

        payload = _normalize_message(message, permission_mode)
        proc.stdin.write((payload + "\n").encode())
        await proc.stdin.drain()
        proc.stdin.close()

        final_text = ""
        new_session_id = active_session_id
        emitted_messages = 0
        event_errors = []

        while True:
            try:
                raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=IDLE_TIMEOUT)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError(f"Codex 执行超时（{IDLE_TIMEOUT}秒无输出），已终止进程")

            if not raw_line:
                break

            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue

            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue

            event_type = data.get("type")

            if event_type == "thread.started":
                sid = data.get("thread_id")
                if sid:
                    new_session_id = sid
                continue

            if event_type == "error":
                message_text = (data.get("message") or "").strip()
                if message_text:
                    event_errors.append(message_text)
                continue

            if event_type == "turn.failed":
                message_text = (
                    (data.get("error") or {}).get("message")
                    or data.get("message")
                    or ""
                ).strip()
                if message_text:
                    event_errors.append(message_text)
                continue

            if event_type in {"item.started", "item.completed"}:
                item = data.get("item", {})
                item_type = item.get("type", "")
                if item_type == "agent_message":
                    text = (item.get("text") or "").strip()
                    if text:
                        final_text = text
                        prefix = "" if emitted_messages == 0 else "\n\n"
                        emitted_messages += 1
                        await _fire_callback(on_text_chunk, prefix + text)
                elif item_type:
                    await _fire_callback(on_tool_use, item_type, item)

        stderr_output = await proc.stderr.read()
        await proc.wait()
        stderr_text = stderr_output.decode("utf-8", errors="replace").strip()
        return final_text, new_session_id, proc.returncode, _combine_error_detail(stderr_text, event_errors)

    global _RUNTIME_CODEX_HOME

    active_codex_home = _RUNTIME_CODEX_HOME
    if active_codex_home and not os.path.isdir(active_codex_home):
        active_codex_home = await asyncio.to_thread(
            _prepare_runtime_codex_home,
            active_codex_home,
        )
        _RUNTIME_CODEX_HOME = active_codex_home
    final_text, new_session_id, returncode, stderr_text = await _run_once(session_id, active_codex_home)
    used_fresh_session_fallback = False

                                                           
    if returncode != 0 and not final_text and _is_permission_error(stderr_text) and active_codex_home is None:
        runtime_home = await asyncio.to_thread(_prepare_runtime_codex_home)
        _RUNTIME_CODEX_HOME = runtime_home
        print(f"[run_codex] permission error detected, retrying with runtime CODEX_HOME={runtime_home}", flush=True)
        final_text, new_session_id, returncode, stderr_text = await _run_once(session_id, _RUNTIME_CODEX_HOME)
        active_codex_home = _RUNTIME_CODEX_HOME

                                                       
    if (
        returncode != 0
        and not final_text
        and _is_permission_error(stderr_text)
        and active_codex_home
        and not _is_tmp_runtime_home(active_codex_home)
    ):
        tmp_runtime_home = await asyncio.to_thread(
            _prepare_runtime_codex_home,
            TMP_CODEX_HOME,
        )
        _RUNTIME_CODEX_HOME = tmp_runtime_home
        print(
            f"[run_codex] permission error persisted, retrying with tmp CODEX_HOME={tmp_runtime_home}",
            flush=True,
        )
        final_text, new_session_id, returncode, stderr_text = await _run_once(session_id, _RUNTIME_CODEX_HOME)

                                     
    if session_id and returncode != 0 and not final_text:
        print("[run_codex] resume failed, retrying with fresh session", flush=True)
        final_text, new_session_id, returncode, stderr_text = await _run_once(None, _RUNTIME_CODEX_HOME)
        used_fresh_session_fallback = True

    if returncode != 0:
        detail = stderr_text or "no stderr"
        if final_text:
            detail += f" (partial output length={len(final_text)})"
            return final_text, new_session_id, used_fresh_session_fallback
        raise RuntimeError(f"codex exited with code {returncode}: {detail}")

    return final_text, new_session_id, used_fresh_session_fallback
