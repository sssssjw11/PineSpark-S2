"""PineLink 无线 ADB 主引擎：安全配对、Intent 深链接、中文输入、UI 树检索与 50 GB 相册互传。

安全约束：
1. 所有子进程一律使用 argv 列表调用（严禁 `shell=True`）。
2. `host:port` 与配对码经严格正则校验，拒绝 `-` 开头选项与任何壳元字符。
3. URI scheme 限定白名单并剥离控制字符；`adb shell` 文本参数统一 `shlex.quote`。
4. 相册双向互传严禁路径穿越（拒绝 `..`、`/`、`\\`、隐藏文件与非媒体后缀），
   `resolve()` 后强校验严格位于允许根目录之下。
5. 状态文件仅保存最近成功连接的 `host:port`，绝不保存配对码或凭据。
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

DEFAULT_ADB_TIMEOUT_SEC = 12.0
DEFAULT_STATE_PATH = Path.home() / ".config" / "pinespark" / "pinelink_adb.json"

ALLOWED_URI_SCHEMES = frozenset(
    {
        "https",
        "http",
        "geo",
        "tel",
        "smsto",
        "mailto",
        "alipays",
        "weixin",
        "taobao",
        "baidumap",
        "amapuri",
        "androidamap",
    }
)

ALLOWED_MEDIA_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".mp4", ".dng"})

# 常用 Android KeyEvent 键码
KEYCODE_HOME = 3
KEYCODE_BACK = 4
KEYCODE_CALL = 5
KEYCODE_VOLUME_UP = 24
KEYCODE_VOLUME_DOWN = 25
KEYCODE_CAMERA = 27
KEYCODE_ENTER = 66
KEYCODE_MEDIA_PLAY_PAUSE = 85
KEYCODE_MEDIA_NEXT = 87
KEYCODE_MEDIA_PREVIOUS = 88
KEYCODE_PASTE = 279

_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_PAIR_CODE_RE = re.compile(r"^\d{6}$")
_BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")
_SAFE_REMOTE_DIR_RE = re.compile(r"^/[A-Za-z0-9._/\-]+$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-() ]{0,120}$")
_PHONE_SANITIZE_RE = re.compile(r"[^0-9+#*]")

RunnerFn = Callable[..., Any]


@dataclass(frozen=True)
class AdbCommandResult:
    """单次 ADB 命令执行结果。"""

    ok: bool
    rc: int
    stdout: str
    stderr: str
    cmd: Tuple[str, ...]
    channel: str = "adb"


@dataclass(frozen=True)
class PhoneNode:
    """`uiautomator dump` XML 解析得到的单个界面节点。"""

    text: str
    content_desc: str
    resource_id: str
    bounds: Tuple[int, int, int, int]
    center: Tuple[int, int]


@dataclass(frozen=True)
class AdbConnectionState:
    """ADB 环境与当前设备连接快照。"""

    installed: bool
    connected: bool
    target: str = ""
    devices: Tuple[str, ...] = field(default_factory=tuple)
    last_error: str = ""


@dataclass(frozen=True)
class PhotoSyncResult:
    """松果 50 GB 相册双向互传结果。"""

    ok: bool
    direction: str  # "backup" | "push"
    files: Tuple[str, ...] = field(default_factory=tuple)
    message: str = ""


def validate_host_port(host_port: str) -> Tuple[str, int]:
    """严格校验 `host:port`（拒绝 option 注入、空白、壳元字符与非法端口）。"""
    raw = str(host_port or "").strip()
    if not raw or raw.startswith("-") or any(ch in raw for ch in (" ", "\t", "\r", "\n", ";", "|", "&", "$", "`", "'", '"')):
        raise ValueError(f"非法无线调试地址: {raw!r}")
    if ":" not in raw:
        raise ValueError(f"地址必须包含端口 host:port: {raw!r}")
    host, port_str = raw.rsplit(":", 1)
    host = host.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not port_str.isdigit():
        raise ValueError(f"端口必须为纯数字: {port_str!r}")
    port = int(port_str)
    if not (1 <= port <= 65535):
        raise ValueError(f"端口越界 (1..65535): {port}")
    # 校验 IP 或合法 DNS 主机名
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _HOSTNAME_RE.fullmatch(host):
            raise ValueError(f"非法主机名或 IP: {host!r}")
    return host, port


def validate_pair_code(code: str) -> str:
    """校验 Android 11+ 无线调试 6 位配对码。"""
    cleaned = str(code or "").strip()
    if not _PAIR_CODE_RE.fullmatch(cleaned):
        raise ValueError("配对码必须为 6 位纯数字")
    return cleaned


def validate_intent_uri(uri: str) -> str:
    """校验 Intent URI：禁止控制字符且 scheme 必须位于白名单。"""
    raw = str(uri or "").strip()
    if not raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError("URI 为空或包含非法控制字符")
    if ":" not in raw:
        raise ValueError(f"URI 缺少 scheme: {raw!r}")
    scheme = raw.split(":", 1)[0].strip().lower()
    if scheme not in ALLOWED_URI_SCHEMES:
        raise ValueError(f"拒绝非白名单 URI scheme: {scheme!r}")
    return raw


def sanitize_phone_number(number: str) -> str:
    """清洗拨号/短信号码，仅保留数字与 `+ # *`。"""
    cleaned = _PHONE_SANITIZE_RE.sub("", str(number or ""))
    if not cleaned:
        raise ValueError("号码为空或不含有效拨号字符")
    return cleaned


def validate_media_filename(filename: str) -> str:
    """校验相册单段文件名：严禁路径穿越、隐藏文件与非媒体后缀。"""
    raw = str(filename or "").strip()
    if not raw or raw.startswith(".") or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"拒绝不安全文件名: {raw!r}")
    if not _SAFE_FILENAME_RE.fullmatch(raw):
        raise ValueError(f"文件名含非法字符: {raw!r}")
    ext = Path(raw).suffix.lower()
    if ext not in ALLOWED_MEDIA_EXTS:
        raise ValueError(f"不支持的媒体文件扩展名: {ext!r}")
    return raw


def _validate_remote_dir(remote_dir: str) -> str:
    cleaned = str(remote_dir or "").strip().rstrip("/")
    if not cleaned or ".." in cleaned.split("/") or not _SAFE_REMOTE_DIR_RE.fullmatch(cleaned):
        raise ValueError(f"非法远端目录: {remote_dir!r}")
    return cleaned


def safe_join_under(base_dir: str | Path, filename: str) -> Path:
    """安全拼接单段媒体文件名并强制校验最终路径位于 `base_dir` 之下。"""
    valid_name = validate_media_filename(filename)
    base_resolved = Path(base_dir).resolve()
    candidate = (base_resolved / valid_name).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"检测到路径穿越，拒绝访问: {candidate}") from exc
    return candidate


def _default_subprocess_runner(argv: Sequence[str], *, timeout: float = DEFAULT_ADB_TIMEOUT_SEC):
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def parse_ui_xml(xml_text: str) -> List[PhoneNode]:
    """解析 `uiautomator dump` XML 为结构化 `PhoneNode` 列表。"""
    raw = str(xml_text or "").strip()
    if not raw:
        return []
    # 剥离 `UI hierchary dumped to: ...` 等前置杂行
    xml_start = raw.find("<")
    if xml_start < 0:
        return []
    raw = raw[xml_start:]
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []

    nodes: List[PhoneNode] = []
    for elem in root.iter():
        if elem.tag != "node":
            continue
        bounds_str = (elem.attrib.get("bounds") or "").strip()
        m = _BOUNDS_RE.fullmatch(bounds_str)
        if not m:
            continue
        x1, y1, x2, y2 = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        if x2 <= x1 or y2 <= y1:
            continue
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        nodes.append(
            PhoneNode(
                text=(elem.attrib.get("text") or "").strip(),
                content_desc=(elem.attrib.get("content-desc") or "").strip(),
                resource_id=(elem.attrib.get("resource-id") or "").strip(),
                bounds=(x1, y1, x2, y2),
                center=(cx, cy),
            )
        )
    return nodes


def find_node(nodes: Sequence[PhoneNode], query: str) -> Optional[PhoneNode]:
    """按精确优先、子串其次检索目标节点（匹配 text、content_desc、resource_id）。"""
    q = str(query or "").strip().lower()
    if not q:
        return None
    for node in nodes:
        if node.text.lower() == q or node.content_desc.lower() == q:
            return node
    for node in nodes:
        if q in node.text.lower() or q in node.content_desc.lower() or q in node.resource_id.lower():
            return node
    return None


def _is_pure_ascii(text: str) -> bool:
    return all(32 <= ord(ch) <= 126 for ch in text)


class WirelessAdbEngine:
    """面向 Android 11+ 无线调试的安全 ADB 控制器。"""

    def __init__(
        self,
        *,
        adb_bin: str = "adb",
        runner: Optional[RunnerFn] = None,
        which_fn: Optional[Callable[[str], Optional[str]]] = None,
        state_path: Optional[str | Path] = DEFAULT_STATE_PATH,
        dry_run: bool = False,
        timeout_sec: float = DEFAULT_ADB_TIMEOUT_SEC,
    ) -> None:
        self.adb_bin = str(adb_bin or "adb")
        self._runner = runner or _default_subprocess_runner
        self._which_fn = which_fn or shutil.which
        self.state_path = Path(state_path) if state_path is not None else None
        self.dry_run = bool(dry_run)
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.target: str = self._load_saved_target()
        self.last_error: str = ""
        self._connected: bool = False
        self._devices: Tuple[str, ...] = ()

    def _load_saved_target(self) -> str:
        if self.state_path is None or not self.state_path.is_file():
            return ""
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            cand = str(data.get("last_target") or "").strip()
            if cand:
                validate_host_port(cand)
                return cand
        except (OSError, ValueError, TypeError):
            return ""
        return ""

    def _save_target(self, host_port: str) -> None:
        if self.state_path is None or self.dry_run:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({"last_target": host_port}, ensure_ascii=False, indent=2)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=".pinelink-adb-",
                suffix=".json",
                dir=self.state_path.parent,
                delete=False,
            ) as tmp:
                tmp.write(payload)
                tmp_path = Path(tmp.name)
            os.replace(tmp_path, self.state_path)
        except OSError:
            pass

    def is_adb_installed(self) -> bool:
        if self.dry_run:
            return True
        return bool(self._which_fn(self.adb_bin))

    def _exec(
        self,
        args: Sequence[str],
        *,
        use_target: bool = True,
        channel: str = "adb",
        timeout: Optional[float] = None,
    ) -> AdbCommandResult:
        argv: List[str] = [self.adb_bin]
        if use_target and self.target:
            argv.extend(["-s", self.target])
        argv.extend(str(a) for a in args)
        cmd_tuple = tuple(argv)

        if self.dry_run:
            return AdbCommandResult(ok=True, rc=0, stdout="[dry-run]", stderr="", cmd=cmd_tuple, channel=channel)

        if not self.is_adb_installed():
            self.last_error = "未安装 adb（板端可运行 apt install -y adb 或切换 HID 免驱引擎）"
            return AdbCommandResult(ok=False, rc=127, stdout="", stderr=self.last_error, cmd=cmd_tuple, channel=channel)

        try:
            proc = self._runner(argv, timeout=self.timeout_sec if timeout is None else timeout)
            rc = int(getattr(proc, "returncode", 1))
            out = str(getattr(proc, "stdout", "") or "").strip()
            err = str(getattr(proc, "stderr", "") or "").strip()
            if rc != 0:
                self.last_error = err or out or f"adb exit {rc}"
            return AdbCommandResult(ok=(rc == 0), rc=rc, stdout=out, stderr=err, cmd=cmd_tuple, channel=channel)
        except subprocess.TimeoutExpired:
            self.last_error = "adb 命令超时"
            return AdbCommandResult(ok=False, rc=124, stdout="", stderr=self.last_error, cmd=cmd_tuple, channel=channel)
        except OSError as exc:
            self.last_error = f"adb 启动失败: {exc}"
            return AdbCommandResult(ok=False, rc=126, stdout="", stderr=self.last_error, cmd=cmd_tuple, channel=channel)

    def pair(self, host_port: str, pair_code: str) -> AdbCommandResult:
        """Android 11+ 无线调试首次 6 位码配对。"""
        host, port = validate_host_port(host_port)
        code = validate_pair_code(pair_code)
        norm = f"{host}:{port}"
        return self._exec(["pair", norm, code], use_target=False)

    def connect(self, host_port: str) -> AdbCommandResult:
        """连接无线 ADB 端点并持久化最近成功地址（绝不存配对码）。"""
        host, port = validate_host_port(host_port)
        norm = f"{host}:{port}"
        res = self._exec(["connect", norm], use_target=False)
        lowered = (res.stdout + " " + res.stderr).lower()
        ok = res.ok and ("cannot" not in lowered and "failed" not in lowered and "refused" not in lowered)
        if ok:
            self.target = norm
            self._connected = True
            self._save_target(norm)
            self.last_error = ""
            return AdbCommandResult(ok=True, rc=res.rc, stdout=res.stdout, stderr=res.stderr, cmd=res.cmd, channel="adb")
        self._connected = False
        self.last_error = res.stderr or res.stdout or "adb connect 失败"
        return AdbCommandResult(ok=False, rc=res.rc or 1, stdout=res.stdout, stderr=self.last_error, cmd=res.cmd, channel="adb")

    def disconnect(self, host_port: str = "") -> AdbCommandResult:
        args = ["disconnect"]
        if host_port:
            host, port = validate_host_port(host_port)
            args.append(f"{host}:{port}")
        elif self.target:
            args.append(self.target)
        res = self._exec(args, use_target=False)
        self._connected = False
        return res

    def probe_status(self) -> AdbConnectionState:
        """探测当前 `adb` 安装情况与在线设备列表。"""
        if self.dry_run:
            return AdbConnectionState(installed=True, connected=True, target=self.target or "dry-run:5555", devices=("dry-run:5555",))
        if not self.is_adb_installed():
            self._connected = False
            self._devices = ()
            self.last_error = "adb 未安装"
            return AdbConnectionState(installed=False, connected=False, target=self.target, devices=(), last_error=self.last_error)

        res = self._exec(["devices"], use_target=False, timeout=5.0)
        if not res.ok:
            self._connected = False
            self._devices = ()
            return AdbConnectionState(installed=True, connected=False, target=self.target, devices=(), last_error=res.stderr or self.last_error)

        online: List[str] = []
        for line in res.stdout.splitlines():
            s = line.strip()
            if not s or s.startswith("List of devices"):
                continue
            parts = s.split()
            if len(parts) >= 2 and parts[1] == "device":
                online.append(parts[0])
        self._devices = tuple(online)
        if self.target and self.target in online:
            self._connected = True
        elif online:
            self.target = online[0]
            self._connected = True
        else:
            self._connected = False
        return AdbConnectionState(
            installed=True,
            connected=self._connected,
            target=self.target,
            devices=self._devices,
            last_error="" if self._connected else self.last_error,
        )

    def press_key(self, keycode: int) -> AdbCommandResult:
        return self._exec(["shell", "input", "keyevent", str(int(keycode))])

    def tap(self, x: int, y: int) -> AdbCommandResult:
        return self._exec(["shell", "input", "tap", str(max(0, int(x))), str(max(0, int(y)))])

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 260) -> AdbCommandResult:
        dur = max(60, min(3000, int(duration_ms)))
        return self._exec(
            [
                "shell",
                "input",
                "swipe",
                str(max(0, int(x1))),
                str(max(0, int(y1))),
                str(max(0, int(x2))),
                str(max(0, int(y2))),
                str(dur),
            ]
        )

    def start_intent_uri(
        self,
        uri: str,
        *,
        action: str = "android.intent.action.VIEW",
        extras: Optional[Dict[str, str]] = None,
    ) -> AdbCommandResult:
        """通过 `am start` 安全拉起白名单 Intent URI（零 shell 拼接注入）。"""
        safe_uri = validate_intent_uri(uri)
        safe_action = str(action or "android.intent.action.VIEW").strip()
        parts = ["am", "start", "-a", shlex.quote(safe_action), "-d", shlex.quote(safe_uri)]
        for k, v in (extras or {}).items():
            key = re.sub(r"[^A-Za-z0-9._]", "", str(k))
            if not key:
                continue
            parts.extend(["--es", shlex.quote(key), shlex.quote(str(v))])
        return self._exec(["shell", " ".join(parts)])

    def open_taobao_search(self, query: str) -> AdbCommandResult:
        q = str(query or "").strip()
        if not q:
            raise ValueError("搜索词不能为空")
        return self.start_intent_uri(f"https://s.m.taobao.com/h5?q={quote(q, safe='')}")

    def open_navigation(self, destination: str) -> AdbCommandResult:
        dest = str(destination or "").strip()
        if not dest:
            raise ValueError("目的地不能为空")
        return self.start_intent_uri(f"geo:0,0?q={quote(dest, safe='')}")

    def open_insert_contact(self, name: str, phone: str, *, company: str = "", email: str = "") -> AdbCommandResult:
        clean_name = str(name or "").strip()
        clean_phone = sanitize_phone_number(phone)
        if not clean_name:
            raise ValueError("联系人姓名不能为空")
        parts = [
            "am",
            "start",
            "-a",
            shlex.quote("android.intent.action.INSERT"),
            "-t",
            shlex.quote("vnd.android.cursor.dir/contact"),
            "--es",
            "name",
            shlex.quote(clean_name),
            "--es",
            "phone",
            shlex.quote(clean_phone),
        ]
        if company.strip():
            parts.extend(["--es", "company", shlex.quote(company.strip())])
        if email.strip():
            parts.extend(["--es", "email", shlex.quote(email.strip())])
        return self._exec(["shell", " ".join(parts)])

    def open_sms_compose(self, recipient: str, body: str) -> AdbCommandResult:
        phone = sanitize_phone_number(recipient)
        msg = str(body or "").strip()
        if not msg:
            raise ValueError("短信内容不能为空")
        return self.start_intent_uri(
            f"smsto:{phone}",
            action="android.intent.action.SENDTO",
            extras={"sms_body": msg},
        )

    def open_dialer(self, phone: str) -> AdbCommandResult:
        clean = sanitize_phone_number(phone)
        return self.start_intent_uri(f"tel:{clean}", action="android.intent.action.DIAL")

    def open_payment_code(self, provider: str = "alipay") -> AdbCommandResult:
        prov = str(provider or "alipay").strip().lower()
        if prov == "wechat" or prov == "weixin":
            return self.start_intent_uri("weixin://")
        return self.start_intent_uri("alipays://platformapi/startapp?appId=20000056")

    def input_text_safe(self, text: str) -> AdbCommandResult:
        """双通道文本输入：纯 ASCII 走 `input text`，中文走 ADBKeyboard Base64 广播。"""
        raw = str(text or "")
        if not raw:
            return AdbCommandResult(ok=True, rc=0, stdout="", stderr="", cmd=(), channel="noop")
        if _is_pure_ascii(raw):
            encoded = raw.replace(" ", "%s")
            return self._exec(["shell", f"input text {shlex.quote(encoded)}"], channel="adb_ascii")
        b64_payload = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        cmd_str = f"am broadcast -a ADB_INPUT_B64 --es msg {shlex.quote(b64_payload)}"
        return self._exec(["shell", cmd_str], channel="adb_b64")

    def dump_ui_nodes(self) -> List[PhoneNode]:
        """拉取当前安卓屏幕控件树并解析为 `PhoneNode` 列表。"""
        res = self._exec(["exec-out", "uiautomator", "dump", "/dev/tty"], timeout=10.0)
        if not res.ok:
            return []
        return parse_ui_xml(res.stdout)

    def tap_text(self, query: str) -> AdbCommandResult:
        nodes = self.dump_ui_nodes()
        node = find_node(nodes, query)
        if node is None:
            return AdbCommandResult(ok=False, rc=1, stdout="", stderr=f"未找到控件: {query}", cmd=(), channel="adb")
        return self.tap(node.center[0], node.center[1])

    def emergency_stop_home(self) -> List[AdbCommandResult]:
        """物理急停：连发 `BACK + HOME` 快速中断风险操作并回到桌面。"""
        return [
            self.press_key(KEYCODE_BACK),
            self.press_key(KEYCODE_HOME),
        ]

    def backup_recent_photos(
        self,
        local_dir: str | Path,
        *,
        limit: int = 5,
        remote_dir: str = "/sdcard/DCIM/Camera",
    ) -> PhotoSyncResult:
        """从手机相册安全拉取最近 N 张媒体文件到松果 50 GB 存储。"""
        rdir = _validate_remote_dir(remote_dir)
        cap = max(1, min(30, int(limit)))
        dst_dir = Path(local_dir)
        if not self.dry_run:
            dst_dir.mkdir(parents=True, exist_ok=True)
        ls_res = self._exec(["shell", f"ls -1t {shlex.quote(rdir)}"], timeout=10.0)
        if self.dry_run:
            return PhotoSyncResult(ok=True, direction="backup", files=("DEMO_IMG_001.jpg",), message="dry-run 已模拟备份 1 张照片")
        if not ls_res.ok:
            return PhotoSyncResult(ok=False, direction="backup", message=ls_res.stderr or "读取手机相册目录失败")

        pulled: List[str] = []
        skipped = 0
        for line in ls_res.stdout.splitlines():
            if len(pulled) >= cap:
                break
            cand = line.strip()
            if not cand:
                continue
            try:
                safe_dst = safe_join_under(dst_dir, cand)
            except ValueError:
                skipped += 1
                continue
            pull_res = self._exec(["pull", f"{rdir}/{safe_dst.name}", str(safe_dst)], timeout=30.0)
            if pull_res.ok:
                pulled.append(safe_dst.name)
        msg = f"已备份 {len(pulled)} 项" + (f"（忽略 {skipped} 项非媒体/非法名）" if skipped else "")
        return PhotoSyncResult(ok=bool(pulled), direction="backup", files=tuple(pulled), message=msg)

    def push_photo_to_phone(
        self,
        local_path: str | Path,
        allowed_root: str | Path,
        *,
        remote_dir: str = "/sdcard/Pictures/PineLink",
    ) -> PhotoSyncResult:
        """安全校验 `local_path` 在 `allowed_root` 内且为合法媒体文件后推送至手机相册。"""
        rdir = _validate_remote_dir(remote_dir)
        root_resolved = Path(allowed_root).resolve()
        src_resolved = Path(local_path).resolve()
        try:
            src_resolved.relative_to(root_resolved)
        except ValueError:
            return PhotoSyncResult(ok=False, direction="push", message="路径越界，拒绝推送根目录外文件")
        try:
            safe_name = validate_media_filename(src_resolved.name)
        except ValueError as exc:
            return PhotoSyncResult(ok=False, direction="push", message=str(exc))
        if not self.dry_run and not src_resolved.is_file():
            return PhotoSyncResult(ok=False, direction="push", message=f"本地文件不存在: {safe_name}")

        self._exec(["shell", f"mkdir -p {shlex.quote(rdir)}"])
        remote_path = f"{rdir}/{safe_name}"
        push_res = self._exec(["push", str(src_resolved), remote_path], timeout=30.0)
        if not push_res.ok:
            return PhotoSyncResult(ok=False, direction="push", message=push_res.stderr or "adb push 失败")
        media_uri = f"file://{remote_path}"
        self._exec(
            [
                "shell",
                f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {shlex.quote(media_uri)}",
            ]
        )
        return PhotoSyncResult(ok=True, direction="push", files=(safe_name,), message=f"已推送并刷新相册: {safe_name}")
