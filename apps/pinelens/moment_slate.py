"""PineLens Pro 决定性瞬间场记卡、异步导演审片与局域网 HTTP 下载页。

功能亮点：
1. 截帧后异步调用 `MiniCPM-V-4.7`（强制 `enable_thinking=False`）给出专业摄影导演
   `OK` / `NG` 判定与可执行机位调整建议；断网/无 Key 自动基于端侧硬指标规则兜底。
2. 自动生成带非丢帧时间码 `HH:MM:SS:FF` 与构图硬指标的：
   - **CSV 场记卡**（UTF-8-BOM 便于 Excel 直开，且带严格 CSV 公式注入转义）；
   - **CMX 3600 / DaVinci Resolve EDL 标记文件**（一键导入剪辑软件时间线）。
3. 内置轻量局域网 HTTP 下载页（默认端口 `8783`，零 USB 端点冲突），严格路径穿越防护
   与 HTML 转义 XSS 防护。
"""

from __future__ import annotations

import csv
import html
import io
import json
import mimetypes
import os
import re
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

try:
    from pinecore.config import MAP_MODELS
    from pinecore.map_client import MapClient
except ImportError:  # pragma: no cover
    MAP_MODELS = {"vision_pro": "MiniCPM-V-4.7-35B-A3B", "vision_fast": "MiniCPM-V-4.7-1B"}
    MapClient = None  # type: ignore

DEFAULT_SLATE_PORT = 8783
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
SAFE_DOWNLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.(csv|edl|jpg|jpeg)$")
ALLOWED_DOWNLOAD_EXTS = frozenset({".csv", ".edl", ".jpg", ".jpeg"})

DIRECTOR_PROMPT = (
    "你是资深电影摄影指导（DP）。请只看这张取景截帧，给出按快门前/刚拍下的专业场记判定。"
    "严禁毒舌吐槽或段子，只输出严格 JSON："
    '{"verdict":"OK或NG","advice":"一条15字内可执行机位调整建议","note":"不超过24字的专业构图/光线评注"}。'
)


def format_timecode(seconds: float, *, fps: int = 25) -> str:
    """将秒数格式化为标准非丢帧时间码 `HH:MM:SS:FF`。"""
    safe_fps = max(1, int(fps))
    total_frames = max(0, int(round(max(0.0, float(seconds)) * safe_fps)))
    frames = total_frames % safe_fps
    total_sec = total_frames // safe_fps
    secs = total_sec % 60
    mins = (total_sec // 60) % 60
    hrs = (total_sec // 3600) % 24
    return f"{hrs:02d}:{mins:02d}:{secs:02d}:{frames:02d}"


def escape_csv_cell(value: Any) -> str:
    """严格防止 CSV 公式注入（Excel/WPS/Numbers）。

    - 对纯数字（如 `-3.2` 俯仰角）保留原值字符串便于统计；
    - 对字符串若去除前导空白后首字符落在 `= + - @ \\t \\r` 中，前置单引号 `'` 转义。
    """
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    text = str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    stripped = text.lstrip(" ")
    if stripped and stripped[0] in CSV_FORMULA_PREFIXES:
        return "'" + text
    if text and text[0] in ("\t", "\r"):
        return "'" + text
    return text


def _edl_sanitize(text: str, max_len: int = 72) -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", str(text or "")).strip()
    cleaned = re.sub(r"[^\x20-\x7e\u4e00-\u9fff，。；：！？（）/\-+%.]", "", cleaned)
    return cleaned[:max_len]


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    text = re.sub(r",\s*([}\]])", r"\1", text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def parse_director_review(raw_text: str) -> Tuple[str, str, str]:
    """将 MiniCPM-V-4.7 导演点评解析为 `(verdict, advice, note)`。"""
    parsed = _extract_json_object(raw_text)
    if parsed is not None:
        raw_v = str(parsed.get("verdict") or "").strip().upper()
        verdict = "OK" if raw_v in ("OK", "PASS", "GOOD", "通过") else "NG"
        advice = str(parsed.get("advice") or "").strip()[:64] or ("保持当前机位继续拍" if verdict == "OK" else "微调机位后重拍")
        note = str(parsed.get("note") or "").strip()[:80]
        return verdict, advice, note

    clean = re.sub(r"\s+", " ", (raw_text or "").strip())
    if not clean:
        return "NG", "未获有效审片结论", ""
    verdict = "OK" if re.search(r"\bOK\b|通过|构图良好", clean, flags=re.IGNORECASE) else "NG"
    return verdict, clean[:48], clean[:80]


@dataclass
class SlateEntry:
    """单条影视场记记录。"""

    clip_id: int
    scene: str
    shot: str
    take: int
    timecode: str
    duration_sec: float
    trigger_source: str
    roll_deg: float
    pitch_deg: float
    headroom_pct: Optional[float]
    thirds_offset: Optional[float]
    cut_joints: str
    depth_alert: bool
    depth_note: str
    verdict: str              # "OK" | "NG" | "PENDING"
    advice: str
    note: str = ""
    image_filename: str = ""
    created_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


CSV_HEADERS = (
    "ClipID",
    "Scene",
    "Shot",
    "Take",
    "Timecode",
    "Trigger",
    "RollDeg",
    "PitchDeg",
    "HeadroomPct",
    "ThirdsOffset",
    "CutJoints",
    "DepthAlert",
    "Verdict",
    "Advice",
    "Note",
    "ImageFile",
    "CreatedAt",
)


def _sanitize_tag(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(raw or ""))[:16]
    return cleaned or fallback


def _atomic_write_bytes(output_path: Path, data: bytes) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            dir=output_path.parent,
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(data)
        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def export_slate_csv(entries: List[SlateEntry], output_path: Path) -> Path:
    """导出带公式注入防护与 UTF-8-BOM 的影视场记 CSV（原子替换防并发读半截）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_HEADERS)
    for e in entries:
        writer.writerow(
            [
                e.clip_id,
                escape_csv_cell(e.scene),
                escape_csv_cell(e.shot),
                e.take,
                escape_csv_cell(e.timecode),
                escape_csv_cell(e.trigger_source),
                f"{e.roll_deg:.2f}",
                f"{e.pitch_deg:.2f}",
                "" if e.headroom_pct is None else f"{e.headroom_pct:.1f}",
                "" if e.thirds_offset is None else f"{e.thirds_offset:.3f}",
                escape_csv_cell(e.cut_joints),
                "YES" if e.depth_alert else "NO",
                escape_csv_cell(e.verdict),
                escape_csv_cell(e.advice),
                escape_csv_cell(e.note),
                escape_csv_cell(e.image_filename),
                escape_csv_cell(e.created_at),
            ]
        )
    # UTF-8-BOM 让 Excel / WPS 双击直开中文不乱码
    _atomic_write_bytes(output_path, b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))
    return output_path


def _parse_timecode_sec(tc: str, fps: int) -> Optional[float]:
    m = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2}):(\d{2})", tc or "")
    if not m:
        return None
    hh, mm, ss, ff = (int(g) for g in m.groups())
    return hh * 3600 + mm * 60 + ss + ff / max(1, int(fps))


def export_cmx3600_edl(
    entries: List[SlateEntry],
    output_path: Path,
    *,
    title: str = "PINELENS_SLATE",
    fps: int = 25,
) -> Path:
    """导出标准 CMX 3600 / DaVinci Resolve 兼容 EDL 标记文件。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", title.upper()).strip("_") or "PINELENS_SLATE"
    lines: List[str] = [f"TITLE: {safe_title}", "FCM: NON-DROP FRAME", ""]

    rec_cursor_sec = 0.0
    for idx, e in enumerate(entries, start=1):
        dur = max(1.0, float(e.duration_sec))
        src_in = "00:00:00:00"
        src_out = format_timecode(dur, fps=fps)
        tc_sec = _parse_timecode_sec(e.timecode, fps)
        if tc_sec is not None:
            rec_in_sec = max(rec_cursor_sec, tc_sec)
            rec_in = format_timecode(rec_in_sec, fps=fps)
        else:
            rec_in_sec = rec_cursor_sec
            rec_in = format_timecode(rec_in_sec, fps=fps)
        rec_out_sec = rec_in_sec + dur
        rec_out = format_timecode(rec_out_sec, fps=fps)
        rec_cursor_sec = rec_out_sec

        reel = re.sub(r"[^A-Za-z0-9]", "", f"PL{e.clip_id:04d}").upper()[:8].ljust(8)
        event_no = f"{idx:03d}"
        lines.append(f"{event_no}  {reel} V     C        {src_in} {src_out} {rec_in} {rec_out}")
        clip_label = _edl_sanitize(e.image_filename or f"{e.scene}_{e.shot}_T{e.take:02d}.jpg", max_len=64)
        lines.append(f"* FROM CLIP NAME: {clip_label}")
        marker_color = "ResolveColorGreen" if e.verdict == "OK" else ("ResolveColorRed" if e.verdict == "NG" else "ResolveColorYellow")
        comment = _edl_sanitize(f"[{e.verdict}] {e.scene}-{e.shot}-T{e.take:02d} {e.advice}", max_len=96)
        lines.append(f"* LOC: {rec_in} {marker_color} |C:{marker_color} |M:{comment} |D:1")
        lines.append("")

    _atomic_write_bytes(output_path, "\n".join(lines).encode("utf-8"))
    return output_path


class MomentSlateManager:
    """场记管理与异步 `MiniCPM-V-4.7` 导演审片器。"""

    def __init__(
        self,
        output_dir: str | Path,
        *,
        map_client: Any = None,
        scene: str = "S01",
        shot: str = "A01",
        fps: int = 25,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.map_client = map_client
        self.scene = _sanitize_tag(scene, "S01")
        self.shot = _sanitize_tag(shot, "A01")
        self.fps = max(1, int(fps))
        self._clock = clock
        self._start_ts = clock()
        self._lock = threading.RLock()
        self._entries: List[SlateEntry] = []
        self._workers: List[threading.Thread] = []
        self._next_id = 1
        self._take = 1
        self.csv_path = self.output_dir / "pinelens_slate.csv"
        self.edl_path = self.output_dir / "pinelens_slate.edl"
        # 启动即写空模板，保证局域网下载页立即可用
        self._flush_exports_locked()

    @property
    def entries(self) -> List[SlateEntry]:
        with self._lock:
            return [SlateEntry(**asdict(e)) for e in self._entries]

    def wait_pending(self, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + max(0.1, float(timeout))
        while True:
            with self._lock:
                alive = [t for t in self._workers if t.is_alive()]
                self._workers = alive
            if not alive or time.monotonic() >= deadline:
                break
            alive[0].join(timeout=max(0.05, deadline - time.monotonic()))

    def next_shot(self, scene: Optional[str] = None, shot: Optional[str] = None) -> None:
        with self._lock:
            if scene:
                self.scene = _sanitize_tag(scene, self.scene)
            if shot:
                self.shot = _sanitize_tag(shot, self.shot)
            self._take = 1

    def _rule_fallback(self, metrics_dict: Dict[str, Any]) -> Tuple[str, str, str]:
        all_green = bool(metrics_dict.get("all_green"))
        advice = str(metrics_dict.get("advice") or ("构图达标可锁帧" if all_green else "微调构图后重拍"))
        verdict = "OK" if all_green else "NG"
        note = "离线端侧指标判定"
        return verdict, advice[:64], note

    def _flush_exports_locked(self) -> None:
        export_slate_csv(self._entries, self.csv_path)
        export_cmx3600_edl(self._entries, self.edl_path, fps=self.fps)

    def record_moment(
        self,
        *,
        trigger_source: str,
        roll_deg: float,
        pitch_deg: float,
        metrics_dict: Dict[str, Any],
        jpeg_bytes: Optional[bytes] = None,
        use_vlm: bool = True,
        run_async: bool = True,
    ) -> SlateEntry:
        """创建场记条目、可选落盘 JPEG 并异步调用 VLM 审片（不阻塞 HUD）。"""
        now_rel = max(0.0, self._clock() - self._start_ts)
        tc = format_timecode(now_rel, fps=self.fps)
        created_iso = time.strftime("%Y-%m-%d %H:%M:%S")
        hr_raw = metrics_dict.get("headroom_ratio")
        hr_pct = None if hr_raw is None else round(float(hr_raw) * 100.0, 1)
        thirds_raw = metrics_dict.get("thirds_offset")
        thirds_off = None if thirds_raw is None else round(float(thirds_raw), 3)
        cut_joints = "/".join(metrics_dict.get("cut_joints") or ())

        with self._lock:
            clip_id = self._next_id
            self._next_id += 1
            take = self._take
            self._take += 1
            img_name = ""
            if jpeg_bytes:
                img_name = f"clip_{clip_id:04d}_{self.scene}_{self.shot}_T{take:02d}.jpg"
                (self.output_dir / img_name).write_bytes(bytes(jpeg_bytes))

            will_call_vlm = bool(use_vlm and jpeg_bytes and self.map_client is not None)
            if will_call_vlm:
                verdict, advice, note = "PENDING", "导演审片中…", ""
            else:
                verdict, advice, note = self._rule_fallback(metrics_dict)

            entry = SlateEntry(
                clip_id=clip_id,
                scene=self.scene,
                shot=self.shot,
                take=take,
                timecode=tc,
                duration_sec=2.0,
                trigger_source=str(trigger_source),
                roll_deg=float(roll_deg),
                pitch_deg=float(pitch_deg),
                headroom_pct=hr_pct,
                thirds_offset=thirds_off,
                cut_joints=cut_joints,
                depth_alert=bool(metrics_dict.get("depth_alert")),
                depth_note=str(metrics_dict.get("depth_message") or ""),
                verdict=verdict,
                advice=advice,
                note=note,
                image_filename=img_name,
                created_at=created_iso,
            )
            self._entries.append(entry)
            self._flush_exports_locked()
            snapshot = SlateEntry(**asdict(entry))

        if will_call_vlm:
            assert jpeg_bytes is not None
            if run_async:
                th = threading.Thread(
                    target=self._run_vlm_review,
                    args=(clip_id, jpeg_bytes, dict(metrics_dict)),
                    daemon=True,
                    name=f"pinelens-vlm-{clip_id}",
                )
                with self._lock:
                    self._workers = [t for t in self._workers if t.is_alive()] + [th]
                th.start()
            else:
                self._run_vlm_review(clip_id, jpeg_bytes, dict(metrics_dict))
                with self._lock:
                    for item in self._entries:
                        if item.clip_id == clip_id:
                            return SlateEntry(**asdict(item))
        return snapshot

    def _run_vlm_review(self, clip_id: int, jpeg_bytes: bytes, metrics_dict: Dict[str, Any]) -> None:
        try:
            prompt = (
                f"{DIRECTOR_PROMPT}\n"
                f"当前端侧测量：Roll={metrics_dict.get('roll_deg', '?')}°，"
                f"Headroom={metrics_dict.get('headroom_ratio', '?')}，"
                f"切关节={metrics_dict.get('cut_joints', [])}，"
                f"头顶杂物预警={metrics_dict.get('depth_alert', False)}。"
            )
            raw = self.map_client.chat_vision(
                jpeg_bytes,
                prompt,
                model=MAP_MODELS.get("vision_pro", "MiniCPM-V-4.7-35B-A3B"),
                enable_thinking=False,
                max_tokens=180,
                temperature=0.2,
            )
            verdict, advice, note = parse_director_review(raw)
        except Exception as exc:
            verdict, advice, _ = self._rule_fallback(metrics_dict)
            note = f"云端审片降级({type(exc).__name__})"

        with self._lock:
            for item in self._entries:
                if item.clip_id == clip_id:
                    item.verdict = verdict
                    item.advice = advice
                    item.note = note
                    break
            if self.output_dir.is_dir():
                try:
                    self._flush_exports_locked()
                except OSError:
                    pass

    def latest_summary(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._entries[-1].to_dict() if self._entries else None


def resolve_safe_download_path(base_dir: Path, raw_name: str) -> Optional[Path]:
    """严格防止路径穿越，仅允许下载导出目录根下的白名单扩展名文件。"""
    if not raw_name or "\x00" in raw_name:
        return None
    # 解码前先检查原始片段，阻断双重编码与反斜杠穿越
    decoded = unquote(raw_name)
    if decoded != unquote(decoded):
        return None
    if "/" in decoded or "\\" in decoded or ".." in decoded or "\x00" in decoded:
        return None
    if not SAFE_DOWNLOAD_NAME_RE.fullmatch(decoded):
        return None
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / decoded).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError:
        return None
    if candidate.suffix.lower() not in ALLOWED_DOWNLOAD_EXTS:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _render_slate_html(manager: MomentSlateManager) -> str:
    """渲染单文件零外网依赖的暗色电影场记工作台 HTML。

    安全设计：
    - 全部服务端字段经 `html.escape` 转义，客户端动态轮询仅使用 DOM `textContent`（零 `innerHTML` 拼接）；
    - 无任何外部 CDN / 字体 / 图标请求，断网局域网直连即开；
    - 脚本标签使用标准 `<script defer>` 以保持严格兼容性。
    """
    entries = manager.entries
    total_cnt = len(entries)
    ok_cnt = sum(1 for e in entries if e.verdict == "OK")
    ng_cnt = sum(1 for e in entries if e.verdict == "NG")
    pass_rate = f"{(ok_cnt / total_cnt * 100.0):.0f}%" if total_cnt else "--"

    rows_html = []
    for e in reversed(entries):
        v_cls = "ok" if e.verdict == "OK" else ("ng" if e.verdict == "NG" else "pending")
        safe_tc = html.escape(e.timecode, quote=True)
        safe_verdict = html.escape(e.verdict, quote=True)
        if e.image_filename:
            safe_img = html.escape(e.image_filename, quote=True)
            img_cell = (
                f'<button type="button" class="thumb-btn" data-src="/files/{safe_img}" '
                f'data-cap="{html.escape(e.scene)}-{html.escape(e.shot)}-T{e.take:02d} ({safe_tc})">预览</button>'
            )
        else:
            img_cell = '<span class="muted">-</span>'
        rows_html.append(
            f'<tr data-verdict="{safe_verdict}">'
            f"<td>#{e.clip_id}</td>"
            f'<td class="nowrap"><strong>{html.escape(e.scene)}-{html.escape(e.shot)}-T{e.take:02d}</strong></td>'
            f'<td class="nowrap"><code>{safe_tc}</code> '
            f'<button type="button" class="copy-btn" data-tc="{safe_tc}" title="复制时间码">复制</button></td>'
            f"<td>{html.escape(e.trigger_source)}</td>"
            f'<td class="nowrap">{e.roll_deg:+.1f}° / {e.pitch_deg:+.1f}°</td>'
            f"<td>{'-' if e.headroom_pct is None else f'{e.headroom_pct:.1f}%'}</td>"
            f"<td>{html.escape(e.cut_joints or '无')}</td>"
            f'<td><span class="badge {v_cls}">{safe_verdict}</span></td>'
            f"<td>{html.escape(e.advice)}</td>"
            f"<td>{img_cell}</td>"
            "</tr>"
        )
    table_body = "\n".join(rows_html) or '<tr class="empty-row"><td colspan="10">暂无场记，按松果侧键或触发全绿自拍开始录制。</td></tr>'

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PineLens Pro · 影视场记工作台</title>
<style>
:root{{--bg:#0a0d12;--surface:#121821;--surface2:#1a222f;--border:#2e3c50;--text:#f0f5fc;--muted:#889ab2;--amber:#f59e0b;--ok:#22c55e;--danger:#ef4444}}
*{{box-sizing:border-box}}
body{{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--text);margin:0;padding:24px;line-height:1.45}}
.wrap{{max-width:1280px;margin:0 auto}}
.hero{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px;margin-bottom:20px;border-left:4px solid var(--amber);padding-left:14px}}
h1{{margin:0;font-size:24px;letter-spacing:.3px}}
.sub{{margin:4px 0 0;color:var(--muted);font-size:13px}}
.kpis{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:18px}}
.kpi{{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:14px 16px}}
.kpi .lbl{{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}}
.kpi .val{{font-size:28px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums}}
.kpi.ok .val{{color:var(--ok)}}.kpi.ng .val{{color:var(--danger)}}.kpi.amber .val{{color:var(--amber)}}
.toolbar{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:12px 14px;margin-bottom:16px}}
.group{{display:flex;flex-wrap:wrap;align-items:center;gap:8px}}
.btn,a.btn{{display:inline-flex;align-items:center;gap:6px;padding:8px 13px;border-radius:8px;border:1px solid var(--border);background:var(--surface2);color:var(--text);text-decoration:none;font-size:13px;cursor:pointer;transition:border-color .15s,background .15s}}
.btn:hover,a.btn:hover{{border-color:var(--amber)}}
.btn.primary,a.btn.primary{{background:var(--amber);border-color:var(--amber);color:#0a0d12;font-weight:600}}
.btn.active{{border-color:var(--amber);background:rgba(245,158,11,.16);color:#fcd34d}}
.toggle-label{{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--muted);cursor:pointer;padding:4px 8px}}
.table-wrap{{background:var(--surface);border:1px solid var(--border);border-radius:12px;overflow:auto}}
table{{width:100%;border-collapse:collapse;font-size:13px;min-width:780px}}
th,td{{padding:10px 12px;border-bottom:1px solid rgba(46,60,80,.65);text-align:left;vertical-align:middle}}
th{{position:sticky;top:0;background:var(--surface2);color:var(--muted);font-weight:600;font-size:12px;white-space:nowrap}}
tbody tr:hover{{background:rgba(245,158,11,.05)}}
tbody tr:last-child td{{border-bottom:none}}
.nowrap{{white-space:nowrap}}
.muted{{color:var(--muted)}}
code{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;background:var(--bg);padding:2px 6px;border-radius:5px;border:1px solid var(--border);font-size:12px}}
.badge{{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;border:1px solid currentColor}}
.badge.ok{{color:var(--ok);background:rgba(34,197,94,.12)}}
.badge.ng{{color:var(--danger);background:rgba(239,68,68,.12)}}
.badge.pending{{color:var(--amber);background:rgba(245,158,11,.12)}}
.copy-btn,.thumb-btn{{padding:3px 8px;border-radius:6px;border:1px solid var(--border);background:var(--surface2);color:var(--text);font-size:11px;cursor:pointer}}
.copy-btn:hover,.thumb-btn:hover{{border-color:var(--amber);color:#fcd34d}}
.empty-row td{{text-align:center;color:var(--muted);padding:34px 12px}}
.modal{{position:fixed;inset:0;background:rgba(5,7,10,.86);display:none;align-items:center;justify-content:center;padding:20px;z-index:50}}
.modal.open{{display:flex}}
.modal-card{{background:var(--surface);border:1px solid var(--border);border-radius:14px;max-width:92vw;max-height:90vh;padding:12px;display:flex;flex-direction:column;gap:10px}}
.modal-card img{{max-width:86vw;max-height:74vh;border-radius:8px;display:block}}
.modal-bar{{display:flex;justify-content:space-between;align-items:center;gap:12px;font-size:13px;color:var(--muted)}}
.toast{{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:var(--surface2);border:1px solid var(--amber);color:var(--text);padding:8px 16px;border-radius:999px;font-size:13px;display:none;z-index:60}}
.toast.show{{display:block}}
@media(max-width:768px){{
  body{{padding:12px}}
  .kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .kpi .val{{font-size:22px}}
}}
</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <div>
      <h1>PineLens Pro · 影视场记工作台</h1>
      <p class="sub">零外网依赖 · 零 USB 端点冲突 · Excel 直开 CSV 与 DaVinci Resolve CMX 3600 EDL</p>
    </div>
    <div class="sub" id="sync-status">已同步 · {total_cnt} 条记录</div>
  </header>

  <section class="kpis" aria-label="场记统计指标">
    <div class="kpi"><div class="lbl">总镜头数</div><div class="val" id="kpi-total">{total_cnt}</div></div>
    <div class="kpi ok"><div class="lbl">OK 镜头</div><div class="val" id="kpi-ok">{ok_cnt}</div></div>
    <div class="kpi ng"><div class="lbl">NG 镜头</div><div class="val" id="kpi-ng">{ng_cnt}</div></div>
    <div class="kpi amber"><div class="lbl">达标率</div><div class="val" id="kpi-rate">{pass_rate}</div></div>
  </section>

  <div class="toolbar">
    <div class="group">
      <a class="btn primary" href="/files/pinelens_slate.csv">下载 CSV 场记卡</a>
      <a class="btn" href="/files/pinelens_slate.edl">下载 CMX 3600 EDL</a>
      <a class="btn" href="/api/slate">JSON 接口</a>
    </div>
    <div class="group">
      <button type="button" class="btn filter-btn active" data-filter="ALL">全部</button>
      <button type="button" class="btn filter-btn" data-filter="OK">OK</button>
      <button type="button" class="btn filter-btn" data-filter="NG">NG</button>
      <button type="button" class="btn filter-btn" data-filter="PENDING">待审</button>
      <label class="toggle-label"><input type="checkbox" id="auto-poll"> 3秒自动轮询</label>
    </div>
  </div>

  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>#</th><th>场/镜/条</th><th>时间码</th><th>触发</th>
          <th>Roll / Pitch</th><th>头留白</th><th>切关节</th><th>判定</th><th>导演建议</th><th>截帧</th>
        </tr>
      </thead>
      <tbody id="slate-body">{table_body}</tbody>
    </table>
  </div>
</div>

<div class="modal" id="lightbox" role="dialog" aria-modal="true" aria-label="截帧放大预览">
  <div class="modal-card">
    <img id="lightbox-img" alt="场记截帧预览">
    <div class="modal-bar">
      <span id="lightbox-cap"></span>
      <button type="button" class="btn" id="lightbox-close">关闭</button>
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script defer>
(function(){{
  var curFilter = 'ALL';
  var pollTimer = null;
  var bodyEl = document.getElementById('slate-body');
  var statusEl = document.getElementById('sync-status');
  var modal = document.getElementById('lightbox');
  var modalImg = document.getElementById('lightbox-img');
  var modalCap = document.getElementById('lightbox-cap');
  var toastEl = document.getElementById('toast');

  function showToast(msg){{
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toastEl._t);
    toastEl._t = setTimeout(function(){{ toastEl.classList.remove('show'); }}, 1600);
  }}

  function applyFilter(){{
    var rows = bodyEl.querySelectorAll('tr[data-verdict]');
    for (var i = 0; i < rows.length; i++){{
      var v = rows[i].getAttribute('data-verdict') || '';
      rows[i].style.display = (curFilter === 'ALL' || v === curFilter) ? '' : 'none';
    }}
  }}

  function updateKpis(entries){{
    var total = entries.length, ok = 0, ng = 0;
    for (var i = 0; i < entries.length; i++){{
      if (entries[i].verdict === 'OK') ok++;
      else if (entries[i].verdict === 'NG') ng++;
    }}
    document.getElementById('kpi-total').textContent = String(total);
    document.getElementById('kpi-ok').textContent = String(ok);
    document.getElementById('kpi-ng').textContent = String(ng);
    document.getElementById('kpi-rate').textContent = total ? Math.round(ok * 100 / total) + '%' : '--';
    statusEl.textContent = '已同步 · ' + total + ' 条记录';
  }}

  function mkCell(text, cls){{
    var td = document.createElement('td');
    if (cls) td.className = cls;
    td.textContent = text;
    return td;
  }}

  function renderEntries(entries){{
    updateKpis(entries);
    while (bodyEl.firstChild) bodyEl.removeChild(bodyEl.firstChild);
    if (!entries.length){{
      var er = document.createElement('tr');
      er.className = 'empty-row';
      var td = mkCell('暂无场记，按松果侧键或触发全绿自拍开始录制。', '');
      td.colSpan = 10;
      er.appendChild(td);
      bodyEl.appendChild(er);
      return;
    }}
    for (var i = entries.length - 1; i >= 0; i--){{
      var e = entries[i];
      var tr = document.createElement('tr');
      var verdict = String(e.verdict || 'PENDING');
      tr.setAttribute('data-verdict', verdict);
      tr.appendChild(mkCell('#' + e.clip_id, ''));
      var ss = document.createElement('td');
      ss.className = 'nowrap';
      var st = document.createElement('strong');
      var takeStr = String(e.take || 1).padStart(2, '0');
      var label = String(e.scene || '') + '-' + String(e.shot || '') + '-T' + takeStr;
      st.textContent = label;
      ss.appendChild(st);
      tr.appendChild(ss);

      var tcTd = document.createElement('td');
      tcTd.className = 'nowrap';
      var codeEl = document.createElement('code');
      var tcVal = String(e.timecode || '');
      codeEl.textContent = tcVal;
      var cpBtn = document.createElement('button');
      cpBtn.type = 'button';
      cpBtn.className = 'copy-btn';
      cpBtn.setAttribute('data-tc', tcVal);
      cpBtn.textContent = '复制';
      tcTd.appendChild(codeEl);
      tcTd.appendChild(document.createTextNode(' '));
      tcTd.appendChild(cpBtn);
      tr.appendChild(tcTd);

      tr.appendChild(mkCell(String(e.trigger_source || ''), ''));
      var roll = Number(e.roll_deg || 0).toFixed(1);
      var pitch = Number(e.pitch_deg || 0).toFixed(1);
      tr.appendChild(mkCell((Number(e.roll_deg || 0) >= 0 ? '+' : '') + roll + '° / ' + (Number(e.pitch_deg || 0) >= 0 ? '+' : '') + pitch + '°', 'nowrap'));
      tr.appendChild(mkCell(e.headroom_pct == null ? '-' : Number(e.headroom_pct).toFixed(1) + '%', ''));
      tr.appendChild(mkCell(String(e.cut_joints || '无'), ''));

      var vTd = document.createElement('td');
      var badge = document.createElement('span');
      badge.className = 'badge ' + (verdict === 'OK' ? 'ok' : (verdict === 'NG' ? 'ng' : 'pending'));
      badge.textContent = verdict;
      vTd.appendChild(badge);
      tr.appendChild(vTd);

      tr.appendChild(mkCell(String(e.advice || ''), ''));

      var iTd = document.createElement('td');
      if (e.image_filename){{
        var tb = document.createElement('button');
        tb.type = 'button';
        tb.className = 'thumb-btn';
        tb.setAttribute('data-src', '/files/' + encodeURIComponent(String(e.image_filename)));
        tb.setAttribute('data-cap', label + ' (' + tcVal + ')');
        tb.textContent = '预览';
        iTd.appendChild(tb);
      }} else {{
        var sp = document.createElement('span');
        sp.className = 'muted';
        sp.textContent = '-';
        iTd.appendChild(sp);
      }}
      tr.appendChild(iTd);
      bodyEl.appendChild(tr);
    }}
    applyFilter();
  }}

  function refreshSlate(){{
    fetch('/api/slate', {{cache:'no-store'}}).then(function(r){{ return r.json(); }}).then(function(d){{
      if (d && d.ok && Array.isArray(d.entries)) renderEntries(d.entries);
    }}).catch(function(){{ statusEl.textContent = '轮询离线，稍后重试'; }});
  }}

  document.querySelectorAll('.filter-btn').forEach(function(btn){{
    btn.addEventListener('click', function(){{
      curFilter = btn.getAttribute('data-filter') || 'ALL';
      document.querySelectorAll('.filter-btn').forEach(function(b){{ b.classList.remove('active'); }});
      btn.classList.add('active');
      applyFilter();
    }});
  }});

  document.getElementById('auto-poll').addEventListener('change', function(ev){{
    if (ev.target.checked){{
      refreshSlate();
      pollTimer = setInterval(refreshSlate, 3000);
      showToast('已开启 3 秒自动轮询');
    }} else {{
      clearInterval(pollTimer);
      pollTimer = null;
      showToast('已关闭自动轮询');
    }}
  }});

  bodyEl.addEventListener('click', function(ev){{
    var t = ev.target;
    if (t.classList.contains('copy-btn')){{
      var tc = t.getAttribute('data-tc') || '';
      if (navigator.clipboard && navigator.clipboard.writeText){{
        navigator.clipboard.writeText(tc).then(function(){{ showToast('已复制时间码 ' + tc); }}).catch(function(){{ showToast(tc); }});
      }} else {{
        var ta = document.createElement('textarea');
        ta.value = tc;
        document.body.appendChild(ta);
        ta.select();
        try {{ document.execCommand('copy'); showToast('已复制时间码 ' + tc); }} catch (err) {{ showToast(tc); }}
        document.body.removeChild(ta);
      }}
    }} else if (t.classList.contains('thumb-btn')){{
      modalImg.src = t.getAttribute('data-src') || '';
      modalCap.textContent = t.getAttribute('data-cap') || '';
      modal.classList.add('open');
    }}
  }});

  function closeModal(){{ modal.classList.remove('open'); modalImg.src = ''; }}
  document.getElementById('lightbox-close').addEventListener('click', closeModal);
  modal.addEventListener('click', function(ev){{ if (ev.target === modal) closeModal(); }});
  document.addEventListener('keydown', function(ev){{ if (ev.key === 'Escape' && modal.classList.contains('open')) closeModal(); }});
}})();
</script>
</body>
</html>"""


class SlateHttpServer:
    """轻量局域网 HTTP 场记下载页（默认端口 8783）。"""

    def __init__(self, httpd: ThreadingHTTPServer) -> None:
        self._httpd = httpd
        self._thread: Optional[threading.Thread] = None

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pinelens-slate-http")
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None

    def __enter__(self) -> "SlateHttpServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_slate_http_server(
    manager: MomentSlateManager,
    *,
    host: str = "0.0.0.0",
    port: int = DEFAULT_SLATE_PORT,
) -> SlateHttpServer:
    class SlateHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(self, code: int, body: bytes, content_type: str, *, download_name: str = "") -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if download_name:
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            raw_path = self.path.split("?", 1)[0]
            if raw_path in ("/", "/index.html"):
                page = _render_slate_html(manager).encode("utf-8")
                self._send_bytes(200, page, "text/html; charset=utf-8")
                return
            if raw_path == "/api/slate":
                data = json.dumps(
                    {"ok": True, "entries": [e.to_dict() for e in manager.entries]},
                    ensure_ascii=False,
                ).encode("utf-8")
                self._send_bytes(200, data, "application/json; charset=utf-8")
                return
            if raw_path.startswith("/files/"):
                raw_name = raw_path[len("/files/") :]
                target = resolve_safe_download_path(manager.output_dir, raw_name)
                if target is None:
                    self._send_bytes(403, b'{"ok":false,"error":"forbidden_path"}', "application/json; charset=utf-8")
                    return
                ctype, _ = mimetypes.guess_type(target.name)
                if target.suffix.lower() == ".csv":
                    ctype = "text/csv; charset=utf-8"
                elif target.suffix.lower() == ".edl":
                    ctype = "text/plain; charset=utf-8"
                elif not ctype:
                    ctype = "application/octet-stream"
                dl = target.name if target.suffix.lower() in (".csv", ".edl") else ""
                self._send_bytes(200, target.read_bytes(), ctype, download_name=dl)
                return
            self._send_bytes(404, b'{"ok":false,"error":"not_found"}', "application/json; charset=utf-8")

    httpd = ThreadingHTTPServer((host, int(port)), SlateHandler)
    httpd.daemon_threads = True
    return SlateHttpServer(httpd)
