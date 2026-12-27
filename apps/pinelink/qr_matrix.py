"""纯 Python 零依赖 ISO/IEC 18004 QR Code 编码器（Byte 模式，ECC 等级 M，Version 1..6）。

设计约束：
- 零 Pillow / qrcode / segno 依赖，松果 CAM 真机可直接用 MaixPy 原生 `draw_rect` 绘制。
- 严格遵循 ISO/IEC 18004 规范：GF(256) Reed-Solomon 分块纠错、对齐图形、
  保留区标记、8 种掩码自动最低罚分选优、15-bit BCH Format Info。
- 支持 UTF-8 字节编码，最大可容纳 106 字节（Version 6 ECC-M，足够所有局域网 URL）。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

# (version, total_data_codewords, ec_per_block, group1_blocks, group1_data, align_centers)
# 全部为 ISO/IEC 18004 表 9/表 13 中 ECC Level M 的标准值（Version 1..6 均为单组均分块）
_VERSION_SPECS: Tuple[Tuple[int, int, int, int, int, Tuple[int, ...]], ...] = (
    (1, 16, 10, 1, 16, ()),
    (2, 28, 16, 1, 28, (6, 18)),
    (3, 44, 26, 1, 44, (6, 22)),
    (4, 64, 18, 2, 32, (6, 26)),
    (5, 86, 24, 2, 43, (6, 30)),
    (6, 108, 16, 4, 27, (6, 34)),
)

# ECC Level M 格式指示位（二进制 00）
_ECC_M_FORMAT_BITS = 0b00

# 预计算 GF(256) 指数/对数表（本原多项式 x^8 + x^4 + x^3 + x^2 + 1 = 0x11D）
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_val = 1
for _i in range(255):
    _GF_EXP[_i] = _val
    _GF_LOG[_val] = _i
    _val <<= 1
    if _val & 0x100:
        _val ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    """构造次数为 `degree` 的 Reed-Solomon 生成多项式（首项系数为 1，降幂排列）。"""
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_encode(data: Sequence[int], ec_len: int) -> List[int]:
    """对数据码字列表计算 `ec_len` 字节的 Reed-Solomon 纠错码。"""
    gen = _rs_generator_poly(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data) :]


def _select_version(byte_len: int) -> Tuple[int, int, int, int, int, Tuple[int, ...]]:
    """选择能容纳 Byte 模式载荷的最小 QR Version（Version 1..6）。"""
    # Byte 模式头开销：4 bit 模式指示符 (0100) + 8 bit 字符计数（Version 1..9 均为 8 bit）
    for spec in _VERSION_SPECS:
        _ver, total_data, _ec, _blocks, _bdata, _align = spec
        if 2 + byte_len <= total_data:
            return spec
    raise ValueError(f"QR 内容过长 ({byte_len} B)，超过 Version 6 ECC-M 容量上限 (106 B)")


def _build_data_codewords(payload: bytes, total_data_cw: int) -> List[int]:
    """按 Byte 模式打包数据位流并补终止符与 `0xEC / 0x11` 交替填充字节。"""
    bits: List[int] = []

    def _append_bits(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    _append_bits(0b0100, 4)         # Byte 模式指示符
    _append_bits(len(payload), 8)   # Version 1..9 使用 8-bit 长度
    for b in payload:
        _append_bits(b, 8)

    max_bits = total_data_cw * 8
    term_len = min(4, max_bits - len(bits))
    _append_bits(0, term_len)

    # 补齐到字节边界
    rem = len(bits) % 8
    if rem:
        _append_bits(0, 8 - rem)

    codewords: List[int] = []
    for i in range(0, len(bits), 8):
        cw = 0
        for bit in bits[i : i + 8]:
            cw = (cw << 1) | bit
        codewords.append(cw)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad_bytes[pad_idx & 1])
        pad_idx += 1
    return codewords


def _interleave_codewords(
    data_cw: Sequence[int],
    ec_per_block: int,
    num_blocks: int,
    data_per_block: int,
) -> List[int]:
    """分块计算 RS 纠错码并按 ISO 规范交错排列最终码字流。"""
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    for b in range(num_blocks):
        chunk = list(data_cw[b * data_per_block : (b + 1) * data_per_block])
        data_blocks.append(chunk)
        ec_blocks.append(_rs_encode(chunk, ec_per_block))

    out: List[int] = []
    for i in range(data_per_block):
        for blk in data_blocks:
            out.append(blk[i])
    for i in range(ec_per_block):
        for blk in ec_blocks:
            out.append(blk[i])
    return out


def _compute_format_bits(ecc_bits: int, mask_id: int) -> int:
    """计算带 15-bit BCH(15,5) 校验与 `0x5412` 掩码的格式信息。"""
    data = ((ecc_bits & 0b11) << 3) | (mask_id & 0b111)
    rem = data << 10
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= 0x537 << (i - 10)
    raw = (data << 10) | (rem & 0x3FF)
    return raw ^ 0x5412


def _create_base_matrix(version: int, align_centers: Tuple[int, ...]) -> Tuple[List[List[Optional[bool]]], List[List[bool]]]:
    """布置所有功能图案（定位符、分隔符、定时线、对齐图形、暗模块、格式保留区）。"""
    size = 17 + 4 * version
    modules: List[List[Optional[bool]]] = [[None] * size for _ in range(size)]
    is_func: List[List[bool]] = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = (
                        dr in (0, 6)
                        or dc in (0, 6)
                        or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                else:
                    dark = False
                _set_func(r, c, dark)

    _place_finder(0, 0)
    _place_finder(0, size - 7)
    _place_finder(size - 7, 0)

    # 定时图案（第 6 行与第 6 列）
    for i in range(8, size - 8):
        dark = (i % 2 == 0)
        if not is_func[6][i]:
            _set_func(6, i, dark)
        if not is_func[i][6]:
            _set_func(i, 6, dark)

    # 对齐图形（避开三个定位图形）
    for cy in align_centers:
        for cx in align_centers:
            if is_func[cy][cx]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) in (0, 2)
                    _set_func(cy + dr, cx + dc, dark)

    # 固定暗模块 (4*version + 9, 8)
    _set_func(4 * version + 9, 8, True)

    # 保留 15-bit 格式信息区（后续按掩码写入）
    for i in range(9):
        if i != 6:
            if not is_func[8][i]:
                _set_func(8, i, False)
            if not is_func[i][8]:
                _set_func(i, 8, False)
    for i in range(8):
        if not is_func[8][size - 1 - i]:
            _set_func(8, size - 1 - i, False)
    for i in range(7):
        if not is_func[size - 1 - i][8]:
            _set_func(size - 1 - i, 8, False)

    return modules, is_func


def _place_codewords(
    base: List[List[Optional[bool]]],
    is_func: List[List[bool]],
    codewords: Sequence[int],
) -> List[List[bool]]:
    """按右下→左蛇形双列路径填入全部数据与纠错位。"""
    size = len(base)
    out: List[List[bool]] = [[bool(base[r][c]) for c in range(size)] for r in range(size)]
    bit_stream: List[bool] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append(bool((cw >> shift) & 1))

    bit_idx = 0
    total_bits = len(bit_stream)
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    out[r][c] = bit_stream[bit_idx] if bit_idx < total_bits else False
                    bit_idx += 1
        upward = not upward
        col -= 2
    return out


def _mask_predicate(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask_id == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask_id == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _apply_format_info(matrix: List[List[bool]], fmt_bits: int) -> None:
    """将 15-bit 格式信息镜像写入左上及右上/左下两组保留槽位（bit 14 为最高位）。"""
    size = len(matrix)
    bits = [(fmt_bits >> i) & 1 for i in range(15)]  # bits[0] 为 LSB, bits[14] 为 MSB

    # 拷贝 1：左上定位符周围（跳过 timing 列/行 6）
    row_cols_1 = (0, 1, 2, 3, 4, 5, 7, 8)
    for idx, c in enumerate(row_cols_1):
        matrix[8][c] = bool(bits[14 - idx])
    col_rows_1 = (7, 5, 4, 3, 2, 1, 0)
    for idx, r in enumerate(col_rows_1):
        matrix[r][8] = bool(bits[6 - idx])

    # 拷贝 2：左下竖排 + 右上横排
    for i in range(7):
        matrix[size - 1 - i][8] = bool(bits[14 - i])
    for i in range(8):
        matrix[8][size - 8 + i] = bool(bits[7 - i])


def _penalty_score(matrix: Sequence[Sequence[bool]]) -> int:
    """ISO/IEC 18004 四项掩码罚分（越低越容易被手机相机秒识别）。"""
    n = len(matrix)
    score = 0

    # N1：同色连续 5 个及以上
    for r in range(n):
        run = 1
        prev = matrix[r][0]
        for c in range(1, n):
            cur = matrix[r][c]
            if cur == prev:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
                prev = cur
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(n):
        run = 1
        prev = matrix[0][c]
        for r in range(1, n):
            cur = matrix[r][c]
            if cur == prev:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
                prev = cur
        if run >= 5:
            score += 3 + (run - 5)

    # N2：2×2 同色块
    for r in range(n - 1):
        for c in range(n - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                score += 3

    # N3：类似定位符的 1:1:3:1:1 序列
    pat_a = (True, False, True, True, True, False, True, False, False, False, False)
    pat_b = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(n):
        row = matrix[r]
        for c in range(n - 10):
            seg = tuple(row[c : c + 11])
            if seg == pat_a or seg == pat_b:
                score += 40
    for c in range(n):
        for r in range(n - 10):
            seg = tuple(matrix[r + k][c] for k in range(11))
            if seg == pat_a or seg == pat_b:
                score += 40

    # N4：深色模块占比偏离 50%
    dark_count = sum(1 for r in range(n) for c in range(n) if matrix[r][c])
    pct = (dark_count * 100.0) / (n * n)
    diff = int(abs(pct - 50.0) // 5)
    score += diff * 10
    return score


def encode_qr_matrix(text: str) -> List[List[bool]]:
    """将 UTF-8 字符串编码为 QR Code 布尔矩阵（`True` 表示黑块，不含静区）。"""
    payload = str(text or "").encode("utf-8")
    if not payload:
        raise ValueError("QR 内容不能为空")
    version, total_data, ec_per_blk, num_blks, data_per_blk, align = _VERSION_SPECS[0]
    version, total_data, ec_per_blk, num_blks, data_per_blk, align = _select_version(len(payload))
    data_cw = _build_data_codewords(payload, total_data)
    final_cw = _interleave_codewords(data_cw, ec_per_blk, num_blks, data_per_blk)

    base, is_func = _create_base_matrix(version, align)
    unmasked = _place_codewords(base, is_func, final_cw)
    n = len(unmasked)

    best_matrix: Optional[List[List[bool]]] = None
    best_score = 10**12
    for mask_id in range(8):
        cand = [
            [
                (not unmasked[r][c]) if (not is_func[r][c] and _mask_predicate(mask_id, r, c)) else unmasked[r][c]
                for c in range(n)
            ]
            for r in range(n)
        ]
        _apply_format_info(cand, _compute_format_bits(_ECC_M_FORMAT_BITS, mask_id))
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_matrix = cand

    assert best_matrix is not None
    return best_matrix


def render_qr_to_gray(
    matrix: Sequence[Sequence[bool]],
    *,
    module_px: int = 8,
    quiet_modules: int = 4,
):
    """将布尔矩阵渲染为带静区的灰度 `numpy.ndarray`（供 PC 测试与 OpenCV 校验）。"""
    import numpy as np

    n = len(matrix)
    px = max(1, int(module_px))
    q = max(0, int(quiet_modules))
    total = (n + 2 * q) * px
    img = np.full((total, total), 255, dtype=np.uint8)
    for r in range(n):
        y0 = (q + r) * px
        y1 = y0 + px
        row = matrix[r]
        for c in range(n):
            if row[c]:
                x0 = (q + c) * px
                img[y0:y1, x0 : x0 + px] = 0
    return img
