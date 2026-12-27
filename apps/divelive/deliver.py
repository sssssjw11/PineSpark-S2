"""User-triggered single-file handoff on the local Wi-Fi. No directory access."""
import hashlib
import ipaddress
import re
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def wlan():
    out = subprocess.check_output(["ip", "-o", "-4", "addr", "show", "dev", "wlan0"],
                                  timeout=1, stderr=subprocess.DEVNULL).decode()
    match = re.search(r"inet\s+([0-9.]+)/", out)
    if not match:
        raise OSError("Wi-Fi 未连接")
    host = ipaddress.IPv4Address(match[1])
    if not any(host in ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise OSError("需要私有 Wi-Fi")
    return str(host)


def matrix(url):
    import cv2
    import numpy as np
    bits = cv2.QRCodeEncoder_create().encode(url)
    bits = np.pad(bits, 4, constant_values=255)
    scale = 336 // bits.shape[0]
    view = np.repeat(np.repeat(bits, scale, axis=0), scale, axis=1)
    return cv2.cvtColor(view,cv2.COLOR_GRAY2BGR)


class Delivery:
    def __init__(self, host=None):
        self.blob = (Path(__file__).parent/"PineDive-Live.apk").read_bytes()
        if not self.blob.startswith(b"PK") or len(self.blob)>4_000_000:
            raise ValueError("APK 文件错误")
        self.digest = hashlib.sha256(self.blob).hexdigest()[:12].upper()
        self.deadline = time.monotonic()+120
        self.sent=False
        path = "/"+secrets.token_urlsafe(18)+"/PineDive-Live.apk"
        gate = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(3)

            def do_HEAD(self):
                self.serve(False)

            def do_GET(self):
                self.serve(True)

            def serve(self, download):
                if self.path != path or time.monotonic() >= gate.deadline:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Cache-Control","no-store")
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Content-Type","application/vnd.android.package-archive")
                self.send_header("Content-Disposition",'attachment; filename="PineDive-Live.apk"')
                self.send_header("Content-Length",str(len(gate.blob)))
                self.end_headers()
                if download:
                    self.wfile.write(gate.blob)
                    gate.sent=True

        self.server=ThreadingHTTPServer((host or wlan(),0),Handler)
        ip,port=self.server.server_address
        self.url=f"http://{ip}:{port}{path}"
        self.worker=threading.Thread(target=self.server.serve_forever,args=(.12,),daemon=True)
        self.worker.start()

    def close(self):
        self.deadline=0
        self.server.shutdown()
        self.server.server_close()
