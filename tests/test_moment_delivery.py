"""只拦截模型边界，使用虚构文字和图片，不读取密钥。"""
import unittest
from unittest.mock import patch

from core import draft, engine
from core.jev_client import JevError


REPLIES = '["什么地方呀", "天晴了", "周末也去看看"]'


class MomentDeliveryTests(unittest.TestCase):
    def setUp(self):
        key = patch.object(draft, "_api_key", return_value="fixture")
        key.start()
        self.addCleanup(key.stop)

    @patch.object(draft, "chat", return_value=REPLIES)
    def test_text_provider_never_claims_a_photo(self, send):
        result = engine.analyze_moment(["春游"], provider="deepseek", image_bytes=b"photo")
        self.assertIsNone(send.call_args.kwargs["image_bytes"])
        self.assertFalse(result["used_vision"])
        self.assertIn("未传图", send.call_args.args[5][0])

    @patch.object(draft.cli_agents, "chat", return_value=REPLIES)
    def test_text_only_cli_retains_ocr_and_target(self, send):
        result = engine.analyze_moment(["春游"], cli_agent="antigravity", image_bytes=b"photo",
                                       reply_to="小林", thinking=True)
        self.assertFalse(result["used_vision"])
        self.assertIsNone(send.call_args.kwargs["image_bytes"])
        self.assertTrue(send.call_args.kwargs["thinking"])
        for word in ("春游", "小林", "未传图"):
            self.assertIn(word, send.call_args.args[2][0])

    @patch.object(draft, "chat", side_effect=[JevError("image input unsupported", 400), REPLIES])
    def test_api_rejection_rebuilds_the_text_prompt(self, send):
        result = engine.analyze_moment(["春游"], provider="custom_openai", image_bytes=b"photo",
                                       style="简短", relationship="同学")
        first, second = send.call_args_list
        self.assertEqual(first.kwargs["image_bytes"], b"photo")
        self.assertIn("已附上", first.args[5][0])
        self.assertIsNone(second.kwargs["image_bytes"])
        self.assertFalse(result["used_vision"])
        for word in ("春游", "简短", "同学", "未传图"):
            self.assertIn(word, second.args[5][0])
        self.assertNotIn("已附上", second.args[5][0])

    @patch.object(draft, "chat", side_effect=JevError("rate limit", 429))
    def test_no_second_request_on_rate_limit(self, send):
        with self.assertRaises(JevError):
            engine.analyze_moment(["春游"], provider="custom_openai", image_bytes=b"photo")
        send.assert_called_once()

    @patch.object(draft.cli_agents, "chat", side_effect=[draft.cli_agents.VisionUnavailable("old CLI"), REPLIES])
    def test_unavailable_image_transport_is_text_only(self, send):
        result = engine.analyze_moment(["春游"], cli_agent="claude", image_bytes=b"photo")
        first, second = send.call_args_list
        self.assertEqual(first.kwargs["image_bytes"], b"photo")
        self.assertIsNone(second.kwargs["image_bytes"])
        self.assertIn("未传图", second.args[2][0])
        self.assertFalse(result["used_vision"])

    @patch.object(draft, "chat", return_value=REPLIES)
    def test_no_draft_without_either_input(self, send):
        with self.assertRaises(JevError):
            engine.analyze_moment(["  "], provider="deepseek", image_bytes=b"photo")
        send.assert_not_called()

    @patch.object(draft, "chat", return_value=REPLIES)
    def test_image_alone_is_enough_when_accepted(self, send):
        result = engine.analyze_moment([], provider="custom_openai", image_bytes=b"photo")
        self.assertTrue(result["used_vision"])
        self.assertEqual(send.call_args.kwargs["image_bytes"], b"photo")
        self.assertIn("已附上", send.call_args.args[5][0])
