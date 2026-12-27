# tests/test_p2_multi_load.py
"""
建议① P2 验收后半句："内部已支持多载荷"。

做法：不碰 UI，直接调计算器，验证**线性叠加**——
    双齿轮支反力 == 两个单齿轮工况支反力之和
    双外载支反力 == 两个单外载工况支反力之和
（这正是《建议1》§8 里写在 P3 的验收标准，但内部能力在 P2 就应具备。）

说明：逐位相等只在"单载荷 vs 重构前"要求（由 run_regression.sh 保证）；
两个工况相加的顺序不同，浮点尾数可能差 1~2 ulp，故这里用相对误差判据。

运行: python tests/test_p2_multi_load.py
"""
import os
import sys
import math

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from models.load_model import LoadType, GearLoad, PointLoad, normalize_loads  # noqa: E402
from calculators.bending_calculator import calculate_forces_and_moments      # noqa: E402
from calculators.axial_force_calculator import AxialForceCalculator          # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'✅' if cond else '❌'} {name} {detail if not cond else ''}")
    if not cond:
        FAILS.append(name)


def near(a, b, rtol=1e-12, atol=1e-9):
    return abs(a - b) <= atol + rtol * max(abs(a), abs(b))


BASE = {
    "Load_power": 7.5, "Load_rev": 53.7, "Load_direction": "顺时针",
    "gear_alpha_n": 20.0, "gear_beta_n": 15.0, "gear_direction": "右旋",
    "o_DE_bearing_force": 175.905, "o_NDE_bearing_force": 300.825,
    "DE_bearing_pos": 164.03, "NDE_bearing_pos": 312.70,
    "DE_bearing_mountingstyle": "单侧固定", "NDE_bearing_mountingstyle": "单侧固定",
    "DE_bearing_group": "圆锥滚子轴承", "NDE_bearing_group": "圆锥滚子轴承",
    "DE_bearing_mounting": "正装", "NDE_bearing_mounting": "正装",
    "DE_bearing_Y": 1.43, "NDE_bearing_Y": 1.43,
    "DE_bearing_R": 0.5, "NDE_bearing_R": 0.5,
    "Ext_force_axial": 0.0,
}

REACTION_KEYS = ["Fr_xy_DE_total", "Fr_xy_NDE_total", "Fr_xz_DE_total", "Fr_xz_NDE_total"]


def gear(position, z=65, mn=3.0, beta=15.0, b=52.0, name="齿轮"):
    return GearLoad(position=position, z=z, mn=mn, beta_n=beta, b=b, name=name)


def prefill(gears=None, ext=None):
    """构造 params：口径与真实链路一致（先算 dm/合力点，再算反力）。"""
    p = dict(BASE)
    p["gears"] = list(gears or [])
    p["ext_loads"] = list(ext or [])
    for g in p["gears"]:
        g.dm = g.z * g.mn / math.cos(math.radians(g.beta_n))
        g.o_gear_force = g.position - 0.5 * g.b
    return p


print("A. 齿轮线性叠加（双齿轮 = 单齿轮 A + 单齿轮 B）")
gA = gear(242.0, name="齿轮A")
gB = gear(120.0, z=30, mn=4.0, b=40.0, name="齿轮B")
rA = calculate_forces_and_moments(prefill([gA]))
rB = calculate_forces_and_moments(prefill([gB]))
rAB = calculate_forces_and_moments(prefill([gA, gB]))
for k in REACTION_KEYS:
    check(f"{k}: 双齿轮 == A + B", near(rAB[k], rA[k] + rB[k]),
          f"实际 {rAB[k]!r} vs {rA[k] + rB[k]!r}")
check("Fa 双齿轮 == A + B", near(rAB["gear_force_axial"], rA["gear_force_axial"] + rB["gear_force_axial"]))
check("Ft 双齿轮 == A + B", near(rAB["gear_force_t"], rA["gear_force_t"] + rB["gear_force_t"]))
# 合成量 |Fr| = √(xy² + xz²) 本身非线性，只能按"分量先叠加再求模"核对
check("Fr_DE_bearing == √(Σxy² + Σxz²)",
      near(rAB["Fr_DE_bearing"], math.hypot(rAB["Fr_xy_DE_total"], rAB["Fr_xz_DE_total"])),
      f"实际 {rAB['Fr_DE_bearing']!r} vs {math.hypot(rAB['Fr_xy_DE_total'], rAB['Fr_xz_DE_total'])!r}")

print("B. 外部载荷线性叠加（径向力 + 弯矩）")
p0 = prefill([gear(242.0)])
p1 = prefill([gear(242.0)], [PointLoad(LoadType.RADIAL, 80.0, magnitude=1500.0)])
p2 = prefill([gear(242.0)], [PointLoad(LoadType.MOMENT, 40.0, magnitude=120.0)])
p12 = prefill([gear(242.0)], p1["ext_loads"] + p2["ext_loads"])
r0 = calculate_forces_and_moments(p0)
r1 = calculate_forces_and_moments(p1)
r2 = calculate_forces_and_moments(p2)
r12 = calculate_forces_and_moments(p12)
for k in ["Fr_xy_DE_total", "Fr_xy_NDE_total"]:
    check(f"{k}: 双外载 == 两单载之和", near(r12[k], r0[k] + (r1[k] - r0[k]) + (r2[k] - r0[k])),
          f"实际 {r12[k]!r} vs {r0[k] + (r1[k]-r0[k]) + (r2[k]-r0[k])!r}")

print("C. 轴向力聚合（轴承 Fa 按齿轮列表求和）")
ax = AxialForceCalculator()

# 严格等价检验：保持轴承径向力 Fr 完全相同（=> 派生轴向力 Fs 相同），
# 只改变"齿轮轴向力的取值来源"：列表聚合 vs 旧单值键。
faA, faB = gA.force_axial, gB.force_axial          # A 段由计算器填入
sum_fa = faA + faB
Fr_DE, Fr_NDE = rA["Fr_DE_bearing"], rA["Fr_NDE_bearing"]

p_list = dict(BASE, Fr_DE_bearing=Fr_DE, Fr_NDE_bearing=Fr_NDE, gears=[gA, gB], ext_loads=[])
p_legacy = dict(BASE, Fr_DE_bearing=Fr_DE, Fr_NDE_bearing=Fr_NDE, gears=[], ext_loads=[],
                gear_force_axial=sum_fa)

a_list = ax.calculate_axial_forces(p_list)
a_legacy = ax.calculate_axial_forces(p_legacy)
check("列表聚合 == 旧单值键（同 Fr 同 Fs）",
      near(a_list["Fa_DE_bearing"], a_legacy["Fa_DE_bearing"]) and
      near(a_list["Fa_NDE_bearing"], a_legacy["Fa_NDE_bearing"]),
      f"list={a_list} legacy={a_legacy}")

# 独立公式交叉校验（不复用被测代码的中间量）
Y = BASE["DE_bearing_Y"]
Fs_DE = abs(Fr_DE) / (2 * Y)
Fs_NDE = -abs(Fr_NDE) / (2 * Y)
expected_Fa_DE = abs(Fs_NDE + sum_fa) if abs(Fs_NDE + sum_fa) > Fs_DE else Fs_DE
check("Fa_DE 与独立公式一致（单侧固定+圆锥滚子正装）",
      near(a_list["Fa_DE_bearing"], expected_Fa_DE),
      f"实际 {a_list['Fa_DE_bearing']!r} vs 期望 {expected_Fa_DE!r}")
check("齿轮 Fa 逐项相加正确", near(rAB["gear_force_axial"], sum_fa),
      f"实际 {rAB['gear_force_axial']!r} vs {sum_fa!r}")

print("D. 外部轴向力按列表求和")
pa = prefill([gA], [PointLoad(LoadType.AXIAL, None, magnitude=800.0)])
pb = prefill([gA], [PointLoad(LoadType.AXIAL, None, magnitude=400.0)])
pab = prefill([gA], pa["ext_loads"] + pb["ext_loads"])
for p in (pa, pb, pab):
    r = calculate_forces_and_moments(p)
    p["Fr_DE_bearing"] = r["Fr_DE_bearing"]; p["Fr_NDE_bearing"] = r["Fr_NDE_bearing"]
Aa, Ab, Aab = (ax.calculate_axial_forces(p) for p in (pa, pb, pab))
check("外部轴向力 800+400 与单条 1200 等价",
      near(Aab["Fa_DE_bearing"], ax.calculate_axial_forces(
          (lambda p: (p.update(Fr_DE_bearing=r["Fr_DE_bearing"], Fr_NDE_bearing=r["Fr_NDE_bearing"]), p)[1])(
              prefill([gA], [PointLoad(LoadType.AXIAL, None, magnitude=1200.0)])))["Fa_DE_bearing"]),
      f"实际 {Aab['Fa_DE_bearing']!r}")

print("E. 向后兼容：旧键路径与列表路径结果一致")
legacy = {"gear_z": 65, "gear_mn": 3.0, "gear_beta_n": 15.0, "gear_b": 52.0, "gear_pos": 242.0,
          "Ext_force_radial": 1500.0, "Ext_force_radial_pos": 80.0,
          "Ext_force_axial": 0.0, "Ext_bending": 0.0, "Ext_bending_pos": 0.0}
pl = dict(BASE); pl.update(legacy)
normalize_loads(pl)
for g in pl["gears"]:
    g.dm = g.z * g.mn / math.cos(math.radians(g.beta_n)); g.o_gear_force = g.position - 0.5 * g.b
rl = calculate_forces_and_moments(pl)
check("旧字段归一化后反力 == 直接给列表", near(rl["Fr_xy_DE_total"], r1["Fr_xy_DE_total"]),
      f"{rl['Fr_xy_DE_total']!r} vs {r1['Fr_xy_DE_total']!r}")

print()
if FAILS:
    print(f"❌ {len(FAILS)} 项失败: {FAILS}")
    sys.exit(1)
print("✅ 全部通过（内部已支持多载荷）")
