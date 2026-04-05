[English](./README.md) | [简体中文](./README.zh-CN.md) | [繁體中文](./README.zh-TW.md)

# Feishu-Codex

一個執行於飛書（Lark）中的 Codex CLI 機器人，可直接連接你本機的 Codex。

Feishu-Codex 會接收飛書 / Lark 訊息，在本機執行 `codex exec --json`，再把工具執行進度與最終回覆回填到聊天卡片中。

## 亮點

- 可以在私聊或群聊中直接與本機 Codex 互動
- 支援 `/new`、`/resume`、`/model`、`/mode`、`/cd`、`/ls`、`/ws`
- 支援從本機 `~/.codex/session_index.jsonl` 恢復 Codex 會話
- 支援列出已安裝的 `Codex Skills` 和已設定的 `MCP Servers`
- 支援把圖片訊息轉換為本地檔案路徑，交給 Codex 分析
- 支援透過本地 `POST /send` 介面讓機器人主動發送訊息

## 這個版本做了什麼

這個版本基於原始 Claude 實作，重點是把底層執行鏈路切換到 `Codex CLI`，同時盡量維持原有的飛書 / Lark 互動體驗。

- 底層執行時從 `claude` CLI 切換為 `codex` CLI
- 會話發現邏輯從 `~/.claude/*` 切換為 `~/.codex/*`
- `/usage` 目前仍是說明性占位，因為 Codex CLI 還沒有穩定的本地額度查詢命令
- `codex exec --json` 不提供逐 token 文字串流
- 工具執行進度仍然會即時更新
- 正文通常會在 agent message 完成後一次性回填

## Credits

本專案基於原始專案 `joewongjc/feishu-claude-code` 修改而來，並保留 MIT License。

原始專案連結：<https://github.com/joewongjc/feishu-claude-code>

## 前置條件

| 依賴 | 驗證命令 |
| --- | --- |
| Python 3.11+ | `python3 --version` |
| Codex CLI | `codex --version` |
| 已登入 Codex CLI | `codex exec --skip-git-repo-check "hi"` |

## 快速開始

```bash
git clone <your-repo>
cd Feishu-Codex

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

建立 `.env`：

```bash
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=xxx
DEFAULT_MODEL=gpt-5.4
DEFAULT_CWD=~
PERMISSION_MODE=acceptEdits
CODEX_CLI_PATH=codex
```

啟動：

```bash
python main.py
```

預期輸出：

```text
🚀 飞书 Codex Bot 启动中...
✅ 连接飞书 WebSocket 长连接（自动重连）...
```

## 常用命令

| 命令 | 說明 |
| --- | --- |
| `/new` | 開始新會話 |
| `/resume` | 查看歷史會話 |
| `/model gpt5` | 切換到 `gpt-5.4` |
| `/model mini` | 切換到 `gpt-5.4-mini` |
| `/model codex` | 切換到 `gpt-5-codex` |
| `/mode default` | 唯讀模式，危險操作前確認 |
| `/mode acceptEdits` | 允許編輯工作區 |
| `/mode plan` | 只規劃不執行 |
| `/mode bypass` | 在工作區內自動執行 |
| `/send 你好` | 將內容作為普通訊息轉發給 Codex |
| `/cd 路徑` | 切換工作目錄 |
| `/ls` | 查看目前目錄 |
| `/ws save 名稱 路徑` | 儲存工作空間 |
| `/ws use 名稱` | 綁定工作空間 |
| `/skills` | 列出 Codex Skills |
| `/mcp` | 列出 MCP servers |

## 本地 HTTP 除錯

`POST /send` 可讓機器人直接向飛書 / Lark 發送一則訊息。
支援 `text`、`body`，以及 `title + body`。
若沒有傳入 `open_id` 或 `chat_id`，會回退到最近一位與機器人互動過的使用者。

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"text":"test notification"}'
```

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"open_id":"ou_xxx","body":"body only notification"}'
```

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"open_id":"ou_xxx","title":"Build Done","body":"All tests passed.","card":true}'
```

## 飛書 / Lark 設定

需要：

- 建立企業自建應用
- 加入機器人能力
- 開啟 `im:message`、`im:message:send_as_bot`、`im:resource`
- 在「事件與回調」中啟用長連線模式
- 訂閱 `im.message.receive_v1`

## 環境變數

| 變數 | 預設值 | 說明 |
| --- | --- | --- |
| `FEISHU_APP_ID` | 無 | 飛書 / Lark 應用 ID |
| `FEISHU_APP_SECRET` | 無 | 飛書 / Lark 應用 Secret |
| `DEFAULT_MODEL` | `gpt-5.4` | 預設模型 |
| `DEFAULT_CWD` | `~` | 預設工作目錄 |
| `PERMISSION_MODE` | `acceptEdits` | 預設模式 |
| `CODEX_CLI_PATH` | 自動查找 | `codex` 可執行檔路徑 |
| `SESSIONS_DIR` | `~/.feishu-codex` | 機器人狀態目錄 |
| `CALLBACK_PORT` | `9981` | 卡片按鈕回調連接埠 |

## 部署

建議優先使用：

- `deploy/feishu-codex.service`
- `deploy/feishu-codex.plist`

使用前請將 `/path/to/...` 替換成實際路徑。舊的 `feishu-claude.*` 模板仍然保留，主要作為相容參考，但內容已同步到 Codex 設定。

## 測試

```bash
pytest -q
python -m py_compile bot_config.py claude_runner.py codex_runner.py session_store.py commands.py main.py feishu_client.py migrate_sessions.py run_control.py
```

目前測試環境尚未安裝 `pytest-asyncio`，因此非同步測試會被跳過；同步回歸與語法檢查皆已通過。
