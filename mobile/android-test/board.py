"""Optional hardware test. Receives synthetic Android windows through an SSH pipe.
No camera or persistent pairing. WITH_MODEL opts into the bundled fixture model calls.
"""
import sys
import base64
import wire
import cv2
import numpy as np
import time
from maix import image
from main import Desk
from pinecore.config import load_config
from pinecore.ui import load_board_font

class TracePipe(wire.Pipe):
    def __init__(self,destination):
        try:
            super().__init__(destination)
        except Exception as exc:
            print("PD-TEST link issue "+type(exc).__name__+" "+str(getattr(exc,'errno',None))+" "+{ "无效数据":"short response","配对码无效":"bad reply" }.get(str(exc),""),flush=True)
            raise
        print("PD-TEST connected",flush=True)

wire.Pipe=TracePipe

def wait_for(label, condition, seconds=9.0):
    end=time.monotonic()+seconds
    while not condition():
        if time.monotonic()>end:
            print("PD-TEST timeout "+label,flush=True)
            raise TimeoutError(label)
        time.sleep(.025)
    print("PD-TEST pass "+label,flush=True)

def decode(photo):
    a=cv2.imdecode(np.frombuffer(base64.b64decode(photo),dtype=np.uint8),1)
    assert a is not None and a.shape[0]==a.shape[1] and a.shape[0]%10==0
    for pitch in (7,6,5,8):
        size=a.shape[0]//10*pitch
        if size>466:
            continue
        view=np.full((480,640,3),255,dtype=np.uint8)
        x,y=(640-size)//2,(480-size)//2
        view[y:y+size,x:x+size]=cv2.resize(a,(size,size),interpolation=cv2.INTER_NEAREST)
        frame=image.cv2image(view,copy=True)
        choices=frame.find_qrcodes()
        if len(choices)==1:
            return choices[0].payload()
    raise RuntimeError("QR read failed")

def project_screen(d,canvas,local=False):
    b=d.bridge
    wait_for("new-frame",lambda: b.state.get("frame") and b.state.get("phase")=="screen")
    # The other end constructs a synthetic view using its native test windows, in memory.
    source=cv2.imdecode(np.frombuffer(base64.b64decode(sys.stdin.buffer.readline(2000000)),np.uint8),1)
    h,w=source.shape[:2]
    assert (h,w)==(1704,786)
    destination=np.float32([[436,79],[789,45],[865,893],[464,903]])
    matrix=cv2.getPerspectiveTransform(np.float32([[0,0],[w,0],[w,h],[0,h]]),destination)
    output=cv2.warpPerspective(source,matrix,(1280,960),borderValue=(77,63,45))
    scene=cv2.GaussianBlur(output,(5,5),.65)
    class MemoryCamera:
        def read(self):return image.cv2image(scene,copy=True)
        def close(self):pass
    class Fixture:
        def chat_vision(self,*args,**kwargs):
            return '{"label":"小票分账","x":246,"y":612}'
    before=d.client
    class Forbidden:
        calls=0
        def chat_vision(self,*args,**kwargs):
            self.calls+=1
            raise AssertionError("Local coaching cannot call a model")
    if local:
        assert b.state["localOnly"] and not b.state.get("goal")
        d.client=Forbidden()
        d.local_only=True
    elif not WITH_MODEL:d.client=Fixture()
    d.screen_goal=b.state["goal"]
    d.rev=b.state["revision"];d.calibration=b.state["frame"]
    d.camera=MemoryCamera();d.page="take";d.portrait=True
    d.render(canvas);d.press(533,434)
    if local:
        assert d.page=="teach"
        d.render(canvas)
        assert not any(i[0]=="send" for i in d.items)
        import optics
        # Point in the centre of the neighbouring timer tile, not the previous bill.
        d.press(*optics.map_position(("manual",420,280), d.touch_rect))
        assert d.page=="point" and d.focus and d.cue=="manual"
        assert d.client.calls==0
    else:
        assert d.page=="confirm"
        d.render(canvas);d.press(459,268)
        assert d.page=="waiting"
        def focused():
            d.render(canvas)
            return d.page=="point"
        wait_for("point",focused,24)
        assert d.focus and d.focus[0]=="小票分账"
    wait_for("step-ack",lambda:b.ready_point==(d.rev,d.generation))
    if local:
        d.render(canvas)
        rect=d.zoom[0]
        d.press(rect[0]+rect[2]//2-14,rect[1]+rect[3]//2)
        assert d.step_no==1
        wait_for("fine-aim",lambda:b.ready_point==(d.rev,d.generation))
    d.render(canvas);d.press(480,269)
    assert d.marked
    wait_for("phone-dot",lambda:b.notice=="已在手机标出")
    assert sys.stdin.buffer.readline(20).strip()==b"checked"
    d.click("stop")
    wait_for("coach-stop" if local else "pointer-stop",lambda:b.state.get("phase")=="stopped")
    if local:assert d.client.calls==0
    d.client=before


def project_dots(d,canvas):
    b=d.bridge
    angles=(((432,53),(822,54),(841,911),(431,905)),
            ((435,77),(808,44),(839,862),(492,903)),
            ((460,43),(840,105),(787,904),(409,811)))
    for index,angle in enumerate(angles,1):
        wait_for("target-%d"%index,lambda:(b.state.get("phase")=="calibrate"
            and b.state.get("frame") and b.state.get("round")==index and b.state.get("errorTenths")==-1))
        sample=cv2.imdecode(np.frombuffer(base64.b64decode(sys.stdin.buffer.readline(2000000)),np.uint8),1)
        h,w=sample.shape[:2]
        assert (w,h)==(b.state["frame"]["w"],b.state["frame"]["h"])
        mat=cv2.getPerspectiveTransform(np.float32([[0,0],[w,0],[w,h],[0,h]]),np.float32(angle))
        view=cv2.warpPerspective(sample,mat,(1280,960),borderValue=(75,72,74))
        view=cv2.GaussianBlur(view,(5,5),.62)
        class MemoryCamera:
            def read(self):return image.cv2image(view,copy=True)
            def close(self):pass
        if index==1:
            d.render(canvas)
            assert any(it[0]=="open_test" for it in d.items)
        d.page="probe";d.camera=MemoryCamera()
        d.render(canvas);assert any(it[0]=="measure" for it in d.items)
        d.press(450,422)
        wait_for("error-%d"%index,lambda:b.state.get("errorTenths",-1)>=0)
        error=b.state["errorTenths"]
        print("PD-TEST tenths of dp",error,flush=True)
        assert error<=25
        assert sys.stdin.buffer.readline(20).strip()==b"checked"
        d.render(canvas)
        if index<3:
            assert any(it[0]=="another" for it in d.items)
            d.press(483,440)
    d.click("stop")
    wait_for("local-stop",lambda:b.state.get("phase")=="stopped")


def sample_hand_off(d,canvas,mode):
    b=d.bridge
    wait_for(mode+"-ready",lambda:b.state.get("phase")=="capture" and b.state.get("media")==mode)
    data=base64.b64decode(sys.stdin.buffer.readline(2000000))
    synthetic=cv2.imdecode(np.frombuffer(data,np.uint8),1)
    class CardCamera:
        def read(self):return image.cv2image(synthetic,copy=True)
        def close(self):pass
    d.render(canvas)
    assert d.mode==("bill","timer","event").index(mode)
    d.rev=b.state["revision"];d.camera=CardCamera();d.page="take"
    d.render(canvas);d.press(516,427)
    assert d.page=="confirm"
    d.render(canvas);d.press(520,435)
    wait_for(mode+"-draft",lambda:b.state.get("phase")=="review",22)
    assert sys.stdin.buffer.readline(20).strip()==b"checked"
    d.click("stop")
    wait_for(mode+"-stop",lambda:b.state.get("phase")=="stopped")


def run(proof):
    print("PD-TEST started",flush=True)
    cfg=load_config()
    load_board_font(path=cfg.font_path,size=20)
    d=Desk(cfg)
    b=d.bridge
    canvas=image.Image(640,480,image.Format.FMT_RGB888)
    try:
        payload=decode(proof)
        print("PD-TEST qr-read",flush=True)
        b.connect(payload)
        del payload
        del proof
        wait_for("qr-tls",lambda: (b.connected and b.state.get("phase")=="idle") or not b.active)
        if not b.connected:
            print("PD-TEST no session", flush=True)
            raise OSError("No link")
        d.render(canvas)
        wait_for("voice-selected-4",lambda: b.state.get("phase")=="capture" and b.state.get("people")==4)
        d.render(canvas)
        assert d.mode==0 and d.people==4
        class Fixture:
            def chat_vision(self,*args,**kwargs):
                return '{"amount":"268.00"}'
        receipt=base64.b64decode(sys.stdin.buffer.readline(2000000))
        class Receipt:
            def read(self):
                return image.cv2image(cv2.imdecode(np.frombuffer(receipt,np.uint8),1),copy=True)
            def close(self):
                pass
        original=d.client
        if not WITH_MODEL:d.client=Fixture()
        d.rev=b.state["revision"];d.camera=Receipt();d.page="take"
        d.render(canvas);d.press(516,427)
        assert d.page=="confirm"
        d.render(canvas);d.press(520,435)
        wait_for("draft",lambda: b.state.get("phase")=="review",22)
        d.client=original
        wait_for("pad",lambda: b.state.get("phase")=="running")
        d.render(canvas)
        assert any(it[0]=="pause" for it in d.items)
        d.press(100,420)
        wait_for("paused",lambda: b.state.get("phase")=="paused")
        d.click("stop")
        wait_for("stopped",lambda: b.state.get("phase")=="stopped")
        wait_for("settings",lambda: b.state.get("cue")=="READY" and b.state.get("mayPress") is True)
        d.render(canvas)
        assert d.displayed is not None and any(it[0]=="advance" for it in d.items)
        token=d.displayed
        d.press(95,424)
        wait_for("choice",lambda: b.state.get("cue")=="MANUAL")
        assert not b.advance(token)
        d.render(canvas)
        assert not any(it[0]=="advance" for it in d.items)
        d.click("stop")
        wait_for("route-stop",lambda: b.state.get("phase")=="stopped")
        project_screen(d,canvas)
        project_screen(d,canvas,local=True)
        project_dots(d,canvas)
        if WITH_MODEL:
            wait_for("sentence",lambda:b.state.get("phase")=="understand")
            d.render(canvas)
            wait_for("menu-advice",lambda:b.state.get("phase")=="review",12)
            d.click("stop")
            wait_for("menu-stop",lambda:b.state.get("phase")=="stopped")
            sample_hand_off(d,canvas,"timer")
            sample_hand_off(d,canvas,"event")
        print("PD-TEST passed",flush=True)
    finally:
        d.leave_camera()
        b.close()

run(PROOF)
