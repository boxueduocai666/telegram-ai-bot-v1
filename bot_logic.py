"""Telegram 消息处理：触发判断、群聊记录、AI 对话、图片分析、群聊总结。"""

import asyncio
import html
import logging
import re
import time

from telegram import Update
from telegram.constants import ChatType
from telegram.ext import ContextTypes

import database
from ai_logic import analyze_image, ask_agnes, get_user_model
from config import (
    AI_COOLDOWN_SECONDS,
    AUTO_SUMMARY_MESSAGE_COUNT,
    MAX_TELEGRAM_LENGTH,
    SUMMARY_MAX_MESSAGES,
)
from utils import (
    build_quote_context,
    edit_ai_message,
    format_ai_reply,
    get_message_text,
    split_text,
)

logger = logging.getLogger(__name__)

IGNORED_MESSAGES = {
    "你好", "嗨", "哈喽", "hello", "hi", "早", "早上好", "晚上好", "晚安",
    "哈哈", "哈哈哈", "哈哈哈哈", "嗯", "哦", "噢", "啊", "好的", "好",
    "收到", "ok", "666", "6",
}

CHAT_SYSTEM_PROMPT = (
    "你是一个智能 Telegram AI 助手。\n\n"
    "你的回答会直接发送到 Telegram。\n\n"
    "要求：\n"
    "1. 使用自然、清晰的中文。\n"
    "2. 不要输出 HTML 标签。\n"
    "3. 可以使用 Markdown。\n"
    "4. 重要结论可以加粗。\n"
    "5. 可以使用 emoji 小标题。\n"
    "6. 不要把内容挤成一大段。\n"
    "7. 每个主要观点之间留一个空行。\n"
    "8. 列表使用 - 或 1. 2. 3.。\n"
    "9. 简单问题直接回答。\n"
    "10. 如果用户引用了消息，必须结合引用内容。\n"
)

_MAX_PHOTO_BYTES = 10_000_000
# 自动总结失败后 10 分钟内不重试，避免每条新消息都烧一次额度。
_SUMMARY_FAILURE_COOLDOWN = 600

_summary_locks: dict[int, asyncio.Lock] = {}
_summary_cooldown_until: dict[int, float] = {}
_last_ai_at: dict[int, float] = {}


def is_meaningful_message(text: str) -> bool:
    cleaned = (text or "").strip()
    return len(cleaned) > 1 and cleaned.lower() not in IGNORED_MESSAGES


def _entity_text(text: str, entity) -> str:
    """Telegram 的 entity offset/length 以 UTF-16 码元计，不能直接切 Python 字符串。"""
    encoded = text.encode("utf-16-le")
    start = entity.offset * 2
    end = start + entity.length * 2
    return encoded[start:end].decode("utf-16-le", errors="ignore")


def text_mentions_bot(text: str, entities, bot_id, bot_username) -> bool:
    for entity in entities or []:
        if entity.type == "text_mention" and entity.user and entity.user.id == bot_id:
            return True
        if entity.type == "mention" and bot_username:
            if _entity_text(text, entity).lower() == f"@{bot_username.lower()}":
                return True
    if bot_username and text:
        pattern = rf"@{re.escape(bot_username)}\b"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return False


def strip_bot_mention(text: str, bot_username) -> str:
    if not bot_username:
        return text.strip()
    pattern = rf"@{re.escape(bot_username)}\b"
    return re.sub(pattern, "", text, flags=re.IGNORECASE).strip()


async def _bot_identity(context) -> tuple[int | None, str | None]:
    """机器人 ID/用户名启动后由框架缓存，不必每条消息都调 get_me。"""
    bot = context.bot
    if getattr(bot, "id", None) and getattr(bot, "username", None):
        return bot.id, bot.username
    cached = context.bot_data.get("bot_identity")
    if cached:
        return cached
    me = await bot.get_me()
    identity = (me.id, me.username)
    context.bot_data["bot_identity"] = identity
    return identity


def _ai_cooldown_ok(user_id: int) -> bool:
    if AI_COOLDOWN_SECONDS <= 0:
        return True
    now = time.monotonic()
    if now - _last_ai_at.get(user_id, 0) < AI_COOLDOWN_SECONDS:
        return False
    _last_ai_at[user_id] = now
    if len(_last_ai_at) > 1000:  # 顺手清理过期记录，避免字典无限涨
        cutoff = now - AI_COOLDOWN_SECONDS
        for uid in [u for u, t in _last_ai_at.items() if t < cutoff]:
            del _last_ai_at[uid]
    return True


# ============================================================
# 群聊总结（手动与自动共用一套逻辑）
# ============================================================

def _format_history(history: list[dict]) -> str:
    return "\n\n".join(
        f"[MSG:{index}]\n用户：{item['user']}\n内容：{item['text']}"
        for index, item in enumerate(history, start=1)
    )


def _summary_system_prompt(with_topic_links: bool) -> str:
    prompt = (
        "你是一个 Telegram 群聊总结助手。\n\n"
        "请根据聊天记录总结最近的讨论内容。\n\n"
        "要求：\n"
        "1. 过滤无意义的闲聊、打招呼和简单回应。\n"
        "2. 找出主要讨论话题，总结重要观点、问题和结论。\n"
        "3. 不要编造聊天记录中不存在的内容，没有明确结论时不要强行制造结论。\n"
        "4. 使用自然中文和 Markdown 排版，重要内容可以使用 **加粗**。\n"
        "5. 使用简洁的 emoji 小标题。\n"
    )
    if with_topic_links:
        prompt += (
            "6. 每个主要话题必须使用：[TOPIC:话题标题|MSG:消息编号]\n"
            "7. MSG 必须是聊天记录中真实存在的编号，每个话题只选一条最有代表性的消息。\n"
            "8. 不要输出完整 URL，不要生成“相关消息”区域。\n"
        )
    else:
        prompt += "6. 不需要输出消息链接，也不需要输出 MSG 编号。\n"
    return prompt + "\n最后给出：\n💡 **总体结论**"


def chat_link_prefix(chat_id: int, username: str | None) -> str:
    if username:
        return f"https://t.me/{username}"
    cid = str(chat_id)
    cid = cid[4:] if cid.startswith("-100") else cid.lstrip("-")
    return f"https://t.me/c/{cid}"


def apply_topic_links(result: str, history: list[dict], link_prefix: str) -> str:
    """把 AI 输出的 [TOPIC:标题|MSG:n] 换成可点击的消息链接，并完成 HTML 排版。"""
    result = re.sub(r"https?://t\.me/[^\s)\]>]+", "", result)
    result = re.sub(
        r"\n*🔗\s*(?:\*\*)?相关消息(?:\*\*)?.*", "", result, flags=re.S
    ).strip()

    links: dict[str, tuple[str, str]] = {}

    def replace_topic(match: re.Match) -> str:
        title = match.group(1).strip()
        index = int(match.group(2))
        if not 1 <= index <= len(history):
            return f"📌 {title}"
        placeholder = chr(0xE000) + f"topic{len(links)}" + chr(0xE001)
        links[placeholder] = (
            title,
            f"{link_prefix}/{history[index - 1]['message_id']}",
        )
        return placeholder

    result = re.sub(r"\[TOPIC:(.*?)\|MSG:(\d+)\]", replace_topic, result)
    final_text = format_ai_reply(result)
    for placeholder, (title, link) in links.items():
        anchor = (
            f'<a href="{html.escape(link, quote=True)}">'
            f"📌 {html.escape(title)}</a>"
        )
        final_text = final_text.replace(placeholder, anchor)
    return final_text


async def _send_formatted(context, chat_id: int, formatted: str,
                          edit_message_id: int | None = None) -> None:
    """发送已排版的 HTML 长文本：过长拆多条，HTML 失败退回纯文本。"""
    chunks = split_text(formatted, MAX_TELEGRAM_LENGTH - 100) or [formatted]
    for index, chunk in enumerate(chunks):
        if index == 0 and edit_message_id is not None:
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_id, message_id=edit_message_id, text=chunk,
                    parse_mode="HTML", disable_web_page_preview=True,
                )
                continue
            except Exception:
                logger.warning("总结 HTML 编辑失败，退回纯文本", exc_info=True)
                plain = html.unescape(re.sub(r"<[^>]+>", "", chunk))
                await context.bot.edit_message_text(
                    chat_id=chat_id, message_id=edit_message_id,
                    text=plain[:MAX_TELEGRAM_LENGTH],
                    disable_web_page_preview=True,
                )
                continue
        try:
            await context.bot.send_message(
                chat_id=chat_id, text=chunk, parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception:
            logger.warning("总结 HTML 发送失败，退回纯文本", exc_info=True)
            plain = html.unescape(re.sub(r"<[^>]+>", "", chunk))
            await context.bot.send_message(
                chat_id=chat_id, text=plain[:MAX_TELEGRAM_LENGTH],
                disable_web_page_preview=True,
            )


async def auto_summary(chat_id: int, context) -> bool:
    """攒满阈值后自动总结最旧的一批消息。成功才删除被总结的那批，
    总结期间新到的消息保留；失败进入冷却，不逐条重试。"""
    lock = _summary_locks.setdefault(chat_id, asyncio.Lock())
    if lock.locked() or time.monotonic() < _summary_cooldown_until.get(chat_id, 0):
        return False
    async with lock:
        history = database.get_oldest_messages(chat_id, AUTO_SUMMARY_MESSAGE_COUNT)
        if len(history) < AUTO_SUMMARY_MESSAGE_COUNT:
            return False
        try:
            reply = await ask_agnes(
                prompt="以下是需要总结的群聊记录：\n\n" + _format_history(history),
                system_prompt=_summary_system_prompt(with_topic_links=False),
            )
            if not reply or reply == "AI 返回了空内容。":
                raise RuntimeError("AI 没有返回总结内容")
            await _send_formatted(
                context, chat_id,
                "📝 <b>群聊自动总结</b>\n\n" + format_ai_reply(reply),
            )
        except Exception:
            logger.exception(
                "自动总结失败 chat_id=%s，记录保留，冷却 %s 秒",
                chat_id, _SUMMARY_FAILURE_COOLDOWN,
            )
            _summary_cooldown_until[chat_id] = (
                time.monotonic() + _SUMMARY_FAILURE_COOLDOWN
            )
            return False
        database.delete_messages_by_id([item["id"] for item in history])
        logger.info("自动总结完成 chat_id=%s messages=%s", chat_id, len(history))
        return True


async def handle_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_chat:
        return
    chat = update.effective_chat
    history = database.get_recent_messages(chat.id, SUMMARY_MAX_MESSAGES)
    if len(history) < 3:
        await update.message.reply_text(
            "📝 目前记录太少，至少需要 3 条有效消息才能进行总结。"
        )
        return

    status_msg = await update.message.reply_text("📝 正在生成群聊总结……")
    try:
        response = await ask_agnes(
            prompt="以下是聊天记录：\n\n" + _format_history(history),
            system_prompt=_summary_system_prompt(with_topic_links=True),
        )
        if not response or response == "AI 返回了空内容。":
            raise RuntimeError("AI 没有返回总结内容")
        final_text = apply_topic_links(
            response, history, chat_link_prefix(chat.id, chat.username)
        )
        await _send_formatted(
            context, chat.id, final_text, edit_message_id=status_msg.message_id
        )
    except Exception:
        logger.exception("群聊总结失败 chat_id=%s", chat.id)
        await _edit_plain(
            context, chat.id, status_msg.message_id, "❌ 群聊总结失败，请稍后再试。"
        )


# ============================================================
# 普通消息处理
# ============================================================

def _record_group_message(chat, message, user_name: str, text: str) -> None:
    """群聊有效消息入库供总结，包括图片 caption 与未 @ 的普通消息。"""
    record_text = text.strip()
    if message.photo and not record_text:
        record_text = "[发送了一张图片]"
    if not record_text or record_text.startswith("/"):
        return
    if record_text != "[发送了一张图片]" and not is_meaningful_message(record_text):
        return
    try:
        database.save_message(chat.id, message.message_id, user_name, record_text)
    except Exception:
        logger.exception("保存群聊消息失败 chat_id=%s", chat.id)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or not user:
        return

    bot_id, bot_username = await _bot_identity(context)
    text = get_message_text(message)
    quote_context = build_quote_context(message)
    is_private = chat.type == ChatType.PRIVATE
    entities = message.entities or message.caption_entities
    is_mentioned = text_mentions_bot(text, entities, bot_id, bot_username)
    replied = message.reply_to_message
    replied_user = replied.from_user if replied else None
    is_reply_to_bot = bool(replied_user and bot_id and replied_user.id == bot_id)
    user_name = user.first_name or user.username or "Anonymous"

    # 先记录再判断触发：图片 caption、未 @ 的普通消息也要进总结记录。
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        _record_group_message(chat, message, user_name, text)
        try:
            if database.get_message_count(chat.id) >= AUTO_SUMMARY_MESSAGE_COUNT:
                # 后台跑，不堵住当前这条消息的回复。
                context.application.create_task(auto_summary(chat.id, context))
        except Exception:
            logger.exception("自动总结调度失败 chat_id=%s", chat.id)

    triggered = is_private or is_mentioned or is_reply_to_bot

    # 图片：本条带图，或回复了一张图
    target_photo = None
    if message.photo:
        target_photo = message.photo[-1]
    elif replied and replied.photo:
        target_photo = replied.photo[-1]

    if target_photo:
        if not triggered:
            return
        if target_photo.file_size and target_photo.file_size > _MAX_PHOTO_BYTES:
            await message.reply_text("🖼️ 这张图片太大了，换一张小一点的试试。")
            return
        if not _ai_cooldown_ok(user.id):
            await message.reply_text("⏳ 太快了，稍等几秒再问我。")
            return
        processing_msg = await message.reply_text("🖼️ 正在看图……")
        try:
            reply = await analyze_image(
                target_photo, strip_bot_mention(text, bot_username), quote_context
            )
            await edit_ai_message(context, chat.id, processing_msg.message_id, reply)
        except Exception:
            logger.exception("图片分析失败 chat_id=%s", chat.id)
            await _edit_plain(
                context, chat.id, processing_msg.message_id,
                "❌ 图片分析失败，请稍后再试。",
            )
        return

    if not text.strip() or not triggered:
        return

    prompt = strip_bot_mention(text, bot_username)
    if not prompt:
        if quote_context:
            prompt = "请分析一下我引用的这条消息。"
        else:
            return
    if not _ai_cooldown_ok(user.id):
        await message.reply_text("⏳ 太快了，稍等几秒再问我。")
        return

    processing_msg = await message.reply_text("🤔")
    try:
        final_prompt = quote_context + (
            "\n【用户当前问题】\n--------------------\n"
            f"{prompt}\n--------------------"
        )
        logger.info(
            "AI 请求 chat_type=%s model=%s prompt_len=%s",
            chat.type, get_user_model(user.id), len(prompt),
        )
        reply = await ask_agnes(
            final_prompt, user_id=user.id, system_prompt=CHAT_SYSTEM_PROMPT
        )
        await edit_ai_message(context, chat.id, processing_msg.message_id, reply)
    except Exception:
        logger.exception("AI 请求失败 chat_id=%s", chat.id)
        await _edit_plain(
            context, chat.id, processing_msg.message_id, "❌ 请求失败，请稍后再试。"
        )


async def _edit_plain(context, chat_id: int, message_id: int, text: str) -> None:
    try:
        await context.bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text
        )
    except Exception:
        logger.warning("错误提示编辑失败", exc_info=True)
