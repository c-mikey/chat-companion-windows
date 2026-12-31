# -*- coding: utf-8 -*-
"""「换一批」全链路离线测试：覆盖单聊、群聊、朋友圈、避重不增调、防连点、失效隔离、失败重试与 Qt UI。

只使用虚构对话与模拟图片，绝不读取用户配置文件/密钥/真实聊天记录，绝不调用真实模型或启动主程序。
"""
from __future__ import annotations

import os
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main
from app import settings, window_track
from core import draft, engine
from core.jev_client import JevError


class DraftAvoidTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(draft, "_api_key", return_value="fixture")
        p.start()
        self.addCleanup(p.stop)

    @patch.object(draft, "chat", return_value='["周末见！", "周六下午有空吗", "行呀。"]')
    def test_chat_avoid_passed_to_prompt_and_filters_punctuation_without_extra_call(self, send):
        cands = draft.draft_candidates(
            [("her", "这周末有空出来吃饭吗", None)],
            "friends",
            avoid=["周末见", "行呀", "几点出发"],
        )
        self.assertEqual(cands, ["周六下午有空吗"])
        send.assert_called_once()
        prompt = send.call_args.args[5][0]
        for old in ("周末见", "行呀", "几点出发"):
            self.assertIn(old, prompt)
        self.assertIn("不要重复", prompt)

    @patch.object(draft, "chat", return_value='["周末见！", "行呀。", "几点出发？"]')
    def test_chat_all_duplicates_raise_without_extra_call(self, send):
        with self.assertRaises(JevError) as ctx:
            draft.draft_candidates(
                [("her", "这周末有空出来吃饭吗", None)],
                "friends",
                avoid=["周末见", "行呀", "几点出发"],
            )
        self.assertIn("重复", str(ctx.exception))
        send.assert_called_once()

    def test_engine_preserves_model_speed_and_jev_without_extra_draft_call(self):
        seen = {}

        def fake_cli(agent_id, system, turns, model=None, timeout=25, thinking=False,
                     codex_speed="standard", cancelled=None):
            seen["agent_id"] = agent_id
            seen["model"] = model
            seen["thinking"] = thinking
            seen["codex_speed"] = codex_speed
            seen["prompt"] = turns[0]
            return '["周末见！", "改周日下午怎么样", "我想吃火锅"]'

        with patch.object(draft.cli_agents, "chat", side_effect=fake_cli) as cli_call, \
             patch.object(engine, "ask", return_value={
                 "answers": {"best_reply": {"choice": "reply_b", "probabilities": {"reply_a": 0.3, "reply_b": 0.7}}},
                 "usage": {},
             }) as jev_call:
            res = engine.analyze(
                [("her", "周末去哪", "甲")],
                "friends",
                model="gpt-5-mini",
                cli_agent="codex",
                codex_speed="fast",
                thinking=True,
                use_jev=True,
                on_partial=lambda _r: None,
                avoid=["周末见"],
            )
        self.assertEqual(cli_call.call_count, 1)
        self.assertEqual(jev_call.call_count, 1)  # 群聊仅排序，无额外调用
        self.assertEqual(seen["agent_id"], "codex")
        self.assertEqual(seen["model"], "gpt-5-mini")
        self.assertEqual(seen["codex_speed"], "fast")
        self.assertTrue(seen["thinking"])
        self.assertIn("周末见", seen["prompt"])
        self.assertEqual(res["candidates"], ["改周日下午怎么样", "我想吃火锅"])
        self.assertEqual(res["best_index"], 1)

    @patch.object(draft, "chat", return_value='["天气真好！", "草坪看着挺舒服", "带了啥好吃的"]')
    def test_moment_avoid_preserves_reply_to_vision_ocr_and_no_extra_call(self, send):
        res = engine.analyze_moment(
            ["公园野餐", "天气不错"],
            image_bytes=b"fakejpeg",
            reply_to="小林",
            relationship="朋友",
            provider="custom_openai",
            avoid=["真不错", "我也想去", "天气真好"],
        )
        send.assert_called_once()
        self.assertTrue(res["used_vision"])
        self.assertEqual(res["reply_to"], "小林")
        self.assertEqual(res["candidates"], ["草坪看着挺舒服", "带了啥好吃的"])
        self.assertEqual(send.call_args.kwargs["image_bytes"], b"fakejpeg")
        prompt = send.call_args.args[5][0]
        for token in ("公园野餐", "小林", "朋友", "真不错", "我也想去", "天气真好"):
            self.assertIn(token, prompt)

    @patch.object(draft, "chat", return_value='["真不错！", "我也想去。", "天气真好~"]')
    def test_moment_all_duplicates_raise_without_extra_call(self, send):
        with self.assertRaises(JevError) as ctx:
            engine.analyze_moment(
                ["公园野餐"],
                provider="deepseek",
                avoid=["真不错", "我也想去", "天气真好"],
            )
        self.assertIn("重复", str(ctx.exception))
        send.assert_called_once()


class MainRegenerateLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.jobs = []
        self.ov = Mock()
        self.ov.current_chat.return_value = "阿明"
        self.ov.has_active_suggestions.return_value = False
        self.enabled = threading.Event()
        self.enabled.set()
        for p in (
            patch.multiple(main, ov=self.ov, capture_on=self.enabled, child=object(), create=True,
                           state={**main.state, "debounce": {}, "moment": None, "active_meta": None,
                                  "busy": False, "busy_since": 0.0, "job_id": 0, "rerun": None,
                                  "retiring": None, "cancel": None, "active_title": None, "chat": ""},
                           chats={},
                           inbox=queue.SimpleQueue(), results=queue.SimpleQueue()),
            patch.object(main.settings, "is_chat_reply_muted", return_value=False),
            patch.object(main.settings, "remember_chat_defaults"),
            patch.object(main.settings, "conversation_name", side_effect=lambda s: s),
            patch.object(main.settings, "resolve_title", side_effect=lambda s: s),
            patch.object(main.settings, "connection_mode", return_value="cli"),
            patch.object(main.settings, "cli_agent", return_value="codex"),
            patch.object(main.settings, "cli_model", return_value="gpt-5-mini"),
            patch.object(main.settings, "codex_speed", return_value="fast"),
            patch.object(main.settings, "relationship_for", return_value="朋友"),
            patch.object(main.settings, "style", return_value="简短"),
            patch.object(main.settings, "thinking", return_value=False),
            patch.object(main.settings, "reply_target", return_value=True),
            patch.object(main.settings, "group_noise_filter", return_value=True),
            patch.object(main.settings, "protect_pending_reply", return_value=True),
            patch.object(main.settings, "moments_vision", return_value=True),
            patch.object(main.collector, "collect"),
            patch.object(main.persona, "stats", return_value={"samples": 0}),
            patch.object(main.persona, "record_human_reply", return_value={}),
            patch.object(main.persona, "get_learned_samples", return_value=[]),
            patch.object(main.persona, "build_prompt_block", return_value=""),
            patch.object(main.threading, "Thread", side_effect=self._submit),
        ):
            p.start()
            self.addCleanup(p.stop)
        p_fill = patch.object(main, "fill")
        self.mock_fill = p_fill.start()
        self.addCleanup(p_fill.stop)
        p_fill_box = patch.object(main, "fill_box")
        self.mock_fill_box = p_fill_box.start()
        self.addCleanup(p_fill_box.stop)

    def _submit(self, target, args, daemon):
        self.jobs.append((target, args))
        return Mock()

    def line(self, title, text, who="her", name=None):
        main.inbox.put(("lines", title, [(who, name, text)], (0, 0, 800, 600)))
        main.pump()

    def finish_chat(self, idx, cands, kind="ok"):
        target, args = self.jobs[idx]
        self.assertIs(target, main.analyze_bg)
        _, title, rev, job_id, *_ = args
        payload = {"candidates": list(cands), "best_index": 0} if kind != "err" else cands
        main.results.put((kind, payload, title, rev, job_id))
        main.pump()

    def finish_moment(self, idx, cands, kind="ok"):
        target, args = self.jobs[idx]
        self.assertIs(target, main.analyze_moment_bg)
        _, rev, job_id, *_ = args
        payload = {"candidates": list(cands), "best_index": 0, "scene": "moments"} if kind != "err" else cands
        main.results.put((kind, payload, "朋友圈", rev, job_id))
        main.pump()

    def test_single_chat_regenerate_accumulates_avoid_and_never_autofills(self):
        self.line("阿明", "今晚吃啥")
        self.finish_chat(0, ["吃面吧", "烧烤走起", "随便来点"])

        # 第一次换一批：带上上一批作为避重
        main.on_manual_refresh("阿明")
        self.assertEqual(len(self.jobs), 2)
        _, args1 = self.jobs[1]
        self.assertEqual([m[1] for m in args1[0]], ["今晚吃啥"])
        self.assertEqual(args1[6], ["吃面吧", "烧烤走起", "随便来点"])
        self.finish_chat(1, ["火锅怎么样", "点个外卖", "在家煮点清淡的"])

        # 第二次换一批：累积前两批避重
        main.on_manual_refresh("阿明")
        self.assertEqual(len(self.jobs), 3)
        self.assertEqual(
            self.jobs[2][1][6],
            ["吃面吧", "烧烤走起", "随便来点", "火锅怎么样", "点个外卖", "在家煮点清淡的"],
        )
        self.finish_chat(2, ["去新开那家湘菜", "日料也行", "看你想吃辣不"])

        # 新消息到来后重置避重历史
        self.line("阿明", "我有点想喝粥")
        self.assertEqual(len(self.jobs), 4)
        self.assertEqual(self.jobs[3][1][6], [])
        self.mock_fill.assert_not_called()
        self.mock_fill_box.assert_not_called()

    def test_group_chat_keeps_target_and_pending_refresh_keeps_new_message_semantics(self):
        self.ov.current_chat.return_value = "读书群"
        with patch.object(main.time, "monotonic", return_value=1.0) as clock:
            self.line("读书群", "周六去哪聚餐", name="甲")
            self.line("读书群", "我都可以", name="乙")
            clock.return_value = 2.0
            main.pump()
        self.assertEqual(len(self.jobs), 1)
        self.finish_chat(0, ["去老店吧", "看大家时间", "选个交通方便的"])

        # 指定回复群友「甲」
        main.on_target_change("读书群", "甲")
        self.assertEqual(self.jobs[1][1][4], "甲")
        self.assertEqual(self.jobs[1][1][6], [])
        self.finish_chat(1, ["甲你来定地方", "按你说的那家行", "周六中午方便吗"])

        # 群聊换一批：保留指定群友「甲」与上一批避重
        main.on_manual_refresh("读书群")
        self.assertEqual(self.jobs[2][1][4], "甲")
        self.assertEqual(self.jobs[2][1][6], ["甲你来定地方", "按你说的那家行", "周六中午方便吗"])
        self.finish_chat(2, ["你挑个近点的吧", "我都听你安排", "几点集合合适"])

        # 待发保护触发新消息提示，再点刷新应走新语境且不把旧批当避重
        self.ov.has_active_suggestions.return_value = True
        self.line("读书群", "改周日中午行吗", name="乙")
        self.assertEqual(len(self.jobs), 3)
        self.assertTrue(main.chats["读书群"]["pending_refresh"])
        self.ov.set_pending_refresh.assert_called_with(True)

        main.on_manual_refresh("读书群")
        self.assertEqual(len(self.jobs), 4)
        self.assertEqual(self.jobs[3][1][4], "甲")  # 仍保留用户显式选中的目标
        self.assertEqual(self.jobs[3][1][6], [])   # 新消息刷新不强制避重旧轮次
        self.assertEqual(self.jobs[3][1][0][-1][1], "改周日中午行吗")

    def test_moments_regenerate_reuses_payload_vision_ocr_and_reply_to(self):
        self.ov.current_chat.return_value = "朋友圈"
        main.inbox.put(("moment_open", "sig:周明", (10, 20, 300, 90), "周明", ["海边日落", "好美"], b"fakejpg", (0, 0, 800, 600)))
        main.pump()
        self.assertEqual(len(self.jobs), 1)
        self.assertIs(self.jobs[0][0], main.analyze_moment_bg)
        self.finish_moment(0, ["光线真好", "在哪拍的呀", "看着挺治愈"])

        # 朋友圈一键换一批：复用当前动态 payload，带避重，不自动回填
        main.on_manual_refresh("朋友圈")
        self.assertEqual(len(self.jobs), 2)
        target, args = self.jobs[1]
        self.assertIs(target, main.analyze_moment_bg)
        payload, rev, job_id, cancel_ev, avoid = args
        self.assertEqual(payload["ocr_lines"], ["海边日落", "好美"])
        self.assertEqual(payload["reply_to"], "周明")
        self.assertEqual(payload["jpeg"], b"fakejpg")
        self.assertEqual(avoid, ["光线真好", "在哪拍的呀", "看着挺治愈"])

        # 直接执行 analyze_moment_bg，验证看图偏好开/关都能正确透传 OCR、reply_to 与 avoid
        with patch.object(main, "analyze_moment", return_value={"candidates": ["晚霞颜色绝了"], "scene": "moments"}) as am:
            with patch.object(main.settings, "moments_vision", return_value=True):
                main.analyze_moment_bg(payload, rev, job_id, cancel_ev, avoid)
            self.assertEqual(am.call_args.kwargs["image_bytes"], b"fakejpg")
            self.assertEqual(am.call_args.kwargs["reply_to"], "周明")
            self.assertEqual(am.call_args.kwargs["avoid"], avoid)
            self.assertEqual(am.call_args.kwargs["codex_speed"], "fast")
            self.assertEqual(am.call_args.kwargs["model"], "gpt-5-mini")

            with patch.object(main.settings, "moments_vision", return_value=False):
                main.analyze_moment_bg(payload, rev, job_id, cancel_ev, avoid)
            self.assertIsNone(am.call_args.kwargs["image_bytes"])
            self.assertEqual(am.call_args.kwargs["reply_to"], "周明")
            self.assertEqual(am.call_args.args[0], ["海边日落", "好美"])
            self.assertEqual(am.call_args.kwargs["avoid"], avoid)
        self.mock_fill.assert_not_called()
        self.mock_fill_box.assert_not_called()

    def test_double_click_while_loading_ignored_and_stale_result_blocked(self):
        self.line("阿明", "周末爬山吗")
        self.finish_chat(0, ["行呀", "去哪座山", "几点出发"])
        self.ov.show.reset_mock()

        main.on_manual_refresh("阿明")
        self.assertEqual(len(self.jobs), 2)
        # 加载中连续重复点击不新增任务、不排队
        for _ in range(3):
            main.on_manual_refresh("阿明")
        self.assertEqual(len(self.jobs), 2)
        self.assertIsNone(main.state["rerun"])

        # 旧任务迟到回调无法覆盖当前加载态
        _, old_title, old_rev, old_job_id, *_ = self.jobs[0][1]
        main.results.put(("ok", {"candidates": ["陈旧结果"]}, old_title, old_rev, old_job_id))
        main.pump()
        self.ov.show.assert_not_called()

        # 当前换批任务完成才展示
        self.finish_chat(1, ["最近腿酸想躺着", "走轻松点的路线吧", "天气预报说有雨"])
        self.ov.show.assert_called_once_with({"candidates": ["最近腿酸想躺着", "走轻松点的路线吧", "天气预报说有雨"], "best_index": 0})

    def test_moment_close_and_cross_session_invalidation(self):
        # 1. 朋友圈关闭作废在途换批，关闭后再点无效
        self.ov.current_chat.return_value = "朋友圈"
        main.inbox.put(("moment_open", "sig:1", (10, 20, 300, 90), None, ["咖啡"], b"jpg", (0, 0, 800, 600)))
        main.pump()
        self.finish_moment(0, ["看着好喝", "哪家店", "我也想来一杯"])
        self.ov.show.reset_mock()

        main.on_manual_refresh("朋友圈")
        cancel_ev = self.jobs[1][1][3]
        main.inbox.put(("moment_close",))
        main.pump()
        self.assertTrue(cancel_ev.is_set())
        self.assertIsNone(main.state["moment"])
        self.finish_moment(1, ["迟到的朋友圈评论"])
        self.ov.show.assert_not_called()
        main.on_manual_refresh("朋友圈")
        self.assertEqual(len(self.jobs), 2)

        # 2. 切走会话后，原会话失败不弹窗打扰新会话，避重也不跨会话
        self.ov.current_chat.return_value = "阿明"
        self.line("阿明", "到家了吗")
        self.finish_chat(2, ["快了", "刚下地铁", "还有十分钟"])
        main.on_manual_refresh("阿明")
        self.ov.set_status.reset_mock()
        self.ov.current_chat.return_value = "小红"
        self.finish_chat(3, "分析失败: 超时", kind="err")
        self.ov.set_status.assert_not_called()

        self.line("小红", "明天开会吗")
        self.assertEqual(self.jobs[4][1][6], [])  # 不串用阿明的避重

    def test_failure_preserves_batch_and_allows_retry_for_regen_and_pending_refresh(self):
        # 普通换批失败：保留旧结果并标明可重试，再次触发继续带旧避重
        self.line("阿明", "下班了吗")
        self.finish_chat(0, ["刚出公司", "还在收尾", "马上走"])
        main.on_manual_refresh("阿明")
        self.finish_chat(1, "分析失败: 这次生成的建议与上一批重复，请重试换一批", kind="err")

        self.assertEqual(main.chats["阿明"]["result"]["candidates"], ["刚出公司", "还在收尾", "马上走"])
        self.assertTrue(self.ov.set_status.call_args.kwargs["retryable"])
        self.assertEqual(self.ov.set_status.call_args.kwargs["restore_result"]["candidates"],
                         ["刚出公司", "还在收尾", "马上走"])
        self.assertFalse(main.state["busy"])

        main.on_manual_refresh("阿明")
        self.assertEqual(len(self.jobs), 3)
        self.assertEqual(self.jobs[2][1][6], ["刚出公司", "还在收尾", "马上走"])
        self.finish_chat(2, ["刚打卡", "堵车呢", "半小时后到"])
        self.assertEqual(main.chats["阿明"]["result"]["candidates"], ["刚打卡", "堵车呢", "半小时后到"])

        # 群聊待发新消息刷新失败：恢复 pending_refresh 标记，重试仍走最新语境
        self.ov.current_chat.return_value = "项目群"
        self.ov.has_active_suggestions.return_value = False
        with patch.object(main.time, "monotonic", return_value=1.0) as clock:
            self.line("项目群", "版本什么时候发", name="甲")
            clock.return_value = 2.0
            main.pump()
        self.finish_chat(3, ["下午五点", "测完就发", "看回归结果"])
        self.ov.has_active_suggestions.return_value = True
        self.line("项目群", "顺便把日志也发下", name="乙")
        main.on_manual_refresh("项目群")
        self.finish_chat(4, "分析失败: 网络抖动", kind="err")
        self.assertTrue(main.chats["项目群"]["pending_refresh"])
        self.assertTrue(self.ov.set_status.call_args.kwargs["pending_refresh"])
        main.on_manual_refresh("项目群")
        self.assertEqual(self.jobs[5][1][6], [])
        self.assertEqual(self.jobs[5][1][0][-1][1], "顺便把日志也发下")


class OverlayRegenerateUITests(unittest.TestCase):
    def test_compact_expanded_buttons_focus_retry_and_no_input_overlap(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLineEdit
        from app.overlay import Overlay

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(settings, "_CONFIG", cfg_path), \
                 patch.object(settings, "_read_env", return_value=""):
                filled = []
                refreshed = []
                ov = Overlay(on_fill=filled.append, on_manual_refresh=refreshed.append)
                host_input = QLineEdit()
                try:
                    host_input.show()
                    host_input.setFocus()
                    ov.app.processEvents()

                    ov.set_chat("阿明")
                    ov._set_chat_reply_enabled("阿明", True)
                    batch1 = {
                        "candidates": ["行呀晚上见", "七点老地方", "我下班就过去"],
                        "best_index": 0,
                        "scores": [0.6, 0.25, 0.15],
                    }
                    ov.show(batch1)
                    ov.app.processEvents()

                    # 收起态常驻可见「换一批」，不抢焦点，不自动填入
                    self.assertTrue(ov.lyrics.isVisible())
                    self.assertTrue(ov.lyrics.refreshBtn.isVisible())
                    self.assertTrue(ov.lyrics.refreshBtn.isEnabled())
                    self.assertEqual(ov.lyrics.refreshBtn.text(), "↻ 换一批")
                    self.assertEqual(ov.lyrics.refreshBtn.property("pending"), "false")
                    self.assertEqual(ov.lyrics.refreshBtn.focusPolicy(), Qt.NoFocus)
                    self.assertEqual(ov.lyrics.expRefreshBtn.focusPolicy(), Qt.NoFocus)
                    self.assertLessEqual(ov.lyrics.height(), 72)

                    # 任何窗口场景下含「换一批」按钮的建议条仍绝不遮挡微信输入框
                    scr = window_track.Rect(0, 0, 1920, 1040)
                    ch = ov.lyrics.collapsed_height(for_width=520)
                    eh = ov.lyrics.expanded_height(for_width=520)
                    lp_max = window_track.compute_lyrics_placement(
                        window_track.Rect(0, 0, 1920, 1040), scr, (320, 60, 1910, 840), ch, eh, expanded=True,
                    )
                    self.assertEqual(lp_max.mode, "above_input")
                    self.assertLessEqual(lp_max.y + eh, 840 - 12)

                    ov.lyrics.refreshBtn.click()
                    self.assertEqual(refreshed, ["阿明"])
                    self.assertEqual(filled, [])
                    self.assertFalse(ov.lyrics.refreshBtn.hasFocus())

                    # 展开态同样常驻「换一批」
                    ov.lyrics.set_expanded(True)
                    ov.app.processEvents()
                    self.assertTrue(ov.lyrics.expRefreshBtn.isVisible())
                    self.assertEqual(ov.lyrics.expRefreshBtn.text(), "↻ 换一批")
                    old_row = ov.lyrics.rowsWrap.itemAt(0).widget()
                    self.assertTrue(old_row.isVisible())
                    ov.show(dict(batch1, candidates=["改到八点吧", "八点见", "晚点到"]))
                    self.assertFalse(old_row.isVisible(), "换批时旧建议应立即退出显示和点击区域")
                    self.assertEqual(ov.lyrics.expRefreshBtn.property("pending"), "false")

                    # 群聊待发保护新消息语义：高亮切换到「新消息」
                    ov.set_pending_refresh(True)
                    self.assertEqual(ov.lyrics.refreshBtn.text(), "↻ 新消息")
                    self.assertEqual(ov.lyrics.expRefreshBtn.text(), "↻ 新消息 · 刷新")
                    self.assertEqual(ov.lyrics.expRefreshBtn.property("pending"), "true")

                    # 加载态隐藏禁用按钮并拦截连点
                    ov.set_busy(True, "正在换一批回复建议…")
                    self.assertFalse(ov.lyrics.refreshBtn.isVisible())
                    self.assertFalse(ov.lyrics.expRefreshBtn.isVisible())
                    self.assertFalse(ov.lyrics.refreshBtn.isEnabled())
                    ov._trigger_manual_refresh()
                    self.assertEqual(refreshed, ["阿明"])

                    # 失败后展示「重试」按钮，提示结束后自动还原上一批可继续点「换一批」
                    ov.set_status("这次生成的建议与上一批重复，请重试换一批", "error",
                                  retryable=True, restore_result=batch1, pending_refresh=False)
                    self.assertTrue(ov.lyrics.refreshBtn.isVisible())
                    self.assertEqual(ov.lyrics.refreshBtn.text(), "↻ 重试")
                    self.assertEqual(ov.lyrics.refreshBtn.property("pending"), "true")
                    ov.lyrics.refreshBtn.click()
                    self.assertEqual(refreshed, ["阿明", "阿明"])

                    ov.lyrics._clear_toast()
                    self.assertTrue(ov.lyrics.isVisible())
                    self.assertTrue(ov.has_active_suggestions())
                    self.assertEqual(ov.lyrics.refreshBtn.text(), "↻ 换一批")
                    self.assertEqual(ov.lyrics.refreshBtn.property("pending"), "false")

                    # 朋友圈场景同样常驻「换一批」且文案对应朋友圈评论
                    ov.set_chat("朋友圈")
                    ov._set_chat_reply_enabled("朋友圈", True)
                    ov.show({
                        "candidates": ["构图不错", "这是哪儿呀", "光线真好"],
                        "best_index": 0,
                        "scene": "moments",
                        "used_vision": True,
                        "reply_to": "小林",
                    })
                    self.assertTrue(ov.lyrics.refreshBtn.isVisible())
                    self.assertEqual(ov.lyrics.refreshBtn.text(), "↻ 换一批")
                    self.assertIn("评论", ov.lyrics.refreshBtn.toolTip())
                    ov.lyrics.refreshBtn.click()
                    self.assertEqual(refreshed[-1], "朋友圈")
                    self.assertEqual(filled, [])

                    # 切换会话时立即清理前一个会话的错误提示计时器，不跨会话残留
                    ov.set_status("网络失败", "error", retryable=True, restore_result=batch1)
                    self.assertTrue(ov.lyrics._toast_timer.isActive())
                    ov.set_chat("新会话B")
                    self.assertFalse(ov.lyrics._toast_timer.isActive())
                    self.assertFalse(ov.lyrics.isVisible())
                    self.assertEqual(ov.cands, [])
                finally:
                    host_input.close()
                    if ov.tray is not None:
                        ov.tray.hide()
                    ov.glow.close()
                    ov.rail.close()
                    ov.lyrics.close()
                    ov.settings_win.close()


if __name__ == "__main__":
    unittest.main()
