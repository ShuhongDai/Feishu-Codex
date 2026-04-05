"""
Integration tests for the end-to-end message flow.
The Feishu API and Codex CLI are mocked so the full request/response path can be verified.
"""
import asyncio
import json
import os
import sys

import pytest
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

os.environ.setdefault("FEISHU_APP_ID", "test_app_id")
os.environ.setdefault("FEISHU_APP_SECRET", "test_app_secret")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


                                                               

def _make_event(
    user_id: str = "user_001",
    chat_id: str = "user_001",
    chat_type: str = "p2p",
    text: str = "hello",
    message_id: str = "msg_001",
    mentions: list = None,
):
    """Build a fake Feishu message event."""
    event = MagicMock()
    event.event.sender.sender_id.open_id = user_id
    event.event.message.chat_type = chat_type
    event.event.message.chat_id = chat_id
    event.event.message.message_type = "text"
    event.event.message.content = json.dumps({"text": text})
    event.event.message.message_id = message_id
    event.event.message.mentions = mentions
    return event


def _make_codex_output(text: str, session_id: str = "sid_abc123") -> list[bytes]:
    """Build JSONL output lines that mimic the Codex CLI."""
    lines = [
        json.dumps({"type": "thread.started", "thread_id": session_id}).encode() + b"\n",
    ]
    lines.append(json.dumps({
        "type": "item.completed",
        "item": {"id": "item_0", "type": "agent_message", "text": text},
    }).encode() + b"\n")
    return lines


def _make_tool_use_output(
    tool_name: str,
    tool_input: dict,
    result_text: str,
    session_id: str = "sid_abc123",
) -> list[bytes]:
    """Build Codex CLI output that includes tool execution events."""
    lines = [
        json.dumps({"type": "thread.started", "thread_id": session_id}).encode() + b"\n",
        json.dumps({
            "type": "item.started",
            "item": {"id": "item_tool", "type": tool_name, **tool_input, "status": "in_progress"},
        }).encode() + b"\n",
        json.dumps({
            "type": "item.completed",
            "item": {"id": "item_tool", "type": tool_name, **tool_input, "status": "completed", "exit_code": 0},
        }).encode() + b"\n",
        json.dumps({
            "type": "item.completed",
            "item": {"id": "item_msg", "type": "agent_message", "text": result_text},
        }).encode() + b"\n",
    ]
    return lines


class FakeProc:
    """Fake process object returned by asyncio.create_subprocess_exec."""
    def __init__(self, stdout_lines: list[bytes], returncode: int = 0):
        self.stdin = MagicMock()
        self.stdin.write = MagicMock()
        self.stdin.drain = AsyncMock()
        self.stdin.close = MagicMock()
        self._lines = list(stdout_lines)
        self._index = 0
        self.stderr = MagicMock()
        self.stderr.read = AsyncMock(return_value=b"")
        self.returncode = returncode

    @property
    def stdout(self):
        return self

    async def readline(self):
        if self._index >= len(self._lines):
            return b""
        line = self._lines[self._index]
        self._index += 1
        return line

    async def wait(self):
        return self.returncode

    def kill(self):
        pass


                                                     

@pytest.mark.asyncio
async def test_private_chat_full_flow():
    """Full flow for a private chat message, Codex reply, and card update."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()
    event = _make_event(text="你好，帮我看看代码")
    codex_lines = _make_codex_output("代码看起来没问题，测试也通过了。")
    proc = FakeProc(codex_lines)

    card_updates = []

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", return_value=proc):

                            
        mock_feishu.send_card_to_user = AsyncMock(return_value="card_msg_001")
        mock_feishu.update_card = AsyncMock(side_effect=lambda mid, content: card_updates.append(content))
        mock_feishu.send_text_to_user = AsyncMock()

                    
        mock_session = MagicMock()
        mock_session.session_id = None
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

                
    mock_feishu.send_card_to_user.assert_called_once()
    assert mock_feishu.send_card_to_user.call_args[1].get("loading") is True

                        
    assert len(card_updates) > 0
                   
    assert "代码看起来没问题" in card_updates[-1]

                      
    mock_store.on_codex_response.assert_called_once()


@pytest.mark.asyncio
async def test_private_chat_streaming_updates_card():
    """Verify that streaming text produces incremental card updates."""
    from main import handle_message_async, _chat_locks
    import bot_config as config

    _chat_locks.clear()
                                           
    long_text = "x" * (config.STREAM_CHUNK_SIZE * 3)
    event = _make_event(text="写段代码")
    codex_lines = _make_codex_output(long_text)
    proc = FakeProc(codex_lines)

    card_updates = []

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", return_value=proc):

        mock_feishu.send_card_to_user = AsyncMock(return_value="card_001")
        mock_feishu.update_card = AsyncMock(side_effect=lambda mid, content: card_updates.append(content))

        mock_session = MagicMock()
        mock_session.session_id = "existing_sid"
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

                                  
    assert len(card_updates) >= 1, f"Expected >= 1 update, got {len(card_updates)}"


@pytest.mark.asyncio
async def test_send_command_forwards_only_payload_to_codex():
    """`/send xxx` should stay backward compatible and forward only xxx to Codex."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()
    event = _make_event(text="/send 你好啊")
    proc = FakeProc(_make_codex_output("hi"))

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", return_value=proc):

        mock_feishu.send_card_to_user = AsyncMock(return_value="card_msg_001")
        mock_feishu.update_card = AsyncMock()
        mock_feishu.send_text_to_user = AsyncMock()

        mock_session = MagicMock()
        mock_session.session_id = None
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

    proc.stdin.write.assert_called()
    payload = proc.stdin.write.call_args[0][0]
    assert payload == "你好啊\n".encode()


@pytest.mark.asyncio
async def test_tool_use_updates_card_with_progress():
    """Verify that tool execution progress is reflected on the card."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()
    event = _make_event(text="列出文件")
    codex_lines = _make_tool_use_output("command_execution", {"command": "ls -la"}, "文件列表如下...")
    proc = FakeProc(codex_lines)

    card_updates = []

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", return_value=proc):

        mock_feishu.send_card_to_user = AsyncMock(return_value="card_001")
        mock_feishu.update_card = AsyncMock(side_effect=lambda mid, content: card_updates.append(content))

        mock_session = MagicMock()
        mock_session.session_id = "sid_123"
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

                     
    tool_updates = [u for u in card_updates if "执行命令" in u or "ls -la" in u]
    assert len(tool_updates) > 0, f"No tool progress in updates: {card_updates}"

                 
    assert "文件列表如下" in card_updates[-1]


                                                        

@pytest.mark.asyncio
async def test_group_chat_ignores_without_mention():
    """Group messages without a bot mention should be ignored."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()
    event = _make_event(
        user_id="user_001",
        chat_id="group_001",
        chat_type="group",
        text="这是一条普通群消息",
        mentions=None,               
    )

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store:
        mock_feishu.send_card_to_user = AsyncMock()
        mock_feishu.reply_card = AsyncMock()

        await handle_message_async(event)

                      
    mock_feishu.send_card_to_user.assert_not_called()
    mock_feishu.reply_card.assert_not_called()


@pytest.mark.asyncio
async def test_group_chat_ignores_empty_mention_list():
    """Group messages with an empty mentions list should also be ignored."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()
    event = _make_event(
        user_id="user_001",
        chat_id="group_001",
        chat_type="group",
        text="没人被 at",
        mentions=[],
    )

    with patch("main.feishu") as mock_feishu:
        await handle_message_async(event)

    mock_feishu.reply_card.assert_not_called()


@pytest.mark.asyncio
async def test_group_chat_responds_with_mention():
    """Group messages that mention the bot should receive a reply."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()

                    
    mention = MagicMock()
    mention.key = "@_user_1"

    event = _make_event(
        user_id="user_001",
        chat_id="group_001",
        chat_type="group",
        text="@_user_1 你好",
        message_id="group_msg_001",
        mentions=[mention],
    )

    codex_lines = _make_codex_output("你好！有什么可以帮你的？")
    proc = FakeProc(codex_lines)

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", return_value=proc):

        mock_feishu.reply_card = AsyncMock(return_value="reply_card_001")
        mock_feishu.update_card = AsyncMock()

        mock_session = MagicMock()
        mock_session.session_id = None
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

                                            
    mock_feishu.reply_card.assert_called()
                
    first_call = mock_feishu.reply_card.call_args_list[0]
    assert first_call[0][0] == "group_msg_001"                             
    assert first_call[1].get("loading") is True


@pytest.mark.asyncio
async def test_group_chat_strips_mention_placeholder():
    """Group messages should strip the @mention placeholder before being sent to Codex."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()

    mention = MagicMock()
    mention.key = "@_user_1"

    event = _make_event(
        user_id="user_001",
        chat_id="group_001",
        chat_type="group",
        text="@_user_1 帮我看看这段代码",
        message_id="group_msg_002",
        mentions=[mention],
    )

    captured_stdin = []
    codex_lines = _make_codex_output("代码没问题")

    class CapturingProc(FakeProc):
        def __init__(self, lines):
            super().__init__(lines)
            self.stdin = MagicMock()
            self.stdin.drain = AsyncMock()
            self.stdin.close = MagicMock()
            def capture_write(data):
                captured_stdin.append(data)
            self.stdin.write = capture_write

    proc = CapturingProc(codex_lines)

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", return_value=proc):

        mock_feishu.reply_card = AsyncMock(return_value="reply_card_002")
        mock_feishu.update_card = AsyncMock()

        mock_session = MagicMock()
        mock_session.session_id = None
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

                                    
    assert len(captured_stdin) > 0
    sent_text = captured_stdin[0].decode("utf-8")
    assert "@_user_1" not in sent_text
    assert "帮我看看这段代码" in sent_text


                                                     

@pytest.mark.asyncio
async def test_group_chat_slash_command_with_mention():
    """Mentioning the bot with a slash command in a group chat should work normally."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()

    mention = MagicMock()
    mention.key = "@_user_1"

    event = _make_event(
        user_id="user_001",
        chat_id="group_001",
        chat_type="group",
        text="@_user_1 /help",
        message_id="group_msg_003",
        mentions=[mention],
    )

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store:

        mock_feishu.reply_card = AsyncMock(return_value="reply_card_003")

        await handle_message_async(event)

                              
    mock_feishu.reply_card.assert_called()
                  
    call_args = mock_feishu.reply_card.call_args
    assert "可用命令" in call_args[1].get("content", "")


                                                     

@pytest.mark.asyncio
async def test_group_sessions_isolated_end_to_end():
    """Different group chats should keep isolated sessions."""
    from main import handle_message_async, _chat_locks
    from session_store import SessionStore

    _chat_locks.clear()

    mention = MagicMock()
    mention.key = "@_user_1"

                            
    event_a = _make_event(
        user_id="user_001", chat_id="group_a", chat_type="group",
        text="@_user_1 /model gpt5", message_id="msg_a",
        mentions=[mention],
    )
    event_b = _make_event(
        user_id="user_001", chat_id="group_b", chat_type="group",
        text="@_user_1 /model codex", message_id="msg_b",
        mentions=[mention],
    )

    real_store = SessionStore()

    with patch("main.feishu") as mock_feishu,\
         patch("main.store", real_store):

        mock_feishu.reply_card = AsyncMock(return_value="card_id")

        await handle_message_async(event_a)
        await handle_message_async(event_b)

    session_a = await real_store.get_current("user_001", "group_a")
    session_b = await real_store.get_current("user_001", "group_b")

    assert session_a.model == "gpt-5.4"
    assert session_b.model == "gpt-5-codex"


                                                         

@pytest.mark.asyncio
async def test_chat_locks_cleanup():
    """_chat_locks should be pruned when the limit is exceeded."""
    from main import _chat_locks, _MAX_CHAT_LOCKS, handle_message_async

    _chat_locks.clear()

            
    for i in range(_MAX_CHAT_LOCKS):
        _chat_locks[f"chat_{i}"] = asyncio.Lock()

    assert len(_chat_locks) == _MAX_CHAT_LOCKS

                          
    event = _make_event(
        user_id="user_new",
        chat_id="brand_new_chat",
        chat_type="p2p",
        text="/help",
    )

    with patch("main.feishu") as mock_feishu:
        mock_feishu.send_card_to_user = AsyncMock(return_value="card_id")
        await handle_message_async(event)

                                       
    assert len(_chat_locks) <= 2
    assert "user_new" in _chat_locks


                                                            

@pytest.mark.asyncio
async def test_fresh_session_fallback_shows_warning():
    """A warning should be shown when an old session fails and a fresh session is used automatically."""
    from main import handle_message_async, _chat_locks

    _chat_locks.clear()
    event = _make_event(text="继续刚才的")

                                                 
    first_proc = FakeProc([], returncode=1)
             
    second_lines = _make_codex_output("好的，我来帮你")
    second_proc = FakeProc(second_lines)
    procs = iter([first_proc, second_proc])

    card_updates = []

    with patch("main.feishu") as mock_feishu,\
         patch("main.store") as mock_store,\
         patch("asyncio.create_subprocess_exec", side_effect=lambda *a, **kw: next(procs)):

        mock_feishu.send_card_to_user = AsyncMock(return_value="card_001")
        mock_feishu.update_card = AsyncMock(side_effect=lambda mid, content: card_updates.append(content))

        mock_session = MagicMock()
        mock_session.session_id = "old_sid_that_fails"
        mock_session.model = "gpt-5.4"
        mock_session.cwd = "/tmp"
        mock_session.permission_mode = "bypassPermissions"
        mock_store.get_current = AsyncMock(return_value=mock_session)
        mock_store.on_codex_response = AsyncMock()

        await handle_message_async(event)

                            
    assert any("自动切换到新 session" in u for u in card_updates),\
        f"No fallback warning in updates: {card_updates}"
               
    assert any("好的，我来帮你" in u for u in card_updates)
