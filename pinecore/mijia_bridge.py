"""零依赖纯 Python 米家 MIoT 底座（原创 MIT 洁净实现）。

能力清单：
1. 纯标准库 TLS + RC4-drop1024 + SHA-256 / SHA-1 协议签名与加解密（适配松果板端 Python 3.13）；
2. 手机米家 App 扫码登录（零明文密码、`0600` 本地持久化、`passToken` 静默续期）；
3. 家庭 / 房间 / 设备与手动场景拉取 + `miot-spec.org` 物模型解析与本地缓存；
4. 统一高危安全护栏 `MijiaSafetyGuard`（门锁/断路器/燃气/安防硬拦截，插座/热水器/离家全关需二次确认）；
5. 零门槛「演示全屋」模式（未扫码或离线时全流程可用，扫码成功后自动切换 `live`）。
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .config import DEFAULT_MIJIA_AUTH, RuntimeConfig, mask_secret

DEFAULT_CA_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
)
XIAOMI_LOGIN_URL = "https://account.xiaomi.com/longPolling/loginUrl"
XIAOMI_SERVICE_LOGIN_URL = "https://account.xiaomi.com/pass/serviceLogin"
MIOT_SPEC_INSTANCE_URL = "https://miot-spec.org/miot-spec-v2/instance"
MIJIA_USER_AGENT = "PineSpark-S2/1.0 (MaixCAM2; MIoT)"

# 常见品类物模型 (siid, piid) 兜底映射（当离线或 miot-spec.org 不可达时启用）
DEFAULT_SIID_MAP: Dict[str, Dict[str, Tuple[int, int]]] = {
    "light": {"power": (2, 1), "brightness": (2, 2), "color_temp": (2, 3)},
    "ac": {"power": (2, 1), "temperature": (2, 4)},
    "fan": {"power": (2, 1), "fan_level": (2, 2)},
    "curtain": {"curtain": (2, 2), "position": (2, 6)},
    "outlet": {"power": (2, 1)},
    "heater": {"power": (2, 1), "temperature": (2, 5)},
    "purifier": {"power": (2, 1), "fan_level": (2, 5)},
    "humidifier": {"power": (2, 1), "fan_level": (2, 5)},
    "speaker": {"power": (2, 1)},
    "lock": {},
}


# ---------------------------------------------------------------------------
# TLS 与米家云协议加解密原语（纯标准库，零外部加密包）
# ---------------------------------------------------------------------------


def _build_ssl_context(cafile: Optional[str] = None) -> ssl.SSLContext:
    """构建严格校验服务端证书的 TLS 上下文（兼容松果板端默认缺少 cert.pem）。"""
    chosen = cafile
    if not chosen:
        for cand in DEFAULT_CA_CANDIDATES:
            if Path(cand).is_file():
                chosen = cand
                break
    if chosen and Path(chosen).is_file():
        return ssl.create_default_context(cafile=chosen)
    return ssl.create_default_context()


def _is_trusted_xiaomi_host(url: str) -> bool:
    host = urlsplit(url).netloc.split(":")[0].lower()
    return host.endswith(".xiaomi.com") or host == "xiaomi.com" or host.endswith(".mi.com") or host == "mi.com"


def rc4_crypt(key: bytes, data: bytes, *, drop: int = 1024) -> bytes:
    """标准 RC4 加解密（对称），支持小米协议要求的丢弃前 `drop` 字节密钥流。"""
    if not key:
        raise ValueError("RC4 key 不能为空")
    s = list(range(256))
    j = 0
    key_len = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % key_len]) & 0xFF
        s[i], s[j] = s[j], s[i]

    i = 0
    j = 0
    for _ in range(max(0, int(drop))):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]

    out = bytearray(len(data))
    for idx, b in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[idx] = b ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


def generate_nonce(now_ts: Optional[float] = None) -> str:
    """生成 12 字节 Base64 nonce（8B 随机字节 + 4B 大端分钟时间戳）。"""
    ts_min = int((time.time() if now_ts is None else now_ts) / 60)
    raw = os.urandom(8) + ts_min.to_bytes(4, byteorder="big", signed=False)
    return base64.b64encode(raw).decode("ascii")


def generate_signed_nonce(ssecurity: str, nonce: str) -> str:
    """计算 `signed_nonce = base64(sha256(b64decode(ssecurity) + b64decode(nonce)))`。"""
    sec_bytes = base64.b64decode(ssecurity)
    nonce_bytes = base64.b64decode(nonce)
    digest = hashlib.sha256(sec_bytes + nonce_bytes).digest()
    return base64.b64encode(digest).decode("ascii")


def _normalize_enc_path(uri: str) -> str:
    parsed = urlsplit(uri)
    path = parsed.path if parsed.scheme else uri
    if path.startswith("/app/"):
        path = path[4:]
    elif path == "/app":
        path = "/"
    if not path.startswith("/"):
        path = "/" + path
    return path


def generate_enc_signature(uri: str, method: str, signed_nonce: str, params: Mapping[str, str]) -> str:
    """生成小米 MIoT `rc4_hash__` 或 `signature`（SHA-1 后 Base64）。"""
    parts = [str(method).upper(), _normalize_enc_path(uri)]
    for k, v in params.items():
        parts.append(f"{k}={v}")
    parts.append(signed_nonce)
    digest = hashlib.sha1("&".join(parts).encode("utf-8")).digest()
    return base64.b64encode(digest).decode("ascii")


def build_enc_params(
    uri: str,
    method: str,
    ssecurity: str,
    nonce: str,
    params: Mapping[str, str],
) -> Dict[str, str]:
    """按小米 `ENCRYPT-RC4` 协议计算 `rc4_hash__`、加密参数、最终 `signature` 与元数据。"""
    signed_nonce = generate_signed_nonce(ssecurity, nonce)
    key_bytes = base64.b64decode(signed_nonce)

    plain = {str(k): str(v) for k, v in params.items()}
    rc4_hash = generate_enc_signature(uri, method, signed_nonce, plain)
    plain["rc4_hash__"] = rc4_hash

    enc_params: Dict[str, str] = {}
    for k, v in plain.items():
        cipher = rc4_crypt(key_bytes, v.encode("utf-8"), drop=1024)
        enc_params[k] = base64.b64encode(cipher).decode("ascii")

    enc_params["signature"] = generate_enc_signature(uri, method, signed_nonce, enc_params)
    enc_params["ssecurity"] = ssecurity
    enc_params["_nonce"] = nonce
    return enc_params


def decrypt_enc_response(signed_nonce: str, raw_text: str) -> Dict[str, Any]:
    """解密小米 `ENCRYPT-RC4` 响应体；若本身为 JSON 文本则兼容直接解析。"""
    text = (raw_text or "").strip()
    if not text:
        return {}
    if text.startswith("{") or text.startswith("["):
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"result": parsed}
    key_bytes = base64.b64decode(signed_nonce)
    decrypted = rc4_crypt(key_bytes, base64.b64decode(text), drop=1024).decode("utf-8")
    parsed = json.loads(decrypted)
    return parsed if isinstance(parsed, dict) else {"result": parsed}


def compute_client_sign(nonce: Any, ssecurity: str) -> str:
    """计算换取 `serviceToken` 所需的 `clientSign = base64(sha1("nonce=...&..."))`。"""
    raw = f"nonce={nonce}&{ssecurity}".encode("utf-8")
    return base64.b64encode(hashlib.sha1(raw).digest()).decode("ascii")


def strip_xiaomi_json_prefix(raw: str) -> Dict[str, Any]:
    """剥离小米 Passport 接口前导 `&&&START&&&` 并解析 JSON。"""
    text = (raw or "").strip()
    if text.startswith("&&&START&&&"):
        text = text[len("&&&START&&&") :].strip()
    if not text:
        return {}
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("小米接口响应不是 JSON 对象")
    return parsed


def _mask_uid(uid: str) -> str:
    s = str(uid or "").strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "****"
    return f"{s[:2]}{'*' * min(6, len(s) - 4)}{s[-2:]}"


def _extract_cookie_value(headers: Any, cookie_name: str) -> str:
    """兼容 `http.client.HTTPMessage` / `dict` 响应头，提取目标 Cookie 值。"""
    if headers is None:
        return ""
    raw_cookies: List[str] = []
    if hasattr(headers, "get_all"):
        for val in (headers.get_all("Set-Cookie") or []):
            raw_cookies.append(str(val))
    elif isinstance(headers, Mapping):
        for k, v in headers.items():
            if str(k).lower() == "set-cookie":
                if isinstance(v, (list, tuple)):
                    raw_cookies.extend(str(item) for item in v)
                else:
                    raw_cookies.append(str(v))
    target = f"{cookie_name}="
    for line in raw_cookies:
        for seg in line.split(";"):
            s = seg.strip()
            if s.startswith(target):
                return s[len(target) :].strip()
    return ""


# ---------------------------------------------------------------------------
# 数据模型与安全护栏
# ---------------------------------------------------------------------------


@dataclass
class MijiaSession:
    user_id: str = ""
    c_user_id: str = ""
    ssecurity: str = ""
    service_token: str = ""
    pass_token: str = ""
    device_id: str = ""
    country: str = "cn"
    updated_at: float = 0.0

    def is_valid(self) -> bool:
        return bool(self.user_id and self.ssecurity and self.service_token)

    def to_storage_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "c_user_id": self.c_user_id,
            "ssecurity": self.ssecurity,
            "service_token": self.service_token,
            "pass_token": self.pass_token,
            "device_id": self.device_id or secrets.token_hex(8),
            "country": self.country or "cn",
            "updated_at": float(self.updated_at or time.time()),
        }

    @classmethod
    def from_storage_dict(cls, data: Mapping[str, Any]) -> "MijiaSession":
        # 兼容常见 `mijia_auth.json` 与 `~/.config/mijia-api/auth.json` 字段命名
        return cls(
            user_id=str(data.get("user_id") or data.get("userId") or "").strip(),
            c_user_id=str(data.get("c_user_id") or data.get("cUserId") or "").strip(),
            ssecurity=str(data.get("ssecurity") or "").strip(),
            service_token=str(data.get("service_token") or data.get("serviceToken") or "").strip(),
            pass_token=str(data.get("pass_token") or data.get("passToken") or "").strip(),
            device_id=str(data.get("device_id") or data.get("deviceId") or "").strip(),
            country=str(data.get("country") or "cn").strip().lower() or "cn",
            updated_at=float(data.get("updated_at") or 0.0),
        )

    def safe_summary(self) -> Dict[str, Any]:
        return {
            "valid": self.is_valid(),
            "user_id_masked": _mask_uid(self.user_id),
            "has_ssecurity": bool(self.ssecurity),
            "service_token": mask_secret(self.service_token),
            "has_pass_token": bool(self.pass_token),
            "country": self.country or "cn",
            "updated_at": round(self.updated_at, 1),
        }

    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.to_storage_dict(), ensure_ascii=False, indent=2)
        target.write_text(raw, encoding="utf-8")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target

    @classmethod
    def load(cls, path: str | Path, *, allow_fallback: bool = True) -> Optional["MijiaSession"]:
        candidates = [Path(path)]
        if allow_fallback:
            fallback = Path.home() / ".config" / "mijia-api" / "auth.json"
            if fallback != candidates[0]:
                candidates.append(fallback)
        for cand in candidates:
            if not cand.is_file():
                continue
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    sess = cls.from_storage_dict(data)
                    if sess.is_valid():
                        return sess
            except (OSError, ValueError, TypeError):
                continue
        return None


@dataclass
class QrLoginTicket:
    login_url: str
    lp_url: str
    timeout_sec: int = 300
    created_at: float = 0.0
    expires_at: float = 0.0
    status: str = "pending"   # "pending" | "success" | "expired" | "error"
    message: str = "请打开手机米家 App 扫码确认登录"

    def remaining_sec(self, now: Optional[float] = None) -> int:
        cur = time.time() if now is None else now
        return max(0, int(round(self.expires_at - cur)))


@dataclass
class MijiaDevice:
    did: str
    name: str
    model: str = ""
    room_name: str = "默认房间"
    home_id: str = ""
    category: str = "other"
    online: bool = True
    spec_type: str = ""
    power_on: bool = False
    brightness: Optional[int] = None
    color_temp: Optional[int] = None
    temperature: Optional[float] = None
    fan_level: Optional[int] = None
    curtain_open: Optional[bool] = None
    siid_map: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    risk_level: str = "safe"      # "safe" | "confirm" | "blocked"
    risk_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "did": self.did,
            "name": self.name,
            "model": self.model,
            "room_name": self.room_name,
            "home_id": self.home_id,
            "category": self.category,
            "online": self.online,
            "spec_type": self.spec_type,
            "power_on": self.power_on,
            "brightness": self.brightness,
            "color_temp": self.color_temp,
            "temperature": self.temperature,
            "fan_level": self.fan_level,
            "curtain_open": self.curtain_open,
            "risk_level": self.risk_level,
            "risk_reason": self.risk_reason,
        }


@dataclass
class MijiaScene:
    scene_id: str
    name: str
    home_id: str = ""
    icon_kind: str = "scene"
    risk_level: str = "safe"
    risk_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scene_id": self.scene_id,
            "name": self.name,
            "home_id": self.home_id,
            "icon_kind": self.icon_kind,
            "risk_level": self.risk_level,
            "risk_reason": self.risk_reason,
        }


@dataclass(frozen=True)
class MijiaActionResult:
    ok: bool
    message: str
    needs_confirm: bool = False
    blocked: bool = False
    risk_level: str = "safe"
    device_id: str = ""
    scene_id: str = ""
    mode: str = "demo"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "message": self.message,
            "needs_confirm": self.needs_confirm,
            "blocked": self.blocked,
            "risk_level": self.risk_level,
            "device_id": self.device_id,
            "scene_id": self.scene_id,
            "mode": self.mode,
        }


class MijiaSafetyGuard:
    """米家设备与场景统一高危安全护栏。"""

    _BLOCKED_KEYWORDS = (
        "lock", "门锁", "智能锁", "指纹锁", "防盗门",
        "breaker", "断路器", "空开", "总闸",
        "gas", "燃气", "煤气", "阀门", "valve",
        "camera", "摄像机", "摄像头", "监控",
        "alarm", "烟感", "报警", "警戒", "车库门", "garage",
    )
    _CONFIRM_KEYWORDS = (
        "outlet", "plug", "插座", "排插", "插线板",
        "heater", "热水器", "暖风机", "取暖器", "电暖",
        "vacuum", "扫地机", "拖地机", "烘干机", "烤箱", "oven",
    )
    _SCENE_BLOCKED = ("开锁", "解锁", "撤防", "关监控", "停警戒", "开门")
    _SCENE_CONFIRM = ("离家", "全屋断电", "总闸", "全关电源", "全部断电")
    _AUTO_SOURCES = frozenset({"pinesketch", "voice", "shake", "vision_auto"})
    _EXPLICIT_CONFIRM_SOURCES = frozenset({"touch_confirm", "web_confirm"})

    @classmethod
    def infer_category(cls, name: str = "", model: str = "", spec_type: str = "") -> str:
        blob = f"{name} {model} {spec_type}".lower()
        if any(k in blob for k in ("lock", "门锁", "智能锁")):
            return "lock"
        if any(k in blob for k in ("curtain", "窗帘", "blind")):
            return "curtain"
        if any(k in blob for k in ("aircondition", "air-condition", "空调", "ac")):
            return "ac"
        if any(k in blob for k in ("fan", "风扇", "循环扇")):
            return "fan"
        if any(k in blob for k in ("purifier", "净化器")):
            return "purifier"
        if any(k in blob for k in ("humidifier", "加湿器")):
            return "humidifier"
        if any(k in blob for k in ("outlet", "plug", "插座", "排插")):
            return "outlet"
        if any(k in blob for k in ("heater", "热水器", "取暖器", "暖风机")):
            return "heater"
        if any(k in blob for k in ("light", "lamp", "bulb", "台灯", "吸顶灯", "灯")):
            return "light"
        if any(k in blob for k in ("speaker", "sound", "音箱", "小爱")):
            return "speaker"
        return "other"

    @classmethod
    def classify_device(
        cls,
        name: str = "",
        model: str = "",
        category: str = "",
        spec_type: str = "",
    ) -> Tuple[str, str]:
        blob = f"{name} {model} {category} {spec_type}".lower()
        for kw in cls._BLOCKED_KEYWORDS:
            if kw in blob:
                return ("blocked", f"安防/高危设备（命中 {kw}），禁止自动触发")
        for kw in cls._CONFIRM_KEYWORDS:
            if kw in blob:
                return ("confirm", f"功率/敏感设备（命中 {kw}），需二次确认")
        return ("safe", "")

    @classmethod
    def classify_scene(cls, name: str = "") -> Tuple[str, str]:
        text = str(name or "").strip()
        for kw in cls._SCENE_BLOCKED:
            if kw in text:
                return ("blocked", f"高危安防场景（命中 {kw}），禁止自动触发")
        for kw in cls._SCENE_CONFIRM:
            if kw in text:
                return ("confirm", f"敏感全屋场景（命中 {kw}），需二次确认")
        return ("safe", "")

    @classmethod
    def evaluate(
        cls,
        risk_level: str,
        reason: str = "",
        *,
        confirmed: bool = False,
        source: str = "touch",
    ) -> Tuple[bool, str, bool, bool]:
        """返回 `(allowed, message, needs_confirm, blocked)`。"""
        lvl = (risk_level or "safe").lower()
        src = (source or "touch").lower()
        if lvl == "safe":
            return (True, "", False, False)
        if lvl == "confirm":
            if confirmed and src not in cls._AUTO_SOURCES:
                return (True, "", False, False)
            msg = reason or "敏感操作，请二次确认后执行"
            return (False, msg, True, False)
        # blocked：高危设备/场景绝不允许来自白纸/甩机/语音/视觉自动执行
        if src in cls._AUTO_SOURCES:
            return (False, reason or "高危设备禁止自动/远程快捷触发", False, True)
        if confirmed and src in cls._EXPLICIT_CONFIRM_SOURCES:
            return (True, "", False, False)
        return (False, reason or "高危设备受安全锁保护，需人工显式确认", True, True)


# ---------------------------------------------------------------------------
# MIoT-Spec 物模型解析与缓存
# ---------------------------------------------------------------------------


class MiotSpecResolver:
    """解析 `miot-spec.org` 物模型 JSON 并做本地轻量缓存。"""

    def __init__(
        self,
        cache_path: Optional[str | Path] = None,
        *,
        opener: Optional[Callable[..., Any]] = None,
        timeout_sec: float = 6.0,
    ) -> None:
        self.cache_path = Path(cache_path) if cache_path else None
        self._opener = opener
        self.timeout_sec = float(timeout_sec)
        self._cache: Dict[str, Dict[str, Tuple[int, int]]] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        if not self.cache_path or not self.cache_path.is_file():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for spec_type, mapping in raw.items():
                    if isinstance(mapping, dict):
                        parsed: Dict[str, Tuple[int, int]] = {}
                        for k, pair in mapping.items():
                            if isinstance(pair, list) and len(pair) == 2:
                                parsed[str(k)] = (int(pair[0]), int(pair[1]))
                        if parsed:
                            self._cache[str(spec_type)] = parsed
        except (OSError, ValueError, TypeError):
            pass

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            serial = {k: {pk: [pv[0], pv[1]] for pk, pv in v.items()} for k, v in self._cache.items()}
            self.cache_path.write_text(json.dumps(serial, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def parse_spec_json(spec_doc: Mapping[str, Any]) -> Dict[str, Tuple[int, int]]:
        """从 `miot-spec-v2` JSON 文档提取常用可写属性 `(siid, piid)` 映射。"""
        out: Dict[str, Tuple[int, int]] = {}
        services = spec_doc.get("services")
        if not isinstance(services, list):
            return out
        for svc in services:
            if not isinstance(svc, Mapping):
                continue
            siid = svc.get("iid")
            if not isinstance(siid, int):
                continue
            svc_type = str(svc.get("type") or "").lower()
            if "device-information" in svc_type:
                continue
            props = svc.get("properties")
            if not isinstance(props, list):
                continue
            for prop in props:
                if not isinstance(prop, Mapping):
                    continue
                piid = prop.get("iid")
                if not isinstance(piid, int):
                    continue
                access = prop.get("access") or []
                if isinstance(access, list) and "write" not in access and len(access) > 0:
                    continue
                ptype = str(prop.get("type") or "").lower()
                if ":on:" in ptype and "power" not in out:
                    out["power"] = (siid, piid)
                elif ":brightness:" in ptype and "brightness" not in out:
                    out["brightness"] = (siid, piid)
                elif ":color-temperature:" in ptype and "color_temp" not in out:
                    out["color_temp"] = (siid, piid)
                elif ":target-temperature:" in ptype and "temperature" not in out:
                    out["temperature"] = (siid, piid)
                elif ":fan-level:" in ptype and "fan_level" not in out:
                    out["fan_level"] = (siid, piid)
                elif ":motor-control:" in ptype and "curtain" not in out:
                    out["curtain"] = (siid, piid)
                elif ":target-position:" in ptype and "position" not in out:
                    out["position"] = (siid, piid)
        return out

    def resolve(self, spec_type: str, category: str = "other", *, fetch_online: bool = True) -> Dict[str, Tuple[int, int]]:
        if spec_type and spec_type in self._cache:
            return dict(self._cache[spec_type])
        if fetch_online and spec_type and spec_type.startswith("urn:miot-spec-v2:"):
            url = f"{MIOT_SPEC_INSTANCE_URL}?type={urllib.parse.quote(spec_type, safe=':')}"
            req = urllib.request.Request(url, headers={"User-Agent": MIJIA_USER_AGENT})
            try:
                if self._opener is not None:
                    with self._opener(req, timeout=self.timeout_sec) as resp:
                        doc = json.loads(resp.read().decode("utf-8"))
                else:
                    with urllib.request.urlopen(req, timeout=self.timeout_sec, context=_build_ssl_context()) as resp:
                        doc = json.loads(resp.read().decode("utf-8"))
                if isinstance(doc, dict):
                    parsed = self.parse_spec_json(doc)
                    if parsed:
                        self._cache[spec_type] = parsed
                        self._save_cache()
                        return dict(parsed)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                pass
        return dict(DEFAULT_SIID_MAP.get(category, {"power": (2, 1)}))


# ---------------------------------------------------------------------------
# 演示全屋（无账号/离线开箱即用）
# ---------------------------------------------------------------------------


def build_demo_home() -> Tuple[List[MijiaDevice], List[MijiaScene]]:
    devices = [
        MijiaDevice(
            did="demo_living_light",
            name="客厅吸顶灯",
            model="yeelink.light.ceiling10",
            room_name="客厅",
            home_id="demo_home",
            category="light",
            online=True,
            power_on=True,
            brightness=78,
            color_temp=4200,
            siid_map=dict(DEFAULT_SIID_MAP["light"]),
        ),
        MijiaDevice(
            did="demo_study_lamp",
            name="书房护眼台灯",
            model="philips.light.sread2",
            room_name="书房",
            home_id="demo_home",
            category="light",
            online=True,
            power_on=True,
            brightness=65,
            color_temp=4800,
            siid_map=dict(DEFAULT_SIID_MAP["light"]),
        ),
        MijiaDevice(
            did="demo_living_ac",
            name="客厅立式空调",
            model="xiaomi.aircondition.mc5",
            room_name="客厅",
            home_id="demo_home",
            category="ac",
            online=True,
            power_on=False,
            temperature=25.0,
            siid_map=dict(DEFAULT_SIID_MAP["ac"]),
        ),
        MijiaDevice(
            did="demo_bed_fan",
            name="卧室循环风扇",
            model="zhimi.fan.za5",
            room_name="卧室",
            home_id="demo_home",
            category="fan",
            online=True,
            power_on=False,
            fan_level=2,
            siid_map=dict(DEFAULT_SIID_MAP["fan"]),
        ),
        MijiaDevice(
            did="demo_living_curtain",
            name="客厅电动窗帘",
            model="lumi.curtain.v1",
            room_name="客厅",
            home_id="demo_home",
            category="curtain",
            online=True,
            power_on=True,
            curtain_open=True,
            siid_map=dict(DEFAULT_SIID_MAP["curtain"]),
        ),
        MijiaDevice(
            did="demo_desk_plug",
            name="桌面智能插座",
            model="cuco.plug.cp1",
            room_name="书房",
            home_id="demo_home",
            category="outlet",
            online=True,
            power_on=True,
            siid_map=dict(DEFAULT_SIID_MAP["outlet"]),
            risk_level="confirm",
            risk_reason="功率设备（插座），需二次确认",
        ),
        MijiaDevice(
            did="demo_front_lock",
            name="入户智能门锁",
            model="xiaomi.lock.pro",
            room_name="客厅",
            home_id="demo_home",
            category="lock",
            online=True,
            power_on=True,
            siid_map={},
            risk_level="blocked",
            risk_reason="安防/高危设备（门锁），禁止自动触发",
        ),
    ]
    scenes = [
        MijiaScene(scene_id="demo_scene_home", name="回家亮灯", home_id="demo_home", icon_kind="home"),
        MijiaScene(scene_id="demo_scene_movie", name="影院观影", home_id="demo_home", icon_kind="movie"),
        MijiaScene(scene_id="demo_scene_sleep", name="晚安关灯", home_id="demo_home", icon_kind="sleep"),
        MijiaScene(
            scene_id="demo_scene_away",
            name="离家全关",
            home_id="demo_home",
            icon_kind="away",
            risk_level="confirm",
            risk_reason="敏感全屋场景（离家），需二次确认",
        ),
    ]
    return devices, scenes


# ---------------------------------------------------------------------------
# 零依赖中文自然语言控全屋指令解析器
# ---------------------------------------------------------------------------


def parse_natural_command(
    text: str,
    devices: Sequence[MijiaDevice],
    scenes: Sequence[MijiaScene],
) -> Optional[Dict[str, Any]]:
    """将中文短句解析为单个设备或场景控制意图（不执行，由调用方过安全护栏）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    low = raw.lower()

    # 1. 优先精准匹配场景名或常见场景词
    for sc in scenes:
        if sc.name and sc.name in raw:
            return {"kind": "scene", "scene_id": sc.scene_id, "name": sc.name}
    scene_hints = (
        (("观影", "影院", "电影模式"), ("观影", "影院")),
        (("回家", "我回来了"), ("回家",)),
        (("晚安", "睡觉", "熄灯"), ("晚安", "关灯")),
        (("离家", "出门", "全关"), ("离家", "全关")),
    )
    for triggers, targets in scene_hints:
        if any(t in raw for t in triggers):
            sc = next((s for s in scenes if any(k in s.name for k in targets)), None)
            if sc is not None:
                return {"kind": "scene", "scene_id": sc.scene_id, "name": sc.name}

    # 2. 按房间 + 设备名/品类关键词打分选择最匹配设备
    cat_keywords: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        ("lock", ("门锁", "智能锁", "指纹锁", "开锁", "锁", "lock")),
        ("outlet", ("插座", "排插", "插线板", "plug", "outlet")),
        ("curtain", ("窗帘", "纱帘", "curtain")),
        ("ac", ("空调", "冷气", "暖气", "ac")),
        ("fan", ("风扇", "循环扇", "fan")),
        ("light", ("吸顶灯", "台灯", "吊灯", "灯带", "灯光", "灯", "lamp", "light")),
        ("heater", ("热水器", "取暖器", "暖风机", "heater")),
    )
    want_cat = ""
    for cat, kws in cat_keywords:
        if any(k in low for k in kws):
            want_cat = cat
            break

    best_dev: Optional[MijiaDevice] = None
    best_score = 0
    for dev in devices:
        score = 0
        if dev.name and dev.name in raw:
            score += 10
        if dev.room_name and dev.room_name in raw:
            score += 4
        if want_cat and dev.category == want_cat:
            score += 5
        if score > best_score:
            best_score = score
            best_dev = dev
    if best_dev is None or best_score < 4:
        return None

    # 3. 提取参数与动作
    if best_dev.category == "curtain":
        if any(k in raw for k in ("关", "合", "拉上", "闭合")):
            return {"kind": "device", "did": best_dev.did, "action": "curtain_close", "value": None}
        if any(k in raw for k in ("开", "拉开", "打开")):
            return {"kind": "device", "did": best_dev.did, "action": "curtain_open", "value": None}

    if best_dev.category == "light":
        m_pct = re.search(r"(\d{1,3})\s*(?:%|％|亮度)", raw)
        m_bri = re.search(r"亮度(?:调到|设为|到)?\s*(\d{1,3})", raw)
        if m_pct or m_bri:
            val = int((m_pct or m_bri).group(1))
            return {"kind": "device", "did": best_dev.did, "action": "set_brightness", "value": max(1, min(100, val))}
        if "调亮" in raw or "亮一点" in raw or "亮些" in raw:
            return {"kind": "device", "did": best_dev.did, "action": "delta_brightness", "value": 20}
        if "调暗" in raw or "暗一点" in raw or "暗些" in raw:
            return {"kind": "device", "did": best_dev.did, "action": "delta_brightness", "value": -20}

    if best_dev.category == "ac":
        m_tmp = re.search(r"(\d{2}(?:\.\d)?)\s*(?:度|°|c)", low)
        if m_tmp:
            val = float(m_tmp.group(1))
            return {"kind": "device", "did": best_dev.did, "action": "set_temp", "value": max(16.0, min(30.0, val))}
        if any(k in raw for k in ("降温", "低一点", "冷一点")):
            return {"kind": "device", "did": best_dev.did, "action": "delta_temp", "value": -1.0}
        if any(k in raw for k in ("升温", "高一点", "暖一点")):
            return {"kind": "device", "did": best_dev.did, "action": "delta_temp", "value": 1.0}

    if best_dev.category == "fan":
        m_lv = re.search(r"([1-4])\s*档", raw)
        if m_lv:
            return {"kind": "device", "did": best_dev.did, "action": "set_fan_level", "value": int(m_lv.group(1))}

    if any(k in raw for k in ("关闭", "关掉", "关上", "关")):
        return {"kind": "device", "did": best_dev.did, "action": "power_off", "value": None}
    if any(k in raw for k in ("打开", "开启", "开锁", "解锁", "开")):
        return {"kind": "device", "did": best_dev.did, "action": "power_on", "value": None}
    return {"kind": "device", "did": best_dev.did, "action": "toggle", "value": None}


# ---------------------------------------------------------------------------
# 统一米家业务门面
# ---------------------------------------------------------------------------


class MijiaBridge:
    """松果 CAM / PC 共用的零依赖米家 MIoT 门面（自动切换 `demo` 与 `live`）。"""

    def __init__(
        self,
        *,
        auth_path: str | Path = DEFAULT_MIJIA_AUTH,
        country: str = "cn",
        auto_load_session: bool = True,
        allow_fallback_auth: bool = True,
        opener: Optional[Callable[..., Any]] = None,
        timeout_sec: float = 10.0,
        spec_cache_path: Optional[str | Path] = None,
    ) -> None:
        self.auth_path = Path(auth_path)
        self.country = (country or "cn").strip().lower() or "cn"
        self._opener = opener
        self.timeout_sec = max(2.0, float(timeout_sec))
        self._lock = threading.RLock()
        self.session: Optional[MijiaSession] = None
        self.mode: str = "demo"
        self.devices: List[MijiaDevice] = []
        self.scenes: List[MijiaScene] = []
        self.shake_scene_id: str = "demo_scene_movie"
        self.last_ticket: Optional[QrLoginTicket] = None
        self.audit_log: Deque[Dict[str, Any]] = deque(maxlen=40)
        self._spec_resolver = MiotSpecResolver(
            spec_cache_path or (self.auth_path.parent / "miot_spec_cache.json"),
            opener=opener,
            timeout_sec=min(6.0, self.timeout_sec),
        )

        # 始终先填入演示全屋，保证离线与未扫码态零白屏开箱体验
        self.devices, self.scenes = build_demo_home()
        if auto_load_session:
            loaded = MijiaSession.load(self.auth_path, allow_fallback=allow_fallback_auth)
            if loaded is not None:
                self.session = loaded
                self.country = loaded.country or self.country
                self.mode = "live"
                self._append_audit("session_loaded", f"已加载本地米家会话 ({_mask_uid(loaded.user_id)})", True)

    @classmethod
    def from_config(cls, config: RuntimeConfig, **kwargs: Any) -> "MijiaBridge":
        return cls(
            auth_path=kwargs.pop("auth_path", config.mijia_auth_path or DEFAULT_MIJIA_AUTH),
            country=kwargs.pop("country", config.mijia_country or "cn"),
            **kwargs,
        )

    @property
    def api_origin(self) -> str:
        if self.country == "cn":
            return "https://api.io.mi.com"
        return f"https://{self.country}.api.io.mi.com"

    @property
    def is_live(self) -> bool:
        return self.mode == "live" and self.session is not None and self.session.is_valid()

    def _append_audit(self, event: str, message: str, ok: bool) -> None:
        with self._lock:
            self.audit_log.append(
                {
                    "ts": round(time.time(), 1),
                    "event": str(event),
                    "message": str(message),
                    "ok": bool(ok),
                }
            )

    def _open_url(self, req: urllib.request.Request, *, timeout: Optional[float] = None):
        t = self.timeout_sec if timeout is None else float(timeout)
        if self._opener is not None:
            return self._opener(req, timeout=t)
        return urllib.request.urlopen(req, timeout=t, context=_build_ssl_context())

    def _read_resp_bytes(self, resp: Any) -> bytes:
        raw = resp.read()
        encoding = ""
        headers = getattr(resp, "headers", None)
        if headers is not None and hasattr(headers, "get"):
            encoding = str(headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding or (len(raw) >= 2 and raw[:2] == b"\x1f\x8b"):
            try:
                return gzip.decompress(raw)
            except OSError:
                return raw
        return raw

    # ---------------- 扫码登录与静默续期 ----------------

    def start_qr_login(self, *, locale: str = "zh_CN") -> QrLoginTicket:
        """向小米 Passport 匿名初始化扫码登录二维码（零明文密码）。"""
        query = urllib.parse.urlencode(
            {
                "_group": "DEFAULT",
                "_qrsize": "240",
                "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
                "biz": "",
                "_hasLogo": "true",
                "sid": "xiaomiio",
                "showActiveX": "false",
                "needTheme": "false",
                "_locale": locale,
                "_dc": str(int(time.time() * 1000)),
            }
        )
        req = urllib.request.Request(
            f"{XIAOMI_LOGIN_URL}?{query}",
            method="GET",
            headers={"User-Agent": MIJIA_USER_AGENT},
        )
        with self._open_url(req, timeout=self.timeout_sec) as resp:
            raw = self._read_resp_bytes(resp).decode("utf-8", errors="replace")
        obj = strip_xiaomi_json_prefix(raw)
        if int(obj.get("code", -1)) != 0:
            raise RuntimeError(f"小米扫码登录初始化失败: {obj.get('desc') or obj.get('description') or obj.get('code')}")
        login_url = str(obj.get("loginUrl") or "").strip()
        lp_url = str(obj.get("lp") or "").strip()
        if not login_url or not lp_url:
            raise RuntimeError("小米扫码响应缺少 loginUrl 或 lp")
        if not (_is_trusted_xiaomi_host(login_url) and _is_trusted_xiaomi_host(lp_url)):
            raise ValueError("拒绝非小米官方域名的登录回调 URL")
        timeout_sec = max(30, min(600, int(obj.get("timeout") or 300)))
        now = time.time()
        ticket = QrLoginTicket(
            login_url=login_url,
            lp_url=lp_url,
            timeout_sec=timeout_sec,
            created_at=now,
            expires_at=now + timeout_sec,
        )
        with self._lock:
            self.last_ticket = ticket
        self._append_audit("qr_start", "已生成米家扫码登录二维码", True)
        return ticket

    def _exchange_service_token(self, location: str, nonce: Any, ssecurity: str) -> str:
        if not _is_trusted_xiaomi_host(location):
            raise ValueError("拒绝向非小米官方域名换取 serviceToken")
        client_sign = compute_client_sign(nonce, ssecurity)
        sep = "&" if "?" in location else "?"
        url = f"{location}{sep}clientSign={urllib.parse.quote(client_sign, safe='')}"
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": MIJIA_USER_AGENT})
        with self._open_url(req, timeout=self.timeout_sec) as resp:
            token = _extract_cookie_value(getattr(resp, "headers", None), "serviceToken")
            if not token:
                # 兜底读取部分代理/模拟实现放在 body 中的情况
                body = self._read_resp_bytes(resp).decode("utf-8", errors="ignore").strip()
                if body.startswith("{"):
                    try:
                        j = json.loads(body)
                        token = str(j.get("serviceToken") or "").strip()
                    except ValueError:
                        pass
        if not token:
            raise RuntimeError("未能从小米 STS 响应 Cookie 提取 serviceToken")
        return token

    def poll_qr_login(self, ticket: Optional[QrLoginTicket] = None, *, timeout_sec: float = 12.0) -> str:
        """执行一次长轮询，返回 `pending` / `success` / `expired` / `error`。"""
        tk = ticket or self.last_ticket
        if tk is None:
            return "error"
        if time.time() >= tk.expires_at:
            tk.status = "expired"
            tk.message = "二维码已过期，请刷新"
            return "expired"
        req = urllib.request.Request(tk.lp_url, method="GET", headers={"User-Agent": MIJIA_USER_AGENT})
        try:
            with self._open_url(req, timeout=max(2.0, float(timeout_sec))) as resp:
                raw = self._read_resp_bytes(resp).decode("utf-8", errors="replace")
        except (TimeoutError, urllib.error.URLError, OSError):
            tk.status = "pending"
            tk.message = "等待手机米家 App 扫码确认…"
            return "pending"

        try:
            obj = strip_xiaomi_json_prefix(raw)
        except ValueError:
            tk.status = "pending"
            return "pending"

        code = int(obj.get("code", -1))
        if code == 70016 or (code != 0 and not obj.get("serviceToken") and not obj.get("location")):
            tk.status = "pending"
            tk.message = "等待手机米家 App 扫码确认…"
            return "pending"

        user_id = str(obj.get("userId") or "").strip()
        c_user_id = str(obj.get("cUserId") or "").strip()
        ssecurity = str(obj.get("ssecurity") or "").strip()
        pass_token = str(obj.get("passToken") or "").strip()
        location = str(obj.get("location") or "").strip()
        nonce = obj.get("nonce")
        if not (user_id and ssecurity and location and nonce is not None):
            tk.status = "error"
            tk.message = "扫码响应缺少必要字段"
            return "error"

        try:
            service_token = self._exchange_service_token(location, nonce, ssecurity)
        except Exception as exc:
            tk.status = "error"
            tk.message = f"换取米家会话失败: {exc}"
            self._append_audit("qr_error", tk.message, False)
            return "error"

        sess = MijiaSession(
            user_id=user_id,
            c_user_id=c_user_id,
            ssecurity=ssecurity,
            service_token=service_token,
            pass_token=pass_token,
            device_id=self.session.device_id if self.session and self.session.device_id else secrets.token_hex(8),
            country=self.country,
            updated_at=time.time(),
        )
        sess.save(self.auth_path)
        with self._lock:
            self.session = sess
            self.mode = "live"
            tk.status = "success"
            tk.message = f"米家已绑定（{_mask_uid(user_id)}）"
        self._append_audit("qr_success", tk.message, True)
        return "success"

    def refresh_session(self) -> bool:
        """使用 `passToken` 静默换新 `serviceToken`。"""
        sess = self.session
        if sess is None or not (sess.user_id and sess.pass_token):
            return False
        cookie = f"userId={sess.user_id}; passToken={sess.pass_token}; deviceId={sess.device_id or 'pinespark'}"
        req = urllib.request.Request(
            f"{XIAOMI_SERVICE_LOGIN_URL}?sid=xiaomiio&_json=true",
            method="GET",
            headers={"User-Agent": MIJIA_USER_AGENT, "Cookie": cookie},
        )
        try:
            with self._open_url(req, timeout=self.timeout_sec) as resp:
                raw = self._read_resp_bytes(resp).decode("utf-8", errors="replace")
            obj = strip_xiaomi_json_prefix(raw)
            location = str(obj.get("location") or "").strip()
            ssecurity = str(obj.get("ssecurity") or sess.ssecurity).strip()
            nonce = obj.get("nonce")
            if not (location and ssecurity and nonce is not None):
                return False
            new_token = self._exchange_service_token(location, nonce, ssecurity)
            with self._lock:
                sess.ssecurity = ssecurity
                sess.service_token = new_token
                if obj.get("passToken"):
                    sess.pass_token = str(obj["passToken"]).strip()
                sess.updated_at = time.time()
                sess.save(self.auth_path)
            self._append_audit("session_refresh", "米家会话已静默续期", True)
            return True
        except Exception:
            self._append_audit("session_refresh", "米家会话续期失败，请重新扫码", False)
            return False

    def logout(self) -> None:
        """清除内存与本地保存的米家会话，优雅切回演示全屋模式。"""
        with self._lock:
            self.session = None
            self.mode = "demo"
            self.last_ticket = None
            self.devices, self.scenes = build_demo_home()
            self.shake_scene_id = "demo_scene_movie"
        try:
            if self.auth_path.is_file():
                self.auth_path.unlink()
        except OSError:
            pass
        self._append_audit("logout", "已退出米家账号并切回演示全屋", True)

    # ---------------- 加密 API 调用 ----------------

    def api_post(self, path: str, payload: Mapping[str, Any], *, _retried: bool = False) -> Dict[str, Any]:
        sess = self.session
        if sess is None or not sess.is_valid():
            raise RuntimeError("当前未登录米家账号")
        clean_path = path if path.startswith("/") else f"/{path}"
        if not clean_path.startswith("/app/"):
            full_uri = f"{self.api_origin}/app{clean_path}"
        else:
            full_uri = f"{self.api_origin}{clean_path}"

        nonce = generate_nonce()
        signed_nonce = generate_signed_nonce(sess.ssecurity, nonce)
        plain_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        enc_params = build_enc_params(full_uri, "POST", sess.ssecurity, nonce, {"data": plain_json})
        body_bytes = urllib.parse.urlencode(enc_params).encode("utf-8")

        cookie = (
            f"userId={sess.user_id}; serviceToken={sess.service_token}; "
            f"deviceId={sess.device_id or 'pinespark'}; channel=MI_APP_STORE"
        )
        req = urllib.request.Request(
            full_uri,
            data=body_bytes,
            method="POST",
            headers={
                "User-Agent": MIJIA_USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": cookie,
                "miot-encrypt-algorithm": "ENCRYPT-RC4",
                "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
                "MIOT-ACCEPT-ENCODING": "GZIP",
            },
        )
        try:
            with self._open_url(req, timeout=self.timeout_sec) as resp:
                raw_text = self._read_resp_bytes(resp).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and not _retried and self.refresh_session():
                return self.api_post(path, payload, _retried=True)
            raise

        data = decrypt_enc_response(signed_nonce, raw_text)
        if int(data.get("code", 0)) in (401, -4001001) and not _retried and self.refresh_session():
            return self.api_post(path, payload, _retried=True)
        return data

    # ---------------- 家庭 / 设备 / 场景同步 ----------------

    def sync_home(self, *, fetch_specs: bool = False, fetch_states: bool = True) -> Tuple[List[MijiaDevice], List[MijiaScene]]:
        """在线态拉取真实米家家庭、房间、设备与手动场景；演示态直接返回内置数据。"""
        if not self.is_live:
            return (list(self.devices), list(self.scenes))

        home_resp = self.api_post("/v2/homeroom/gethome", {"fg": True, "fetch_share": True, "limit": 100})
        homes = ((home_resp.get("result") or {}).get("homelist") or []) if isinstance(home_resp, dict) else []
        room_by_did: Dict[str, str] = {}
        home_ids: List[str] = []
        for h in homes:
            if not isinstance(h, Mapping):
                continue
            hid = str(h.get("id") or "").strip()
            if hid:
                home_ids.append(hid)
            for room in (h.get("roomlist") or []):
                if not isinstance(room, Mapping):
                    continue
                rname = str(room.get("name") or "未分配").strip() or "未分配"
                for did in (room.get("dids") or []):
                    room_by_did[str(did)] = rname

        dev_resp = self.api_post(
            "/v2/home/home_device_list",
            {"getVirtualModel": False, "getHuamiDevices": 0},
        )
        raw_devs = ((dev_resp.get("result") or {}).get("list") or []) if isinstance(dev_resp, dict) else []
        devices: List[MijiaDevice] = []
        for item in raw_devs:
            if not isinstance(item, Mapping):
                continue
            did = str(item.get("did") or "").strip()
            name = str(item.get("name") or did).strip()
            if not did:
                continue
            model = str(item.get("model") or "").strip()
            spec_type = str(item.get("spec_type") or "").strip()
            cat = MijiaSafetyGuard.infer_category(name, model, spec_type)
            risk_lvl, risk_reason = MijiaSafetyGuard.classify_device(name, model, cat, spec_type)
            siid_map = self._spec_resolver.resolve(spec_type, cat, fetch_online=fetch_specs)
            devices.append(
                MijiaDevice(
                    did=did,
                    name=name,
                    model=model,
                    room_name=room_by_did.get(did, "其他房间"),
                    home_id=home_ids[0] if home_ids else "",
                    category=cat,
                    online=bool(item.get("isOnline", True)),
                    spec_type=spec_type,
                    power_on=False,
                    brightness=80 if cat == "light" else None,
                    temperature=25.0 if cat == "ac" else None,
                    fan_level=2 if cat == "fan" else None,
                    curtain_open=True if cat == "curtain" else None,
                    siid_map=siid_map,
                    risk_level=risk_lvl,
                    risk_reason=risk_reason,
                )
            )

        scenes: List[MijiaScene] = []
        for hid in home_ids[:3]:
            for api_ep in (
                "/appgateway/miot/appsceneservice/AppSceneService/GetCommonUsedSceneList",
                "/appgateway/miot/appsceneservice/AppSceneService/GetSceneList",
            ):
                try:
                    sc_resp = self.api_post(api_ep, {"home_id": int(hid) if hid.isdigit() else hid})
                    res = sc_resp.get("result") or {}
                    raw_scenes = res.get("scene_info_list") if isinstance(res, dict) else []
                    if raw_scenes:
                        for sc in raw_scenes:
                            if not isinstance(sc, Mapping):
                                continue
                            sid = str(sc.get("scene_id") or sc.get("us_id") or "").strip()
                            sname = str(sc.get("name") or sid).strip()
                            if not sid:
                                continue
                            rlvl, rreason = MijiaSafetyGuard.classify_scene(sname)
                            scenes.append(MijiaScene(scene_id=sid, name=sname, home_id=hid, risk_level=rlvl, risk_reason=rreason))
                        break
                except Exception:
                    continue

        with self._lock:
            self.devices = devices
            self.scenes = scenes
            if scenes and not any(s.scene_id == self.shake_scene_id for s in scenes):
                safe_first = next((s.scene_id for s in scenes if s.risk_level == "safe"), "")
                self.shake_scene_id = safe_first
        updated_states = 0
        if fetch_states and devices:
            try:
                updated_states = self.sync_device_states()
            except Exception:
                updated_states = 0
        self._append_audit(
            "sync_home",
            f"已同步 {len(devices)} 台设备、{len(scenes)} 个场景（回读 {updated_states} 项状态）",
            True,
        )
        return (list(devices), list(scenes))

    def sync_device_states(self, *, batch_size: int = 15) -> int:
        """在线态分批调用 `/miotspec/prop/get` 批量回读真实设备属性状态（跳过高危 `blocked`）。"""
        if not self.is_live:
            return 0
        queries: List[Dict[str, Any]] = []
        reverse_idx: Dict[Tuple[str, int, int], Tuple[MijiaDevice, str]] = {}
        with self._lock:
            for dev in self.devices:
                if not dev.online or dev.risk_level == "blocked":
                    continue
                for prop_key in ("power", "brightness", "temperature", "fan_level", "curtain"):
                    pair = dev.siid_map.get(prop_key) or DEFAULT_SIID_MAP.get(dev.category, {}).get(prop_key)
                    if pair is None:
                        continue
                    siid, piid = int(pair[0]), int(pair[1])
                    queries.append({"did": dev.did, "siid": siid, "piid": piid})
                    reverse_idx[(dev.did, siid, piid)] = (dev, prop_key)
        if not queries:
            return 0

        updated = 0
        step = max(1, int(batch_size))
        for i in range(0, len(queries), step):
            chunk = queries[i : i + step]
            resp = self.api_post("/miotspec/prop/get", {"params": chunk})
            results = resp.get("result") if isinstance(resp, dict) else None
            if not isinstance(results, list):
                continue
            with self._lock:
                for row in results:
                    if not isinstance(row, Mapping) or int(row.get("code", -1)) != 0:
                        continue
                    val = row.get("value")
                    if val is None:
                        continue
                    key = (str(row.get("did") or ""), int(row.get("siid", -1)), int(row.get("piid", -1)))
                    target = reverse_idx.get(key)
                    if target is None:
                        continue
                    dev, prop_key = target
                    try:
                        # 只读回读严格按属性本身更新，绝不让 brightness/temperature 回读覆盖真实 power_on 状态
                        if prop_key == "power":
                            dev.power_on = bool(val)
                        elif prop_key == "brightness":
                            dev.brightness = int(val)
                        elif prop_key == "temperature":
                            dev.temperature = float(val)
                        elif prop_key == "fan_level":
                            dev.fan_level = int(val)
                        elif prop_key == "curtain":
                            dev.curtain_open = bool(int(val) != 0)
                        updated += 1
                    except (TypeError, ValueError):
                        continue
        if updated > 0:
            self._append_audit("prop_get", f"已回读 {updated} 项真实设备状态", True)
        return updated

    def execute_natural_command(
        self,
        text: str,
        *,
        confirmed: bool = False,
        source: str = "web",
    ) -> MijiaActionResult:
        """零依赖中文自然语言控全屋（100% 强制经过 `MijiaSafetyGuard` 安全护栏）。"""
        with self._lock:
            parsed = parse_natural_command(text, self.devices, self.scenes)
        if parsed is None:
            return MijiaActionResult(False, f"未听懂指令：{text}（试试：客厅灯 40% / 影院观影 / 空调 24度）", mode=self.mode)
        if parsed["kind"] == "scene":
            return self.run_scene(str(parsed["scene_id"]), confirmed=confirmed, source=source)
        return self.control_device(
            str(parsed["did"]),
            str(parsed["action"]),
            parsed.get("value"),
            confirmed=confirmed,
            source=source,
        )

    def apply_mood_preset(self, mood_key: str, *, source: str = "pinemood") -> MijiaActionResult:
        """氛围与哨兵联动预设（严格仅操作 `risk_level == 'safe'` 的灯/窗帘/风扇，绝不触碰门锁/插座）。"""
        key = (mood_key or "").strip().lower()
        presets: Dict[str, Tuple[str, Optional[int], Optional[bool], bool]] = {
            # mood_key -> (中文标签, 安全灯亮度|None=关灯, 窗帘是否拉开|None=不动, 安全灯是否开启)
            "relax": ("舒缓减压", 45, False, True),
            "party": ("活力派对", 90, True, True),
            "focus": ("专注护眼", 75, None, True),
            "sleep": ("静谧助眠", None, False, False),
            "alert": ("哨兵警示", 100, True, True),
        }
        if key not in presets:
            return MijiaActionResult(False, f"未知氛围预设: {mood_key}", blocked=True, mode=self.mode)
        label, target_bri, target_curtain, light_on = presets[key]
        touched: List[str] = []
        with self._lock:
            safe_devs = [d for d in self.devices if d.risk_level == "safe"]
        for dev in safe_devs:
            if dev.category == "light":
                if light_on and target_bri is not None:
                    res = self.control_device(dev.did, "set_brightness", target_bri, source=source)
                else:
                    res = self.control_device(dev.did, "power_off", source=source)
                if res.ok:
                    touched.append(dev.name)
            elif dev.category == "curtain" and target_curtain is not None:
                res = self.control_device(
                    dev.did,
                    "curtain_open" if target_curtain else "curtain_close",
                    source=source,
                )
                if res.ok:
                    touched.append(dev.name)
        tag = "" if self.is_live else "（演示）"
        summary = f"氛围「{label}」已联动 {len(touched)} 台安全设备{tag}"
        self._append_audit("mood_preset", summary, True)
        return MijiaActionResult(True, summary, mode=self.mode)

    # ---------------- 查询与安全控制 ----------------

    def get_device(self, did: str) -> Optional[MijiaDevice]:
        with self._lock:
            return next((d for d in self.devices if d.did == did), None)

    def get_scene(self, scene_id: str) -> Optional[MijiaScene]:
        with self._lock:
            return next((s for s in self.scenes if s.scene_id == scene_id), None)

    def rooms(self) -> List[str]:
        seen: List[str] = []
        with self._lock:
            for d in self.devices:
                if d.room_name not in seen:
                    seen.append(d.room_name)
        return seen

    def set_shake_scene(self, scene_id: str) -> MijiaActionResult:
        if not scene_id:
            with self._lock:
                self.shake_scene_id = ""
            return MijiaActionResult(True, "已清空甩机快捷场景", mode=self.mode)
        sc = self.get_scene(scene_id)
        if sc is None:
            return MijiaActionResult(False, f"未找到场景: {scene_id}", mode=self.mode)
        if sc.risk_level != "safe":
            return MijiaActionResult(
                False,
                "甩机仅允许绑定安全场景（已拒绝敏感/高危场景）",
                blocked=(sc.risk_level == "blocked"),
                needs_confirm=(sc.risk_level == "confirm"),
                risk_level=sc.risk_level,
                scene_id=sc.scene_id,
                mode=self.mode,
            )
        with self._lock:
            self.shake_scene_id = sc.scene_id
        self._append_audit("shake_bind", f"甩机已绑定场景：{sc.name}", True)
        return MijiaActionResult(True, f"甩机触发已绑定：{sc.name}", scene_id=sc.scene_id, mode=self.mode)

    def _compute_prop_update(self, dev: MijiaDevice, action: str, value: Any) -> Tuple[str, Any, str]:
        act = (action or "toggle").strip().lower()
        if act == "toggle":
            nxt = not dev.power_on
            return ("power", nxt, f"{'打开' if nxt else '关闭'}{dev.name}")
        if act == "power_on":
            return ("power", True, f"打开{dev.name}")
        if act == "power_off":
            return ("power", False, f"关闭{dev.name}")
        if act == "set_brightness":
            v = max(1, min(100, int(value if value is not None else 80)))
            return ("brightness", v, f"{dev.name} 亮度 {v}%")
        if act == "delta_brightness":
            cur = int(dev.brightness if dev.brightness is not None else 50)
            v = max(1, min(100, cur + int(value if value is not None else 15)))
            return ("brightness", v, f"{dev.name} 亮度 {v}%")
        if act == "set_temp":
            v = max(16.0, min(30.0, round(float(value if value is not None else 25.0), 1)))
            return ("temperature", v, f"{dev.name} 温度 {v:g}°C")
        if act == "delta_temp":
            cur = float(dev.temperature if dev.temperature is not None else 25.0)
            v = max(16.0, min(30.0, round(cur + float(value if value is not None else 1.0), 1)))
            return ("temperature", v, f"{dev.name} 温度 {v:g}°C")
        if act == "set_fan_level":
            v = max(1, min(4, int(value if value is not None else 2)))
            return ("fan_level", v, f"{dev.name} 风速 {v} 档")
        if act == "curtain_open":
            return ("curtain", 2, f"打开{dev.name}")
        if act == "curtain_close":
            return ("curtain", 0, f"关闭{dev.name}")
        raise ValueError(f"不支持的设备动作: {action!r}")

    def _apply_local_device_state(self, dev: MijiaDevice, prop_key: str, prop_val: Any) -> None:
        if prop_key == "power":
            dev.power_on = bool(prop_val)
        elif prop_key == "brightness":
            dev.brightness = int(prop_val)
            dev.power_on = True
        elif prop_key == "temperature":
            dev.temperature = float(prop_val)
            dev.power_on = True
        elif prop_key == "fan_level":
            dev.fan_level = int(prop_val)
            dev.power_on = True
        elif prop_key == "curtain":
            dev.curtain_open = bool(int(prop_val) != 0)
            dev.power_on = dev.curtain_open

    def control_device(
        self,
        did: str,
        action: str,
        value: Any = None,
        *,
        confirmed: bool = False,
        source: str = "touch",
    ) -> MijiaActionResult:
        dev = self.get_device(did)
        if dev is None:
            return MijiaActionResult(False, f"未找到设备: {did}", device_id=did, mode=self.mode)

        allowed, msg, needs_confirm, blocked = MijiaSafetyGuard.evaluate(
            dev.risk_level, dev.risk_reason, confirmed=confirmed, source=source
        )
        if not allowed:
            self._append_audit("safety_intercept", f"拦截 {dev.name}：{msg}", False)
            return MijiaActionResult(
                False,
                msg,
                needs_confirm=needs_confirm,
                blocked=blocked,
                risk_level=dev.risk_level,
                device_id=dev.did,
                mode=self.mode,
            )

        prop_key, prop_val, desc = self._compute_prop_update(dev, action, value)
        if self.is_live:
            pair = dev.siid_map.get(prop_key) or DEFAULT_SIID_MAP.get(dev.category, {}).get(prop_key)
            if pair is None:
                return MijiaActionResult(
                    False,
                    f"{dev.name} 暂未匹配 {prop_key} 物模型属性",
                    risk_level=dev.risk_level,
                    device_id=dev.did,
                    mode=self.mode,
                )
            siid, piid = pair
            try:
                resp = self.api_post(
                    "/miotspec/prop/set",
                    {"params": [{"did": dev.did, "siid": siid, "piid": piid, "value": prop_val}]},
                )
                code = int(resp.get("code", -1))
                if code != 0:
                    err = f"米家下发失败 (code={code})"
                    self._append_audit("device_error", f"{dev.name}: {err}", False)
                    return MijiaActionResult(False, err, risk_level=dev.risk_level, device_id=dev.did, mode=self.mode)
            except Exception as exc:
                err = f"米家通信失败: {exc}"
                self._append_audit("device_error", f"{dev.name}: {err}", False)
                return MijiaActionResult(False, err, risk_level=dev.risk_level, device_id=dev.did, mode=self.mode)

        with self._lock:
            self._apply_local_device_state(dev, prop_key, prop_val)
        tag = "" if self.is_live else "（演示）"
        ok_msg = f"{desc}{tag}"
        self._append_audit("device_control", ok_msg, True)
        return MijiaActionResult(True, ok_msg, risk_level=dev.risk_level, device_id=dev.did, mode=self.mode)

    def run_scene(
        self,
        scene_id: str,
        *,
        confirmed: bool = False,
        source: str = "touch",
    ) -> MijiaActionResult:
        sc = self.get_scene(scene_id)
        if sc is None:
            return MijiaActionResult(False, f"未找到场景: {scene_id}", scene_id=scene_id, mode=self.mode)

        allowed, msg, needs_confirm, blocked = MijiaSafetyGuard.evaluate(
            sc.risk_level, sc.risk_reason, confirmed=confirmed, source=source
        )
        if not allowed:
            self._append_audit("safety_intercept", f"拦截场景 {sc.name}：{msg}", False)
            return MijiaActionResult(
                False,
                msg,
                needs_confirm=needs_confirm,
                blocked=blocked,
                risk_level=sc.risk_level,
                scene_id=sc.scene_id,
                mode=self.mode,
            )

        if self.is_live:
            try:
                resp = self.api_post(
                    "/appgateway/miot/appsceneservice/AppSceneService/RunScene",
                    {"scene_id": int(sc.scene_id) if sc.scene_id.isdigit() else sc.scene_id, "trigger_key": "user.click"},
                )
                code = int(resp.get("code", -1))
                if code != 0:
                    err = f"场景执行失败 (code={code})"
                    self._append_audit("scene_error", f"{sc.name}: {err}", False)
                    return MijiaActionResult(False, err, risk_level=sc.risk_level, scene_id=sc.scene_id, mode=self.mode)
            except Exception as exc:
                err = f"场景通信失败: {exc}"
                self._append_audit("scene_error", f"{sc.name}: {err}", False)
                return MijiaActionResult(False, err, risk_level=sc.risk_level, scene_id=sc.scene_id, mode=self.mode)
        else:
            # 演示全屋联动更新对应设备状态，方便评委直观看到场景变化
            with self._lock:
                sname = sc.name
                for dev in self.devices:
                    if dev.risk_level == "blocked":
                        continue
                    if "观影" in sname or "影院" in sname:
                        if dev.category == "light":
                            dev.power_on = True
                            dev.brightness = 20
                        elif dev.category == "curtain":
                            dev.curtain_open = False
                            dev.power_on = False
                    elif "回家" in sname:
                        if dev.category == "light":
                            dev.power_on = True
                            dev.brightness = 85
                        elif dev.category == "curtain":
                            dev.curtain_open = True
                            dev.power_on = True
                    elif "晚安" in sname:
                        if dev.category == "light":
                            dev.power_on = False
                    elif "离家" in sname:
                        if dev.category in ("light", "ac", "fan", "outlet"):
                            dev.power_on = False
                        elif dev.category == "curtain":
                            dev.curtain_open = False
                            dev.power_on = False

        tag = "" if self.is_live else "（演示）"
        ok_msg = f"已执行场景：{sc.name}{tag}"
        self._append_audit("scene_run", ok_msg, True)
        return MijiaActionResult(True, ok_msg, risk_level=sc.risk_level, scene_id=sc.scene_id, mode=self.mode)

    def execute_safe_shortcut(self, shortcut_id: str, *, source: str = "pinesketch") -> MijiaActionResult:
        """供 `PineSketch` 白纸遥控与快捷动作调用（严格仅匹配 `safe` 设备或场景）。"""
        sid = (shortcut_id or "").strip().lower()
        cat_map = {
            "light_toggle": "light",
            "fan_toggle": "fan",
            "ac_toggle": "ac",
            "curtain_toggle": "curtain",
        }
        if sid in cat_map:
            want_cat = cat_map[sid]
            with self._lock:
                dev = next((d for d in self.devices if d.category == want_cat and d.risk_level == "safe"), None)
            if dev is None:
                return MijiaActionResult(False, f"未找到可安全直控的 {want_cat} 设备", mode=self.mode)
            if want_cat == "curtain":
                act = "curtain_close" if dev.curtain_open else "curtain_open"
            else:
                act = "toggle"
            return self.control_device(dev.did, act, source=source)

        scene_kw_map = {
            "scene_home": ("回家", "亮灯", "早安"),
            "scene_movie": ("观影", "影院", "电影"),
            "scene_sleep": ("晚安", "关灯", "睡眠"),
        }
        if sid in scene_kw_map:
            kws = scene_kw_map[sid]
            with self._lock:
                sc = next(
                    (s for s in self.scenes if s.risk_level == "safe" and any(k in s.name for k in kws)),
                    None,
                )
            if sc is None:
                return MijiaActionResult(False, f"未找到安全场景 ({sid})", mode=self.mode)
            return self.run_scene(sc.scene_id, source=source)

        return MijiaActionResult(False, f"未授权的米家快捷动作: {shortcut_id}", blocked=True, mode=self.mode)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            ticket = self.last_ticket
            return {
                "mode": self.mode,
                "is_live": self.is_live,
                "country": self.country,
                "session": self.session.safe_summary() if self.session else {"valid": False, "user_id_masked": ""},
                "rooms": self.rooms(),
                "devices": [d.to_dict() for d in self.devices],
                "scenes": [s.to_dict() for s in self.scenes],
                "shake_scene_id": self.shake_scene_id,
                "qr": (
                    {
                        "status": ticket.status,
                        "message": ticket.message,
                        "login_url": ticket.login_url,
                        "remaining_sec": ticket.remaining_sec(),
                        "timeout_sec": ticket.timeout_sec,
                    }
                    if ticket is not None
                    else None
                ),
                "audit_log": list(self.audit_log),
            }
