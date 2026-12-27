# -*- coding: utf-8 -*-
"""门 27 —— 退刀槽标准接线（undercut_standard 必须真的影响计算）

背景（2026-10-01 用户报「退刀槽标准下拉无效」后实查）：
    该字段此前只被 `NotchAndConcentrationCalculator.__init__` 设过一次（恒 DIN509E），
    `services/notch_setup.py::apply_notch_settings()` **从未**调用 `set_undercut_standard()`。
    实测：请求里取 "-" / "DIN509E" / "DIN509F"，r / t / α / A / SF **完全一致** —— 下拉形同虚设。

本门断言（三档必须真的不同 + "-" 的语义 + 缺省值不改变老行为）：
    ① "-"        → r == 0、t == step/2（不查表、无应力集中）
    ② "DIN509E"  → 走 E 表（本门几何 d_large∈[18,50) → r == 1.0、t1 == 0.3）
    ③ "DIN509F"  → 走 F 表（同区间 → r == 1.2、t1 == 0.3），必须与 ② 不同
    ④ 三档给出的安全系数必须两两不同（**没有变化就没有接线**）
    ⑤ 不传该字段 → 与 DIN509E 逐位相同（缺省值不改变老调用方行为）

变异自检（必须报红）：
    把 `set_undercut_standard` 换成空实现（= 回到"没接线"的旧状态）→ ②③④ 必须失败。
    判据要求「自检确实抓到了失败」，且**自检自身崩溃要与"门无判别力"分开报**
    （本项目踩过：except 把异常记成 caught=-1 而判据写 caught>0 → 排查方向完全反了）。
"""
import contextlib
import io
import json
import math
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for _p in (HERE, REPO, os.path.join(REPO, "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scenarios import request_body_from_snapshot          # noqa: E402
from fastapi.testclient import TestClient                 # noqa: E402
from app.main import app                                  # noqa: E402

# 几何刻意取 d_large ∈ [18,50)：该区间 DIN509E 与 DIN509F **不同**
#   E: r=1.0 / t1=0.3      F: r=1.2 / t1=0.3
# 其余（轴承位置/齿轮位置/总长）沿用既有工况夹具，只改轴段直径。
SEGMENTS = [
    {"length": 120.0, "diameter": 20, "inner": 0, "deff": 20, "Rz": 25},
    {"length": 78.0, "diameter": 40, "inner": 0, "deff": 40, "Rz": 25},
    {"length": 44.0, "diameter": 42, "inner": 0, "deff": 42, "Rz": 25},
    {"length": 57.57, "diameter": 49, "inner": 0, "deff": 49, "Rz": 25},
    {"length": 23.25, "diameter": 40, "inner": 0, "deff": 40, "Rz": 25},
]

E_R, E_T1 = 1.0, 0.3
F_R, F_T1 = 1.2, 0.3


def _base_body():
    body, _ = request_body_from_snapshot(
        os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))
    body = json.loads(json.dumps(body))
    body["shaft"]["segments"] = SEGMENTS
    body["gears"][0]["position"] = 216.0
    body["bearings"]["DE"]["position"] = 164.03
    body["bearings"]["NDE"]["position"] = 312.7
    body["notch"]["connections"] = [
        {"type": "parallel_key", "position": 140.0, "length": 40.0,
         "attached_to": "", "name": "键1"}]
    return body


def _post(client, body):
    """打一次 /api/calculate，吞掉计算层的 [DEBUG]/[INFO] 打印。"""
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=body)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def _undercuts(res):
    """按位置键取出退刀槽安全系数条目。"""
    return {k: v for k, v in res["safety_factors"].items() if k.startswith("undercut")}


def _num(x):
    """响应里的 SF 可能是 float('inf')；非数返回 None，避免 'inf' 字符串参与算术。"""
    if isinstance(x, str):
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _half_step(v):
    """(d_large - d_small)/2 = step/2；缺字段返回 None（不抛，交给断言报红）。"""
    a, b = _num(v.get("d_large")), _num(v.get("d_small"))
    if a is None or b is None:
        return None
    return (a - b) / 2.0


def run_checks(disable_wiring=False):
    """返回 (通过数, 失败列表)。disable_wiring=True 时把接线换成空实现（变异）。"""
    from notch.notch_and_concentration_calculator import NotchAndConcentrationCalculator

    original = NotchAndConcentrationCalculator.set_undercut_standard
    if disable_wiring:
        # 变异：退回"从未接线"的旧状态 —— 标准恒为 __init__ 的 DIN509E
        NotchAndConcentrationCalculator.set_undercut_standard = lambda self, name: None

    passed = 0
    failures = []
    try:
        client = TestClient(app)
        marks = {"-": "-", "DIN509E": "E", "DIN509F": "F"}
        got = {}
        for std, tag in marks.items():
            body = _base_body()
            body["notch"]["undercut_standard"] = std
            got[tag] = _undercuts(_post(client, body))

        # ⑤ 缺省（不传该字段）必须等于 DIN509E
        body = _base_body()
        body["notch"].pop("undercut_standard", None)
        got["OMIT"] = _undercuts(_post(client, body))

        def check(cond, label, detail=""):
            nonlocal passed
            if cond:
                passed += 1
            else:
                failures.append(f"{label} — {detail}")

        # 三档都要真的出退刀槽条目
        for tag in ("-", "E", "F", "OMIT"):
            check(len(got[tag]) >= 2, f"{tag} 档有退刀槽校核截面",
                  f"只拿到 {len(got[tag])} 条（本门几何应有 4 条）")

        # ① "-" → 不查表：r=0、t=step/2、α=1
        bad = [f"{k}: r={v.get('r')} t={v.get('t')} α={v.get('alpha_sigma_b')}"
               for k, v in got["-"].items()
               if _num(v.get("r")) != 0.0
               or _num(v.get("t")) != _half_step(v)
               or _num(v.get("alpha_sigma_b")) != 1.0]
        check(not bad, "① '-' → r=0、t=step/2、α=1（不查表）", "; ".join(bad[:3]))

        # ② DIN509E → E 表（本门几何落在 [18,50) 行）
        bad = [f"{k}: r={v.get('r')} t={v.get('t')}" for k, v in got["E"].items()
               if _num(v.get("r")) != E_R
               or _half_step(v) is None
               or _num(v.get("t")) != _half_step(v) + E_T1]
        check(not bad, f"② DIN509E → E 表 r={E_R} / t1={E_T1}", "; ".join(bad[:3]))

        # ③ DIN509F → F 表，且必须与 E 不同
        bad = [f"{k}: r={v.get('r')} t={v.get('t')}" for k, v in got["F"].items()
               if _num(v.get("r")) != F_R
               or _half_step(v) is None
               or _num(v.get("t")) != _half_step(v) + F_T1]
        check(not bad, f"③ DIN509F → F 表 r={F_R} / t1={F_T1}", "; ".join(bad[:3]))
        same_rt = [k for k in got["E"]
                   if k in got["F"] and _num(got["E"][k].get("r")) == _num(got["F"][k].get("r"))]
        check(not same_rt, "③ E/F 两表在本门几何下必须给出不同的 r", f"相同: {same_rt[:3]}")

        # ④ 三档的安全系数必须两两不同（本门几何下 E≠F，"-" 与二者都不同）
        def finite_map(entries):
            out = {}
            for k, v in entries.items():
                f = _num(v.get("SF"))
                if f is not None and not math.isinf(f):
                    out[k] = f
            return out

        fe, ff, fm = finite_map(got["E"]), finite_map(got["F"]), finite_map(got["-"])
        common = set(fe) & set(ff) & set(fm)
        check(bool(common), "④ 存在有限 SF 的公共截面可用于比较", f"有限值截面: {sorted(common)}")
        for a_name, a, b_name, b in (("'-'", fm, "E", fe), ("E", fe, "F", ff), ("'-'", fm, "F", ff)):
            diff = [k for k in (set(a) & set(b)) if a[k] != b[k]]
            check(bool(diff), f"④ {a_name} 与 {b_name} 的 SF 必须不同（有变化才有接线）",
                  f"公共截面 {len(set(a) & set(b))} 个，全部相同")

        # ⑤ 缺省 == DIN509E（逐位）
        same = all(
            _num(got["OMIT"][k].get("SF")) == _num(got["E"][k].get("SF"))
            and _num(got["OMIT"][k].get("r")) == _num(got["E"][k].get("r"))
            and _num(got["OMIT"][k].get("t")) == _num(got["E"][k].get("t"))
            for k in got["E"] if k in got["OMIT"]
        ) and set(got["OMIT"]) == set(got["E"])
        check(same, "⑤ 不传 undercut_standard → 与 DIN509E 逐位相同（缺省不改变老行为）", "")
    finally:
        NotchAndConcentrationCalculator.set_undercut_standard = original
    return passed, failures


def main():
    print("================ 门 27：退刀槽标准接线 ================")
    try:
        passed, failures = run_checks(disable_wiring=False)
    except Exception:                                     # noqa: BLE001
        # 诊断工具**自身**崩溃 ≠ 被测对象不合格 —— 分开报，并打印原文
        print("❌ 门自身异常（不是被测对象不合格）：")
        traceback.print_exc()
        return 2

    for f in failures:
        print(f"  ❌ {f}")
    print(f"门 27：{passed}/{passed + len(failures)} 条断言通过")

    # ---- 变异自检：把接线换成空实现，必须报红 ----
    print("\n======== 反向自检：把 set_undercut_standard 换成空实现（回到没接线）========")
    try:
        m_passed, m_failures = run_checks(disable_wiring=True)
        caught = len(m_failures)
        if caught:
            print(f"  ✅ 「接线被摘掉」被抓到（报红 {caught} 条）　例：{m_failures[0]}")
        else:
            print(f"  ❌ 摘掉接线后全部断言仍然通过（{m_passed} 条）→ 本门没有判别力")
    except Exception:                                     # noqa: BLE001
        print("  ❌ 自检**自身**崩溃（不等于门无判别力，请先修自检）：")
        traceback.print_exc()
        return 2

    if failures or not caught:
        print("\n❌ 门 27 失败")
        return 1
    print(f"\n🎉 门 27 通过（{passed}/{passed}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
