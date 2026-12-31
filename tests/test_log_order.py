"""用合成 JSONL 验证追加记录如何恢复聊天时间线。"""

from datetime import datetime
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.log_order import LogOrder


TITLE = "项目讨论"
CAPTURE = "2026-12-30T18:00:00+08:00"


class LogOrderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "history.jsonl"

    def row(self, msg_id, *, ts=CAPTURE, source="capture", **fields):
        return {"chat": TITLE, "who": "her", "text": "合成消息", "msg_id": msg_id,
                "ts": ts, "captured_at": CAPTURE, "time_source": source, **fields}

    def append(self, *rows):
        with self.path.open("a", encoding="utf-8") as file:
            for row in rows:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")

    def order(self, title=TITLE):
        return LogOrder(str(self.path), title)

    def test_prepend_append_and_bridge_survive_restart(self):
        recent = [self.row("c"), self.row("e")]
        log = self.order()
        log.assign(recent, ["c", "e"])
        self.assertFalse(self.path.exists())
        self.append(*recent)
        initial = self.path.read_bytes()

        earlier = [self.row("a"), self.row("b")]
        log.assign(earlier, ["a", "b", "c", "unknown"])
        self.assertEqual(self.path.read_bytes(), initial)
        self.append(*earlier)

        later = self.row("f")
        bridge = self.row("d")
        log = self.order()
        log.assign([bridge, later], ["c", "d", "e", "f"])
        self.append(bridge, later)
        physical = [json.loads(line) for line in self.path.read_bytes().splitlines()]
        self.assertEqual([row["msg_id"] for row in physical], list("ceabdf"))
        self.assertEqual([row["msg_id"] for row in sorted(physical, key=lambda r: r["order"])],
                         list("abcdef"))
        self.assertTrue(self.path.read_bytes().startswith(initial))

    def test_one_sided_anchors_respect_existing_neighbors_outside_the_screen(self):
        original = [self.row(msg_id) for msg_id in "abcd"]
        log = self.order()
        log.assign(original, list("abcd"))
        after_first, before_last = self.row("after"), self.row("before")
        log.assign([after_first], ["a", "after"])
        log.assign([before_last], ["before", "d"])
        a, b, c, d = [row["order"] for row in original]
        self.assertLess(a, after_first["order"])
        self.assertLess(after_first["order"], b)
        self.assertLess(c, before_last["order"])
        self.assertLess(before_last["order"], d)

    def test_unmatched_rows_use_trusted_times_without_merging_same_minute(self):
        originals = [self.row(msg_id, ts=f"2026-12-30T{hour:02d}:00:00+08:00", source="label")
                     for msg_id, hour in zip("abcd", [9, 10, 11, 12])]
        log = self.order()
        log.assign(originals, list("abcd"))
        self.append(*originals)
        log = self.order()
        early = self.row("early", ts="2026-12-30T00:30:00Z", source="label")
        same_minute = "2026-12-30T11:00:00+08:00"
        first = self.row("same-first", ts=same_minute, source="label")
        second = self.row("same-second", ts=same_minute, source="group")
        unknown = self.row("unknown", ts="1900-01-01T00:00:00+08:00")
        rows = [early, first, second, unknown]
        log.assign(rows, [row["msg_id"] for row in rows])
        a, _, c, d = [row["order"] for row in originals]
        self.assertLess(early["order"], a)
        self.assertLess(c, first["order"])
        self.assertLess(first["order"], second["order"])
        self.assertLess(second["order"], d)
        self.assertGreater(unknown["order"], d)

    def test_visible_ids_take_priority_over_conflicting_time_labels(self):
        recent = [self.row("first"), self.row("last")]
        log = self.order()
        log.assign(recent, ["first", "last"])
        backfill = self.row("old", ts="2030-01-01T00:00:00+08:00", source="label")
        log.assign([backfill], ["old", "first", "last"])
        self.assertLess(backfill["order"], recent[0]["order"])

    def test_legacy_time_is_not_used_and_physical_line_numbers_include_skipped_lines(self):
        self.append({"chat": TITLE, "text": "旧消息一", "ts": "2030-01-01T00:00:00+08:00"})
        with self.path.open("ab") as file:
            file.write(b"invalid json\n\xff\n")
        self.append({"chat": "另一个会话", "order": 900_000},
                    {"chat": TITLE, "text": "旧消息二", "ts": CAPTURE},
                    {"chat": TITLE, "order": math.inf}, {"chat": TITLE, "order": True})
        before = self.path.read_bytes()
        log = self.order("【微信】" + TITLE)
        log.bind_replay(["legacy-first", "legacy-last"])
        new = self.row("new", ts="2000-01-01T00:00:00Z", source="label")
        log.assign([new], ["new"])
        self.assertEqual(new["order"], 6 * 1024)

        bridge = self.row("bridge")
        log.assign([bridge], ["legacy-first", "bridge", "legacy-last"])
        self.assertLess(1024, bridge["order"])
        self.assertLess(bridge["order"], 5 * 1024)
        self.assertEqual(self.path.read_bytes(), before)

    def test_platform_and_account_are_checked_in_addition_to_title(self):
        title = "【QQ·team】" + TITLE
        self.append({"chat": title, "app": "qq", "account": "team", "order": 1_000},
                    {"chat": title, "app": "qq", "account": "other", "order": 90_000},
                    {"chat": title, "app": "feishu", "account": "team", "order": 80_000},
                    {"chat": TITLE, "app": "qq", "account": "team", "order": 70_000})
        fresh = self.row("new")
        self.order(title).assign([fresh], ["new"])
        self.assertEqual(fresh["order"], 1_000 + 1024)

    def test_replay_can_bind_physical_tail_or_persisted_ids(self):
        self.append(self.row("old-left", order=100), self.row("old-right", order=900),
                    self.row("backfilled", order=10))
        log = self.order()
        log.bind_replay(["physical-tail"])
        log.bind_existing({"right": "old-right", "left": "old-left", "missing": "absent"})
        earlier, bridge = self.row("earlier"), self.row("bridge")
        log.assign([earlier, bridge], ["earlier", "physical-tail", "left", "bridge", "right"])
        self.assertLess(earlier["order"], 10)
        self.assertLess(100, bridge["order"])
        self.assertLess(bridge["order"], 900)

    def test_regular_writes_read_existing_file_once(self):
        self.append(self.row("initial", order=1024))
        log = self.order()
        last = "initial"
        with patch("builtins.open", side_effect=AssertionError("重复读取日志")):
            for index in range(2, 500):
                msg_id = str(index)
                new = self.row(msg_id)
                log.assign([new], [last, msg_id])
                self.assertEqual(new["order"], index * 1024)
                last = msg_id

    def test_dense_interval_keeps_numeric_precision_through_jsonl_restart(self):
        self.append(self.row("left", order=1000), self.row("right", order=1001))
        log = self.order()
        rows = [self.row(str(index)) for index in range(20)]
        log.assign(rows, ["left", *[row["msg_id"] for row in rows], "right"])
        orders = [row["order"] for row in rows]
        self.assertEqual(orders, sorted(set(orders)))
        self.assertGreater(orders[0], 1000)
        self.assertLess(orders[-1], 1001)
        self.append(*rows)
        bridge = self.row("bridge")
        self.order().assign([bridge], ["3", "bridge", "4"])
        self.assertLess(orders[3], bridge["order"])
        self.assertLess(bridge["order"], orders[4])

    def test_exhausted_interval_does_not_publish_any_new_order(self):
        self.append(self.row("left", order=1.0),
                    self.row("right", order=math.nextafter(1.0, math.inf)))
        log = self.order()
        early, trapped = self.row("early"), self.row("trapped")
        with self.assertRaises(OverflowError):
            log.assign([early, trapped], ["early", "left", "trapped", "right"])
        self.assertNotIn("order", early)
        self.assertNotIn("order", trapped)
        log.assign([early], ["early", "left"])
        self.assertLess(early["order"], 1.0)

    def test_time_update_waits_for_next_message_and_is_restored_on_restart(self):
        target = self.row("target", order=1024)
        self.append(target)
        initial = self.path.read_bytes()
        log = self.order()
        group = datetime.fromisoformat("2026-12-30T10:10:00+08:00")
        exact = datetime.fromisoformat("2026-12-30T10:12:00+08:00")
        log.note_time("target", group, "group")
        log.note_time("target", exact, "label")
        log.note_time("target", group, "group")
        log.note_time("target", group, "label")
        log.assign([], ["target"])
        self.assertEqual(self.path.read_bytes(), initial)

        early = self.row("early", ts="2026-12-30T08:00:00+08:00", source="label")
        later = self.row("later")
        log.assign([early, later], ["early", "later"])
        self.assertEqual(early["time_updates"], [{"msg_id": "target", "ts": exact.isoformat(),
                                               "time_source": "label"}])
        self.assertNotIn("time_updates", later)
        self.assertLess(early["order"], target["order"])
        self.assertEqual(self.path.read_bytes(), initial)
        self.append(early, later)

        log = self.order()
        between = self.row("between", ts="2026-12-30T09:00:00+08:00", source="label")
        log.note_time("target", group, "group")
        log.assign([between], ["between"])
        self.assertGreater(between["order"], early["order"])
        self.assertLess(between["order"], target["order"])
        self.assertNotIn("time_updates", between)
        self.assertTrue(self.path.read_bytes().startswith(initial))

    def test_alias_updates_use_saved_id_and_ignore_unknown_and_legacy_messages(self):
        self.append(self.row("saved", order=1_024), {"chat": TITLE, "text": "旧消息"})
        log = self.order()
        log.bind_replay(["legacy"])
        log.bind_existing({"replay": "saved"})
        stamp = datetime.fromisoformat("2026-12-30T10:00:00+08:00")
        log.note_time("not-synced", stamp, "label")
        log.note_time("legacy", stamp, "label")
        log.note_time("replay", stamp, "group")
        row = self.row("next")
        log.assign([row], ["legacy", "next"])
        self.assertEqual(row["time_updates"], [{"msg_id": "saved", "ts": stamp.isoformat(),
                                              "time_source": "group"}])
        following = self.row("following")
        log.assign([following], ["next", "following"])
        self.assertNotIn("time_updates", following)

    def test_stronger_time_removes_old_index_before_and_after_reload(self):
        target = self.row("target", ts="2026-12-30T12:00:00+08:00", source="group", order=1_024)
        self.append(target)
        log = self.order()
        corrected = datetime.fromisoformat("2026-12-30T10:00:00+08:00")
        log.note_time("target", corrected, "label")
        carrier = self.row("carrier", ts="2026-12-30T11:00:00+08:00", source="label")
        log.assign([carrier], ["carrier"])
        self.assertGreater(carrier["order"], target["order"])
        self.append(carrier)

        later = self.row("later", ts="2026-12-30T11:30:00+08:00", source="label")
        self.order().assign([later], ["later"])
        self.assertGreater(later["order"], carrier["order"])

    def test_reload_ignores_updates_from_wrong_scope_and_malformed_fields(self):
        title = "【QQ·team】" + TITLE
        update = {"msg_id": "target", "ts": "2026-12-30T12:00:00+08:00", "time_source": "label"}
        self.append({"chat": title, "app": "qq", "account": "team", "msg_id": "target", "order": 1_000},
                    {"chat": title, "app": "qq", "account": "other", "order": 2_000,
                     "time_updates": [update]},
                    {"chat": title, "app": "feishu", "account": "team", "order": 3_000,
                     "time_updates": [update]},
                    {"chat": "另一个会话", "app": "qq", "account": "team", "order": 4_000,
                     "time_updates": [update]},
                    {"chat": title, "app": "qq", "account": "team", "order": 5_000,
                     "time_updates": [None, {**update, "msg_id": []}, {**update, "msg_id": "missing"},
                                      {**update, "ts": "2026-12-30T12:00:00"},
                                      {**update, "time_source": "capture"},
                                      {**update, "account": "other"}]})
        log = self.order(title)
        log.note_time("target", datetime.fromisoformat("2026-12-30T12:00:00"), "label")
        fresh = self.row("new", ts="2026-12-30T03:00:00Z", source="label")
        log.assign([fresh], ["new"])
        self.assertGreater(fresh["order"], 5_000)
        self.assertNotIn("time_updates", fresh)
