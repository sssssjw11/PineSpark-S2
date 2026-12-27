"""Verify a QR from a real board's installation view and compare the LAN payload.
No QR image, URL or credentials are written to a log or a file.
"""
import argparse
import base64
import hashlib
import ipaddress
import re
import subprocess
from pathlib import Path
import urllib.request
import urllib.error
from urllib.parse import urlparse
import cv2
import numpy as np

CODE=b"""
import sys,base64,cv2,select
from maix import image
from main import Desk
from pinecore.config import load_config
from pinecore.ui import load_board_font
cfg=load_config()
load_board_font(path=cfg.font_path,size=20)
d=Desk(cfg)
try:
    d.click('install')
    assert d.page=='install'
    im=image.Image(640,480,image.Format.FMT_RGB888)
    d.render(im)
    ok,encoded=cv2.imencode('.png',image.image2cv(im))
    assert ok
    print('PD-PREVIEW '+base64.b64encode(encoded).decode('ascii'),flush=True)
    select.select([sys.stdin],[],[],15)
finally:
    d.leave_camera()
print('PD-CLOSED',flush=True)
"""


def run(args):
    ip=str(ipaddress.IPv4Address(args.remote.split('@')[-1]))
    assert re.fullmatch(r'[A-Za-z0-9_]+@[0-9.]+',args.remote)
    expected=(Path(__file__).resolve().parents[2]/'apps/divelive/PineDive-Live.apk').read_bytes()
    cmd=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=6',
         '-o','ServerAliveInterval=3','-o','ServerAliveCountMax=2',
         '-b',str(ipaddress.IPv4Address(args.lan)),'-i',args.key,args.remote,
         "cd /maixapp/apps/pinespark_live && python3 -u -c 'import sys;exec(sys.stdin.buffer.read(%d))'"%len(CODE)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as p:
        try:
            p.stdin.write(CODE);p.stdin.flush()
            for line in p.stdout:
                if line.startswith(b'PD-PREVIEW '):
                    pic=cv2.imdecode(np.frombuffer(base64.b64decode(line.split()[1]),np.uint8),1)
                    break
            else:raise RuntimeError("Board did not return a preview")
            url,_,_=cv2.QRCodeDetector().detectAndDecode(pic)
            remote=urlparse(url)
            if (remote.scheme!='http' or remote.hostname!=ip or remote.port is None
                    or remote.port<1024 or not re.fullmatch('/[A-Za-z0-9_-]{24}/PineDive-Live[.]apk',remote.path)
                    or remote.username or remote.query or remote.fragment):
                raise RuntimeError('Could not read a valid download QR on this board')
            class DirectOnly(urllib.request.HTTPRedirectHandler):
                def redirect_request(self,*a,**kw):return None
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),DirectOnly())
            try:
                with opener.open(url,timeout=5) as response:
                    assert response.status==200
                    assert response.headers['Content-Type']=='application/vnd.android.package-archive'
                    content=response.read(len(expected)+1)
                    assert content==expected
            except (OSError,urllib.error.URLError) as exc:
                raise RuntimeError("Could not fetch installation package on LAN") from None
            print("Rendered QR decoded, APK bytes match",len(content),hashlib.sha256(content).hexdigest())
        finally:
            p.stdin.close()
            p.wait(12)
        assert p.returncode==0
        try:
            with opener.open(url,timeout=2):
                raise AssertionError("Download remains open")
        except (OSError,urllib.error.URLError):
            print("Download closed after exit")


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    for name in ('--lan','--remote','--key'):
        ap.add_argument(name,required=True)
    run(ap.parse_args())
