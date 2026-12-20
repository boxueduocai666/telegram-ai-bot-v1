"""环境变量与模型配置。

导入本模块不会因为缺少密钥而报错，方便离线测试；
真正启动时由 main 调用 validate_config() 做完整校验。
"""

import os


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"环境变量 {name} 必须是整数，当前值：{raw!r}") from None
    if value < minimum:
        raise RuntimeError(f"环境变量 {name} 必须 >= {minimum}，当前值：{value}")
    return value


# Telegram Bot（兼容旧变量名 TELEGRAM_BOT_TOKEN）
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")

# Agnes / OpenAI 兼容 API
AGNES_API_KEY = os.getenv("AGNES_API_KEY")
AGNES_BASE_URL = os.getenv("AGNES_BASE_URL")

CHAT_MODELS = {
    "agnes-2.0-flash": {
        "name": "Agnes 2.0 Flash",
        "description": "速度快，适合日常聊天和普通问题。",
    },
    "agnes-2.5-flash": {
        "name": "Agnes 2.5 Flash",
        "description": "速度与能力比较均衡。",
    },
    "agnes-2.5-pro": {
        "name": "Agnes 2.5 Pro",
        "description": "更强的推理和复杂问题处理能力。",
    },
    "agnes-2.5-pro-alpha": {
        "name": "Agnes 2.5 Pro Alpha",
        "description": "实验性高级模型，适合复杂任务。",
    },
}

DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "agnes-2.0-flash")
# 图片模型可单独指定（允许不在 CHAT_MODELS 里的专用视觉模型），默认跟随默认模型。
IMAGE_MODEL = os.getenv("IMAGE_MODEL") or DEFAULT_MODEL

# 群聊自动总结：攒满多少条有效消息触发一次
AUTO_SUMMARY_MESSAGE_COUNT = _env_int("AUTO_SUMMARY_MESSAGE_COUNT", 100)
# 手动 /summary 最多取最近多少条，避免记录堆积时把上下文撑爆
SUMMARY_MAX_MESSAGES = _env_int("SUMMARY_MAX_MESSAGES", 200)
# 单次 AI 回复的输出上限，控制费用与超长回复
AI_MAX_TOKENS = _env_int("AI_MAX_TOKENS", 2000, minimum=64)
# 同一用户两次 AI 请求的最小间隔（秒），0 表示不限流
AI_COOLDOWN_SECONDS = _env_int("AI_COOLDOWN_SECONDS", 2, minimum=0)

MAX_TELEGRAM_LENGTH = 4000
DB_FILE = os.getenv("DB_FILE", "bot_data.db")


def validate_config() -> None:
    """启动前校验必填配置，缺什么一次性说清楚。"""
    missing = [
        name
        for name, value in (
            ("TELEGRAM_TOKEN", TELEGRAM_TOKEN),
            ("AGNES_API_KEY", AGNES_API_KEY),
            ("AGNES_BASE_URL", AGNES_BASE_URL),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            "缺少环境变量：" + "、".join(missing)
            + "。请在部署平台的 Environment 中配置，本地调试可参考 .env.example。"
        )
    if DEFAULT_MODEL not in CHAT_MODELS:
        raise RuntimeError(
            f"DEFAULT_MODEL 无效：{DEFAULT_MODEL}，可选：{', '.join(CHAT_MODELS)}"
        )
