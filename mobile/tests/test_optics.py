"""Rendered Android overlays passed through synthetic camera projections.
No captured personal screen. Only the app's synthetic Android test views are used.
"""
import json
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

HOME=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(HOME.parent/"apps/divelive"))
import optics

GEOMETRY=json.loads((HOME/"checks/geometry.json").read_text(encoding="utf-8"))
SCREEN=cv2.imdecode(np.frombuffer((HOME/"checks/android-anchors.png").read_bytes(),np.uint8),1)
POSITIONS=(
    ((437,50),(842,50),(842,909),(437,909)),
    ((436,79),(789,45),(865,893),(464,903)),
    ((411,55),(818,97),(786,887),(422,911)),
    ((471,90),(825,100),(791,875),(449,854)),
    ((428,153),(752,80),(873,799),(540,884)),
    ((431,28),(849,72),(828,910),(440,872)),
)


def scene(source=SCREEN,pos=0,blur=.4,light=0):
    h,w=source.shape[:2]
    corners=np.float32([[0,0],[w,0],[w,h],[0,h]])
    dest=np.float32(POSITIONS[pos] if isinstance(pos,int) else pos)
    matrix=cv2.getPerspectiveTransform(corners,dest)
    result=cv2.warpPerspective(source,matrix,(1280,960),borderValue=(77,63,45))
    if blur:
        result=cv2.GaussianBlur(result,(5,5),blur)
    if light:
        result=cv2.convertScaleAbs(result,alpha=.93,beta=light)
    return result


def corrected(pos=0,**kwargs):
    return optics.rectify(scene(pos=pos,**kwargs),GEOMETRY)


class Markers(unittest.TestCase):
    def test_slanted(self):
        for i in range(len(POSITIONS)):
            with self.subTest(i=i):
                result=corrected(i,blur=.65,light=13)
                rh,rw=result.shape[:2]
                self.assertEqual((rw%2,rh%2),(0,0))
                self.assertTrue(abs(rw/rh-GEOMETRY['w']/GEOMETRY['h'])<.002)
                original=cv2.resize(SCREEN,(rw,rh),interpolation=cv2.INTER_AREA)
                # The target inside a real Android tile must line up within a few pixels.
                x,y=round(.18*rw),round(.60*rh)
                patch=original[y-34:y+29,x-45:x+45]
                match=cv2.matchTemplate(result,patch,cv2.TM_CCOEFF_NORMED)
                _,strength,_,(left,top)=cv2.minMaxLoc(match)
                self.assertGreater(strength,.82)
                self.assertLess(abs(left+45-x),4)
                self.assertLess(abs(top+34-y),4)
                for j in range(4):
                    a,b=GEOMETRY['p'][2*j:2*j+2]
                    self.assertEqual(tuple(result[round(b*rh/1704),round(a*rw/786)]),(245,245,245))
    def test_occluded(self):
        broken=SCREEN.copy();broken[:200,:150]=175
        with self.assertRaises(optics.NoLock):optics.rectify(scene(broken),GEOMETRY)
        with self.assertRaises(optics.NoLock):optics.rectify(scene(),dict(GEOMETRY,side=119))
        with self.assertRaises(optics.NoLock):optics.rectify(np.zeros((960,1280,3),np.uint8),GEOMETRY)
        with self.assertRaises(optics.NoLock):optics.geometry(dict(GEOMETRY,p=[3,1,2,False]))
    def test_page_motion(self):
        a=optics.snapshot(corrected(0))
        b=optics.snapshot(corrected(1,light=9))
        self.assertTrue(optics.same_page(a,b,strict=True,location=(180,600)))
        changed=SCREEN.copy()
        changed[900:1200,50:350]=30
        c=optics.snapshot(corrected(1,source=changed))
        self.assertFalse(optics.same_page(a,c,strict=True,location=(180,600)))
        self.assertFalse(optics.same_page(a,c))
        d=np.full_like(a,216)
        self.assertFalse(optics.same_page(d,d,strict=True))
    def test_probe_markers(self):
        full = scene(pos=0)
        count, ids = optics.probe_markers(full)
        self.assertEqual((count, ids), (4, (6, 17, 32, 44)))
        broken = SCREEN.copy()
        broken[:200, :150] = 175
        cnt_b, ids_b = optics.probe_markers(scene(broken))
        self.assertEqual((cnt_b, ids_b), (3, (17, 32, 44)))
        self.assertEqual(optics.probe_markers(np.zeros((960, 1280, 3), np.uint8)), (0, ()))
        # 拼接真实左上角标记（POSITIONS[0] 左上角位于 x=437..500, y=50..140 附近）到左侧空白区，必须返回 -1
        dup = full.copy()
        dup[300:480, 60:240] = full[40:220, 410:590]
        self.assertEqual(optics.probe_markers(dup), (-1, ()))

    def test_layout(self):
        self.assertEqual((0,0,640,480),optics.layout(1280,960,0,0,640,480))
        self.assertEqual((10,70),optics.map_position(("a",0,0),(10,70,200,400)))
        self.assertEqual((209,469),optics.map_position(("a",639,479),(10,70,200,400)))
        self.assertEqual((1000,1000),optics.normalize(("a",639,479)))


if __name__=="__main__":
    unittest.main()
