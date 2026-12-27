"""Check a real board against a desktop JVM running the app's Link class.
Only the test QR and bundled receipt are used. Never opens the camera or a phone.
"""
import argparse
import base64
import subprocess
from test_link import Endpoint, HOME

PROBE = """
import base64,cv2,numpy as np,sys,time
from maix import image
from wire import Pipe,parse
from reader import draft_from_photo
from pinecore.config import load_config
from pinecore.map_client import MapClient
from main import Desk
from pinecore.ui import load_board_font
cfg=load_config()
load_board_font(path=cfg.font_path,size=20)
raw = cv2.imdecode(np.frombuffer(base64.b64decode(QR),dtype=np.uint8),1)
square = image.cv2image(raw)
canvas = image.Image(640,480,image.Format.FMT_RGB888)
canvas.draw_rect(0,0,640,480,color=image.COLOR_WHITE,thickness=-1)
canvas.draw_image((640-square.width())//2,(480-square.height())//2,square)
detected=canvas.find_qrcodes()
print('Maix QR count',len(detected))
assert detected, 'Cannot decode the Java test QR on the board'
dst = parse(detected[0].payload())
p = Pipe(dst)
try:
    assert p.exchange({'op':'poll'})['phase']=='idle'
    print('TLS and initial poll passed')
    if USE_MODEL:
        bill=draft_from_photo(MapClient(cfg),base64.b64decode(RECEIPT),'bill',3)
        assert bill=='268.00元3人平摊', 'Check model result'
        print('Test receipt parsed')
    else: bill='268.00元3人平摊'
    assert p.exchange({'op':'suggest','draft':bill,'revision':42})['phase']=='review'
    assert p.exchange({'op':'pause'})['phase']=='paused'
    assert p.exchange({'op':'stop'})['phase']=='stopped'
    print('Draft, pause and stop acknowledged')
finally: p.close()
d=Desk(cfg)
d.was_connected=d.bridge.connected=True
d.bridge.state={'phase':'screen','front':False,'revision':3,'goal':'我想扫描手机配对码'}
d.screen_goal=d.bridge.state['goal']
d.rev=3
d.frozen=image.load('/tmp/pd_live_0091/pair.png')
d.page='confirm'
d.render(canvas)
if USE_MODEL:
    d.click('send')
    deadline=time.monotonic()+24
    while d.page=='waiting' and time.monotonic()<deadline:
        d.render(canvas)
        time.sleep(.08)
    assert d.page=='point' and d.focus
    label,x,y=d.focus
    print("Model selected",label,x,y)
    assert 232<=x<620 and 350<=y<428
    d.render(canvas)
    canvas.save('/tmp/pd_live_0091/point.png')
    print('Live model overlay hit button')
print('Photo preview rendered')
"""

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--lan",required=True)
    parser.add_argument("--remote",required=True)
    parser.add_argument("--key",required=True)
    parser.add_argument("--model",action="store_true")
    args=parser.parse_args()
    with Endpoint(args.lan) as qr:
        receipt=base64.b64encode((HOME/"test-receipt.jpg").read_bytes()).decode()
        source=f"QR={qr!r}\nUSE_MODEL={args.model!r}\nRECEIPT={receipt!r}\n"+PROBE
        cmd=["ssh","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=6",
             "-b",args.lan,"-i",args.key,args.remote,
             "cd /maixapp/apps/pinespark_live && python3 main.py --check-dir /tmp/pd_live_0091 && python3 -"]
        subprocess.run(cmd,input=source.encode("utf-8"),check=True,timeout=40)

if __name__=="__main__":
    main()
