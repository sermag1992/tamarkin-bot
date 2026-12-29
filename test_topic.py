import os
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from config import Config
from telegram_poster import TelegramPoster


class TopicTests(unittest.IsolatedAsyncioTestCase):
    async def test_photo_and_text_target_topic(self):
        bot = AsyncMock()
        poster = TelegramPoster(bot, "@sam_sebe_marketer", 202)
        with patch("telegram_poster.apply_watermark", return_value=b"image"):
            self.assertTrue(await poster.post("title", "body", "https://example.com", b"image"))
        self.assertTrue(await poster.post_text("title", "body", "https://example.com"))
        self.assertEqual(bot.send_photo.await_args.kwargs["message_thread_id"], 202)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 202)
        self.assertEqual(bot.send_photo.await_args.kwargs["chat_id"], "@sam_sebe_marketer")

    async def test_closed_topic_never_reopens_general(self):
        bot = AsyncMock()
        poster = TelegramPoster(bot, "@sam_sebe_marketer", 202)
        error = TelegramBadRequest(method=SendMessage(chat_id="@sam_sebe_marketer", text="test"), message="TOPIC_CLOSED")
        with patch.object(poster, "_send_message", side_effect=error):
            self.assertFalse(await poster.post_text("title", "body", "https://example.com"))
        bot.reopen_general_forum_topic.assert_not_called()

    def test_config_uses_topic_202(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test", "TELEGRAM_CHANNEL_ID": "@sam_sebe_marketer", "RSS_URLS": "https://example.com", "TELEGRAM_TOPIC_ID": ""}):
            self.assertEqual(Config.from_env().TELEGRAM_TOPIC_ID, 202)


if __name__ == "__main__":
    unittest.main()
