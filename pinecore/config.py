"""零硬编码运行时配置加载与板端权威常量。

密钥加载优先级：
1. 环境变量（`PINESPARK_MAP_API_KEY` / `MODELBEST_API_KEY` 等）
2. `/root/pinea-one/.pinea_app.json`（只读 `map_api_key`、`hub_*` 等）
3. `/root/o5_config.json`（只读 `foreground.apiKey` / `background.apiKey`）
4. 无密钥时返回空串，由调用方优雅进入离线态或提示配置。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import urlsplit

DEFAULT_PINEA_CONFIG = "/root/pinea-one/.pinea_app.json"
DEFAULT_O5_CONFIG = "/root/o5_config.json"
DEFAULT_MODELBEST_BINDING = "/root/.config/modelbest/binding.json"
DEFAULT_MODELBEST_KEY = "/root/.config/modelbest/device_p256.pem"
DEFAULT_MIJIA_AUTH = "/root/.config/pinespark/mijia_auth.json"
BUSY_LOCK_PATH = "/maixapp/modelbest/run/busy"
FONT_PATH = "/maixapp/share/font/SourceHanSansCN-Regular.otf"
BACKUP_DIR = "/root/pinespark_backup"
LOCAL_TOOL_SERVER_URL = "http://127.0.0.1:18781"

# 已在松果 CAM 真机 `/root/models/` 核实的模型路径
MODEL_PATHS: Dict[str, str] = {
    "yolo26_depth": "/root/models/yolo26n_depth_640x480.mud",
    "depth_anything": "/root/models/depth_anything_v2_vits.mud",
    "melotts_zh": "/root/models/melotts/melotts-zh.mud",
    "yolo11n_pose": "/root/models/yolo11n_pose.mud",
    "yolo_world_4": "/root/models/yolo-world_4_class.mud",
    "yolo_world_1": "/root/models/yolo-world_1_class.mud",
    "hand_landmarks": "/root/models/hand_landmarks.mud",
    "face_landmarks": "/root/models/face_landmarks.mud",
    "face_emotion": "/root/models/face_emotion.mud",
    "yolov8n_face": "/root/models/yolov8n_face.mud",
    "mixformer_v2": "/root/models/mixformer_v2.mud",
    "yolo11n_seg": "/root/models/yolo11n_seg.mud",
    "pp_ocr": "/root/models/pp_ocr.mud",
    "pp_ocr_320": "/root/models/pp_ocr_320x224.mud",
}

# 已通过真机 GET https://api.modelbest.cn/v1/models 实测核实的模型 ID
# 注意：OCR 真实模型 ID 为小写 minicpm-v-ocr-1.0（另有 minicpm-v-ocr-jev）
MAP_MODELS: Dict[str, str] = {
    "vision_pro": "MiniCPM-V-4.7-35B-A3B",
    "vision_fast": "MiniCPM-V-4.7-1B",
    "ocr": "minicpm-v-ocr-1.0",
    "ocr_jev": "minicpm-v-ocr-jev",
    "speech": "VoxCPM2",
    "omni": "MiniCPM-o-5.5",
    "text_fast": "MiniCPM5-2B",
}

MAP_ENVIRONMENTS: Dict[str, Tuple[str, str]] = {
    # name -> (portal_origin, api_origin)
    "prod": ("https://platform.modelbest.cn", "https://api.modelbest.cn"),
    "dev": ("https://platform-dev.modelbest.co", "https://platform-dev.modelbest.co"),
}

_SENSITIVE_KEYWORDS = ("key", "token", "secret", "pass", "auth", "cookie")


@dataclass(frozen=True)
class RuntimeConfig:
    """运行期统一配置快照（禁止在源码或日志中打印明文密钥）。"""

    map_env: str = "prod"
    map_api_origin: str = "https://api.modelbest.cn"
    map_portal_origin: str = "https://platform.modelbest.cn"
    map_api_key: str = ""
    map_key_source: str = "none"
    has_device_binding: bool = False
    hub_url: str = ""
    hub_token: str = ""
    lx04_bridge_url: str = ""
    tts_enabled: bool = True
    home_ssids: Tuple[str, ...] = field(default_factory=tuple)
    o5_ws_endpoint: str = ""
    o5_bg_endpoint: str = ""
    busy_lock_path: str = BUSY_LOCK_PATH
    font_path: str = FONT_PATH
    local_tool_server_url: str = LOCAL_TOOL_SERVER_URL
    notify_local_tool_server: bool = False
    mijia_auth_path: str = ""
    mijia_country: str = "cn"

    @property
    def allowed_map_hosts(self) -> Tuple[str, ...]:
        """当前 MAP 环境允许请求的 HTTPS host 白名单。"""
        hosts = []
        for origin in (self.map_portal_origin, self.map_api_origin):
            netloc = urlsplit(origin).netloc.lower()
            if netloc and netloc not in hosts:
                hosts.append(netloc)
        return tuple(hosts)

    @property
    def has_map_key(self) -> bool:
        return bool(self.map_api_key.strip())

    def safe_summary(self) -> Dict[str, Any]:
        """返回可安全写入日志的脱敏配置摘要。"""
        return {
            "map_env": self.map_env,
            "map_portal_origin": self.map_portal_origin,
            "map_api_origin": self.map_api_origin,
            "map_key_source": self.map_key_source,
            "map_api_key": mask_secret(self.map_api_key),
            "has_device_binding": self.has_device_binding,
            "hub_url": self.hub_url,
            "hub_token": mask_secret(self.hub_token),
            "lx04_bridge_url": self.lx04_bridge_url,
            "tts_enabled": self.tts_enabled,
            "home_ssids_count": len(self.home_ssids),
            "busy_lock_path": self.busy_lock_path,
            "font_path": self.font_path,
            "mijia_country": self.mijia_country,
            "mijia_auth_configured": bool(self.mijia_auth_path and Path(self.mijia_auth_path).is_file()),
        }


def mask_secret(value: str) -> str:
    """将密钥脱敏为长度标记，避免任何部分泄露。"""
    text = (value or "").strip()
    if not text:
        return ""
    return f"<REDACTED:{len(text)}>"


def _redact_url_query(value: str) -> str:
    """若字符串是含敏感 query 参数的 URL，则对参数值脱敏。"""
    if "?" not in value or "://" not in value:
        return value
    parts = urlsplit(value)
    if not parts.query:
        return value
    pairs = []
    changed = False
    for item in parts.query.split("&"):
        if "=" not in item:
            pairs.append(item)
            continue
        k, v = item.split("=", 1)
        if any(word in k.lower() for word in _SENSITIVE_KEYWORDS):
            pairs.append(f"{k}={mask_secret(v)}")
            changed = True
        else:
            pairs.append(item)
    if not changed:
        return value
    return f"{parts.scheme}://{parts.netloc}{parts.path}?{'&'.join(pairs)}" + (f"#{parts.fragment}" if parts.fragment else "")


def redact_dict(data: Any, *, depth: int = 0) -> Any:
    """递归脱敏字典/列表中的敏感字段与 URL 查询参数，适合调试日志。"""
    if depth > 6:
        return "..."
    if isinstance(data, Mapping):
        out: Dict[str, Any] = {}
        for k, v in data.items():
            ks = str(k)
            if any(word in ks.lower() for word in _SENSITIVE_KEYWORDS):
                out[ks] = mask_secret(v) if isinstance(v, str) else "<REDACTED>"
            else:
                out[ks] = redact_dict(v, depth=depth + 1)
        return out
    if isinstance(data, (list, tuple)):
        return [redact_dict(item, depth=depth + 1) for item in data]
    if isinstance(data, str):
        return _redact_url_query(data)
    return data


def _read_json_safe(path: Path) -> Dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _as_bool(raw: Optional[str], default: bool) -> bool:
    if raw is None:
        return default
    norm = raw.strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    return default


def _normalize_origin(raw: str, fallback: str) -> str:
    text = (raw or "").strip().rstrip("/")
    if not text:
        return fallback
    parts = urlsplit(text)
    if parts.scheme not in ("https", "http") or not parts.netloc:
        return fallback
    # 剥离尾随 /v1 等路径，仅保留 origin
    return f"{parts.scheme}://{parts.netloc}"


def load_config(
    *,
    env: Optional[Mapping[str, str]] = None,
    pinea_config_path: Optional[str | Path] = None,
    o5_config_path: Optional[str | Path] = None,
    binding_path: Optional[str | Path] = None,
    device_key_path: Optional[str | Path] = None,
) -> RuntimeConfig:
    """按环境变量 -> `.pinea_app.json` -> `o5_config.json` 优先级动态加载配置。"""
    environ = os.environ if env is None else env
    pinea_file = Path(pinea_config_path or environ.get("PINESPARK_PINEA_CONFIG") or DEFAULT_PINEA_CONFIG)
    o5_file = Path(o5_config_path or environ.get("PINESPARK_O5_CONFIG") or DEFAULT_O5_CONFIG)
    bind_file = Path(binding_path or environ.get("PINESPARK_MODELBEST_BINDING") or DEFAULT_MODELBEST_BINDING)
    dkey_file = Path(device_key_path or environ.get("PINESPARK_MODELBEST_KEY") or DEFAULT_MODELBEST_KEY)

    pinea_cfg = _read_json_safe(pinea_file)
    o5_cfg = _read_json_safe(o5_file)

    map_env = (environ.get("MAP_ENV") or "prod").strip().lower() or "prod"
    if map_env not in MAP_ENVIRONMENTS:
        raise ValueError(f"MAP_ENV 仅支持 {sorted(MAP_ENVIRONMENTS)}，实际收到 {map_env!r}")
    default_portal, default_api = MAP_ENVIRONMENTS[map_env]

    fg_cfg = o5_cfg.get("foreground") if isinstance(o5_cfg.get("foreground"), dict) else {}
    bg_cfg = o5_cfg.get("background") if isinstance(o5_cfg.get("background"), dict) else {}

    api_origin = _normalize_origin(
        environ.get("PINESPARK_MAP_API_ORIGIN") or "",
        default_api,
    )
    portal_origin = _normalize_origin(
        environ.get("PINESPARK_MAP_PORTAL_ORIGIN") or "",
        default_portal,
    )

    # 动态解析 MAP API Key，记录来源标签但绝不记录明文
    map_api_key = ""
    map_key_source = "none"
    for source_name, candidate in (
        ("env:PINESPARK_MAP_API_KEY", environ.get("PINESPARK_MAP_API_KEY", "")),
        ("env:MODELBEST_API_KEY", environ.get("MODELBEST_API_KEY", "")),
        ("file:pinea_app.map_api_key", str(pinea_cfg.get("map_api_key") or "")),
        ("file:o5_config.foreground.apiKey", str(fg_cfg.get("apiKey") or "")),
        ("file:o5_config.background.apiKey", str(bg_cfg.get("apiKey") or "")),
    ):
        cleaned = candidate.strip()
        if cleaned:
            map_api_key = cleaned
            map_key_source = source_name
            break

    has_device_binding = bind_file.is_file() and dkey_file.is_file()

    hub_url = (
        environ.get("PINESPARK_HUB_URL")
        or str(pinea_cfg.get("hub_lan_url") or "")
        or str(pinea_cfg.get("hub_tailscale_url") or "")
    ).strip().rstrip("/")
    hub_token = (
        environ.get("PINESPARK_HUB_TOKEN")
        or str(pinea_cfg.get("hub_token") or "")
    ).strip()
    lx04_bridge_url = (environ.get("PINESPARK_LX04_URL") or "").strip().rstrip("/")

    raw_ssids = pinea_cfg.get("home_ssids")
    home_ssids = tuple(str(s).strip() for s in raw_ssids if str(s).strip()) if isinstance(raw_ssids, list) else ()

    tts_default = bool(pinea_cfg.get("tts_enabled", True))
    tts_enabled = _as_bool(environ.get("PINESPARK_TTS_ENABLED"), tts_default)
    notify_local = _as_bool(environ.get("PINESPARK_NOTIFY_LOCAL_TOOLS"), False)
    env_mijia_auth = (environ.get("PINESPARK_MIJIA_AUTH") or "").strip()
    if env_mijia_auth:
        mijia_auth_path = env_mijia_auth
    elif Path("/root/.config").is_dir():
        mijia_auth_path = DEFAULT_MIJIA_AUTH
    else:
        mijia_auth_path = str(Path.home() / ".config" / "pinespark" / "mijia_auth.json")
    mijia_country = (environ.get("PINESPARK_MIJIA_COUNTRY") or "cn").strip().lower() or "cn"

    return RuntimeConfig(
        map_env=map_env,
        map_api_origin=api_origin,
        map_portal_origin=portal_origin,
        map_api_key=map_api_key,
        map_key_source=map_key_source,
        has_device_binding=has_device_binding,
        hub_url=hub_url,
        hub_token=hub_token,
        lx04_bridge_url=lx04_bridge_url,
        tts_enabled=tts_enabled,
        home_ssids=home_ssids,
        o5_ws_endpoint=str(fg_cfg.get("endpoint") or "").strip(),
        o5_bg_endpoint=str(bg_cfg.get("endpoint") or "").strip(),
        busy_lock_path=(environ.get("PINESPARK_BUSY_LOCK") or BUSY_LOCK_PATH).strip(),
        font_path=(environ.get("PINESPARK_FONT_PATH") or FONT_PATH).strip(),
        local_tool_server_url=(environ.get("PINESPARK_LOCAL_TOOL_URL") or LOCAL_TOOL_SERVER_URL).strip().rstrip("/"),
        notify_local_tool_server=notify_local,
        mijia_auth_path=mijia_auth_path,
        mijia_country=mijia_country,
    )
