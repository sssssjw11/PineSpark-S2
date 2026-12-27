"""PineDive Live • MaixCAM2. Camera starts only on Scan or Capture."""
import argparse
import queue
import threading
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if (HERE.parent.parent / "pinecore").is_dir():
    sys.path.insert(0, str(HERE.parent.parent))
from pinecore.config import load_config
from pinecore.hardware import BusyLock, FillLight, ImuTracker, ShakeDetector, SideKeyWatcher
from pinecore.map_client import MapClient
from pinecore.ui import make_color, load_board_font, draw_rounded_rect
from wire import Bridge
from reader import next_step
from deliver import Delivery, matrix

PAPER = (245, 245, 237)
WHITE = (255, 255, 255)
INK = (24, 56, 50)
MID = (65, 95, 83)
LIME = (213, 245, 168)
PALE = (227, 236, 223)
PEACH = (255, 173, 122)
RUST = (136, 53, 31)
BLUSH = (255, 226, 208)
MODES = ("bill", "timer", "event")
TITLES = ("小票平摊", "包装计时", "海报日程")
TOPICS = {"SLEEP":"屏幕休眠时间","FONT":"字体大小","SCALE":"显示大小",
          "DARK":"深色模式","ROTATE":"自动旋转","EYE":"护眼模式"}
ROUTE_CUES = {
    "READY":"找到菜单入口", "MANUAL":"最后一步由你选", "WRONG":"走到其他页面了",
    "STUCK":"页面没有变化", "UNSURE":"有多个相同入口", "WAIT":"正在核对页面",
    "PAUSE":"已暂停", "LOCATE":"在手机上找入口", "BLOCK":"本次指路已停止"}
LABELS = {"review":"等待手机核对", "hint":"只指路", "running":"逐键代按", "paused":"已暂停",
          "editing":"手机编辑中", "idle":"准备就绪", "done":"本次完成", "stopped":"已停止",
          "opening":"打开计算器", "handoff":"已交给系统"}


def box(im, x, y, w, h, color=INK, radius=16):
    draw_rounded_rect(im, x, y, w, h, radius, fill=color)


def text(im, x, y, msg, color=INK, scale=1.0):
    im.draw_string(int(x), int(y), str(msg), color=make_color(color), scale=float(scale))


def span(s):
    return sum(11 if ord(c) < 128 else 20 for c in s)


class Desk:
    def __init__(self, cfg):
        self.cfg = cfg
        self.client = MapClient(cfg)
        self.bridge = Bridge()
        self.camera = None
        self.page = "home"
        self.mode = 0
        self.people = 3
        self.items = []
        self.live = True
        self.last_scan = 0
        self.frozen = None
        self.rev = -1
        self.note = ""
        self.until = 0
        self.was_connected = False
        self.focus = None
        self.pending = queue.SimpleQueue()
        self.generation = 0
        self.screen_goal = ""
        self.delivery = self.qr = None
        self.displayed = None
        self.test_rev = None
        self.shaker = ShakeDetector()
        self.flash_cb = None
        self.live_marks = ()
        self.live_mark_dup = False
        self.last_probe = 0.0
        self.clear_steps()

    def clear_steps(self):
        self.calibration = self.touch_rect = self.zoom = None
        self.local_only = False
        self.signature = self.previous = None
        self.portrait = self.repeated = self.marked = False
        self.live_marks = ()
        self.live_mark_dup = False
        self.history = []
        self.cue = ""
        self.step_no = 0

    def feed_imu(self, acc, gyro, ts):
        """Shake-to-stop emergency trigger aligned with PineDeck/PineLink/PineDive."""
        if not self.shaker.update(acc, gyro, ts):
            return False
        if not (self.bridge.connected or self.camera is not None or self.page != "home"):
            return False
        self.leave_camera()
        self.bridge.stop()
        self.toast("检测到甩机，已请求停止")
        if self.flash_cb is not None:
            try:
                self.flash_cb()
            except Exception:
                pass
        return True

    def toast(self, msg):
        self.note = msg
        self.until = time.monotonic() + 2.6

    def leave_camera(self):
        if self.delivery is not None:
            self.delivery.close()
            self.delivery = self.qr = None
        self.generation += 1
        self.clear_steps()
        self.focus = None
        self.screen_goal = ""
        self.frozen = None
        if self.camera is not None:
            try:
                self.camera.close()
            except Exception:
                pass
            self.camera = None
        self.page = "desk" if self.bridge.connected else "home"

    def open_capture(self, action):
        b=self.bridge
        state=b.state
        goal=state.get("goal","") if state.get("phase")=="screen" else ""
        local=state.get("phase")=="screen" and state.get("localOnly") is True
        if action=="take":
            if local:
                if not state.get("frame") or state.get("front") is not False or state.get("optical") is not True:
                    self.toast("切换到目标页面，保持手机竖屏")
                    return
            elif state.get("phase")=="screen" and not goal:
                self.toast("请重新发起看屏指路")
                return
            if state.get("phase")=="capture":
                if (state.get("media") not in MODES or state.get("media")!=MODES[self.mode] or
                        (self.mode==0 and state.get("people")!=self.people)):
                    self.toast("手机已更改，请等界面刷新")
                    return
            if (not b.connected or b.job or state.get("busy") or state.get("phase")=="editing"
                    or state.get("phase") in ("calibrate","understand","route")
                    or (not state.get("front") and not (goal or local))):
                self.toast("请先完成当前任务，或清空手机输入框")
                return
            if not local and not self.cfg.has_map_key:
                self.toast("请先在松果配置面壁模型")
                return
        try:
            from maix import camera
            if action=="take":
                try:
                    self.camera=camera.Camera(1280,960)
                except Exception:
                    self.camera=camera.Camera(640,480)
            else:
                self.camera=camera.Camera(640,480)
            self.page=action
            self.screen_goal=goal if action=="take" else ""
            self.rev=state.get("revision",-1)
            self.local_only=action=="take" and local
            self.portrait=bool(self.screen_goal or self.local_only)
            self.calibration=state.get("frame") if self.portrait else None
            self.note="";self.until=0
        except Exception:
            self.leave_camera()
            self.toast("摄像头忙，请稍后再试")

    def valid_capture(self):
        state=self.bridge.state
        if not self.bridge.connected or state.get("revision")!=self.rev:
            return False
        if self.local_only:
            return (state.get("phase")=="screen" and state.get("localOnly") is True
                    and state.get("front") is False and state.get("optical") is True and
                    self.calibration is not None and self.calibration==state.get("frame"))
        if self.screen_goal:
            return (state.get("phase")=="screen" and not state.get("localOnly")
                    and self.screen_goal==state.get("goal"))
        return (state.get("front") and not state.get("busy")
                and state.get("phase") not in ("screen","editing","calibrate","understand","route"))

    def freeze(self):
        if self.page!="take" or not self.valid_capture():
            self.leave_camera();self.toast("任务已变化，请重拍")
            return
        try:
            import optics
            self.note="";self.until=0
            if self.calibration and self.calibration!=self.bridge.state.get("frame"):
                raise optics.NoLock("标记已失效，请重新开始")
            shot=optics.cut(self.camera.read(),bool(self.screen_goal or self.local_only),self.calibration,self.portrait)
            self.frozen=shot.frame
            self.signature=shot.signature
            if self.local_only:
                self.page="teach"
                return
            self.repeated=bool(self.screen_goal and optics.same_page(self.previous,self.signature))
            self.page="hold" if self.repeated else "confirm"
            if self.repeated:
                self.send_step("hold")
        except optics.NoLock as ex:
            self.toast(str(ex))
        except Exception:
            self.toast("取景失败，请重试")

    def send_step(self,cue):
        self.generation+=1
        self.cue=cue
        self.bridge.step(self.rev,self.generation,self.step_no,cue,self.focus[0] if self.focus else "")

    def select_manual(self,x,y):
        """A local correction never sends a photograph, types a label or performs a click."""
        if (self.page not in ("point","teach","confirm","hold") or not self.calibration
                or not self.touch_rect or self.frozen is None or not self.portrait):
            return
        import optics
        if not self.valid_capture() or self.calibration!=self.bridge.state.get("frame"):
            self.toast("画面变了，请重拍")
            return
        chosen=(optics.in_detail(x,y,self.zoom) if self.zoom and x>=320
                else optics.select_position(x,y,self.touch_rect))
        if not chosen:
            self.toast("请点屏幕内侧")
            return
        replace=(self.page=="point" and self.focus is not None) or self.repeated
        new_step=self.step_no if replace else self.step_no+1
        new_step=max(1,new_step)
        if new_step>50:
            self.toast("本次已结束，请重新开始")
            return
        seq=self.generation+1
        if not self.bridge.step(self.rev,seq,new_step,"manual"):
            self.toast("正在同步，请再点一次")
            return
        # A manually corrected suggestion must not bias a later visual query.
        if self.page=="point" and self.focus and self.cue=="point" and self.history:
            self.history.pop()
        self.step_no=new_step
        self.focus=chosen
        self.previous=self.signature
        self.cue="manual"
        self.page="point"
        self.generation=seq
        self.marked=False
        self.until=0

    def phone_mark(self):
        if not self.focus or not self.calibration or self.page!="point":
            return
        import optics
        xy=optics.normalize(self.focus)
        if self.bridge.ready_point!=(self.rev,self.generation):
            self.toast("手机尚未就绪，请稍后再试")
            return
        if not self.valid_capture() or self.calibration!=self.bridge.state.get("frame"):
            self.toast("画面变了，请重拍")
            return
        try:
            # Drop queued frames after a still. This check runs locally on a new frame.
            for _ in range(3):
                self.camera.read()
            fresh=optics.cut(self.camera.read(),True,self.calibration,True)
            if not optics.same_page(self.signature,fresh.signature,True,xy):
                self.toast("页面变了，请重拍")
                return
        except Exception:
            self.toast("没有认全标记，请重拍")
            return
        if self.bridge.mark(self.rev,self.generation,xy,self.calibration):
            self.marked=True;self.until=0
        else:
            self.toast("无法在手机上标记")

    def click(self, action):
        link = self.bridge
        if action == "exit":
            self.live = False
        elif action == "install":
            try:
                from maix import image
                self.delivery = Delivery()
                self.qr = image.cv2image(matrix(self.delivery.url),copy=True)
                self.page = "install"
            except Exception:
                self.leave_camera()
                self.toast("请检查 Wi-Fi 及板端安装包")
        elif action in ("open_test","measure","another"):
            self.calibration_action(action)
        elif action in ("scan", "take"):
            self.open_capture(action)
        elif action == "back":
            self.leave_camera()
        elif action == "freeze":
            self.freeze()
        elif action == "crop" and self.page=="take" and self.screen_goal and not self.local_only:
            if self.calibration:
                self.calibration=None
                self.portrait=True
            elif self.portrait:
                self.portrait=False
            elif link.state.get("frame"):
                self.calibration=link.state["frame"]
                self.portrait=True
            else:
                self.portrait=True
            self.previous=None;self.until=0
        elif action == "manual" and self.page=="hold":
            self.page="confirm"
        elif action == "mark":
            self.phone_mark()
        elif action == "retake":
            self.touch_rect=self.zoom=None
            self.focus=None
            self.frozen=None
            self.signature=None
            self.until=0
            self.page="take"
        elif action == "send" and self.page=="confirm" and self.frozen is not None and not self.local_only:
            try:
                if not self.valid_capture():
                    self.leave_camera()
                    self.toast("任务已变化，请重拍")
                    return
                jpeg=self.frozen.to_jpeg(quality=90).to_bytes()
                if self.screen_goal:
                    self.ask_screen(jpeg)
                    return
                link.recognize(self.client, jpeg, MODES[self.mode], self.people, self.rev)
            except Exception:
                self.toast("本次图片未发出")
            self.leave_camera()
        elif action == "pause":
            link.pause()
        elif action == "advance":
            if not link.advance(self.displayed):
                self.toast("页面有变，之前的按钮已失效")
        elif action == "stop":
            self.leave_camera()
            link.stop()
            self.until = 0
        elif action in MODES:
            self.mode = MODES.index(action)
        elif action in ("less","more"):
            self.people = max(1, min(12, self.people + (1 if action == "more" else -1)))

    def ask_screen(self, jpeg):
        if self.local_only or not self.screen_goal or not self.valid_capture():
            return
        self.page = "waiting"
        self.generation += 1
        seq, goal, history = self.generation, self.screen_goal, tuple(self.history[-2:])
        def work():
            try:
                answer = next_step(self.client,jpeg,goal,history)
            except Exception:
                answer = ("retry",None)
            self.pending.put((seq,answer))
        threading.Thread(target=work,daemon=True).start()

    def handle_result(self, answer):
        cue,self.focus=answer
        if self.focus:
            label=self.focus[0]
            if not self.repeated:
                self.step_no+=1
            elif self.history:
                self.history.pop()
            self.history=(self.history+[label])[-2:]
            self.previous=self.signature
        self.send_step(cue)
        self.page="point"
        self.marked=False
        self.until=0

    def press(self, x, y):
        if self.touch_rect and x<320:
            self.select_manual(x,y)
            return
        if self.zoom:
            left,top,w,h=self.zoom[0]
            if left<=x<left+w and top<=y<top+h:
                self.select_manual(x,y)
                return
        for action, x0, y0, w, h in self.items:
            if x0 <= x < x0+w and y0 <= y < y0+h:
                self.click(action)
                break

    def button(self, im, action, label, x, y, w, h, bg=PALE, fg=INK):
        self.items.append((action, x,y,w,h))
        box(im,x,y,w,h,bg,14)
        text(im, x+(w-span(label))//2, y+(h-22)//2, label, fg)

    def render(self, im):
        self.items = []
        self.displayed = self.touch_rect = self.zoom = None
        b = self.bridge
        if b.connected != self.was_connected:
            self.was_connected = b.connected
            self.leave_camera()
        im.draw_rect(0,0,640,480,color=make_color(PAPER),thickness=-1)
        if self.page == "install" and self.delivery:
            sec = int(self.delivery.deadline - time.monotonic())
            if sec<=0:
                self.leave_camera()
                self.toast("下载已关闭，需要时可重新打开")
                return
            text(im,23,20,"安卓手机扫码安装",INK,1.25)
            text(im,26,68,"仅在可信 Wi-Fi 内使用浏览器扫码下载",MID,.92)
            box(im,18,108,344,344,WHITE,21)
            im.draw_image(190-self.qr.width()//2,280-self.qr.height()//2,self.qr)
            text(im,387,129,"已提供下载" if self.delivery.sent else "等待扫码",INK,1.15)
            text(im,387,178,f"{sec} 秒后关闭",MID)
            text(im,387,227,"SHA-256 前 12 位",MID,.86)
            text(im,387,260,self.delivery.digest,INK,1.03)
            text(im,387,318,"装好后返回配对",MID,.96)
            self.button(im,"back","关闭下载并返回",380,376,239,69,INK,LIME)
            return
        if self.page=="probe":
            if b.state.get("phase")=="calibrate" and b.state.get("front"):
                self.probe_preview(im,b.state)
                return
            self.leave_camera()
        if self.page in ("take","confirm","hold","waiting","point","teach") and not self.valid_capture():
            self.leave_camera()
            self.toast("手机任务有变，请重新取景")
        while not self.pending.empty():
            seq, answer = self.pending.get()
            if self.page=="waiting" and seq==self.generation:
                self.handle_result(answer)
        if self.page in ("scan","take","confirm","hold","waiting","point","teach"):
            self.render_camera(im)
            return
        box(im,21,17,7,25,INK,3)
        text(im,39,15,"松手",INK,1.12)
        text(im,106,20,"PineDive Live",MID,.9)
        if b.connected:
            box(im,342,17,102,30,LIME,11)
            text(im,356,22,"手机在线",INK,.88)
        self.button(im,"exit","退出",526,9,94,46)
        note = self.note if self.until > time.monotonic() else b.notice
        if self.page == "home":
            box(im,20,68,600,216,INK,24)
            text(im,44,93,"01    /    PAIR",LIME,.9)
            text(im,43,136,"说一句，手机带路",WHITE,1.64)
            text(im,45,201,"在手机打开「松手」",WHITE)
            text(im,45,235,"点右上角的「连接松果」",LIME)
            box(im,452,90,111,170,(49,87,75),19)
            box(im,461,99,93,152,PAPER,14)
            box(im,491,105,31,6,INK,3)
            for x,y in ((474,141),(514,141),(474,181)):
                box(im,x,y,26,26,INK,4)
                box(im,x+6,y+6,14,14,PAPER,2)
                box(im,x+10,y+10,6,6,INK,1)
            for x,y in ((514,181),(529,196),(529,181),(514,202)):
                box(im,x,y,9,9,INK,1)
            box(im,427,167,161,5,PEACH,2)
            text(im,26,305, note or "连同一个 Wi-Fi，扫码后才可传递任务",MID,.96)
            if b.active:
                box(im,20,350,600,78,PALE)
                text(im,253,375,"正在配对…",MID)
            else:
                self.button(im,"install","手机安装",20,350,202,78,PALE)
                self.button(im,"scan","扫描手机配对码",232,350,388,78,INK,LIME)
            text(im,100,445,"一次性配对  /  本地传输  /  不传手机截图",MID,.85)
            return
        state = b.state
        phase = state.get("phase","idle")
        if phase=="calibrate":
            self.render_test(im,state)
            return
        if phase=="understand":
            b.explain(self.client)
            box(im,20,65,600,222,INK,22)
            text(im,42,92,"手机设置   /   只分析这句话",LIME,.93)
            text(im,41,150,"正在找对应的功能",WHITE,1.31)
            text(im,42,218,"请在手机核对后再打开",WHITE)
            text(im,23,323,"这次不需要相机，也不读取手机画面",MID)
            self.button(im,"stop","停止  /  Fn",20,395,600,67,BLUSH,RUST)
            return
        if phase == "route":
            self.render_route(im,state)
            return
        if phase=="capture" and state.get("media") in MODES:
            self.render_request(im,state,note)
            return
        if phase=="screen" and state.get("localOnly") is True:
            self.render_coach(im,state)
            return
        if phase == "screen" and state.get("goal"):
            box(im,20,65,600,183,INK,20)
            text(im,40,85,"看屏指路   /   只标位置",LIME,.91)
            goal = state["goal"].replace("\n"," ")
            text(im,40,134,goal[:22],WHITE,1.17)
            text(im,40,175,goal[22:44]+("…" if len(goal)>44 else ""),WHITE,1.17)
            text(im,26,267,"1   "+("已收到四角位置，保持手机竖屏" if state.get("frame") else "在手机打开目标页面"),INK)
            text(im,26,308,"2   "+("拍全四角标记，核对矫正图" if state.get("frame") else "松果对准屏幕，核对照片再发出"),INK)
            text(im,26,350,note if self.until>time.monotonic() else "请避开密码、私信和支付页面",MID,.95)
            self.button(im,"take","找下一步",20,395,339,67,INK,LIME)
            self.button(im,"stop","停止  /  Fn",371,395,249,67,BLUSH,RUST)
            return
        box(im,20,65,600,137,INK,20)
        text(im,40,83,"手机任务",LIME,.88)
        text(im,39,116,LABELS.get(phase,"核对手机"),WHITE,1.36)
        busy = state.get("busy")
        if busy:
            index = int(state.get("index",0))
            total = max(1, int(state.get("count",0)))
            text(im,403,92,"%02d / %02d" % (index+1,total),LIME)
            hint = str(state.get("hint",""))[:1]
            text(im,405,125,"当前键  "+hint,WHITE)
            box(im,40,169,556,8,(68,96,88),4)
            if index:
                box(im,40,169,min(556,max(8,int(556*index/total))),8,LIME,4)
        else:
            text(im,40,166,"按 Fn 可中止未完成的动作",LIME,.85)
        for i,cmd in enumerate(MODES):
            self.button(im,cmd,TITLES[i],20+203*i,216,194,53,LIME if self.mode==i else WHITE)
        if self.mode==0:
            self.button(im,"less","-",20,282,72,50)
            text(im,114,295,f"{self.people} 人")
            self.button(im,"more","+",193,282,72,50)
            text(im,311,295,"取实付金额，自动生成算式",MID)
        else:
            text(im,28,294,"读取唯一明确的烹饪时长" if self.mode==1 else "读取标题、完整日期与开始时间",MID)
        text(im,24,351,note or "拍一张照片，先在手机上核对",MID,.95)
        if busy:
            self.button(im,"pause","暂停",20,395,339,67,INK,LIME)
        elif b.job:
            box(im,20,395,339,67,PALE)
            text(im,124,416,"正在读图…")
        else:
            self.button(im,"take","拍一张",20,395,339,67,INK,LIME)
        self.button(im,"stop","停止  /  Fn",371,395,249,67,BLUSH,RUST)

    def calibration_action(self,action):
        from maix import camera,image
        import optics
        s=self.bridge.state
        if (s.get("phase")!="calibrate" or self.test_rev!=s.get("revision")
                or not s.get("front") or not s.get("frame")):
            self.toast("手机画面有变，请再试")
            return
        try:
            if action=="open_test" and self.camera is None:
                self.camera=camera.Camera(1280,960)
                self.page="probe";self.until=0
                return
            if action=="another":
                self.bridge.calibrate(self.test_rev);self.until=0
                return
            if action=="measure" and self.page=="probe":
                center=optics.find_dot(image.image2cv(self.camera.read()),s["frame"])
                if not self.bridge.calibrate(self.test_rev,center):
                    self.toast("请再测一次")
                    return
                self.until=0
        except optics.NoLock as reason:
            self.toast(str(reason))
        except Exception:
            self.leave_camera()
            self.toast("无法检查，请重开取景")

    def render_test(self,im,s):
        self.test_rev=s.get("revision")
        box(im,20,66,600,196,INK,21)
        text(im,42,91,"本地自检    /    手机圈点",LIME,.94)
        text(im,42,142,"把手机放在镜头前",WHITE,1.36)
        text(im,42,206,"四角标记和橙点都要拍到",WHITE)
        box(im,471,87,92,150,PAPER,12)
        for x in (480,544):
            for y in (97,217):
                box(im,x,y,10,10,INK,2)
        im.draw_circle(507,167,13,color=make_color(PEACH),thickness=-1)
        text(im,24,288,"只测相机定位偏差，不上传照片",MID)
        text(im,24,334,self.note if self.until>time.monotonic() else "换几个位置，检查画面是否稳定",MID)
        if s.get("frame") and s.get("front"):
            self.button(im,"open_test","打开取景",20,395,339,67,INK,LIME)
        else:
            text(im,54,416,"等待手机画面",MID)
        self.button(im,"stop","结束  /  Fn",371,395,249,67,BLUSH,RUST)

    def probe_preview(self, im, s):
        self.test_rev=s.get("revision")
        err=s.get("errorTenths",-1)
        try:
            self.photo(im,self.camera.read(),(0,0,640,480))
        except Exception:
            self.leave_camera();self.toast("未读到相机画面");return
        if self.until>time.monotonic():
            msg=self.note
        elif err>=0:
            msg=("偏差 %.1f dp    "%(err/10))+("请调整角度再测" if err>120 else "请看手机上的深色圈")
        else:
            msg="拍全四角，不要反光   /   照片不出松果"
        box(im,11,10,618,49,INK,15)
        text(im,27,22,msg,LIME if err>=0 else WHITE,.94)
        self.button(im,"stop","结束  /  Fn",14,399,198,65,BLUSH,RUST)
        if s.get("frame"):
            self.button(im,"another" if err>=0 else "measure","换一个点" if err>=0 else "测这个点",348,399,278,65,LIME)

    def render_request(self, im, state, note):
        self.mode=MODES.index(state["media"])
        if self.mode==0:
            count=state.get("people")
            if type(count) is not int or not 1<=count<=12:
                self.button(im,"stop","人数无效，返回手机",20,345,600,78,BLUSH,RUST)
                return
            self.people=count
        title=("拍小票   /   %d 人平摊"%self.people,"看包装定时","把海报放进日历")[self.mode]
        sub=("对准实付金额","拍清一个明确的烹饪时长","拍到年份、日期、时间与标题")[self.mode]
        box(im,20,66,600,194,INK,23)
        text(im,42,91,"已收到手机任务",LIME,.94)
        text(im,41,132,title,WHITE,1.34)
        text(im,42,193,sub,WHITE)
        box(im,478,86,98,150,PAPER,11)
        for i,w in enumerate((53,69,49,66)):
            box(im,492,103+i*16,w,5,MID,2)
        if self.mode==0:
            box(im,491,178,72,32,PEACH,8)
            text(im,506,182,"实付",INK,.93)
        elif self.mode==1:
            im.draw_circle(527,192,24,color=make_color(INK),thickness=3)
            box(im,525,175,4,18,INK,2)
            box(im,526,190,15,4,INK,2)
        else:
            for i in range(6):
                box(im,494+(i%3)*23,173+(i//3)*23,17,16,PEACH if i==4 else MID,4)
        text(im,26,285,"1    避开个人信息，先拍摄再确认",MID)
        text(im,26,324,"2    手机上核对结果，自己决定是否使用",MID)
        busy=self.bridge.job
        if not state.get("front"):
            text(im,24,360,"请将松手切回手机前台",RUST,.92)
        elif note and note not in ("已连接，按 Fn 停止","已交给手机核对"):
            text(im,24,360,note[:28],MID,.91)
        if busy or not state.get("front"):
            box(im,20,395,339,67,PALE,13)
            text(im,115,416,"正在识别…" if busy else "等待手机",INK)
        else:
            self.button(im,"take",("拍小票","拍包装","拍海报")[self.mode],20,395,339,67,INK,LIME)
        self.button(im,"stop","停止  /  Fn",371,395,249,67,BLUSH,RUST)

    def handset(self, im, y=91, row=1):
        box(im,478,y,92,149,(64,99,85),17)
        box(im,472,y-4,92,149,PAPER,16)
        box(im,504,y+4,27,5,INK,2)
        for i in range(3):
            active=i==row
            by=y+24+33*i
            box(im,479,by,78,25,LIME if active else PALE,6)
            box(im,488,by+9,7,7,INK,3)
            box(im,504,by+10,39-6*i,5,INK if active else MID,2)
        box(im,505,y+134,28,4,INK,2)
        if 0<=row<3:
            cy=y+36+33*row
            im.draw_circle(537,cy,21,color=make_color(INK),thickness=6)
            im.draw_circle(537,cy,21,color=make_color(PEACH),thickness=4)
            im.draw_circle(537,cy,4,color=make_color(PEACH),thickness=-1)

    def render_coach(self,im,state):
        ready=state.get("frame") and state.get("front") is False and state.get("optical") is True
        box(im,20,66,600,188,INK,23)
        text(im,42,88,"面对面指路    /    只在本地",LIME,.94)
        text(im,41,131,"点松果，手机亮圈",WHITE,1.32)
        text(im,43,191,"你来指位置，对方自己操作",WHITE,.98)
        self.handset(im,88)
        text(im,25,279,"1   在手机打开目标应用，等四角标记出现",INK,.95)
        text(im,25,316,"2   松果拍全四角，定格后点画面里的位置",INK,.95)
        msg=self.note if self.until>time.monotonic() else "照片不发送给模型，请避开私人信息"
        text(im,25,355,msg,MID,.91)
        if ready:
            self.button(im,"take","打开取景",20,395,339,67,INK,LIME)
        else:
            box(im,20,395,339,67,PALE,14)
            text(im,94,417,"等待手机四角标记",MID)
        self.button(im,"stop","结束  /  Fn",371,395,249,67,BLUSH,RUST)

    def render_route(self, im, state):
        topic=TOPICS.get(state.get("topic"),"显示设置")
        cue=state.get("cue","WAIT")
        step=state.get("routeStep",1)
        if type(step) is not int or step not in (1,2,3):
            step=1
        raw=state.get("target","")
        label=raw[:18] if isinstance(raw,str) and raw.isprintable() else ""
        may=(cue=="READY" and state.get("mayPress") is True and label)
        title=ROUTE_CUES.get(cue,"请查看手机")
        box(im,20,68,600,201,INK,23)
        text(im,42,90,"设置指路    /    "+topic,LIME,.94)
        text(im,41,132,title,WHITE,1.42)
        if cue=="WRONG":
            hint="请在手机返回上一页"
        elif cue=="MANUAL":
            hint="请在手机选择，松手不会修改"
        elif cue=="PAUSE":
            hint="请在手机点「继续」"
        elif cue=="WAIT":
            hint="等手机界面稳定后再继续"
        elif cue in ("STUCK","UNSURE"):
            hint="不会重复按键，请在手机选择"
        elif label:
            hint="请找「"+label+"」"
        else:
            hint="请在手机上下滚动或返回"
        text(im,43,197,hint,PEACH if cue in ("MANUAL","WRONG") else WHITE,1.03)
        if span(hint)<386:
            self.handset(im,96,1 if cue=="READY" else -1 if cue=="WRONG" else 2 if step==3 else 0)
        for i,t in enumerate(("进入显示","找到入口","自己选择")):
            x=20+i*203
            box(im,x,287,194,54,LIME if step==i+1 else PALE,14)
            text(im,x+23,302,str(i+1)+"   "+t,INK,.95)
        text(im,24,354,self.note if time.monotonic()<self.until else
             ("只打开这个入口，Fn 随时停止" if may else "设置选项只在手机上操作"),MID,.9)
        if may:
            self.displayed=(state.get("serial"),state.get("revision"))
            self.button(im,"advance","帮我点这一步",20,395,335,67,INK,LIME)
        elif cue not in ("PAUSE","MANUAL"):
            self.button(im,"pause","暂停",20,395,335,67,INK,LIME)
        else:
            box(im,20,395,335,67,PALE)
            text(im,88,416,"请看手机提示",MID)
        self.button(im,"stop","停止  /  Fn",369,395,251,67,BLUSH,RUST)

    def photo(self, im, frame, area):
        import optics
        r=optics.layout(frame.width(),frame.height(),*area)
        x,y,w,h=r
        image=frame if (frame.width(),frame.height())==(w,h) else frame.resize(w,h)
        im.draw_image(x,y,image)
        return r

    def draw_focus(self, im, rect, radius):
        import optics
        x,y=optics.map_position(self.focus,rect)
        im.draw_circle(x,y,radius,color=make_color(INK),thickness=7)
        im.draw_circle(x,y,radius,color=make_color(PEACH),thickness=4)

    def show_detail(self,im,frame):
        import optics
        size=(frame.width(),frame.height())
        crop=optics.detail_crop(*size,self.focus)
        # The destination is the actual fitted area (not the containing panel).
        rect=self.photo(im,frame.crop(*crop),(338,88,274,91))
        self.zoom=(rect,crop,size)
        a,b=optics.map_position(self.focus,(0,0,*size))
        x=rect[0]+round((a-crop[0])*(rect[2]-1)/(crop[2]-1))
        y=rect[1]+round((b-crop[1])*(rect[3]-1)/(crop[3]-1))
        im.draw_rect(*rect,color=make_color(MID),thickness=1)
        im.draw_circle(x,y,12,color=make_color(INK),thickness=5)
        im.draw_circle(x,y,12,color=make_color(PEACH),thickness=3)
        im.draw_circle(x,y,2,color=make_color(INK),thickness=-1)

    def portrait_view(self, im, frame):
        rect=self.photo(im,frame,(8,12,304,456))
        box(im,323,12,306,456,WHITE,21)
        if self.calibration and self.page in ("teach","point","confirm","hold"):
            self.touch_rect=rect
        head="面对面指路   /   本地" if self.local_only else "点左图可手动指点" if self.touch_rect else "镜头定位" if self.calibration else "竖屏取景"
        text(im,343,32,head,MID,.9)
        if self.page=="teach":
            text(im,344,83,"点左图选位置",INK,1.16)
            text(im,344,141,"在要教的入口上点一下",MID,.94)
            text(im,344,181,"可在放大图里微调",MID,.94)
            text(im,344,235,self.note if self.until>time.monotonic() else "不会代点，也不上传",RUST if self.until>time.monotonic() else MID,.91)
            self.button(im,"retake","重拍",337,315,278,60,PALE)
        elif self.page=="waiting":
            text(im,344,94,"正在找入口…",INK,1.16)
            text(im,344,160,"只分析这张图",MID)
            text(im,344,202,"建议需要你核对",MID)
        elif self.page=="hold":
            text(im,344,80,"画面好像没变",INK,1.18)
            text(im,344,138,"这张没有发送。",MID)
            text(im,344,177,"已换页可重新核对。",MID,.96)
            self.button(im,"manual","重新核对这张",337,242,278,60,PALE)
            self.button(im,"retake","换页后重拍",337,313,278,66,INK,LIME)
        elif self.page=="confirm":
            text(im,344,79,"核对照片",INK,1.25)
            text(im,344,134,"发送给面壁模型",MID,.96)
            text(im,344,170,"仅这张图、目标",MID,.96)
            text(im,344,204,"和最近两条提示",MID,.96)
            self.button(im,"send","发送单张并识别",337,242,278,63,INK,LIME)
            self.button(im,"retake","重拍",337,315,278,60,PALE)
        else:
            if self.focus:
                self.draw_focus(im,rect,21)
                label=self.focus[0]
                if self.cue=="manual":
                    text(im,344,58,"第 %02d 步    点放大图微调"%self.step_no,INK,.9)
                    self.show_detail(im,frame)
                else:
                    text(im,344,74,"第 %02d 步    请找"%self.step_no,MID,.92)
                    text(im,344,110,label[:9],INK,1.24)
                    if len(label)>9:
                        text(im,344,144,label[9:],INK,1.14)
                if self.calibration:
                    note=self.note if self.until>time.monotonic() else (
                        self.bridge.notice if self.marked else "保持手机画面不变")
                    text(im,343,188,note[:14],RUST if self.until>time.monotonic() else MID,.86)
                    if self.marked:
                        box(im,337,240,278,64,PALE,14)
                        text(im,412,260,"请看手机",INK)
                    else:
                        self.button(im,"mark","手机圈出",337,240,278,64,INK,LIME)
                else:
                    text(im,344,195,"对照圆圈",MID)
                    text(im,344,234,"在手机上自己点",MID)
            else:
                title,sub={
                    "done":("可能已经到了","接下来由你选择"),
                    "wrong":("可能走错页了","请在手机核对后返回"),
                }.get(self.cue,("没有把握","换个角度，重新对焦"))
                text(im,344,105,title,INK,1.1)
                text(im,344,169,sub,MID,.96)
            self.button(im,"retake","下一张" if self.focus else "重拍",337,315,278,60,PALE if self.calibration else LIME)
        last=self.page=="confirm"
        self.button(im,"back" if last else "stop","取消" if last else "结束  /  Fn",337,389,278,61,BLUSH,RUST)

    def render_camera(self, im):
        import optics
        try:
            frame = self.frozen if self.frozen is not None else self.camera.read()
            if frame is None:
                raise ValueError("没有画面")
            if self.portrait and self.frozen is not None:
                self.portrait_view(im,frame)
                return
            if self.page in ("confirm","hold"):
                self.photo(im,frame,(20,63,600,330))
            else:
                self.photo(im,frame,(0,0,640,480))
            if self.page=="point":
                y0=12
                if self.focus:
                    self.draw_focus(im,(0,0,640,480),27)
                    label,x,y=self.focus
                    y0=400 if y<235 else 12
                    msg=str(self.step_no)+"   请找「"+label+"」"
                else:
                    msg={"wrong":"可能走错，请核对","done":"可能已到，请核对"}.get(self.cue,"没看清，请重拍")
                box(im,10,y0,620,68,INK,16)
                text(im,23,y0+23,msg,LIME,.87)
                self.button(im,"retake","下一张" if self.focus else "重拍",354,y0+6,140,55,LIME)
                self.button(im,"stop","结束",506,y0+6,114,55,BLUSH,RUST)
                return
            if self.page=="waiting":
                box(im,12,10,616,54,INK,14)
                text(im,30,24,"在当前照片中找控件…",LIME)
                self.button(im,"stop","停止  /  Fn",338,399,288,65,BLUSH,RUST)
                return
            now = time.monotonic()
            if self.page=="scan" and now-self.last_scan>.32 and not self.bridge.active:
                self.last_scan=now
                for qr in frame.find_qrcodes():
                    try:
                        self.bridge.connect(qr.payload())
                        self.leave_camera()
                        return
                    except ValueError:
                        self.toast("只识别松手配对码")
            if self.page=="take" and self.calibration and now-self.last_probe>.35:
                self.last_probe=now
                try:
                    cnt, matched = optics.probe_markers(image.image2cv(frame))
                    self.live_mark_dup = (cnt == -1)
                    self.live_marks = () if cnt == -1 else matched
                except Exception:
                    pass
        except Exception:
            self.leave_camera()
            self.toast("相机暂不可用，稍后再试")
            return
        if self.page=="take" and self.calibration:
            # 实时四角光学预检灯：已锁定角标亮青柠绿，未锁定亮浅橙
            corners=((26,76,1,1),(614,76,-1,1),(614,376,-1,-1),(26,376,1,-1))
            for idx,(cx,cy,dx,dy) in enumerate(corners):
                locked = (optics.IDS[idx] in self.live_marks) and (not self.live_mark_dup)
                col = make_color(LIME if locked else PEACH)
                im.draw_line(cx,cy,cx+dx*28,cy,color=col,thickness=4)
                im.draw_line(cx,cy,cx,cy+dy*28,color=col,thickness=4)
        box(im,12,10,616,48,INK,12)
        if self.page=="confirm":
            text(im,30,21,"发送这张图、目标和最近两条提示给面壁模型？" if self.screen_goal else "确认将这张照片发送给面壁模型？",WHITE,.95)
            self.button(im,"retake","重拍",14,401,151,64)
            self.button(im,"back","取消",175,401,149,64)
            self.button(im,"send","发送单张并识别",334,401,292,64,LIME)
        elif self.page=="hold":
            text(im,30,21,"这张图好像没变，未发送。请换页或重新核对。",WHITE,.94)
            self.button(im,"retake","重拍",14,401,151,64)
            self.button(im,"stop","结束",175,401,149,64)
            self.button(im,"manual","重新核对这张",334,401,292,64,LIME)
        else:
            head_color = WHITE
            if self.page=="scan":
                head="对准手机配对码，保持完整"
            elif self.calibration:
                if self.live_mark_dup:
                    head="检测到重复标记，请只拍一台手机"
                    head_color=PEACH
                elif len(self.live_marks)==4:
                    head="四角 4/4 已锁定   ·   可定格"
                    head_color=LIME
                elif len(self.live_marks)>0:
                    head=f"已认出 {len(self.live_marks)}/4 个角标   ·   请拍全手机四角"
                    head_color=PEACH
                else:
                    head="拍全四角，定格后在松果上点位置" if self.local_only else "拍全四个标记   /   自动矫正，核对后发送"
            elif self.screen_goal and self.portrait:
                head="只取绿框以内   /   对准手机，避开隐私"
                x,y,w,h=optics.PORTRAIT
                im.draw_rect(x-2,y-2,w+4,h+4,color=make_color(LIME),thickness=3)
            else:
                head=("看屏指路 · 全幅" if self.screen_goal else TITLES[self.mode])+"   /   避开私人信息"
            text(im,30,21,self.note if time.monotonic()<self.until else head,head_color if time.monotonic()>=self.until else WHITE,.95)
            self.button(im,"back","取消",14,399,142,65)
            if self.page=="take":
                if self.screen_goal:
                    mode="切手动" if self.calibration else "切全幅" if self.portrait else "切定位" if self.bridge.state.get("frame") else "切竖屏"
                    self.button(im,"crop",mode,166,399,161,65)
                self.button(im,"freeze","本地定格" if self.local_only else "拍摄并预览",338,399,288,65,LIME)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-dir",help="Render offscreen layout fixtures. No camera use.")
    parser.add_argument("--smoke",type=float,default=0)
    opts = parser.parse_args()
    from maix import app, display, image, touchscreen
    cfg = load_config()
    desk = Desk(cfg)
    load_board_font(path=cfg.font_path,size=20)
    im = image.Image(640,480,image.Format.FMT_RGB888)
    if opts.check_dir:
        output = Path(opts.check_dir)
        output.mkdir(exist_ok=True,parents=True)
        desk.render(im)
        im.save(str(output/"pair.png"))
        desk.bridge.connected=True
        desk.bridge.state={"phase":"hint","busy":True,"index":2,"hint":"8","count":6}
        desk.render(im)
        im.save(str(output/"guide.png"))
        for name,state in (("request",dict(phase="capture",media="bill",people=4,front=True)),
                           ("calibrate",dict(phase="calibrate",front=True,frame=True)),
                           ("coach-start",dict(phase="screen",optical=True,localOnly=True,frame=True,front=False))):
            desk.bridge.state=state
            desk.render(im)
            im.save(str(output/(name+".png")))
        return
    lock = BusyLock(cfg.busy_lock_path)
    keys = SideKeyWatcher()
    light = FillLight()
    imu = None
    def _flash_async():
        def _blink():
            try:
                light.pulse(duty=65.0, duration_sec=0.08)
            except Exception:
                pass
        threading.Thread(target=_blink, daemon=True).start()
    lock.acquire()
    try:
        panel,ts = display.Display(),touchscreen.TouchScreen()
        keys.open()
        try:
            light.open()
            desk.flash_cb = _flash_async
        except Exception:
            pass
        try:
            imu = ImuTracker(kp=2.0, ki=0.01)
            imu.open()
        except Exception:
            imu = None
        t0,down=time.monotonic(),False
        frames=0
        while desk.live and not app.need_exit():
            if opts.smoke and time.monotonic()-t0>=opts.smoke:
                break
            if imu is not None:
                try:
                    sample = imu.read()
                    desk.feed_imu(sample.acc, sample.gyro, sample.timestamp)
                except Exception:
                    pass
            if keys.is_fn_press(keys.poll()):
                desk.click("stop")
            x,y,pressed = ts.read()
            if pressed and not down:
                desk.press(x,y)
            down=pressed
            desk.render(im)
            panel.show(im)
            frames+=1
            time.sleep(.035)
        if opts.smoke:
            print("PineDive Live smoke: frames",frames)
    finally:
        try:
            light.off()
        except Exception:
            pass
        desk.leave_camera()
        desk.bridge.close()
        keys.close()
        lock.release()


if __name__ == "__main__":
    main()
