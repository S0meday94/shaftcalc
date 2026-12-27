# tests/test_p4_connections.py
"""P4b 护栏：连接元件（notch 来源）与载荷元件**按目的分家**

两条架构纪律（用户拍板）：
  门 A · **连接不许碰力学**：加/改连接元件 → 弯矩/支反力/轴向力**逐位不变**
        （扭矩键带目前由"第一条连接"驱动，属建议②/P4c，故本门排除 torque_* 与 valid_keys）
  门 B · **载荷不许碰缺口**：加一个齿轮 → `safety_factors` 的**位置清单不得增删**

以及用户明确的口径：**只有用户声明了的连接才校核** ——
  - `connections` 给了空列表 → 不产生任何连接类校核截面（**绝不默认平键**）
  - 齿轮存在、但没有声明连接 → 齿轮位置**没有**校核截面
  - 声明一条 → 位置键与旧单键**同名**（drop-in 兼容）；声明两条 → 两组起止截面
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
# 力学量：连接元件**不得**影响这些（扭矩/键带除外 —— P4c）
MECH_PREFIXES = ("Fr_", "FrM_", "Mxy_", "Mxz_", "Fa_", "Fs_", "gear_force", "M_gear_moment")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def run(connections="ABSENT", extra_gear_pos=None, gear_pos=None):
        b = json.loads(json.dumps(base))
        if gear_pos is not None:
            b["gears"][0]["position"] = gear_pos
        if extra_gear_pos is not None:
            g2 = dict(b["gears"][0])
            g2["name"] = "齿轮2"
            g2["position"] = extra_gear_pos
            b["gears"] = b["gears"] + [g2]
        if connections != "ABSENT":
            b["notch"]["connections"] = connections
        with contextlib.redirect_stdout(io.StringIO()):
            r = client.post("/api/calculate", json=b)
        assert r.status_code == 200, r.text[:300]
        return r.json()

    K1 = {"type": "parallel_key", "position": 242.0, "length": 52.0, "name": "齿轮1座"}
    # K2 放在 **DE 侧外伸段**（与 S1 那把真键同位）。原来的 260/52 会让第二个键的
    # 带 [234,286] 与齿轮带 [216,268] **部分重叠** —— 键比齿轮毂还突出，是几何上
    # 不可能的输入；P4c 的扭矩模型对这种输入只能给出无物理意义的曲线，"两条连接
    # 互不干扰"这条断言也就无从谈起。挪到不重叠的位置，测的才是它要测的东西。
    K2 = {"type": "parallel_key", "position": 100.0, "length": 40.0, "name": "输入键"}

    def mech(payload):
        out = {}
        for k, v in payload["results"].items():
            if any(k.startswith(p) for p in MECH_PREFIXES):
                out[k] = v
        return out

    # ---------- 门 A：连接不许碰力学 ----------
    ref = run()                                  # 旧请求（无 connections）
    ref_mech = mech(ref)

    def bend_common(a, b):
        """在**两边共有的采样位置**上逐位比较弯矩曲线，返回 (位置数, 首个不同)。

        为什么不是直接比 JSON：扭矩分段边界同时充当弯矩曲线的降采样锚点
        （`diagrams._anchor_points` 会收 `params['segments']`），所以"多声明一把键"
        会让曲线**多一个采样点**、锚点回填还会带来末位 ULP 差 —— 那是采样网格变化，
        不是力学变化。实测：同一工况下 `compute_bending_curves` 的密集曲线与
        `fr_table` **逐位相同**（真正的逐位保证在门 20 里直接比密集曲线；
        `mech()` 那一条则逐位守着全部力学标量）。
        这里在共有 x 上按 1e-12 相对容差比 —— 真实力学变化远大于这个量级。
        """
        ia, ib = {}, {}
        for i, x in enumerate(a["x"]):
            ia.setdefault(x, []).append(i)
        for j, x in enumerate(b["x"]):
            ib.setdefault(x, []).append(j)
        common = sorted(set(ia) & set(ib))
        worst = 0.0
        for x in common:
            for i, j in zip(ia[x], ib[x]):
                for k in (k for k in a if k.startswith("y_")):
                    va, vb = a[k][i], b.get(k, [None] * len(b["x"]))[j]
                    if va == vb:
                        continue
                    scale = max(abs(va), abs(vb), 1e-12)
                    if abs(va - vb) / scale > 1e-12:
                        return len(common), (x, k, va, vb)
                    worst = max(worst, abs(va - vb) / scale)
        return len(common), None

    ref_bend = ref["diagrams"]["bending"]
    for label, conns in (("空列表", []),
                         ("一条平键@242", [K1]),
                         ("两条平键@242+260", [K1, K2]),
                         ("一条平键@100（远离齿轮）", [{"type": "parallel_key", "position": 100.0,
                                                    "length": 40.0, "name": "键X"}]),
                         ("一条花键", [{"type": "splined", "position": 242.0, "length": 52.0,
                                    "name": "花键座", "dBK": 42.0, "z": 18, "b": 6.0}])):
        p = run(connections=conns)
        got_mech = mech(p)
        diff = [k for k in set(ref_mech) | set(got_mech)
                if ref_mech.get(k) != got_mech.get(k)]
        ok(not diff, f"门A 连接[{label}] 不改变力学量（弯矩/支反力/轴向力）", f"变了 {diff[:6]}")
        ncom, bad = bend_common(ref_bend, p["diagrams"]["bending"])
        ok(bad is None, f"门A 连接[{label}] 弯矩曲线在 {ncom} 个共有采样位上逐位不变", bad)

    # ---------- 门 B：载荷不许碰缺口 ----------
    one = run(connections=[K1])
    two = run(connections=[K1], extra_gear_pos=260.0)
    sf1 = set(one["safety_factors"])
    sf2 = set(two["safety_factors"])
    ok(sf1 == sf2, "门B 加一个齿轮不改变 safety_factors 位置清单", f"新增 {sorted(sf2 - sf1)} 缺失 {sorted(sf1 - sf2)}")
    # 齿轮位置不得凭空变成校核截面
    ok(not any(k.startswith("gear") for k in sf1), "门B 齿轮不出校核截面（无自动平键）", sorted(sf1))
    ok("242.0" not in {str(v.get("position")) for v in one["safety_factors"].values()},
       "门B 齿轮中点 242 不在校核位置里（未声明连接时）")

    # ---------- 只有声明才校核 ----------
    empty = run(connections=[])
    key_empty = [k for k in empty["safety_factors"] if "key" in k]
    ok(not key_empty, "声明空列表 → 不产生任何键校核截面（绝不默认平键）", key_empty)
    ok(empty["results"].get("torque_value") == 0.0, "声明空列表 → 无键传递扭矩（扭矩=0）")
    legacy = run()   # 旧请求仍有那把键
    ok(len([k for k in legacy["safety_factors"] if "key" in k]) == 2,
       "旧请求（无 connections）仍按旧字段出 2 个键截面")

    # ---------- 多连接：逐条出截面、位置=中心∓长/2 ----------
    two_keys = run(connections=[K1, K2])
    keys = {k: v for k, v in two_keys["safety_factors"].items() if "key" in k}
    ok(set(keys) == {"parallel_key_平键起始_1", "parallel_key_平键结束_2",
                     "parallel_key2_平键起始_1", "parallel_key2_平键结束_2"},
       "两条平键 → 4 个校核截面（第 1 条沿用旧键名）", sorted(keys))
    pos = {k: v.get("position") for k, v in keys.items()}
    ok(pos.get("parallel_key_平键起始_1") == 242.0 - 52.0 / 2
       and pos.get("parallel_key_平键结束_2") == 242.0 + 52.0 / 2,
       "第 1 条截面位置 = 中心 ∓ 键长/2", pos)
    ok(pos.get("parallel_key2_平键起始_1") == 100.0 - 40.0 / 2
       and pos.get("parallel_key2_平键结束_2") == 100.0 + 40.0 / 2,
       "第 2 条截面位置 = 中心 ∓ 键长/2", pos)
    # 与单条工况对比：第 1 条的 SF 应逐位相同（各条独立计算）
    one_keys = {k: v for k, v in one["safety_factors"].items() if "key" in k}
    same = all(one_keys[k]["SF"] == keys[k]["SF"] for k in one_keys)
    ok(same, "同一条连接在单条/多条工况下 SF 逐位相同（互不干扰）")

    # ---------- 过盈配合：登记但不出截面 + 告警 ----------
    inter = run(connections=[K1, {"type": "interference", "position": 300.0, "name": "联轴器"}])
    ok(len([k for k in inter["safety_factors"] if "key" in k]) == 2,
       "过盈配合不产生校核截面（只登记）")
    warn = " ".join(inter.get("warnings") or [])
    ok("过盈" in warn, "过盈配合有显式告警", warn[:120])
    ok(warn.count("过盈配合暂不支持") <= 1, "过盈告警不重复（apply_notch_settings 会被调用两次）",
       warn[:200])

    print(f"\n[P4b 连接元件] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
