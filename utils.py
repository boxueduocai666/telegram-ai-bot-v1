"""通用工具：消息文字/引用提取、AI 回复的 Markdown→Telegram HTML 排版与发送。"""

import html
import logging
import re

from config import MAX_TELEGRAM_LENGTH

logger = logging.getLogger(__name__)

# 私有区字符做占位符，正常文本里不会出现，避免和 AI 输出撞车。
_PLACEHOLDER = chr(0xE000) + "{}" + chr(0xE001)
_MAX_QUOTE_CHARS = 2000


def get_message_text(message) -> str:
    if not message:
        return ""
    return message.text or message.caption or ""


def build_quote_context(message) -> str:
    """把被回复（引用）的消息拼成给 AI 的上下文，没有引用时返回空串。"""
    replied = getattr(message, "reply_to_message", None)
    if not replied:
        return ""

    text = get_message_text(replied).strip()
    if not text:
        if replied.photo:
            text = "[这是一条图片消息，图片本身未提供文字内容。]"
        elif replied.document:
            text = "[这是一条文件消息。]"
        elif replied.video:
            text = "[这是一条视频消息。]"
        else:
            text = "[该消息没有文字内容。]"
    if len(text) > _MAX_QUOTE_CHARS:
        text = text[:_MAX_QUOTE_CHARS] + "……（引用过长，已截断）"

    user = replied.from_user
    if user:
        name = user.first_name or user.username or "未知用户"
        if user.username:
            name += f" (@{user.username})"
    else:
        name = "未知用户"

    return (
        "\n\n【用户引用的消息】\n--------------------\n"
        f"发送者：{name}\n消息内容：{text}\n--------------------\n"
        "请结合这条被引用的消息理解用户的问题。\n"
    )


def split_text(text: str, limit: int = 3500) -> list[str]:
    """按行把长文本切成不超过 limit 的块，切分发生在排版之前，
    避免把 HTML 标签或实体截成两半。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []

    chunks, current = [], ""
    for paragraph in text.split("\n"):
        piece = paragraph
        while len(piece) > limit:  # 单行超长时硬切
            if current:
                chunks.append(current)
                current = ""
            chunks.append(piece[:limit])
            piece = piece[limit:]
        candidate = f"{current}\n{piece}" if current else piece
        if len(candidate) > limit:
            chunks.append(current)
            current = piece
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def format_ai_reply(text) -> str:
    """把 AI 的 Markdown 转成 Telegram 支持的 HTML 子集。

    顺序很关键：代码块/行内代码/链接先占位保护，再转义 HTML，
    最后才做加粗/斜体/标题等替换，代码里的 ** 不会被误伤。
    """
    if not text or not str(text).strip():
        return "AI 没有返回内容。"
    text = str(text).strip()

    protected: dict[str, str] = {}

    def protect(rendered: str) -> str:
        key = _PLACEHOLDER.format(len(protected))
        protected[key] = rendered
        return key

    text = re.sub(
        r"```(?:\w+)?\n?(.*?)```",
        lambda m: protect(
            f"<pre>{html.escape(m.group(1).rstrip(), quote=False)}</pre>"
        ),
        text,
        flags=re.S,
    )
    text = re.sub(
        r"`([^`\n]+)`",
        lambda m: protect(
            f"<code>{html.escape(m.group(1), quote=False)}</code>"
        ),
        text,
    )
    text = re.sub(
        r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
        lambda m: protect(
            f'<a href="{html.escape(m.group(2), quote=True)}">'
            f"{html.escape(m.group(1), quote=False)}</a>"
        ),
        text,
    )

    text = html.escape(text, quote=False)

    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.S)
    text = re.sub(r"(?m)^#{1,6}\s*(.+)$", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"(?m)^[ \t]*[-*]\s+", "• ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    for key, rendered in protected.items():
        text = text.replace(key, rendered)
    return text


async def edit_ai_message(context, chat_id: int, message_id: int, text: str) -> None:
    """把 AI 回复写进占位消息；过长则拆成多条，HTML 失败则退回纯文本，
    占位消息已被删则直接新发一条。总之不让回复丢掉。"""
    chunks = split_text(text) or ["AI 没有返回内容。"]

    for index, chunk in enumerate(chunks):
        formatted = format_ai_reply(chunk)
        if index == 0:
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=formatted[:MAX_TELEGRAM_LENGTH],
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                continue
            except Exception:
                logger.warning("HTML 编辑失败，退回纯文本", exc_info=True)
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=chunk[:MAX_TELEGRAM_LENGTH],
                    disable_web_page_preview=True,
                )
                continue
            except Exception:
                logger.warning("占位消息编辑失败，改发新消息", exc_info=True)
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=formatted[:MAX_TELEGRAM_LENGTH],
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception:
            logger.warning("HTML 发送失败，退回纯文本", exc_info=True)
            await context.bot.send_message(
                chat_id=chat_id,
                text=chunk[:MAX_TELEGRAM_LENGTH],
                disable_web_page_preview=True,
            )
