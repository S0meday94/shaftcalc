# tests/numeric_policy.py
"""数值比较规则（P1，2026-12-27）—— 见 docs/数值比较规则.md

三档，按"这条断言在证明什么"选，不许随手写容差：

1. `exact(a, b)` —— **逐位相等**（`==`）。用于所有金标回归（tests/snap/*__golden.json
   与 API/桌面输出之间）、结构/键集断言。**禁止对金标用容差**：1 ULP 的漂移也是回归。
2. `rel_close(a, b, rtol=1e-9, atol=1e-12)` —— 代数恒等式/同一公式两条路径（实现 vs 分段
   定义、曲线重建等），阈值收紧到浮点舍入量级（实测 2.3e-13 量级）。
3. `within_pct(got, ref, pct)` —— 与外部标准/独立程序对拍（FEM Kt vs DIN α、挠度 vs 梁模型），
   阈值必须在**用例里显式写**（如 ±3% / ±5%），不得全局放松。

非有限值：JSON 里 inf/-inf/nan 统一成字符串 "inf"/"-inf"/"nan"（services.serialize.plain），
比较按字符串做（不要用 Pydantic 默认序列化，会把 inf 静默变 null）。
"""


def exact(a, b):
    """逐位相等（金标回归唯一允许的比较方式）。"""
    return a == b


def rel_close(a, b, rtol=1e-9, atol=1e-12):
    """相对/绝对混合容差：|a-b| <= atol + rtol*max(|a|,|b|)。用于恒等式，不用于金标。"""
    try:
        a = float(a); b = float(b)
    except (TypeError, ValueError):
        return False
    if a != a or b != b:  # NaN
        return False
    if a in (float("inf"), float("-inf")) or b in (float("inf"), float("-inf")):
        return a == b
    return abs(a - b) <= atol + rtol * max(abs(a), abs(b))


def within_pct(got, ref, pct):
    """|got-ref|/|ref| <= pct/100（pct 用百分数，如 3.0 表示 ±3%）。ref=0 时退化为绝对 1e-12。"""
    got = float(got); ref = float(ref)
    if ref == 0:
        return abs(got) <= 1e-12
    return abs(got - ref) / abs(ref) * 100.0 <= pct + 1e-12
