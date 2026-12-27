"""Local optical alignment. Only the confirmed, rectified photograph can go to the model.

All coordinates on the wire are positions on the entire phone from 0 to 1000. The
four live, non-touchable reference marks are laid out by Android, not inferred from
an assumed aspect ratio. Never create a phone pointer from a manual crop.
"""
import math
from typing import NamedTuple

IDS = (6, 17, 32, 44)
# Manual mode is visible in the preview and cuts out most of a landscape background.
PORTRAIT = (200, 60, 240, 330)


class NoLock(ValueError):
    """Unable to verify the current Android frame without disclosing the scene."""


class Capture(NamedTuple):
    frame: object
    signature: object
    optical: bool
    portrait: bool


def geometry(frame):
    if not isinstance(frame,dict):
        raise NoLock("先切到手机目标应用，等待标记")
    width,height,side=frame.get("w"),frame.get("h"),frame.get("side")
    points=frame.get("p")
    if (not all(type(n) is int for n in (width,height,side)) or
            not 240<=width<=4320 or not width<height<=8600 or
            not .28<=width/height<1 or not .05<=side/width<=.18 or
            not isinstance(points,list) or len(points)!=8 or
            not all(type(n) is int for n in points)):
        raise NoLock("手机画幅无效，请重新开始")
    for i in range(4):
        x,y=points[2*i:2*i+2]
        from_left=x if i in (0,3) else width-x
        from_top=y if i<2 else height-y
        if not (side*.42<=from_left<=width*.2 and side*.42<=from_top<=height*.24):
            raise NoLock("标记偏移，请重新开始")
    return width,height,side,points


def probe_markers(scene):
    """Lightweight live preview pre-check for the four ArUco corner markers.

    Returns (count, matched_ids_tuple). Returns (-1, ()) if duplicate IDs appear.
    """
    import cv2
    if scene is None or scene.size == 0:
        return 0, ()
    h, w = scene.shape[:2]
    gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY) if scene.ndim == 3 else scene
    if w > 640:
        scale = 640.0 / w
        gray = cv2.resize(gray, (640, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    params = cv2.aruco.DetectorParameters()
    params.minMarkerPerimeterRate = 0.025
    params.maxMarkerPerimeterRate = 0.65
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_NONE
    detector = cv2.aruco.ArucoDetector(dictionary, params)
    _corners, numbers, _ = detector.detectMarkers(gray)
    if numbers is None:
        return 0, ()
    seen = set()
    for number in numbers.flatten():
        val = int(number)
        if val not in IDS:
            continue
        if val in seen:
            return -1, ()
        seen.add(val)
    ordered = tuple(i for i in IDS if i in seen)
    return len(ordered), ordered


def rectify(scene, frame):
    """Correct perspective and mask every reference patch. No guess if incomplete."""
    import cv2
    import numpy as np
    w,h,side,points=geometry(frame)
    sy,sx=scene.shape[:2]
    if sx<250 or sy<300 or max(sx,sy)>4100:
        raise NoLock("画面分辨率不足")
    gray=cv2.cvtColor(scene,cv2.COLOR_BGR2GRAY)
    ids=cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    params=cv2.aruco.DetectorParameters()
    params.minMarkerPerimeterRate=.025
    params.maxMarkerPerimeterRate=.65
    params.cornerRefinementMethod=cv2.aruco.CORNER_REFINE_SUBPIX
    params.cornerRefinementWinSize=2
    detector=cv2.aruco.ArucoDetector(ids,params)
    corners,numbers,_=detector.detectMarkers(gray)
    found={}
    if numbers is not None:
        for polygon,number in zip(corners,numbers.flatten()):
            if number not in IDS:
                continue
            if number in found:
                raise NoLock("多个相同标记，请只拍一台手机")
            found[number]=polygon.reshape(4,2)
    if len(found)!=4:
        raise NoLock("只认出 %d/4 个标记，靠近并对焦" % len(found))
    target=np.array(points,dtype=np.float32).reshape(4,2)
    src=np.stack([found[i] for i in IDS])
    centers=src.mean(axis=1)
    # Screen shape and each marker's orientation have to agree on the same transform.
    if (not cv2.isContourConvex(centers) or cv2.contourArea(centers,oriented=True)<sx*sy*.048):
        raise NoLock("标记过小或顺序异常，请正对手机")
    dist=np.linalg.norm(np.roll(centers,-1,0)-centers,axis=1)
    if min(dist)<120 or not .54<dist[0]/dist[2]<1.85 or not .54<dist[1]/dist[3]<1.85:
        raise NoLock("请正对手机，别太斜")
    transform=cv2.getPerspectiveTransform(centers,target)
    corrected=cv2.perspectiveTransform(src.reshape(1,-1,2),transform).reshape(4,4,2)
    offsets=np.float32([[-1,-1],[1,-1],[1,1],[-1,1]])*(side*3/8)
    deviation=np.linalg.norm(corrected-target[:,None,:]-offsets[None,:,:],axis=2)
    if not np.all(np.isfinite(deviation)) or deviation.max()>side*.17:
        raise NoLock("标记和手机画幅不一致，请重拍")
    # Never expand an incomplete phone into a field that could include its surroundings.
    bounds=np.float32([[0,0],[w,0],[w,h],[0,h]])
    projected=cv2.perspectiveTransform(bounds[None,:,:],cv2.getPerspectiveTransform(target,centers))[0]
    if (not np.all(np.isfinite(projected)) or not cv2.isContourConvex(projected) or
            np.any(projected<0) or np.any(projected>np.array([sx,sy]))):
        raise NoLock("请把手机四个角都拍进去")
    # Fixed output makes the model coordinates independent of camera resolution.
    # Maix's JPEG conversion uses YUV420 and requires both dimensions to be even.
    out_h=min(h,1056)//2*2
    out_w=2*round(out_h*w/h/2)
    matrix=np.diag([out_w/w,out_h/h,1.])@transform
    result=cv2.warpPerspective(scene,matrix,(out_w,out_h),flags=cv2.INTER_LINEAR)
    for x,y in target:
        a,b=int(x*out_w/w),int(y*out_h/h)
        d=math.ceil(.57*side*out_h/h)
        cv2.rectangle(result,(a-d,b-d),(a+d,b+d),(245,245,245),-1)
    # Hide the status and navigation edges without shifting the coordinate system.
    margin=max(3,round(out_h*.023))
    result[:margin]=245
    result[-margin:]=245
    result[:,:3]=245
    result[:,-3:]=245
    return result


def snapshot(color):
    """A small transient luminance image for the in-memory same-page check."""
    import cv2
    gray=cv2.cvtColor(color,cv2.COLOR_BGR2GRAY)
    small=cv2.resize(gray,(104,176),interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(small,(3,3),.65)


def same_page(a,b,strict=False,location=None):
    """Reject moves, edits or missing references. Deliberately prefer asking again."""
    import numpy as np
    if a is None or b is None or a.shape!=b.shape:
        return False
    # A small correction tolerates auto-exposure, not replacement by a different page.
    diff=b.astype(np.int16)-a.astype(np.int16)
    delta=float(np.median(diff))
    if abs(delta)>(14 if strict else 24):
        return False
    d=np.abs(diff-delta)
    if strict:
        if a.std()<9 or d.mean()>5.4 or np.mean(d>28)>.041:
            return False
        if location is not None:
            x,y=location
            cx=int(x*(a.shape[1]-1)/1000)
            cy=int(y*(a.shape[0]-1)/1000)
            near=d[max(0,cy-11):cy+12,max(0,cx-17):cx+18]
            if not near.size or near.mean()>7 or np.mean(near>27)>.07:
                return False
        return True
    return d.mean()<=7.3 and np.mean(d>32)<=.065


def cut(frame, screen=False, calibration=None, portrait=False):
    """Return the actual single frame used both in preview and in the later upload."""
    from maix import image
    if not screen:
        return Capture(frame.copy(),None,False,False)
    if calibration:
        bgr=rectify(image.image2cv(frame),calibration)
        return Capture(image.cv2image(bgr,copy=True),snapshot(bgr),True,True)
    if portrait:
        x,y,w,h=PORTRAIT
        sx,sy=frame.width()/640,frame.height()/480
        crop=frame.crop(round(x*sx),round(y*sy),round(w*sx),round(h*sy))
    else:
        crop=frame.copy()
    return Capture(crop,snapshot(image.image2cv(crop)),False,portrait)


def layout(width,height,x,y,area_w,area_h):
    """Preserve aspect when placing a full photo, a portrait or a rectified phone."""
    scale=min(area_w/width,area_h/height)
    w,h=max(1,round(width*scale)),max(1,round(height*scale))
    return x+(area_w-w)//2,y+(area_h-h)//2,w,h


def map_position(point,rect):
    _,px,py=point
    x,y,w,h=rect
    return x+round(px*(w-1)/639),y+round(py*(h-1)/479)


def detail_crop(width,height,point):
    """An in-frame crop for refining one point, at about 3× the fitted view."""
    cx,cy=map_position(point,(0,0,width,height))
    w=min(width,max(64,round(width*.40)))//2*2
    h=min(height,max(24,round(w/2.9)))//2*2
    left=min(max(0,cx-w//2),width-w)//2*2
    top=min(max(0,cy-h//2),height-h)//2*2
    return left,top,w,h


def in_detail(x,y,zoom):
    """Map a touch in the visible enlarged crop back to the complete phone."""
    display,crop,size=zoom
    left,top,w,h=display
    if not (left<=x<left+w and top<=y<top+h) or min(w,h)<2:
        return None
    a,b,c,d=crop
    px=a+(x-left)*(c-1)/(w-1)
    py=b+(y-top)*(d-1)/(h-1)
    return select_position(px,py,(0,0,size[0],size[1]))


def select_position(x,y,rect):
    """Invert exactly the letterboxed rect used for drawing an aligned portrait."""
    x0,y0,w,h=rect
    if w<2 or h<2 or not (x0<=x<x0+w and y0<=y<y0+h):
        return None
    p=("手动指点",round((x-x0)*639/(w-1)),round((y-y0)*479/(h-1)))
    nx,ny=normalize(p)
    if not 25<=nx<=975 or not 35<=ny<=950:
        return None
    return p


def normalize(point):
    return round(point[1]*1000/639),round(point[2]*1000/479)


def find_dot(scene,frame):
    """Return the center of one orange reference, in local rectified space only."""
    import cv2
    import numpy as np
    screen=rectify(scene,frame)
    h,w=screen.shape[:2]
    hsv=cv2.cvtColor(screen,cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(hsv,(1,93,98),(27,255,255))
    kernel=np.ones((3,3),np.uint8)
    mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,kernel)
    mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,kernel)
    blobs,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    matches=[]
    for contour in blobs:
        area=cv2.contourArea(contour)
        if not .004*w*w<area<.017*w*w:
            continue
        perimeter=cv2.arcLength(contour,True)
        if 4*math.pi*area/(perimeter*perimeter)<.74:
            continue
        moments=cv2.moments(contour)
        x,y=moments["m10"]/area,moments["m01"]/area
        if w*.09<x<w*.91 and h*.30<y<h*.69:
            matches.append((round(x*1000/w),round(y*1000/h)))
    if len(matches)!=1:
        raise NoLock("没认准橙点，避开反光再试")
    return matches[0]
