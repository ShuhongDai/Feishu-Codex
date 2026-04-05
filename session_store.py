import asyncio
import glob
import json
import os
from datetime import datetime
from typing import Optional

from bot_config import SESSIONS_DIR, DEFAULT_MODEL, DEFAULT_CWD, PERMISSION_MODE

CODEX_HOME = os.path.expanduser("~/.codex")
CODEX_SESSION_INDEX = os.path.join(CODEX_HOME, "session_index.jsonl")
CODEX_ARCHIVED_DIR = os.path.join(CODEX_HOME, "archived_sessions")
LEGACY_SESSIONS_FILE = os.path.expanduser("~/.feishu-claude/sessions.json")
SESSIONS_FILE = os.path.join(SESSIONS_DIR, "sessions.json")


def scan_cli_sessions(limit: int = 30) -> list[dict]:
    """
    Scan ~/.codex/session_index.jsonl.
    Return items shaped like {session_id, started_at, cwd, preview, source="terminal"},
    sorted by most recent update time and capped at limit entries.
    """
    sessions = []
    if not os.path.isfile(CODEX_SESSION_INDEX):
        return sessions

    try:
        with open(CODEX_SESSION_INDEX, encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                session_id = data.get("id", "")
                if not session_id:
                    continue
                sessions.append({
                    "session_id": session_id,
                    "started_at": data.get("updated_at", ""),
                    "cwd": "",
                    "preview": (data.get("thread_name") or "").strip(),
                    "source": "terminal",
                })
    except OSError:
        return []

    sessions.sort(key=lambda s: s.get("started_at", ""), reverse=True)
    results = []
    for entry in sessions[:limit]:
        fpath = _find_session_file(entry["session_id"])
        if fpath:
            meta = _parse_session_file(
                fpath,
                entry["session_id"],
                started_at=entry.get("started_at", ""),
                preview=entry.get("preview", ""),
            )
            entry.update({k: v for k, v in meta.items() if v})
        results.append(entry)
    return results


import re

def _clean_preview(text: str) -> str:
    """Clean preview text by removing injected system content."""
                    
    text = re.sub(r'^\[环境：[^\]]*\]\s*', '', text)
                                                                  
    text = re.sub(r'<local-command-caveat>.*?</local-command-caveat>\s*', '', text, flags=re.DOTALL)
                                               
    text = re.sub(r'<system-reminder>.*?</system-reminder>\s*', '', text, flags=re.DOTALL)
                        
    text = re.sub(r'<[a-z_-]+>.*?</[a-z_-]+>\s*', '', text, flags=re.DOTALL)
    return text.strip()


def _parse_session_file(
    fpath: str,
    session_id: str,
    started_at: str = "",
    preview: str = "",
) -> dict:
    """Extract cwd, timestamps, and preview text from a Codex rollout file."""
    result = {
        "session_id": session_id,
        "started_at": started_at,
        "cwd": "",
        "preview": preview,
        "source": "terminal",
    }

    try:
        with open(fpath, encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if data.get("type") == "session_meta":
                    payload = data.get("payload", {})
                    result["cwd"] = payload.get("cwd", result["cwd"])
                    result["started_at"] = payload.get("timestamp", result["started_at"])
    except OSError:
        pass

    if not result["started_at"] and os.path.isfile(fpath):
        result["started_at"] = datetime.fromtimestamp(os.path.getmtime(fpath)).isoformat()
    return result


def _find_session_file(session_id: str) -> Optional[str]:
    """Find the rollout .jsonl file for a session under ~/.codex/archived_sessions/."""
    if not os.path.isdir(CODEX_ARCHIVED_DIR):
        return None
    matches = glob.glob(os.path.join(CODEX_ARCHIVED_DIR, f"*{session_id}.jsonl"))
    if not matches:
        return None
    matches.sort(key=os.path.getmtime, reverse=True)
    return matches[0]


def _extract_conversation_context(fpath: str, max_chars: int = 2000) -> str:
    """Compatibility stub. Codex mode prefers thread_name directly."""
    _ = (fpath, max_chars)
    return ""


def _get_api_token() -> Optional[str]:
    """Compatibility stub. Codex CLI does not need an API token here."""
    return None


def generate_summary(session_id: str, token: Optional[str] = None) -> str:
    """Read thread_name from the Codex session index and use it as the summary."""
    _ = token
    for session in scan_cli_sessions(limit=200):
        if session["session_id"] == session_id:
            return session.get("preview", "")
    return ""


def _write_custom_title(session_id: str, title: str):
    """Compatibility stub. Codex CLI does not expose a stable local rename API yet."""
    _ = (session_id, title)


class Session:
    def __init__(
        self,
        session_id: Optional[str],
        model: str,
        cwd: str,
        permission_mode: str,
        workspace: str = "",
    ):
        self.session_id = session_id
        self.model = model
        self.cwd = cwd
        self.permission_mode = permission_mode
        self.workspace = workspace


class SessionStore:
    def __init__(self, sessions_file: Optional[str] = None):
        self.SESSIONS_FILE = sessions_file or SESSIONS_FILE
        try:
            os.makedirs(os.path.dirname(self.SESSIONS_FILE), exist_ok=True)
        except PermissionError:
            fallback_dir = os.path.join("/tmp", "feishu-codex")
            os.makedirs(fallback_dir, exist_ok=True)
            self.SESSIONS_FILE = os.path.join(fallback_dir, os.path.basename(self.SESSIONS_FILE))
        self._save_lock = asyncio.Lock()                   
        self._data: dict = self._load()
        self._dedup_all_histories()

    def _load(self) -> dict:
        candidates = [self.SESSIONS_FILE]
        if self.SESSIONS_FILE != LEGACY_SESSIONS_FILE:
            candidates.append(LEGACY_SESSIONS_FILE)

        for path in candidates:
            if not os.path.exists(path):
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                continue
        return {}

    def _save(self):
        tmp = self.SESSIONS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.SESSIONS_FILE)                   

    async def _save_async(self):
        """Persist asynchronously with a lock to keep writes atomic."""
        async with self._save_lock:
            tmp = self.SESSIONS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.SESSIONS_FILE)

    async def _bg_generate_summary(self, user_id: str, session_id: str):
        """Generate session summaries in the background without blocking message flow."""
        try:
            summary = await asyncio.to_thread(generate_summary, session_id)
            if summary:
                self._data.setdefault(user_id, {}).setdefault("summaries", {})[session_id] = summary
                await asyncio.to_thread(_write_custom_title, session_id, summary)
                await self._save_async()
        except Exception:
            pass

    def _dedup_all_histories(self):
        """Deduplicate repeated session_id entries across all user histories at startup."""
        changed = False
        for user in self._data.values():
            for chat_data in user.values():
                if not isinstance(chat_data, dict) or "history" not in chat_data:
                    continue
                history = chat_data.get("history", [])
                seen = set()
                cleaned = []
                                              
                for h in reversed(history):
                    sid = h.get("session_id")
                    if sid and sid not in seen:
                        seen.add(sid)
                        cleaned.append(h)
                cleaned.reverse()
                if len(cleaned) != len(history):
                    chat_data["history"] = cleaned
                    changed = True
        if changed:
            self._save()

    def _user(self, user_id: str) -> dict:
        return self._data.setdefault(user_id, {})

    def _default_current(self) -> dict:
        return {
            "session_id": None,
            "model": DEFAULT_MODEL,
            "cwd": DEFAULT_CWD,
            "permission_mode": PERMISSION_MODE,
            "started_at": datetime.now().isoformat(),
            "preview": "",
            "workspace": "",
        }

    def _normalize_chat_key(self, user_id: str, chat_id: str) -> str:
        return "private" if chat_id == user_id else chat_id

    def _ensure_current_defaults(self, current: dict) -> bool:
        changed = False
        defaults = self._default_current()
        for key, value in defaults.items():
            if key not in current:
                current[key] = value
                changed = True
        return changed

    async def _ensure_chat_data(self, user_id: str, chat_id: str) -> dict:
        user = self._user(user_id)
        chat_key = self._normalize_chat_key(user_id, chat_id)
        changed = False

        if chat_key not in user:
                                                          
            if chat_key == "private" and isinstance(user.get("current"), dict):
                user[chat_key] = {
                    "current": user.pop("current"),
                    "history": user.pop("history", []),
                }
            else:
                user[chat_key] = {
                    "current": self._default_current(),
                    "history": [],
                }
            changed = True

        chat_data = user[chat_key]
        if self._ensure_current_defaults(chat_data.setdefault("current", self._default_current())):
            changed = True
        if "history" not in chat_data:
            chat_data["history"] = []
            changed = True

        if changed:
            await self._save_async()

        return chat_data

    def get_summary(self, user_id: str, session_id: str) -> str:
        """Return a cached summary."""
        return self._user(user_id).get("summaries", {}).get(session_id, "")

    def get_all_unsummarized(self) -> list[tuple[str, str]]:
        """Return all (user_id, session_id) pairs that still need summaries."""
        results = []
        for user_id, user_data in self._data.items():
            summaries = user_data.get("summaries", {})
            for chat_key, chat_data in user_data.items():
                if not isinstance(chat_data, dict) or "history" not in chat_data:
                    continue
                cur_sid = chat_data.get("current", {}).get("session_id")
                if cur_sid and not summaries.get(cur_sid):
                    results.append((user_id, cur_sid))
                for h in chat_data.get("history", []):
                    sid = h.get("session_id", "")
                    if sid and not summaries.get(sid):
                        results.append((user_id, sid))
        return results

    async def batch_set_summaries(self, user_id: str, summaries: dict):
        """Cache summaries in batch and persist them."""
        user = self._user(user_id)
        user.setdefault("summaries", {}).update(summaries)
        await self._save_async()

    async def get_current(self, user_id: str, chat_id: str) -> Session:
        """Get current session config for a specific chat"""
        cur = await self.get_current_raw(user_id, chat_id)
        return Session(
            session_id=cur.get("session_id"),
            model=cur.get("model", DEFAULT_MODEL),
            cwd=cur.get("cwd", DEFAULT_CWD),
            permission_mode=cur.get("permission_mode", PERMISSION_MODE),
            workspace=cur.get("workspace", ""),
        )

    async def on_codex_response(self, user_id: str, chat_id: str, new_session_id: str, first_message: str):
        """Update state with the session_id returned by Codex after a response."""
        chat_data = await self._ensure_chat_data(user_id, chat_id)
        cur = chat_data["current"]
        old_id = cur.get("session_id")

        if old_id and old_id != new_session_id:
                                                   
            chat_data["history"] = [h for h in chat_data["history"] if h["session_id"] != old_id]
            chat_data["history"].append({
                "session_id": old_id,
                "started_at": cur.get("started_at", ""),
                "preview": cur.get("preview", ""),
            })
            chat_data["history"] = chat_data["history"][-20:]
            cur["started_at"] = datetime.now().isoformat()
                           
            summaries = self._data[user_id].get("summaries", {})
            if not summaries.get(old_id):
                asyncio.create_task(self._bg_generate_summary(user_id, old_id))

        cur["session_id"] = new_session_id
        if not cur.get("preview"):
            cur["preview"] = _clean_preview(first_message)[:40]
        await self._save_async()

    async def on_claude_response(self, user_id: str, chat_id: str, new_session_id: str, first_message: str):
        """Compatibility wrapper for older callers."""
        await self.on_codex_response(user_id, chat_id, new_session_id, first_message)

    async def new_session(self, user_id: str, chat_id: str) -> str:
        """Start a new session for a specific chat, return old session title"""
        chat_data = await self._ensure_chat_data(user_id, chat_id)
        cur = chat_data["current"]
        old_title = ""

        if cur.get("session_id"):
            old_id = cur["session_id"]
                                                   
            chat_data["history"] = [h for h in chat_data.get("history", []) if h["session_id"] != old_id]
            chat_data["history"].append({
                "session_id": old_id,
                "started_at": cur.get("started_at", ""),
                "preview": cur.get("preview", ""),
            })
            chat_data["history"] = chat_data["history"][-20:]

                                           
            summaries = self._data[user_id].get("summaries", {})
            old_title = summaries.get(old_id, "")
            if not old_title:
                asyncio.create_task(self._bg_generate_summary(user_id, old_id))

                            
        chat_data["current"] = {
            "session_id": None,
            "model": cur.get("model", DEFAULT_MODEL),
            "cwd": cur.get("cwd", DEFAULT_CWD),
            "permission_mode": cur.get("permission_mode", PERMISSION_MODE),
            "started_at": datetime.now().isoformat(),
            "preview": "",
            "workspace": cur.get("workspace", ""),
        }
        await self._save_async()
        return old_title

    async def set_model(self, user_id: str, chat_id: str, model: str):
        """Set model for a specific chat"""
        chat_data = await self._ensure_chat_data(user_id, chat_id)
        chat_data["current"]["model"] = model
        await self._save_async()

    async def set_cwd(self, user_id: str, chat_id: str, cwd: str, workspace_name: Optional[str] = None):
        """Set working directory for a specific chat"""
        chat_data = await self._ensure_chat_data(user_id, chat_id)
        chat_data["current"]["cwd"] = cwd
        chat_data["current"]["workspace"] = workspace_name or ""
        await self._save_async()

    async def set_permission_mode(self, user_id: str, chat_id: str, mode: str):
        """Set permission mode for a specific chat"""
        chat_data = await self._ensure_chat_data(user_id, chat_id)
        chat_data["current"]["permission_mode"] = mode
        await self._save_async()

    async def resume_session(self, user_id: str, chat_id: str, index_or_id: str) -> tuple[Optional[str], str]:
        """Resume a session by 1-based index or session_id and return (session_id, old_title)."""
        if user_id not in self._data:
            return None, ""

        chat_key = self._normalize_chat_key(user_id, chat_id)
        if chat_key not in self._data[user_id]:
            return None, ""

        chat_data = await self._ensure_chat_data(user_id, chat_id)
        history = chat_data.get("history", [])

        try:
            idx = int(index_or_id) - 1
            if 0 <= idx < len(history):
                session_id = history[idx]["session_id"]
            else:
                return None, ""
        except ValueError:
            session_id = index_or_id

                                        
        cur = chat_data["current"]
        old_id = cur.get("session_id")
        old_title = ""
        if old_id and old_id != session_id:
            chat_data["history"] = [h for h in chat_data["history"] if h["session_id"] != old_id]
            chat_data["history"].append({
                "session_id": old_id,
                "started_at": cur.get("started_at", ""),
                "preview": cur.get("preview", ""),
            })
            chat_data["history"] = chat_data["history"][-20:]
                            
            summaries = self._data[user_id].get("summaries", {})
            old_title = summaries.get(old_id, "")
            if not old_title:
                asyncio.create_task(self._bg_generate_summary(user_id, old_id))

                                              
        original_preview = ""
        original_started = ""
        for h in chat_data["history"]:
            if h["session_id"] == session_id:
                original_preview = h.get("preview", "")
                original_started = h.get("started_at", "")
                break
        cur["session_id"] = session_id
        cur["preview"] = original_preview
        cur["started_at"] = original_started or datetime.now().isoformat()
        await self._save_async()
        return session_id, old_title

    async def list_sessions(self, user_id: str, chat_id: str) -> list:
        """List all sessions for a specific chat"""
        if user_id not in self._data:
            return []

        chat_key = self._normalize_chat_key(user_id, chat_id)
        if chat_key not in self._data[user_id]:
            return []

        return list(reversed((await self._ensure_chat_data(user_id, chat_id)).get("history", [])))

    def list_workspaces(self, user_id: str) -> dict[str, str]:
        """List saved workspaces for a user"""
        return dict(sorted(self._user(user_id).get("workspaces", {}).items()))

    async def save_workspace(self, user_id: str, name: str, cwd: str):
        """Save or update a named workspace for a user"""
        user = self._user(user_id)
        user.setdefault("workspaces", {})[name] = cwd
        await self._save_async()

    async def delete_workspace(self, user_id: str, name: str) -> bool:
        """Delete a named workspace and clear active bindings that reference it"""
        user = self._user(user_id)
        workspaces = user.setdefault("workspaces", {})
        if name not in workspaces:
            return False

        del workspaces[name]
        for chat_data in user.values():
            if not isinstance(chat_data, dict) or "current" not in chat_data:
                continue
            if chat_data["current"].get("workspace") == name:
                chat_data["current"]["workspace"] = ""
        await self._save_async()
        return True

    async def bind_workspace(self, user_id: str, chat_id: str, name: str) -> Optional[str]:
        """Bind a saved workspace to the current chat"""
        path = self._user(user_id).get("workspaces", {}).get(name)
        if not path:
            return None
        await self.set_cwd(user_id, chat_id, path, workspace_name=name)
        return path

    async def get_current_raw(self, user_id: str, chat_id: str = None) -> dict:
        """Get raw current session data for a specific chat"""
        if chat_id is None:
            chat_id = user_id

        return (await self._ensure_chat_data(user_id, chat_id))["current"]
