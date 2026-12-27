"""Single-client QR-pinned TLS link. The QR and keys stay in memory."""
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from typing import NamedTuple

if __package__:
    from .reader import draft_from_photo
else:
    from reader import draft_from_photo

LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
STATES = {"idle", "editing", "review", "handoff", "hint", "running", "paused", "screen", "route",
          "opening", "done", "stopped", "capture", "understand", "calibrate"}


class Destination(NamedTuple):
    host: str
    port: int
    pin: bytes
    ticket: str

    def __repr__(self):
        return "Destination(<one-time>)"


def parse(qr):
    if not isinstance(qr, str) or len(qr) > 140:
        raise ValueError("配对码格式错误")
    parts = qr.split("|")
    if len(parts) != 5 or parts[0] != "PD1":
        raise ValueError("请扫松手的配对码")
    _, host, port, pin, code = parts
    if not any(ipaddress.IPv4Address(host) in network for network in LAN):
        raise ValueError("仅支持私有局域网")
    if not re.fullmatch(r"[0-9]{4,5}", port) or not 1024 <= int(port) <= 65535:
        raise ValueError("配对端口无效")
    if not re.fullmatch(r"[\w-]{43}", pin, re.ASCII) or not re.fullmatch(r"[\w-]{32}", code, re.ASCII):
        raise ValueError("配对码不完整")
    return Destination(host, int(port), base64.urlsafe_b64decode(pin + "="), code)


def _line(stream):
    line = stream.readline(2049)
    if len(line) > 2048 or not line.endswith(b"\n"):
        raise OSError("无效数据")
    return line[:-1]


class Pipe:
    def __init__(self, dst):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        # Authenticate the exact leaf via out-of-band SHA-256 before sending the ticket.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((dst.host, dst.port), timeout=2.0) as plain:
            self.sock = ctx.wrap_socket(plain, server_hostname=dst.host)
        try:
            self.sock.settimeout(1.9)
            actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).digest()
            if not hmac.compare_digest(actual, dst.pin):
                raise ssl.SSLError("手机证书不一致")
            self.reader = self.sock.makefile("rb")
            self.sock.sendall(dst.ticket.encode("ascii") + b"\n")
            if _line(self.reader) != b"OK":
                raise OSError("配对码无效")
        except Exception:
            self.close()
            raise

    def exchange(self, command):
        line = json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode()
        if len(line) > 1800:
            raise ValueError("请求太长")
        self.sock.sendall(line + b"\n")
        state = json.loads(_line(self.reader))
        if (not isinstance(state, dict) or state.get("phase") not in STATES
                or type(state.get("revision")) is not int or type(state.get("busy")) is not bool
                or type(state.get("front")) is not bool):
            raise ValueError("手机状态无效")
        return state

    def close(self):
        if hasattr(self, "reader"):
            self.reader.close()
        self.sock.close()


class Bridge:
    def __init__(self):
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.active = self.connected = self.job = False
        self.state = {}
        self.notice = ""
        self.generation = 0
        self.ready_point = None
        self.asked = None
        self.command = self.thread = None

    def connect(self, qr):
        dst = parse(qr)
        with self.lock:
            if self.active:
                return
            self.generation += 1
            self.active = True
            self.notice = "正在验证手机…"
            self.thread = threading.Thread(target=self._loop, args=(dst,), daemon=True)
            self.thread.start()

    def _loop(self, dst):
        pipe = None
        try:
            pipe = Pipe(dst)
            del dst
            while self.active:
                with self.lock:
                    cmd = self.command or {"op": "poll"}
                    self.command = None
                    self.wake.clear()
                state = pipe.exchange(cmd)
                with self.lock:
                    if not self.connected:
                        self.notice = "已连接，按 Fn 停止"
                    self.connected = True
                    self.state = state
                    if cmd["op"] == "suggest":
                        self.notice = {"ok": "草稿已到手机，请核对", "stale": "任务有变化，请重拍"}.get(
                            state.get("ack"), "手机拒绝了草稿")
                    if cmd["op"] == "stop":
                        self.notice = "手机已停止" if state["phase"] == "stopped" else "请在手机核对"
                    if cmd["op"] == "advance":
                        self.notice = "已交给手机核对" if state.get("ack") == "ok" else "页面已变化，请看手机"
                    if cmd["op"] == "step":
                        if (cmd["cue"] in ("point","manual") and state.get("ack")=="ok" and
                                state.get("phase")=="screen" and state.get("revision")==cmd["revision"]):
                            self.ready_point=(cmd["revision"],cmd["seq"])
                    if cmd["op"] == "mark":
                        self.notice="已在手机标出" if state.get("ack")=="ok" else "未能显示，请看松果提示"
                    if state.get("phase")!="screen":
                        self.ready_point=None
                self.wake.wait(0.28)
        except Exception:
            with self.lock:
                self.notice = "连接中断，请重新扫码" if self.connected else "配对失败，请重新扫码"
        finally:
            if pipe:
                pipe.close()
            with self.lock:
                self.active = self.connected = self.job = False
                self.asked=None
                self.ready_point = None
                self.state = {}
                self.command = None
                self.generation += 1

    def stop(self):
        with self.lock:
            self.ready_point=None
            self.generation += 1
            self.job = False
            self.command = {"op": "stop"} if self.connected else None
            self.notice = "已请求停止" if self.connected else "未连接手机"
            self.wake.set()

    def close(self):
        if self.connected:
            self.stop()
            deadline = time.monotonic() + 0.6
            while time.monotonic() < deadline and self.notice == "已请求停止":
                time.sleep(.02)
        self.active = False
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=0.8)

    def pause(self):
        with self.lock:
            if self.connected and self.state.get("busy") and self.command is None:
                self.command = {"op": "pause"}
                self.wake.set()

    def advance(self, displayed):
        """The physical tap confirms only the exact row rendered on the last frame."""
        with self.lock:
            state = self.state
            if (not self.connected or self.command or not displayed or
                    state.get("phase") != "route" or state.get("cue") != "READY" or
                    state.get("mayPress") is not True or state.get("busy") is not True or
                    tuple(displayed) != (state.get("serial"),state.get("revision")) or
                    not all(type(x) is int for x in displayed)):
                self.notice = "页面已变化，请看手机"
                return False
            self.command = {"op":"advance","serial":displayed[0],"revision":displayed[1]}
            self.wake.set()
            return True

    def step(self, revision, seq, index, cue, label=""):
        with self.lock:
            s=self.state
            if (not self.connected or self.command or s.get("phase")!="screen"
                    or type(seq) is not int or seq<1 or type(index) is not int or not 0<=index<=50
                    or type(revision) is not int or s.get("revision")!=revision
                    or cue not in ("point","manual","retry","wrong","hold","done")):
                return False
            if cue=="manual":
                if label or index<1 or not s.get("frame") or s.get("front") is not False or s.get("optical") is not True:
                    return False
            elif s.get("localOnly"):
                return False
            self.ready_point=None
            self.command={"op":"step","revision":revision,"seq":seq,"n":index,"cue":cue,"label":label}
            self.wake.set()
            return True

    def mark(self, revision, seq, xy, calibration):
        with self.lock:
            if (not self.connected or self.command or self.state.get("phase")!="screen"
                    or self.ready_point!=(revision,seq) or self.state.get("revision")!=revision
                    or self.state.get("front") is not False or not calibration
                    or self.state.get("frame")!=calibration or not isinstance(xy,(tuple,list)) or len(xy)!=2
                    or not all(type(i) is int for i in xy) or not 25<=xy[0]<=975 or not 35<=xy[1]<=950):
                return False
            self.ready_point=None
            self.command={"op":"mark","revision":revision,"seq":seq,"x":xy[0],"y":xy[1]}
            self.notice="请看手机提示"
            self.wake.set()
            return True

    def calibrate(self, revision, xy=None):
        with self.lock:
            s=self.state
            if (not self.connected or self.command or s.get("phase")!="calibrate"
                    or s.get("revision")!=revision or not s.get("frame") or not s.get("front")):
                return False
            if xy is None:
                if s.get("errorTenths",-1)<0:
                    return False
                self.command={"op":"newDot","revision":revision}
            else:
                if s.get("errorTenths")!=-1:
                    return False
                self.command={"op":"probe","revision":revision,"x":xy[0],"y":xy[1]}
            self.wake.set()
            return True

    def explain(self, client):
        with self.lock:
            state=self.state
            rev=state.get("revision")
            if (not self.connected or self.job or self.command or rev==self.asked or
                    state.get("phase")!="understand" or state.get("front") is not True):
                return False
            self.asked=rev
            self.generation+=1
            gen=self.generation
            self.job=True
            query=state.get("goal")
            self.notice="正在找对应的设置"

        def run():
            try:
                if __package__:
                    from .understand import choose
                else:
                    from understand import choose
                label=choose(client,query)
            except Exception:
                label="OFFLINE"
            with self.lock:
                if gen!=self.generation or not self.connected:
                    return
                self.job=False
                if (self.state.get("phase")=="understand" and
                        self.state.get("revision")==rev and not self.command):
                    self.command={"op":"setting","revision":rev,"choice":label}
                    self.notice="请到手机核对"
                    self.wake.set()
        threading.Thread(target=run,daemon=True).start()
        return True

    def recognize(self, client, jpeg, mode, count, revision):
        with self.lock:
            if (not self.connected or self.job or self.command or self.state.get("busy")
                    or self.state.get("phase") in ("screen","editing","calibrate","understand","route")
                    or not self.state.get("front") or self.state.get("revision") != revision):
                self.notice = "请在手机前台空闲时重拍"
                return False
            self.generation += 1
            generation = self.generation
            self.job = True
            self.notice = "正在读图，Fn 可取消"

        def run():
            try:
                draft = draft_from_photo(client, jpeg, mode, count)
            except Exception:
                draft = None
            with self.lock:
                if generation != self.generation or not self.connected:
                    return
                self.job = False
                if not draft:
                    self.notice = "读图未成功，核对网络或重拍"
                elif self.state.get("revision") != revision or not self.state.get("front"):
                    self.notice = "手机已更改，请重拍"
                else:
                    self.command = {"op": "suggest", "draft": draft, "revision": revision}
                    self.notice = "发往手机核对…"
                    self.wake.set()
        threading.Thread(target=run, daemon=True).start()
        return True
