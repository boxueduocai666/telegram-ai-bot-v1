"""AI 调用：OpenAI 兼容接口（默认 Agnes），异步客户端，不阻塞机器人处理其他消息。"""

import base64
import logging

from openai import AsyncOpenAI

import database
from config import (
    AGNES_API_KEY,
    AGNES_BASE_URL,
    AI_MAX_TOKENS,
    CHAT_MODELS,
    DEFAULT_MODEL,
    IMAGE_MODEL,
)

logger = logging.getLogger(__name__)

_client: AsyncOpenAI | None = None
_model_cache: dict[int, str] = {}


def _get_client() -> AsyncOpenAI:
    """懒创建客户端：导入模块时不要求密钥已配置，方便离线测试。"""
    global _client
    if _client is None:
        _client = AsyncOpenAI(
            api_key=AGNES_API_KEY,
            base_url=AGNES_BASE_URL,
            timeout=60.0,
            max_retries=1,
        )
    return _client


def get_user_model(user_id: int) -> str:
    if user_id in _model_cache:
        return _model_cache[user_id]
    saved = None
    try:
        saved = database.get_user_model_name(user_id)
    except Exception:
        logger.warning("读取用户模型选择失败，使用默认模型", exc_info=True)
    model = saved if saved in CHAT_MODELS else DEFAULT_MODEL
    _model_cache[user_id] = model
    return model


def set_user_model(user_id: int, model_name: str) -> bool:
    if model_name not in CHAT_MODELS:
        return False
    _model_cache[user_id] = model_name
    try:
        database.set_user_model_name(user_id, model_name)
    except Exception:
        # 落库失败不影响本次使用，只是重启后会回到默认模型。
        logger.warning("保存用户模型选择失败", exc_info=True)
    return True


def get_model_display_name(model_name: str) -> str:
    info = CHAT_MODELS.get(model_name)
    return info.get("name", model_name) if info else model_name


def _extract_content(response) -> str:
    if not response.choices:
        return ""
    content = response.choices[0].message.content
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):  # 部分兼容接口返回分段内容
        parts = [
            part.get("text", "") if isinstance(part, dict)
            else getattr(part, "text", "") or ""
            for part in content
        ]
        return "".join(parts).strip()
    return ""


async def ask_agnes(
    prompt: str,
    user_id: int | None = None,
    system_prompt: str | None = None,
    model_name: str | None = None,
) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        return "AI 没有收到有效的问题。"

    if model_name is None:
        model_name = get_user_model(user_id) if user_id is not None else DEFAULT_MODEL
    if model_name not in CHAT_MODELS:
        model_name = DEFAULT_MODEL

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    response = await _get_client().chat.completions.create(
        model=model_name,
        messages=messages,
        max_tokens=AI_MAX_TOKENS,
    )
    return _extract_content(response) or "AI 返回了空内容。"


async def analyze_image(target_photo, user_prompt: str, quote_context: str = "") -> str:
    photo_file = await target_photo.get_file()
    image_bytes = await photo_file.download_as_bytearray()
    if not image_bytes:
        raise RuntimeError("Telegram 图片下载失败。")

    image_url = "data:image/jpeg;base64," + base64.b64encode(
        bytes(image_bytes)
    ).decode("utf-8")

    prompt = user_prompt.strip() if isinstance(user_prompt, str) else ""
    if not prompt:
        prompt = (
            "请详细分析这张图片。\n\n"
            "描述图片中的主要内容、人物、物体、环境以及能够从图片中明确判断出的信息。\n\n"
            "不要凭空编造图片中不存在的信息。"
        )
    if quote_context:
        prompt = quote_context + "\n用户的问题：\n" + prompt

    response = await _get_client().chat.completions.create(
        model=IMAGE_MODEL,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            }
        ],
        max_tokens=AI_MAX_TOKENS,
    )
    return _extract_content(response) or "AI 返回了空的图片分析结果。"
