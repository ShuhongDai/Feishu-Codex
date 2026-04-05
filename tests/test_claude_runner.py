import asyncio
import json
import os
import sys

import pytest

os.environ.setdefault("FEISHU_APP_ID", "test_app_id")
os.environ.setdefault("FEISHU_APP_SECRET", "test_app_secret")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import codex_runner
from codex_runner import run_codex


class FakeStdin:
    def __init__(self):
        self.buffer = b""
        self.closed = False

    def write(self, data: bytes):
        self.buffer += data

    async def drain(self):
        return None

    def close(self):
        self.closed = True


class FakeStdout:
    def __init__(self, lines: list[bytes]):
        self._lines = list(lines)
        self._index = 0

    async def readline(self):
        if self._index >= len(self._lines):
            return b""
        line = self._lines[self._index]
        self._index += 1
        return line


class FakeStderr:
    def __init__(self, data: bytes):
        self._data = data

    async def read(self):
        return self._data


class FakeProc:
    def __init__(self, stdout_lines: list[bytes], stderr: bytes = b"", returncode: int = 0):
        self.stdin = FakeStdin()
        self.stdout = FakeStdout(stdout_lines)
        self.stderr = FakeStderr(stderr)
        self.returncode = returncode

    async def wait(self):
        return self.returncode

    def kill(self):
        pass


def test_run_codex_uses_last_agent_message_as_final_text(monkeypatch):
    proc = FakeProc([
        b'{"type":"thread.started","thread_id":"sid_123"}\n',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"Hello"}}\n',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"Hello world"}}\n',
    ])

    async def fake_create_subprocess_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    text, session_id, used_fallback = asyncio.run(run_codex("hi"))

    assert text == "Hello world"
    assert session_id == "sid_123"
    assert used_fallback is False
    assert proc.stdin.buffer.endswith(b"hi\n")
    assert proc.stdin.closed is True


def test_run_codex_returns_partial_output_on_nonzero_exit_with_stderr(monkeypatch):
    """When there's partial output + stderr + nonzero exit, return partial text (don't raise)"""
    proc = FakeProc([
        b'{"type":"item.completed","item":{"type":"agent_message","text":"partial"}}\n',
    ], stderr=b"boom", returncode=1)

    async def fake_create_subprocess_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    text, session_id, used_fallback = asyncio.run(run_codex("hi"))
    assert text == "partial"
    assert used_fallback is False


def test_run_codex_raises_on_nonzero_exit_without_output(monkeypatch):
    """When there's NO output and nonzero exit, raise RuntimeError"""
    proc = FakeProc([], stderr=b"fatal error", returncode=1)

    async def fake_create_subprocess_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    with pytest.raises(RuntimeError, match=r"fatal error"):
        asyncio.run(run_codex("hi"))


def test_run_codex_includes_json_error_event_in_failure_detail(monkeypatch):
    proc = FakeProc([
        b'{"type":"error","message":"temporary upstream failure"}\n',
        b'{"type":"turn.failed","error":{"message":"request failed"}}\n',
    ], stderr=b"", returncode=1)

    async def fake_create_subprocess_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    with pytest.raises(RuntimeError, match=r"temporary upstream failure"):
        asyncio.run(run_codex("hi"))


def test_run_codex_retries_without_resume_on_failure(monkeypatch):
    first = FakeProc([], stderr=b"", returncode=1)
    second = FakeProc([
        b'{"type":"thread.started","thread_id":"sid_new"}\n',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"fresh answer"}}\n',
    ])
    procs = iter([first, second])

    async def fake_create_subprocess_exec(*args, **kwargs):
        return next(procs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    text, session_id, used_fallback = asyncio.run(run_codex("hi", session_id="sid_old"))

    assert text == "fresh answer"
    assert session_id == "sid_new"
    assert used_fallback is True
    assert first.stdin.closed is True
    assert second.stdin.closed is True


def test_run_codex_retries_with_runtime_home_on_permission_error(monkeypatch):
    first = FakeProc([], stderr=b"Error: Operation not permitted (os error 1)", returncode=1)
    second = FakeProc([
        b'{"type":"thread.started","thread_id":"sid_new"}\n',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"fresh answer"}}\n',
    ])
    procs = iter([first, second])

    async def fake_create_subprocess_exec(*args, **kwargs):
        return next(procs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(codex_runner, "_RUNTIME_CODEX_HOME", None)
    monkeypatch.setattr(codex_runner, "_prepare_runtime_codex_home", lambda: "/tmp/feishu-codex/codex-home")

    text, session_id, used_fallback = asyncio.run(run_codex("hi"))

    assert text == "fresh answer"
    assert session_id == "sid_new"
    assert used_fallback is False
    assert codex_runner._RUNTIME_CODEX_HOME == "/tmp/feishu-codex/codex-home"


def test_run_codex_uses_safe_process_cwd_and_workspace_flag(monkeypatch):
    proc = FakeProc([
        b'{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n',
    ])
    captured = {}

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    text, _, _ = asyncio.run(run_codex("hi", cwd="/tmp/example-workspace"))

    assert text == "ok"
    assert captured["kwargs"]["cwd"] == codex_runner.SAFE_PROCESS_CWD
    assert "-C" in captured["args"]
    assert "/tmp/example-workspace" in captured["args"]


def test_run_codex_fires_text_callback_for_agent_messages(monkeypatch):
    """Test that on_text_chunk callback fires for each completed agent message"""
    proc = FakeProc([
        b'{"type":"thread.started","thread_id":"sid_1"}\n',
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "先看看"}}).encode() + b"\n",
        b'{"type":"item.completed","item":{"type":"agent_message","text":"Hello world"}}\n',
    ])

    async def fake_create_subprocess_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    chunks = []

    async def collect_chunk(chunk):
        chunks.append(chunk)

    text, session_id, _ = asyncio.run(
        run_codex("hi", on_text_chunk=collect_chunk)
    )

    assert chunks == ["先看看", "\n\nHello world"]
    assert text == "Hello world"


def test_run_codex_fires_tool_use_callback(monkeypatch):
    """Test that on_tool_use callback fires for tool calls"""
    proc = FakeProc([
        b'{"type":"thread.started","thread_id":"sid_1"}\n',
        b'{"type":"item.started","item":{"type":"command_execution","command":"/bin/zsh -lc ls","status":"in_progress"}}\n',
        b'{"type":"item.completed","item":{"type":"command_execution","command":"/bin/zsh -lc ls","status":"completed","exit_code":0,"aggregated_output":"a\\n"}}\n',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"done"}}\n',
    ])

    async def fake_create_subprocess_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    tool_calls = []

    async def collect_tool(name, inp):
        tool_calls.append((name, inp))

    text, _, _ = asyncio.run(
        run_codex("hi", on_tool_use=collect_tool)
    )

    assert len(tool_calls) == 2
    assert tool_calls[0] == ("command_execution", {"type": "command_execution", "command": "/bin/zsh -lc ls", "status": "in_progress"})
    assert tool_calls[1] == ("command_execution", {"type": "command_execution", "command": "/bin/zsh -lc ls", "status": "completed", "exit_code": 0, "aggregated_output": "a\n"})
