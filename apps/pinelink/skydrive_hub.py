"""PineLink 50 GB 随身 AI SkyDrive 存储引擎与 `:8785` 手机零安装控制台。

核心能力：
1. 面向松果 CAM 447 MiB 小内存设计：上传一律 64 KiB 分块流式落盘 + 边写边算 SHA-256，
   命中相同哈希自动秒传去重；单文件上限 256 MiB，严格防路径穿越与后缀白名单。
2. 支持摄像头远程实拍直存入库，以及调用 `MiniCPM-V-4.7`（`enable_thinking=False`）
   自动生成中文语义标签与摘要，支持关键词检索与分类筛选。
3. 内置零外网 CDN、纯 DOM `textContent` 防 XSS 的暗色玻璃拟态单页 Web 控制台：
   手机扫松果屏幕二维码即可拖拽/多选上传、浏览原图、AI 归档、甚至网页直填 6 位码配对无线 ADB。
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from pinecore.web_theme import (
    MATRIX_NAV_JS,
    build_base_css,
    build_footer_html,
    build_header_html,
)

if __package__:
    from .safety_guard import SafetyGuard
    from .voice_planner import plan_offline
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from safety_guard import SafetyGuard  # type: ignore
    from voice_planner import plan_offline  # type: ignore

DEFAULT_WEB_HOST = "0.0.0.0"
DEFAULT_WEB_PORT = 8785
DEFAULT_VAULT_DIR = Path("/root/pinelink_skydrive")
CHUNK_SIZE = 65536
MAX_UPLOAD_BYTES = 256 * 1024 * 1024
MAX_JSON_BODY_BYTES = 512 * 1024

ALLOWED_VAULT_EXTS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".heic",
        ".gif",
        ".mp4",
        ".mov",
        ".pdf",
        ".txt",
        ".md",
        ".csv",
        ".zip",
        ".docx",
        ".xlsx",
        ".pptx",
    }
)
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})
VIDEO_EXTS = frozenset({".mp4", ".mov"})

_SAFE_STORED_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,120}$")
_SAFE_DISPLAY_STRIP_RE = re.compile(r"[\x00-\x1f\x7f/\\]+")
_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)


def detect_lan_ipv4() -> str:
    """探测松果 CAM 当前局域网 IPv4 地址（无网时安全回退 `127.0.0.1`）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.168.31.1", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip and not host_ip.startswith("127."):
            return host_ip
    except OSError:
        pass
    return "127.0.0.1"


def sanitize_display_name(raw_name: str) -> str:
    """清洗展示文件名（剥离路径段与控制字符，保留中文字符与安全标点）。"""
    base = str(raw_name or "").replace("\\", "/").split("/")[-1]
    cleaned = _SAFE_DISPLAY_STRIP_RE.sub("_", base).strip(" .")
    return cleaned[:96] or "file.bin"


def classify_extension(ext: str) -> str:
    low = ext.lower()
    if low in IMAGE_EXTS or low == ".heic":
        return "photo"
    if low in VIDEO_EXTS:
        return "video"
    return "doc"


def safe_vault_path(vault_dir: Path, stored_name: str) -> Path:
    """严防路径穿越与符号链接逃逸，校验目标文件严格位于 `vault_dir` 之下。"""
    raw = str(stored_name or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or not _SAFE_STORED_RE.fullmatch(raw):
        raise ValueError(f"非法存储文件名: {raw!r}")
    root_resolved = vault_dir.resolve()
    cand = (root_resolved / raw).resolve()
    try:
        cand.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"检测到路径穿越: {cand}") from exc
    return cand


def _format_size(size_bytes: int) -> str:
    b = max(0, int(size_bytes))
    if b < 1024:
        return f"{b}B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f}KB"
    if b < 1024**3:
        return f"{b / (1024**2):.1f}MB"
    return f"{b / (1024**3):.2f}GB"


@dataclass(frozen=True)
class VaultItem:
    """SkyDrive 云盘单条文件索引记录。"""

    item_id: str
    stored_name: str
    display_name: str
    size_bytes: int
    sha256: str
    category: str       # "photo" | "capture" | "video" | "doc"
    source: str         # "phone_upload" | "cam_snap" | "adb_backup"
    tags: Tuple[str, ...] = field(default_factory=tuple)
    summary: str = ""
    created_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["tags"] = list(self.tags)
        d["size_human"] = _format_size(self.size_bytes)
        d["is_image"] = Path(self.stored_name).suffix.lower() in IMAGE_EXTS
        return d


class SkyDriveVault:
    """线程安全的松果 50 GB 随身 AI SkyDrive 存储引擎。"""

    def __init__(
        self,
        vault_dir: str | Path = DEFAULT_VAULT_DIR,
        *,
        disk_usage_fn: Callable[[Path], Any] = shutil.disk_usage,
    ) -> None:
        self.vault_dir = Path(vault_dir)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self._index_path = self.vault_dir / "vault_index.json"
        self._disk_usage_fn = disk_usage_fn
        self._lock = threading.RLock()
        self._items: List[VaultItem] = self._load_index()
        self._clips: List[Dict[str, Any]] = []

    def _load_index(self) -> List[VaultItem]:
        if not self._index_path.is_file():
            return []
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            items: List[VaultItem] = []
            for row in raw:
                if not isinstance(row, dict) or not row.get("stored_name"):
                    continue
                items.append(
                    VaultItem(
                        item_id=str(row.get("item_id") or uuid.uuid4().hex[:12]),
                        stored_name=str(row["stored_name"]),
                        display_name=str(row.get("display_name") or row["stored_name"]),
                        size_bytes=int(row.get("size_bytes") or 0),
                        sha256=str(row.get("sha256") or ""),
                        category=str(row.get("category") or "doc"),
                        source=str(row.get("source") or "phone_upload"),
                        tags=tuple(str(t) for t in (row.get("tags") or ()) if str(t).strip()),
                        summary=str(row.get("summary") or ""),
                        created_at=str(row.get("created_at") or ""),
                    )
                )
            return items
        except (OSError, ValueError, TypeError):
            return []

    def _save_index(self) -> None:
        data = [item.to_dict() for item in self._items]
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".vault-idx-",
            suffix=".json",
            dir=self.vault_dir,
            delete=False,
        ) as tmp:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, self._index_path)

    def get_quota(self) -> Dict[str, Any]:
        try:
            usage = self._disk_usage_fn(self.vault_dir)
            total_b, used_b, free_b = int(usage.total), int(usage.used), int(usage.free)
        except OSError:
            total_b, used_b, free_b = 58 * 1024**3, 8 * 1024**3, 50 * 1024**3
        with self._lock:
            vault_bytes = sum(it.size_bytes for it in self._items)
            count = len(self._items)
        used_pct = round(min(100.0, (used_b / max(1, total_b)) * 100.0), 1)
        return {
            "total_gb": round(total_b / (1024**3), 1),
            "used_gb": round(used_b / (1024**3), 1),
            "free_gb": round(free_b / (1024**3), 1),
            "used_pct": used_pct,
            "vault_used_mb": round(vault_bytes / (1024**2), 2),
            "item_count": count,
        }

    def ingest_stream(
        self,
        stream: BinaryIO,
        filename: str,
        *,
        content_length: Optional[int] = None,
        source: str = "phone_upload",
        category_override: Optional[str] = None,
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> Tuple[VaultItem, bool]:
        """64 KiB 分块流式入库并计算 SHA-256；哈希命中自动秒传去重。"""
        disp_name = sanitize_display_name(filename)
        ext = Path(disp_name).suffix.lower()
        if ext not in ALLOWED_VAULT_EXTS:
            raise ValueError(f"不支持的文件类型: {ext or '(无后缀)'}")
        if content_length is not None and content_length > max_bytes:
            raise ValueError(f"文件超出上限 ({_format_size(max_bytes)})")

        hasher = hashlib.sha256()
        total = 0
        remaining = content_length
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".up-",
                suffix=ext,
                dir=self.vault_dir,
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    to_read = CHUNK_SIZE if remaining is None else min(CHUNK_SIZE, max(0, remaining))
                    if to_read == 0:
                        break
                    chunk = stream.read(to_read)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"文件超出上限 ({_format_size(max_bytes)})")
                    hasher.update(chunk)
                    tmp.write(chunk)
                    if remaining is not None:
                        remaining -= len(chunk)

            if total == 0:
                raise ValueError("空文件已拒绝")
            digest = hasher.hexdigest()

            with self._lock:
                for existing in self._items:
                    if existing.sha256 == digest:
                        if tmp_path is not None and tmp_path.exists():
                            tmp_path.unlink()
                        tmp_path = None
                        return existing, True

                item_id = uuid.uuid4().hex[:10]
                stored_name = f"{time.strftime('%Y%m%d_%H%M%S')}_{item_id}{ext}"
                target = safe_vault_path(self.vault_dir, stored_name)
                assert tmp_path is not None
                os.replace(tmp_path, target)
                tmp_path = None

                category = category_override or classify_extension(ext)
                default_tag = {"photo": "相册", "capture": "实拍", "video": "视频", "doc": "文档"}.get(category, "文件")
                item = VaultItem(
                    item_id=item_id,
                    stored_name=stored_name,
                    display_name=disp_name,
                    size_bytes=total,
                    sha256=digest,
                    category=category,
                    source=source,
                    tags=(default_tag,),
                    summary=f"{_format_size(total)} · {'松果镜头直拍' if source == 'cam_snap' else '手机无线上传'}",
                    created_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                )
                self._items.insert(0, item)
                self._save_index()
                return item, False
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink()

    def save_camera_capture(self, jpeg_bytes: bytes, *, note: str = "") -> VaultItem:
        """将松果摄像头实拍 JPEG 存入随身云盘。"""
        import io

        if not jpeg_bytes:
            raise ValueError("空图像字节")
        fname = f"SNAP_{time.strftime('%H%M%S')}.jpg"
        item, _dedup = self.ingest_stream(
            io.BytesIO(jpeg_bytes),
            fname,
            content_length=len(jpeg_bytes),
            source="cam_snap",
            category_override="capture",
        )
        if note.strip():
            with self._lock:
                updated = VaultItem(
                    item_id=item.item_id,
                    stored_name=item.stored_name,
                    display_name=item.display_name,
                    size_bytes=item.size_bytes,
                    sha256=item.sha256,
                    category=item.category,
                    source=item.source,
                    tags=item.tags,
                    summary=note.strip()[:48],
                    created_at=item.created_at,
                )
                self._items = [updated if x.item_id == item.item_id else x for x in self._items]
                self._save_index()
                return updated
        return item

    def list_items(self, *, query: str = "", category: str = "all", limit: int = 80) -> List[VaultItem]:
        q = str(query or "").strip().lower()
        cat = str(category or "all").strip().lower()
        with self._lock:
            out: List[VaultItem] = []
            for it in self._items:
                if cat not in ("", "all") and it.category != cat:
                    continue
                if q:
                    hay = " ".join((it.display_name, it.summary, " ".join(it.tags), it.source)).lower()
                    if q not in hay:
                        continue
                out.append(it)
                if len(out) >= max(1, int(limit)):
                    break
            return out

    def get_item(self, item_id: str) -> Optional[VaultItem]:
        with self._lock:
            for it in self._items:
                if it.item_id == item_id:
                    return it
        return None

    def resolve_download_path(self, stored_name: str) -> Optional[Path]:
        try:
            path = safe_vault_path(self.vault_dir, stored_name)
        except ValueError:
            return None
        return path if path.is_file() else None

    def delete_item(self, item_id: str) -> bool:
        with self._lock:
            target_item: Optional[VaultItem] = None
            for it in self._items:
                if it.item_id == item_id:
                    target_item = it
                    break
            if target_item is None:
                return False
            self._items = [it for it in self._items if it.item_id != item_id]
            self._save_index()
        try:
            path = safe_vault_path(self.vault_dir, target_item.stored_name)
            if path.is_file():
                path.unlink()
        except (ValueError, OSError):
            pass
        return True

    def add_clip(self, text: str, *, source: str = "phone") -> Dict[str, Any]:
        """新增一条跨端 Quick Clip 文本（有界 20 条，单条上限 2048 字符）。"""
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", "", str(text or "")).strip()
        if not cleaned:
            raise ValueError("剪贴板文本不能为空")
        if len(cleaned) > 2048:
            cleaned = cleaned[:2048]
        item = {
            "id": uuid.uuid4().hex[:8],
            "text": cleaned,
            "source": str(source or "phone")[:24],
            "created_at": time.strftime("%H:%M:%S"),
        }
        with self._lock:
            self._clips.insert(0, item)
            if len(self._clips) > 20:
                self._clips = self._clips[:20]
        return item

    def list_clips(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._clips)

    def clear_clips(self) -> int:
        with self._lock:
            n = len(self._clips)
            self._clips.clear()
            return n

    def analyze_item_ai(self, item_id: str, map_client: Any = None) -> Optional[VaultItem]:
        """调用 MiniCPM-V-4.7（关思考）为云盘图片生成语义标签与中文摘要；无 Key 时本地归档。"""
        item = self.get_item(item_id)
        if item is None:
            return None

        tags: Tuple[str, ...] = item.tags
        summary = item.summary
        ext = Path(item.stored_name).suffix.lower()

        if map_client is not None and ext in IMAGE_EXTS:
            path = self.resolve_download_path(item.stored_name)
            if path is not None and path.stat().st_size <= 4 * 1024 * 1024:
                try:
                    raw_img = path.read_bytes()
                    prompt = (
                        '请给这张随身云盘照片生成 2-4 个简短中文分类标签与一句 18 字内摘要，严格输出 JSON：'
                        '{"tags":["标签1","标签2"],"summary":"一句话摘要"}'
                    )
                    reply = map_client.chat_vision(raw_img, prompt, enable_thinking=False, max_tokens=200)
                    m = _JSON_OBJ_RE.search(str(reply or ""))
                    if m:
                        parsed = json.loads(m.group(0))
                        if isinstance(parsed, dict):
                            p_tags = tuple(str(t).strip()[:10] for t in (parsed.get("tags") or []) if str(t).strip())[:4]
                            p_sum = str(parsed.get("summary") or "").strip()[:36]
                            if p_tags:
                                tags = p_tags
                            if p_sum:
                                summary = p_sum
                except Exception:
                    pass

        if tags == item.tags and summary == item.summary:
            # 确定性本地语义标签兜底
            local_map = {
                "capture": (("松果实拍", "待整理"), "松果镜头直拍已本地归档"),
                "photo": (("手机相册", "原图备份"), "原图无损留存松果 50GB 空间"),
                "video": (("手机视频", "高清素材"), "视频素材已安全落盘"),
                "doc": (("文档资料", ext.lstrip(".").upper() or "FILE"), "跨端文档已归档至随身云盘"),
            }
            tags, summary = local_map.get(item.category, (("已归档",), "已保存至随身云盘"))

        with self._lock:
            updated = VaultItem(
                item_id=item.item_id,
                stored_name=item.stored_name,
                display_name=item.display_name,
                size_bytes=item.size_bytes,
                sha256=item.sha256,
                category=item.category,
                source=item.source,
                tags=tags,
                summary=summary,
                created_at=item.created_at,
            )
            self._items = [updated if x.item_id == item_id else x for x in self._items]
            self._save_index()
            return updated


def _parse_single_multipart_file(stream: BinaryIO, content_type: str, content_length: int) -> Tuple[str, bytes]:
    """轻量解析单文件 `multipart/form-data`（限制 32 MiB；大文件请走 `X-Filename` 原始流）。"""
    m = re.search(r"boundary=([^;\s]+)", content_type, re.IGNORECASE)
    if not m:
        raise ValueError("缺少 multipart boundary")
    if content_length > 32 * 1024 * 1024:
        raise ValueError("multipart 上传请小于 32MB，大文件请使用原始流接口")
    boundary = m.group(1).strip('"').encode("latin-1")
    body = stream.read(content_length)
    delim = b"--" + boundary
    for part in body.split(delim):
        if b"filename=" not in part or b"\r\n\r\n" not in part:
            continue
        hdr_bytes, content = part.split(b"\r\n\r\n", 1)
        hdr_text = hdr_bytes.decode("utf-8", errors="replace")
        fn_m = re.search(r'filename="([^"]+)"', hdr_text)
        fname = fn_m.group(1) if fn_m else "upload.bin"
        if content.endswith(b"\r\n"):
            content = content[:-2]
        return fname, content
    raise ValueError("未找到上传文件字段")


_SKYDRIVE_EXTRA_CSS = r"""
.sd-quota-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; color: var(--ink-secondary); }
.sd-track { margin-top: 8px; height: 8px; border-radius: var(--r-pill); background: var(--bg-inset); overflow: hidden; border: 1px solid var(--hairline); }
.sd-fill { height: 100%; width: 12%; background: var(--accent); border-radius: var(--r-pill); transition: width 0.28s ease; }
.sd-actions { display: grid; grid-template-columns: 1fr auto; gap: 12px; align-items: stretch; }
.sd-drop {
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  gap: 6px;
  border: 1.5px dashed var(--hairline-hi);
  border-radius: var(--r-inner);
  padding: 18px 16px;
  text-align: center;
  background: var(--bg-inset);
  cursor: pointer;
  font-size: 14px;
  color: var(--ink-primary);
  transition: border-color 0.14s ease, background 0.14s ease;
}
.sd-drop:hover, .sd-drop.is-drag { border-color: var(--accent); background: var(--accent-soft); }
.sd-drop:focus-within { outline: 2px solid var(--accent); outline-offset: 2px; border-color: var(--accent); }
.sd-file-hidden { position: absolute; width: 1px; height: 1px; opacity: 0; overflow: hidden; }
.sd-drop-hint { font-size: 12px; color: var(--ink-secondary); }
.sd-side-ops { display: flex; flex-direction: column; gap: 8px; justify-content: center; }
.sd-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.sd-search { flex: 1; min-width: 180px; }
.sd-grid { margin-top: 14px; display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 10px; }
.sd-item { background: var(--bg-elevated); border: 1px solid var(--hairline); border-radius: var(--r-inner); overflow: hidden; display: flex; flex-direction: column; }
.sd-thumb { width: 100%; height: 122px; object-fit: cover; background: var(--bg-inset); cursor: pointer; display: block; }
.sd-doc-thumb { width: 100%; height: 122px; display: flex; align-items: center; justify-content: center; font-size: 18px; font-weight: 700; letter-spacing: 0.08em; color: var(--ink-secondary); background: var(--bg-inset); border-bottom: 1px solid var(--hairline); font-family: var(--font-mono); }
.sd-meta { padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; flex: 1; }
.sd-name { font-size: 14px; font-weight: 600; color: var(--ink-primary); word-break: break-all; line-height: 1.4; }
.sd-sum { font-size: 13px; color: var(--ink-secondary); line-height: 1.45; }
.sd-tags { display: flex; flex-wrap: wrap; gap: 5px; }
.sd-tag { font-size: 12px; padding: 2px 8px; border-radius: var(--r-pill); background: var(--accent-soft); color: var(--ink-primary); border: 1px solid var(--accent-border); }
.sd-ops { display: flex; gap: 6px; margin-top: auto; padding-top: 6px; }
.sd-clip-bar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.sd-clip-input { flex: 1; min-width: 200px; }
.sd-clip-list { display: flex; flex-direction: column; gap: 8px; }
.sd-clip-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; background: var(--bg-inset); border: 1px solid var(--hairline); border-radius: var(--r-control); padding: 9px 12px; font-size: 13px; }
.sd-clip-text { word-break: break-all; flex: 1; color: var(--ink-primary); }
.sd-adb-summary { cursor: pointer; font-size: 14px; font-weight: 600; color: var(--ink-primary); list-style-position: inside; }
.sd-adb-grid { margin-top: 10px; display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px; }
.sd-adb-hint { margin-top: 10px; font-size: 12px; color: var(--ink-secondary); }
.sd-lightbox { position: fixed; inset: 0; background: var(--bg-overlay); display: none; align-items: center; justify-content: center; z-index: 70; padding: 18px; }
.sd-lightbox.is-open { display: flex; }
.sd-lb-card { background: var(--bg-surface); border: 1px solid var(--hairline-hi); border-radius: var(--r-panel); padding: 12px; max-width: 92vw; max-height: 90vh; display: flex; flex-direction: column; gap: 10px; box-shadow: var(--specular-top), var(--shadow-panel); }
.sd-lb-card img { max-width: 86vw; max-height: 74vh; border-radius: var(--r-inner); display: block; }
.sd-lb-bar { display: flex; justify-content: space-between; align-items: center; gap: 12px; font-size: 13px; color: var(--ink-secondary); }
@media(max-width:640px) { .sd-actions { grid-template-columns: 1fr; } .sd-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
"""

# 零外网 CDN、纯 DOM textContent 防 XSS 的精密暗黑随身云盘控制台
SKYDRIVE_HTML = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />'
    '<meta name="viewport" content="width=device-width,initial-scale=1" />'
    "<title>PineLink · 50GB 随身 AI SkyDrive</title>"
    f"<style>{build_base_css('pinelink', _SKYDRIVE_EXTRA_CSS)}</style>"
    "</head><body>"
    '<div class="ps-toast" id="toast" role="status" aria-live="polite"></div>'
    '<div class="sd-lightbox" id="lightbox" role="dialog" aria-modal="true" aria-label="云盘图片预览">'
    '<div class="sd-lb-card"><img id="lbImg" alt="云盘原图预览" />'
    '<div class="sd-lb-bar"><span id="lbCap">原图预览</span>'
    '<button type="button" class="ps-btn ps-btn--sm" id="lbClose">关闭</button></div></div></div>'
    '<div class="ps-wrap">'
    + build_header_html(
        "pinelink",
        "PineLink · 随身 AI SkyDrive",
        subtitle="免装 App 直连松果 50GB 空间，支持 SHA-256 秒传去重与视觉标签归档",
        badge_id="engText",
        badge_text="就绪",
        dot_id="engDot",
    )
    + r"""
  <section class="ps-panel" aria-label="存储配额">
    <div class="sd-quota-row">
      <span class="ps-mono" id="quotaLeft">可用空间读取中…</span>
      <span class="ps-mono" id="countPill">0 项文件</span>
      <span class="ps-mono" id="quotaRight">云盘已存 0 MB</span>
    </div>
    <div class="sd-track"><div class="sd-fill" id="quotaFill"></div></div>
  </section>

  <section class="ps-panel">
    <h2 class="ps-sec-title"><span class="ps-sec-lead">流式上传与实拍入库</span></h2>
    <div class="sd-actions">
      <label class="sd-drop" id="dropZone">
        <input class="sd-file-hidden" type="file" id="fileInput" multiple />
        <span>点击选择或拖入照片、视频与文档，直传松果 50GB 空间</span>
        <span class="sd-drop-hint" id="upHint">支持 JPG / PNG / MP4 / PDF / Office / ZIP，重复文件自动秒传</span>
      </label>
      <div class="sd-side-ops">
        <button type="button" class="ps-btn ps-btn--primary" id="snapBtn">松果拍一张</button>
        <button type="button" class="ps-btn ps-btn--danger" id="abortBtn">急停回桌面</button>
      </div>
    </div>
  </section>

  <section class="ps-panel">
    <h2 class="ps-sec-title"><span class="ps-sec-lead">文件库检索</span></h2>
    <div class="sd-toolbar">
      <input class="ps-input sd-search" type="search" id="searchInput" placeholder="搜索文件名、AI 标签或摘要" />
      <button type="button" class="ps-btn ps-btn--sm ps-btn--active chip" data-cat="all">全部</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost chip" data-cat="photo">照片</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost chip" data-cat="capture">松果实拍</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost chip" data-cat="video">视频</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost chip" data-cat="doc">文档</button>
      <button type="button" class="ps-btn ps-btn--sm" id="refreshBtn">刷新</button>
    </div>
    <div class="sd-grid" id="fileGrid"></div>
  </section>

  <section class="ps-panel">
    <h2 class="ps-sec-title"><span class="ps-sec-lead">跨端剪贴板 · Quick Clip</span></h2>
    <div class="sd-clip-bar">
      <input class="ps-input sd-clip-input" type="text" id="clipInput" placeholder="粘贴网址、取件码或备注，回车一键推到局域网各端" />
      <button type="button" class="ps-btn" id="clipSendBtn">发送</button>
      <button type="button" class="ps-btn ps-btn--ghost" id="clipClearBtn">清空</button>
    </div>
    <div class="sd-clip-list" id="clipList"></div>
  </section>

  <section class="ps-panel">
    <details>
      <summary class="sd-adb-summary">无线 ADB 配对与语音指令控机</summary>
      <div class="sd-adb-grid">
        <input class="ps-input" type="text" id="pairAddr" placeholder="配对地址 如 192.168.31.88:37123" />
        <input class="ps-input" type="text" id="pairCode" placeholder="6 位配对码" />
        <button type="button" class="ps-btn" id="pairBtn">执行配对</button>
      </div>
      <div class="sd-adb-grid">
        <input class="ps-input" type="text" id="connAddr" placeholder="调试地址 如 192.168.31.88:41234" />
        <button type="button" class="ps-btn" id="connBtn">连接手机 ADB</button>
        <input class="ps-input" type="text" id="cmdInput" placeholder="指令 如 下一首 / 淘宝搜耳机" />
        <button type="button" class="ps-btn" id="cmdBtn">发送指令</button>
      </div>
      <div class="sd-adb-hint" id="adbHint">配对码仅本次内存传递，绝不落盘保存。</div>
    </details>
  </section>
"""
    + build_footer_html("pinelink")
    + '</div><script>'
    + MATRIX_NAV_JS
    + r"""
(() => {
  let curCat = "all";
  let timer = null;
  const $ = (id) => document.getElementById(id);

  function showToast(msg, ms = 2200) {
    const el = $("toast");
    el.textContent = String(msg || "");
    el.style.display = "block";
    clearTimeout(timer);
    timer = setTimeout(() => { el.style.display = "none"; }, ms);
  }

  async function apiJson(url, opts = {}) {
    const r = await fetch(url, opts);
    const data = await r.json().catch(() => ({ ok: false, error: "响应非JSON" }));
    if (!r.ok && data.ok !== true) throw new Error(data.message || data.error || ("HTTP " + r.status));
    return data;
  }

  async function loadStatus() {
    try {
      const s = await apiJson("/api/status");
      const q = s.quota || {};
      $("engText").textContent = s.engine_label || "就绪";
      $("countPill").textContent = (q.item_count || 0) + " 项文件";
      $("quotaLeft").textContent = "剩余 " + (q.free_gb || 0) + " GB / 总 " + (q.total_gb || 0) + " GB";
      $("quotaRight").textContent = "云盘已存 " + (q.vault_used_mb || 0) + " MB";
      $("quotaFill").style.width = Math.max(4, Math.min(100, q.used_pct || 10)) + "%";
    } catch (_) {
      $("engText").textContent = "连接中断";
    }
  }

  function renderItems(items) {
    const grid = $("fileGrid");
    while (grid.firstChild) grid.removeChild(grid.firstChild);
    if (!items || !items.length) {
      const empty = document.createElement("div");
      empty.className = "ps-empty";
      empty.textContent = "云盘暂无匹配文件，拖入照片或点击松果拍一张即可入库";
      grid.appendChild(empty);
      return;
    }
    items.forEach((it) => {
      const card = document.createElement("div");
      card.className = "sd-item";
      const dlUrl = "/api/download/" + encodeURIComponent(it.stored_name);

      if (it.is_image) {
        const img = document.createElement("img");
        img.className = "sd-thumb";
        img.src = dlUrl + "?inline=1";
        img.alt = it.display_name;
        img.addEventListener("click", () => {
          $("lbImg").src = dlUrl + "?inline=1";
          $("lbCap").textContent = it.display_name;
          $("lightbox").classList.add("is-open");
        });
        card.appendChild(img);
      } else {
        const box = document.createElement("div");
        box.className = "sd-doc-thumb";
        box.textContent = (it.display_name.split(".").pop() || "FILE").toUpperCase().slice(0, 6);
        card.appendChild(box);
      }

      const meta = document.createElement("div");
      meta.className = "sd-meta";
      const name = document.createElement("div");
      name.className = "sd-name";
      name.textContent = it.display_name;
      meta.appendChild(name);

      const sum = document.createElement("div");
      sum.className = "sd-sum";
      sum.textContent = (it.size_human || "") + (it.summary ? " · " + it.summary : "");
      meta.appendChild(sum);

      const tags = document.createElement("div");
      tags.className = "sd-tags";
      (it.tags || []).forEach((t) => {
        const sp = document.createElement("span");
        sp.className = "sd-tag";
        sp.textContent = t;
        tags.appendChild(sp);
      });
      meta.appendChild(tags);

      const ops = document.createElement("div");
      ops.className = "sd-ops";
      const aiBtn = document.createElement("button");
      aiBtn.type = "button";
      aiBtn.className = "ps-btn ps-btn--sm";
      aiBtn.textContent = "标签";
      aiBtn.addEventListener("click", async () => {
        try {
          await apiJson("/api/ai_tag", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ item_id: it.item_id }) });
          showToast("已完成语义归档");
          loadFiles();
        } catch (err) { showToast(err.message); }
      });
      const dlBtn = document.createElement("a");
      dlBtn.className = "ps-btn ps-btn--sm";
      dlBtn.textContent = "下载";
      dlBtn.href = dlUrl;
      dlBtn.download = it.display_name;

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "ps-btn ps-btn--sm ps-btn--danger";
      delBtn.textContent = "删";
      delBtn.addEventListener("click", async () => {
        try {
          await apiJson("/api/files/" + encodeURIComponent(it.item_id), { method: "DELETE" });
          showToast("已删除文件");
          refreshAll();
        } catch (err) { showToast(err.message); }
      });

      ops.appendChild(aiBtn);
      ops.appendChild(dlBtn);
      ops.appendChild(delBtn);
      meta.appendChild(ops);
      card.appendChild(meta);
      grid.appendChild(card);
    });
  }

  async function loadFiles() {
    const q = encodeURIComponent($("searchInput").value.trim());
    const data = await apiJson("/api/files?cat=" + encodeURIComponent(curCat) + "&q=" + q);
    renderItems(data.items || []);
  }

  async function refreshAll() {
    await Promise.all([loadStatus(), loadFiles()]);
  }

  async function uploadFiles(files) {
    if (!files || !files.length) return;
    let okCount = 0;
    let dedupCount = 0;
    for (const f of files) {
      $("upHint").textContent = "正在流式上传：" + f.name;
      try {
        const res = await fetch("/api/upload", {
          method: "POST",
          headers: { "X-Filename": encodeURIComponent(f.name) },
          body: f,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "上传失败");
        okCount += 1;
        if (data.deduplicated) dedupCount += 1;
      } catch (err) {
        showToast(f.name + ": " + err.message);
      }
    }
    $("upHint").textContent = "已完成 " + okCount + " 项" + (dedupCount ? "（其中 " + dedupCount + " 项秒传）" : "");
    showToast("上传完成 " + okCount + " 项");
    refreshAll();
  }

  $("fileInput").addEventListener("change", (e) => uploadFiles(e.target.files));
  const drop = $("dropZone");
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("is-drag"); });
  drop.addEventListener("dragleave", () => { drop.classList.remove("is-drag"); });
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("is-drag"); uploadFiles(e.dataTransfer.files); });
  $("snapBtn").addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/capture", { method: "POST" });
      showToast("松果已拍入云盘：" + (r.item ? r.item.display_name : "成功"));
      refreshAll();
    } catch (err) { showToast(err.message); }
  });
  $("abortBtn").addEventListener("click", async () => {
    try {
      await apiJson("/api/abort", { method: "POST" });
      showToast("已触发急停并回手机桌面");
    } catch (err) { showToast(err.message); }
  });
  $("refreshBtn").addEventListener("click", refreshAll);
  $("searchInput").addEventListener("input", () => loadFiles());
  document.querySelectorAll(".chip").forEach((c) => {
    c.addEventListener("click", () => {
      document.querySelectorAll(".chip").forEach((x) => { x.className = "ps-btn ps-btn--sm ps-btn--ghost chip"; });
      c.className = "ps-btn ps-btn--sm ps-btn--active chip";
      curCat = c.dataset.cat;
      loadFiles();
    });
  });

  function closeLb() { $("lightbox").classList.remove("is-open"); $("lbImg").src = ""; }
  $("lbClose").addEventListener("click", closeLb);
  $("lightbox").addEventListener("click", (e) => { if (e.target === $("lightbox")) closeLb(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeLb(); });

  $("pairBtn").addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/adb/pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ host_port: $("pairAddr").value.trim(), code: $("pairCode").value.trim() }) });
      $("adbHint").textContent = r.message || "配对成功";
      showToast("配对完成");
    } catch (err) { $("adbHint").textContent = err.message; showToast(err.message); }
  });
  $("connBtn").addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/adb/connect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ host_port: $("connAddr").value.trim() }) });
      $("adbHint").textContent = r.message || "已连接";
      showToast("无线 ADB 已连接");
      loadStatus();
    } catch (err) { $("adbHint").textContent = err.message; showToast(err.message); }
  });
  $("cmdBtn").addEventListener("click", async () => {
    try {
      const r = await apiJson("/api/command", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ utterance: $("cmdInput").value.trim() }) });
      showToast(r.message || "指令已处理");
    } catch (err) { showToast(err.message); }
  });

  async function loadClips() {
    try {
      const data = await apiJson("/api/clips");
      const list = $("clipList");
      list.textContent = "";
      const clips = data.clips || [];
      if (!clips.length) {
        const em = document.createElement("div");
        em.className = "ps-empty";
        em.textContent = "剪贴板为空，粘贴内容回车即可跨端共享";
        list.appendChild(em);
        return;
      }
      clips.forEach((c) => {
        const row = document.createElement("div");
        row.className = "sd-clip-row";
        const span = document.createElement("span");
        span.className = "sd-clip-text";
        span.textContent = "[" + c.created_at + "] " + c.text;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ps-btn ps-btn--sm";
        btn.textContent = "复制";
        btn.addEventListener("click", async () => {
          try { await navigator.clipboard.writeText(c.text); showToast("已复制"); }
          catch (_) { showToast("请手动选中文本复制"); }
        });
        row.appendChild(span); row.appendChild(btn); list.appendChild(row);
      });
    } catch (_) {}
  }

  async function submitClip() {
    const txt = $("clipInput").value.trim();
    if (!txt) { showToast("请输入内容"); return; }
    try {
      await apiJson("/api/clips", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: txt }) });
      $("clipInput").value = "";
      showToast("已写入跨端剪贴板");
      loadClips();
    } catch (err) { showToast(err.message); }
  }
  $("clipSendBtn").addEventListener("click", submitClip);
  $("clipInput").addEventListener("keydown", (e) => { if (e.key === "Enter") submitClip(); });
  $("clipClearBtn").addEventListener("click", async () => {
    try { await apiJson("/api/clips", { method: "DELETE" }); loadClips(); showToast("已清空剪贴板"); }
    catch (err) { showToast(err.message); }
  });

  refreshAll();
  loadClips();
  setInterval(() => { loadStatus(); loadClips(); }, 4000);
})();
</script></body></html>"""
)


def _make_web_handler(
    vault: SkyDriveVault,
    guard: SafetyGuard,
    *,
    capture_jpeg_fn: Optional[Callable[[], Optional[bytes]]] = None,
    map_client: Any = None,
):
    class SkyDriveHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
            raw_len = self.headers.get("Content-Length") or "0"
            try:
                length = int(raw_len)
            except ValueError:
                return None, (400, "invalid_content_length")
            if length < 0 or length > MAX_JSON_BODY_BYTES:
                return None, (413, "payload_too_large")
            if length == 0:
                return {}, None
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None, (400, "invalid_json")
            if not isinstance(data, dict):
                return None, (400, "json_object_required")
            return data, None

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/" or path == "/index.html":
                raw = SKYDRIVE_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/status":
                snap = guard.snapshot()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "engine_label": snap.engine_label,
                        "engine_tone": snap.engine_tone,
                        "engine_mode": snap.engine_mode,
                        "state": snap.state.value,
                        "ble_detail": snap.ble_detail,
                        "quota": vault.get_quota(),
                    },
                )
                return

            if path == "/api/files":
                q = (qs.get("q") or [""])[0]
                cat = (qs.get("cat") or ["all"])[0]
                items = [it.to_dict() for it in vault.list_items(query=q, category=cat)]
                self._send_json(200, {"ok": True, "items": items})
                return

            if path == "/api/clips":
                self._send_json(200, {"ok": True, "clips": vault.list_clips()})
                return

            if path.startswith("/api/download/"):
                stored = unquote(path[len("/api/download/") :])
                file_path = vault.resolve_download_path(stored)
                if file_path is None:
                    self._send_json(404, {"ok": False, "error": "file_not_found"})
                    return
                mime, _ = mimetypes.guess_type(file_path.name)
                inline = (qs.get("inline") or ["0"])[0] == "1"
                size = file_path.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Length", str(size))
                disp_mode = "inline" if inline else "attachment"
                self.send_header("Content-Disposition", f'{disp_mode}; filename="{file_path.name}"')
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                with file_path.open("rb") as fh:
                    while True:
                        buf = fh.read(CHUNK_SIZE)
                        if not buf:
                            break
                        self.wfile.write(buf)
                return

            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_DELETE(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/api/clips":
                removed = vault.clear_clips()
                self._send_json(200, {"ok": True, "removed": removed})
                return
            if path.startswith("/api/files/"):
                item_id = unquote(path[len("/api/files/") :]).strip()
                if vault.delete_item(item_id):
                    self._send_json(200, {"ok": True})
                else:
                    self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/api/upload":
                self._handle_upload()
                return
            if path == "/api/capture":
                if capture_jpeg_fn is None:
                    self._send_json(503, {"ok": False, "error": "camera_unavailable"})
                    return
                jpg = capture_jpeg_fn()
                if not jpg:
                    self._send_json(503, {"ok": False, "error": "暂无实时画面帧"})
                    return
                item = vault.save_camera_capture(jpg, note="网页远程实拍")
                self._send_json(200, {"ok": True, "item": item.to_dict()})
                return
            if path == "/api/abort":
                res = guard.abort(reason="skydrive_web_abort")
                self._send_json(200, {"ok": True, "message": res.get("message", "已急停")})
                return

            payload, err = self._read_json()
            if err is not None:
                self._send_json(err[0], {"ok": False, "error": err[1]})
                return
            assert payload is not None

            if path == "/api/clips":
                txt = str(payload.get("text") or "").strip()
                src = str(payload.get("source") or "phone").strip()
                try:
                    clip = vault.add_clip(txt, source=src)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                self._send_json(200, {"ok": True, "clip": clip})
                return

            if path == "/api/ai_tag":
                item_id = str(payload.get("item_id") or "").strip()
                updated = vault.analyze_item_ai(item_id, map_client=map_client)
                if updated is None:
                    self._send_json(404, {"ok": False, "error": "file_not_found"})
                    return
                self._send_json(200, {"ok": True, "item": updated.to_dict()})
                return

            if path == "/api/adb/pair":
                hp = str(payload.get("host_port") or "").strip()
                code = str(payload.get("code") or "").strip()
                try:
                    res = guard.transport.adb.pair(hp, code)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                self._send_json(200 if res.ok else 400, {"ok": res.ok, "message": res.stdout if res.ok else res.stderr})
                return

            if path == "/api/adb/connect":
                hp = str(payload.get("host_port") or "").strip()
                try:
                    res = guard.transport.adb.connect(hp)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                self._send_json(200 if res.ok else 400, {"ok": res.ok, "message": res.stdout if res.ok else res.stderr})
                return

            if path == "/api/command":
                utt = str(payload.get("utterance") or "").strip()
                if not utt:
                    self._send_json(400, {"ok": False, "error": "指令不能为空"})
                    return
                plan = plan_offline(utt)
                snap = guard.submit_plan(plan)
                if snap.needs_confirm:
                    self._send_json(
                        200,
                        {"ok": True, "awaiting_confirmation": True, "message": "高危指令已入审单，请在松果屏确认"},
                    )
                    return
                exec_res = guard.execute(confirmed=False)
                self._send_json(200 if exec_res.get("ok") else 400, {**exec_res})
                return

            self._send_json(404, {"ok": False, "error": "not_found"})

        def _handle_upload(self) -> None:
            raw_len = self.headers.get("Content-Length")
            try:
                content_len = int(raw_len) if raw_len else None
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                return
            if content_len is not None and content_len > MAX_UPLOAD_BYTES:
                self._send_json(413, {"ok": False, "error": "payload_too_large"})
                return

            ctype = (self.headers.get("Content-Type") or "").lower()
            try:
                if "multipart/form-data" in ctype:
                    if content_len is None or content_len <= 0:
                        self._send_json(400, {"ok": False, "error": "missing_content_length"})
                        return
                    import io

                    fname, file_bytes = _parse_single_multipart_file(self.rfile, self.headers.get("Content-Type") or "", content_len)
                    item, dedup = vault.ingest_stream(io.BytesIO(file_bytes), fname, content_length=len(file_bytes), source="phone_upload")
                else:
                    raw_fn = self.headers.get("X-Filename") or "upload.jpg"
                    fname = unquote(raw_fn)
                    item, dedup = vault.ingest_stream(self.rfile, fname, content_length=content_len, source="phone_upload")
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            self._send_json(200, {"ok": True, "deduplicated": dedup, "item": item.to_dict()})

    return SkyDriveHandler


class SkyDriveWebServer:
    """运行在后台线程的 `:8785` 手机端零安装 AI SkyDrive Web 服务器。"""

    def __init__(self, httpd: ThreadingHTTPServer, advertised_ip: str = "") -> None:
        self._httpd = httpd
        self._thread: Optional[threading.Thread] = None
        self.advertised_ip = advertised_ip or detect_lan_ipv4()

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.advertised_ip}:{self.port}"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pinelink-skydrive-web")
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None

    def __enter__(self) -> "SkyDriveWebServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_skydrive_server(
    vault: SkyDriveVault,
    guard: SafetyGuard,
    *,
    host: str = DEFAULT_WEB_HOST,
    port: int = DEFAULT_WEB_PORT,
    capture_jpeg_fn: Optional[Callable[[], Optional[bytes]]] = None,
    map_client: Any = None,
) -> SkyDriveWebServer:
    handler = _make_web_handler(vault, guard, capture_jpeg_fn=capture_jpeg_fn, map_client=map_client)
    httpd = ThreadingHTTPServer((host, int(port)), handler)
    httpd.daemon_threads = True
    adv_ip = "127.0.0.1" if host == "127.0.0.1" else detect_lan_ipv4()
    return SkyDriveWebServer(httpd, advertised_ip=adv_ip)
