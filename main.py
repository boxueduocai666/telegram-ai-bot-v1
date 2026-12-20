"""入口：Flask 健康检查（供 Render 等平台探活）+ Telegram 长轮询。

注意：本项目用长轮询收消息，不是 Webhook；不需要配置 Webhook 地址或密钥。
"""

import logging
import os
import threading

from flask import Flask
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import database
from ai_logic import get_model_display_name, get_user_model, set_user_model
from bot_logic import handle_message, handle_summary
from config import CHAT_MODELS, DEFAULT_MODEL, TELEGRAM_TOKEN, validate_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# httpx 会把带 bot token 的请求 URL 打进日志，必须压住。
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

flask_app = Flask(__name__)


@flask_app.route("/")
def health():
    return "Agnes Telegram Bot is running.", 200


@flask_app.route("/health")
def health_check():
    return "OK", 200


def run_health_server() -> None:
    port = int(os.getenv("PORT", "10000"))
    flask_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    current_name = get_model_display_name(get_user_model(update.effective_user.id))
    await update.message.reply_text(
        "🤖 <b>Agnes AI Telegram Bot</b>\n\n"
        "你好！我是群聊 AI 助手。\n\n"
        f"🧠 当前模型：<b>{current_name}</b>\n\n"
        "你可以：\n\n"
        "• 在群里 @我提问\n"
        "• 回复我的消息继续聊天\n"
        "• 发送图片让我分析\n"
        "• 使用 /choose 切换模型\n"
        "• 使用 /model 查看当前模型\n"
        "• 使用 /summary 总结群聊\n\n"
        "输入 /help 查看完整功能。",
        parse_mode="HTML",
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text(
        "📚 <b>功能菜单</b>\n\n"
        "🤖 <b>AI 对话</b>\n"
        "私聊直接发消息；群里 @机器人 + 问题，或者回复机器人的消息。\n\n"
        "🧠 <b>模型选择</b>\n/choose\n打开模型选择菜单。\n\n"
        "ℹ️ <b>当前模型</b>\n/model\n查看当前使用的模型。\n\n"
        "🖼️ <b>图片理解</b>\n"
        "发送图片并 @机器人，或者回复一张图片提问，机器人可以分析图片。\n\n"
        "📝 <b>群聊总结</b>\n/summary\n总结机器人记录到的群聊内容。\n\n"
        "💡 群聊中机器人不会主动回复普通消息，"
        "只有 @机器人、回复机器人或相关命令才会触发。",
        parse_mode="HTML",
    )


async def model_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    current_model = get_user_model(update.effective_user.id)
    description = CHAT_MODELS.get(current_model, {}).get("description", "")
    await update.message.reply_text(
        "💡 <b>当前模型</b>\n\n"
        f"🧠 <b>{get_model_display_name(current_model)}</b>\n\n"
        f"⚙️ 模型 ID：<code>{current_model}</code>\n\n"
        f"📌 {description}\n\n"
        "使用 /choose 可以切换模型。",
        parse_mode="HTML",
    )


async def choose_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    user_id = update.effective_user.id
    current_model = get_user_model(user_id)
    keyboard = []
    for model_id, info in CHAT_MODELS.items():
        name = info.get("name", model_id)
        if model_id == current_model:
            name = "✅ " + name
        # callback 里带上菜单主人，只有本人能点，避免群里别人乱点。
        keyboard.append([InlineKeyboardButton(
            name, callback_data=f"choose:{user_id}:{model_id}"
        )])
    keyboard.append([InlineKeyboardButton(
        "❌ 关闭", callback_data=f"choose:{user_id}:close"
    )])
    await update.message.reply_text(
        "🧠 <b>选择 AI 模型</b>\n\n"
        "点击下面的模型即可切换。\n\n"
        f"当前：<b>{get_model_display_name(current_model)}</b>",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )


async def choose_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not query.data.startswith("choose:"):
        return

    parts = query.data.split(":", 2)
    if len(parts) == 3:  # choose:<owner_id>:<model|close>
        owner_id, value = parts[1], parts[2]
        if owner_id.isdigit() and int(owner_id) != query.from_user.id:
            await query.answer("这是别人的模型菜单，请自己发送 /choose。", show_alert=True)
            return
    else:  # 旧版菜单 choose:<model|close>
        value = parts[1]

    await query.answer()
    if value == "close":
        await query.edit_message_text("❌ 已关闭模型选择菜单。")
        return
    if value not in CHAT_MODELS or not set_user_model(query.from_user.id, value):
        await query.edit_message_text("❌ 无效的模型。\n\n请重新使用 /choose。")
        return

    description = CHAT_MODELS[value].get("description", "")
    await query.edit_message_text(
        "✅ <b>模型切换成功！</b>\n\n"
        f"🧠 当前模型：<b>{get_model_display_name(value)}</b>\n\n"
        f"📌 {description}\n\n"
        "之后你的 AI 对话将使用这个模型。",
        parse_mode="HTML",
    )


async def setup_bot_commands(application: Application) -> None:
    await application.bot.set_my_commands([
        BotCommand("start", "开始使用机器人"),
        BotCommand("help", "查看帮助"),
        BotCommand("choose", "选择 AI 模型"),
        BotCommand("model", "查看当前模型"),
        BotCommand("summary", "总结群聊"),
    ])
    logger.info("Telegram 命令菜单设置完成")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("处理更新时出错", exc_info=context.error)


def main() -> None:
    validate_config()
    database.init_database()
    logger.info("SQLite 初始化完成")

    threading.Thread(target=run_health_server, daemon=True).start()
    logger.info("健康检查服务已启动")

    application = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .post_init(setup_bot_commands)
        # 并发处理：一个人的慢请求不堵其他人（AI 调用本身也是异步的）。
        .concurrent_updates(True)
        .build()
    )
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("choose", choose_command))
    application.add_handler(CommandHandler("model", model_command))
    application.add_handler(CommandHandler("summary", handle_summary))
    application.add_handler(CallbackQueryHandler(choose_callback, pattern=r"^choose:"))
    application.add_handler(MessageHandler(filters.ALL, handle_message))
    application.add_error_handler(on_error)

    logger.info("Agnes Telegram Bot 启动，默认模型：%s", DEFAULT_MODEL)
    # drop_pending_updates：重启后不补答停机期间积压的旧消息，避免刷屏。
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
