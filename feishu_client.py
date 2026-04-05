"""
Async wrapper around the Feishu API.
Streaming is implemented by sending an inline card first and patching it incrementally.
"""

import asyncio
import json
import os
import tempfile
import time
from typing import Optional
import types

try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1.model import (
        CreateMessageRequest,
        CreateMessageRequestBody,
        PatchMessageRequest,
        PatchMessageRequestBody,
        ReplyMessageRequest,
        ReplyMessageRequestBody,
    )
except ModuleNotFoundError:
    class _DummyBuilder:
        def receive_id_type(self, *_args, **_kwargs):
            return self

        def request_body(self, *_args, **_kwargs):
            return self

        def receive_id(self, *_args, **_kwargs):
            return self

        def msg_type(self, *_args, **_kwargs):
            return self

        def content(self, *_args, **_kwargs):
            return self

        def message_id(self, *_args, **_kwargs):
            return self

        def build(self):
            return self

    lark = types.SimpleNamespace(Client=object)

    class CreateMessageRequest:
        builder = staticmethod(_DummyBuilder)

    class CreateMessageRequestBody:
        builder = staticmethod(_DummyBuilder)

    class PatchMessageRequest:
        builder = staticmethod(_DummyBuilder)

    class PatchMessageRequestBody:
        builder = staticmethod(_DummyBuilder)

    class ReplyMessageRequest:
        builder = staticmethod(_DummyBuilder)

    class ReplyMessageRequestBody:
        builder = staticmethod(_DummyBuilder)


def _card_json(content: str, loading: bool = False) -> str:
    """
    Build a Card JSON 2.0 payload.

    Feishu markdown elements have a length limit, so long content is split into multiple elements.
    """
    elements = []
    if loading:
        elements.append({"tag": "markdown", "content": "⏳ 思考中..."})
    else:
                                               
        MAX_CHUNK_SIZE = 2800

        if len(content) <= MAX_CHUNK_SIZE:
                       
            elements.append({"tag": "markdown", "content": content})
        else:
                       
                               
            chunks = []
            current_chunk = ""

                    
            lines = content.split('\n')

            for line in lines:
                                
                if len(line) > MAX_CHUNK_SIZE:
                            
                    if current_chunk:
                        chunks.append(current_chunk)
                        current_chunk = ""

                            
                    for i in range(0, len(line), MAX_CHUNK_SIZE):
                        chunks.append(line[i:i + MAX_CHUNK_SIZE])
                    continue

                               
                if len(current_chunk) + len(line) + 1 > MAX_CHUNK_SIZE:
                                     
                    if current_chunk:
                        chunks.append(current_chunk)
                    current_chunk = line
                else:
                                  
                    if current_chunk:
                        current_chunk += '\n' + line
                    else:
                        current_chunk = line

                    
            if current_chunk:
                chunks.append(current_chunk)

                                
            for i, chunk in enumerate(chunks):
                                  
                if i > 0:
                    chunk = f"**（续 {i}）**\n\n{chunk}"
                elements.append({"tag": "markdown", "content": chunk})

    return json.dumps({
        "schema": "2.0",
        "body": {"elements": elements},
    }, ensure_ascii=False)


class FeishuClient:
    def __init__(self, client: lark.Client, app_id: str = "", app_secret: str = ""):
        self.client = client
        self._app_id = app_id
        self._app_secret = app_secret

    async def _retry_with_backoff(self, coro_func, max_retries: int = 3, initial_delay: float = 0.5):
        """
        Run an async operation with exponential-backoff retries.

        Args:
            coro_func: Callable that returns a coroutine.
            max_retries: Maximum retry attempts, excluding the first try.
            initial_delay: Initial delay in seconds.

        Returns:
            The operation result.

        Raises:
            The final exception after retries are exhausted.
        """
        delay = initial_delay
        last_error = None

        for attempt in range(max_retries + 1):
            try:
                return await coro_func()
            except Exception as e:
                last_error = e
                if attempt < max_retries:
                    print(f"[retry] 第 {attempt + 1} 次失败，{delay:.1f}s 后重试: {e}", flush=True)
                    await asyncio.sleep(delay)
                    delay *= 2        
                else:
                    print(f"[retry] 已达最大重试次数 {max_retries + 1}，放弃", flush=True)

        raise last_error

                                                            

    async def _send_message(self, receive_id_type: str, receive_id: str, msg_type: str, content: str) -> str:
        req = (
            CreateMessageRequest.builder()
            .receive_id_type(receive_id_type)
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(receive_id)
                .msg_type(msg_type)
                .content(content)
                .build()
            )
            .build()
        )
        resp = await self.client.im.v1.message.acreate(req)
        if not resp.success():
            raise RuntimeError(f"发送消息失败: {resp.code} {resp.msg}")
        return resp.data.message_id

    async def send_card_to_user(self, open_id: str, content: str = "", loading: bool = True) -> str:
        """Send a card message to a user and return the message_id with retries."""
        async def _send():
            return await self._send_message(
                "open_id",
                open_id,
                "interactive",
                _card_json(content, loading=loading),
            )

        return await self._retry_with_backoff(_send, max_retries=3)

    async def send_card_to_chat(self, chat_id: str, content: str = "", loading: bool = True) -> str:
        """Send a card message to a group chat and return the message_id with retries."""
        async def _send():
            return await self._send_message(
                "chat_id",
                chat_id,
                "interactive",
                _card_json(content, loading=loading),
            )

        return await self._retry_with_backoff(_send, max_retries=3)

    async def reply_card(self, message_id: str, content: str = "", loading: bool = True) -> str:
        """Reply with a card message and return the reply message_id with retries."""
        async def _reply():
            req = (
                ReplyMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    ReplyMessageRequestBody.builder()
                    .msg_type("interactive")
                    .content(_card_json(content, loading=loading))
                    .build()
                )
                .build()
            )
            resp = await self.client.im.v1.message.areply(req)
            if not resp.success():
                raise RuntimeError(f"回复卡片消息失败: {resp.code} {resp.msg}")
            return resp.data.message_id

        return await self._retry_with_backoff(_reply, max_retries=3)

    async def update_card(self, message_id: str, content: str):
        """Patch an existing card message with retries."""
        async def _update():
            req = (
                PatchMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    PatchMessageRequestBody.builder()
                    .content(_card_json(content, loading=False))
                    .build()
                )
                .build()
            )
            resp = await self.client.im.v1.message.apatch(req)
            if not resp.success():
                raise RuntimeError(f"patch 卡片失败: {resp.code} {resp.msg}")

        await self._retry_with_backoff(_update, max_retries=3)

    async def download_image(self, message_id: str, image_key: str) -> str:
        """Download a Feishu image to a temporary file without blocking the event loop."""
        return await asyncio.to_thread(
            self._download_image_sync, message_id, image_key
        )

    def _download_image_sync(self, message_id: str, image_key: str) -> str:
        """Synchronous download helper executed in a worker thread."""
        import ssl
        import urllib.request
        import uuid

        ctx = ssl.create_default_context()

        token_body = json.dumps({"app_id": self._app_id, "app_secret": self._app_secret}).encode()
        token_req = urllib.request.Request(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            data=token_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(token_req, context=ctx, timeout=10) as r:
            token = json.loads(r.read())["tenant_access_token"]

        url = f"https://open.feishu.cn/open-apis/im/v1/messages/{message_id}/resources/{image_key}?type=image"
        img_req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        tmp_path = os.path.join(tempfile.gettempdir(), f"feishu-img-{uuid.uuid4().hex[:8]}.jpg")
        with urllib.request.urlopen(img_req, context=ctx, timeout=15) as r:
            ct = r.headers.get("Content-Type", "")
            if "png" in ct:
                tmp_path = tmp_path.replace(".jpg", ".png")
            elif "gif" in ct:
                tmp_path = tmp_path.replace(".jpg", ".gif")
            with open(tmp_path, "wb") as f:
                f.write(r.read())

        return tmp_path

    async def update_card_with_buttons(self, message_id: str, content: str, buttons: list[dict],
                                      flow: bool = False):
        """Update card content and append action buttons. flow=True uses wrapped rows, otherwise buttons are stacked vertically."""
        base = json.loads(_card_json(content))
        btn_elements = []
        for i, btn in enumerate(buttons):
            btn_elements.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": btn["text"]},
                "type": "default",
                "size": "small",
                "name": f"btn_{i}",
                "value": btn["value"],
                "behaviors": [{"type": "callback", "value": btn["value"]}],
            })
        if flow and btn_elements:
                                             
            columns = [{"tag": "column", "width": "auto", "elements": [b]} for b in btn_elements]
            base["body"]["elements"].append({"tag": "column_set", "flex_mode": "flow", "columns": columns})
        else:
                          
            base["body"]["elements"].extend(btn_elements)
        card_content = json.dumps(base, ensure_ascii=False)

        async def _update():
            req = (
                PatchMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    PatchMessageRequestBody.builder()
                    .content(card_content)
                    .build()
                )
                .build()
            )
            resp = await self.client.im.v1.message.apatch(req)
            if not resp.success():
                raise RuntimeError(f"patch 卡片失败: {resp.code} {resp.msg}")

        await self._retry_with_backoff(_update, max_retries=3)

    async def update_card_elements(self, message_id: str, elements: list[dict]):
        """Update a card using a custom elements list."""
        card_content = json.dumps({
            "schema": "2.0",
            "body": {"elements": elements},
        }, ensure_ascii=False)

        async def _update():
            req = (
                PatchMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    PatchMessageRequestBody.builder()
                    .content(card_content)
                    .build()
                )
                .build()
            )
            resp = await self.client.im.v1.message.apatch(req)
            if not resp.success():
                raise RuntimeError(f"patch 卡片失败: {resp.code} {resp.msg}")

        await self._retry_with_backoff(_update, max_retries=3)

    async def reply_text(self, message_id: str, text: str) -> str:
        """Reply with a plain text message."""
        async def _reply():
            req = (
                ReplyMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    ReplyMessageRequestBody.builder()
                    .msg_type("text")
                    .content(json.dumps({"text": text}))
                    .build()
                )
                .build()
            )
            resp = await self.client.im.v1.message.areply(req)
            if not resp.success():
                raise RuntimeError(f"回复文本消息失败: {resp.code} {resp.msg}")
            return resp.data.message_id

        return await self._retry_with_backoff(_reply, max_retries=2)

    async def send_text_to_user(self, open_id: str, text: str) -> str:
        """Send a plain text message to a user."""
        return await self._send_message(
            "open_id",
            open_id,
            "text",
            json.dumps({"text": text}),
        )

    async def send_text_to_chat(self, chat_id: str, text: str) -> str:
        """Send a plain text message to a group chat."""
        return await self._send_message(
            "chat_id",
            chat_id,
            "text",
            json.dumps({"text": text}),
        )
