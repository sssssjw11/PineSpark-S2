"""兼容层：纯 Python 二维码编码器已升级并迁移至 `pinecore.qr_matrix`（Version 1..12 ECC-M/L）。"""

from __future__ import annotations

try:
    from pinecore.qr_matrix import encode_qr_matrix, render_qr_svg, render_qr_to_gray
except ImportError:  # pragma: no cover - 兼容极简独立调用路径
    import sys
    from pathlib import Path

    _root = Path(__file__).resolve().parent.parent.parent
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
    from pinecore.qr_matrix import encode_qr_matrix, render_qr_svg, render_qr_to_gray  # noqa: F401

__all__ = ["encode_qr_matrix", "render_qr_to_gray", "render_qr_svg"]
