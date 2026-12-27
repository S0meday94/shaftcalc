# tests/test_bearing_fulcrum_validation.py
"""P1-01 / SC-006：轴承压力中心 / 派生支点 / 物理安装空间 / 固定-浮动组合 —— 门 41

改动前：
  · 只校验"轴承中心在轴内" —— 轴承宽度 T 一半伸出轴外、压力中心偏移后支点跑到轴外、
    两支点被偏移推到反序，都照常算出结果；
  · 角接触球轴承的 `a_ball` 从未接线（`bearing_calculator` 一律读圆锥滚子的 `a`）；
  · 固定方式组合不在实现支持的 3 种之内时，轴向力静默落进 "默认情况" → Fa=0，仍 ok=true。

改动后：
  · `bearing_pressure_center_a()`（圆锥滚子 a / 角接触球 a_ball）与
    `bearing_fulcrum_offset()` 成为支点计算的单一来源；
  · `validate_bearing_geometry()`：宽度区间 [中心∓T/2]、派生支点在轴内、支点顺序 DE<NDE，
    违反 → 400 带字段；
  · 未建模的固定组合 → ERROR 诊断（partial），列出支持的 3 种组合；
  · `meta.bearings` 同时给出 中心 / 安装方式 / T / a / offset / 计算支点。
"""
import contextlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

from scenarios import request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

SNAP = os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def post(client, body):
    with contextlib.redirect_stdout(io.StringIO()):
        return client.post("/api/calculate", json=body)


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    def fields(j):
        return [e.get("field") for e in (j.get("errors") or [])]

    def msgs(j):
        return " ".join(e.get("message", "") for e in (j.get("errors") or []))

    def meta_bearings(j, side):
        for b in ((j.get("meta") or {}).get("bearings") or []):
            if b.get("side") == side:
                return b
        return {}

    # ================================================================
    # 1. 基准：中心 vs 计算支点两个位置都展示，且支点与结果量一致
    # ================================================================
    r = post(client, body())
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is True, "S1 基准 200/ok", r.status_code)
    de = meta_bearings(j, "DE")
    nde = meta_bearings(j, "NDE")
    res = j.get("results") or {}
    ok(de.get("center") == 164.03 and abs(de.get("offset", 0) - 11.875) < 1e-12,
       "DE：中心 164.03、偏移 a−T/2 = 11.875（T=26.25, a=25）", de)
    ok(abs(de.get("fulcrum", 0) - 175.905) < 1e-9 and abs(res.get("o_DE_bearing_force", 0) - 175.905) < 1e-9,
       "DE 支点 175.905 == results.o_DE_bearing_force", (de.get("fulcrum"), res.get("o_DE_bearing_force")))
    ok(nde.get("center") == 312.7 and abs(nde.get("offset", 0) + 11.875) < 1e-12,
       "NDE：中心 312.7、偏移 −11.875（正装向跨内偏）", nde)
    ok(abs(nde.get("fulcrum", 0) - 300.825) < 1e-9 and abs(res.get("o_NDE_bearing_force", 0) - 300.825) < 1e-9,
       "NDE 支点 300.825 == results.o_NDE_bearing_force", (nde.get("fulcrum"), res.get("o_NDE_bearing_force")))
    ok(de.get("a") == 25.0 and de.get("T") == 26.25 and de.get("group") == "圆锥滚子轴承",
       "meta.bearings 带 a / T / group 明细", de)

    # ================================================================
    # 2. 安装方式（正装 / 反装）→ 支点偏移变号、结果随之变化
    # ================================================================
    b = body(); b["bearings"]["DE"]["mounting"] = "反装"; b["bearings"]["NDE"]["mounting"] = "反装"
    r2 = post(client, b)
    j2 = r2.json()
    ok(r2.status_code == 200 and j2.get("ok") is True, "双反装 200/ok", r2.status_code)
    de2 = meta_bearings(j2, "DE"); nde2 = meta_bearings(j2, "NDE")
    ok(abs(de2.get("offset", 0) + 11.875) < 1e-12 and abs(nde2.get("offset", 0) - 11.875) < 1e-12,
       "反装：DE 偏移 −11.875、NDE 偏移 +11.875（与正装反号）", (de2.get("offset"), nde2.get("offset")))
    ok(abs((j2.get("results") or {}).get("o_DE_bearing_force", 0) - 152.155) < 1e-9,
       "反装后 DE 支点 152.155", (j2.get("results") or {}).get("o_DE_bearing_force"))
    ok((j2.get("results") or {}).get("Fr_DE_bearing") != res.get("Fr_DE_bearing"),
       "安装方式改变 → 支反力变化（支点确实参与力学）",
       ((j2.get("results") or {}).get("Fr_DE_bearing"), res.get("Fr_DE_bearing")))

    # ================================================================
    # 3. 角接触球轴承：压力中心距必须用 a_ball（改动前 a_ball 从未接线）
    # ================================================================
    b = body()
    b["bearings"]["DE"]["group"] = "角接触球轴承"; b["bearings"]["NDE"]["group"] = "角接触球轴承"
    b["bearings"]["DE"]["a"] = 25.0; b["bearings"]["DE"]["a_ball"] = 30.0
    b["bearings"]["NDE"]["a"] = 25.0; b["bearings"]["NDE"]["a_ball"] = 30.0
    r3 = post(client, b)
    j3 = r3.json()
    ok(r3.status_code == 200 and j3.get("ok") is True, "角接触球轴承 200/ok", r3.status_code)
    de3 = meta_bearings(j3, "DE")
    ok(de3.get("a") == 30.0 and abs(de3.get("offset", 0) - 16.875) < 1e-12,
       "角接触球轴承用 a_ball=30 → 偏移 16.875（不是圆锥滚子的 a=25）", de3)
    ok(abs(de3.get("fulcrum", 0) - 180.905) < 1e-9,
       "角接触球轴承 DE 支点 180.905", de3.get("fulcrum"))
    # 单独改 a（圆锥滚子的）不应影响角接触球支点
    b4 = json.loads(json.dumps(b)); b4["bearings"]["DE"]["a"] = 40.0
    r4 = post(client, b4)
    ok(abs(meta_bearings(r4.json(), "DE").get("fulcrum", 0) - 180.905) < 1e-9,
       "角接触球轴承支点不随圆锥滚子 a 变化", meta_bearings(r4.json(), "DE").get("fulcrum"))
    # 只改 a_ball → 支点跟着变
    b5 = json.loads(json.dumps(b)); b5["bearings"]["DE"]["a_ball"] = 35.0
    r5 = post(client, b5)
    ok(abs(meta_bearings(r5.json(), "DE").get("fulcrum", 0) - 185.905) < 1e-9,
       "a_ball 35 → 支点 185.905", meta_bearings(r5.json(), "DE").get("fulcrum"))

    # ================================================================
    # 4. 轴承物理宽度安装空间 → WARNING（不阻断；金标 S0 本身 NDE 外缘探出 3.0 mm）
    # ================================================================
    b = body(); b["bearings"]["DE"]["position"] = 5.0
    r = post(client, b)
    jj = r.json()
    ok(r.status_code == 200 and jj.get("ok") is True,
       "DE 中心 5（宽度区间 [-8.125,18.125] 探出轴端）不硬拒 → 200", r.status_code)
    sp = next((d for d in (jj.get("diagnostics") or [])
               if d.get("code") == "BEARING_SPACE_OVERHANG"), {})
    ok(sp.get("severity") == "WARNING" and sp.get("stage") == "bearing_support"
       and sp.get("field") == "bearings.DE.T",
       "宽轴承探出轴端 → WARNING 诊断 BEARING_SPACE_OVERHANG（field=bearings.DE.T）", sp)
    ok("安装区间" in (sp.get("message") or "") and "探出轴端" in (sp.get("message") or ""),
       "安装空间提示给出 [中心∓T/2] 区间与探出量", (sp.get("message") or "")[:140])
    ok(any("安装空间" in w for w in (jj.get("warnings") or [])),
       "warning 文本同步给出【安装空间】", (jj.get("warnings") or [])[:2])

    # 金标 S0（用户 2026-10-01 定的示例）：总长 322.82、NDE 中心 312.7、T 26.25
    # → 外缘 325.825 探出 3.005 mm：必须仍是 complete + 该 WARNING
    s0, _ = request_body_from_snapshot(os.path.join("snap", "S0_default_shaft_key__golden.json"))
    rs0 = post(client, s0)
    js0 = rs0.json()
    ok(rs0.status_code == 200 and js0.get("ok") is True
       and js0.get("calculation_status") == "complete",
       "S0 金标仍 complete（宽度探出不阻断）", (rs0.status_code, js0.get("calculation_status")))
    sp0 = [d for d in (js0.get("diagnostics") or []) if d.get("code") == "BEARING_SPACE_OVERHANG"]
    ok(len(sp0) == 1 and sp0[0].get("field") == "bearings.NDE.T" and "325.82" in sp0[0].get("message", ""),
       "S0：NDE 外缘 325.82 探出轴端 3.00 mm 被报出", sp0)

    # 5. 派生支点出轴 → 400 bearings.{side}.a / a_ball
    # ================================================================
    b = body(); b["bearings"]["DE"]["position"] = 395.0; b["bearings"]["DE"]["T"] = 0.1
    r = post(client, b)
    jj = r.json()
    ok(r.status_code == 400 and "bearings.DE.a" in fields(jj),
       "DE 中心 395 + 偏移 24.95 → 支点 419.95 出轴 → 400 bearings.DE.a", (r.status_code, fields(jj)))
    ok("计算支点" in msgs(jj) and "超出轴范围" in msgs(jj),
       "支点越界文案说明计算支点与偏移", msgs(jj)[:140])

    b = body()
    b["bearings"]["DE"]["group"] = "角接触球轴承"; b["bearings"]["DE"]["a_ball"] = 200.0
    b["bearings"]["DE"]["position"] = 350.0
    r = post(client, b)
    jj = r.json()
    ok(r.status_code == 400 and "bearings.DE.a_ball" in fields(jj),
       "角接触球 a_ball=200 → 支点出轴 → 400 bearings.DE.a_ball", (r.status_code, fields(jj)))

    # ================================================================
    # 6. 支点顺序反序（中心合法、偏移把 DE 推到 NDE 之后）→ 400
    # ================================================================
    b = body()
    b["bearings"]["DE"]["position"] = 200.0; b["bearings"]["NDE"]["position"] = 205.0
    r = post(client, b)
    jj = r.json()
    ok(r.status_code == 400 and "bearings.NDE.position" in fields(jj),
       "DE 200 / NDE 205 正装 → 支点 211.875 > 193.125 反序 → 400", (r.status_code, fields(jj)))
    ok("支点反序" in msgs(jj), "支点反序文案点名", msgs(jj)[:120])

    # ================================================================
    # 7. 固定-浮动组合：未建模组合必须报 ERROR（不再静默 Fa=0）
    # ================================================================
    for combo, supported in ((("单侧固定", "单侧固定"), True),
                             (("双侧固定", "浮动"), True),
                             (("浮动", "双侧固定"), True),
                             (("浮动", "单侧固定"), False),
                             (("双侧固定", "双侧固定"), False),
                             (("单侧固定", "浮动"), False)):
        b = body()
        b["bearings"]["DE"]["mounting_style"] = combo[0]
        b["bearings"]["NDE"]["mounting_style"] = combo[1]
        r = post(client, b)
        jj = r.json()
        codes = [d.get("code") for d in (jj.get("diagnostics") or [])]
        if supported:
            ok(r.status_code == 200 and jj.get("calculation_status") == "complete"
               and "BEARING_FIXING_COMBO_UNSUPPORTED" not in codes,
               f"支持组合 {combo} → complete", (r.status_code, jj.get("calculation_status"), codes[-3:]))
        else:
            ok(r.status_code == 200 and jj.get("ok") is False
               and jj.get("calculation_status") == "partial"
               and "BEARING_FIXING_COMBO_UNSUPPORTED" in codes,
               f"未建模组合 {combo} → partial + BEARING_FIXING_COMBO_UNSUPPORTED",
               (r.status_code, jj.get("calculation_status"), codes[-4:]))
            ent = next((x for x in (jj.get("diagnostics") or [])
                        if x.get("code") == "BEARING_FIXING_COMBO_UNSUPPORTED"), {})
            ok(ent.get("severity") == "ERROR" and ent.get("stage") == "bearing_support"
               and "轴向力" in (ent.get("message") or ""),
               f"{combo} 诊断说明轴向力按 Fa=0（不可信）", ent)
            ok(any("BEARING_FIXING_COMBO" not in w and "固定方式组合" in w
                   for w in (jj.get("warnings") or [])),
               f"{combo} warning 文本同步给出", (jj.get("warnings") or [])[:2])

    # ================================================================
    # 8. 支持的固定组合下轴向力平衡诊断仍通过（不会被 balance 检查误伤）
    # ================================================================
    b = body()
    b["bearings"]["DE"]["mounting_style"] = "双侧固定"; b["bearings"]["NDE"]["mounting_style"] = "浮动"
    jj = post(client, b).json()
    eq = (jj.get("meta") or {}).get("equilibrium") or {}
    ok(eq.get("EQUILIBRIUM_AXIAL", {}).get("ok") is True,
       "(双侧固定,浮动) 轴向力平衡诊断通过", eq.get("EQUILIBRIUM_AXIAL"))

    print(f"\n[轴承压力中心/支点/固定组合] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
