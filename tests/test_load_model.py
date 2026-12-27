# tests/test_load_model.py
"""
建议① P1 单元测试：载荷领域模型 + normalize_loads 兼容层

覆盖:
  1. 旧字段 → gears / ext_loads 转换正确（含空值、零载荷跳过）
  2. 幂等：重复调用不改变已存在的列表
  3. 非侵入：旧字段一个都不被改写/删除（这是"结果逐位一致"的根因保证）
  4. 手工传入的列表被原样保留

运行: python tests/test_load_model.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from models.load_model import (  # noqa: E402
    LoadType, Direction, GearLoad, PointLoad, normalize_loads, get_gears, get_ext_loads,
)

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ✅ {name}")
    else:
        print(f"  ❌ {name} {detail}")
        FAILS.append(name)


def legacy_params():
    return {
        "gear_z": 65, "gear_mn": 3.0, "gear_beta_n": 15.0, "gear_b": 52.0,
        "gear_pos": 242.0, "Load_power": 7.5, "Load_rev": 53.7,
        "Ext_force_radial": 1500.0, "Ext_force_radial_pos": 80.0,
        "Ext_force_axial": 800.0, "Ext_bending": 120.0, "Ext_bending_pos": 40.0,
    }


print("用例 1: 旧字段 → 列表")
p = legacy_params()
snapshot = dict(p)
normalize_loads(p)
check("gears 生成 1 个", len(p["gears"]) == 1, f"实际 {len(p.get('gears', []))}")
g = p["gears"][0]
check("齿轮字段映射", (g.z, g.mn, g.beta_n, g.b, g.position, g.power) == (65, 3.0, 15.0, 52.0, 242.0, 7.5),
      f"实际 {(g.z, g.mn, g.beta_n, g.b, g.position, g.power)}")
check("load_type 自动为 GEAR", g.load_type is LoadType.GEAR)
check("ext_loads 生成 3 个", len(p["ext_loads"]) == 3, f"实际 {len(p['ext_loads'])}")
types = [l.load_type for l in p["ext_loads"]]
check("外载类型 R/A/M 齐备",
      types == [LoadType.RADIAL, LoadType.AXIAL, LoadType.MOMENT], f"实际 {types}")
rad, ax, mom = p["ext_loads"]
check("径向力 大小/位置", (rad.magnitude, rad.position) == (1500.0, 80.0))
check("轴向力 大小/位置(旧版无位置字段)", (ax.magnitude, ax.position) == (800.0, None))
check("弯矩 大小/位置", (mom.magnitude, mom.position) == (120.0, 40.0))

print("用例 2: 非侵入（旧字段逐位不变）")
check("旧字段一个都没被改写/删除",
      all(p[k] == v and k in p for k, v in snapshot.items()),
      f"新增键={set(p) - set(snapshot)}")

print("用例 3: 幂等")
before_ids = (id(p["gears"]), id(p["ext_loads"]), len(p["gears"]), len(p["ext_loads"]))
normalize_loads(p)
check("二次调用不重建列表",
      (id(p["gears"]), id(p["ext_loads"]), len(p["gears"]), len(p["ext_loads"])) == before_ids)

print("用例 4: 无载荷 / 零载荷")
p0 = {"gear_z": 0, "Ext_force_radial": 0.0, "Ext_force_axial": 0.0, "Ext_bending": 0.0}
normalize_loads(p0)
check("无齿轮 → 空列表", p0["gears"] == [])
check("零载荷 → 空列表", p0["ext_loads"] == [])

print("用例 5: 手工列表原样保留")
manual = GearLoad(position=100.0, z=20, mn=2.0, b=20.0, name="齿轮A")
p2 = {"gears": [manual], "ext_loads": [PointLoad(LoadType.RADIAL, 50.0, magnitude=9.9)]}
r = normalize_loads(p2)
check("gears 不被覆盖", r["gears"][0] is manual)
check("ext_loads 不被覆盖", r["ext_loads"][0].magnitude == 9.9)

print("用例 6: get_gears / get_ext_loads 便捷读取")
p3 = legacy_params()
check("get_gears 未归一化也能用", len(get_gears(p3)) == 1)
check("get_ext_loads 未归一化也能用", len(get_ext_loads(p3)) == 3)

print("用例 7: 默认值自洽（GearLoad 默认 load_type）")
check("GearLoad() 默认 GEAR", GearLoad().load_type is LoadType.GEAR)
check("PointLoad() 默认 RADIAL/方向 DOWN",
      PointLoad().load_type is LoadType.RADIAL and PointLoad().direction is Direction.DOWN)

print()
if FAILS:
    print(f"❌ {len(FAILS)} 项失败: {FAILS}")
    sys.exit(1)
print("✅ 全部通过")
