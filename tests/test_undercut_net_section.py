# -*- coding: utf-8 -*-
"""门 28 —— 退刀槽净截面口径（A / W / Wp 由槽底直径 d_notch = d_small - 2*t1 决定）

口径（2026-10-01 用户拍板）：退刀槽校核截面按**槽底**取净截面
    d_notch = d_small - 2 * t1        （等价于 d_large - 2*t，t = step/2 + t1）
A / W / Wp 三者一起缩放，与同族缺口（U/V/矩形：`d_net = d - 2t`）同约定。
改动前用的是**小端轴段直径** d_small（t、r 完全不进截面属性）。

本门断言：
    ① 响应里每个退刀槽：diameter == d_small - 2*t1（逐位）
    ② A == π/4·d_notch²、W == π/32·d_notch³、Wp == π/16·d_notch³（逐位）
    ③ DIN509E 下必须真的削细：d_notch < d_small（没有变化就没有接线）
    ④ "-" 档 t1=0 → d_notch == d_small（不查表 = 不削细，与 α=1 自洽）
    ⑤ **下降台阶必须取小端**：@299.57 是 79→70，旧实现按"取最近截面"命中**大端 79**
       （A=4901.67，比小端还大，既不守恒也没定义）→ 必须用小端 70 得 69.4
    ⑥ **应力计算实际用的就是净截面**：抓 `calculate_stresses` 产出的应力条目，
       其 diameter / bending_section_modulus 必须等于净截面值
       （只改报告值而不改应力 = 假修复，这条专治它）

变异自检（必须报红）：把 `ShaftCalculator.calculate_undercut_section_properties`
换成"忽略 t1、按 d_small 算"的实现（= 改动前的口径）→ ①②⑤⑥ 必须失败。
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

# 用户 2026-10-01 指定的预设几何：5 段 D60/D70/D72/D79/D70，总长 322.82。
# 第 4 个台阶 79→70 是**下降**台阶 —— 正是旧实现取错端（命中大端 79）的位置。
SEGMENTS = [
    {"length": 120.0, "diameter": 60, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 78.0, "diameter": 70, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 44.0, "diameter": 72, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 57.57, "diameter": 79, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 23.25, "diameter": 70, "inner": 0, "deff": 80, "Rz": 25},
]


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


def _num(x):
    if isinstance(x, str):
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _post(client, body):
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=body)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def _expect_net(v):
    """由响应条目推出期望的净直径与净截面属性。"""
    d_small, d_large, t = _num(v["d_small"]), _num(v["d_large"]), _num(v["t"])
    t1 = t - (d_large - d_small) / 2.0
    d_net = d_small - 2.0 * t1
    return d_net, math.pi / 4 * d_net ** 2, math.pi / 32 * d_net ** 3, math.pi / 16 * d_net ** 3


def run_checks(mutate=False):
    from calculators.shaft_calculator import ShaftCalculator
    import calculators.stress_calculator as _sc_mod

    SC = _sc_mod.StressCalculator
    orig_helper = ShaftCalculator.calculate_undercut_section_properties
    orig_calc = SC.calculate_stresses
    if mutate:
        # 变异：忽略 t1（= 改动前的口径：直接用 d_small）
        def _ignoring_t1(self, d_small, t1, inner=0.0):
            return orig_helper(self, d_small, 0.0, inner)
        ShaftCalculator.calculate_undercut_section_properties = _ignoring_t1

    passed, failures = 0, []
    captured_run = {}
    stress_by_std = {}
    try:
        # ⚠️ 探针位置：`_get_stress_at_position` 只回筛过的 11 个应力键（没有 diameter/W），
        # 必须拦 `calculate_stresses` 直接抓**完整应力条目**才验得到净截面。
        def _spy_calc(self, params):
            out = orig_calc(self, params)
            captured_run.clear()
            for _e in (getattr(self, "stress_results", None) or []):
                try:
                    captured_run[float(_e['position'])] = dict(_e)
                except (KeyError, TypeError, ValueError):
                    pass
            return out
        SC.calculate_stresses = _spy_calc

        client = TestClient(app)
        run = {}
        for std in ("DIN509E", "-"):
            b = _base_body()
            b["notch"]["undercut_standard"] = std
            run[std] = {k: v for k, v in _post(client, b)["safety_factors"].items()
                        if k.startswith("undercut")}
            stress_by_std[std] = dict(captured_run)

        def check(cond, label, detail=""):
            nonlocal passed
            if cond:
                passed += 1
            else:
                failures.append(f"{label} — {detail}")

        for std in ("DIN509E", "-"):
            check(len(run[std]) == 4, f"{std} 档拿到 4 个退刀槽校核截面",
                  f"实际 {len(run[std])}: {sorted(run[std])}")

        # ① ② ③ ④
        for std, entries in run.items():
            bad_d, bad_abc, bad_rel = [], [], []
            for k, v in entries.items():
                d_net, A_e, W_e, Wp_e = _expect_net(v)
                if _num(v.get("diameter")) != d_net:
                    bad_d.append(f"{k}: {v.get('diameter')} != {d_net}")
                if not (abs(_num(v.get("area")) - A_e) <= 1e-9 * A_e
                        and abs(_num(v.get("bending_section_modulus")) - W_e) <= 1e-9 * W_e
                        and abs(_num(v.get("torsion_section_modulus")) - Wp_e) <= 1e-9 * Wp_e):
                    bad_abc.append(k)
                if std == "DIN509E" and not _num(v.get("diameter")) < _num(v.get("d_small")):
                    bad_rel.append(k)
                if std == "-" and _num(v.get("diameter")) != _num(v.get("d_small")):
                    bad_rel.append(k)
            check(not bad_d, f"① {std}: diameter == d_small - 2*t1（逐位）", "; ".join(bad_d[:3]))
            check(not bad_abc, f"② {std}: A/W/Wp == π 系数 · d_notch^n（逐位）", "、".join(bad_abc[:3]))
            if std == "DIN509E":
                check(not bad_rel, "③ DIN509E: d_notch < d_small（真的削细了）", "、".join(bad_rel[:3]))
            else:
                check(not bad_rel, "④ '-': t1=0 → d_notch == d_small（不削细）", "、".join(bad_rel[:3]))

        # ⑤ 下降台阶（79→70 @299.57）必须取小端 70，不得命中大端 79
        down = {k: v for k, v in run["DIN509E"].items()
                if _num(v.get("d_small")) == 70.0 and _num(v.get("d_large")) == 79.0}
        check(bool(down), "⑤ 存在 79→70 的下降台阶退刀槽（本门几何应有 1 个）", f"找到 {sorted(down)}")
        for k, v in down.items():
            check(_num(v.get("diameter")) == 69.4,
                  f"⑤ {k}@299.57 取小端 70 → 净直径 69.4（旧实现命中大端 79）",
                  f"实际 diameter={v.get('diameter')}（=大端 {_num(v.get('d_large'))} 时说明取错端）")

        # ⑥ 应力计算实际用的就是净截面
        for std, entries in run.items():
            miss, wrong = [], []
            for k, v in entries.items():
                pos = float(_num(v.get("position")))
                ent = stress_by_std.get(std, {}).get(pos)
                if not ent:
                    miss.append(f"{k}@{pos}")
                    continue
                d_net, _, W_e, _ = _expect_net(v)
                _d, _w = _num(ent.get("diameter")), _num(ent.get("bending_section_modulus"))
                if _d is None or _w is None or abs(_d - d_net) > 1e-9 \
                        or abs(_w - W_e) > 1e-9 * max(W_e, 1e-9):
                    wrong.append(f"{k}@{pos}: 应力条目 diameter={_d} W={_w}（应 {d_net}/{W_e}）")
            check(not miss, f"⑥ {std}: 每个退刀槽位置都取到了应力条目", "缺: " + "、".join(miss[:3]))
            check(not wrong, f"⑥ {std}: 应力条目用的是净截面（不是只改报告值）", "; ".join(wrong[:3]))
    finally:
        ShaftCalculator.calculate_undercut_section_properties = orig_helper
        SC.calculate_stresses = orig_calc
    return passed, failures


def main():
    print("================ 门 28：退刀槽净截面口径 ================")
    try:
        passed, failures = run_checks(mutate=False)
    except Exception:                                     # noqa: BLE001
        print("❌ 门自身异常（不是被测对象不合格）：")
        traceback.print_exc()
        return 2
    for f in failures:
        print(f"  ❌ {f}")
    print(f"门 28：{passed}/{passed + len(failures)} 条断言通过")

    print("\n======== 反向自检：净截面换成『忽略 t1』（= 改动前口径），必须报红 ========")
    try:
        m_passed, m_failures = run_checks(mutate=True)
        caught = len(m_failures)
        if caught:
            print(f"  ✅ 「净截面被摘掉」被抓到（报红 {caught} 条）　例：{m_failures[0]}")
        else:
            print(f"  ❌ 摘掉净截面后全部断言仍然通过（{m_passed} 条）→ 本门没有判别力")
    except Exception:                                     # noqa: BLE001
        print("  ❌ 自检**自身**崩溃（不等于门无判别力，请先修自检）：")
        traceback.print_exc()
        return 2

    if failures or not caught:
        print("\n❌ 门 28 失败")
        return 1
    print(f"\n🎉 门 28 通过（{passed}/{passed}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
