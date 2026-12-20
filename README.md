# telegram-ai-bot-v1（轻量版，固定 API，多模型）

一个基于 Python 的轻量 Telegram AI 机器人：私聊直接对话，群里 @ 或回复机器人触发，
支持图片分析、模型切换和群聊总结。用**长轮询**收消息（不是 Webhook），
另带一个 Flask 健康检查端口，方便部署在 Render、Railway、VPS 等平台。

---

## 📂 项目结构

* **`main.py`**：入口、健康检查服务、命令（/start /help /choose /model /summary）与模型菜单。
* **`config.py`**：环境变量与模型配置，启动时统一校验。
* **`bot_logic.py`**：触发判断、群聊记录、AI 对话、图片分析、群聊总结。
* **`ai_logic.py`**：OpenAI 兼容接口的异步调用、用户模型选择（落库保存）。
* **`database.py`**：SQLite 存储，群聊消息与用户模型选择只有一个数据源。
* **`utils.py`**：引用消息提取、Markdown → Telegram HTML 排版、长回复拆分发送。
* **`tests/`**：离线单元测试（不需要真实 token / API key）。

---

## 🤖 功能与行为

* **AI 对话**：私聊直接发消息；群里 @机器人 或回复机器人触发，普通群消息只记录、不回复。
  每轮是独立提问，可通过「回复某条消息」把被引用内容带进上下文；没有长期对话记忆。
* **模型切换**：`/choose` 打开按钮菜单（只有菜单主人能点），选择会存进 SQLite，重启不丢。
  默认模型 `agnes-2.0-flash`，可选 `agnes-2.5-flash`、`agnes-2.5-pro`、`agnes-2.5-pro-alpha`。
* **图片分析**：发送图片并 @机器人，或回复一张图片提问（单图上限 10MB）。不提供图片/视频生成。
* **群聊总结**：群里有效消息攒满 `AUTO_SUMMARY_MESSAGE_COUNT`（默认 100）条自动总结一次，
  总结成功才删除被总结的那批消息；`/summary` 手动总结最近 `SUMMARY_MAX_MESSAGES`（默认 200）条，
  话题标题可点击跳回原消息。
* **限流**：同一用户两次 AI 请求至少间隔 `AI_COOLDOWN_SECONDS`（默认 2 秒）。

AI 接口采用 OpenAI 兼容格式，**厂商无关**，换服务商只需改 `AGNES_BASE_URL` / `AGNES_API_KEY`
和 `config.py` 里的模型表。

---

## 🚀 部署

需要 Python 3.10+。

```bash
pip install -r requirements.txt
python main.py
```

必填环境变量（参考 `.env.example`）：

| 变量 | 说明 |
|---|---|
| `TELEGRAM_TOKEN` | BotFather 给的机器人 token（也兼容旧名 `TELEGRAM_BOT_TOKEN`） |
| `AGNES_API_KEY` | AI 服务的 API key |
| `AGNES_BASE_URL` | AI 服务的 OpenAI 兼容接口地址 |

可选：`DEFAULT_MODEL`、`IMAGE_MODEL`（图片专用模型，默认跟随默认模型）、
`AUTO_SUMMARY_MESSAGE_COUNT`、`SUMMARY_MAX_MESSAGES`、`AI_MAX_TOKENS`、
`AI_COOLDOWN_SECONDS`、`DB_FILE`（SQLite 文件路径）、`PORT`（健康检查端口，默认 10000）。

注意：

* 群聊总结要记录普通群消息，需在 BotFather 里用 `/setprivacy` 关闭隐私模式，
  并把机器人移出群再重新拉入才生效。
* SQLite 在免费平台重启/重新部署后可能丢失（群聊记录与模型选择会重置），
  需要持久化时把 `DB_FILE` 指到持久磁盘路径。
* 机器人重启后不会补答停机期间积压的旧消息（`drop_pending_updates`），避免刷屏。

---

## 🧪 测试

```bash
python -m unittest discover -s tests
```

---

## 🔒 隐私与安全

1. **切勿将 API Key / Bot Token 写进代码或提交到 GitHub**，一律用环境变量。
2. 本地调试的 `.env` 已在 `.gitignore` 中，不要手动提交。
3. Telegram 消息会转发给第三方 AI 服务；群聊记录会存入本地 SQLite 供总结使用。
   部署前请向群成员说明，不要发送敏感信息。
4. 日志不记录消息原文；`httpx` 日志已压到 WARNING，避免 bot token 出现在日志里。

---

## 📄 License

本项目仅供学习、研究和个人使用。

---

## 🎁 特别鸣谢

感谢 [@hwxlikemi](https://github.com/hwxlikemi) 对本项目提供的帮助与支持！
