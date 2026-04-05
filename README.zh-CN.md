[English](./README.md) | [简体中文](./README.zh-CN.md) | [繁體中文](./README.zh-TW.md)

# Feishu-Codex

一个运行在飞书（Lark）中的 Codex CLI 机器人，可直接连接你本机的 Codex。

Feishu-Codex 会接收飞书 / Lark 消息，在本机执行 `codex exec --json`，再把工具执行进度和最终回复回填到聊天卡片中。

## 亮点

- 可以在私聊或群聊中直接和本机 Codex 交互
- 支持 `/new`、`/resume`、`/model`、`/mode`、`/cd`、`/ls`、`/ws`
- 支持从本机 `~/.codex/session_index.jsonl` 恢复 Codex 会话
- 支持列出已安装的 `Codex Skills` 和已配置的 `MCP Servers`
- 支持把图片消息转换为本地文件路径，交给 Codex 分析
- 支持通过本地 `POST /send` 接口让机器人主动发消息

## 这个版本做了什么

这个版本基于原始 Claude 实现，重点是把底层运行链路切换到 `Codex CLI`，同时尽量保持原有的飞书 / Lark 交互体验。

- 底层运行时从 `claude` CLI 切换为 `codex` CLI
- 会话发现逻辑从 `~/.claude/*` 切换为 `~/.codex/*`
- `/usage` 目前仍是说明性占位，因为 Codex CLI 还没有稳定的本地额度查询命令
- `codex exec --json` 不提供逐 token 文本流
- 工具执行进度仍然会实时更新
- 正文通常会在 agent message 完成后一次性回填

## Credits

本项目基于原始项目 `joewongjc/feishu-claude-code` 修改而来，并保留 MIT License。

原始项目链接：<https://github.com/joewongjc/feishu-claude-code>

## 前置条件

| 依赖 | 验证命令 |
| --- | --- |
| Python 3.11+ | `python3 --version` |
| Codex CLI | `codex --version` |
| 已登录 Codex CLI | `codex exec --skip-git-repo-check "hi"` |

## 快速开始

```bash
git clone <your-repo>
cd Feishu-Codex

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

创建 `.env`：

```bash
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=xxx
DEFAULT_MODEL=gpt-5.4
DEFAULT_CWD=~
PERMISSION_MODE=acceptEdits
CODEX_CLI_PATH=codex
```

启动：

```bash
python main.py
```

预期输出：

```text
🚀 飞书 Codex Bot 启动中...
✅ 连接飞书 WebSocket 长连接（自动重连）...
```

## 常用命令

| 命令 | 说明 |
| --- | --- |
| `/new` | 开始新会话 |
| `/resume` | 查看历史会话 |
| `/model gpt5` | 切换到 `gpt-5.4` |
| `/model mini` | 切换到 `gpt-5.4-mini` |
| `/model codex` | 切换到 `gpt-5-codex` |
| `/mode default` | 只读模式，危险操作前确认 |
| `/mode acceptEdits` | 允许编辑工作区 |
| `/mode plan` | 只规划不执行 |
| `/mode bypass` | 在工作区内自动执行 |
| `/send 你好` | 将内容作为普通消息转发给 Codex |
| `/cd 路径` | 切换工作目录 |
| `/ls` | 查看当前目录 |
| `/ws save 名称 路径` | 保存工作空间 |
| `/ws use 名称` | 绑定工作空间 |
| `/skills` | 列出 Codex Skills |
| `/mcp` | 列出 MCP servers |

## 本地 HTTP 调试

`POST /send` 可让机器人直接向飞书 / Lark 发送一条消息。
支持 `text`、`body`，以及 `title + body`。
如果没有传 `open_id` 或 `chat_id`，会回退到最近一个和机器人交互过的用户。

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"text":"test notification"}'
```

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"open_id":"ou_xxx","body":"body only notification"}'
```

```bash
curl -X POST http://localhost:9981/send   -H "Content-Type: application/json"   -d '{"open_id":"ou_xxx","title":"Build Done","body":"All tests passed.","card":true}'
```

## 飞书 / Lark 配置

需要：

- 创建企业自建应用
- 添加机器人能力
- 开启 `im:message`、`im:message:send_as_bot`、`im:resource`
- 在“事件与回调”中启用长连接模式
- 订阅 `im.message.receive_v1`

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FEISHU_APP_ID` | 无 | 飞书 / Lark 应用 ID |
| `FEISHU_APP_SECRET` | 无 | 飞书 / Lark 应用 Secret |
| `DEFAULT_MODEL` | `gpt-5.4` | 默认模型 |
| `DEFAULT_CWD` | `~` | 默认工作目录 |
| `PERMISSION_MODE` | `acceptEdits` | 默认模式 |
| `CODEX_CLI_PATH` | 自动查找 | `codex` 可执行文件路径 |
| `SESSIONS_DIR` | `~/.feishu-codex` | 机器人状态目录 |
| `CALLBACK_PORT` | `9981` | 卡片按钮回调端口 |

## 部署

优先使用：

- `deploy/feishu-codex.service`
- `deploy/feishu-codex.plist`

使用前请把 `/path/to/...` 替换成你的实际路径。旧的 `feishu-claude.*` 模板仍然保留，主要用于兼容参考，但内容已经同步到 Codex 配置。

## 测试

```bash
pytest -q
python -m py_compile bot_config.py claude_runner.py codex_runner.py session_store.py commands.py main.py feishu_client.py migrate_sessions.py run_control.py
```

当前测试环境里没有安装 `pytest-asyncio`，所以异步测试会被跳过；同步回归和语法检查已经通过。
