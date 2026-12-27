# tests/test_spectrum_degeneracy.py
"""门 25：载荷谱层的**退化一致性**与"只读"护栏

护栏目标（与 P4b 的门 A / P4c 的门 A 严格版同源）：
  谱层只允许"读"既有链路的结果。用一个**退化谱**（单个分箱、比例全 1）
  就能把它钉死 —— 此时：

      v = 1  →  KK = [(1/1^q − 1)·D_M]^(1/q) + 1 = 1  →  等效损伤幅 ≡ 谱最大幅

  于是谱层的复合安全系数必须**逐位等于**现有单工况的 SF；差一点就说明
  谱层偷偷改了载荷/缺口/应力/弯矩（改了哪个中间量，这里都会红）。

断言：
  ① 启用谱块**不影响主结果**：results / safety_factors 与不启用时逐字节相同
  ② 单箱退化：每个方向 v=1、KK=1、等效幅 = 原幅、S = A_DK/原幅
  ③ 复合 S ≡ 既有 SF（全部工况 × 全部截面，相对 1e-9；双方 inf 视为相等）
  ④ 单箱循环数换算正确（弯曲 60·n·H·z，扭转 = 事件数）

自检（--selfcheck）：把单箱的 k_torque 改成 1.01（谱不再是恒等元），
②③ 必须**报红** —— 否则说明这组断言没有判别力。

用法：
    cd <repo>/backend && <venv>/python ../tests/test_spectrum_degeneracy.py
    cd <repo>/backend && <venv>/python ../tests/test_spectrum_degeneracy.py --selfcheck
"""
import copy
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))
sys.path.insert(0, HERE)

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

SNAP = os.path.join(HERE, "snap")
TOTAL_HOURS = 1000.0
TOTAL_EVENTS = 1.0e6

PASS = FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append(f"{name}{(' — ' + detail) if detail else ''}")


def _num(x):
    """SF 可能是 'inf'/'-inf'/'nan' 字符串（serialize.plain 的口径）或数字。"""
    if x is None:
        return None
    if isinstance(x, str):
        try:
            return float(x)
        except ValueError:
            return None
    return float(x)


def _same(a, b, rel=1e-9):
    """两个可能是 inf/数字/None 的安全系数是否相等。"""
    fa, fb = _num(a), _num(b)
    if fa is None or fb is None:
        return a == b
    if math.isinf(fa) or math.isinf(fb):
        return fa == fb
    return abs(fa - fb) <= rel * max(1.0, abs(fa), abs(fb))


def body_with_spectrum(base_body, k_torque=1.0, **kw):
    b = copy.deepcopy(base_body)
    spec = {
        "enabled": True,
        "total_hours": TOTAL_HOURS,
        "total_events": TOTAL_EVENTS,
        "bins": [{
            "label": "基准工况（退化谱）",
            "trigger": "自检",
            "k_torque": k_torque,
            "k_force": k_torque,
            "k_axial": k_torque,
            "speed_rpm": b["shaft"]["speed_rpm"],
            "time_share": 1.0,
            "event_share": 1.0,
        }],
    }
    spec.update(kw)
    b["spectrum"] = spec
    return b


def run(scenario, k_torque=1.0):
    """跑一个工况：返回 (base_json, spec_json)。"""
    path = os.path.join(SNAP, scenario + "__before.json")
    body, _ = request_body_from_snapshot(path)
    c = TestClient(app)
    r0 = c.post("/api/calculate", json=body)
    if r0.status_code != 200:
        raise AssertionError(f"{scenario} 基准请求失败: {r0.status_code} {r0.text[:400]}")
    base = r0.json()
    r1 = c.post("/api/calculate", json=body_with_spectrum(body, k_torque))
    if r1.status_code != 200:
        raise AssertionError(f"{scenario} 谱请求失败: {r1.status_code} {r1.text[:600]}")
    return base, r1.json()


def compare_scenario(scenario, k_torque=1.0):
    """返回 (details, diffs)：details = {截面: {direction: (spec, base, same)}}"""
    base, spec = run(scenario, k_torque)

    # ① 谱块不得影响主结果：results / safety_factors 逐字节相同
    check(f"{scenario} ① results 逐字节不变",
          json.dumps(base["results"], sort_keys=True) ==
          json.dumps(spec["results"], sort_keys=True), "results 被谱层改动了")
    check(f"{scenario} ① safety_factors 逐字节不变",
          json.dumps(base["safety_factors"], sort_keys=True) ==
          json.dumps(spec["safety_factors"], sort_keys=True),
          "safety_factors 被谱层改动了")

    sp = spec.get("spectrum") or {}
    check(f"{scenario} 谱块已返回", bool(sp.get("sections")), "spectrum.sections 为空")

    details, diffs = {}, []
    bins = sp.get("bins") or []
    if bins:
        # ④ 单箱循环数换算
        row = bins[0]
        n = base["shaft"]["speed_rpm"] if isinstance(base.get("shaft"), dict) else None
        n = n if n is not None else sp["bins"][0].get("speed_rpm")
        exp_b = 60.0 * float(n) * TOTAL_HOURS * 1.0
        check(f"{scenario} ④ 弯曲循环 = 60·n·H·z",
              abs((row.get("cycles_bending") or 0) - exp_b) <= 1e-6 * exp_b,
              f"{row.get('cycles_bending')} vs {exp_b}")
        check(f"{scenario} ④ 扭转循环 = 事件数",
              abs((row.get("cycles_torsion") or 0) - TOTAL_EVENTS) <= 1e-6 * TOTAL_EVENTS,
              str(row.get("cycles_torsion")))

    for sec in sp.get("sections") or []:
        key = sec["key"]
        base_sf = (base.get("safety_factors") or {}).get(key, {}).get("SF")
        comp = (sec.get("composite") or {})
        spec_s = comp.get("S")
        same = _same(spec_s, base_sf)
        details[key] = {"spec": spec_s, "base": base_sf, "same": same,
                        "composite": comp}
        if not same:
            diffs.append(f"{key}: 谱={spec_s!r} 既有SF={base_sf!r}")

        # ② 单箱退化：v=1 / KK=1 / 等效幅=原幅
        for dr in ("bending", "torsion"):
            x = sec.get(dr) or {}
            if x.get("status") != "ok":
                continue
            check(f"{scenario} ② {key}/{dr} v=1", abs((x.get("v") or 0) - 1.0) <= 1e-12,
                  str(x.get("v")))
            check(f"{scenario} ② {key}/{dr} KK=1", abs((x.get("KK") or 0) - 1.0) <= 1e-12,
                  str(x.get("KK")))
            check(f"{scenario} ② {key}/{dr} 等效幅=谱最大幅",
                  abs((x.get("a_eq") or 0) - (x.get("a1") or 0)) <= 1e-12 * max(1.0, x.get("a1") or 0),
                  f"a_eq={x.get('a_eq')} a1={x.get('a1')}")
            # S = A_DK/等效幅（单方向）
            exp_s = (x.get("A_DK") / x["a_eq"]) if x.get("a_eq") else float("inf")
            check(f"{scenario} ② {key}/{dr} S=A_DK/幅",
                  _same(x.get("S"), exp_s), f"{x.get('S')} vs {exp_s}")

    check(f"{scenario} ③ 复合 S ≡ 既有 SF（{len(details)} 个截面）",
          not diffs and bool(details), "；".join(diffs[:3]) or "没有可比截面")
    return details, diffs


def main():
    if "--selfcheck" in sys.argv:
        return selfcheck()
    for sc in SCENARIOS:
        compare_scenario(sc)
    print(f"[谱层退化一致性] 工况 {len(SCENARIOS)} 个 · 检查 {PASS + FAIL} 条 · 失败 {FAIL} 条")
    for f in FAILURES:
        print("  ❌ " + f)
    if FAIL:
        return 1
    print("  ✅ 谱块不影响主结果 + 单箱 v=1/KK=1 + 复合 S ≡ 既有 SF（全部工况×截面）")
    return 0


def selfcheck():
    """变异自检：单箱 k_torque=1.01（谱不再是恒等元）→ ②③ 必须报红。"""
    global PASS, FAIL, FAILURES
    PASS = FAIL = 0
    FAILURES = []
    sc = SCENARIOS[1]
    _details, diffs = compare_scenario(sc, k_torque=1.01)
    detected = FAIL > 0
    print(f"门 25 反向自检：单箱比例 v 改成 1.01（谱非恒等元）→ 断言必须报红")
    if detected:
        print(f"  ✅ 报红 {FAIL} 条（例：{FAILURES[0][:110] if FAILURES else '—'}）")
        print("  → 退化断言有判别力（不是'永远通过'的验证器）")
        return 0
    print("  ❌ 改成 1.01 后断言仍全绿 —— 退化断言没有判别力（护栏无效）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
