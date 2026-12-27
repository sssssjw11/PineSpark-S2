import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(HOME.parent/"apps/divelive"))
import reader
import wire
import deliver


class Vision:
    def __init__(self, result):
        self.result=result

    def chat_vision(self, jpeg, prompt, **kwargs):
        return self.result


class LinkTest(unittest.TestCase):
    def test_delivery(self):
        gate=deliver.Delivery("127.0.0.1")
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            import cv2
            url,_,_=cv2.QRCodeDetector().detectAndDecode(deliver.matrix(gate.url))
            self.assertEqual(gate.url,url)
            with self.assertRaises(urllib.error.HTTPError) as error:
                opener.open(url.replace("/PineDive-Live.apk","/other"),timeout=2)
            self.assertEqual(error.exception.code,404)
            error.exception.close()
            with opener.open(url,timeout=2) as r:
                self.assertEqual(r.read(),(HOME.parent/"apps/divelive/PineDive-Live.apk").read_bytes())
            gate.deadline=0
            with self.assertRaises(urllib.error.HTTPError) as expired:
                opener.open(url,timeout=2)
            expired.exception.close()
        finally:gate.close()
        with self.assertRaises(urllib.error.URLError):opener.open(url,timeout=1)

    def test_sample(self):
        self.assertEqual(reader.validate('{"amount":"268.00"}',"bill",3),"268.00元3人平摊")
        self.assertEqual(reader.validate('{"seconds":480}',"timer",3),"计时480秒")
        self.assertEqual(reader.validate('{"start":"2027-01-22 18:00","title":"活动"}',"event",3),
                         "日程 2027-01-22 18:00 活动")

    def test_reject(self):
        for text in ('{}','true','null','{"amount":-1}','{"amount":"1.001"}','{"amount":5,"extra":"other"}',
                     '{"amount":"1x"}','hello','{"seconds":true}','{"seconds":86401}',
                     '{"start":"2027-02-29 05:10","title":"活动"}'):
            for mode in ("bill","timer","event"):
                with self.assertRaises(ValueError):reader.validate(text,mode,3)

    def test_cursor(self):
        def find(text):
            return reader.locate(Vision(text),b"fixture","找设置")
        self.assertEqual(find('{"label":"设置","x":500,"y":500}'),("设置",320,240))
        for bad in ('{}','{"label":"支付","x":500,"y":500}','{"label":"设置","x":-1,"y":200}',
                    '{"label":"设置","x":false,"y":200}','{"label":"设置","x":12,"y":1001}'):
            with self.assertRaises(ValueError):find(bad)

    def test_qr_format(self):
        q="PD1|192.168.1.4|45177|"+"A"*43+"|"+"X"*32
        self.assertEqual(wire.parse(q).port,45177)
        self.assertNotIn("XXX",repr(wire.parse(q)))
        for bad in (q.replace("192.168.1.4","8.8.8.8"),q.replace("45177","1"),q[:-1],"hello",q+"|extra"):
            with self.assertRaises(ValueError):wire.parse(bad)

    def test_stale(self):
        b=wire.Bridge()
        b.connected=True
        b.state={"busy":False,"front":True,"revision":6}
        self.assertFalse(b.recognize(None,b"","bill",3,1))
        self.assertIsNone(b.command)

    def test_stop_invalidates_recognition(self):
        started,go,done=threading.Event(),threading.Event(),threading.Event()
        class Slow:
            def chat_vision(self,*a,**kwargs):
                started.set()
                go.wait(2)
                done.set()
                return '{"amount":"268.00"}'
        b=wire.Bridge()
        b.connected=True
        b.state={"busy":False,"front":True,"revision":6}
        self.assertTrue(b.recognize(Slow(),b"","bill",3,6))
        self.assertTrue(started.wait(2))
        b.stop()
        go.set()
        self.assertTrue(done.wait(2))
        time.sleep(.06)
        self.assertEqual(b.command,{"op":"stop"})
        self.assertFalse(b.job)

    def test_java_tls(self):
        with Endpoint("127.0.0.1") as png:
            import numpy as np
            import cv2
            im=cv2.imdecode(np.frombuffer(base64.b64decode(png),dtype=np.uint8),1)
            qr,_,_=cv2.QRCodeDetector().detectAndDecode(im)
            self.assertTrue(qr.startswith("PD1|"))
            dst=wire.parse(qr.replace("|127.0.0.1|","|192.168.1.3|"))._replace(host="127.0.0.1")
            with self.assertRaises(wire.ssl.SSLError):
                wire.Pipe(dst._replace(pin=bytes(32)))
            with self.assertRaises(OSError):
                wire.Pipe(dst._replace(ticket="bad"))
            p=wire.Pipe(dst)
            try:
                self.assertEqual(p.exchange({"op":"poll"})["phase"],"idle")
                self.assertEqual(p.exchange({"op":"suggest","revision":42,"draft":"268.00元3人平摊"})["phase"],"review")
                self.assertEqual(p.exchange({"op":"pause"})["phase"],"paused")
                self.assertEqual(p.exchange({"op":"stop"})["phase"],"stopped")
            finally:p.close()


class Endpoint:
    """One disposable JVM endpoint. No Android UI, no AndroidKeyStore or personal data."""
    def __init__(self,address):
        self.ip=address

    def __enter__(self):
        self.temp=tempfile.TemporaryDirectory(dir=HOME/"build")
        key=Path(self.temp.name)/"test.p12"
        subprocess.run(["keytool","-genkeypair","-storetype","PKCS12","-keystore",str(key),
                        "-storepass","pdtest","-alias","pine","-keyalg","RSA","-keysize","2048",
                        "-validity","1","-dname","CN=Test"],check=True,capture_output=True)
        cp=os.pathsep.join(str(HOME/p) for p in ("build/qa","vendor/qrcodegen-1.8.0.jar"))
        self.p=subprocess.Popen(["java","-Xmx128m","-Dfile.encoding=UTF-8","-cp",cp,"io.pine.dive.Check",
                                     str(key),self.ip],stdout=subprocess.PIPE)
        png=self.p.stdout.readline().strip()
        if not png:
            self.__exit__()
            raise RuntimeError("fixture server did not start")
        return png

    def __exit__(self,*args):
        self.p.terminate()
        self.p.wait(5)
        self.p.stdout.close()
        self.temp.cleanup()
