# utils/numeric.py
"""
纯数值解析（W0 去 GUI 化）

从 `utils/validation.py` 中拆出的**无 Qt 依赖**部分，供后端服务层复用：
桌面端输入框解析、API 请求体校验都走这里，规则单一来源。

`parse_number` 的行为与旧 `validate_numeric_input` 的判定分支完全等价：
  - 中间输入态 "-" / "." / "-." / ""  → 返回默认值且视为"合法"
  - 可解析为 float 的文本             → 返回该数值
  - 其余                              → 返回默认值且 ok=False（调用方决定是否提示）
"""

from typing import Tuple


def parse_number(text, default_value: float = 0.0) -> Tuple[float, bool]:
    """解析数值文本，返回 (值, 是否合法)。"""
    if text is None:
        return default_value, False
    text = str(text).strip()
    if text in ("-", ".", "-.", ""):
        return default_value, True
    try:
        return float(text), True
    except (TypeError, ValueError):
        return default_value, False


def to_float(value, default_value: float = 0.0) -> float:
    """宽松转 float（None/空/非法一律给默认值），供服务层归一化用。"""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    val, ok = parse_number(value, default_value)
    return val if ok else default_value


def to_int(value, default_value: int = 0) -> int:
    val = to_float(value, float(default_value))
    return int(val)
