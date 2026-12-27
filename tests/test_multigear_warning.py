# tests/test_multigear_warning.py
"""多齿轮**完整性**护栏（原"静默不完整告警"的守门人，P4c 起翻转）

历史：建议① P4 未完成时，多齿轮只有「支反力 / 弯矩曲线」两层走到全部齿轮，
**扭矩图、轴向力分段、疲劳校核截面、轴图**仍只按第 1 个齿轮算 —— 于是双齿轮会
得到自相矛盾的结果而 warnings 为空。当时这里断言"告警存在 ⟺ 残缺成立"。

P4a（弯矩逐载荷叠加 + 轴向力逐段叠加）与 P4c（多段扭矩 + 逐元件轴图数据）补完
之后，这条告警的前提**已经不成立**，故 `service.multigear_warning()` 已删除。
本门随之改成**正面覆盖断言**（比文本告警更强）：

  ① 单齿轮：不出现任何"多齿轮/暂不支持/结果不完整"的多齿轮告警
  ② 双齿轮：支反力 / 弯矩曲线 / 扭矩图（跳变点 + 元件清单 + 齿轮信息）**逐层**
     都随第 2 个齿轮变化 —— 任何一层没跟上，这里立刻红
  ③ 齿轮座的疲劳校核截面**按设计**不随齿轮增加而变化（只有显式声明了连接元件
     才校核）；告警必须**如实**说明原因，而不是谎称"结果不完整"
  ④ 声明齿轮座连接后，该处确实出现校核截面（"怎么才能校核"这条路径可用）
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

SCEN = "S1_single_gear_parallel_key"
SNAP = os.path.join(HERE, "snap", f"{SCEN}__golden.json")
GEAR2_POS = 80.0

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
    body, _ = request_body_from_snapshot(SNAP)

    # ---------- ① 单齿轮 ----------
    p1 = post(client, body).json()
    ok(p1.get("ok") is True, "① 单齿轮 ok=True")

    # ---------- ② 双齿轮：逐层覆盖 ----------
    two_body = json.loads(json.dumps(body))
    g2 = dict(two_body["gears"][0])
    g2["name"] = "齿轮2"
    g2["position"] = GEAR2_POS
    two_body["gears"] = two_body["gears"] + [g2]
    r = post(client, two_body)
    ok(r.status_code == 200, f"② 双齿轮 HTTP 200（实得 {r.status_code}）")
    p2 = r.json()
    ok(p2["meta"]["gears"] == 2 and len(p2["loads"]["gears"]) == 2, "② 确实收下了两只齿轮")

    r1, r2 = p1["results"], p2["results"]
    d1, d2 = p1["diagrams"], p2["diagrams"]

    covered, missing = [], []
    (covered if r1["Fr_DE_bearing"] != r2["Fr_DE_bearing"] else missing).append("支反力 Fr_DE")
    b1 = json.dumps(d1["bending"]["y_M_Fr_dense"], sort_keys=True)
    b2 = json.dumps(d2["bending"]["y_M_Fr_dense"], sort_keys=True)
    (covered if b1 != b2 else missing).append("弯矩曲线")
    k1 = set(d1["torque"]["knots"])
    k2 = set(d2["torque"]["knots"])
    (covered if k1 != k2 else missing).append("扭矩图跳变点")
    (covered if (r1.get("gears_info") or []) != (r2.get("gears_info") or [])
     else missing).append("逐齿轮信息 gears_info")
    (covered if (r1.get("torque_elements") or []) != (r2.get("torque_elements") or [])
     else missing).append("传递元件清单 torque_elements")
    ok(not missing, "② 多齿轮已逐层覆盖（支反力/弯矩/扭矩/齿轮信息/元件清单）",
       f"未覆盖={missing}")
    ok(len(r2.get("gears_info") or []) == 2, "② gears_info 给出两只齿轮",
       r2.get("gears_info"))
    ok(54.0 in k2 and 106.0 in k2, f"② 齿轮2（中点 {GEAR2_POS:g}）的带端点进了扭矩图", sorted(k2))
    ok(242.0 in k2 or 216.0 in k2, "② 齿轮1 的带端点仍在扭矩图里", sorted(k2))

    # ---------- ③ 告警必须与事实一致 ----------
    w2 = p2.get("warnings") or []
    joined = " ".join(w2)
    ok("暂不支持" not in joined and "仍只按第 1 个齿轮" not in joined,
       "③ 不再出现「暂不支持 / 只按第 1 个齿轮」的谎报", joined[:200])
    ok("多齿轮" not in joined, "③ 多齿轮不再有「结果不完整」级告警（各层已覆盖）", joined[:200])
    ok("齿轮座未声明连接" in joined,
       "③ 如实说明「齿轮座没有校核截面」的真实原因（未声明连接）", joined[:200])
    ok(p1["meta"]["safety_factor_count"] == p2["meta"]["safety_factor_count"],
       "③ 齿轮座的疲劳截面数按设计不随齿轮增加（未声明连接 → 不校核）",
       f"{p1['meta']['safety_factor_count']} vs {p2['meta']['safety_factor_count']}")
    pos1 = {v.get("position") for v in p1["safety_factors"].values()}
    pos2 = {v.get("position") for v in p2["safety_factors"].values()}
    ok(242.0 not in pos2, "③ 齿轮1 的中点 242 不在校核位置里（未声明连接时）", sorted(pos2))
    # 门 B：载荷（齿轮）不许碰缺口 —— 位置清单必须一模一样。
    # 注意 80 恰好是某条退刀槽的位置（与齿轮2 中点重合），所以只断言"清单不变"，
    # 不去逐个位置猜它是谁产生的。
    ok(pos1 == pos2, "③ 加一个齿轮不改变 fatigue 校核位置清单（门 B）",
       f"{sorted(pos1)} vs {sorted(pos2)}")

    # ---------- ④ 声明齿轮座连接 → 该处确实出截面 ----------
    three = json.loads(json.dumps(two_body))
    three["notch"]["connections"] = [
        {"type": "parallel_key", "position": 242.0, "length": 52.0, "name": "齿轮1座"},
        {"type": "parallel_key", "position": GEAR2_POS, "length": 52.0, "name": "齿轮2座"},
    ]
    p3 = post(client, three).json()
    pos3 = {v.get("position") for v in p3["safety_factors"].values()}
    ok(4.0 in {float(v) for v in pos3 if isinstance(v, (int, float))} or
       {216.0, 268.0, 54.0, 106.0} <= pos3,
       "④ 声明两只齿轮座的键 → 四个截面（各 中心∓键长/2）", sorted(pos3))
    ok(p3["meta"]["safety_factor_count"] > p2["meta"]["safety_factor_count"],
       "④ 声明后截面数确实增加", f"{p2['meta']['safety_factor_count']} → "
       f"{p3['meta']['safety_factor_count']}")
    joined3 = " ".join(p3.get("warnings") or [])
    ok("齿轮座未声明连接" not in joined3,
       "④ 声明后不再提示「齿轮座未声明连接」", joined3[:200])

    print(f"\n[多齿轮完整性] 检查 {checks} 条 · 失败 {fail} 条")
    print(f"  实测：已覆盖={covered}；未覆盖={missing}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
