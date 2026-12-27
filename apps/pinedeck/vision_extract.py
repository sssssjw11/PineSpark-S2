"""PineDeck Pro 视觉提取、结构化解析与安全审计模块。

三种工作模式：
1. `TABLE_OCR`（纸单/表格结构化入机）：优先调用 `minicpm-v-ocr-1.0` 提取原文字段，
   再由 `MiniCPM-V-4.7-35B-A3B` 归一化为标准 JSON / TSV 字段表；无 key 或离线演练
   时提供显式标注的 Demo 样例，零道具开机即跑。
2. `KVM_FIX`（口袋 AI KVM 排障）：拍报错/蓝屏/断网终端屏，识别错误码并生成修复命令
   序列，所有命令必须经过静态安全审计引擎分级（`safe` / `caution` / `blocked`）。
3. `LUMI_TOUCH`（视觉触摸板代操作 Lumi 模式）：识别屏幕目标控件并返回归一化
   `(nx, ny)` 坐标与动作建议，供 USB HID 触摸板精准点击或滑动。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from pinecore.config import MAP_MODELS
    from pinecore.map_client import MapClient
except ImportError:  # pragma: no cover - 兼容独立目录导入
    MAP_MODELS = {
        "vision_pro": "MiniCPM-V-4.7-35B-A3B",
        "ocr": "minicpm-v-ocr-1.0",
    }
    MapClient = Any  # type: ignore[misc,assignment]


class DeckMode(str, Enum):
    """PineDeck Pro 三种核心工作模式。"""

    TABLE_OCR = "table_ocr"
    KVM_FIX = "kvm_fix"
    LUMI_TOUCH = "lumi_touch"

    @property
    def label(self) -> str:
        if self == DeckMode.TABLE_OCR:
            return "纸单入机"
        if self == DeckMode.KVM_FIX:
            return "KVM排障"
        return "视觉触控"

    def next_mode(self) -> "DeckMode":
        order = (DeckMode.TABLE_OCR, DeckMode.KVM_FIX, DeckMode.LUMI_TOUCH)
        idx = order.index(self)
        return order[(idx + 1) % len(order)]


@dataclass(frozen=True)
class TableField:
    """纸单/表格提取后的单个键值字段。"""

    key: str
    value: str
    confidence: float = 1.0
    formula_risk: bool = False


@dataclass
class TableExtractionResult:
    """标准 JSON + TSV 结构化表格提取结果。"""

    title: str
    fields: List[TableField] = field(default_factory=list)
    headers: List[str] = field(default_factory=list)
    rows: List[List[str]] = field(default_factory=list)
    source_model: str = ""
    raw_text: str = ""
    is_demo: bool = False
    _fields_dirty: bool = field(default=False, repr=False, compare=False)

    def to_tsv(self, *, sanitize_formulas: bool = False) -> str:
        """导出为可直接粘贴进 Excel / WPS 的标准 TSV 文本。"""

        def _clean(cell: str) -> str:
            text = str(cell).replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
            if sanitize_formulas and _is_formula_injection_risk(text):
                return "'" + text
            return text

        lines: List[str] = []
        has_table = bool(self.headers and self.rows)
        # 若审单过程中编辑过 fields 且同时存在明细二维表，先输出已更新的 fields 汇总区
        # 再附明细表，确保物理注入 100% 包含口头改动的字段值且不丢明细行。
        if self.fields and (not has_table or self._fields_dirty):
            lines.append("字段\t内容")
            for item in self.fields:
                lines.append(f"{_clean(item.key)}\t{_clean(item.value)}")
            if has_table:
                lines.append("")
        if has_table:
            lines.append("\t".join(_clean(h) for h in self.headers))
            for row in self.rows:
                padded = list(row) + [""] * max(0, len(self.headers) - len(row))
                lines.append("\t".join(_clean(c) for c in padded[: len(self.headers)]))
        return "\n".join(lines)

    def to_json_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "fields": [
                {
                    "key": f.key,
                    "value": f.value,
                    "confidence": round(f.confidence, 3),
                    "formula_risk": f.formula_risk,
                }
                for f in self.fields
            ],
            "headers": list(self.headers),
            "rows": [list(r) for r in self.rows],
            "tsv": self.to_tsv(),
            "source_model": self.source_model,
            "is_demo": self.is_demo,
        }

    def to_json_str(self) -> str:
        return json.dumps(self.to_json_dict(), ensure_ascii=False, indent=2)

    def update_field(self, key_or_index: str | int, new_value: str) -> Tuple[str, str]:
        """按字段名或索引更新值，返回 `(old_value, field_key)`。"""
        if isinstance(key_or_index, bool):
            raise TypeError("字段索引不能为布尔值")
        clean_val = str(new_value)
        risk = _is_formula_injection_risk(clean_val)
        if isinstance(key_or_index, int) or (isinstance(key_or_index, str) and key_or_index.isdigit()):
            idx = int(key_or_index)
            if 0 <= idx < len(self.fields):
                old = self.fields[idx]
                self.fields[idx] = replace(old, value=clean_val, formula_risk=risk)
                self._sync_single_row_if_matched(old.key, clean_val)
                self._fields_dirty = True
                return old.value, old.key
            raise IndexError(f"字段索引越界: {idx}（共 {len(self.fields)} 项）")

        target_key = str(key_or_index).strip()
        if not target_key:
            raise ValueError("字段名不能为空")
        for idx, item in enumerate(self.fields):
            if item.key == target_key:
                self.fields[idx] = replace(item, value=clean_val, formula_risk=risk)
                self._sync_single_row_if_matched(target_key, clean_val)
                self._fields_dirty = True
                return item.value, item.key
        # 允许口头审单追加新字段
        self.fields.append(TableField(key=target_key, value=clean_val, confidence=1.0, formula_risk=risk))
        self._fields_dirty = True
        return "", target_key

    def _sync_single_row_if_matched(self, key: str, value: str) -> None:
        """若当前二维表仅有 1 行且包含同名列，同步更新该单元格保持双向一致。"""
        if len(self.rows) == 1 and key in self.headers:
            col = self.headers.index(key)
            while len(self.rows[0]) <= col:
                self.rows[0].append("")
            self.rows[0][col] = value


@dataclass(frozen=True)
class KvmCommand:
    """经安全审计的单个 KVM 修复命令。"""

    cmd: str
    reason: str
    risk: str = "safe"          # "safe" | "caution" | "blocked"
    blocked: bool = False
    block_reason: str = ""
    enabled: bool = True


@dataclass
class KvmAuditReport:
    """口袋 AI KVM 排障分析与可审计命令序列。"""

    error_code: str
    summary: str
    commands: List[KvmCommand] = field(default_factory=list)
    source_model: str = ""
    raw_text: str = ""
    is_demo: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_code": self.error_code,
            "summary": self.summary,
            "commands": [
                {
                    "cmd": c.cmd,
                    "reason": c.reason,
                    "risk": c.risk,
                    "blocked": c.blocked,
                    "block_reason": c.block_reason,
                    "enabled": c.enabled and not c.blocked,
                }
                for c in self.commands
            ],
            "source_model": self.source_model,
            "is_demo": self.is_demo,
        }


@dataclass(frozen=True)
class TouchTarget:
    """视觉触摸板代操作目标（归一化坐标 `[0.0, 1.0]`）。"""

    label: str
    nx: float
    ny: float
    action: str = "click"       # "click" | "right_click" | "double_click" | "move" | "scroll"
    wheel: int = 0
    confidence: float = 1.0
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "nx": round(self.nx, 4),
            "ny": round(self.ny, 4),
            "action": self.action,
            "wheel": self.wheel,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
        }


@dataclass
class LumiTouchResult:
    """视觉触摸板识别结果集合。"""

    screen_summary: str
    targets: List[TouchTarget] = field(default_factory=list)
    selected_index: int = 0
    source_model: str = ""
    raw_text: str = ""
    is_demo: bool = False

    @property
    def selected_target(self) -> Optional[TouchTarget]:
        if 0 <= self.selected_index < len(self.targets):
            return self.targets[self.selected_index]
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "screen_summary": self.screen_summary,
            "selected_index": self.selected_index,
            "targets": [t.to_dict() for t in self.targets],
            "source_model": self.source_model,
            "is_demo": self.is_demo,
        }


_ALLOWED_TOUCH_ACTIONS = frozenset({"click", "right_click", "double_click", "move", "scroll"})
_RISK_ORDER = {"safe": 0, "caution": 1, "blocked": 2}

_CRITICAL_POSIX_DIRS = r"(?:/+|/\*+|/\.+|~|\$HOME|\$\{HOME\}|/(?:etc|usr|var|boot|root|bin|sbin|lib|lib64|dev|proc|sys)(?:/[^\s;|&]*)?)"

# 绝对硬拦截正则（匹配任一即阻断，绝不允许绕过）
# 注意：`/`、`~`、`*` 属于非单词字符，结尾不可使用 `\b`，统一使用 `(?=\s|$|[;|&])`
_BLOCKED_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"\brm(?=\s)[^\n;|&]*-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+[\"']?{_CRITICAL_POSIX_DIRS}[\"']?(?=\s|$|[;|&])", re.I), "破坏性递归删除根目录/系统目录"),
    (re.compile(rf"\brm(?=\s)[^\n;|&]*-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+[\"']?{_CRITICAL_POSIX_DIRS}[\"']?(?=\s|$|[;|&])", re.I), "破坏性递归删除根目录/系统目录"),
    (re.compile(rf"\brm(?=\s)(?=[^\n;|&]*\s(?:-[a-zA-Z]*r[a-zA-Z]*|--recursive)(?=\s|$))(?=[^\n;|&]*\s(?:-[a-zA-Z]*f[a-zA-Z]*|--force)(?=\s|$))[^\n;|&]*\s+[\"']?{_CRITICAL_POSIX_DIRS}[\"']?(?=\s|$|[;|&])", re.I), "破坏性拆分参数递归强删根目录/系统目录"),
    (re.compile(r"\brm(?=\s)(?=[^\n;|&]*\s(?:-[a-zA-Z]*r|--recursive))(?=[^\n;|&]*\s(?:-[a-zA-Z]*f|--force))[^\n;|&]*[\"']?[a-z]:[\\/]", re.I), "破坏性递归强删 Windows 驱动器路径"),
    (re.compile(r"\b(mkfs(\.[a-z0-9]+)?|wipefs|fdisk|parted|sfdisk|diskpart)(?=\s|$|[;|&])", re.I), "磁盘分区/格式化危险命令"),
    (re.compile(r"\bdd\b[^\n;|&]*\bof\s*=\s*/dev/", re.I), "直写裸块设备存在毁盘风险"),
    (re.compile(r"\bformat(\.com)?\s+[a-z]:", re.I), "Windows 磁盘格式化命令"),
    (re.compile(r"\bbcdedit\b[^\n;|&]*(/delete|/deletevalue)", re.I), "删除启动引导项危险命令"),
    (re.compile(r"\b(del|erase)\b[^\n;|&]*/[fsq][^\n;|&]*[\"']?[a-z]:[\\/]", re.I), "Windows 递归强删系统盘文件"),
    (re.compile(r"\b(rd|rmdir)\b[^\n;|&]*/s[^\n;|&]*[\"']?[a-z]:[\\/]", re.I), "Windows 递归删除目录树"),
    (re.compile(r"\b(remove-item|ri)(?=\s)(?=[^\n;|&]*\s-(?:r|rec|recurse)(?=\s|$))(?=[^\n;|&]*\s-(?:fo|force)(?=\s|$))", re.I), "PowerShell 递归强删命令（含短别名）"),
    (re.compile(r"\b(shutdown|reboot|poweroff|halt|stop-computer|restart-computer)(?=\s|$|[;|&])", re.I), "关机/重启系统命令（需人工执行）"),
    (re.compile(r"\binit\s+[06](?=\s|$|[;|&])", re.I), "切换运行级至停机/重启"),
    (re.compile(r"\b(curl|wget|irm|iwr|invoke-restmethod|invoke-webrequest)\b[^\n]*\|[^\n]*\b(sh|bash|zsh|dash|python3?|pwsh|powershell)(?=\s|$|[;|&])", re.I), "远程下载直连管道执行"),
    (re.compile(r"\b(iex|invoke-expression)(?=\s|\(|$|[;|&])", re.I), "PowerShell 动态代码执行风险"),
    (re.compile(r"\b(powershell|pwsh)(\.exe)?\b[^\n]*\s-(?:e|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)(?=\s|$|[;|&])", re.I), "编码混淆 PowerShell 命令"),
    (re.compile(rf"\bchmod(?=\s)[^\n;|&]*(?:-[a-zA-Z]*r[a-zA-Z]*|--recursive)[^\n;|&]*\s+[\"']?{_CRITICAL_POSIX_DIRS}[\"']?(?=\s|$|[;|&])", re.I), "破坏系统根目录/关键目录权限"),
    (re.compile(rf"\bchown(?=\s)[^\n;|&]*(?:-[a-zA-Z]*r[a-zA-Z]*|--recursive)[^\n;|&]*\s+[\"']?{_CRITICAL_POSIX_DIRS}[\"']?(?=\s|$|[;|&])", re.I), "破坏系统根目录/关键目录属主"),
    (re.compile(r"\bfind\b[^\n;|&]*\s-(?:delete|exec\s+[^\n;|&]*\brm\b)", re.I), "find 递归删除危险命令"),
    (re.compile(r"\bxargs\b[^\n;|&]*\brm\b", re.I), "管道 xargs 批量删除危险命令"),
    (re.compile(r"\breg\s+delete\s+hk(lm|cr)", re.I), "删除系统注册表主键"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", re.I), "Fork 炸弹拒绝服务"),
    (re.compile(r"\b(cat|type|get-content|gc|head|tail|less|more|base64|xxd|strings)\b[^\n;|&]*(id_rsa|id_ed25519|\.ssh/|/etc/shadow|/etc/sudoers)", re.I), "读取私钥或敏感凭据"),
    (re.compile(r"\b(env|printenv|set)\b[^\n]*\|\s*(curl|wget|nc|ncat)(?=\s|$|[;|&])", re.I), "环境变量外传风险"),
    (re.compile(r"\bnc(at)?\b[^\n;|&]*\s-e\s+", re.I), "反弹 Shell 危险命令"),
    (re.compile(r"\beval\s+", re.I), "禁止 eval 动态执行未审计命令"),
    (re.compile(r">{1,2}\s*[\"']?(?:/dev/|/etc/|/boot/|/usr/|/root/\.ssh|~?/\.bashrc|~?/\.profile|[a-z]:[\\/]windows)", re.I), "重定向覆写系统设备/关键文件"),
)

# 高危警示正则（不硬阻断，但标记 caution 并要求审单关注）
_CAUTION_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsudo\b", re.I), "包含提权操作 sudo"),
    (re.compile(r"\b(netsh|ipconfig\s+/(release|renew|flushdns)|set-netadapter|restart-netadapter)\b", re.I), "改动网络配置/网卡状态"),
    (re.compile(r"\b(systemctl|service)\s+(restart|stop|disable|mask)\b", re.I), "停止或重启系统服务"),
    (re.compile(r"\b(kill|pkill|killall|taskkill|stop-process)\b", re.I), "终止运行中进程"),
    (re.compile(r"\b(iptables|ufw|nft|netsh\s+advfirewall)\b", re.I), "修改防火墙规则"),
    (re.compile(r"\b(chmod|chown|icacls|takeown)\b", re.I), "修改文件权限或属主"),
    (re.compile(r"\breg\s+add\b", re.I), "写入系统注册表"),
    (re.compile(r"\b(apt|apt-get|yum|dnf|pacman|pip3?|npm|winget|choco)\s+(install|remove|uninstall|purge)\b", re.I), "安装或卸载软件包"),
    (re.compile(r"\bsfc\s+/scannow\b|\bdism\b", re.I), "系统修复命令（耗时较长）"),
    (re.compile(r"\brm\s+", re.I), "删除文件命令，请人工确认路径"),
    (re.compile(r">{1,2}|<", re.I), "包含文件重定向，请人工确认目标路径"),
)

_SAFE_COMMANDS_RE: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^ping(?:\s|$)", re.I),
    re.compile(r"^ipconfig(?:\s+/(?:all|displaydns))?$", re.I),
    re.compile(r"^ip(?:\s+(?:addr|a|route|r|link|neigh)(?:\s+show)?(?:\s+[\w.-]+)?)?$", re.I),
    re.compile(r"^ifconfig(?:\s+[\w.-]+)?$", re.I),
    re.compile(r"^ss(?:\s+-[a-zA-Z0-9]+)*$", re.I),
    re.compile(r"^netstat(?:\s+-[a-zA-Z0-9]+)*$", re.I),
    re.compile(r"^(nslookup|dig|tracert|traceroute|arp|route|uptime|whoami|hostname|uname|df|free)(?:\s|$)", re.I),
    re.compile(r"^(dmesg|journalctl)(?:\s|$)", re.I),
    re.compile(r"^(get-netadapter|get-netipaddress|test-connection|get-process|get-service)(?:\s|$)", re.I),
    re.compile(r"^(sc\s+query|systemctl\s+status)(?:\s|$)", re.I),
    re.compile(r"^(ls|dir)(?:\s|$)", re.I),
    re.compile(r"^python3?\s+--version$", re.I),
    re.compile(r"^echo(?:\s|$)", re.I),
    re.compile(r"^(ps|top\s+-b\s+-n\s+1)(?:\s|$)", re.I),
    # curl -I / -i 仅放行只读探测，拒绝 -X DELETE/POST/PUT、-d/--data/-F/-o/-O/-T
    re.compile(r"^curl\s+(?=.*(?:^|\s)-[iI](?:\s|$))(?!.*(?:\s(?:-X|--request)\s+(?!GET\b|HEAD\b)|\s(?:-d|--data\S*|-F|--form|-T|--upload-file|-o|--output|-O|--remote-name)\b))", re.I),
)

_BIDI_OR_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_NESTED_SHELL_RE = re.compile(r"\b(?:sh|bash|zsh|dash|cmd(?:\.exe)?)\s+(?:-c|/c|/k)\s+(.+)$", re.I)
_QUOTE_SPLIT_RE = re.compile(r"([A-Za-z0-9_])[\"']([A-Za-z0-9_])")
_INLINE_QUOTED_WORD_RE = re.compile(r"[\"']([A-Za-z0-9_-]+)[\"']")

_NUM_LITERAL_RE = re.compile(r"^[+-]?\d+(\.\d+)?%?$")
_PHONE_LIKE_RE = re.compile(r"^\+\d[\d\s-]{6,}$")


def _normalize_cmd_for_audit(cmd: str) -> str:
    """规范化命令以识别引号拆字（`r"m"`）、前导反斜杠转义（`\\rm`）等常见绕过。"""
    s = cmd.strip()
    # 剥离单字符反斜杠命令转义（如 \rm -> rm），保留 Windows 盘符路径 C:\
    s = re.sub(r"(^|[\s;|&])\\([A-Za-z])", r"\1\2", s)
    # 去除成对空引号 "" / ''
    s = s.replace('""', "").replace("''", "")
    # 反复折叠单词内部的引号拆字（先去成对包裹 "m" -> m，再折叠 r"m -> rm）
    prev = None
    while prev != s:
        prev = s
        s = _INLINE_QUOTED_WORD_RE.sub(r"\1", s)
        s = _QUOTE_SPLIT_RE.sub(r"\1\2", s)
    return s


def _is_formula_injection_risk(value: str) -> bool:
    """检查表格单元格是否可能触发 Excel/WPS 公式注入（放行纯数字/电话号码）。"""
    text = value.strip()
    if not text or text[0] not in ("=", "+", "-", "@"):
        return False
    if text[0] in ("+", "-") and (_NUM_LITERAL_RE.match(text) or _PHONE_LIKE_RE.match(text)):
        return False
    return True


def _strip_outer_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _split_shell_segments(cmd: str) -> List[str]:
    """按 `;`、`&&`、`||`、单 `&`、单 `|`、`\\n` 逐段拆分，防止 `ping & evil` 或 `echo | tee` 逃逸。"""
    parts = [p.strip() for p in re.split(r"(?:&&|\|\||[;|&]|\n)", cmd) if p.strip()]
    return parts if parts else [cmd.strip()]


def audit_kvm_command(cmd: str, reason: str = "", *, _depth: int = 0) -> KvmCommand:
    """对单条 KVM 修复命令执行静态安全审计分级。"""
    raw = str(cmd or "")
    cleaned = raw.strip()
    if not cleaned:
        return KvmCommand(
            cmd="",
            reason=reason,
            risk="blocked",
            blocked=True,
            block_reason="空命令已拦截",
            enabled=False,
        )
    if any(ord(ch) < 32 and ch not in ("\t",) for ch in raw) or _BIDI_OR_ZERO_WIDTH_RE.search(raw):
        return KvmCommand(
            cmd=cleaned.replace("\n", " "),
            reason=reason,
            risk="blocked",
            blocked=True,
            block_reason="包含换行、不可见控制字符或双向覆盖符",
            enabled=False,
        )
    if len(cleaned) > 300:
        return KvmCommand(
            cmd=cleaned[:300],
            reason=reason,
            risk="blocked",
            blocked=True,
            block_reason="单条命令超过 300 字符安全上限",
            enabled=False,
        )

    normalized = _normalize_cmd_for_audit(cleaned)
    probe_texts = (cleaned, normalized) if normalized != cleaned else (cleaned,)

    # 先对整串（原串与去拆字规范化串）做跨管道危险特征匹配（如 curl ... | sh）
    for text_variant in probe_texts:
        for pat, msg in _BLOCKED_PATTERNS:
            if pat.search(text_variant):
                return KvmCommand(
                    cmd=cleaned,
                    reason=reason,
                    risk="blocked",
                    blocked=True,
                    block_reason=msg,
                    enabled=False,
                )

    # 防御命令替换注入 `$(...)` 或反引号执行
    if "$(" in cleaned or "`" in cleaned:
        return KvmCommand(
            cmd=cleaned,
            reason=reason,
            risk="blocked",
            blocked=True,
            block_reason="禁止未审计的命令替换语法 $(...) 或反引号",
            enabled=False,
        )

    worst_risk = "safe"
    notes: List[str] = []
    # 若原串与规范化串存在拆字差异，至少不得放行 safe
    if normalized != cleaned and _RISK_ORDER["caution"] > _RISK_ORDER[worst_risk]:
        worst_risk = "caution"
        notes.append("包含引号拆字/转义语法，需人工复核")

    for seg in _split_shell_segments(normalized):
        # 递归检查 `sh -c "..."` / `cmd /c "..."` 包装层
        if _depth < 2:
            nested = _NESTED_SHELL_RE.search(seg)
            if nested:
                inner = _strip_outer_quotes(nested.group(1))
                inner_audit = audit_kvm_command(inner, reason, _depth=_depth + 1)
                if inner_audit.blocked:
                    return KvmCommand(
                        cmd=cleaned,
                        reason=reason,
                        risk="blocked",
                        blocked=True,
                        block_reason=f"嵌套命令拦截：{inner_audit.block_reason}",
                        enabled=False,
                    )
                if _RISK_ORDER["caution"] > _RISK_ORDER[worst_risk]:
                    worst_risk = "caution"
                note = "包含嵌套 Shell 解释器调用，需人工复核"
                if note not in notes:
                    notes.append(note)
                continue

        for pat, msg in _BLOCKED_PATTERNS:
            if pat.search(seg):
                return KvmCommand(
                    cmd=cleaned,
                    reason=reason,
                    risk="blocked",
                    blocked=True,
                    block_reason=msg,
                    enabled=False,
                )
        matched_caution = False
        for pat, msg in _CAUTION_PATTERNS:
            if pat.search(seg):
                matched_caution = True
                if _RISK_ORDER["caution"] > _RISK_ORDER[worst_risk]:
                    worst_risk = "caution"
                if msg not in notes:
                    notes.append(msg)
        if not matched_caution:
            if not any(pat.search(seg) for pat in _SAFE_COMMANDS_RE):
                if _RISK_ORDER["caution"] > _RISK_ORDER[worst_risk]:
                    worst_risk = "caution"
                note = "未列入只读白名单，请人工复核"
                if note not in notes:
                    notes.append(note)

    eff_reason = reason.strip()
    if notes and not eff_reason:
        eff_reason = "；".join(notes)
    elif notes:
        eff_reason = f"{eff_reason}（{'；'.join(notes)}）"
    return KvmCommand(
        cmd=cleaned,
        reason=eff_reason or "只读诊断命令",
        risk=worst_risk,
        blocked=False,
        block_reason="",
        enabled=True,
    )


def _extract_json_blob(raw_text: str) -> Optional[Any]:
    """从大模型自由文本或 Markdown 代码块中稳健提取 JSON 对象/数组。"""
    text = (raw_text or "").strip()
    if not text:
        return None
    # 1. 优先尝试 Markdown ```json ... ``` 围栏
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.I)
    candidates = [fenced.group(1).strip()] if fenced else []
    candidates.append(text)
    # 2. 尝试定位最外层 { ... } 或 [ ... ]
    first_obj = text.find("{")
    last_obj = text.rfind("}")
    if 0 <= first_obj < last_obj:
        candidates.append(text[first_obj : last_obj + 1])
    first_arr = text.find("[")
    last_arr = text.rfind("]")
    if 0 <= first_arr < last_arr:
        candidates.append(text[first_arr : last_arr + 1])

    for cand in candidates:
        try:
            return json.loads(cand)
        except ValueError:
            # 容忍末尾多余逗号
            repaired = re.sub(r",\s*([}\]])", r"\1", cand)
            try:
                return json.loads(repaired)
            except ValueError:
                continue
    return None


def parse_table_response(raw_text: str, *, source_model: str = "") -> TableExtractionResult:
    """解析 OCR/VLM 返回的表格/纸单 JSON 或自由文本，输出标准结构化结果。"""
    blob = _extract_json_blob(raw_text)
    title = "纸单识别结果"
    fields: List[TableField] = []
    headers: List[str] = []
    rows: List[List[str]] = []

    if isinstance(blob, dict):
        if blob.get("title"):
            title = str(blob["title"]).strip()
        raw_fields = blob.get("fields")
        if isinstance(raw_fields, list):
            for item in raw_fields:
                if isinstance(item, dict):
                    k = str(item.get("key") or item.get("name") or "").strip()
                    v = str(item.get("value") if item.get("value") is not None else "").strip()
                    try:
                        conf = float(item.get("confidence", 1.0))
                    except (TypeError, ValueError):
                        conf = 1.0
                    if k:
                        fields.append(TableField(k, v, max(0.0, min(1.0, conf)), _is_formula_injection_risk(v)))
        elif isinstance(raw_fields, dict):
            for k, v in raw_fields.items():
                ks, vs = str(k).strip(), str(v).strip()
                if ks:
                    fields.append(TableField(ks, vs, 1.0, _is_formula_injection_risk(vs)))

        raw_headers = blob.get("headers") or blob.get("columns")
        if isinstance(raw_headers, list):
            headers = [str(h).strip() for h in raw_headers if str(h).strip()]
        raw_rows = blob.get("rows")
        if isinstance(raw_rows, list):
            for r in raw_rows:
                if isinstance(r, list):
                    rows.append([str(c).strip() for c in r])
                elif isinstance(r, dict) and headers:
                    rows.append([str(r.get(h, "")).strip() for h in headers])

        # 若未给 fields 但给了 flat dict，兜底展开标量项
        if not fields and not rows:
            for k, v in blob.items():
                if k in ("title", "headers", "columns", "rows", "tsv", "notes"):
                    continue
                if isinstance(v, (str, int, float, bool)):
                    vs = str(v).strip()
                    fields.append(TableField(str(k).strip(), vs, 0.9, _is_formula_injection_risk(vs)))
    elif isinstance(blob, list):
        for idx, item in enumerate(blob):
            if isinstance(item, dict):
                if "key" in item and "value" in item:
                    k, v = str(item["key"]).strip(), str(item["value"]).strip()
                    fields.append(TableField(k, v, 0.95, _is_formula_injection_risk(v)))
                else:
                    if not headers:
                        headers = [str(k) for k in item.keys()]
                    rows.append([str(item.get(h, "")).strip() for h in headers])
            elif isinstance(item, list):
                if idx == 0 and not headers:
                    headers = [str(c).strip() for c in item]
                else:
                    rows.append([str(c).strip() for c in item])

    # 文本兜底解析（支持竖线表格、制表符表格、`键: 值` 行）
    if not fields and not rows and raw_text:
        for line in raw_text.splitlines():
            s = line.strip()
            if not s or s.startswith("```"):
                continue
            if "|" in s and s.count("|") >= 2:
                cells = [c.strip() for c in s.strip("|").split("|")]
                if all(re.fullmatch(r":?-+:?", c) for c in cells if c):
                    continue
                if not headers:
                    headers = cells
                else:
                    rows.append(cells)
                continue
            if "\t" in s:
                cells = [c.strip() for c in s.split("\t")]
                if not headers:
                    headers = cells
                else:
                    rows.append(cells)
                continue
            m = re.match(r"^([^:：]{1,24})[:：]\s*(.+)$", s)
            if m:
                k, v = _strip_outer_quotes(m.group(1)), _strip_outer_quotes(m.group(2))
                fields.append(TableField(k, v, 0.75, _is_formula_injection_risk(v)))

    # 若只有二维表而没有 fields，自动生成前几行摘要字段便于 2.4 寸屏预览
    if not fields and headers and rows:
        for r_idx, row in enumerate(rows[:6]):
            preview = " / ".join(c for c in row[:3] if c)
            if preview:
                fields.append(TableField(f"行{r_idx + 1}", preview, 0.9, any(_is_formula_injection_risk(c) for c in row)))

    return TableExtractionResult(
        title=title,
        fields=fields,
        headers=headers,
        rows=rows,
        source_model=source_model,
        raw_text=raw_text or "",
    )


def parse_kvm_response(raw_text: str, *, source_model: str = "") -> KvmAuditReport:
    """解析 KVM 排障模型输出并对全部建议命令强制执行安全审计。"""
    blob = _extract_json_blob(raw_text)
    error_code = "UNKNOWN"
    summary = ""
    raw_cmds: List[Tuple[str, str]] = []

    if isinstance(blob, dict):
        error_code = str(blob.get("error_code") or blob.get("code") or "UNKNOWN").strip()[:64]
        summary = str(blob.get("summary") or blob.get("diagnosis") or "").strip()
        items = blob.get("commands") or blob.get("steps") or []
        if isinstance(items, list):
            for it in items:
                if isinstance(it, str):
                    raw_cmds.append((it, ""))
                elif isinstance(it, dict):
                    cmd_text = str(it.get("cmd") or it.get("command") or "").strip()
                    reason_text = str(it.get("reason") or it.get("desc") or "").strip()
                    raw_cmds.append((cmd_text, reason_text))
    else:
        text = (raw_text or "").strip()
        code_m = re.search(r"\b(0x[0-9a-fA-F]{4,8}|ERR_[A-Z0-9_]+|STOP\s+0x[0-9a-fA-F]+|[A-Z]{2,}_[A-Z_]{3,})\b", text)
        if code_m:
            error_code = code_m.group(1)
        summary = text.splitlines()[0][:120] if text else "未识别到具体错误描述"
        for line in text.splitlines():
            m = re.match(r"^\s*(?:\$|>\s*|[-*]\s*`?)([^`\n]{3,200})`?\s*$", line)
            if m and ("`" in line or line.lstrip().startswith(("$", ">"))):
                raw_cmds.append((m.group(1).strip(), "文本提取建议"))

    audited = [audit_kvm_command(c, r) for c, r in raw_cmds]
    if not summary:
        summary = f"错误码 {error_code}，共 {len(audited)} 条审计命令"
    return KvmAuditReport(
        error_code=error_code,
        summary=summary,
        commands=audited,
        source_model=source_model,
        raw_text=raw_text or "",
    )


def normalize_point(
    x: float,
    y: float,
    *,
    width: Optional[float] = None,
    height: Optional[float] = None,
) -> Tuple[float, float]:
    """将控件坐标归一化并钳位到 `[0.0, 1.0]`，拒收 NaN / Inf。"""
    fx, fy = float(x), float(y)
    if not math.isfinite(fx) or not math.isfinite(fy):
        raise ValueError(f"坐标包含非法非有限值: ({x!r}, {y!r})")

    if width is not None and height is not None:
        fw, fh = float(width), float(height)
        if fw <= 0 or fh <= 0 or not math.isfinite(fw) or not math.isfinite(fh):
            raise ValueError(f"参考画面宽高非法: ({width!r}, {height!r})")
        nx, ny = fx / fw, fy / fh
    elif max(abs(fx), abs(fy)) <= 1.0:
        nx, ny = fx, fy
    elif max(abs(fx), abs(fy)) <= 100.0:
        # 百分比坐标 [0, 100]
        nx, ny = fx / 100.0, fy / 100.0
    else:
        # 缺少尺寸元信息时拒绝盲猜超大像素坐标
        raise ValueError(f"超出 [0,1]/[0,100] 的坐标必须显式提供 width/height: ({fx}, {fy})")

    return (max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny)))


def parse_touch_targets(
    raw_text: str,
    *,
    image_width: Optional[float] = None,
    image_height: Optional[float] = None,
    source_model: str = "",
) -> LumiTouchResult:
    """解析 Lumi 视觉触摸板目标控件列表并返回归一化 `(nx, ny)` 坐标。"""
    blob = _extract_json_blob(raw_text)
    summary = "未识别到屏幕目标"
    items: Sequence[Any] = ()
    if isinstance(blob, dict):
        summary = str(blob.get("summary") or blob.get("screen_summary") or "屏幕目标定位").strip()
        raw_targets = blob.get("targets") or blob.get("controls") or []
        if isinstance(raw_targets, list):
            items = raw_targets
        elif "nx" in blob or "x" in blob:
            items = [blob]
    elif isinstance(blob, list):
        items = blob
        summary = f"检测到 {len(blob)} 个候选控件"

    targets: List[TouchTarget] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        label = str(it.get("label") or it.get("name") or it.get("text") or "目标控件").strip()[:40]
        raw_x = it.get("nx", it.get("x"))
        raw_y = it.get("ny", it.get("y"))
        if raw_x is None or raw_y is None:
            continue
        try:
            ref_w = it.get("width", it.get("image_width", image_width))
            ref_h = it.get("height", it.get("image_height", image_height))
            if "nx" in it and "ny" in it and ref_w is None and ref_h is None:
                nx, ny = normalize_point(float(raw_x), float(raw_y))
            else:
                nx, ny = normalize_point(
                    float(raw_x),
                    float(raw_y),
                    width=float(ref_w) if ref_w is not None else None,
                    height=float(ref_h) if ref_h is not None else None,
                )
        except (TypeError, ValueError):
            continue

        action = str(it.get("action") or "click").strip().lower()
        if action not in _ALLOWED_TOUCH_ACTIONS:
            action = "click"
        try:
            wheel = max(-127, min(127, int(it.get("wheel", 0) or 0)))
        except (TypeError, ValueError):
            wheel = 0
        try:
            conf = max(0.0, min(1.0, float(it.get("confidence", 0.9))))
        except (TypeError, ValueError):
            conf = 0.9
        reason = str(it.get("reason") or "").strip()[:80]
        targets.append(TouchTarget(label=label, nx=nx, ny=ny, action=action, wheel=wheel, confidence=conf, reason=reason))

    return LumiTouchResult(
        screen_summary=summary,
        targets=targets,
        selected_index=0,
        source_model=source_model,
        raw_text=raw_text or "",
    )


def build_demo_result(mode: DeckMode):
    """零道具开机即跑演练样例（明确标记 `is_demo=True`，不冒充真实识别）。"""
    if mode == DeckMode.TABLE_OCR:
        res = TableExtractionResult(
            title="出差报销单 [DEMO]",
            fields=[
                TableField("日期", "2026-12-25", 0.99),
                TableField("姓名", "林青", 0.98),
                TableField("金额", "328.50", 0.97),
                TableField("摘要", "松果赛道差旅高铁", 0.96),
            ],
            headers=["日期", "项目", "金额", "备注"],
            rows=[
                ["2026-12-25", "高铁票", "218.00", "北京南-上海虹桥"],
                ["2026-12-25", "市内打车", "110.50", "赛场往返"],
            ],
            source_model="demo_offline",
            raw_text="离线演练样例：支持口头或按键改字段后按确认注入。",
            is_demo=True,
        )
        return res
    if mode == DeckMode.KVM_FIX:
        cmds = [
            audit_kvm_command("ipconfig /all", "检查网卡与 DNS 状态"),
            audit_kvm_command("ping -n 2 223.5.5.5", "验证外网连通性"),
            audit_kvm_command("ipconfig /flushdns", "清理异常 DNS 缓存"),
            audit_kvm_command("rm -rf /", "演示危险命令拦截"),
        ]
        return KvmAuditReport(
            error_code="DNS_PROBE_FINISHED_NO_INTERNET",
            summary="断网排障演练 [DEMO]：已自动拦截 1 条高危指令",
            commands=cmds,
            source_model="demo_offline",
            raw_text="离线演练样例：展示 safe / caution / blocked 分级审计。",
            is_demo=True,
        )
    return LumiTouchResult(
        screen_summary="桌面设置弹窗 [DEMO]",
        targets=[
            TouchTarget("确定按钮", 0.72, 0.68, action="click", confidence=0.96, reason="确认当前对话框"),
            TouchTarget("取消按钮", 0.56, 0.68, action="click", confidence=0.93, reason="放弃修改"),
            TouchTarget("向下滚动列表", 0.50, 0.42, action="scroll", wheel=-3, confidence=0.88, reason="查看更多选项"),
        ],
        selected_index=0,
        source_model="demo_offline",
        raw_text="离线演练样例：展示归一化坐标 (nx, ny) 与触控目标。",
        is_demo=True,
    )


_TABLE_STRUCT_PROMPT = (
    "请把以下纸单/表格图片及OCR参考文字整理为严格 JSON，不要输出多余说明：\n"
    '{"title":"单据标题","fields":[{"key":"字段名","value":"值","confidence":0.95}],'
    '"headers":["列1","列2"],"rows":[["值1","值2"]]}。'
    "保持中文、金额和日期原样；若无二维表则 rows 为空数组。"
)

_KVM_PROMPT = (
    "你是严谨的桌面排障工程师。请分析图中报错/蓝屏/断网终端画面，只输出严格 JSON：\n"
    '{"error_code":"错误码","summary":"不超过30字的中文病因摘要",'
    '"commands":[{"cmd":"安全诊断或修复命令","reason":"用途说明"}]}。'
    "优先给出只读诊断命令，严禁破坏性删除、格式化、重启或远程管道执行脚本。"
)

_LUMI_TOUCH_PROMPT = (
    "请定位图中最可交互的目标控件（按钮、输入框、菜单、确认项），只输出严格 JSON：\n"
    '{"summary":"页面简要描述","targets":[{"label":"控件名","nx":0.5,"ny":0.5,'
    '"action":"click","wheel":0,"confidence":0.95,"reason":"原因"}]}。'
    "nx 和 ny 必须是相对整幅图像的归一化坐标（范围 0.0~1.0）。"
)


class VisionExtractor:
    """面向 MAP 云端模型的 PineDeck 三模式视觉提取器。"""

    def __init__(self, map_client: Optional[MapClient] = None) -> None:
        self.map_client = map_client

    def extract(
        self,
        jpeg: Optional[bytes],
        mode: DeckMode,
        *,
        use_demo_fallback: bool = True,
        image_width: Optional[float] = None,
        image_height: Optional[float] = None,
    ):
        """执行指定模式的视觉提取；无 client 或未传 JPEG 时按需回退至 Demo 样例。"""
        if self.map_client is None or not jpeg:
            if use_demo_fallback:
                return build_demo_result(mode)
            raise ValueError("缺少 MAP 客户端或有效 JPEG 图像")

        if mode == DeckMode.TABLE_OCR:
            ocr_text = self.map_client.ocr_jpeg(jpeg, model=MAP_MODELS["ocr"])
            prompt = f"{_TABLE_STRUCT_PROMPT}\n\n[OCR 参考原文]\n{ocr_text[:2000]}"
            raw = self.map_client.chat_vision(
                jpeg,
                prompt,
                model=MAP_MODELS["vision_pro"],
                enable_thinking=False,
                max_tokens=1024,
            )
            res = parse_table_response(raw, source_model=f"{MAP_MODELS['ocr']}+{MAP_MODELS['vision_pro']}")
            # 若 VLM 未提取出字段但 OCR 有原文，用 OCR 原文再做文本兜底解析
            if not res.fields and not res.rows and ocr_text:
                res = parse_table_response(ocr_text, source_model=MAP_MODELS["ocr"])
            return res

        if mode == DeckMode.KVM_FIX:
            raw = self.map_client.chat_vision(
                jpeg,
                _KVM_PROMPT,
                model=MAP_MODELS["vision_pro"],
                enable_thinking=False,
                max_tokens=768,
            )
            return parse_kvm_response(raw, source_model=MAP_MODELS["vision_pro"])

        raw = self.map_client.chat_vision(
            jpeg,
            _LUMI_TOUCH_PROMPT,
            model=MAP_MODELS["vision_pro"],
            enable_thinking=False,
            max_tokens=768,
        )
        return parse_touch_targets(
            raw,
            image_width=image_width,
            image_height=image_height,
            source_model=MAP_MODELS["vision_pro"],
        )
