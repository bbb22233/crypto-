"""数值字段有效性工具。"""

from __future__ import annotations

import math
from numbers import Real


def is_missing_number(value) -> bool:
    """None / NaN / inf 都视为缺失；其它值保持原语义。"""
    if value is None:
        return True
    if isinstance(value, Real):
        return not math.isfinite(float(value))
    return False
