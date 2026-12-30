"""python -m probe.probe_reply_latency。只回放模拟消息，使用真实 Qt 调度，不访问模型和聊天软件。"""
import json
import multiprocessing
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QTimer

import main
from core import engine


def run():
    app = QCoreApplication.instance() or QCoreApplication([])
    clock = time.perf_counter
    starts, prompts, calls, displayed = [], [], [], []
    answers = [["周六我有空", "想去哪儿", "好呀一起去"],
               ["我到门口等你", "地铁口碰头吧", "我来订位子"]]
    first, second = "周六一起出门吗", "中午在东门碰面行吗"
    ranked = threading.Event()

    def draft(agent, system, turns, **opts):
        calls.append(clock())
        opts.pop("cancelled", None)  # 本地取消回调不属于模型输入
        prompts.append((agent, system, turns, opts))
        time.sleep(0.04)
        return json.dumps(answers[len(calls) - 1])

    def judge(state, questions, **opts):
        if "best_reply" not in questions:
            return {"answers": {"danger_level": {"score": 1}}}
        if answers[0][0] in str(questions):
            time.sleep(0.8)
            ranked.set()
        return {"answers": {"best_reply": {"choice": "reply_b"}}}

    def incoming(msg):
        starts.append(clock())
        main.q.put(("lines", "测试", [("her", None, msg)], (0, 0, 640, 480)))

    def show(result):
        displayed.append((clock(), result))
        if len(displayed) == 1:
            QTimer.singleShot(10, lambda: incoming(second))

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "config.json"
        cfg.write_text(json.dumps(dict(connection_mode="cli", cli_agent="codex", use_jev=True,
                                       default_companion_on=True)), encoding="utf-8")
        main.ov = Mock(app=app, after=QTimer.singleShot, show=show)
        main.ov.current_chat.return_value = "测试"
        main.child, main.dbg = object(), None
        main.q = multiprocessing.Queue()
        main.capture_on = threading.Event()
        main.capture_on.set()
        with (patch.object(main.settings, "_CONFIG", str(cfg)),
              patch.object(main.persona, "_PERSONA_PATH", str(Path(tmp) / "persona.json")),
              patch.object(main.settings, "has_jev_key", return_value=True),
              patch.object(engine, "ask", side_effect=judge),
              patch.object(main.cli_agents, "chat", side_effect=draft)):
            relay = None
            if hasattr(main, "relay_messages"):
                relay = threading.Thread(target=main.relay_messages, daemon=True)
                relay.start()
            main.tick()
            QTimer.singleShot(10, lambda: incoming(first))
            QTimer.singleShot(1250, app.quit)
            app.exec()
            if relay:
                main.q.put(None)
                relay.join(timeout=1)
                assert not relay.is_alive()
            main.q.close()
            main.q.join_thread()
    assert len(calls) == 2 and len(displayed) == 3 and ranked.is_set(), (len(calls), len(displayed))
    assert [r["candidates"] for _, r in displayed] == [answers[0], answers[1], answers[1]]
    assert displayed[-1][1]["best_index"] == 1
    assert first in prompts[0][2][0] and second not in prompts[0][2][0]
    assert first in prompts[1][2][0] and second in prompts[1][2][0]
    return {
        "measurement": "offline_queue_only",
        "simulated_draft_ms": 40,
        "simulated_first_ranking_ms": 800,
        "first_ms": round(1000 * (displayed[0][0] - starts[0]), 2),
        "followup_wait_ms": round(1000 * (calls[1] - starts[1]), 2),
        "followup_ms": round(1000 * (displayed[1][0] - starts[1]), 2),
        "prompts": prompts,
    }


if __name__ == "__main__":
    data = run()
    data.pop("prompts")
    print("仅测本地排队和调度。使用固定模型回包，不包含 OCR、真实 CLI 启动或联网生成。")
    print(json.dumps(data))
