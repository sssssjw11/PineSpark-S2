"""Hardware QA using only synthetic UI photographs from the Android test suite.
Run inside the app staging directory with the checked fixtures under checks/.
Pass --model to send the synthetic, corrected view to the configured vision model.
"""
import argparse
import sys
import time
import unittest
from pathlib import Path
from maix import image
import cv2
import numpy as np

sys.path.insert(0,"checks")
import test_optics as fixture
from main import Desk
import optics
from pinecore.ui import load_board_font
from pinecore.config import load_config


class Camera:
    pos=1
    source=fixture.SCREEN
    def read(self):
        return image.cv2image(fixture.scene(self.source,self.pos,.65,13),copy=True)
    def close(self):
        pass


class Vision:
    def __init__(self):
        self.calls=0
    def chat_vision(self,jpeg,prompt,**kw):
        self.calls+=1
        return '{"label":"小票分账","x":246,"y":612}'


def run(use_model):
    tests=unittest.defaultTestLoader.loadTestsFromModule(fixture)
    assert unittest.TextTestRunner().run(tests).wasSuccessful()
    cfg=load_config()
    load_board_font(path=cfg.font_path,size=20)
    d=Desk(cfg);b=d.bridge
    if not use_model:
        d.client=Vision()
    out=Path("checks")
    im=image.Image(640,480,image.Format.FMT_RGB888)
    d.was_connected=b.connected=True
    d.page="desk"
    def show(name):
        d.render(im)
        im.save(str(out/(name+".png")))
    state={"phase":"route","busy":True,"revision":11,"serial":9,"topic":"SLEEP","cue":"READY",
           "routeStep":2,"target":"自动锁屏","mayPress":True}
    b.state=state
    show("settings")
    assert d.displayed==(9,11) and "advance" in {i[0] for i in d.items}
    state.update(cue="MANUAL",routeStep=3,mayPress=False,revision=12)
    assert not b.advance(d.displayed)
    show("decision")
    assert not d.displayed and "advance" not in {i[0] for i in d.items}
    state.update(cue="WRONG",routeStep=1)
    show("wrong")
    goal="我要打开小票分账"
    b.state={"phase":"screen","front":False,"revision":14,"goal":goal,"optical":True,"frame":fixture.GEOMETRY}
    show("screen")
    assert "take" in {i[0] for i in d.items}
    d.camera=Camera()
    d.page="take";d.screen_goal=goal;d.portrait=True
    d.rev=14;d.calibration=fixture.GEOMETRY
    show("align")
    t=time.monotonic();d.click("freeze")
    assert d.page=="confirm",d.note
    print("Rectify and local sample ms",round(1000*(time.monotonic()-t)))
    show("rectified")
    d.click("send")
    assert d.page=="waiting"
    deadline=time.monotonic()+21
    while d.page=="waiting" and time.monotonic()<deadline:
        d.render(im)
        time.sleep(.09)
    show("optical-point")
    print("Optical result",d.page,d.cue,d.focus,d.step_no)
    assert d.focus and d.page=="point" and b.command and b.command["op"]=="step"
    assert d.step_no==1
    x,y=optics.normalize(d.focus)
    print("Model" if use_model else "Fixture","normalized coordinate",x,y)
    assert 46<=x<491 and 501<=y<636, "Position fell outside the bill tile"
    b.command=None;b.ready_point=(d.rev,d.generation)
    changed=fixture.SCREEN.copy()
    changed[910:1190,36:395]=14
    d.camera.source=changed;d.click("mark")
    assert not d.marked and not b.command
    show("moved")
    d.camera.source=fixture.SCREEN;d.camera.pos=2
    d.click("mark")
    assert d.marked and b.command and b.command["op"]=="mark",d.note
    assert (x,y)==(b.command["x"],b.command["y"])
    b.command=None;d.click("retake")
    d.click("freeze");assert d.page=="hold",(d.page,d.note)
    show("hold")
    assert b.command["cue"]=="hold";b.command=None
    d.click("send");assert d.page=="hold"
    if not use_model:
        assert d.client.calls==1
    d.click("manual");assert d.page=="confirm"
    d.click("retake");d.click("crop");d.click("freeze");assert d.page=="confirm",d.note
    assert d.frozen.width()==480 and d.frozen.height()==660
    show("crop")
    b.state["revision"]+=1;d.render(im);assert d.page=="desk"
    assert d.frozen is None and d.previous is None
    print("PASS optical desk, changed screen refusal, repeat prevention and crop")
    # Local coaching never asks for a model, even when the send handler is called.
    d.client=Vision()
    b.state.update(phase="screen",front=False,goal="",localOnly=True,optical=True,revision=80)
    d.until=0
    show("coach-start")
    d.camera=Camera()
    d.page="take";d.portrait=d.local_only=True;d.rev=80;d.calibration=fixture.GEOMETRY
    d.click("freeze")
    assert d.page=="teach" and d.touch_rect is None,d.note
    show("coach-select")
    assert "send" not in {i[0] for i in d.items}
    d.click("send");d.click("crop")
    assert d.page=="teach" and d.calibration
    d.press(13,180)
    assert not b.command and not d.focus
    r=d.touch_rect
    tx,ty=optics.map_position(("manual",134,275),r)
    d.press(tx,ty)
    assert d.page=="point" and d.cue=="manual" and d.step_no==1
    assert b.command["cue"]=="manual" and not b.command["label"]
    xy=optics.normalize(d.focus)
    assert abs(xy[0]-210)<=4 and abs(xy[1]-574)<=4
    b.command=None;b.ready_point=(d.rev,d.generation)
    d.press(tx+7,ty+5)
    assert not b.ready_point and b.command["cue"]=="manual" and d.step_no==1
    b.command=None;b.ready_point=(d.rev,d.generation)
    show("coach-correct")
    assert d.zoom is not None
    zoom,crop,size=d.zoom
    before=optics.normalize(d.focus)
    d.press(zoom[0]+zoom[2]//2-56,zoom[1]+zoom[3]//2)
    after=optics.normalize(d.focus)
    assert 65<before[0]-after[0]<98 and abs(after[1]-before[1])<6
    assert d.step_no==1 and not b.ready_point and b.command["cue"]=="manual"
    b.command=None;b.ready_point=(d.rev,d.generation)
    show("coach-zoom")
    d.camera.source=changed;d.click("mark")
    assert not d.marked and not b.command
    d.camera.source=fixture.SCREEN;d.click("mark")
    assert d.marked and b.command["op"]=="mark"
    print("Local manual xy",b.command["x"],b.command["y"])
    assert d.client.calls==0
    b.command=None;d.click("retake");d.click("freeze")
    assert d.page=="teach" and not b.command and not d.focus
    b.state.update(front=True,revision=81)
    d.render(im)
    assert d.frozen is None and d.camera is None and not d.local_only
    assert d.client.calls==0
    print("PASS manual teaching, correction, page drift, stale pointer and zero model calls")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--model",action="store_true")
    run(parser.parse_args().model)
