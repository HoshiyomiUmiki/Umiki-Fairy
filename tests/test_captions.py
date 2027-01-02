import unittest
from unittest.mock import Mock
from bilinotify.core import bilibili, screenshot, textsafe
from bilinotify.core.engine import NotificationEngine
from bilinotify.core.qq import QQHTTPError


class CaptionTests(unittest.TestCase):
    def test_legacy_divider(self):
        d = dict(name="UP", title="标题", text="第一行\n---\n正文", type="DYNAMIC_TYPE_FORWARD")
        out = bilibili.dynamic_text(d, "{name}\n{text}\n=====\n{link}")
        self.assertNotIn("=====", out)
        self.assertNotIn("---", out)
        self.assertEqual(out.count("正文"), 1)
        self.assertIn("标题", out)

    def test_bold_is_explicit(self):
        d = dict(name="UP", title="我的视频", text="**外部**", jump_url="https://example.org")
        msg = bilibili.video_text(d, "**{title}**\n{name}\n{text}\n{jump_url}")
        client = Mock()
        NotificationEngine._send_caption(client, "a", msg)
        client.send_markdown.assert_called_once_with("a", msg)
        self.assertIn("**我的视频**", msg)
        self.assertNotIn("**外部**", msg)
        self.assertFalse(textsafe.has_bold(bilibili.dynamic_text(d, "{name}\n{text}")))

    def test_plain_fallback(self):
        client = Mock()
        client.send_markdown.side_effect = QQHTTPError(400, "test", "denied")
        NotificationEngine._send_caption(client, "b", r"**重点** UP\_1")
        client.send_text.assert_called_once_with("b", "重点 UP_1")

    def test_empty_and_long_titles(self):
        self.assertEqual(textsafe.safe_format("**{title}**提醒", {"title":""}), "提醒")
        self.assertEqual(textsafe.limit_caption("**12345678**", 8), "**1234**")

    def test_card_fonts(self):
        html = screenshot.build_card_html(dict(name="UP", title="标题"))
        self.assertNotIn("font-weight:700", html)
        self.assertNotIn("font-weight:600", html)
        self.assertNotIn("font-size:21px", html)

    def test_image_caption_and_pending(self):
        import test_core
        engine, client, _ = test_core.EngineTests().make_engine(lambda _: {})
        text = bilibili.video_text({"name": "小海", "title": "测试", "jump_url": "https://example.org"},
                                   "{name}\n**{title}**\n=====\n{jump_url}")
        engine._send_markdown_notice(client, "OPEN1", text, image_url="https://example.org/cover.png")
        payload = client.calls[-1][2]
        self.assertIn("小海\n**测试**\n─────", payload)
        self.assertNotIn("=====", payload)
        engine._send_pending_item(client, {"openid":"OPEN1", "text":text}, {})
        self.assertEqual(client.calls[-1], ("markdown","OPEN1", text))
