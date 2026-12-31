"""仅合成画面、虚构会话和模拟输入。"""
from contextlib import ExitStack
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import sys

import numpy as np

import main
from app import capture, chatapps, collector, desktop_chat, fill, ocr, persona, settings, window_track


def make_frame(key, scale=1, dark=False):
    bg = 38 if dark else 242
    line = 60 if dark else 211
    if key == "qq":
        im = np.full((756, 1139, 3), bg, np.uint8)
        im[65, 241:1138] = line
        im[549, 240:959] = line
        im[712:742, 845:940] = (0, 153, 255)
    else:
        im = np.full((743, 1355, 3), bg, np.uint8)
        im[28,635:1348] = line
        im[95,635:1348] = line
        im[666,659:1324] = line
        im[713,659:1324] = line
    return im.repeat(scale,axis=0).repeat(scale,axis=1)


class LayoutTests(TestCase):
    def test_real_window_geometry_and_input_point(self):
        for key in ("qq", "feishu"):
            for scale in (1,2):
                with self.subTest(app=key,scale=scale):
                    frame = make_frame(key,scale,dark=scale==2)
                    h,w = frame.shape[:2]
                    x,top,r,t,bg,pane = desktop_chat.locate(frame,key)
                    if key == "qq":
                        self.assertEqual((x,r,t),(241*scale,959*scale,550*scale))
                        self.assertLessEqual(top,66*scale)
                        self.assertLess(r,w-130*scale)
                    else:
                        self.assertEqual((x,r,t),(635*scale,1348*scale,666*scale))
                        self.assertLessEqual(top,96*scale)
                    self.assertLess(pane,top)
                    px,py = desktop_chat.editor_point((-500,0,w-500,h),(x,top,r,t),key)
                    self.assertTrue(x+30 < px+500 < r-150)
                    self.assertTrue(t+10 < py < h-35)
                    self.assertEqual(int(bg[0]),38 if scale==2 else 242)

    def test_no_editor_no_click_target(self):
        for key in ("qq", "feishu"):
            frame = make_frame(key)
            frame[650:]=242
            self.assertIsNone(desktop_chat.locate(frame,key))
            self.assertIsNone(desktop_chat.locate(np.zeros_like(frame),key))

    def test_title_and_sender_ignore_toolbar_and_timestamp(self):
        def box(x,y,w=85,h=18):
            return [[x,y],[x+w,y],[x+w,y+h],[x,y+h]]
        self.assertEqual(desktop_chat.title_from_ocr([
            (box(600,2),"工具",.97),(box(60,12),"项目组 (15)",.96)],700),"项目组")
        self.assertEqual(desktop_chat.title_from_ocr([(box(600,2),"设置",.99)],700),"")
        for app in (chatapps.QQ, chatapps.FEISHU):
            with self.subTest(app=app.key), patch.object(ocr,"_engine") as engine:
                chat = np.full((300,700,3),242,np.uint8)
                mine = 500 if app.key == "qq" else 72
                chat[54:96,60:210] = 255
                chat[60:74,80:138:4] = 0
                chat[165:200,mine-10:mine+100]=(199,223,255)
                chat[170:183,mine+4:mine+80:4] = 0
                engine.return_value.return_value=([
                    (box(60,30),"小林",.99),
                    (box(72,58),"周末去看海吗",.99),
                    (box(312,122),"15:06",.99),
                    (box(mine,168),"好的呀",.99)],None)
                lines = ocr.Reader(app).read(chat,np.array([242]*3))
                self.assertEqual([line[:3] for line in lines],
                                 [("her","小林","周末去看海吗"),("me",None,"好的呀")])

    def test_title_change_invalidates_fill_before_ocr(self):
        ticket=SimpleNamespace(value=0)
        with patch.dict(sys.modules,{"windows_capture":SimpleNamespace(WindowsCapture=Mock())}):
            cap=capture.Capture(1,settle=0,app_key="qq",verified=ticket)
        rgb=make_frame("qq")
        def push():
            cap.on_frame_arrived(SimpleNamespace(frame_buffer=rgb[:,:,::-1].copy()),None)
        push()
        first=cap.settled()
        area=cap.area=desktop_chat.locate(first,"qq")
        self.assertTrue(cap.verify_editor(first,area))
        rgb[700,300]=30
        push()
        self.assertIsNone(cap.settled())
        self.assertTrue(ticket.value)
        rgb[45,303]=10
        push()
        self.assertEqual(ticket.value,0)
        self.assertFalse(cap.verify_editor(first,area))
        self.assertTrue(cap.verify_editor(cap.settled(),area))
        rgb[:]=0
        push()
        self.assertFalse(ticket.value)


class HandoffTests(TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.root=Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(settings,"_CONFIG",str(self.root/"config.json")))
        stack.enter_context(patch.object(settings,"_read_env",return_value=""))
        stack.enter_context(patch.object(persona,"_PERSONA_PATH",str(self.root/"persona.json")))
        self.ov=Mock()
        self.ov.current_chat.side_effect=lambda:main.state["chat"]
        self.enabled=Event()
        self.enabled.set()
        stack.enter_context(patch.multiple(
            main,ov=self.ov,child=object(),commands=SimpleQueue(),generation=SimpleNamespace(value=0),
            verified=SimpleNamespace(value=0),capture_on=self.enabled,inbox=SimpleQueue(),chats={},
            state={**main.state,"debounce":{}},create=True))
        for key in ("qq","feishu"):
            settings.set_app_enabled(key,True)

    def test_old_frames_and_results_cannot_move_to_new_host(self):
        main._bind_host(10,"qq","qq")
        first=main.state["binding"]
        cancel=Event()
        main.state.update(chat="【QQ】测试",area=(1,2,3,4),busy=True,cancel=cancel,
                          active_title="【QQ】测试",moment=None)
        main._bind_host(11,"feishu","feishu")
        self.assertTrue(cancel.is_set())
        self.assertIsNone(main.state["area"])
        for msg in [("chat","【QQ】已过期"),("area",(1,2,3,4)),("dead","已断开"),
                    ("lines","【QQ】已过期",[("her",None,"旧记录")],(1,2,3,4))]:
            main.inbox.put(("host",first,msg))
        main.drain()
        self.assertEqual(main.state["chat"],"")
        self.assertEqual(main.state["hwnd"],11)
        self.assertFalse(main.chats)
        main._bind_host(10,"qq","qq")
        main.inbox.put(("host",first,("chat","【QQ】已过期")))
        main.drain()
        self.assertEqual(main.state["chat"],"")

    def test_confirmed_editor_required_and_only_paste_no_enter(self):
        title="【飞书】普通会话"
        main._bind_host(20,"feishu","feishu")
        settings.set_chat_reply_muted(title,False)
        main.state.update(area=(635,96,1348,666),chat=title,editor=(title,45,(743,1355)))
        main.verified.value=45
        with (patch.object(main.host_selection,"belongs_to_app",return_value=True),
              patch.object(window_track,"get_window_rect",return_value=window_track.Rect(0,0,1355,743)),
              patch.object(window_track,"u32") as win,
              patch.object(fill,"_focus_and_paste") as paste):
            win.GetForegroundWindow.return_value=20
            main.fill_reply("样本文字")
            self.assertEqual(paste.call_count,1)
            main.verified.value=0
            with self.assertRaises(RuntimeError):
                main.fill_reply("过期")
            main.verified.value=45
            win.GetForegroundWindow.return_value=22
            self.ov._own_hwnds.return_value=set()
            with self.assertRaises(RuntimeError):
                main.fill_reply("切窗")
            win.GetForegroundWindow.return_value=20
            settings.set_app_enabled("feishu",False)
            with self.assertRaises(RuntimeError):
                main.fill_reply("关闭")
            self.assertEqual(paste.call_count,1)
        with (patch.object(fill,"u32") as win,patch.object(fill,"host_is_shown",return_value=True),
              patch.object(fill,"set_clipboard") as clip,patch.object(fill.time,"sleep")):
            win.GetForegroundWindow.return_value=20
            fill._focus_and_paste(20,700,680,"样本文字",guard=Mock())
            clip.assert_called_once_with("样本文字")
            keys=[c.args[0] for c in win.keybd_event.call_args_list]
            self.assertIn(0x56,keys)
            self.assertNotIn(0x0D,keys)

    def test_manual_account_isolation_and_rebind(self):
        with patch.object(main.host_selection,'select_host',return_value=(11,chatapps.QQ)):
            main._try_auto_attach()
            old = main.state["binding"]
            settings.set_account_label("qq","工作")
            main.state["last_probe"]=0
            main._try_auto_attach()
            self.assertGreater(main.state["binding"],old)
            self.assertEqual(main.state["scope"],"qq:工作")
        title=chatapps.scoped_title("qq:工作","项目")
        self.assertEqual(chatapps.split_title(title),("qq:工作","项目"))
        settings.set_chat_synced(title,True)
        self.assertFalse(settings.is_chat_synced("【QQ】项目"))
        self.assertNotEqual(persona.path_for_chat(title),persona.path_for_chat("【QQ】项目"))
        self.assertTrue(collector.collect(title,"her",None,"合成数据",base_dir=str(self.root)))
        self.assertTrue((self.root/"QQ"/"工作"/"项目.jsonl").is_file())
        with self.assertRaises(ValueError):
            settings.correct_chat_name(title,"【QQ】项目",merge=True)
        with self.assertRaises(ValueError):
            settings.set_account_label("qq","../测试")
