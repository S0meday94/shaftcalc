# services/serialize.py
"""
结果序列化（W1）：把计算结果的 params 字典转成可 JSON 的公开响应体。

与 `tests/dump_params.py` 里的快照序列化**不同**：
  - 快照器用 `repr()` 包成 {"__float__": "..."} 只为逐位比对；
  - 本模块面向 API 消费者，输出**普通 JSON 数字/数组**（Python json 对 float
    是 repr 往返无损的，所以 W2 金标回归仍可逐位比对）。
"""

import math

import numpy as np

# 不进入响应的键：内部中间量 / 不可序列化对象 / 体积过大且前端不需要
SKIP_KEYS = {
    "torque_func",           # 函数 → 改为 torque_samples 采样返回
    "gears",                 # 领域对象 → 单独序列化到 results.gears
    "ext_loads",
    # notch 计算器把分项结果写回 params（原代码就有），但 'safety_factors' 这个键
    # 会被 undercut 与 transverse_hole 两条路径**先后覆盖**，语义有歧义 —— 权威
    # 结果是顶层 safety_factors（全部缺口合并后的并集）。这里不再重复暴露同名键，
    # 免得消费者拿到的是"某一类缺口的子集"却以为是全量。
    # 其余 *_safety_factors 是各缺口类型的原样分项，保留（与顶层结果互校）。
    "safety_factors",
}
# 采样点数（与桌面版回归快照保持一致，便于比对）
TORQUE_SAMPLES = 101


def _plain(value, depth=0):
    if depth > 8:
        return f"<{type(value).__name__}>"
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        # NaN / Inf 不是合法 JSON，转成字符串并保持可辨识
        if math.isnan(value) or math.isinf(value):
            return str(value)
        return value
    if isinstance(value, (np.floating,)):
        return _plain(float(value), depth + 1)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.ndarray):
        return [_plain(v, depth + 1) for v in value.ravel()]
    if isinstance(value, dict):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v, depth + 1) for v in value]
    if callable(value):
        return f"<callable {getattr(value, '__name__', '?')}>"
    # 领域对象（GearLoad / PointLoad 等）走 dataclasses.asdict 视角
    try:
        import dataclasses
        if dataclasses.is_dataclass(value):
            out = {"__class__": type(value).__name__}
            for f in dataclasses.fields(value):
                v = getattr(value, f.name)
                out[f.name] = f"{type(v).__name__}.{v.name}" if hasattr(v, "name") else _plain(v, depth + 1)
            return out
    except Exception:  # noqa: BLE001
        pass
    return f"<{type(value).__name__}>"


def plain(value):
    """公开序列化口径：非有限浮点（inf/-inf/nan）→ 字符串。

    这是 API 契约的一部分：JSON 无法表达 Infinity/NaN。若交给 Pydantic 默认
    序列化，非有限值会被**静默转成 null**（ser_json_inf_nan 默认 'null'），
    于是"无穷安全（该截面零应力）"和"未计算"就分不出来了。统一在此显式转成
    'inf' / '-inf' / 'nan'，与 results 字典里的口径完全一致。
    """
    return _plain(value)


def sample_torque_func(torque_func, total_length, n=TORQUE_SAMPLES):
    """把扭矩插值函数在轴长上均匀采样（前端可直接画图，也便于回归比对）。"""
    if not callable(torque_func):
        return None
    xs, ys = [], []
    for i in range(n):
        x = total_length * i / (n - 1) if n > 1 else 0.0
        xs.append(x)
        try:
            ys.append(_plain(float(torque_func(x))))
        except Exception:  # noqa: BLE001
            ys.append(None)
    return {"x": xs, "y": ys}


def serialize_results(params):
    """params → 可 JSON 的 results 字典（含扭矩采样）。"""
    total_length = float(params.get("total_length", 0.0) or 0.0)
    out = {}
    for key, value in params.items():
        if key in SKIP_KEYS:
            continue
        out[key] = _plain(value)
    out["torque_samples"] = sample_torque_func(params.get("torque_func"), total_length)
    return out


def serialize_loads(params):
    """载荷列表（GearLoad / PointLoad）→ JSON。"""
    return {
        "gears": [_plain(g) for g in params.get("gears", [])],
        "ext_loads": [_plain(l) for l in params.get("ext_loads", [])],
    }
