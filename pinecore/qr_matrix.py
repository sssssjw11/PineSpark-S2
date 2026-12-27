"""纯 Python 零依赖 ISO/IEC 18004 QR Code 编码器（Byte 模式，ECC 等级 M/L，Version 1..12）。

设计约束：
- 零 Pillow / qrcode / segno 依赖，松果 CAM 真机可直接用 MaixPy 原生 `draw_rect` 绘制。
- 严格遵循 ISO/IEC 18004 规范：GF(256) Reed-Solomon 分块交错（含双组变长块）、
  对齐图形、18-bit Golay(18,6) Version Info（Version >= 7）、16-bit 字符计数（Version >= 10）、
  8 种掩码自动最低罚分选优、15-bit BCH Format Info。
- 支持 UTF-8 字节编码：ECC-M 最高 287 B，ECC-L 最高 367 B（足以容纳 136 B+ 小米登录 URL）。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

# (version, total_data_cw, ec_per_block, g1_blocks, g1_data, g2_blocks, g2_data, align_centers)
QrVersionSpec = Tuple[int, int, int, int, int, int, int, Tuple[int, ...]]

_VERSION_SPECS_M: Tuple[QrVersionSpec, ...] = (
    (1, 16, 10, 1, 16, 0, 0, ()),
    (2, 28, 16, 1, 28, 0, 0, (6, 18)),
    (3, 44, 26, 1, 44, 0, 0, (6, 22)),
    (4, 64, 18, 2, 32, 0, 0, (6, 26)),
    (5, 86, 24, 2, 43, 0, 0, (6, 30)),
    (6, 108, 16, 4, 27, 0, 0, (6, 34)),
    (7, 124, 18, 4, 31, 0, 0, (6, 22, 38)),
    (8, 154, 22, 2, 38, 2, 39, (6, 24, 42)),
    (9, 182, 22, 3, 36, 2, 37, (6, 26, 46)),
    (10, 216, 26, 4, 43, 1, 44, (6, 28, 50)),
    (11, 254, 30, 1, 50, 4, 51, (6, 30, 54)),
    (12, 290, 22, 6, 36, 2, 37, (6, 32, 58)),
)

_VERSION_SPECS_L: Tuple[QrVersionSpec, ...] = (
    (1, 19, 7, 1, 19, 0, 0, ()),
    (2, 34, 10, 1, 34, 0, 0, (6, 18)),
    (3, 55, 15, 1, 55, 0, 0, (6, 22)),
    (4, 80, 20, 1, 80, 0, 0, (6, 26)),
    (5, 108, 26, 1, 108, 0, 0, (6, 30)),
    (6, 136, 18, 2, 68, 0, 0, (6, 34)),
    (7, 156, 20, 2, 78, 0, 0, (6, 22, 38)),
    (8, 194, 24, 2, 97, 0, 0, (6, 24, 42)),
    (9, 232, 30, 2, 116, 0, 0, (6, 26, 46)),
    (10, 274, 18, 2, 68, 2, 69, (6, 28, 50)),
    (11, 324, 20, 4, 81, 0, 0, (6, 30, 54)),
    (12, 370, 24, 2, 92, 2, 93, (6, 32, 58)),
)

_ECC_CONFIG: Dict[str, Tuple[int, Tuple[QrVersionSpec, ...]]] = {
    "M": (0b00, _VERSION_SPECS_M),
    "L": (0b01, _VERSION_SPECS_L),
}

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


def _byte_count_bits(version: int) -> int:
    return 8 if version <= 9 else 16


def _select_version(byte_len: int, ecc: str) -> Tuple[int, QrVersionSpec]:
    """选择能容纳 Byte 模式载荷的最小 QR Version（Version 1..12）。"""
    key = (ecc or "M").strip().upper()
    if key not in _ECC_CONFIG:
        raise ValueError(f"不支持的 ECC 等级: {ecc!r}，仅支持 'M' 或 'L'")
    ecc_bits, specs = _ECC_CONFIG[key]
    for spec in specs:
        version, total_data = spec[0], spec[1]
        header_bits = 4 + _byte_count_bits(version)
        if header_bits + byte_len * 8 <= total_data * 8:
            return ecc_bits, spec
    max_spec = specs[-1]
    max_cap = max_spec[1] - (4 + _byte_count_bits(max_spec[0])) // 8 - 1
    raise ValueError(f"QR 内容过长 ({byte_len} B)，超过 Version 12 ECC-{key} 容量上限 (~{max_cap} B)")


def _build_data_codewords(payload: bytes, version: int, total_data_cw: int) -> List[int]:
    """按 Byte 模式打包数据位流并补终止符与 `0xEC / 0x11` 交替填充字节。"""
    bits: List[int] = []

    def _append_bits(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    _append_bits(0b0100, 4)
    _append_bits(len(payload), _byte_count_bits(version))
    for b in payload:
        _append_bits(b, 8)

    max_bits = total_data_cw * 8
    term_len = min(4, max_bits - len(bits))
    _append_bits(0, term_len)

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
    g1_blocks: int,
    g1_data: int,
    g2_blocks: int,
    g2_data: int,
) -> List[int]:
    """支持 Group 1 / Group 2 变长分块 RS 纠错码并按 ISO 规范交错排列。"""
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    offset = 0
    for _ in range(g1_blocks):
        chunk = list(data_cw[offset : offset + g1_data])
        offset += g1_data
        data_blocks.append(chunk)
        ec_blocks.append(_rs_encode(chunk, ec_per_block))
    for _ in range(g2_blocks):
        chunk = list(data_cw[offset : offset + g2_data])
        offset += g2_data
        data_blocks.append(chunk)
        ec_blocks.append(_rs_encode(chunk, ec_per_block))

    out: List[int] = []
    max_data_len = max((len(blk) for blk in data_blocks), default=0)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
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


def _compute_version_bits(version: int) -> int:
    """计算 Version >= 7 的 18-bit Golay(18,6) 版本信息（生成多项式 0x1F25）。"""
    data = version & 0x3F
    rem = data << 12
    for i in range(17, 11, -1):
        if (rem >> i) & 1:
            rem ^= 0x1F25 << (i - 12)
    return (data << 12) | (rem & 0xFFF)


def _create_base_matrix(version: int, align_centers: Tuple[int, ...]) -> Tuple[List[List[Optional[bool]]], List[List[bool]]]:
    """布置所有功能图案（定位符、分隔符、定时线、对齐图形、暗模块、格式/版本保留区）。"""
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

    # 对齐图形（仅避开三个定位符及其分隔符，不可跳过定时线上的合法对齐图形如 (6, 24)）
    for cy in align_centers:
        for cx in align_centers:
            if (cy < 9 and cx < 9) or (cy < 9 and cx > size - 10) or (cy > size - 10 and cx < 9):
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

    # Version >= 7：写入 18-bit Golay(18,6) 版本信息块（右上 & 左下）
    if version >= 7:
        ver_bits = _compute_version_bits(version)
        for i in range(18):
            bit = bool((ver_bits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            _set_func(b, a, bit)
            _set_func(a, b, bit)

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
    bits = [(fmt_bits >> i) & 1 for i in range(15)]

    row_cols_1 = (0, 1, 2, 3, 4, 5, 7, 8)
    for idx, c in enumerate(row_cols_1):
        matrix[8][c] = bool(bits[14 - idx])
    col_rows_1 = (7, 5, 4, 3, 2, 1, 0)
    for idx, r in enumerate(col_rows_1):
        matrix[r][8] = bool(bits[6 - idx])

    for i in range(7):
        matrix[size - 1 - i][8] = bool(bits[14 - i])
    for i in range(8):
        matrix[8][size - 8 + i] = bool(bits[7 - i])


def _penalty_score(matrix: Sequence[Sequence[bool]]) -> int:
    """ISO/IEC 18004 四项掩码罚分（越低越容易被手机相机秒识别）。"""
    n = len(matrix)
    score = 0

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

    for r in range(n - 1):
        row0 = matrix[r]
        row1 = matrix[r + 1]
        for c in range(n - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3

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

    dark_count = sum(1 for r in range(n) for c in range(n) if matrix[r][c])
    pct = (dark_count * 100.0) / (n * n)
    diff = int(abs(pct - 50.0) // 5)
    score += diff * 10
    return score


def encode_qr_matrix(text: str, ecc: str = "M") -> List[List[bool]]:
    """将 UTF-8 字符串编码为 QR Code 布尔矩阵（`True` 表示黑块，不含静区）。"""
    payload = str(text or "").encode("utf-8")
    if not payload:
        raise ValueError("QR 内容不能为空")
    ecc_bits, spec = _select_version(len(payload), ecc)
    version, total_data, ec_per_blk, g1_blks, g1_data, g2_blks, g2_data, align = spec
    data_cw = _build_data_codewords(payload, version, total_data)
    final_cw = _interleave_codewords(data_cw, ec_per_blk, g1_blks, g1_data, g2_blks, g2_data)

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
        _apply_format_info(cand, _compute_format_bits(ecc_bits, mask_id))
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


def render_qr_svg(
    matrix: Sequence[Sequence[bool]],
    *,
    quiet_modules: int = 4,
    fg: str = "#090d13",
    bg: str = "#ffffff",
) -> str:
    """生成零外部依赖的紧凑 SVG 字符串（使用单 `<path>` 合并全部黑块）。"""
    n = len(matrix)
    q = max(0, int(quiet_modules))
    total = n + 2 * q
    parts: List[str] = []
    for r in range(n):
        row = matrix[r]
        y = r + q
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                w = c - start
                parts.append(f"M{start + q},{y}h{w}v1h-{w}z")
            else:
                c += 1
    d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges"><rect width="{total}" height="{total}" fill="{bg}"/>'
        f'<path d="{d}" fill="{fg}"/></svg>'
    )
