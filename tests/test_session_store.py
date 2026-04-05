import pytest
import json
import tempfile
import os
import sys

                                                 
os.environ.setdefault("FEISHU_APP_ID", "test_app_id")
os.environ.setdefault("FEISHU_APP_SECRET", "test_app_secret")
os.environ.setdefault("DEFAULT_MODEL", "gpt-5.4")
os.environ.setdefault("PERMISSION_MODE", "bypassPermissions")

                                                      
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot_config import DEFAULT_MODEL, PERMISSION_MODE
from session_store import SessionStore


@pytest.fixture
def temp_store():
    """Create a temporary session store for testing"""
    fd, path = tempfile.mkstemp(suffix='.json')
    os.close(fd)

    store = SessionStore(sessions_file=path)
    store._data = {}
    store._save()

    yield store

    if os.path.exists(path):
        os.unlink(path)


@pytest.mark.asyncio
async def test_get_current_with_chat_id_private(temp_store):
    """Test getting current session for private chat"""
    user_id = "user_123"
    chat_id = "user_123"

    session = await temp_store.get_current(user_id, chat_id)
    assert session.model == DEFAULT_MODEL
    assert session.permission_mode == PERMISSION_MODE


@pytest.mark.asyncio
async def test_get_current_with_chat_id_group(temp_store):
    """Test getting current session for group chat"""
    user_id = "user_123"
    chat_id = "group_456"

    session = await temp_store.get_current(user_id, chat_id)
    assert session.model == DEFAULT_MODEL
    assert session.permission_mode == PERMISSION_MODE


@pytest.mark.asyncio
async def test_session_isolation_between_chats(temp_store):
    """Test that private and group sessions are isolated"""
    user_id = "user_123"
    private_chat_id = "user_123"
    group_chat_id = "group_456"

    await temp_store.set_model(user_id, private_chat_id, "gpt-5.4-mini")
    await temp_store.set_model(user_id, group_chat_id, "gpt-5-codex")

    private_session = await temp_store.get_current(user_id, private_chat_id)
    group_session = await temp_store.get_current(user_id, group_chat_id)

    assert private_session.model == "gpt-5.4-mini"
    assert group_session.model == "gpt-5-codex"


@pytest.mark.asyncio
async def test_set_model_with_chat_id(temp_store):
    """Test setting model for specific chat"""
    user_id = "user_123"
    chat_id = "group_456"

    await temp_store.set_model(user_id, chat_id, "gpt-5.4-mini")

    session = await temp_store.get_current(user_id, chat_id)
    assert session.model == "gpt-5.4-mini"


@pytest.mark.asyncio
async def test_set_permission_mode_with_chat_id(temp_store):
    user_id = "user_123"
    chat_id = "group_456"

    await temp_store.set_permission_mode(user_id, chat_id, "plan")
    session = await temp_store.get_current(user_id, chat_id)
    assert session.permission_mode == "plan"


@pytest.mark.asyncio
async def test_set_cwd_with_chat_id(temp_store):
    user_id = "user_123"
    chat_id = "group_456"

    await temp_store.set_cwd(user_id, chat_id, "/tmp")
    session = await temp_store.get_current(user_id, chat_id)
    assert session.cwd == "/tmp"


@pytest.mark.asyncio
async def test_new_session_with_chat_id(temp_store):
    user_id = "user_123"
    chat_id = "group_456"

    await temp_store.set_model(user_id, chat_id, "gpt-5.4-mini")
    await temp_store.new_session(user_id, chat_id)

    session = await temp_store.get_current(user_id, chat_id)
    assert session.session_id is None


@pytest.mark.asyncio
async def test_list_sessions_with_chat_id(temp_store):
    user_id = "user_123"
    chat_id = "group_456"

    sessions = await temp_store.list_sessions(user_id, chat_id)
    assert len(sessions) == 0

    await temp_store.set_model(user_id, chat_id, "gpt-5.4-mini")
    raw = await temp_store.get_current_raw(user_id, chat_id)
    raw["session_id"] = "test_session_123"
    temp_store._save()

    await temp_store.new_session(user_id, chat_id)

    sessions = await temp_store.list_sessions(user_id, chat_id)
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == "test_session_123"
