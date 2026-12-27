"""Limits on local coaching, optional menu suggestions and stale observations."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "apps/divelive"))
import reader
import understand
import wire
import optics


class LinkPolicy(unittest.TestCase):
    def setUp(self):
        self.b = b = wire.Bridge()
        b.connected = True
        b.state = dict(phase="route", serial=5, revision=7, cue="READY", busy=True, mayPress=True)

    def test_no_stale_or_implicit_click(self):
        b = self.b
        for shown in (None, (6, 7), (5, 6), (5, True)):
            self.assertFalse(b.advance(shown))
        for key, value in [("busy", False), ("mayPress", False), ("cue", "MANUAL"),
                           ("cue", "WAIT"), ("phase", "review"), ("cue", "WRONG")]:
            saved = b.state[key]
            b.state[key] = value
            self.assertFalse(b.advance((5, 7)))
            b.state[key] = saved
        self.assertTrue(b.advance((5, 7)))
        self.assertFalse(b.advance((5, 7)))
        self.assertEqual(b.command, {"op": "advance", "serial": 5, "revision": 7})
        b.stop()
        self.assertEqual(b.command, {"op": "stop"})

    def test_mark_bound_to_current_frame_and_sequence(self):
        b = self.b
        frame = {"w": 780}
        b.state.update(phase="screen", front=False, frame=frame, optical=True)
        point = (160, 270)
        self.assertFalse(b.mark(7, 8, point, frame))
        b.ready_point = (7, 8)
        for args in [(7, 7, point, frame), (6, 8, point, frame), (7, 8, point, {"w": 790}),
                     (7, 8, (0, 270), frame), (7, 8, (220, 981), frame),
                     (7, 8, (True, 200), frame), (7, 8, (120.5, 220), frame)]:
            self.assertFalse(b.mark(*args))
        b.state["front"] = True
        self.assertFalse(b.mark(7, 8, point, frame))
        b.state["front"] = False
        self.assertTrue(b.mark(7, 8, point, frame))
        self.assertIsNone(b.ready_point)
        b.command = None
        self.assertFalse(b.mark(7, 8, point, frame))

    def test_local_teaching_has_no_model_path(self):
        b = self.b
        b.state.update(phase="screen", front=False, localOnly=True, optical=True, frame={"w": 780})
        self.assertFalse(b.explain(None))
        self.assertFalse(b.recognize(None, b"", "timer", 0, 7))
        self.assertFalse(b.step(7, 4, 1, "point", "显示"))
        self.assertFalse(b.step(7, 4, 1, "manual", "bad"))
        self.assertFalse(b.step(7, 4, 51, "manual"))
        self.assertFalse(b.step(7, 0, 1, "manual"))
        self.assertTrue(b.step(7, 4, 1, "manual"))
        self.assertEqual(b.command.get("label"), "")
        b.stop()
        self.assertFalse(b.step(7, 5, 1, "manual"))

    def test_probe_and_reset_are_separate(self):
        b = self.b
        b.state.update(phase="calibrate", front=True, frame={"w": 780}, errorTenths=-1)
        self.assertFalse(b.calibrate(6, (100, 250)))
        self.assertFalse(b.calibrate(7))
        self.assertTrue(b.calibrate(7, (100, 250)))
        self.assertEqual(b.command["op"], "probe")
        b.command = None
        b.state.update(errorTenths=8)
        self.assertFalse(b.calibrate(7, (100, 250)))
        self.assertTrue(b.calibrate(7))
        self.assertEqual(b.command["op"], "newDot")

    def test_magnifier_does_not_drift_at_screen_edges(self):
        for w, h in [(488, 1056), (640, 890), (320, 852)]:
            for nx in [23, 317, 613]:
                for ny in [24, 263, 446]:
                    x0,y0,cw,ch=optics.detail_crop(w,h,("",nx,ny))
                    self.assertTrue(0<=x0<=w-cw and 0<=y0<=h-ch)
                    rect=optics.layout(cw,ch,338,88,274,91)
                    zoom=(rect,(x0,y0,cw,ch),(w,h))
                    self.assertIsNone(optics.in_detail(60,150,zoom))
                    a,b=optics.map_position(("",nx,ny),(0,0,w,h))
                    x=rect[0]+round((a-x0)*(rect[2]-1)/(cw-1))
                    y=rect[1]+round((b-y0)*(rect[3]-1)/(ch-1))
                    p=optics.in_detail(x,y,zoom)
                    self.assertIsNotNone(p)
                    self.assertLessEqual(abs(nx-p[1]),2)
                    self.assertLessEqual(abs(ny-p[2]),1)

    def test_rectified_touch_roundtrip(self):
        for w, h in [(480, 1056), (480, 890), (790, 900), (280, 828)]:
            r = optics.layout(w, h, 8, 12, 304, 456)
            self.assertIsNone(optics.select_position(0, 0, r))
            self.assertIsNone(optics.select_position(r[0], r[1], r))
            for x in range(70, 580, 81):
                for y in range(70, 420, 65):
                    touch = optics.map_position(("", x, y), r)
                    p = optics.select_position(*touch, r)
                    self.assertEqual(optics.map_position(p, r), touch)


class ModelPolicy(unittest.TestCase):
    def test_do_not_copy_fixture_answers_or_accept_ambiguous_fields(self):
        for text in reader.PROMPTS.values():
            for item in ("268", "480", "创客分享会", "2027-05-23", "14:00"):
                self.assertNotIn(item, text)
        for text, mode in [('{"amount":"42.00","amount":"20.00"}', "bill"),
                           ('{"seconds":116,"seconds":59}', "timer"),
                           ('{"seconds":true}', "timer"), ('{}', "event")]:
            with self.assertRaises(ValueError):
                reader.validate(text,mode,3)
        with self.assertRaises(ValueError):
            reader.step_from_answer('{"label":"显示","x":72,"x":810,"y":400}')

    def test_unsafe_or_out_of_range_markers_are_rejected(self):
        for data in (dict(label="登 录", x=12, y=45), dict(label="支付", x=233, y=455),
                     dict(label="验证码", x=3, y=4), dict(label="Submit", x=4, y=5),
                     dict(label="abc", x=10.1, y=28), dict(label="go", x=1001, y=8),
                     dict(label="go", x=True, y=2), dict(label="go", x=13, y=14, command="tap"),
                     dict(state="done", action="install"), dict(state="execute")):
            with self.assertRaises(ValueError):
                reader.step_from_answer(json.dumps(data))
        for state in ("done", "wrong", "retry"):
            self.assertEqual(reader.step_from_answer(json.dumps({"state": state})), (state, None))

    def test_minimal_history_and_no_private_goal(self):
        c = Mock()
        c.chat_vision.return_value = '{"label":"显示","x":500,"y":500}'
        for goal in ("密码", "1" * 16, "找我的私信", "查" * 97):
            with self.assertRaises(ValueError):
                reader.next_step(c, b"sample", goal)
        c.chat_vision.assert_not_called()
        result = reader.next_step(c, b"sample", "打开字体大小", ("旧条目", "敏感密码", "屏幕"))
        self.assertEqual(result, ("point", ("显示", 320, 240)))
        prompt = c.chat_vision.call_args[0][1]
        self.assertIn("屏幕", prompt)
        self.assertNotIn("旧条目", prompt)
        self.assertNotIn("敏感密码", prompt)

    def test_shake_stop_calls_bridge_stop(self):
        import main as divelive_main
        from unittest.mock import MagicMock
        desk = divelive_main.Desk(MagicMock(has_map_key=False))
        desk.bridge.connected = True
        desk.bridge.state = {"phase": "screen", "revision": 1, "busy": False, "front": False}
        flashed = []
        desk.flash_cb = lambda: flashed.append(True)
        self.assertFalse(desk.feed_imu((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), 1.0))
        self.assertFalse(desk.feed_imu((2.8, 0.0, 0.0), (0.0, 0.0, 0.0), 1.1))
        self.assertTrue(desk.feed_imu((2.9, 0.0, 0.0), (0.0, 0.0, 0.0), 1.25))
        self.assertEqual(desk.bridge.command, {"op": "stop"})
        self.assertEqual(len(flashed), 1)

    def test_text_output_is_one_menu_or_unknown(self):
        c = Mock()
        self.assertEqual(understand.choose(c, "付款密码"), "UNKNOWN")
        c._send_json.assert_not_called()
        for answer, expected in (("蓝牙设置", "BT"), ("“护眼模式”", "EYE"),
                                 ("蓝牙设置 然后点击", "UNKNOWN"),
                                 ('{"menu":"蓝牙设置"}', "UNKNOWN"), ("不确定", "UNKNOWN")):
            c._send_json.return_value = {"choices": [{"message": {"content": answer}}]}
            self.assertEqual(understand.choose(c, "耳机连不上怎么办"), expected)


if __name__ == "__main__":
    unittest.main()
