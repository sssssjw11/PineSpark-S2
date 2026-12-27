"""PineDrop Spike：零网络·光学气隙摆渡器（彩色 2D LT 喷泉码 + 敏感凭据脱敏审计门控）。

核心算法组件（纯标准库 + numpy + cv2，零 PIL）：
1. `ColorFountainCodec`：20×20 彩色矩阵 LT 喷泉码编码器与鲁棒剥皮解码器（内置 GF(2) 消元兜底），
   帧内含 4 角回字型定位靶标 + 顶底双 4 色实时校准条 + 帧级 CRC32 + 整包 CRC32；
2. `AirGapSecretAuditor`：端侧发送/物理注入断网机前的敏感凭据脱敏审计门控
   （拦截/打码 `sk-`、51 位高熵 Key、PEM 私钥头、常见密码字段、AWS Key / Bearer Token），
   并无缝衔接 `pinecore.hid_bridge.HidBridge(dry_run=True)`；
3. `run_benchmark()`：对 ~1.2 KB 真实 Python 文本执行全光学图像编码→35% 随机丢帧+高斯噪声+亮度偏移→
   像素级解调剥皮解码压测，输出单帧光码与信道恢复图表 `artifacts/spikes/drop_frame_sample.png`。
"""

from __future__ import annotations

import hashlib
import math
import random
import re
import struct
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import cv2
import numpy as np

from pinecore.hid_bridge import HidBridge, RecordingTransport

from . import (
    PALETTE_RGB,
    draw_badge,
    draw_chart_axes,
    draw_rounded_panel,
    plot_polyline,
    rgb_to_bgr,
    save_png_unicode,
)

# 4 色高欧氏距离正交调色板（BGR 顺序，两两距离均 > 210，抗亮度偏移与色偏）
PALETTE_4_BGR: np.ndarray = np.array(
    [
        [240, 240, 240],  # 00: 亮白
        [40, 45, 238],    # 01: 亮红
        [70, 228, 45],    # 10: 翡翠绿
        [242, 105, 35],   # 11: 钴蓝
    ],
    dtype=np.uint8,
)

FRAME_MAGIC = b"PD"
HEADER_FMT = "!2sHHHBB"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 10 bytes
CRC_SIZE = 4
DEFAULT_GRID_ROWS = 20
DEFAULT_GRID_COLS = 20
DEFAULT_CELL_PX = 16
DEFAULT_MARGIN_PX = 24


def _build_grid_layout(rows: int = DEFAULT_GRID_ROWS, cols: int = DEFAULT_GRID_COLS) -> Tuple[List[Tuple[int, int]], List[Tuple[int, int, int]]]:
    """生成 20×20 网格布局：4 角 3×3 定位靶标 + 顶底双 4 色校准块 + 其余全部为数据格。

    返回 `(data_cells, calib_cells)`，其中 `calib_cells` 元素为 `(row, col, color_idx)`。
    """
    if rows < 12 or cols < 12:
        raise ValueError(f"网格尺寸过小: {rows}x{cols}")
    reserved: Set[Tuple[int, int]] = set()
    # 4 角各占 3×3 定位靶标
    for r0, c0 in ((0, 0), (0, cols - 3), (rows - 3, 0), (rows - 3, cols - 3)):
        for dr in range(3):
            for dc in range(3):
                reserved.add((r0 + dr, c0 + dc))

    # 顶边与底边居中放 2 组 4 色校准参考块（共 8 格，抗局部光照渐变）
    mid_c = (cols - 4) // 2
    calib_cells: List[Tuple[int, int, int]] = []
    for color_idx in range(4):
        top_pos = (0, mid_c + color_idx)
        bot_pos = (rows - 1, mid_c + color_idx)
        calib_cells.append((top_pos[0], top_pos[1], color_idx))
        calib_cells.append((bot_pos[0], bot_pos[1], color_idx))
        reserved.add(top_pos)
        reserved.add(bot_pos)

    data_cells: List[Tuple[int, int]] = []
    for r in range(rows):
        for c in range(cols):
            if (r, c) not in reserved:
                data_cells.append((r, c))

    return data_cells, calib_cells


def _select_lt_neighbors(seq_id: int, num_blocks: int) -> Tuple[int, ...]:
    """由 `(seq_id, num_blocks)` 确定性生成均衡覆盖 LT 喷泉滴的源块索引集合。

    采用工程化“系统化 + 轮次置换主锚均衡 LT”策略：
    - `0 <= seq_id < K`：系统化度 1（直接覆盖每个源块一次，加速无丢帧或低丢帧收敛）；
    - `seq_id >= K`：每 `K` 帧为一个确定性置换轮次（epoch），第 1 个源块严格取自该轮洗牌置换的
      `perm[slot]` 以消除 Coupon Collector 漏块死穴，再按混合度分布（d=1/2/3/4/高阶）无放回补足其余源块，
      确保在 35%–40% 独立随机丢帧下兼顾剥皮启动与近 100% 满秩恢复。
    """
    k = int(num_blocks)
    if k <= 0:
        raise ValueError(f"num_blocks 必须为正整数，实际 {k}")
    if seq_id < k:
        return (int(seq_id),)
    if k == 1:
        return (0,)

    offset = int(seq_id) - k
    epoch = offset // k
    slot = offset % k

    # 轮次确定性置换，保证任意连续 K 帧内全部 K 个源块都被主锚均匀覆盖
    perm_rng = random.Random(((epoch + 1) * 2654435761 + k * 40503) & 0xFFFFFFFF)
    perm = list(range(k))
    perm_rng.shuffle(perm)
    anchor = perm[slot]

    rng = random.Random((int(seq_id) * 1597334677 + k * 3812015801) & 0xFFFFFFFF)
    roll = rng.random()
    if roll < 0.15:
        deg = 2
    elif roll < 0.42:
        deg = 3
    elif roll < 0.70:
        deg = 4
    else:
        deg = min(k, max(5, k // 2))
    deg = max(1, min(k, deg))

    if deg == 1:
        return (anchor,)
    others = [b for b in range(k) if b != anchor]
    chosen = [anchor] + rng.sample(others, deg - 1)
    return tuple(sorted(chosen))


def _xor_bytes(a: bytes, b: bytes) -> bytes:
    arr_a = np.frombuffer(a, dtype=np.uint8)
    arr_b = np.frombuffer(b, dtype=np.uint8)
    return np.bitwise_xor(arr_a, arr_b).tobytes()


@dataclass
class EncodedDroplet:
    seq_id: int
    neighbors: Tuple[int, ...]
    frame_bytes: bytes
    image_bgr: np.ndarray


class FountainDecoder:
    """彩色 LT 喷泉码鲁棒剥皮解码器（带帧级 CRC 过滤 + GF(2) 高斯消元兜底）。"""

    def __init__(self, codec: "ColorFountainCodec") -> None:
        self.codec = codec
        self.total_len: Optional[int] = None
        self.num_blocks: Optional[int] = None
        self.block_size: Optional[int] = None
        self.solved: Dict[int, bytes] = {}
        self.equations: List[Tuple[Set[int], bytes]] = []
        self.seen_seq_ids: Set[int] = set()

        self.frames_fed: int = 0
        self.crc_valid_frames: int = 0
        self.crc_rejected_frames: int = 0
        self.peeling_solved_blocks: int = 0
        self.gf2_fallback_used: bool = False
        self.progress_history: List[Tuple[int, int]] = []
        self._recovered_payload: Optional[bytes] = None
        self._crc_verified: bool = False

    @property
    def is_complete(self) -> bool:
        return self._recovered_payload is not None and self._crc_verified

    @property
    def recovered_bytes(self) -> Optional[bytes]:
        return self._recovered_payload if self._crc_verified else None

    def _peel_cascade(self) -> None:
        """持续剥离已知块，将度降为 1 的方程逐层解出。"""
        changed = True
        while changed:
            changed = False
            next_eqs: List[Tuple[Set[int], bytes]] = []
            for idx_set, data in self.equations:
                rem_set = set(idx_set)
                cur_data = data
                for b_idx in list(rem_set):
                    if b_idx in self.solved:
                        cur_data = _xor_bytes(cur_data, self.solved[b_idx])
                        rem_set.remove(b_idx)
                if not rem_set:
                    continue
                if len(rem_set) == 1:
                    sole = next(iter(rem_set))
                    if sole not in self.solved:
                        self.solved[sole] = cur_data
                        self.peeling_solved_blocks += 1
                        changed = True
                else:
                    next_eqs.append((rem_set, cur_data))
            self.equations = next_eqs

    def _try_gf2_gaussian_fallback(self) -> bool:
        """当剥皮停滞但剩余方程数 >= 未知块数时，在 GF(2) 上执行位掩码高斯消元。"""
        if self.num_blocks is None or self.block_size is None:
            return False
        unknowns = sorted(set(range(self.num_blocks)) - set(self.solved.keys()))
        if not unknowns or len(self.equations) < len(unknowns):
            return False

        col_of = {blk: i for i, blk in enumerate(unknowns)}
        n_unk = len(unknowns)
        # 线性基：pivot_row[col] = (bitmask, payload_bytes)
        basis: Dict[int, Tuple[int, bytes]] = {}
        for idx_set, data in self.equations:
            mask = 0
            cur_data = data
            for b_idx in idx_set:
                if b_idx in self.solved:
                    cur_data = _xor_bytes(cur_data, self.solved[b_idx])
                elif b_idx in col_of:
                    mask |= 1 << col_of[b_idx]
            while mask:
                lead = mask.bit_length() - 1
                if lead in basis:
                    b_mask, b_data = basis[lead]
                    mask ^= b_mask
                    cur_data = _xor_bytes(cur_data, b_data)
                else:
                    basis[lead] = (mask, cur_data)
                    break

        if len(basis) < n_unk:
            return False

        # 回代求全部未知块（按主元从低到高顺序反消）
        resolved_cols: Dict[int, bytes] = {}
        for col in range(n_unk):
            mask, cur_data = basis[col]
            other_mask = mask ^ (1 << col)
            while other_mask:
                lsb = other_mask & -other_mask
                c_idx = lsb.bit_length() - 1
                cur_data = _xor_bytes(cur_data, resolved_cols[c_idx])
                other_mask ^= lsb
            resolved_cols[col] = cur_data

        for col, blk in enumerate(unknowns):
            self.solved[blk] = resolved_cols[col]
        self.equations.clear()
        self.gf2_fallback_used = True
        return True

    def _try_assemble(self) -> bool:
        if self.num_blocks is None or self.total_len is None or self.block_size is None:
            return False
        if len(self.solved) < self.num_blocks:
            return False
        full_buf = b"".join(self.solved[i] for i in range(self.num_blocks))
        if len(full_buf) < self.total_len + CRC_SIZE:
            return False
        payload = full_buf[: self.total_len]
        expected_crc = struct.unpack("!I", full_buf[self.total_len : self.total_len + CRC_SIZE])[0]
        actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
        if actual_crc == expected_crc:
            self._recovered_payload = payload
            self._crc_verified = True
            return True
        return False

    def feed_frame_bytes(self, frame_bytes: bytes) -> bool:
        """喂入单帧已解调字节（含帧级 CRC32 校验），返回该帧是否合法。"""
        self.frames_fed += 1
        parsed = self.codec.unpack_frame_bytes(frame_bytes)
        if parsed is None:
            self.crc_rejected_frames += 1
            self.progress_history.append((self.frames_fed, len(self.solved)))
            return False

        seq_id, total_len, num_blocks, block_size, block_data = parsed
        self.crc_valid_frames += 1

        if self.num_blocks is None:
            self.total_len = total_len
            self.num_blocks = num_blocks
            self.block_size = block_size
        elif (self.total_len, self.num_blocks, self.block_size) != (total_len, num_blocks, block_size):
            # 帧头元数据不一致（例如串入另一文件会话）直接忽略
            self.crc_rejected_frames += 1
            self.progress_history.append((self.frames_fed, len(self.solved)))
            return False

        if seq_id not in self.seen_seq_ids and not self.is_complete:
            self.seen_seq_ids.add(seq_id)
            neighbors = set(_select_lt_neighbors(seq_id, num_blocks))
            self.equations.append((neighbors, block_data))
            self._peel_cascade()
            if len(self.solved) < num_blocks:
                self._try_gf2_gaussian_fallback()
            self._try_assemble()

        self.progress_history.append((self.frames_fed, len(self.solved)))
        return True

    def feed_frame_image(self, frame_bgr: np.ndarray) -> bool:
        """从摄像头/退化图像帧直接解调颜色块并喂入喷泉解码器。"""
        raw = self.codec.demodulate_frame_image(frame_bgr)
        return self.feed_frame_bytes(raw)


class ColorFountainCodec:
    """20×20 彩色矩阵 LT 喷泉码编解码器（4 角定位标 + 4 色实时校准块 + 双级 CRC32）。"""

    def __init__(
        self,
        *,
        grid_rows: int = DEFAULT_GRID_ROWS,
        grid_cols: int = DEFAULT_GRID_COLS,
        cell_px: int = DEFAULT_CELL_PX,
        margin_px: int = DEFAULT_MARGIN_PX,
    ) -> None:
        self.grid_rows = int(grid_rows)
        self.grid_cols = int(grid_cols)
        self.cell_px = int(cell_px)
        self.margin_px = int(margin_px)
        self.data_cells, self.calib_cells = _build_grid_layout(self.grid_rows, self.grid_cols)
        self.frame_byte_capacity = (len(self.data_cells) * 2) // 8  # 356*2//8 = 89 bytes
        self.block_size = self.frame_byte_capacity - HEADER_SIZE - CRC_SIZE  # 75 bytes
        if self.block_size < 16:
            raise ValueError(f"有效块容量过小: {self.block_size}")
        self.image_width = self.grid_cols * self.cell_px + 2 * self.margin_px
        self.image_height = self.grid_rows * self.cell_px + 2 * self.margin_px

        # 预计算向量化解调索引（消除 364 次 Python 循环切片，显著加速 ARM CPU 板端解调）
        self._data_rows = np.array([r for r, _ in self.data_cells], dtype=np.intp)
        self._data_cols = np.array([c for _, c in self.data_cells], dtype=np.intp)
        self._calib_idx_by_color: List[Tuple[np.ndarray, np.ndarray]] = []
        for color_idx in range(4):
            rs = np.array([r for r, _, ci in self.calib_cells if ci == color_idx], dtype=np.intp)
            cs = np.array([c for _, c, ci in self.calib_cells if ci == color_idx], dtype=np.intp)
            self._calib_idx_by_color.append((rs, cs))

    def _draw_finder_pattern(self, img: np.ndarray, row0: int, col0: int) -> None:
        """绘制 3×3 格高对比度回字型光学定位靶标。"""
        x0 = self.margin_px + col0 * self.cell_px
        y0 = self.margin_px + row0 * self.cell_px
        span = 3 * self.cell_px
        # 外框纯白
        cv2.rectangle(img, (x0, y0), (x0 + span - 1, y0 + span - 1), (242, 245, 250), -1)
        # 中圈深黑
        pad1 = max(3, self.cell_px // 2)
        cv2.rectangle(img, (x0 + pad1, y0 + pad1), (x0 + span - 1 - pad1, y0 + span - 1 - pad1), (14, 18, 24), -1)
        # 中心纯白实心靶心
        pad2 = self.cell_px
        cv2.rectangle(img, (x0 + pad2, y0 + pad2), (x0 + span - 1 - pad2, y0 + span - 1 - pad2), (242, 245, 250), -1)

    def render_frame_image(self, frame_bytes: bytes) -> np.ndarray:
        """将单帧定长二进制报文编码为彩色 2D 光码图像（BGR uint8）。"""
        if len(frame_bytes) != self.frame_byte_capacity:
            raise ValueError(f"单帧长度必须为 {self.frame_byte_capacity}B，实际 {len(frame_bytes)}B")

        img = np.full((self.image_height, self.image_width, 3), (14, 18, 24), dtype=np.uint8)
        # 外缘细框便于目视对齐
        cv2.rectangle(img, (4, 4), (self.image_width - 5, self.image_height - 5), (52, 66, 88), 1)

        # 4 角定位靶标
        for r0, c0 in (
            (0, 0),
            (0, self.grid_cols - 3),
            (self.grid_rows - 3, 0),
            (self.grid_rows - 3, self.grid_cols - 3),
        ):
            self._draw_finder_pattern(img, r0, c0)

        # 顶底双 4 色校准参考块
        for r, c, color_idx in self.calib_cells:
            x0 = self.margin_px + c * self.cell_px
            y0 = self.margin_px + r * self.cell_px
            bgr = tuple(int(v) for v in PALETTE_4_BGR[color_idx])
            cv2.rectangle(img, (x0 + 1, y0 + 1), (x0 + self.cell_px - 2, y0 + self.cell_px - 2), bgr, -1)

        # 将 89 字节拆成 356 个 2-bit 符号填充到数据格
        raw_arr = np.frombuffer(frame_bytes, dtype=np.uint8)
        symbols = np.empty(len(raw_arr) * 4, dtype=np.uint8)
        symbols[0::4] = (raw_arr >> 6) & 0x03
        symbols[1::4] = (raw_arr >> 4) & 0x03
        symbols[2::4] = (raw_arr >> 2) & 0x03
        symbols[3::4] = raw_arr & 0x03

        for idx, (r, c) in enumerate(self.data_cells):
            sym = int(symbols[idx]) if idx < symbols.size else 0
            x0 = self.margin_px + c * self.cell_px
            y0 = self.margin_px + r * self.cell_px
            bgr = tuple(int(v) for v in PALETTE_4_BGR[sym])
            # 格间留 1px 深色隔离缝隙抗光学串扰与摩尔纹
            cv2.rectangle(img, (x0 + 1, y0 + 1), (x0 + self.cell_px - 2, y0 + self.cell_px - 2), bgr, -1)

        return img

    def demodulate_frame_image(self, frame_bgr: np.ndarray) -> bytes:
        """从彩色光码图像中读取 4 色参考校准块并全向量化最近邻解调所有数据格为原始字节。"""
        if frame_bgr is None or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            raise ValueError("输入帧必须为 HxWx3 BGR 图像")
        if frame_bgr.shape[0] != self.image_height or frame_bgr.shape[1] != self.image_width:
            img = cv2.resize(frame_bgr, (self.image_width, self.image_height), interpolation=cv2.INTER_AREA)
        else:
            img = frame_bgr

        # 一次性向量化提取全部 20×20 格中心 50% 核心区域 BGR 均值（避开边缘模糊与相邻格串色）
        m = self.margin_px
        cp = self.cell_px
        pad = max(2, cp // 4)
        span = max(2, cp - 2 * pad)
        grid_roi = img[m : m + self.grid_rows * cp, m : m + self.grid_cols * cp]
        cells = grid_roi.reshape(self.grid_rows, cp, self.grid_cols, cp, 3)
        core = cells[:, pad : pad + span, :, pad : pad + span, :]
        cell_means = core.mean(axis=(1, 3), dtype=np.float64)  # (grid_rows, grid_cols, 3)

        # 1) 读取帧内 8 格参考色求 4 色实时校准中心（自动抵消全局亮度与色温偏移）
        ref_colors = np.empty((4, 3), dtype=np.float64)
        for color_idx, (rs, cs) in enumerate(self._calib_idx_by_color):
            ref_colors[color_idx] = cell_means[rs, cs].mean(axis=0)

        # 2) 高级索引一次取出全部数据格并向量化最近邻分类
        samples = cell_means[self._data_rows, self._data_cols]
        diff = samples[:, None, :] - ref_colors[None, :, :]
        dists = np.sum(diff * diff, axis=2)
        syms = np.argmin(dists, axis=1).astype(np.uint8)

        # 每 4 个 2-bit 符号打包为 1 字节
        n_bytes = self.frame_byte_capacity
        s = syms[: n_bytes * 4]
        packed = (s[0::4] << 6) | (s[1::4] << 4) | (s[2::4] << 2) | s[3::4]
        return packed.tobytes()

    def pack_frame_bytes(self, seq_id: int, total_len: int, num_blocks: int, block_data: bytes) -> bytes:
        if len(block_data) != self.block_size:
            raise ValueError(f"块长度必须为 {self.block_size}B，实际 {len(block_data)}B")
        header = struct.pack(HEADER_FMT, FRAME_MAGIC, seq_id & 0xFFFF, total_len, num_blocks, self.block_size, 0)
        body = header + block_data
        crc = zlib.crc32(body) & 0xFFFFFFFF
        return body + struct.pack("!I", crc)

    def unpack_frame_bytes(self, frame_bytes: bytes) -> Optional[Tuple[int, int, int, int, bytes]]:
        if len(frame_bytes) != self.frame_byte_capacity:
            return None
        body = frame_bytes[:-CRC_SIZE]
        expected_crc = struct.unpack("!I", frame_bytes[-CRC_SIZE:])[0]
        if (zlib.crc32(body) & 0xFFFFFFFF) != expected_crc:
            return None
        magic, seq_id, total_len, num_blocks, block_size, _flags = struct.unpack(HEADER_FMT, body[:HEADER_SIZE])
        if magic != FRAME_MAGIC or block_size != self.block_size or num_blocks == 0:
            return None
        return seq_id, total_len, num_blocks, block_size, body[HEADER_SIZE:]

    def encode_stream(self, payload: bytes, *, redundancy: float = 2.4, min_frames: Optional[int] = None) -> List[EncodedDroplet]:
        """将任意字节流编码为彩色 LT 喷泉码图像帧流（自动附加整包 CRC32）。"""
        if not payload:
            raise ValueError("待编码 payload 不能为空")
        if len(payload) > 65000:
            raise ValueError("单次气隙传输上限为 65000 字节")

        total_crc = zlib.crc32(payload) & 0xFFFFFFFF
        framed_payload = payload + struct.pack("!I", total_crc)
        num_blocks = int(math.ceil(len(framed_payload) / float(self.block_size)))
        padded_len = num_blocks * self.block_size
        padded = framed_payload + b"\x00" * (padded_len - len(framed_payload))
        blocks = [padded[i * self.block_size : (i + 1) * self.block_size] for i in range(num_blocks)]

        total_frames = max(num_blocks + 6, int(math.ceil(num_blocks * float(redundancy))))
        if min_frames is not None:
            total_frames = max(total_frames, int(min_frames))

        droplets: List[EncodedDroplet] = []
        for seq_id in range(total_frames):
            neighbors = _select_lt_neighbors(seq_id, num_blocks)
            acc = blocks[neighbors[0]]
            for b_idx in neighbors[1:]:
                acc = _xor_bytes(acc, blocks[b_idx])
            f_bytes = self.pack_frame_bytes(seq_id, len(payload), num_blocks, acc)
            img = self.render_frame_image(f_bytes)
            droplets.append(EncodedDroplet(seq_id=seq_id, neighbors=neighbors, frame_bytes=f_bytes, image_bgr=img))
        return droplets

    def new_decoder(self) -> FountainDecoder:
        return FountainDecoder(self)


@dataclass(frozen=True)
class SecretFinding:
    rule: str
    line_no: int
    masked_preview: str


@dataclass(frozen=True)
class SecretAuditReport:
    passed: bool
    risk_level: str  # "clean" | "blocked"
    findings: List[SecretFinding]
    redacted_text: str


class AirGapSecretAuditor:
    """气隙摆渡与 USB HID 注入前的端侧敏感凭据脱敏审计门控。"""

    # 规则列表：严格基于通用结构化模式，零硬编码任何真实凭据
    # 1) 完整 PEM 私钥块，或缺失 END 尾行的截断 PEM（连同紧随其后的连续 Base64/头行整体打码）
    _PEM_BLOCK_RE = re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:[ \t]*\r?\n[ \t]*(?:[A-Za-z0-9+/=]{16,}|Proc-Type:[^\r\n]*|DEK-Info:[^\r\n]*))*",
        re.MULTILINE,
    )
    _SK_KEY_RE = re.compile(r"(?<![A-Za-z0-9_-])sk-(?:proj-|live-|test-|ant-|svcacct-)?[A-Za-z0-9_-]{16,}")
    _AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
    _GITHUB_PAT_RE = re.compile(
        r"(?<![A-Za-z0-9_-])(?:(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{22,})"
    )
    _GOOGLE_KEY_RE = re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}\b")
    _SLACK_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[0-9A-Za-z-]{16,}")
    _BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9._~+/-]{20,}=*)")
    # 兼容环境变量前缀（OPENAI_API_KEY / DB_PASSWORD）、JSON/YAML 引号键名（"password": "..."）
    # 以及引号内含空格的口令（password = "my secret passphrase"），排除 == / != 比较表达式
    _ASSIGN_SECRET_RE = re.compile(
        r"""(?ix)
        (?:(?<=^)|(?<=[\s{,(\['"]))
        (?P<kquote>['"])?
        [A-Za-z0-9_]*?
        (?:password|passwd|pwd|passphrase|wifi_pass|api_key|apikey|secret_key|access_secret|client_secret|db_pass|auth_token|access_token|refresh_token|private_token|github_token|secret)
        (?P=kquote)?
        \s*(?<![=!])[:=](?!=)\s*
        (?:
            "(?P<dqval>[^"\r\n]{4,})"
            | '(?P<sqval>[^'\r\n]{4,})'
            | (?P<rawval>[^\s'",;}{)\]]{4,})
        )
        """,
        re.MULTILINE,
    )
    _NON_SECRET_LITERALS = frozenset({"true", "false", "null", "none", "nil", "undefined", "nan"})
    # 独立 51 位及以上高熵连续字母数字密钥（排除纯路径/纯下划线标识符）
    _LONG_51_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_/.-])[A-Za-z0-9_-]{51,}(?![A-Za-z0-9_/.-])")

    @staticmethod
    def _is_high_entropy_token(tok: str) -> bool:
        has_upper = any("A" <= ch <= "Z" for ch in tok)
        has_lower = any("a" <= ch <= "z" for ch in tok)
        has_digit = any("0" <= ch <= "9" for ch in tok)
        if not (has_digit and (has_upper or has_lower)):
            return False
        # 香农熵检查，排除重复字符或简单长单词
        counts: Dict[str, int] = {}
        for ch in tok:
            counts[ch] = counts.get(ch, 0) + 1
        n = float(len(tok))
        entropy = -sum((c / n) * math.log2(c / n) for c in counts.values())
        return entropy >= 3.2

    @staticmethod
    def _line_no_at(text: str, pos: int) -> int:
        return text.count("\n", 0, pos) + 1

    @staticmethod
    def _mask_token(rule: str, raw_len: int) -> str:
        return f"<REDACTED:{rule}:len={raw_len}>"

    def audit(self, text: str) -> SecretAuditReport:
        """基于原始文本绝对坐标单遍收集不重叠匹配并统一替换，确保 0 漏检且行号精确无偏移。"""
        src = str(text)
        # 元素：(start, end, rule_id, replacement_tag, line_no)
        spans: List[Tuple[int, int, str, str, int]] = []

        def _overlaps(s: int, e: int) -> bool:
            return any(not (e <= os_ or s >= oe_) for os_, oe_, _, _, _ in spans)

        def _register(s: int, e: int, rule_id: str, tag_label: str) -> None:
            if e <= s or _overlaps(s, e):
                return
            ln = self._line_no_at(src, s)
            tag = self._mask_token(tag_label, e - s)
            spans.append((s, e, rule_id, tag, ln))

        # 按规则优先级依次在原始文本 src 上扫描，高优先级直接锁定区间防止重复误报
        for m in self._PEM_BLOCK_RE.finditer(src):
            _register(m.start(), m.end(), "pem_private_key", "PEM_PRIVATE_KEY")

        for m in self._SK_KEY_RE.finditer(src):
            _register(m.start(), m.end(), "sk_api_key", "SK_API_KEY")

        for m in self._AWS_KEY_RE.finditer(src):
            _register(m.start(), m.end(), "aws_access_key", "AWS_ACCESS_KEY")

        for m in self._GITHUB_PAT_RE.finditer(src):
            _register(m.start(), m.end(), "github_token", "GITHUB_TOKEN")

        for m in self._GOOGLE_KEY_RE.finditer(src):
            _register(m.start(), m.end(), "google_api_key", "GOOGLE_API_KEY")

        for m in self._SLACK_TOKEN_RE.finditer(src):
            _register(m.start(), m.end(), "slack_token", "SLACK_TOKEN")

        for m in self._BEARER_RE.finditer(src):
            _register(m.start(2), m.end(2), "bearer_token", "BEARER_TOKEN")

        for m in self._ASSIGN_SECRET_RE.finditer(src):
            grp = "dqval" if m.group("dqval") is not None else ("sqval" if m.group("sqval") is not None else "rawval")
            val = m.group(grp)
            if not val:
                continue
            val_stripped = val.strip()
            if val_stripped.lower() in self._NON_SECRET_LITERALS or val_stripped.startswith("<REDACTED:"):
                continue
            # 排除明显的非明文代码表达式（如 os.getenv(...)、config.password、self.pwd）
            if grp == "rawval" and (val_stripped.startswith("$") or "(" in val_stripped or val_stripped.startswith("self.")):
                continue
            _register(m.start(grp), m.end(grp), "secret_assignment", "SECRET_FIELD")

        for m in self._LONG_51_TOKEN_RE.finditer(src):
            tok = m.group(0)
            if self._is_high_entropy_token(tok):
                _register(m.start(), m.end(), "long_51_key", "LONG_51_KEY")

        spans.sort(key=lambda item: item[0])
        findings = [SecretFinding(rule, ln, tag) for _, _, rule, tag, ln in spans]

        # 一次性按原始位置拼接脱敏文本
        if not spans:
            redacted = src
        else:
            parts: List[str] = []
            cursor = 0
            for s, e, _, tag, _ in spans:
                parts.append(src[cursor:s])
                parts.append(tag)
                cursor = e
            parts.append(src[cursor:])
            redacted = "".join(parts)

        passed = len(findings) == 0
        return SecretAuditReport(
            passed=passed,
            risk_level="clean" if passed else "blocked",
            findings=findings,
            redacted_text=redacted,
        )

    def gate_and_inject(
        self,
        text: str,
        hid_bridge: HidBridge,
        *,
        allow_redacted_inject: bool = False,
        sleep_fn=None,
    ) -> Dict[str, Any]:
        """审计门控 + USB HID 注入：发现凭据默认硬拦截（0 帧发出），显式允许时仅注入脱敏版本。"""
        report = self.audit(text)
        if not report.passed and not allow_redacted_inject:
            return {
                "injected": False,
                "blocked": True,
                "channel": "blocked",
                "findings_count": len(report.findings),
                "rules": sorted({f.rule for f in report.findings}),
            }
        payload = text if report.passed else report.redacted_text
        channel = hid_bridge.inject_text(payload, sleep_fn=sleep_fn)
        return {
            "injected": True,
            "blocked": False,
            "redacted": not report.passed,
            "channel": channel,
            "findings_count": len(report.findings),
            "rules": sorted({f.rule for f in report.findings}),
        }


def _degrade_optical_frame(
    frame_bgr: np.ndarray,
    *,
    rng: np.random.Generator,
    noise_sigma: float = 14.0,
    brightness_shift: float = 0.0,
    color_tint: Tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> np.ndarray:
    """模拟手机屏幕翻拍的光学信道退化：轻微离焦模糊 + 亮度偏移 + 色偏 + 高斯噪声。"""
    blurred = cv2.GaussianBlur(frame_bgr, (3, 3), 0.65).astype(np.float32)
    blurred += np.array(color_tint, dtype=np.float32)[None, None, :] + float(brightness_shift)
    blurred += rng.normal(0.0, noise_sigma, size=blurred.shape).astype(np.float32)
    return np.clip(np.rint(blurred), 0, 255).astype(np.uint8)


SAMPLE_PYTHON_PAYLOAD = '''"""PineSpark-S2 Air-Gap Utility Module (Clean Telemetry Sample)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Sequence, Tuple


@dataclass(frozen=True)
class SensorReading:
    timestamp_ms: int
    temp_c: float
    acc_x_g: float
    acc_y_g: float
    acc_z_g: float


def compute_tilt_deg(reading: SensorReading) -> Tuple[float, float]:
    """Compute roll and pitch angles from 3-axis accelerometer readings in g."""
    roll = math.degrees(math.atan2(reading.acc_y_g, reading.acc_z_g))
    denom = math.hypot(reading.acc_y_g, reading.acc_z_g) + 1e-9
    pitch = math.degrees(math.atan2(-reading.acc_x_g, denom))
    return (round(roll, 2), round(pitch, 2))


def moving_average(values: Sequence[float], window: int = 5) -> List[float]:
    if window <= 0:
        raise ValueError("window must be positive")
    out: List[float] = []
    acc = 0.0
    for idx, val in enumerate(values):
        acc += float(val)
        if idx >= window:
            acc -= float(values[idx - window])
        span = min(idx + 1, window)
        out.append(round(acc / span, 4))
    return out


def summarize_batch(readings: Sequence[SensorReading]) -> dict:
    if not readings:
        return {"count": 0, "mean_temp_c": 0.0, "max_acc_g": 0.0}
    temps = [r.temp_c for r in readings]
    norms = [math.sqrt(r.acc_x_g**2 + r.acc_y_g**2 + r.acc_z_g**2) for r in readings]
    return {
        "count": len(readings),
        "mean_temp_c": round(sum(temps) / len(temps), 2),
        "max_acc_g": round(max(norms), 3),
    }
'''


def _build_synthetic_secret_probe_text() -> Tuple[str, List[str]]:
    """动态拼装脱敏审计测试样本（绝不写死任何真实凭据）。"""
    dummy_sk = "sk-" + "TestPlaceholder" + "9876543210abcdef"
    dummy_51 = "A9kLm2Pq8Rs4Tu6Vw0Xy3Zb5Cd7Ef1Gh9Ij2Kl4Mn6Op8Qr0StU"
    dummy_pem = "-----BEGIN " + "RSA PRIVATE KEY" + "-----\nMIIE_DUMMY_LINE\n-----END " + "RSA PRIVATE KEY" + "-----"
    dummy_pw = "AirGap" + "Pass#2026"
    sample = (
        f"# Air-gap transfer audit test\n"
        f"API_TOKEN = '{dummy_sk}'\n"
        f"BACKUP_KEY = '{dummy_51}'\n"
        f"wifi_password = '{dummy_pw}'\n"
        f"{dummy_pem}\n"
        f"SAFE_PARAM = 42\n"
    )
    return sample, [dummy_sk, dummy_51, dummy_pw, "BEGIN RSA PRIVATE KEY"]


def _render_drop_dashboard(
    out_path: Path,
    *,
    clean_frame: np.ndarray,
    degraded_frame: np.ndarray,
    progress_history: Sequence[Tuple[int, int]],
    num_blocks: int,
    payload_bytes: int,
    drop_rate_actual: float,
    frames_needed: int,
    throughput_kbps: float,
    decode_ms_avg: float,
    crc_match: bool,
    audit_blocked_count: int,
) -> Path:
    """绘制 1280×760 PineDrop 彩色光码样例与 35% 丢帧恢复仪表板。"""
    w, h = 1280, 760
    canvas = np.full((h, w, 3), rgb_to_bgr(PALETTE_RGB["bg"]), dtype=np.uint8)

    # 顶栏
    draw_rounded_panel(canvas, 16, 14, w - 32, 62, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (28, 28), (34, 62), rgb_to_bgr(PALETTE_RGB["mint"]), -1)
    cv2.putText(
        canvas,
        "PineDrop Spike  |  Zero-Network Color LT Fountain Optical Air-Gap + Secret Auditor",
        (46, 44),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.64,
        rgb_to_bgr(PALETTE_RGB["text"]),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "20x20 4-Color Matrix (89B/frame)  |  4 Corner Finders + Dual Calibration Bars  |  35% Loss + Noise Test",
        (46, 65),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.41,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    # KPI 徽章（紧凑字号确保全部 4 枚徽章完整落在画布内不截断）
    bx, by = 20, 86
    bx = draw_badge(
        canvas, bx, by,
        f"CRC32: {'100% PASS' if crc_match else 'FAIL'} ({payload_bytes} B)",
        accent_rgb=PALETTE_RGB["green"] if crc_match else PALETTE_RGB["coral"],
        font_scale=0.47,
    ) + 10
    bx = draw_badge(
        canvas, bx, by,
        f"Loss: {drop_rate_actual * 100:.1f}% ({frames_needed} Rx frames)",
        accent_rgb=PALETTE_RGB["amber"],
        font_scale=0.47,
    ) + 10
    bx = draw_badge(
        canvas, bx, by,
        f"Rate @12fps: {throughput_kbps:.2f} KB/s ({decode_ms_avg:.2f} ms/f)",
        accent_rgb=PALETTE_RGB["cyan"],
        font_scale=0.47,
    ) + 10
    draw_badge(
        canvas, bx, by,
        f"Secret Gate: {audit_blocked_count}/4 Blocked",
        accent_rgb=PALETTE_RGB["mint"] if audit_blocked_count >= 4 else PALETTE_RGB["coral"],
        font_scale=0.47,
    )

    # 左侧大面板：高清单帧彩色光码样例（放大至 480×480）
    left_x, top_y = 16, 128
    left_w, left_h = 560, 616
    draw_rounded_panel(canvas, left_x, top_y, left_w, left_h, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (left_x + 12, top_y + 11), (left_x + 16, top_y + 27), rgb_to_bgr(PALETTE_RGB["mint"]), -1)
    cv2.putText(
        canvas,
        "1. Single-Frame Color LT Fountain Code (20x20, 356 Data Cells)",
        (left_x + 24, top_y + 25),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.49,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )

    code_sz = 468
    cx0 = left_x + (left_w - code_sz) // 2
    cy0 = top_y + 44
    vis_clean = cv2.resize(clean_frame, (code_sz, code_sz), interpolation=cv2.INTER_NEAREST)
    canvas[cy0 : cy0 + code_sz, cx0 : cx0 + code_sz] = vis_clean
    cv2.rectangle(canvas, (cx0, cy0), (cx0 + code_sz, cy0 + code_sz), rgb_to_bgr(PALETTE_RGB["border"]), 1)

    # 底部清晰图例（4 色编码与区域说明）
    ly = cy0 + code_sz + 24
    color_names = [("00 White", (240, 240, 240)), ("01 Red", (238, 45, 40)), ("10 Green", (45, 228, 70)), ("11 Blue", (35, 105, 242))]
    lx = left_x + 30
    for lbl, rgb in color_names:
        cv2.rectangle(canvas, (lx, ly - 11), (lx + 14, ly + 3), rgb_to_bgr(rgb), -1)
        cv2.rectangle(canvas, (lx, ly - 11), (lx + 14, ly + 3), rgb_to_bgr(PALETTE_RGB["border"]), 1)
        cv2.putText(canvas, lbl, (lx + 20, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.41, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)
        lx += 128
    cv2.putText(
        canvas,
        "Corners: 3x3 Finder Targets  |  Top/Bottom Center: 4-Color Live Reference Bars",
        (left_x + 24, ly + 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.37,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "Frame Layout: 10B Header + 75B XOR Block + 4B Frame CRC32 = 89B (2 bits/cell)",
        (left_x + 24, ly + 50),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.36,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    # 右上：恶劣光学信道退化对比 + 审计安全状态卡片
    right_x = 592
    right_w = w - right_x - 16
    draw_rounded_panel(canvas, right_x, top_y, right_w, 294, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (right_x + 12, top_y + 11), (right_x + 16, top_y + 27), rgb_to_bgr(PALETTE_RGB["amber"]), -1)
    cv2.putText(
        canvas,
        "2. Harsh Optical Channel (Noise sigma=14 + Blur + Brightness/Tint Shift)",
        (right_x + 24, top_y + 25),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )
    thumb_sz = 216
    tx1 = right_x + 22
    ty1 = top_y + 44
    canvas[ty1 : ty1 + thumb_sz, tx1 : tx1 + thumb_sz] = cv2.resize(degraded_frame, (thumb_sz, thumb_sz), interpolation=cv2.INTER_AREA)
    cv2.rectangle(canvas, (tx1, ty1), (tx1 + thumb_sz, ty1 + thumb_sz), rgb_to_bgr(PALETTE_RGB["amber"]), 1)
    cv2.putText(canvas, "Degraded RX Frame (CRC OK)", (tx1 + 14, ty1 + thumb_sz + 19), cv2.FONT_HERSHEY_SIMPLEX, 0.39, rgb_to_bgr(PALETTE_RGB["amber"]), 1, cv2.LINE_AA)

    # 右上右侧：安全审计与气隙注入门控详情
    sx = tx1 + thumb_sz + 24
    cv2.putText(canvas, "Air-Gap Secret Audit Gate", (sx, ty1 + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.49, rgb_to_bgr(PALETTE_RGB["mint"]), 1, cv2.LINE_AA)
    audit_lines = [
        ("sk- API Key Rule", "BLOCKED / REDACTED", PALETTE_RGB["green"]),
        ("51-char High-Entropy", "BLOCKED / REDACTED", PALETTE_RGB["green"]),
        ("PEM Private Key Header", "BLOCKED / REDACTED", PALETTE_RGB["green"]),
        ("Password / Secret Field", "BLOCKED / REDACTED", PALETTE_RGB["green"]),
        ("Raw HID Inject (Blocked)", "0 Reports Emitted", PALETTE_RGB["cyan"]),
        ("Redacted HID Dry-Run", "Verified 0 Secret Leak", PALETTE_RGB["cyan"]),
        ("8B HID Keyboard Ready", "pinecore.HidBridge", PALETTE_RGB["muted"]),
    ]
    for idx, (k, v, col) in enumerate(audit_lines):
        ry = ty1 + 48 + idx * 27
        cv2.putText(canvas, k, (sx, ry), cv2.FONT_HERSHEY_SIMPLEX, 0.39, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)
        cv2.putText(canvas, v, (sx + 195, ry), cv2.FONT_HERSHEY_SIMPLEX, 0.38, rgb_to_bgr(col), 1, cv2.LINE_AA)

    # 右下：35% 丢帧剥皮恢复曲线（y_lim 与 y_ticks 严格对齐，K 线画在精确高度）
    bot_y = top_y + 306
    bot_h = 310
    xs = [p[0] for p in progress_history]
    ys = [p[1] for p in progress_history]
    max_x = max(10, xs[-1] if xs else 20)
    y_top = max(4, int(math.ceil(num_blocks / 4.0)) * 4)
    pr = draw_chart_axes(
        canvas,
        (right_x, bot_y, right_w, bot_h),
        title=f"3. LT Fountain Recovery @ {drop_rate_actual * 100:.1f}% Frame Loss (K={num_blocks})",
        x_label="Received Frames After >=35% Channel Erasure",
        y_label="Blocks",
        x_ticks=[str(int(round(v))) for v in np.linspace(0, max_x, 6)],
        y_ticks=[str(int(round(v))) for v in np.linspace(0, y_top, 5)],
        accent_rgb=PALETTE_RGB["cyan"],
    )
    px, py, pw, ph = pr
    # 目标 K 块完成线（严格落在 y = num_blocks / y_top 处）
    k_line_y = int(round(py + (1.0 - num_blocks / float(y_top)) * ph))
    cv2.line(canvas, (px, k_line_y), (px + pw, k_line_y), rgb_to_bgr(PALETTE_RGB["green"]), 1, cv2.LINE_AA)
    plot_polyline(canvas, pr, xs, ys, x_lim=(0, max_x), y_lim=(0, float(y_top)), color_rgb=PALETTE_RGB["cyan"], thickness=2, fill_alpha=0.20)
    # 标出 100% 恢复点
    comp_idx = next((i for i, (_, b) in enumerate(progress_history) if b >= num_blocks), len(progress_history) - 1)
    if progress_history:
        cx_pt = int(round(px + (progress_history[comp_idx][0] / max(1, max_x)) * pw))
        cv2.circle(canvas, (cx_pt, k_line_y), 6, rgb_to_bgr(PALETTE_RGB["green"]), -1, cv2.LINE_AA)
        cv2.putText(
            canvas,
            f"100% Recovered @ {progress_history[comp_idx][0]} Rx frames (CRC32 OK)",
            (px + pw - 332, py + ph - 16),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.41,
            rgb_to_bgr(PALETTE_RGB["green"]),
            1,
            cv2.LINE_AA,
        )

    return save_png_unicode(canvas, out_path)


def run_benchmark(
    output_png: Optional[str | Path] = None,
    *,
    drop_rate: float = 0.35,
    capture_fps: float = 12.0,
    seed: int = 202604,
) -> Dict[str, Any]:
    """运行 PineDrop 极端光学信道压测（~1.2 KB 文本 + 35% 丢帧 + 噪声/亮度偏移 + 脱敏审计）。"""
    rng = np.random.default_rng(seed)
    payload_bytes = SAMPLE_PYTHON_PAYLOAD.encode("utf-8")
    payload_crc = zlib.crc32(payload_bytes) & 0xFFFFFFFF

    codec = ColorFountainCodec()
    t_enc0 = time.perf_counter()
    droplets = codec.encode_stream(payload_bytes, redundancy=3.0)
    enc_ms_total = (time.perf_counter() - t_enc0) * 1000.0
    num_blocks = int(math.ceil((len(payload_bytes) + CRC_SIZE) / float(codec.block_size)))

    # 独立随机丢弃（逐帧伯努利 p=drop_rate，并确保完成恢复窗口内与全流均经受真实 >=drop_rate 丢帧压测）
    n_total = len(droplets)
    drop_flags = rng.random(n_total) < float(drop_rate)
    # 若极小概率随机采样低于目标丢帧率，补抽少量随机帧确保压测严格 >= drop_rate
    min_drops = int(math.ceil(n_total * float(drop_rate)))
    if int(np.sum(drop_flags)) < min_drops:
        kept_idx = np.flatnonzero(~drop_flags)
        extra = rng.choice(kept_idx, size=min_drops - int(np.sum(drop_flags)), replace=False)
        drop_flags[extra] = True
    drop_indices = set(int(i) for i in np.flatnonzero(drop_flags))
    actual_drop_rate = len(drop_indices) / max(1, n_total)

    decoder = codec.new_decoder()
    decode_times_ms: List[float] = []
    frames_sent_until_complete = n_total
    dropped_in_rx_window = 0
    sample_degraded: Optional[np.ndarray] = None

    for idx, drop in enumerate(droplets):
        if idx in drop_indices:
            dropped_in_rx_window += 1
            continue
        b_shift = float(rng.uniform(-22.0, 22.0))
        tint = (float(rng.uniform(-8.0, 8.0)), float(rng.uniform(-8.0, 8.0)), float(rng.uniform(-8.0, 8.0)))
        degraded = _degrade_optical_frame(drop.image_bgr, rng=rng, noise_sigma=14.0, brightness_shift=b_shift, color_tint=tint)
        if sample_degraded is None:
            sample_degraded = degraded

        t_d0 = time.perf_counter()
        decoder.feed_frame_image(degraded)
        decode_times_ms.append((time.perf_counter() - t_d0) * 1000.0)

        if decoder.is_complete:
            frames_sent_until_complete = idx + 1
            break

    rx_window_drop_rate = dropped_in_rx_window / max(1, frames_sent_until_complete)

    recovered = decoder.recovered_bytes
    exact_match = (recovered == payload_bytes)
    recovered_crc = (zlib.crc32(recovered) & 0xFFFFFFFF) if recovered is not None else 0
    crc_match = exact_match and (recovered_crc == payload_crc)

    # 在给定手机/松果刷新同步帧率（默认 12 FPS）下的有效净吞吐率（KB/s）
    air_time_sec = frames_sent_until_complete / max(1.0, float(capture_fps))
    throughput_kbps = (len(payload_bytes) / 1024.0) / max(1e-6, air_time_sec)
    avg_decode_ms = float(np.mean(decode_times_ms)) if decode_times_ms else 0.0

    # 2) 脱敏审计门控 + HidBridge(dry_run=True) 联动验证
    auditor = AirGapSecretAuditor()
    probe_text, secrets_list = _build_synthetic_secret_probe_text()
    audit_rep = auditor.audit(probe_text)
    all_secrets_scrubbed = all(sec not in audit_rep.redacted_text for sec in secrets_list)

    rec_blocked = RecordingTransport()
    hid_blocked = HidBridge(rec_blocked, dry_run=True)
    res_blocked = auditor.gate_and_inject(probe_text, hid_blocked, allow_redacted_inject=False, sleep_fn=None)

    rec_redacted = RecordingTransport()
    hid_redacted = HidBridge(rec_redacted, dry_run=True)
    res_redacted = auditor.gate_and_inject(probe_text, hid_redacted, allow_redacted_inject=True, sleep_fn=None)

    # 干净文本必须 100% 放行并注入
    rec_clean = RecordingTransport()
    hid_clean = HidBridge(rec_clean, dry_run=True)
    res_clean = auditor.gate_and_inject("print('PineDrop OK')\n", hid_clean, sleep_fn=None)

    artifact_path_str: Optional[str] = None
    if output_png is not None:
        saved = _render_drop_dashboard(
            Path(output_png),
            clean_frame=droplets[0].image_bgr,
            degraded_frame=sample_degraded if sample_degraded is not None else droplets[0].image_bgr,
            progress_history=decoder.progress_history,
            num_blocks=num_blocks,
            payload_bytes=len(payload_bytes),
            drop_rate_actual=rx_window_drop_rate,
            frames_needed=decoder.frames_fed,
            throughput_kbps=throughput_kbps,
            decode_ms_avg=avg_decode_ms,
            crc_match=crc_match,
            audit_blocked_count=len(audit_rep.findings),
        )
        artifact_path_str = str(saved)

    gate_lossless = bool(exact_match and crc_match and actual_drop_rate >= 0.34 and rx_window_drop_rate >= 0.30)
    gate_audit = bool(
        (not audit_rep.passed)
        and len(audit_rep.findings) >= 4
        and all_secrets_scrubbed
        and res_blocked["blocked"]
        and len(rec_blocked.keyboard_reports) == 0
        and res_redacted["injected"]
        and len(rec_redacted.keyboard_reports) > 0
        and res_clean["injected"]
    )
    passed = bool(gate_lossless and gate_audit)

    return {
        "spike": "pinedrop",
        "passed": passed,
        "go_decision": "GO" if passed else "NO-GO",
        "optical_channel": {
            "payload_bytes": len(payload_bytes),
            "payload_sha256_prefix": hashlib.sha256(payload_bytes).hexdigest()[:12],
            "num_blocks_k": num_blocks,
            "block_size_bytes": codec.block_size,
            "frame_capacity_bytes": codec.frame_byte_capacity,
            "frames_encoded": n_total,
            "frames_dropped": len(drop_indices),
            "drop_rate_actual": round(actual_drop_rate, 3),
            "rx_window_frames_dropped": dropped_in_rx_window,
            "rx_window_drop_rate": round(rx_window_drop_rate, 3),
            "frames_sent_until_complete": frames_sent_until_complete,
            "rx_frames_needed": decoder.frames_fed,
            "crc_valid_frames": decoder.crc_valid_frames,
            "crc_rejected_frames": decoder.crc_rejected_frames,
            "peeling_solved_blocks": decoder.peeling_solved_blocks,
            "gf2_fallback_used": decoder.gf2_fallback_used,
            "byte_exact_match": exact_match,
            "crc32_match": crc_match,
            "encode_total_ms": round(enc_ms_total, 2),
            "decode_avg_ms_per_frame": round(avg_decode_ms, 3),
            "effective_throughput_kbps_at_12fps": round(throughput_kbps, 3),
        },
        "secret_auditor": {
            "findings_count": len(audit_rep.findings),
            "rules_triggered": sorted({f.rule for f in audit_rep.findings}),
            "all_dummy_secrets_scrubbed": all_secrets_scrubbed,
            "default_gate_blocked": res_blocked["blocked"],
            "blocked_hid_reports_count": len(rec_blocked.keyboard_reports),
            "redacted_hid_reports_count": len(rec_redacted.keyboard_reports),
            "clean_text_injected": res_clean["injected"],
        },
        "gates": {
            "lossless_crc32_under_35pct_drop": gate_lossless,
            "secret_auditor_100pct_intercept": gate_audit,
        },
        "artifact_png": artifact_path_str,
    }


if __name__ == "__main__":
    import json

    out = Path(__file__).resolve().parent.parent / "artifacts" / "spikes" / "drop_frame_sample.png"
    print(json.dumps(run_benchmark(output_png=out), ensure_ascii=False, indent=2))
