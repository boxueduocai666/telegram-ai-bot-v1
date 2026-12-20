"""离线测试：不连 Telegram、不调 AI 接口。运行：python -m unittest discover -s tests"""

import asyncio
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bot_logic
import config
import database
from utils import format_ai_reply, split_text


class FormatReplyTest(unittest.TestCase):
    def test_bold_and_escape(self):
        self.assertEqual(format_ai_reply("**重点** <script>"),
                         "<b>重点</b> &lt;script&gt;")

    def test_code_block_not_reformatted(self):
        out = format_ai_reply("```\n**not bold** <b>\n```")
        self.assertIn("<pre>**not bold** &lt;b&gt;</pre>", out)

    def test_link_escaped(self):
        out = format_ai_reply("[点这里](https://example.com/?a=1&b=2)")
        self.assertIn('<a href="https://example.com/?a=1&amp;b=2">点这里</a>', out)

    def test_placeholder_like_text_untouched(self):
        self.assertIn("__MARKDOWN_LINK_0__",
                      format_ai_reply("原文 __MARKDOWN_LINK_0__ 保留"))

    def test_split_text(self):
        chunks = split_text("\n".join(["x" * 100] * 100), limit=350)
        self.assertTrue(all(len(c) <= 350 for c in chunks))
        self.assertEqual(split_text("y" * 1000, limit=300).__len__(), 4)
        self.assertEqual(split_text(""), [])


class TriggerTest(unittest.TestCase):
    def test_meaningful(self):
        self.assertFalse(bot_logic.is_meaningful_message("哈哈"))
        self.assertFalse(bot_logic.is_meaningful_message("OK"))
        self.assertFalse(bot_logic.is_meaningful_message("6"))
        self.assertTrue(bot_logic.is_meaningful_message("今天天气怎么样"))

    def test_strip_mention_case_insensitive(self):
        self.assertEqual(bot_logic.strip_bot_mention("@MyBot 你好", "mybot"), "你好")
        self.assertEqual(bot_logic.strip_bot_mention("@other 你好", "mybot"),
                         "@other 你好")

    def test_mention_entity_utf16_offset(self):
        # 😀 在 UTF-16 里占 2 个码元，entity offset 因此是 3 而不是 Python 的 2。
        text = "😀 @MyBot hi"
        entity = SimpleNamespace(type="mention", offset=3, length=6, user=None)
        self.assertTrue(bot_logic.text_mentions_bot(text, [entity], 1, "mybot"))
        self.assertFalse(bot_logic.text_mentions_bot("hello", [], 1, "mybot"))


class SummaryHelperTest(unittest.TestCase):
    def test_chat_link_prefix(self):
        self.assertEqual(bot_logic.chat_link_prefix(-100123, "grp"),
                         "https://t.me/grp")
        self.assertEqual(bot_logic.chat_link_prefix(-100123456, None),
                         "https://t.me/c/123456")

    def test_apply_topic_links(self):
        history = [{"message_id": 11}, {"message_id": 22}]
        out = bot_logic.apply_topic_links(
            "[TOPIC:话题A|MSG:2]\n正文 https://t.me/x/1\n[TOPIC:话题B|MSG:99]",
            history, "https://t.me/c/123",
        )
        self.assertIn('<a href="https://t.me/c/123/22">📌 话题A</a>', out)
        self.assertIn("📌 话题B", out)          # 编号越界时只留标题
        self.assertNotIn("https://t.me/x/1", out)  # AI 编的链接被删掉


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db_file = database.DB_FILE
        database.DB_FILE = os.path.join(self.tmp.name, "test.db")
        database.init_database()

    def tearDown(self):
        database.DB_FILE = self.old_db_file
        self.tmp.cleanup()

    def test_dedupe_and_order(self):
        self.assertTrue(database.save_message(1, 10, "a", "第一条"))
        self.assertFalse(database.save_message(1, 10, "a", "第一条"))  # 重复到达
        database.save_message(1, 11, "b", "第二条")
        database.save_message(1, 12, "c", "第三条")
        self.assertEqual(database.get_message_count(1), 3)
        self.assertEqual(
            [m["message_id"] for m in database.get_oldest_messages(1, 2)], [10, 11])
        self.assertEqual(
            [m["message_id"] for m in database.get_recent_messages(1, 2)], [11, 12])

    def test_delete_by_id_keeps_new_arrivals(self):
        for mid in (10, 11, 12):
            database.save_message(1, mid, "a", f"消息{mid}")
        batch = database.get_oldest_messages(1, 3)
        database.save_message(1, 13, "a", "总结期间新到的")
        database.delete_messages_by_id([m["id"] for m in batch])
        self.assertEqual(
            [m["message_id"] for m in database.get_recent_messages(1, 10)], [13])

    def test_user_model_roundtrip(self):
        self.assertIsNone(database.get_user_model_name(42))
        database.set_user_model_name(42, "agnes-2.5-pro")
        database.set_user_model_name(42, "agnes-2.0-flash")
        self.assertEqual(database.get_user_model_name(42), "agnes-2.0-flash")


class AutoSummaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db_file = database.DB_FILE
        database.DB_FILE = os.path.join(self.tmp.name, "test.db")
        database.init_database()
        bot_logic._summary_locks.clear()
        bot_logic._summary_cooldown_until.clear()
        self.sent = []

        async def fake_send(chat_id, text, **kwargs):
            self.sent.append(text)

        self.context = SimpleNamespace(bot=SimpleNamespace(send_message=fake_send))
        for mid in (1, 2, 3):
            database.save_message(9, mid, "a", f"讨论内容{mid}")

    def tearDown(self):
        database.DB_FILE = self.old_db_file
        self.tmp.cleanup()

    def test_success_deletes_only_summarized_batch(self):
        async def fake_ask(prompt, system_prompt=None):
            database.save_message(9, 4, "a", "总结期间新到的")
            return "总结正文"

        with patch.object(bot_logic, "AUTO_SUMMARY_MESSAGE_COUNT", 3), \
                patch.object(bot_logic, "ask_agnes", fake_ask):
            ok = asyncio.run(bot_logic.auto_summary(9, self.context))
        self.assertTrue(ok)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(
            [m["message_id"] for m in database.get_recent_messages(9, 10)], [4])

    def test_failure_keeps_messages_and_cools_down(self):
        calls = 0

        async def failing_ask(prompt, system_prompt=None):
            nonlocal calls
            calls += 1
            raise RuntimeError("upstream down")

        with patch.object(bot_logic, "AUTO_SUMMARY_MESSAGE_COUNT", 3), \
                patch.object(bot_logic, "ask_agnes", failing_ask):
            self.assertFalse(asyncio.run(bot_logic.auto_summary(9, self.context)))
            self.assertFalse(asyncio.run(bot_logic.auto_summary(9, self.context)))
        self.assertEqual(calls, 1)  # 冷却期内不重试
        self.assertEqual(database.get_message_count(9), 3)


class ConfigTest(unittest.TestCase):
    def test_validate_reports_all_missing(self):
        with patch.object(config, "TELEGRAM_TOKEN", None), \
                patch.object(config, "AGNES_API_KEY", None), \
                patch.object(config, "AGNES_BASE_URL", None):
            with self.assertRaises(RuntimeError) as ctx:
                config.validate_config()
        for name in ("TELEGRAM_TOKEN", "AGNES_API_KEY", "AGNES_BASE_URL"):
            self.assertIn(name, str(ctx.exception))

    def test_env_int_rejects_garbage(self):
        with patch.dict(os.environ, {"SOME_COUNT": "abc"}):
            with self.assertRaises(RuntimeError):
                config._env_int("SOME_COUNT", 1)


if __name__ == "__main__":
    unittest.main()
