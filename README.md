[English](./README.md) | [简体中文](./README.zh-CN.md) | [繁體中文](./README.zh-TW.md)

# Feishu-Codex

A Codex CLI bot for Feishu / Lark that runs on your own machine.

Feishu-Codex connects Feishu / Lark messages to your local `Codex CLI`, executes `codex exec --json`, and sends tool progress plus final replies back to chat cards.

## Highlights

- Chat with your local Codex agent from direct chats or group chats
- Support `/new`, `/resume`, `/model`, `/mode`, `/cd`, `/ls`, and `/ws`
- Restore Codex sessions from local `~/.codex/session_index.jsonl`
- List installed `Codex Skills` and configured `MCP Servers`
- Pass image messages to Codex as local file paths for analysis
- Send bot notifications through the local `POST /send` endpoint

## Why This Fork

This fork adapts the original Claude-based implementation to `Codex CLI` while keeping the Feishu / Lark bot workflow intact.

- Runtime switched from `claude` CLI to `codex` CLI
- Session discovery switched from `~/.claude/*` to `~/.codex/*`
- `/usage` currently remains informational because Codex CLI does not expose a stable local quota command yet
- `codex exec --json` does not provide token-by-token text streaming
- Tool progress still updates in real time
- Final assistant text is typically filled in after the agent message completes

## Credits

This project is based on the original `joewongjc/feishu-claude-code` and preserves the MIT License.

Original project: <https://github.com/joewongjc/feishu-claude-code>

## Requirements

| Dependency | Check |
| --- | --- |
| Python 3.11+ | `python3 --version` |
| Codex CLI | `codex --version` |
| Logged-in Codex CLI | `codex exec --skip-git-repo-check "hi"` |

## Quick Start

```bash
git clone <your-repo>
cd Feishu-Codex

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create `.env`:

```bash
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=xxx
DEFAULT_MODEL=gpt-5.4
DEFAULT_CWD=~
PERMISSION_MODE=acceptEdits
CODEX_CLI_PATH=codex
```

Start the bot:

```bash
python main.py
```

Expected output:

```text
🚀 飞书 Codex Bot 启动中...
✅ 连接飞书 WebSocket 长连接（自动重连）...
```

## Common Commands

| Command | Description |
| --- | --- |
| `/new` | Start a fresh session |
| `/resume` | List historical sessions |
| `/model gpt5` | Switch to `gpt-5.4` |
| `/model mini` | Switch to `gpt-5.4-mini` |
| `/model codex` | Switch to `gpt-5-codex` |
| `/mode default` | Read-only with confirmation for risky actions |
| `/mode acceptEdits` | Allow workspace edits |
| `/mode plan` | Plan only without execution |
| `/mode bypass` | Auto-run inside the workspace |
| `/send hello` | Forward content as a normal Codex message |
| `/cd path` | Change the working directory |
| `/ls` | List the current directory |
| `/ws save name path` | Save a workspace |
| `/ws use name` | Bind a workspace |
| `/skills` | List Codex Skills |
| `/mcp` | List MCP servers |

## Local HTTP Debugging

`POST /send` lets the bot send a message directly to Feishu / Lark.
It supports `text`, `body`, and `title + body`.
If neither `open_id` nor `chat_id` is provided, it falls back to the most recent user who talked to the bot.

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"text":"test notification"}'
```

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"open_id":"ou_xxx","body":"body only notification"}'
```

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"open_id":"ou_xxx","title":"Build Done","body":"All tests passed.","card":true}'
```

## Feishu / Lark Setup

You need to:

- Create a custom enterprise application
- Enable bot capabilities
- Enable `im:message`, `im:message:send_as_bot`, and `im:resource`
- Enable long connection mode in Events and Callbacks
- Subscribe to `im.message.receive_v1`

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `FEISHU_APP_ID` | None | Feishu / Lark app ID |
| `FEISHU_APP_SECRET` | None | Feishu / Lark app secret |
| `DEFAULT_MODEL` | `gpt-5.4` | Default model |
| `DEFAULT_CWD` | `~` | Default working directory |
| `PERMISSION_MODE` | `acceptEdits` | Default mode |
| `CODEX_CLI_PATH` | Auto-detected | `codex` executable path |
| `SESSIONS_DIR` | `~/.feishu-codex` | Bot state directory |
| `CALLBACK_PORT` | `9981` | Callback port for card actions |

## Deployment

Prefer these templates:

- `deploy/feishu-codex.service`
- `deploy/feishu-codex.plist`

Replace `/path/to/...` with your actual paths before use. The legacy `feishu-claude.*` templates are still included as compatibility references, but they already point to the Codex-based setup.

## Testing

```bash
pytest -q
python -m py_compile bot_config.py claude_runner.py codex_runner.py session_store.py commands.py main.py feishu_client.py migrate_sessions.py run_control.py
```

`pytest-asyncio` is not installed in the current test environment, so async tests are skipped. The synchronous regression checks and syntax checks pass.
