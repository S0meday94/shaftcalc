# tests/test_material_validation.py
"""P0-02 / SC-002：未知材料必须拒绝计算（不再静默回退成全零强度）—— 门 37

改动前实测：`material="XYZ"` → `shaft_material_properties` 取不到就回退成
`{sigma_B:0, sigma_S:0, ...}`，API 照样 200；零强度材料让疲劳极限/安全系数要么 0
要么除零，算出来的东西没有任何工程意义。

改动后：
  · ShaftInput 校验 material ∈ 内置材料库（否则 422，field=shaft.material）；
  · 内置库每条记录 5 个强度参数必须 > 0 且 σ_S ≤ σ_B（validate_materials_table）；
  · 计算层删掉零强度回退，未知材料直接抛 ValueError（桌面路径同样不放过）；
  · 自定义材料走独立输入模型 custom_material（5 项 gt=0，σ_S ≤ σ_B）。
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
from utils import material_data  # noqa: E402
from calculators.shaft_calculator import ShaftCalculator  # noqa: E402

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

    # ---------- 1. 内置材料库自检 ----------
    problems = material_data.validate_materials_table()
    ok(problems == [], "内置材料库 5 项强度参数齐备且 > 0、σ_S ≤ σ_B", problems[:3])
    ok(len(material_data.MATERIALS) >= 15, "材料库规模 ≥ 15",
       len(material_data.MATERIALS))

    # ---------- 2. 未知材料 → 422 ----------
    for code in ("XYZ", "unknown-steel", "C45", "42CrMo4-"):
        b = body(); b["shaft"]["material"] = code
        r = post(client, b)
        j = r.json()
        ok(r.status_code == 422 and j.get("ok") is False,
           f"未知材料 {code!r} → 422", (r.status_code, str(j)[:100]))
        ok("shaft.material" in fields(j), f"未知材料 {code!r} → field=shaft.material", fields(j))
        ok("未知材料代号" in msgs(j), f"未知材料 {code!r} 文案点名", msgs(j)[:120])

    # ---------- 3. 材料强度参数缺失 / 非正 → 422（临时注入坏记录） ----------
    bad_records = {
        "BAD_ZERO": {"sigma_B": 0, "sigma_S": 0, "sigma_zdW": 0, "sigma_bW": 0, "tau_tW": 0},
        "BAD_NEG": {"sigma_B": 700, "sigma_S": 490, "sigma_zdW": -1, "sigma_bW": 350, "tau_tW": 210},
        "BAD_MISSING": {"sigma_B": 700, "sigma_S": 490, "sigma_zdW": 280},
        "BAD_ORDER": {"sigma_B": 500, "sigma_S": 600, "sigma_zdW": 200, "sigma_bW": 250, "tau_tW": 150},
    }
    for code, rec in bad_records.items():
        material_data.MATERIALS[code] = rec
    try:
        ok(len(material_data.validate_materials_table()) >= len(bad_records),
           "validate_materials_table 能抓出坏记录", material_data.validate_materials_table()[:2])
        for code in bad_records:
            b = body(); b["shaft"]["material"] = code
            r = post(client, b)
            j = r.json()
            ok(r.status_code == 422 and "shaft.material" in fields(j),
               f"强度参数坏记录 {code} → 422", (r.status_code, fields(j), msgs(j)[:80]))
    finally:
        for code in bad_records:
            material_data.MATERIALS.pop(code, None)

    # ---------- 4. 计算层不再有"零强度回退" ----------
    calc = ShaftCalculator()
    try:
        calc.shaft_material_properties({
            "shaft_segments": [{"length": 100.0, "diameter": 40.0, "inner": 0.0,
                                "deff": 40.0, "Rz": 25.0}],
            "material": "直接调用的未知材料",
        })
        raised = None
    except ValueError as e:
        raised = str(e)
    ok(raised is not None and "未知材料代号" in raised,
       "shaft_material_properties 未知材料直接抛 ValueError（无零强度回退）", raised)

    # 合法材料仍正常出各行材料属性（σ_B = 700 for 1C45）
    props = calc.shaft_material_properties({
        "shaft_segments": [{"length": 100.0, "diameter": 40.0, "inner": 0.0,
                            "deff": 40.0, "Rz": 25.0}],
        "material": "1C45",
    })
    seg = props.get("segment_1") or {}
    ok(seg.get("sigma_B") == 700 and seg.get("sigma_S") == 490,
       "1C45 材料属性逐位不变（σ_B=700, σ_S=490）", (seg.get("sigma_B"), seg.get("sigma_S")))

    # ---------- 5. 自定义材料（独立输入模型） ----------
    cm = {"name": "30CrNiMo8-QT(试验)", "sigma_B": 1200, "sigma_S": 1000,
          "sigma_zdW": 480, "sigma_bW": 600, "tau_tW": 360}
    b = body(); b["shaft"]["material"] = "custom-lab"; b["shaft"]["custom_material"] = dict(cm)
    r = post(client, b)
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is True, "自定义材料可计算 → 200", (r.status_code, str(j)[:120]))
    got = ((j.get("results") or {}).get("shaft_material_properties") or {}).get("segment_1") or {}
    ok(got.get("sigma_B") == 1200 and got.get("sigma_S") == 1000,
       "自定义材料强度进入计算链（segment_1 sigma_B=1200）", (got.get("sigma_B"), got.get("sigma_S")))

    # 自定义材料：0 / 缺失 / 负 → 422；σ_S > σ_B → 422
    bad_cm = []
    c1 = dict(cm); c1["sigma_B"] = 0; bad_cm.append(("sigma_B=0", c1, "sigma_B"))
    c2 = dict(cm); c2.pop("tau_tW"); bad_cm.append(("缺 tau_tW", c2, "tau_tW"))
    c3 = dict(cm); c3["sigma_zdW"] = -5; bad_cm.append(("sigma_zdW<0", c3, "sigma_zdW"))
    c4 = dict(cm); c4["sigma_S"] = 1300; bad_cm.append(("σ_S>σ_B", c4, ""))
    for label, c, want in bad_cm:
        b = body(); b["shaft"]["material"] = "custom-lab"; b["shaft"]["custom_material"] = c
        r = post(client, b)
        j = r.json()
        fs = fields(j)
        ok(r.status_code == 422 and any("custom_material" in f for f in fs),
           f"自定义材料 {label} → 422", (r.status_code, fs, msgs(j)[:80]))
        if want:
            ok(any(want in f for f in fs), f"自定义材料 {label} → 字段定位含 {want}", fs)

    # ---------- 6. 前端材料选择框走 /api/materials ----------
    appjs = open(os.path.join(REPO, "frontend", "app.js"), encoding="utf-8").read()
    html = open(os.path.join(REPO, "frontend", "index.html"), encoding="utf-8").read()
    ok('"/materials"' in appjs and "self.materials = " in appjs,
       "前端材料列表来自 GET /api/materials（不是硬编码）")
    ok('v-for="m in materials"' in html, "材料下拉框渲染 /api/materials 返回的列表")
    mats = client.get("/api/materials").json()
    codes = {m.get("code") for m in mats}
    ok("1C45" in codes and all(m.get("sigma_B", 0) > 0 for m in mats),
       "/api/materials 返回的材料全部有正强度", len(codes))

    print(f"\n[材料白名单与强度校验] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
