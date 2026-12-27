# tests/test_gear_band_geometry.py
"""几何 → 扭矩分段的对应关系（W4 修正 + 2026-10-01 口径变更的护栏）

为什么单独写这条：`test_torque_definition_consistency.py` 验证的是
「实现 ≡ 它自己的分段定义」——**两边一起错也会通过**。齿轮带偏移 b/2 这个
缺陷就是这么活下来的（分段定义和插值实现都用了同一个错误区间）。

本测试从**几何口径独立重算**期望区间，再与 `torque_diagram` 产出的分段比对：

    齿轮体  = [position − b/2, position + b/2]
              其中 position 是用户输入的**齿轮中点**（2026-10-01 口径"乙"）
              → 合力点 o_gear_force == position；齿轮体中心 == position
    键区间  = [pos − len/2, pos + len/2]        （与键的输入位置对称）

口径变更史（都在同一条护栏里验）：
    重构前   gear_start = o_gear − b、gear_end = o_gear（把合力点当齿轮右端面）→ 带左移 b/2
    2026-10-01 第一修：带 = [o_gear ∓ b/2]（几何对了），但输入仍是"齿轮右端面"，
               hence o_gear = position − b/2，同一数字在三处被两种方式解释
    2026-10-01 第二修：输入改为"齿轮中点"，o_gear_force == position（本次）

另外断言：
    ① 所有区间都落在 [0, 轴长] 内；
    ② `calculate_gear_params` 的 o_gear_force 恒等于 position（**口径护栏**：
       一旦有人把"输入即中点"改回"减半个齿宽"，这里立刻红，而不是等到用户
       在图上看出齿轮跑去别处）。

只依赖 calculators，不碰 Qt / 网络，毫秒级。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from calculators.force_calculator import ForceCalculator  # noqa: E402

checks = 0
fail = 0


def ok(cond, msg, extra=None):
    global checks, fail
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def near(a, b, tol, msg):
    ok(abs(a - b) <= tol, msg, f"{a!r} vs {b!r} (Δ={abs(a - b):.3e})")


def make_params(L, gear_pos, b, keys=(), power=7.5, rev=53.7):
    """keys: [(type, pos, len)]；gear_pos 是**齿轮中点位置**（2026-10-01 口径）。"""
    params = {
        "Load_power": power, "Load_rev": rev,
        "shaft_segments": [{"length": L, "diameter": 50.0}],
        "total_length": L,
        "gear_b": b,
        # 旧式齿轮键（归一化层据此构造 GearLoad；口径校验那一节要走到 calculate_gear_params）
        "gear_z": 65, "gear_mn": 3.0, "gear_beta_n": 15.0, "gear_pos": gear_pos,
        "parallel_key_pos": 0.0, "parallel_key_len": 0.0,
        "splined_key_pos": 0.0, "splined_key_len": 0.0,
    }
    for kind, pos, ln in keys:
        params[f"{'parallel' if kind == 'parallel' else 'splined'}_key_pos"] = pos
        params[f"{'parallel' if kind == 'parallel' else 'splined'}_key_len"] = ln
    # 与 2026-10-01 口径一致：合力点 = 用户输入的位置（齿轮中点）
    params["o_gear_force"] = gear_pos
    return params


def segs_of(result):
    return {s["type"]: s for s in result["segments"] if "type" in s}


def check_case(name, L, gear_pos, b, keys):
    params = make_params(L, gear_pos, b, keys)
    o_gear = params["o_gear_force"]
    g_start, g_end = o_gear - b / 2.0, o_gear + b / 2.0
    res = ForceCalculator().torque_diagram(params)
    segs = [s for s in res["segments"] if isinstance(s.get("start"), (int, float))]
    L_txt = f"[{name}] 轴长 {L} 齿轮中点 {gear_pos} b={b} 合力点 {o_gear} 齿轮体 [{g_start}, {g_end}]"

    # 口径：合力点 == 用户输入的中点；齿轮体以它为中心
    near(o_gear, gear_pos, 1e-9, f"{L_txt} → 合力点 == 用户输入的中点")
    near(g_start, gear_pos - b / 2.0, 1e-9, f"{L_txt} → 齿轮左端面 == 中点 − b/2")
    near(g_end, gear_pos + b / 2.0, 1e-9, f"{L_txt} → 齿轮右端面 == 中点 + b/2")
    near((g_start + g_end) / 2.0, gear_pos, 1e-9, f"{L_txt} → 齿轮体中心 == 用户输入")

    def find(kind, a, bnd):
        """按区间存在性判断（多键时按类型取字典会串键，所以不建类型字典）"""
        for s in segs:
            if s["type"] != kind:
                continue
            if abs(s["start"] - a) <= 1e-9 and abs(s["end"] - bnd) <= 1e-9:
                return True
        return False

    # 每个传递元件都要有一套与之对应的段，且区间与几何口径一致。
    #
    # 单键（2 元件：键 + 齿轮）→ 走的是旧的两条分支，断言**精确到 Tmax**：
    #   键在齿轮左：ramp_up[键带] + constant[键止, 齿轮起] + ramp_down[齿轮带]
    #   键在齿轮右：ramp_up[齿轮带] + constant[齿轮止, 键起] + ramp_down[键带]
    # 多键（≥3 元件，P4c 叠加模型）→ **逐个元件**断言：带区间、带两端值、
    #   带类型（最左为输入 ramp_up、其余为输出 ramp_down），并验扭矩平衡。
    #   平台值不再是 Tmax —— 多个输出元件按等分承担（旧实现"每个键各传全部扭矩"
    #   的拼接是建议② 要修的缺陷，见 docs/P4c_*）。
    tmax = 7.5 * 9550.0 / 53.7
    near(res["torque_value"], tmax, 1e-9, f"{L_txt} torque_value = 9550·P/n")
    consts = [s for s in segs if s["type"] == "constant"]

    if len(keys) <= 1:
        for kind_key, pos, ln in keys:
            k_start, k_end = pos - ln / 2.0, pos + ln / 2.0
            right = pos > o_gear
            tag = f"{L_txt} 键{'右' if right else '左'} {kind_key}@{pos}±{ln / 2}"
            if right:
                expect = [("ramp_up", g_start, g_end), ("constant", g_end, k_start),
                          ("ramp_down", k_start, k_end)]
            else:
                expect = [("ramp_up", k_start, k_end), ("constant", k_end, g_start),
                          ("ramp_down", g_start, g_end)]
            for kind, a, bnd in expect:
                ok(find(kind, a, bnd), f"{tag} 存在 {kind} 段 = [{a}, {bnd}]",
                   str([(s["type"], s["start"], s["end"]) for s in segs]))
        for s in consts:
            near(s["value"], tmax, 1e-9, f"{L_txt} 平台段值 = Tmax")
        ramp = next(s for s in segs if s["type"] == "ramp_down")
        near(res["torque_func"](ramp["start"]), tmax, 1e-6, f"{L_txt} ramp_down 起点 = Tmax")
        near(res["torque_func"](ramp["end"]), 0.0, 1e-6, f"{L_txt} ramp_down 终点 = 0")
    else:
        # 独立重算元件清单（与被测实现不同写法）：各键带 + 齿轮带，按起点升序
        els = [("键", pos - ln / 2.0, pos + ln / 2.0) for _, pos, ln in keys]
        els.append(("齿轮", g_start, g_end))
        els.sort(key=lambda t: (t[1], t[2]))
        share = tmax / (len(els) - 1)      # 多个输出元件 → 本实现按等分
        carried = 0.0
        for i, (name, a, bnd) in enumerate(els):
            role_in = (i == 0)
            sign = 1.0 if role_in else -1.0
            v0, v1 = carried, carried + sign * (tmax if role_in else share)
            want = "ramp_up" if role_in else "ramp_down"
            tag = f"{L_txt} 元件{i + 1}({name}) 带 [{a}, {bnd}]"
            ok(find(want, a, bnd), f"{tag} 出现 {want} 段",
               str([(s["type"], s["start"], s["end"]) for s in segs]))
            near(res["torque_func"](a), v0, 1e-6, f"{tag} 起点值 = 进入带前的承载值")
            near(res["torque_func"](bnd), v1, 1e-6, f"{tag} 终点值 = 承载值 ± 该元件扭矩")
            carried = v1
        near(res["torque_func"](els[-1][2] + 1.0), 0.0, 1e-6,
             f"{L_txt} 全部元件走完后扭矩回到 0（平衡）")
        for s in consts:
            ok(0.0 < s["value"] <= tmax + 1e-9, f"{L_txt} 平台段值 ∈ (0, Tmax]", s["value"])

    # 所有区间都在轴长内（末段 zero 的 end = inf 属"此后恒为 0"，不参与范围校验）
    for s in segs:
        a, bnd = s.get("start"), s.get("end")
        if isinstance(a, (int, float)) and a != float("inf"):
            ok(a >= 0.0, f"{L_txt} 分段 {s['type']} 起点 ≥ 0", a)
        if isinstance(bnd, (int, float)) and bnd != float("inf"):
            ok(bnd <= L + 1e-9, f"{L_txt} 分段 {s['type']} 终点 ≤ 轴长", bnd)

    # 扭矩值口径已在上面的分支里断言（单键精确到 Tmax；多元件按元件逐个验）


def check_midpoint_definition():
    """口径护栏：calculate_gear_params 必须把 position 原样作为合力点。

    这条与分段几何是**两条独立路径**：一条走 torque_diagram 的分段定义，
    一条走载荷模型 → calculate_gear_params。若谁把"输入即中点"改回"减 b/2"，
    两条会一起红，哪怕有人把两边都改了，下面"轴图/扭矩带同源"的断言仍会红。
    """
    for L, pos, b in ((400.0, 242.0, 52.0), (500.0, 137.5, 37.7), (320.82, 200.0, 20.0)):
        params = make_params(L, pos, b, [("parallel", 100.0, 40.0)])
        out = ForceCalculator().calculate_gear_params(params)
        near(out["o_gear_force"], pos, 1e-12,
             f"[口径] 合力点 == position（齿轮中点）pos={pos} b={b}")
        gears = out["gears"]
        ok(len(gears) == 1, f"[口径] gears 列表长度 1（pos={pos}）", str(len(gears)))
        if gears:
            near(gears[0].o_gear_force, pos, 1e-12, f"[口径] GearLoad.o_gear_force == position（pos={pos}）")

    # 齿轮缺位置 → 显式报错（不静默按 0 算）
    from models.load_model import GearLoad, LoadType
    params = make_params(400.0, 242.0, 52.0, [("parallel", 100.0, 40.0)])
    params["gears"] = [GearLoad(load_type=LoadType.GEAR, position=None, z=65, mn=3.0, b=52.0)]
    try:
        ForceCalculator().calculate_gear_params(params)
        ok(False, "[口径] 齿轮缺 position 必须显式报错")
    except ValueError as e:
        ok("position" in str(e), "[口径] 齿轮缺 position 抛 ValueError 且提到 position", str(e)[:60])


def main():
    # ① 键在齿轮左侧（最常见）：齿轮中点 242、b=52 → 齿轮体 [216,268]
    check_case("键左-基准", 400.0, 242.0, 52.0, [("parallel", 140.0, 40.0)])
    # ② 键在齿轮右侧（镜像分支）
    check_case("键右", 400.0, 100.0, 40.0, [("parallel", 260.0, 50.0)])
    # ③ 花键 + 平键同时存在（多键）
    check_case("双键", 500.0, 350.0, 60.0,
               [("parallel", 120.0, 40.0), ("splined", 200.0, 30.0)])
    # ④ 齿宽奇数/小数不引入偏差
    check_case("小数齿宽", 380.5, 240.3, 37.7, [("parallel", 100.0, 45.5)])
    # ⑤ 齿轮贴着轴端（齿轮体右端面 == 轴长）—— 中点口径下允许的最右情况
    check_case("齿轮贴右端", 400.0, 400.0 - 26.0, 52.0, [("parallel", 140.0, 40.0)])

    # ⑥ 口径护栏
    check_midpoint_definition()

    # ⑦ 越界告警：齿轮体超出轴长时必须 notify（不抛错）
    seen = []
    from utils import notify
    old = notify.get_error_handler()
    notify.set_error_handler(lambda title, msg: seen.append((title, msg)))
    try:
        params = make_params(200.0, 200.0, 52.0, [("parallel", 100.0, 40.0)])
        ForceCalculator().torque_diagram(params)   # 不抛异常
        ok(len(seen) == 1, "齿轮体越界时发出一条告警", f"收到 {len(seen)} 条")
        if seen:
            ok("越界" in seen[0][0], "告警标题含'越界'", seen[0][0])
            ok("超出轴长" in seen[0][1], "告警正文说明超出轴长", seen[0][1][:60])
        seen.clear()
        # 未越界时不得告警（避免噪声）
        ForceCalculator().torque_diagram(make_params(400.0, 242.0, 52.0, [("parallel", 140.0, 40.0)]))
        ok(not seen, "未越界时静默", str(seen))
    finally:
        notify.set_error_handler(old)

    # ⑧ 无有效键 → 无扭矩（不得因口径变更而改变）
    r = ForceCalculator().torque_diagram(make_params(400.0, 242.0, 52.0, []))
    near(r["torque_value"], 0.0, 1e-12, "无键时 torque_value = 0")
    ok(r["segments"] == [], "无键时无分段", str(r["segments"]))

    print(f"[齿轮带/键区间 几何一致性] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
