"""Generate the launcher glyph and a non-personal sample for the camera."""
from pathlib import Path
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
icon = np.zeros((384, 384, 3), dtype=np.uint8)
icon[:] = (50, 58, 22)
ink = (175, 249, 220)
def seg(verts):
    cv2.polylines(icon, [np.int32(verts)], False, ink, 24, cv2.LINE_AA)
def arc(a, b, c):
    return [np.array(a)*(1-t)**2+np.array(b)*2*t*(1-t)+np.array(c)*t*t for t in np.linspace(0, 1, 80)]
seg(arc((84, 156), (192, 20), (300, 156))+[(192, 286), (84, 156)])
seg(arc((84, 156), (140, 120), (192, 156))+arc((192, 156), (244, 120), (300, 156)))
seg([(192, 156), (192, 284)])
cv2.circle(icon, (192, 282), 33, (94, 146, 255), -1, cv2.LINE_AA)
(ROOT/'apps/divelive/icon.png').write_bytes(cv2.imencode(".png", cv2.resize(icon, (128, 128), interpolation=cv2.INTER_AREA))[1].tobytes())

im = np.full((480, 640, 3), 249, dtype=np.uint8)
def text(s,x,y,scale=.8,weight=2):
    cv2.putText(im, s, (x,y), cv2.FONT_HERSHEY_DUPLEX, scale, (25,35,31), weight, cv2.LINE_AA)
text("PINE CAFE    /    TEST RECEIPT", 55, 56, .92)
text("Table 08                       CNY", 55, 108, .73, 1)
for y in (128, 265, 382):
    cv2.line(im, (55,y), (581,y), (55,68,51), 2)
for y, name, amt in [(166, "Dinner", "246.00"), (205,"Tea", "42.00"), (244,"Discount","-20.00")]:
    text(name,55,y,.80,1)
    text(amt,430,y,.8,1)
text("TOTAL PAID",55,333,1.17)
text("268.00",385,333,1.38,3)
text("SIMULATED     /     NO TRANSACTION",55,432,.69,1)
(ROOT/'mobile/test-receipt.jpg').write_bytes(cv2.imencode(".jpg",im)[1].tobytes())
