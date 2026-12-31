# -*- coding: utf-8 -*-
"""全面自测脚本：覆盖收集通道（含自定义目录）、群聊噪点过滤、窗口不挡输入框、流线侧耳与后台托盘。

运行方式（在 jev-chat-windows 根目录）：
    .venv\\Scripts\\python.exe tests\\test_jev_redesign.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import collector, moments, persona, settings, single_instance, update, window_track
from core import cli_agents, draft, engine, questions


def test_collector_and_custom_dir():
    """覆盖收集通道 5 项标准 + 自定义落盘目录 + 新开关持久化。"""
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "config.json")
        custom_dir = os.path.join(tmp, "my_mibo_vault")

        with patch.object(settings, "_CONFIG", cfg_path):
            assert settings.is_chat_synced("AI 效率讨论群") is False
            settings.set_chat_synced("AI 效率讨论群", True)
            settings.save(
                collected_dir_text=custom_dir,
                glow_border_on=True,
                group_noise_filter_on=True,
                protect_pending_reply_on=True,
                theme_text="dark",
                update_repo_text="my-org/my-jev",
            )
            assert settings.collected_dir() == custom_dir
            assert collector.collected_dir() == custom_dir
            assert settings.is_chat_synced("AI 效率讨论群") is True
            assert settings.glow_border() is True
            assert settings.group_noise_filter() is True
            assert settings.protect_pending_reply() is True
            assert settings.theme() == "dark"
            assert settings.update_repo() == "my-org/my-jev"

            # 不传 base_dir 时自动落入自定义目录
            assert collector.collect("摸鱼小群", "her", "张三", "不该写入") is False
            assert not os.path.exists(custom_dir)

            assert collector.collect("AI 效率讨论群", "her", "老王", "真的好东西") is True
            assert collector.collect("AI 效率讨论群", "me", None, "确实顺手") is True

            fp = collector.chat_file_path("AI 效率讨论群")
            assert os.path.dirname(fp) == custom_dir
            with open(fp, encoding="utf-8") as f:
                rows = [json.loads(ln) for ln in f if ln.strip()]
            assert len(rows) == 2
            assert rows[0]["who"] == "her" and rows[0]["name"] == "老王"
            assert rows[1]["who"] == "me" and rows[1]["name"] is None

            # 写失败静默
            assert collector.collect("AI 效率讨论群", "her", "老王", "boom", base_dir=fp) is False

    print("[PASS] 收集通道与自定义落盘目录自测通过")


def test_window_no_input_overlap():
    """验证任何窗口尺寸下，方案 D 歌词条展开都绝不遮挡微信输入框。"""
    scr = window_track.Rect(0, 0, 1920, 1040)

    # 1. 常规窗口：贴底外侧向下展
    w_norm = window_track.Rect(300, 120, 1180, 760)
    lp = window_track.compute_lyrics_placement(w_norm, scr, (280, 60, 870, 520), 42, 160, expanded=True)
    assert lp.mode == "bottom_out" and lp.y == 766

    # 2. 靠下场景（下方只剩 80px）：收起与展开都稳定在右侧外侧并底沿锚定原地向上展，彻底根除横跳！
    w_low = window_track.Rect(300, 200, 1180, 960)
    lp_c = window_track.compute_lyrics_placement(w_low, scr, (280, 60, 870, 600), 42, 160, expanded=False)
    lp_e = window_track.compute_lyrics_placement(w_low, scr, (280, 60, 870, 600), 42, 160, expanded=True)
    assert lp_c.mode == "side_right" and lp_e.mode == "side_right"
    assert lp_c.x == lp_e.x and lp_c.x >= w_low.right
    assert lp_c.y + 42 == lp_e.y + 160

    # 3. 微信顶天立地最大化：歌词条严格处于输入框分界线 y_in 之上 12px
    w_max = window_track.Rect(0, 0, 1920, 1040)
    lp_max = window_track.compute_lyrics_placement(w_max, scr, (320, 60, 1910, 840), 42, 160, expanded=True)
    assert lp_max.mode == "above_input" and lp_max.y + 160 <= 840 - 12

    print("[PASS] 窗口自适应（绝不遮挡输入框）自测通过")


def test_group_noise_and_prompts():
    """验证群聊噪点过滤与上下文结构。"""
    for noise in ("👍", "😂👍", "[表情]", "[动画表情]", "哈哈哈哈", "666", "+1", "收到", "嗯", "好的！", "ok", "..."):
        assert draft.is_group_noise(noise) is True, f"应当判为噪点: {noise!r}"
    for real in ("真的好东西", "怎么接进日常流程？", "下周三下午三点开会", "底子比他们好的一大堆", "你用哪个模型"):
        assert draft.is_group_noise(real) is False, f"不应误判为噪点: {real!r}"

    msgs = [("her", "刚把流程跑通了", "阿杰"), ("me", "不错", None), ("her", "真的好东西", "老王")]
    st = questions.build_state(msgs, "friends", keep=15)
    assert st["chat"]["participants"] == ["阿杰", "老王"]
    assert draft.style_sample_count(msgs) == 1
    assert update._api_url("my-user/my-jev") == "https://api.github.com/repos/my-user/my-jev/releases/latest"
    print("[PASS] 群聊噪点过滤与语境提示词自测通过")


def test_realtime_persona_learning():
    """复现截图真实场景：AI 建议不合适 → 用户手打「能变现就很不错了」→ 实时写入对比纠偏并注入下一次起草提示词。"""
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "config.json")
        p_path = os.path.join(tmp, "persona.json")
        with patch.object(settings, "_CONFIG", cfg_path), patch.object(persona, "_PERSONA_PATH", p_path):
            assert settings.persona_learning() is True

            # 1. 用户弃用 AI 建议，手打「能变现就很不错了」
            r = persona.record_human_reply(
                "技术交流群",
                "能变现就很不错了",
                last_candidates=["哇塞太厉害了吧！怎么做到的能分享下吗？", "羡慕了，一周1200很稳呀！"],
                last_her_text="哪有这么稳定的",
            )
            assert r["learned_sample"] is True
            assert r["learned_correction"] is True
            assert r["kind"] == "rewritten"

            # 再积累 2 条本人自然发言，触发客观口吻画像提炼
            persona.record_human_reply("技术交流群", "先把重复流程自动化最省事")
            persona.record_human_reply("其他群", "底子这东西真学不来")

            st = persona.stats()
            assert st["samples"] == 3 and st["corrections"] == 1
            assert "很少用感叹号" in st["profile"]

            # 2. 验证下一次起草确实把跨会话样本 + 对比纠偏注入了发给 LLM 的 prompt
            captured_turns = []

            def fake_chat(_proto, _base, _key, _model, _sys, turns, **_kw):
                captured_turns.extend(turns)
                return '["确实能变现就挺强了", "先跑通变现最重要", "稳不稳后面再优化"]'

            with patch.object(draft, "_api_key", return_value="dummy-key"), \
                 patch.object(draft, "chat", side_effect=fake_chat):
                cands = draft.draft_candidates(
                    [("her", "我也刚开始尝试做副业", "阿杰")],
                    "群友",
                    extra_samples=persona.get_learned_samples(12),
                    persona_note=persona.build_prompt_block(),
                )
            assert len(cands) == 3
            prompt = captured_turns[0]
            assert "能变现就很不错了" in prompt
            assert "弃用建议" in prompt
            assert "很少用感叹号" in prompt

            # 3. 支持一键清空
            persona.clear()
            assert persona.stats()["samples"] == 0 and persona.stats()["corrections"] == 0

    print("[PASS] 实时口吻学习与对比纠偏闭环自测通过")


def test_cli_agents_and_group_bystander():
    """验证主流大厂 CLI Agent 自动检测、零 API Key 走 CLI 链路以及群聊旁观搭话视角。"""
    all_st = cli_agents.detect_all()
    assert len(all_st) == 7
    ids = {s["id"] for s in all_st}
    assert {"claude", "codex", "gemini", "antigravity", "qwen", "opencode", "kimi"} == ids

    # 模拟零 API Key 下通过 CLI Agent 完成群聊起草，确认群聊旁观视角提示词生效且不依赖 JEV_API_KEY
    captured = {}

    def fake_cli_chat(agent_id, system, turns, model=None, timeout=25, thinking=False, codex_speed=None):
        assert codex_speed == "fast"
        captured["agent_id"] = agent_id
        captured["system"] = system
        captured["prompt"] = turns[0]
        captured["thinking"] = thinking
        return '["卧虎藏龙啊", "做欧美出口比卷1688香多了", "不到3000粉就能接广挺猛的"]'

    group_msgs = [
        ("her", "算了 扯远了", "群友A"),
        ("her", "没做 168，太卷了，我做出口的，美国市场", "群友B"),
        ("her", "@某群友 不到3000的粉丝都有推广，那肯定还不错", "群友A"),
    ]
    with patch.object(cli_agents, "chat", side_effect=fake_cli_chat):
        res = engine.analyze(group_msgs, "群友", cli_agent="codex", use_jev=False, thinking=True, codex_speed="fast")
    assert captured["agent_id"] == "codex"
    assert captured["thinking"] is True
    assert "旁观群友" in captured["prompt"]
    assert "散了散了" in captured["system"]
    assert res["candidates"][0] == "卧虎藏龙啊"

    # 校验 Windows 登录终端启动参数绝不拼接多余引号转义，且默认切到临时目录并注入系统代理
    popens = []
    popen_kws = []

    def _rec_popen(cmd, **kw):
        popens.append(cmd)
        popen_kws.append(kw)

    with patch.object(cli_agents, "resolve_executable", return_value=r"C:\Users\demo\AppData\Roaming\npm\gemini.cmd"), \
         patch.object(cli_agents.subprocess, "Popen", side_effect=_rec_popen):
        ok, _ = cli_agents.launch_login_terminal("gemini")
    assert ok and popens and popens[0][:2] == ["cmd.exe", "/k"]
    call_idx = popens[0].index("call")
    assert popens[0][call_idx + 1] == r"C:\Users\demo\AppData\Roaming\npm\gemini.cmd"
    assert '"' not in popens[0][call_idx + 1]
    assert popen_kws[0].get("cwd") == tempfile.gettempdir()

    # 校验 Windows 系统代理格式解析与不覆盖已有环境变量
    assert cli_agents._parse_proxy_server("127.0.0.1:33210") == ("http://127.0.0.1:33210", "http://127.0.0.1:33210")
    assert cli_agents._parse_proxy_server("http=127.0.0.1:7890;https=127.0.0.1:7891") == (
        "http://127.0.0.1:7890", "http://127.0.0.1:7891"
    )
    with patch.object(cli_agents, "_get_windows_system_proxy", return_value=("http://127.0.0.1:33210", "http://127.0.0.1:33210")):
        env_injected = cli_agents._env_with_system_proxy({})
        assert env_injected["HTTP_PROXY"] == "http://127.0.0.1:33210"
        assert env_injected["HTTPS_PROXY"] == "http://127.0.0.1:33210"
        env_keep = cli_agents._env_with_system_proxy({"HTTP_PROXY": "http://10.0.0.1:8080", "HTTPS_PROXY": "http://10.0.0.1:8080"})
        assert env_keep["HTTP_PROXY"] == "http://10.0.0.1:8080"

    # 校验 Gemini 无头调用走 stdin + --skip-trust + 短单行 -p，且对个人 OAuth 停用错误翻译为明确中文提示
    gemini_calls = []

    def fake_run_cli(cmd, *, stdin_text=None, timeout=25.0, env=None, cwd=None):
        gemini_calls.append((cmd, stdin_text, cwd))
        return 1, "", "This client is no longer supported for Gemini Code Assist for individuals."

    with patch.object(cli_agents, "resolve_executable", return_value=r"C:\Users\demo\AppData\Roaming\npm\gemini.cmd"), \
         patch.object(cli_agents, "_run_cli_process", side_effect=fake_run_cli):
        try:
            cli_agents.chat("gemini", "系统规则\n第二行", ["用户问题"], timeout=15)
            raise AssertionError("应当抛出可读中文提示")
        except cli_agents.JevError as exc:
            assert "个人账号 OAuth" in str(exc) and "Codex CLI" in str(exc)
    assert gemini_calls and "--skip-trust" in gemini_calls[0][0]
    assert all("\n" not in arg for arg in gemini_calls[0][0])
    assert "系统规则" in (gemini_calls[0][1] or "")

    # 校验 _run_cli_process 超时立即回收整棵进程树、绝不因管道被孙进程占用而死锁
    t_start = __import__("time").monotonic()
    try:
        cli_agents._run_cli_process(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            timeout=0.5,
        )
        raise AssertionError("应当超时")
    except cli_agents.subprocess.TimeoutExpired:
        elapsed = __import__("time").monotonic() - t_start
        assert elapsed < 4.5, f"超时回收耗时过长: {elapsed:.2f}s"

    print("[PASS] CLI Agent 检测、代理注入、进程树防死锁与群聊旁观视角自测通过")


def _check_settings_lists(ov):
    """会话标签按名称换行，搜索、挂耳切换和默认策略即时生效。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    sw = ov.settings_win
    with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "_CONFIG", os.path.join(tmp, "config.json")):
        ov.open_settings(tab=0)
        sw.resize(sw.minimumSize())
        ov.app.processEvents()
        assert not sw.syncListButton.isEnabled() and not sw.replyListButton.isEnabled()
        before = (sw.feed.size(), sw.syncListButton.geometry(), sw.replyListButton.geometry())
        names = [f"产品协作会议 · 第 {i:03d} 组" for i in range(499)]
        names[:3] = ["林安", "周末徒步小队", "读书会"]
        long_name = "Team [X] " + "讨论组" * 30
        settings.save(sync_chats_list=names + [long_name], enabled_reply_chats_list=["读书会"],
                      chat_relationships_map={long_name: "colleagues"},
                      muted_sync_chats_list=["静音群"], muted_reply_chats_list=["活动群"])
        ov.set_chat(long_name)
        ov.app.processEvents()
        assert (sw.feed.size(), sw.syncListButton.geometry(), sw.replyListButton.geometry()) == before
        assert "…" in sw.curChatLabel.text() and long_name in sw.curChatLabel.toolTip()
        assert "500 个会话" in sw.syncListButton.count.text()
        QTest.mouseClick(sw.syncListButton, Qt.LeftButton)
        ov.app.processEvents()
        view = sw.chatList
        assert view.isVisible() and not sw.listSearch.hasFocus()
        assert sw.listTitle.text() == "已开启同步" and sw.listCount.text() == "500"
        assert not sw.saveButton.isVisible() and not sw.pageTitle.isVisible()
        assert view.model().rowCount() == 500 and view.verticalScrollBar().maximum() > 0
        first = view.model().index(0, 0)
        second = view.model().index(1, 0)
        short, wide = view.visualRect(first), view.visualRect(second)
        assert short.top() == wide.top() and short.right() < wide.left()
        assert short.width() < wide.width() and short.height() >= 44
        view.scrollToBottom()
        last = view.model().index(499, 0)
        assert view.viewport().rect().intersects(view.visualRect(last))
        assert last.data() == long_name and long_name in last.data(Qt.ToolTipRole)
        assert "当前会话" in last.data(Qt.AccessibleTextRole) and "同事" in last.data(Qt.ToolTipRole)
        assert view.model().index(0, 0).data(Qt.AccessibleTextRole) == names[0]
        ov.set_chat(names[0])
        assert "当前会话" not in last.data(Qt.AccessibleTextRole)
        assert "当前会话" in first.data(Qt.AccessibleTextRole)
        QTest.qWait(30)
        assert view.visualRect(first).width() > short.width()
        assert not view.visualRect(first).intersects(view.visualRect(second))
        QTest.mouseClick(sw.listSearch, Qt.LeftButton)
        QTest.keyClicks(sw.listSearch, "team [x]")
        assert view.model().rowCount() == 1 and view.model().index(0, 0).data() == long_name
        ov.app.processEvents()
        assert sw.listCount.text() == "1 / 500"
        assert view.viewport().rect().contains(view.visualRect(view.model().index(0, 0)))
        assert view.horizontalScrollBar().maximum() == 0
        assert not view.grab().isNull()
        ov._set_chat_synced(long_name, False)
        assert sw.listEmpty.isVisible() and "499 个会话" in sw.syncListButton.count.text()
        QTest.keyClick(sw.listSearch, Qt.Key_Escape)
        assert sw.replyListButton.isVisible()
        assert sw.pageTitle.isVisible() and not sw.saveButton.isVisible()
        sw.dirEdit.setText("D:/sample")
        assert sw.saveButton.isVisible() and sw.revertButton.isVisible()
        sw.revertButton.click()
        assert not sw.saveButton.isVisible()
        QTest.mouseClick(sw.replyListButton, Qt.LeftButton)
        assert not sw.listSearch.text() and view.model().index(0, 0).data() == "读书会"
        ov.app.processEvents()
        assert view.visualRect(view.model().index(0, 0)).width() < view.viewport().width() / 2
        QTest.mouseClick(sw.listBack, Qt.LeftButton)
        sw.defaultCompanionSwitch.setChecked(True)
        sw.defaultSyncSwitch.setChecked(True)
        assert sw.syncListButton.text() == "已关闭同步" and sw.replyListButton.text() == "已关闭伴聊"
        QTest.mouseClick(sw.replyListButton, Qt.LeftButton)
        # 切换默认值时，已有会话的状态不变，名单也要包含此前继承关闭的会话。
        closed = (set(names) | {long_name, "静音群", "活动群"}) - {"读书会"}
        assert {view.model().index(i, 0).data() for i in range(view.model().rowCount())} == closed
        assert sw.listTitle.text() == "已关闭伴聊" and sw.listCount.text() == str(len(closed))
        QTest.mouseClick(sw._nav_items[3], Qt.LeftButton)
        QTest.mouseClick(sw._nav_items[0], Qt.LeftButton)
        assert sw.syncListButton.isVisible() and not view.isVisible()


def _check_moments_excluded_from_chat_lists(ov):
    """旧名单中的朋友圈不是对话，评论开关仍独立生效。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    sw = ov.settings_win
    keys = ("sync_chats", "muted_sync_chats", "enabled_reply_chats", "muted_reply_chats")
    with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "_CONFIG", os.path.join(tmp, "config.json")):
        for expected in (["朋友圈读书群"], []):
            for default_on in (False, True):
                names = ["朋友圈", *expected]
                legacy = {
                    "default_sync_on": default_on,
                    "default_companion_on": default_on,
                    "muted_sync_chats" if default_on else "sync_chats": names,
                    "muted_reply_chats" if default_on else "enabled_reply_chats": names,
                }
                Path(settings._CONFIG).write_text(json.dumps(legacy), encoding="utf-8")
                ov.set_chat("朋友圈")
                ov.open_settings(tab=0)
                ov.app.processEvents()
                assert settings.is_chat_reply_muted("朋友圈") is default_on
                assert not settings.is_chat_synced("朋友圈")
                assert ov.rail.chatBtn._text == "评论" and not ov.rail.syncBtn.isEnabled()
                assert "朋友圈" not in sw.curChatLabel.text()
                assert "朋友圈" not in sw.curChatLabel.toolTip()
                assert not sw.curSyncSwitch.isEnabled() and not sw.curReplySwitch.isEnabled()
                for button in (sw.syncListButton, sw.replyListButton):
                    if not expected:
                        assert button.count.text() == "暂无" and not button.isEnabled()
                        continue
                    assert f"{len(expected)} 个会话" in button.count.text()
                    QTest.mouseClick(button, Qt.LeftButton)
                    ov.app.processEvents()
                    sw.listSearch.setText("朋友圈")
                    assert sw.listCount.text() == "1 / 1"
                    model = sw.chatList.model()
                    assert [model.index(i, 0).data() for i in range(model.rowCount())] == expected
                    QTest.mouseClick(sw.listBack, Qt.LeftButton)
                sw.defaultCompanionSwitch.setChecked(not default_on)
                assert settings.is_chat_reply_muted("朋友圈") is default_on

        ov.set_capture(True)
        for muted in (False, True):
            ov.rail.chatBtn.click()
            assert settings.is_chat_reply_muted("朋友圈") is muted
            saved = json.loads(Path(settings._CONFIG).read_text(encoding="utf-8"))
            assert all("朋友圈" not in saved[key] for key in keys)
        ov.set_chat("朋友圈读书群")
        assert ov.rail.chatBtn._text == "伴聊" and ov.rail.syncBtn.isEnabled()
        assert sw.curSyncSwitch.isEnabled() and sw.curReplySwitch.isEnabled()
        ov.set_chat("")
        assert not ov.current_chat() and not ov.cands and not ov.lyrics.isVisible()
        assert not sw.curSyncSwitch.isEnabled() and not sw.curReplySwitch.isEnabled()


def _check_manual_correction(ov):
    """当前会话、搜索结果和旧识别名应同步更新，重名需再次确认。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    sw = ov.settings_win
    with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "_CONFIG", os.path.join(tmp, "config.json")):
        settings.save(sync_chats_list=["夏目", "阅读群"], enabled_reply_chats_list=["夏目"],
                      collected_dir_text=tmp)
        assert collector.collect("夏目", "her", None, "周末见")
        assert collector.collect("阅读群", "me", None, "好")
        ov.set_chat("朋友圈")
        ov.open_settings(tab=0)
        assert not sw.correctNameButton.isVisible()
        ov.set_chat("夏目")
        ov.log_message("her", "周末见\n\n到时联系")
        assert sw.feed.blockCount() == 1 and "周末见\n\n到时联系" in sw.feed.toPlainText()
        sw.correctNameButton.click()
        dialog = ov.app.activeModalWidget()
        assert dialog.nameEdit.selectedText() == "夏目" and not dialog.confirm.isEnabled()
        dialog.nameEdit.setText("夏日")
        QTest.keyClick(dialog.nameEdit, Qt.Key_Return)
        ov.app.processEvents()
        assert ov.current_chat() == "夏日" and "周末见" in sw.feed.toPlainText()
        assert settings.enabled_reply_chats() == ["夏日"]
        assert settings.sync_chats() == ["夏日", "阅读群"]
        assert not (Path(tmp) / "夏目.jsonl").exists()
        assert (Path(tmp) / "夏日.jsonl").is_file()

        sw.syncListButton.click()
        sw.listSearch.setText("夏")
        ov.app.processEvents()
        index = sw.listFilter.index(0, 0)
        QTest.mouseClick(sw.chatList.viewport(), Qt.LeftButton, pos=sw.chatList.visualRect(index).center())
        dialog = ov.app.activeModalWidget()
        dialog.nameEdit.setText("阅读群")
        dialog.confirm.click()
        assert dialog.confirm.text() == "确认合并" and sw.listCount.text() == "1 / 2"
        QTest.keyClick(dialog, Qt.Key_Escape)
        ov.app.processEvents()
        assert settings.sync_chats() == ["夏日", "阅读群"]

        sw.chatList.setCurrentIndex(index)
        QTest.keyClick(sw.chatList, Qt.Key_F2)
        dialog = ov.app.activeModalWidget()
        ov.set_chat("另一个会话")
        dialog.nameEdit.setText("阅读群")
        dialog.confirm.click()
        dialog.confirm.click()
        ov.app.processEvents()
        assert ov.current_chat() == "另一个会话"
        assert settings.resolve_title("夏目") == "阅读群"
        assert not (Path(tmp) / "夏日.jsonl").exists()
        assert collector.collect("夏目", "me", None, "稍后见")
        rows = (Path(tmp) / "阅读群.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(rows) == 3 and all(json.loads(row)["chat"] == "阅读群" for row in rows)
        assert sw.listCount.text() == "1" and not sw.listSearch.text()
        assert sw.chatList.currentIndex().data() == "阅读群"
        sw.listBack.click()


def _check_timeline(ov):
    from datetime import datetime, timedelta
    from app.timeline import Entry

    title = "时间线测试"
    now = datetime.now().astimezone()
    past = now - timedelta(days=2)
    early = Entry("one", ("me", None, "周一的消息"), now, past, "label")
    recent = Entry("two", ("her", "小林", "接下来的消息"), now)
    ov.set_chat(title)
    ov.show_timeline(title, [recent])
    ov.show_timeline(title, [early, recent])
    panel = ov.settings_win.feed
    expected = panel.toPlainText()
    assert panel.blockCount() == 2 and "采集 " in expected
    assert early.display_time(now.date()) in expected
    assert expected.index("周一的消息") < expected.index("接下来的消息")
    ov.set_chat("别的会话")
    ov.set_chat(title)
    assert panel.toPlainText() == expected


def test_qt_ui_v2_smoke():
    """验证后台常驻、原生 Windows 设置页标题栏、导航点击切换、流线侧耳与待发保护。"""
    import ctypes
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox, QLineEdit, QSpinBox
    from win32com.propsys import propsys, pscon
    from app.overlay import Overlay

    # 校验 64 位 Win32 句柄签名已正确声明
    assert window_track.u32.GetWindow.restype is ctypes.c_void_p
    assert window_track.u32.SetWindowPos.argtypes is not None

    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "config.json")
        with patch.object(settings, "_CONFIG", cfg_path), patch.object(settings, "_read_env", return_value=""):
            filled = []
            refreshed = []
            ov = Overlay(on_fill=filled.append, on_manual_refresh=refreshed.append)
            try:
                # 1. 后台静默运行：不随最后窗口关闭退出；关闭设置窗只隐藏；挂件不强制 TOPMOST
                assert ov.app.quitOnLastWindowClosed() is False
                assert not (ov.glow.windowFlags() & ov.rail.windowFlags() & Qt.WindowStaysOnTopHint)

                # 2. 设置页必须使用原生 Windows 标题栏与系统按钮（无红黄绿交通灯、无 FramelessWindowHint、已移除半残语言下拉框）
                sw = ov.settings_win
                flags = sw.windowFlags()
                assert not (flags & Qt.FramelessWindowHint)
                assert bool(flags & Qt.WindowTitleHint)
                assert bool(flags & Qt.WindowMinimizeButtonHint)
                assert bool(flags & Qt.WindowMaximizeButtonHint)
                assert bool(flags & Qt.WindowCloseButtonHint)
                assert not sw.testAttribute(Qt.WA_TranslucentBackground)
                assert not hasattr(sw, "traffic")
                assert not hasattr(sw, "languageBox")
                app_id = ctypes.c_wchar_p()
                assert ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(app_id)) == 0
                try:
                    assert app_id.value == "Jev.ChatCompanion.Windows"
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(app_id)
                assert not ov.app.windowIcon().isNull()
                assert sw.windowIcon().cacheKey() == ov.app.windowIcon().cacheKey()

                # 支持直接定位到指定标签页（首次无配置自动跳 Tab 2「模型与 Agent」）
                ov.open_settings(tab=2)
                ov.app.processEvents()
                assert sw.isVisible()
                assert sw.stack.currentIndex() == 2
                assert sw.width() >= 800
                assert sw.stack.count() == 4
                assert "0.0.0-dev" not in sw.verLabel.text()
                store = propsys.SHGetPropertyStoreForWindow(int(sw.winId()))
                assert store.GetValue(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource).GetValue() == "Jev 伴聊"
                assert store.GetValue(pscon.PKEY_AppUserModel_RelaunchIconResource).GetValue() == str(ROOT / "app" / "jev.ico") + ",0"
                assert str(ROOT / "main.py") in store.GetValue(pscon.PKEY_AppUserModel_RelaunchCommand).GetValue()

                # 全部拨动开关必须拨完即落盘生效，无需再点保存
                sw.thinkingSwitch.setChecked(True)
                ov.app.processEvents()
                assert settings.thinking() is True
                sw.thinkingSwitch.setChecked(False)
                ov.app.processEvents()
                assert settings.thinking() is False
                sw.noiseSwitch.setChecked(False)
                ov.app.processEvents()
                assert settings.group_noise_filter() is False
                sw.noiseSwitch.setChecked(True)
                ov.app.processEvents()
                assert settings.group_noise_filter() is True

                # 3. 逐一真实点击左侧 4 个导航按钮，验证全部流畅切换
                expected_titles = ("同步与记录", "回复偏好", "模型与 Agent", "外观与更新")
                for idx in (1, 2, 3, 0):
                    QTest.mouseClick(sw._nav_items[idx], Qt.LeftButton)
                    ov.app.processEvents()
                    assert sw.stack.currentIndex() == idx
                    assert sw.pageTitle.text() == expected_titles[idx]
                    assert sw._nav_items[idx].isChecked() is True
                    assert not isinstance(sw.focusWidget(), (QLineEdit, QComboBox, QSpinBox))

                QTest.mouseClick(sw.dirEdit, Qt.LeftButton)
                assert sw.focusWidget() is sw.dirEdit
                QTest.mouseClick(sw._nav_items[3], Qt.LeftButton)
                assert sw.focusWidget() is not sw.repoEdit
                # 外观选择和开关都支持键盘，Tab 能按顺序经过它们到达仓库输入框。
                for _ in range(12):
                    QTest.keyClick(sw.focusWidget(), Qt.Key_Tab)
                    if sw.focusWidget() is sw.repoEdit:
                        break
                assert sw.focusWidget() is sw.repoEdit
                QTest.keyClick(sw.repoEdit, Qt.Key_End)
                QTest.keyClicks(sw.repoEdit, "-test")
                assert sw.repoEdit.text().endswith("-test")
                sw.hide()
                assert store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() is None
                ov.open_settings()
                ov.app.processEvents()
                assert store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() == "Jev.ChatCompanion.Windows"
                assert sw.focusWidget() is not sw.repoEdit
                QTest.mouseClick(sw.repoEdit, Qt.LeftButton)
                assert sw.focusWidget() is sw.repoEdit

                # 3b. 验证分段切换、共享的深度思考和独立 Jev 开关
                QTest.mouseClick(sw._nav_items[2], Qt.LeftButton)
                ov.app.processEvents()
                assert sw.sharedThinkCard.parent() is sw.engineOuterGroup
                assert sw.thinkingSwitch.parent() is sw.sharedThinkCard
                sw._switch_conn_mode("cli", user_action=False)
                assert sw.cliAccBody.isVisible() and not sw.apiAccBody.isVisible()
                assert sw.sharedThinkCard.isVisible()
                assert sw.cliBadgeLbl.text() in ("检测中", "未安装", "待登录", "● 已登录", "● 检测到凭据")
                assert sw.apiBadgeLbl.text() == "未启用"
                sw._switch_conn_mode("api", user_action=False)
                assert sw.apiAccBody.isVisible() and not sw.cliAccBody.isVisible()
                assert sw.sharedThinkCard.isVisible()
                assert sw.apiBadgeLbl.text() == "待填密钥" and sw.cliBadgeLbl.text() == "未启用"
                sw.jevEnableSwitch.setChecked(True)
                ov.app.processEvents()
                assert sw.jevDetailWrap.isVisible() and sw.jevStateChip.text() == "待填密钥"
                sw.jevEnableSwitch.setChecked(False)
                ov.app.processEvents()
                assert not sw.jevDetailWrap.isVisible() and sw.jevStateChip.text() == "已关闭"

                # 3c. 验证「跟随聊天窗」主题自动切换 + 挂耳文字固定为「伴聊」「同步」
                ov.set_theme("auto")
                assert settings.theme() == "auto" and sw.autoCard.isChecked()
                ov.set_host_theme("dark")
                assert ov._theme == "dark" and sw._theme == "dark"
                ov.set_host_theme("light")
                assert ov._theme == "light" and sw._theme == "light"
                ov.set_capture(False)
                assert ov.rail.chatBtn._text == "伴聊" and ov.rail.chatBtn._muted is True
                assert ov.rail.syncBtn._text == "同步" and ov.rail.syncBtn._muted is True
                ov.set_capture(True)

                # 主题缩略图按实物等比缩放，上下弧线控制点与窗边的相对距离应一致。
                mini = QRectF(14, 12, 120, 54)
                _, rail = ov.rail._ear_paths(44, 246)
                for card in (sw.lightCard, sw.darkCard, sw.autoCard):
                    outline = card._window_outline(mini)
                    scale = (outline.boundingRect().right() - mini.right()) / rail.boundingRect().width()
                    assert 0 < scale < 1
                    for j in range(rail.elementCount()):
                        orig, thumb = rail.elementAt(j), outline.elementAt(j)
                        assert orig.type == thumb.type
                        assert abs(thumb.x - mini.right() - (orig.x - rail.elementAt(0).x) * scale) < 1e-6
                        assert abs(thumb.y - outline.elementAt(0).y - (orig.y - rail.elementAt(0).y) * scale) < 1e-6
                for on in (False, True):
                    sw.glowSwitch.setChecked(on)
                    assert ov.rail._glow_enabled is on and ov.lyrics._glow_enabled is on
                    assert all(c._glow is on for c in (sw.lightCard, sw.darkCard, sw.autoCard))

                sw.close()
                assert not sw.isVisible()

                # 2. 流线侧耳展开/折叠尺寸（已去掉外观快切按钮并收窄至 44px）
                assert settings.default_companion_on() is False
                assert settings.default_sync_on() is False
                ov.set_chat("AI 效率讨论群")
                # 默认均关闭：按需点亮该会话伴聊后再校验建议展示
                assert settings.is_chat_reply_muted("AI 效率讨论群") is True
                assert settings.is_chat_synced("AI 效率讨论群") is False
                assert ov.rail.chatBtn._muted is True and ov.rail.syncBtn._muted is True
                ov._toggle_chat_companion_from_rail()
                assert settings.is_chat_reply_muted("AI 效率讨论群") is False
                assert not hasattr(ov.rail, "themeMini")
                assert ov.rail.width() == 44
                ov.rail.set_collapsed(True)
                assert ov.rail.width() == 16
                ov.rail.set_collapsed(False)
                assert ov.rail.width() == 44

                # 3. 展示建议 + 待发保护软刷新 + 思考态必须立刻清除旧展开区且收缩高度无空白
                sample_result = {
                    "candidates": ["西餐厅在哪啊 这周末正好路过可以顺便去尝尝", "20多个宠物这成本不小吧 你场地多大", "清你这21个猫是真的养在家里吗 不敢想那个味道"],
                    "best_index": 0,
                    "scores": [0.70, 0.21, 0.09],
                    "answers": {
                        "best_action": {"choice": "acknowledge"},
                        "true_intent": {"choice": "casual_chat"},
                        "danger_level": {"score": 0},
                    },
                }
                ov.show({"candidates": ["周末见"], "partial": True, "filling": True,
                         "latency": (1.0, 0.25, 5.0)})
                assert ov.has_active_suggestions() and "补齐中" in ov.lyrics.badge.text()
                assert ov.lyrics.headerLabel.toolTip() == ov.lyrics.badge.toolTip()
                assert ov.lyrics.badge.toolTip().startswith("首批建议就绪 6.25 秒")
                ov.show(sample_result)
                assert "首批建议就绪" not in ov.lyrics.badge.toolTip()
                assert ov.has_active_suggestions() is True
                assert ov.lyrics.height() <= 72  # 收起态绝不留 160px 大空白！
                ov.lyrics.set_expanded(True)
                assert ov.lyrics._expanded is True
                assert 110 <= ov.lyrics.height() <= 180

                # 群聊待发保护：新消息亮刷新按钮，不冲掉已有文案
                ov.set_pending_refresh(True)
                assert ov.lyrics.expRefreshBtn.isVisible()
                ov.lyrics.expRefreshBtn.click()
                assert refreshed == ["AI 效率讨论群"]

                # 进入思考态：旧展开区必须立即隐藏、高度缩回单行且禁止悬停展开
                ov.set_busy(True)
                assert ov.lyrics._loading is True
                assert ov.lyrics._expanded is False
                assert ov.lyrics.height() <= 56
                assert not ov.lyrics.extraBox.isVisible()
                ov.lyrics._try_hover_expand()
                assert ov.lyrics._expanded is False

                # 4. 默认伴聊与同步均关闭，按需开启并持久化记住 + 设置页切换默认策略
                ov.set_chat("项目施工群")
                assert settings.is_chat_reply_muted("项目施工群") is True
                assert settings.is_chat_synced("项目施工群") is False
                # 未开启伴聊时即使收到 show / set_busy 也绝不弹出底部提示条
                ov.show(sample_result)
                assert not ov.lyrics.isVisible()
                ov.set_busy(True)
                assert not ov.lyrics.isVisible()
                # 点击挂耳「伴聊」按需开启「项目施工群」
                ov._toggle_chat_companion_from_rail()
                assert settings.is_chat_reply_muted("项目施工群") is False
                assert "项目施工群" in settings.enabled_reply_chats()
                ov.show(sample_result)
                assert ov.lyrics.isVisible() and ov.rail.chatBtn._active is True
                # 切到未开启的新会话「业主交流群」：默认关闭，底部提示条立刻隐藏
                ov.set_chat("业主交流群")
                assert ov.rail.chatBtn._muted is True and ov.rail.chatBtn._active is False
                assert not ov.lyrics.isVisible()
                # 切回已开启的「项目施工群」：自动恢复开启
                ov.set_chat("项目施工群")
                assert ov.rail.chatBtn._active is True and ov.rail.chatBtn._muted is False
                # 再次点击挂耳「伴聊」关闭：底部提示条和重唤微标立刻隐藏
                ov.show(sample_result)
                assert ov.lyrics.isVisible()
                ov._toggle_chat_companion_from_rail()
                assert settings.is_chat_reply_muted("项目施工群") is True
                assert not ov.lyrics.isVisible()
                assert not ov.rail.recallBtn.isVisible()
                # 设置页打开「新对话默认开启伴聊」与「新对话默认开启同步」后即时生效
                sw.defaultCompanionSwitch.setChecked(True)
                sw.defaultSyncSwitch.setChecked(True)
                ov.app.processEvents()
                assert settings.default_companion_on() is True
                assert settings.default_sync_on() is True
                ov.set_chat("新来访客群")
                assert settings.is_chat_reply_muted("新来访客群") is False
                assert settings.is_chat_synced("新来访客群") is True
                # 全局暂停采集时同样必须立刻隐藏底部提示条
                ov.show(sample_result)
                assert ov.lyrics.isVisible()
                ov.set_capture(False)
                assert not ov.lyrics.isVisible()
                # 5. 挂耳快捷选关系 + 按会话自动记住 + 切换回调触发
                rel_events = []
                ov.on_relationship_change = lambda c, r: rel_events.append((c, r))
                ov.set_chat("甲方张总")
                ov._apply_chat_relationship("甲方张总", "客户")
                assert settings.relationship_for("甲方张总") == "客户"
                assert settings.has_chat_relationship("甲方张总") is True
                assert ov.rail.relBtn._text == "客户"
                assert rel_events[-1] == ("甲方张总", "客户")

                ov.set_chat("家人群")
                ov._apply_chat_relationship("家人群", "family")
                assert settings.relationship_for("家人群") == "family"
                assert ov.rail.relBtn._text == "家人"

                # 切回「甲方张总」，挂耳文字自动还原为「客户」；切到未设定的会话还原默认
                ov.set_chat("甲方张总")
                assert ov.rail.relBtn._text == "客户" and ov.rail.width() == 44
                ov.set_chat("陌生新会话")
                assert settings.has_chat_relationship("陌生新会话") is False
                assert ov.rail.relBtn._text == settings.relationship_label(settings.relationship())[:2]
                # 恢复默认关系后清除会话覆盖
                ov._apply_chat_relationship("甲方张总", None)
                assert settings.has_chat_relationship("甲方张总") is False
                _check_settings_lists(ov)
                _check_moments_excluded_from_chat_lists(ov)
                _check_manual_correction(ov)
                _check_timeline(ov)
            finally:
                if ov.tray is not None:
                    ov.tray.hide()
                ov.glow.close()
                ov.rail.close()
                ov.lyrics.close()
                ov.settings_win.close()

    print("[PASS] Qt UI v2（流线侧耳 + 蓝紫细框 + 后台托盘 + 横向设置页）自测通过")


def test_single_instance_guard():
    """验证单实例互斥锁：同一时刻只允许一个实例运行，并能正确识别已有实例。"""
    with tempfile.TemporaryDirectory() as tmp:
        pid_file = os.path.join(tmp, "test_jev.pid")
        test_mutex = "Local\\JevChatCompanion_UnitTest_Mutex"
        with patch.object(single_instance, "_PID_FILE", pid_file), \
             patch.object(single_instance, "_MUTEX_NAME", test_mutex), \
             patch.object(single_instance, "_find_existing_jev_pids", return_value=set()):
            assert single_instance.acquire_single_instance(replace_existing=False) is True
            assert os.path.isfile(pid_file)
            # 同一互斥体再次以非替换模式申请必须返回 False
            old_h = single_instance._mutex_handle
            single_instance._mutex_handle = None
            assert single_instance.acquire_single_instance(replace_existing=False) is False
            single_instance._mutex_handle = old_h
            single_instance.release_single_instance()
            assert not os.path.exists(pid_file)
    print("[PASS] Windows 单实例互斥锁自测通过")


def test_packaging_fill_and_hygiene():
    """验证打包 spec 无死路径、高分屏填入坐标安全、无私人代号残留。"""
    from app.fill import _compute_input_click_point

    spec_text = (ROOT / "jev.spec").read_text(encoding="utf-8")
    assert "wechat-mp.png" not in spec_text
    assert 'NAME = "chat-companion-windows"' in spec_text
    assert 'icon="app/jev.ico"' in spec_text
    assert '("app/jev.ico", "app")' in spec_text
    for mod in ("app.collector", "app.moments", "app.persona", "app.settings_win",
                "app.single_instance", "app.window_track", "core.cli_agents"):
        assert mod in spec_text, f"jev.spec 漏收模块: {mod}"

    # 界面源码中不再向开源用户暴露私人代号 MIBO
    for rel in ("app/overlay.py", "app/settings_win.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "MIBO" not in src, f"{rel} 仍残留私人代号 MIBO"

    # 高分屏（200% DPI，窗口 2200x1500，输入区高 320px）点击点应稳落中段，避开顶部工具栏与底边发送键
    cx, cy = _compute_input_click_point((100, 100, 2300, 1600), (500, 120, 2180, 1180))
    assert 100 + 500 + 60 <= cx <= 2280
    assert 100 + 1180 + 80 <= cy <= 1600 - 38

    # 校验 Claude Code 透传 --effort high/low
    claude_cmds = []

    def fake_run(cmd, **_kw):
        claude_cmds.append(cmd)
        return 0, '["好的", "行", "收到"]', ""

    with patch.object(cli_agents, "resolve_executable", return_value="claude"), \
         patch.object(cli_agents, "_run_cli_process", side_effect=fake_run):
        cli_agents.chat("claude", "sys", ["hi"], thinking=True)
        cli_agents.chat("claude", "sys", ["hi"], thinking=False)
    assert "--effort" in claude_cmds[0] and "high" in claude_cmds[0]
    assert "--effort" in claude_cmds[1] and "low" in claude_cmds[1]
    print("[PASS] 打包配置、高分屏填入坐标、开源文案与 Claude 深度思考自测通过")


def test_moments_detection_and_comment_pipeline():
    """验证朋友圈像素锚点（绿条导航、1px 绿空心评论框、防绿色实心图误判、单条动态裁剪、回填避让发送键）与看图起草。"""
    import numpy as np
    from app.fill import _compute_box_click_point

    # 1. 构造 1150x750 模拟微信 4.x 朋友圈帧（与真机探针完全同构）
    frame = np.full((750, 1150, 3), 250, dtype=np.uint8)
    # 左侧选中「朋友圈」绿条 (x=81..300, y=80..127)
    frame[80:128, 81:301] = (21, 172, 112)
    # 顶部导航底线 y=79 & 上一条动态分隔线 y=170
    frame[79, 301:1145] = (240, 240, 240)
    frame[170, 340:1100] = (242, 242, 242)
    # 动态内部放一块实心绿色风景照片（绝不能被误判成评论框！）
    frame[210:330, 528:780] = (34, 180, 90)
    # 目标 1px 微信绿空心圆角聚焦评论框 (外框 x=528..970, y=403..501，水平直线段因 5px 圆角各缩进 5px！)
    green = (7, 193, 96)
    frame[403, 533:966] = green
    frame[501, 533:966] = green
    frame[408:497, 528] = green
    frame[408:497, 970] = green

    nav = moments.find_moments_nav_bar(frame)
    assert nav is not None and 78 <= nav[0] <= 84 and 78 <= nav[1] <= 82

    # 后台失焦态：左侧高亮条从绿色褪为浅灰 (226,226,226) 时同样必须稳定识别
    frame_inactive = frame.copy()
    frame_inactive[80:128, 81:301] = (226, 226, 226)
    nav_bg = moments.find_moments_nav_bar(frame_inactive)
    assert nav_bg is not None and 78 <= nav_bg[0] <= 84 and 78 <= nav_bg[1] <= 82

    cbox = moments.find_comment_box(frame, 301, 1145)
    assert cbox is not None, "应当精准定位 1px 绿色空心评论框"
    assert abs(cbox[0] - 528) <= 2 and abs(cbox[1] - 403) <= 2
    assert abs(cbox[2] - 970) <= 2 and abs(cbox[3] - 501) <= 2

    # 裁剪应停在上一条动态分隔线 y=170 下方，且底沿刚好止于评论框上方
    bg = np.array([250, 250, 250], dtype=np.uint8)
    crop, crect = moments.crop_moment_post(frame, cbox, 301, 1145, bg, header_y=80)
    assert 170 <= crect[1] <= 176 and crect[3] <= 403
    assert crop.shape[0] > 180 and crop.shape[1] > 400
    jpg = moments.encode_jpeg_bytes(crop)
    assert jpg[:2] == b"\xff\xd8" and len(jpg) > 200

    # 评论框回填点击坐标必须落在左上文字区，远离右下角「发送」按钮 (922..948, 473..488)
    cx, cy = _compute_box_click_point((100, 100, 1250, 850), cbox)
    assert 100 + 528 + 20 <= cx <= 100 + 528 + 100
    assert 100 + 403 + 15 <= cy <= 100 + 403 + 40

    # 2. 验证 analyze_moment（支持看图透传与回复特定好友，以及纯文本无图模式）
    seen = {}

    def fake_cli(agent_id, system, turns, model=None, timeout=25, thinking=False, image_bytes=None, codex_speed=None):
        assert codex_speed == "standard"
        seen["agent_id"] = agent_id
        seen["system"] = system
        seen["prompt"] = turns[0]
        seen["has_img"] = bool(image_bytes)
        return '["这光线拍得挺通透啊", "在哪拍的，周末也想去溜达", "可以啊这构图"]'

    with patch.object(cli_agents, "chat", side_effect=fake_cli):
        res = engine.analyze_moment(
            ["林知夏", "海边日落", "5分钟前"],
            image_bytes=jpg,
            reply_to="周明远",
            cli_agent="codex",
            codex_speed="standard",
        )
    assert seen["has_img"] is True and "周明远" in seen["prompt"]
    assert res["scene"] == "moments" and res["used_vision"] is True and len(res["candidates"]) == 3
    print("[PASS] 朋友圈像素定位、单条裁剪、回填避让与多模态评论链路自测通过")


if __name__ == "__main__":
    test_collector_and_custom_dir()
    test_window_no_input_overlap()
    test_group_noise_and_prompts()
    test_realtime_persona_learning()
    test_cli_agents_and_group_bystander()
    test_single_instance_guard()
    test_packaging_fill_and_hygiene()
    test_moments_detection_and_comment_pipeline()
    test_qt_ui_v2_smoke()
    print("=== 全部自测项通过 ===")
