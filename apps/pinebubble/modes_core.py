"""PineBubble 24 合一核心玩法引擎（纯 Python，零 Maix 硬依赖，支持 PC 单元测试与板端运行）。

收录并全面超越 OPPO Bubble 社区 20+ 爆改玩法：
- 潮玩桌搭（6）：互动桌宠、电子吧唧痛屏、电子嘴替、百变主题表盘、手持弹幕灯牌、个人名片二维码墙
- 效率外挂（6）：智能语音跟读提词器、双语实时翻译屏、桌面效率副屏+一键闭麦、赛博盯盘、番茄专注、4-7-8冥想呼吸/节拍器
- 影像感知（5）：铁红热成像监视屏、黑客矩阵字符流、赛博边缘/复古像素/鱼眼滤镜、战斗机陀螺仪HUD、音乐律动频谱+媒体遥控
- 游戏解压（7）：赛博电子木鱼、今天吃什么大转盘 + 5 款完整可玩体感/触控小游戏（飞鸟/贪吃蛇/打砖块/陨石躲避/2048）
"""

from __future__ import annotations

import json
import math
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

Rgb = Tuple[int, int, int]


@dataclass(frozen=True)
class ModeSpec:
    """单个 Bubble 玩法的元数据定义。"""

    mode_id: str
    title: str
    short_title: str
    subtitle: str
    category: str  # "play" | "work" | "vision" | "game"
    color: Rgb
    needs_camera: bool = False
    circular_shell: bool = False


BUBBLE_CATEGORIES: Tuple[Tuple[str, str, Rgb], ...] = (
    ("play", "潮玩桌搭", (232, 121, 249)),
    ("work", "效率外挂", (56, 189, 248)),
    ("vision", "影像感知", (34, 211, 238)),
    ("game", "游戏解压", (251, 146, 60)),
)

BUBBLE_MODES: Tuple[ModeSpec, ...] = (
    # --- 潮玩桌搭 (6) ---
    ModeSpec("pet", "泡泡萌宠", "萌宠", "撸头/喂食/摇机晕", "play", (244, 114, 182), circular_shell=True),
    ModeSpec("badge", "电子吧唧", "吧唧", "痛屏相册自动轮播", "play", (192, 132, 252), circular_shell=True),
    ModeSpec("mouthpiece", "电子嘴替", "嘴替", "打工人爆款宣言牌", "play", (251, 191, 36)),
    ModeSpec("clock", "百变表盘", "表盘", "机械/翻页/赛博钟", "play", (96, 165, 250), circular_shell=True),
    ModeSpec("danmaku", "应援弹幕", "弹幕", "手持霓虹滚动灯牌", "play", (244, 63, 94)),
    ModeSpec("qrcard", "名片码墙", "码墙", "直连工坊/社交名片", "play", (52, 211, 153), circular_shell=True),
    # --- 效率外挂 (6) ---
    ModeSpec("teleprompter", "口播提词", "提词", "智能语音跟读暂停", "work", (56, 189, 248)),
    ModeSpec("translator", "双语翻译", "翻译", "离线词典+实时同传", "work", (45, 212, 191)),
    ModeSpec("deskmonitor", "桌面副屏", "副屏", "温度性能+一键闭麦", "work", (99, 102, 241)),
    ModeSpec("ticker", "赛博盯盘", "盯盘", "A股/美股/币分时线", "work", (239, 68, 68)),
    ModeSpec("pomodoro", "番茄专注", "番茄", "25分钟发光倒计时", "work", (249, 115, 22), circular_shell=True),
    ModeSpec("metronome", "冥想节拍", "呼吸", "4-7-8呼吸引导+BPM", "work", (167, 139, 250), circular_shell=True),
    # --- 影像感知 (5) ---
    ModeSpec("cam_thermal", "热成像屏", "热像", "铁红伪彩+热点测绘", "vision", (249, 115, 22), needs_camera=True),
    ModeSpec("cam_matrix", "黑客矩阵", "矩阵", "实时绿磷字符矩阵", "vision", (34, 197, 94), needs_camera=True),
    ModeSpec("cam_cyber", "赛博滤镜", "滤镜", "线稿/复古像素/鱼眼", "vision", (34, 211, 238), needs_camera=True),
    ModeSpec("hud_horizon", "战机HUD", "地平", "6轴IMU人工地平线", "vision", (74, 222, 128), circular_shell=True),
    ModeSpec("music_viz", "音乐律动", "律动", "24柱频谱+媒体遥控", "vision", (232, 121, 249)),
    # --- 游戏解压 (7) ---
    ModeSpec("muyu", "电子木鱼", "木鱼", "敲击摇机功德+1", "game", (245, 158, 11), circular_shell=True),
    ModeSpec("food_wheel", "吃啥转盘", "转盘", "摇签决定今天吃啥", "game", (251, 113, 133), circular_shell=True),
    ModeSpec("game_flappy", "像素飞鸟", "飞鸟", "触屏/侧键钻管道", "game", (56, 189, 248)),
    ModeSpec("game_snake", "体感贪蛇", "贪蛇", "滑屏+IMU倾斜控向", "game", (34, 197, 94)),
    ModeSpec("game_breakout", "体感打砖", "打砖", "倾斜接球碎霓虹砖", "game", (168, 85, 247)),
    ModeSpec("game_dodge", "陨石穿梭", "躲避", "倾斜飞船极速闪避", "game", (249, 115, 22)),
    ModeSpec("game_2048", "迷你2048", "2048", "四向滑屏合成方块", "game", (234, 179, 8)),
)

MODE_MAP: Dict[str, ModeSpec] = {m.mode_id: m for m in BUBBLE_MODES}


def modes_in_category(category: str) -> List[ModeSpec]:
    return [m for m in BUBBLE_MODES if m.category == category]


# ---------------------------------------------------------------------------
# 1. 互动电子宠物（泡泡酱）
# ---------------------------------------------------------------------------

PET_QUOTES: Dict[str, Tuple[str, ...]] = {
    "idle": ("今天也要元气满满呀~", "戳戳我的脸会有惊喜!", "摆在桌上陪你写代码"),
    "happy": ("嘿嘿~ 最喜欢被摸头啦!", "好感度飙升中 ♥", "再摸一下我就给你比心"),
    "eat": ("啊呜~ 小鱼干真香!", "吃饱啦，干活更有劲!", "能量槽回满 100%"),
    "dizzy": ("呜哇哇…别摇了头好晕!", "天旋地转 360 度…", "晕机啦，放平缓一缓"),
    "sleepy": ("Zzz… 摸鱼打个小盹", "好安静呀，快睡着了…"),
}


@dataclass
class HeartParticle:
    x: float
    y: float
    vy: float
    born: float
    ttl: float = 1.1
    text: str = "♥"


class BubblePetState:
    """带好感度、饱食度、摇机眩晕与倾斜物理滑行的 Q 萌桌面宠物。"""

    def __init__(self, *, affection: int = 20, hunger: int = 80, name: str = "泡泡酱") -> None:
        self.name = name
        self.affection = max(0, int(affection))
        self.hunger = max(0, min(100, int(hunger)))
        self.mood: str = "idle"
        self.quote: str = PET_QUOTES["idle"][0]
        self.offset_x: float = 0.0
        self.offset_y: float = 0.0
        self.vx: float = 0.0
        self.vy: float = 0.0
        self.particles: List[HeartParticle] = []
        self._mood_until: float = 0.0
        self._last_interact: float = time.monotonic()

    def pet_head(self, now: Optional[float] = None) -> str:
        ts = time.monotonic() if now is None else float(now)
        self.affection += 2
        self.mood = "happy"
        self._mood_until = ts + 3.2
        self._last_interact = ts
        self.quote = PET_QUOTES["happy"][self.affection % len(PET_QUOTES["happy"])]
        for idx in range(3):
            self.particles.append(
                HeartParticle(
                    x=self.offset_x + (idx - 1) * 26.0,
                    y=-44.0 - idx * 8.0,
                    vy=-34.0 - idx * 6.0,
                    born=ts,
                    text="♥" if idx != 1 else "+2",
                )
            )
        return self.quote

    def feed(self, now: Optional[float] = None) -> str:
        ts = time.monotonic() if now is None else float(now)
        self.hunger = min(100, self.hunger + 18)
        self.affection += 1
        self.mood = "eat"
        self._mood_until = ts + 2.8
        self._last_interact = ts
        self.quote = PET_QUOTES["eat"][self.hunger % len(PET_QUOTES["eat"])]
        self.particles.append(HeartParticle(x=self.offset_x, y=-48.0, vy=-28.0, born=ts, text="★"))
        return self.quote

    def on_shake(self, now: Optional[float] = None) -> str:
        ts = time.monotonic() if now is None else float(now)
        self.mood = "dizzy"
        self._mood_until = ts + 3.6
        self._last_interact = ts
        self.quote = PET_QUOTES["dizzy"][int(ts) % len(PET_QUOTES["dizzy"])]
        self.vx = 0.0
        self.vy = 0.0
        return self.quote

    def step(self, dt: float, *, tilt_x: float = 0.0, tilt_y: float = 0.0, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        dt = max(0.0, min(0.2, float(dt)))
        # 倾斜物理弹簧滑动（范围限制在圆屏内部 ±44px）
        self.vx = (self.vx + tilt_x * 110.0 * dt - self.offset_x * 4.2 * dt) * math.exp(-3.5 * dt)
        self.vy = (self.vy + tilt_y * 110.0 * dt - self.offset_y * 4.2 * dt) * math.exp(-3.5 * dt)
        self.offset_x = max(-44.0, min(44.0, self.offset_x + self.vx * dt))
        self.offset_y = max(-30.0, min(30.0, self.offset_y + self.vy * dt))

        # 更新漂浮爱心粒子
        alive: List[HeartParticle] = []
        for p in self.particles:
            if (ts - p.born) < p.ttl:
                p.y += p.vy * dt
                alive.append(p)
        self.particles = alive

        if ts >= self._mood_until:
            if (ts - self._last_interact) > 25.0:
                self.mood = "sleepy"
                self.quote = PET_QUOTES["sleepy"][0]
            else:
                self.mood = "idle"
                self.quote = PET_QUOTES["idle"][int(ts // 6) % len(PET_QUOTES["idle"])]


# ---------------------------------------------------------------------------
# 2. 电子嘴替（打工人宣言） & 3. 电子吧唧痛屏
# ---------------------------------------------------------------------------

DEFAULT_MOUTHPIECES: Tuple[Tuple[str, str, Rgb], ...] = (
    ("别催了在写了", "代码编译中 · 靠近会掉帧", (56, 189, 248)),
    ("禁止焦虑", "深呼吸 · 先喝口冰美式", (52, 211, 153)),
    ("带薪发呆中", "大脑后台整理碎片中…", (167, 139, 250)),
    ("社恐勿扰", "电量不足 · 仅接受投喂", (244, 114, 182)),
    ("今日干饭王", "干饭不积极 · 思想有问题", (251, 146, 60)),
    ("精神状态良好", "已经很棒了 · 别为难自己", (250, 204, 21)),
    ("正在开会静音", "嘴在微笑 · 灵魂已出窍", (239, 68, 68)),
    ("需求别再改了", "每改一版 · 头发少三根", (232, 121, 249)),
    ("吃谷人集合", "把本命焊死在桌面上", (34, 211, 238)),
    ("专注写Bug", "如无火情 · 请勿拍打", (96, 165, 250)),
    ("下班倒计时", "灵魂已在地铁检票口", (74, 222, 128)),
    ("松果全速运转", "端侧NPU · 拒绝云端焦虑", (245, 158, 11)),
)


class MouthpieceDeck:
    """电子嘴替宣言卡片库，支持随机抽取与手机自定义推送。"""

    def __init__(self) -> None:
        self.cards: List[Tuple[str, str, Rgb]] = list(DEFAULT_MOUTHPIECES)
        self.index: int = 0

    @property
    def current(self) -> Tuple[str, str, Rgb]:
        return self.cards[self.index % len(self.cards)]

    def next_card(self) -> Tuple[str, str, Rgb]:
        self.index = (self.index + 1) % len(self.cards)
        return self.current

    def random_card(self) -> Tuple[str, str, Rgb]:
        if len(self.cards) > 1:
            choices = [i for i in range(len(self.cards)) if i != self.index]
            self.index = random.choice(choices)
        return self.current

    def set_custom(self, headline: str, subline: str = "", color: Rgb = (232, 121, 249)) -> Tuple[str, str, Rgb]:
        head = str(headline or "").strip()[:24] or "自定义嘴替"
        sub = str(subline or "").strip()[:36] or "来自 :8789 泡泡工坊"
        self.cards.insert(0, (head, sub, color))
        if len(self.cards) > 24:
            self.cards = self.cards[:24]
        self.index = 0
        return self.current


BUILTIN_BADGES: Tuple[Dict[str, Any], ...] = (
    {"id": "cyber_star", "title": "星轨霓虹吧唧", "tag": "CYBER POP", "c1": (232, 121, 249), "c2": (56, 189, 248), "motto": "PINE SPARK"},
    {"id": "sakura_oshi", "title": "樱花本命痛屏", "tag": "OSHI BADGE", "c1": (244, 114, 182), "c2": (251, 191, 36), "motto": "LOVELY DAY"},
    {"id": "retro_film", "title": "复古胶片光圈", "tag": "35MM FILM", "c1": (245, 158, 11), "c2": (239, 68, 68), "motto": "KODAK 400"},
    {"id": "mint_hacker", "title": "薄荷赛博工牌", "tag": "GEEK PASS", "c1": (52, 211, 153), "c2": (34, 211, 238), "motto": "NO BUGS"},
)


class BadgeGallery:
    """电子吧唧 / 痛屏相册管理器（内置矢量痛屏 + 用户上传图片目录，严防路径穿越）。"""

    MAX_UPLOAD_BYTES = 4 * 1024 * 1024
    MAX_PHOTOS = 20

    def __init__(self, photo_dir: Path) -> None:
        self.photo_dir = Path(photo_dir)
        self.photo_dir.mkdir(parents=True, exist_ok=True)
        self.auto_slide: bool = True
        self.interval_sec: float = 5.0
        self.index: int = 0
        self._last_switch: float = time.monotonic()

    def list_items(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for b in BUILTIN_BADGES:
            items.append({"kind": "builtin", **b})
        for p in sorted(self.photo_dir.glob("*")):
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                items.append({"kind": "photo", "id": p.name, "title": p.stem[:18], "path": str(p)})
        return items

    def current(self) -> Dict[str, Any]:
        items = self.list_items()
        return items[self.index % len(items)]

    def next_item(self, now: Optional[float] = None) -> Dict[str, Any]:
        items = self.list_items()
        self.index = (self.index + 1) % len(items)
        self._last_switch = time.monotonic() if now is None else float(now)
        return items[self.index]

    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        ts = time.monotonic() if now is None else float(now)
        if self.auto_slide and (ts - self._last_switch) >= self.interval_sec:
            return self.next_item(now=ts)
        return self.current()

    def save_uploaded_image(self, filename: str, raw: bytes) -> Dict[str, Any]:
        if not raw or len(raw) > self.MAX_UPLOAD_BYTES:
            raise ValueError("图片为空或超过 4MB 限制")
        # 魔数校验：仅允许 JPEG / PNG
        is_jpg = raw[:3] == b"\xff\xd8\xff"
        is_png = raw[:8] == b"\x89PNG\r\n\x1a\n"
        if not (is_jpg or is_png):
            raise ValueError("仅支持标准 JPG 或 PNG 图片")
        ext = ".png" if is_png else ".jpg"
        safe_stem = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", Path(filename or "badge").stem).strip("_")[:24] or "badge"
        ts_name = f"{int(time.time())}_{safe_stem}{ext}"
        target = (self.photo_dir / ts_name).resolve()
        if target.parent != self.photo_dir.resolve():
            raise ValueError("非法保存路径")
        target.write_bytes(raw)
        # 超出上限自动清理最旧
        photos = sorted([p for p in self.photo_dir.glob("*") if p.is_file()], key=lambda x: x.stat().st_mtime)
        while len(photos) > self.MAX_PHOTOS:
            old = photos.pop(0)
            old.unlink(missing_ok=True)
        items = self.list_items()
        for i, it in enumerate(items):
            if it.get("id") == ts_name:
                self.index = i
                break
        return {"ok": True, "id": ts_name, "bytes": len(raw), "total": len(items)}


# ---------------------------------------------------------------------------
# 4. 智能语音跟读提词器 & 5. 双语实时翻译屏
# ---------------------------------------------------------------------------

DEFAULT_PROMPTER_SCRIPT = (
    "大家好，欢迎来到松果 CAM 泡泡工坊现场！\n"
    "别再买 499 元只有两个功能的电子小圆屏了。\n"
    "今天我们直接把 OPPO Bubble 社区爆改出的 20 多种神仙玩法，\n"
    "全部搬到了自带摄像头、NPU、陀螺仪和补光灯的松果 CAM 上！\n"
    "你看我现在说话，提词器会跟着声音自动滚动；\n"
    "停下来喝口水，字幕立刻稳稳悬停等你继续。\n"
    "除此之外还有铁红热成像、黑客字符流、战机地平线、\n"
    "电子木鱼、吃啥大转盘和五款体感小游戏，一键全打包！"
)


class TeleprompterEngine:
    """支持语音响度自动跟滚（停顿喝水自动暂停）与匀速双模的口播提词器。"""

    def __init__(self, script: str = DEFAULT_PROMPTER_SCRIPT) -> None:
        self.script: str = script
        self.lines: List[str] = self._split_script(script)
        self.scroll_px: float = 0.0
        self.speed_px_s: float = 34.0
        self.voice_follow: bool = True
        self.paused: bool = False
        self.voice_threshold: float = 0.14
        self.last_voice_level: float = 0.0
        self.is_speaking: bool = False
        self._hold_until: float = 0.0

    @staticmethod
    def _split_script(script: str) -> List[str]:
        out: List[str] = []
        for para in str(script or "").replace("\r\n", "\n").split("\n"):
            p = para.strip()
            if not p:
                continue
            # 按约 16 个汉字切行保证超大字号清晰可读
            step = 16
            for i in range(0, len(p), step):
                out.append(p[i : i + step])
        return out or ["请在 :8789 伴侣台输入提词稿"]

    def set_script(self, script: str) -> None:
        self.script = str(script or "").strip() or DEFAULT_PROMPTER_SCRIPT
        self.lines = self._split_script(self.script)
        self.scroll_px = 0.0

    def reset(self) -> None:
        self.scroll_px = 0.0

    def step(self, dt: float, *, voice_level: float = 0.0, now: Optional[float] = None) -> float:
        ts = time.monotonic() if now is None else float(now)
        dt = max(0.0, min(0.25, float(dt)))
        lvl = max(0.0, min(1.0, float(voice_level)))
        self.last_voice_level = lvl
        if lvl >= self.voice_threshold:
            self._hold_until = ts + 0.55
        self.is_speaking = ts <= self._hold_until

        if not self.paused:
            should_scroll = (not self.voice_follow) or self.is_speaking
            if should_scroll:
                max_scroll = max(0.0, (len(self.lines) - 1) * 44.0 + 44.0)
                self.scroll_px = min(max_scroll, self.scroll_px + self.speed_px_s * dt)
                if max_scroll > 0 and self.scroll_px >= max_scroll:
                    self.scroll_px = 0.0
        return self.scroll_px


OFFLINE_PHRASES: Tuple[Tuple[str, str, str], ...] = (
    ("你好，很高兴认识你！", "Hello, nice to meet you!", "こんにちは、はじめまして！"),
    ("请问附近有地铁站吗？", "Is there a subway station nearby?", "近くに地下鉄の駅はありますか？"),
    ("这个多少钱？可以刷卡吗？", "How much is this? Do you take card?", "これはいくらですか？カードは使えますか？"),
    ("不要香菜，少辣谢谢！", "No cilantro, mild spicy please!", "パクチー抜き、辛さ控えめで！"),
    ("能帮我们拍张合影吗？", "Could you take a photo for us?", "写真を撮っていただけますか？"),
    ("这是我用松果做的AI硬件", "This is an AI gadget I built with PineCAM.", "これは松果CAMで作ったAIガジェットです。"),
    ("请给我一杯冰美式咖啡", "One iced Americano, please.", "アイスアメリカーノを一つください。"),
    (" Wi-Fi 密码是多少？", "What is the Wi-Fi password?", "Wi-Fiのパスワードは何ですか？"),
    ("祝你今天玩得开心！", "Have a wonderful day!", "素敵な一日をお過ごしください！"),
    ("谢谢，麻烦你了！", "Thank you very much for your help!", "ありがとうございます、助かりました！"),
)


class TranslatorEngine:
    """离线高频双语翻译屏（中/英/日），支持 :8789 实时推送自定义译文。"""

    def __init__(self) -> None:
        self.entries: List[Tuple[str, str, str]] = list(OFFLINE_PHRASES)
        self.index: int = 0
        self.target_lang: str = "en"  # "en" | "ja"

    @property
    def current(self) -> Tuple[str, str]:
        zh, en, ja = self.entries[self.index % len(self.entries)]
        return zh.strip(), (en if self.target_lang == "en" else ja)

    def next_phrase(self) -> Tuple[str, str]:
        self.index = (self.index + 1) % len(self.entries)
        return self.current

    def toggle_lang(self) -> str:
        self.target_lang = "ja" if self.target_lang == "en" else "en"
        return self.target_lang

    def push_translation(self, source_text: str, target_text: str = "") -> Tuple[str, str]:
        src = str(source_text or "").strip()[:80]
        if not src:
            return self.current
        dst = str(target_text or "").strip()[:120]
        if not dst:
            # 查内置词典模糊匹配，未命中给本地关键词轻量词表回退
            for zh, en, ja in self.entries:
                if src in zh or src.lower() in en.lower():
                    dst = en if self.target_lang == "en" else ja
                    break
            if not dst:
                dst = _offline_quick_gloss(src)
        self.entries.insert(0, (src, dst, dst))
        if len(self.entries) > 30:
            self.entries = self.entries[:30]
        self.index = 0
        return self.current


_QUICK_GLOSS = {
    "你好": "Hello",
    "谢谢": "Thank you",
    "咖啡": "Coffee",
    "多少钱": "How much?",
    "在哪里": "Where is it?",
    "拍照": "Take a photo",
    "开心": "Happy",
    "再见": "Goodbye",
    "hello": "你好",
    "thanks": "谢谢",
    "coffee": "咖啡",
    "water": "水",
    "help": "请帮帮我",
}


def _offline_quick_gloss(text: str) -> str:
    low = text.lower()
    hits = [v for k, v in _QUICK_GLOSS.items() if k in low]
    if hits:
        return " · ".join(hits[:4])
    return f"[本地大字板] {text}"


# ---------------------------------------------------------------------------
# 6. 桌面效率副屏 & 7. 赛博盯盘屏
# ---------------------------------------------------------------------------


@dataclass
class PcStatsSnapshot:
    cpu_pct: float = 0.0
    ram_pct: float = 0.0
    gpu_temp_c: float = 0.0
    net_down_mbps: float = 0.0
    net_up_mbps: float = 0.0
    host_name: str = "等待 :8789 推送PC指标"
    updated_at: float = 0.0


class DeskMonitorState:
    """融合松果本机指标 + PC 推送指标，外加一键闭麦/锁屏/截屏/老板键 HID 动作。"""

    def __init__(self) -> None:
        self.pc = PcStatsSnapshot()
        self.mic_muted: bool = False
        self.last_action: str = "就绪"

    def update_pc_stats(self, payload: Dict[str, Any], now: Optional[float] = None) -> PcStatsSnapshot:
        ts = time.monotonic() if now is None else float(now)
        self.pc = PcStatsSnapshot(
            cpu_pct=max(0.0, min(100.0, float(payload.get("cpu_pct", self.pc.cpu_pct)))),
            ram_pct=max(0.0, min(100.0, float(payload.get("ram_pct", self.pc.ram_pct)))),
            gpu_temp_c=max(0.0, min(120.0, float(payload.get("gpu_temp_c", self.pc.gpu_temp_c)))),
            net_down_mbps=max(0.0, float(payload.get("net_down_mbps", self.pc.net_down_mbps))),
            net_up_mbps=max(0.0, float(payload.get("net_up_mbps", self.pc.net_up_mbps))),
            host_name=str(payload.get("host_name", "My-PC"))[:22] or "My-PC",
            updated_at=ts,
        )
        return self.pc

    def is_pc_fresh(self, now: Optional[float] = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        return self.pc.updated_at > 0 and (ts - self.pc.updated_at) <= 15.0


@dataclass
class TickerItem:
    symbol: str
    name: str
    price: float
    change_pct: float
    history: List[float] = field(default_factory=list)


class StockTickerState:
    """赛博盯盘屏（A股/美股/币圈分时线 + 红绿涨跌配色切换 + :8789 推送覆盖）。"""

    def __init__(self) -> None:
        self.cn_color: bool = True  # True: 红涨绿跌（A股习惯）; False: 绿涨红跌（美股习惯）
        self.items: List[TickerItem] = [
            TickerItem("上证指数", "A股大盘", 3428.60, +1.28, [3385, 3392, 3401, 3398, 3410, 3416, 3422, 3428.6]),
            TickerItem("NVDA", "英伟达", 148.92, +3.45, [143.8, 144.5, 145.1, 144.9, 146.2, 147.0, 148.1, 148.92]),
            TickerItem("AAPL", "苹果", 242.15, -0.62, [243.8, 243.6, 243.1, 242.9, 243.2, 242.7, 242.4, 242.15]),
            TickerItem("BTC", "比特币", 96420.0, +2.14, [94300, 94800, 95100, 94950, 95400, 95900, 96150, 96420.0]),
        ]
        self.index: int = 0
        self._last_tick: float = time.monotonic()

    @property
    def current(self) -> TickerItem:
        return self.items[self.index % len(self.items)]

    def next_symbol(self) -> TickerItem:
        self.index = (self.index + 1) % len(self.items)
        return self.current

    def trend_color(self, change_pct: float) -> Rgb:
        up = change_pct >= 0
        if self.cn_color:
            return (239, 68, 68) if up else (34, 197, 94)
        return (34, 197, 94) if up else (239, 68, 68)

    def tick(self, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        if (ts - self._last_tick) < 2.2:
            return
        self._last_tick = ts
        for it in self.items:
            jitter = math.sin(ts * 0.7 + len(it.symbol)) * 0.0012
            it.price = round(max(0.01, it.price * (1.0 + jitter)), 2)
            base = it.history[0] if it.history else it.price
            it.change_pct = round(((it.price - base) / max(0.01, base)) * 100.0, 2)
            it.history.append(it.price)
            if len(it.history) > 28:
                it.history = it.history[-28:]

    def upsert_quote(self, symbol: str, price: float, change_pct: float, name: str = "") -> TickerItem:
        sym = str(symbol or "").strip().upper()[:12] or "CUSTOM"
        pr = max(0.01, float(price))
        chg = float(change_pct)
        for i, it in enumerate(self.items):
            if it.symbol.upper() == sym:
                it.price = pr
                it.change_pct = chg
                if name:
                    it.name = str(name)[:12]
                it.history.append(pr)
                if len(it.history) > 28:
                    it.history = it.history[-28:]
                self.index = i
                return it
        new_item = TickerItem(sym, str(name or sym)[:12], pr, chg, [round(pr * 0.995, 2), pr])
        self.items.insert(0, new_item)
        self.index = 0
        return new_item


# ---------------------------------------------------------------------------
# 8. 番茄专注钟 & 9. 4-7-8 冥想呼吸灯 / 节拍器
# ---------------------------------------------------------------------------


class PomodoroTimer:
    """25/5/15 分钟圆环发光番茄钟。"""

    PRESETS: Tuple[Tuple[str, int], ...] = (("专注 25m", 25 * 60), ("短休 5m", 5 * 60), ("冲刺 15m", 15 * 60))

    def __init__(self, *, completed: int = 0) -> None:
        self.preset_idx: int = 0
        self.total_sec: float = float(self.PRESETS[0][1])
        self.remaining_sec: float = self.total_sec
        self.running: bool = False
        self.completed: int = int(completed)

    @property
    def label(self) -> str:
        return self.PRESETS[self.preset_idx][0]

    @property
    def progress(self) -> float:
        return max(0.0, min(1.0, 1.0 - self.remaining_sec / max(1.0, self.total_sec)))

    def cycle_preset(self) -> str:
        self.preset_idx = (self.preset_idx + 1) % len(self.PRESETS)
        self.total_sec = float(self.PRESETS[self.preset_idx][1])
        self.remaining_sec = self.total_sec
        self.running = False
        return self.label

    def toggle(self) -> bool:
        self.running = not self.running
        return self.running

    def reset(self) -> None:
        self.remaining_sec = self.total_sec
        self.running = False

    def step(self, dt: float) -> bool:
        """推进计时；若本帧正好结束返回 True。"""
        if not self.running:
            return False
        self.remaining_sec = max(0.0, self.remaining_sec - max(0.0, float(dt)))
        if self.remaining_sec <= 0.0:
            self.running = False
            self.completed += 1
            self.remaining_sec = self.total_sec
            return True
        return False


class BreathMetronomeEngine:
    """二合一：4-7-8 冥想呼吸灯（同步驱动 B25 补光灯） + 40..200 BPM 节拍器。"""

    def __init__(self) -> None:
        self.submode: str = "breath"  # "breath" | "metronome"
        self.bpm: int = 96
        self.running: bool = True
        self._elapsed: float = 0.0
        self.last_beat_idx: int = -1

    def toggle_submode(self) -> str:
        self.submode = "metronome" if self.submode == "breath" else "breath"
        self._elapsed = 0.0
        self.last_beat_idx = -1
        return self.submode

    def adjust_bpm(self, delta: int) -> int:
        self.bpm = max(40, min(200, int(self.bpm) + int(delta)))
        return self.bpm

    def step(self, dt: float) -> Dict[str, Any]:
        if self.running:
            self._elapsed += max(0.0, min(0.25, float(dt)))
        if self.submode == "breath":
            # 4s 吸气 -> 7s 屏息 -> 8s 呼气（总周期 19s）
            t = self._elapsed % 19.0
            if t < 4.0:
                phase = "深吸气"
                level = 0.15 + 0.85 * (t / 4.0)
                rem = 4.0 - t
            elif t < 11.0:
                phase = "稳屏息"
                level = 1.0
                rem = 11.0 - t
            else:
                phase = "慢呼气"
                level = 1.0 - 0.85 * ((t - 11.0) / 8.0)
                rem = 19.0 - t
            return {
                "submode": "breath",
                "phase": phase,
                "level": max(0.0, min(1.0, level)),
                "remaining": rem,
                "beat_pulse": False,
                "beat_in_bar": 0,
            }

        beat_period = 60.0 / max(40, self.bpm)
        beat_idx = int(self._elapsed / beat_period)
        frac = (self._elapsed % beat_period) / beat_period
        triggered = beat_idx != self.last_beat_idx
        self.last_beat_idx = beat_idx
        beat_in_bar = (beat_idx % 4) + 1
        pulse_level = max(0.0, 1.0 - frac * 3.8)
        return {
            "submode": "metronome",
            "phase": f"第 {beat_in_bar} / 4 拍",
            "level": pulse_level,
            "remaining": beat_period * (1.0 - frac),
            "beat_pulse": triggered,
            "beat_in_bar": beat_in_bar,
        }


# ---------------------------------------------------------------------------
# 10. 赛博电子木鱼 & 11. 今天吃什么幸运大转盘
# ---------------------------------------------------------------------------


@dataclass
class FloatText:
    text: str
    x: float
    y: float
    born: float
    crit: bool = False
    ttl: float = 0.95


class MuyuEngine:
    """赛博电子木鱼：触屏 / 侧键 / 摇机敲击，连击暴击 + 功德持久化 + 自动挂机。"""

    def __init__(self, *, merit: int = 0) -> None:
        self.merit: int = max(0, int(merit))
        self.combo: int = 0
        self.auto_tap: bool = False
        self.last_tap_ts: float = -10.0
        self.scale_bounce: float = 0.0
        self.floats: List[FloatText] = []
        self._last_auto_ts: float = 0.0

    def strike(self, now: Optional[float] = None) -> Tuple[int, bool]:
        ts = time.monotonic() if now is None else float(now)
        if (ts - self.last_tap_ts) <= 1.2:
            self.combo += 1
        else:
            self.combo = 1
        self.last_tap_ts = ts
        crit = self.combo >= 5 and (self.combo % 5 == 0)
        delta = 2 if crit else 1
        self.merit += delta
        self.scale_bounce = 1.0
        txt = f"暴击 功德+{delta}!" if crit else f"功德 +{delta}"
        self.floats.append(FloatText(text=txt, x=random.uniform(-34.0, 34.0), y=-56.0, born=ts, crit=crit))
        if len(self.floats) > 10:
            self.floats = self.floats[-10:]
        return delta, crit

    def step(self, dt: float, now: Optional[float] = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        dt = max(0.0, min(0.2, float(dt)))
        struck = False
        if self.auto_tap and (ts - self._last_auto_ts) >= 0.85:
            self._last_auto_ts = ts
            self.strike(now=ts)
            struck = True
        self.scale_bounce = max(0.0, self.scale_bounce - dt * 5.2)
        alive: List[FloatText] = []
        for f in self.floats:
            if (ts - f.born) < f.ttl:
                f.y -= 48.0 * dt
                alive.append(f)
        self.floats = alive
        return struck


DEFAULT_FOODS: Tuple[str, ...] = (
    "川味火锅",
    "炭火烤肉",
    "日料拉面",
    "轻食沙拉",
    "麻辣香锅",
    "炸鸡汉堡",
    "广式煲仔",
    "黄焖鸡饭",
)

WHEEL_PALETTE: Tuple[Rgb, ...] = (
    (239, 68, 68),
    (249, 115, 22),
    (234, 179, 8),
    (34, 197, 94),
    (20, 184, 166),
    (56, 189, 248),
    (139, 92, 246),
    (236, 72, 153),
)


class FoodWheelEngine:
    """今天吃什么物理阻尼转盘（触屏或摇晃机身开转）。"""

    def __init__(self, options: Sequence[str] = DEFAULT_FOODS) -> None:
        self.options: List[str] = [str(o).strip()[:10] for o in options if str(o).strip()] or list(DEFAULT_FOODS)
        self.angle_deg: float = 0.0
        self.omega_deg_s: float = 0.0
        self.spinning: bool = False
        self.selected: str = self.options[0]

    def set_options(self, options: Sequence[str]) -> List[str]:
        cleaned = [str(o).strip()[:10] for o in options if str(o).strip()][:12]
        if len(cleaned) >= 2:
            self.options = cleaned
            self.selected = self.options[0]
        return list(self.options)

    def spin(self, boost: Optional[float] = None) -> None:
        self.omega_deg_s = float(boost) if boost is not None else random.uniform(520.0, 760.0)
        self.spinning = True

    def current_choice(self) -> str:
        n = len(self.options)
        step = 360.0 / n
        # 顶部 12 点指针指向角度 (-angle_deg) % 360
        idx = int(((-self.angle_deg) % 360.0) // step) % n
        return self.options[idx]

    def step(self, dt: float) -> bool:
        """更新角速度；若本帧恰好停稳返回 True。"""
        if not self.spinning:
            return False
        dt = max(0.0, min(0.2, float(dt)))
        self.angle_deg = (self.angle_deg + self.omega_deg_s * dt) % 360.0
        self.omega_deg_s *= math.exp(-1.55 * dt)
        self.selected = self.current_choice()
        if self.omega_deg_s < 14.0:
            self.omega_deg_s = 0.0
            self.spinning = False
            self.selected = self.current_choice()
            return True
        return False


# ---------------------------------------------------------------------------
# 12. 手持弹幕 & 13. 名片二维码墙 & 持久化状态仓库
# ---------------------------------------------------------------------------


class DanmakuEngine:
    """手持霓虹应援弹幕灯牌。"""

    PRESETS: Tuple[Tuple[str, Rgb], ...] = (
        ("PINE SPARK · 松果出片全场焦点!", (232, 121, 249)),
        ("大佬带带我 · 现场求加微信!", (56, 189, 248)),
        ("正在录口播 · 请保持安静", (245, 158, 11)),
        ("干饭不排队 · 今晚吃顿好的!", (52, 211, 153)),
        ("本命发光 · 应援能量 100%!", (244, 63, 94)),
    )

    def __init__(self) -> None:
        self.index: int = 0
        self.text: str = self.PRESETS[0][0]
        self.color: Rgb = self.PRESETS[0][1]
        self.offset_x: float = 640.0
        self.speed_px_s: float = 150.0

    def next_preset(self) -> str:
        self.index = (self.index + 1) % len(self.PRESETS)
        self.text, self.color = self.PRESETS[self.index]
        self.offset_x = 640.0
        return self.text

    def set_text(self, text: str, color: Optional[Rgb] = None) -> str:
        clean = str(text or "").strip()[:60]
        if clean:
            self.text = clean
        if color is not None:
            self.color = color
        self.offset_x = 640.0
        return self.text

    def step(self, dt: float) -> float:
        dt = max(0.0, min(0.2, float(dt)))
        approx_w = max(240.0, len(self.text) * 44.0)
        self.offset_x -= self.speed_px_s * dt
        if self.offset_x < -approx_w:
            self.offset_x = 640.0
        return self.offset_x


class QrCardWall:
    """名片与直连二维码墙（复用 pinecore.qr_matrix 原生 V1..12 编码器）。"""

    def __init__(self, lan_url: str) -> None:
        self.cards: List[Dict[str, str]] = [
            {"id": "workshop", "title": "扫码进泡泡工坊", "subtitle": "手机一键换图/遥控/推弹幕", "payload": lan_url},
            {"id": "github", "title": "PineSpark-S2 开源", "subtitle": "11大松果AI硬件矩阵源码", "payload": "https://github.com/sssssjw11/PineSpark-S2"},
            {"id": "social", "title": "我的社交名片", "subtitle": "可在 :8789 自定义微信/小红书码", "payload": "PineBubble Geek Card · 扫码交个朋友"},
        ]
        self.index: int = 0

    @property
    def current(self) -> Dict[str, str]:
        return self.cards[self.index % len(self.cards)]

    def next_card(self) -> Dict[str, str]:
        self.index = (self.index + 1) % len(self.cards)
        return self.current

    def set_custom_card(self, title: str, payload: str, subtitle: str = "来自 :8789 泡泡工坊") -> Dict[str, str]:
        clean_payload = str(payload or "").strip()[:220]
        if not clean_payload:
            return self.current
        card = {
            "id": "custom",
            "title": str(title or "自定义二维码").strip()[:16] or "自定义二维码",
            "subtitle": str(subtitle or "").strip()[:28],
            "payload": clean_payload,
        }
        for i, c in enumerate(self.cards):
            if c["id"] == "custom":
                self.cards[i] = card
                self.index = i
                return card
        self.cards.append(card)
        self.index = len(self.cards) - 1
        return card


def load_bubble_state(path: Path) -> Dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_bubble_state(path: Path, data: Dict[str, Any]) -> None:
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass
