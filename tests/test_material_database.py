# tests/test_material_database.py
"""SC-009（P1-04）：材料数据库升级 —— 门 44

升级内容：
  · utils/material_data.py 从"裸字典"升为结构化库：每条材料除 5 个强度参数外，另有
    standard / delivery_state / heat_treatment / source / d_eff_min / d_eff_max 元数据；
  · MATERIAL_DB_VERSION 版本号，进 /api/materials 每条 + 新增 GET /api/materials/meta；
  · validate_materials_table() 除强度自检外，再查元数据齐备、区间合法、无孤儿条目；
  · 轴最大直径超出材料有效直径区间 → WARNING MATERIAL_DIA_OUT_OF_RANGE（不阻断）；
  · 自定义材料（custom_material）可带 standard/heat_treatment/source 说明（不参与计算）。

断言要点：**强度数值与升级前逐位相同**（金标锚）；元数据不靠"看字段有没有"过关 ——
字段必须是非空串、区间必须 0 < dmin < dmax、元数据与强度表双向一致。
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
from utils import material_data as md  # noqa: E402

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


# 升级前（SC-002 时）的强度表，用来证明"数值一位没改"
FROZEN_STRENGTHS = {
    "1C22": (500, 340, 200, 250, 150), "1C25": (500, 370, 220, 275, 165),
    "1C30": (600, 400, 240, 300, 180), "1C35": (630, 430, 250, 315, 190),
    "1C40": (650, 460, 260, 325, 200), "1C45": (700, 490, 280, 350, 210),
    "2C45": (700, 490, 280, 350, 210), "1C50": (750, 520, 300, 375, 220),
    "(1C60)": (850, 580, 340, 425, 250), "46Cr2": (900, 650, 360, 450, 270),
    "41Cr4": (1000, 800, 400, 500, 300), "34CrMo4": (1000, 800, 400, 500, 300),
    "42CrMo4": (1100, 900, 440, 550, 330), "50CrMo4": (1100, 900, 440, 550, 330),
    "36CrNiMo4": (1100, 900, 440, 550, 330), "30CrNiMo8": (1250, 1050, 500, 625, 375),
    "34CrNiMo6": (1200, 1000, 480, 600, 360),
}


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    # ================================================================
    # 1. 库自检：validate_materials_table 必须空问题列表
    # ================================================================
    problems = md.validate_materials_table()
    ok(problems == [], "validate_materials_table() 无问题", problems[:3])

    # 版本号
    ok(isinstance(md.MATERIAL_DB_VERSION, str) and len(md.MATERIAL_DB_VERSION) >= 8,
       "MATERIAL_DB_VERSION 存在且形如 YYYY.MM.DD", md.MATERIAL_DB_VERSION)
    ok(md.MATERIAL_DB_VERSION == "2026.12.27", "数据库版本 2026.12.27", md.MATERIAL_DB_VERSION)

    # ================================================================
    # 2. 元数据齐备性（不只看键在不在，要看值有没有内容）
    # ================================================================
    ok(set(md.MATERIAL_METADATA) == set(md.MATERIALS),
       "元数据与强度表键集合一致（无孤儿/无缺项）",
       (set(md.MATERIAL_METADATA) ^ set(md.MATERIALS)))
    for code, props in md.MATERIALS.items():
        meta = md.MATERIAL_METADATA.get(code) or {}
        for key in ("standard", "delivery_state", "heat_treatment", "source"):
            v = meta.get(key)
            ok(isinstance(v, str) and len(v.strip()) >= 4,
               f"{code}: 元数据 {key} 非空", repr(v))
        dmin, dmax = meta.get("d_eff_min"), meta.get("d_eff_max")
        ok(isinstance(dmin, (int, float)) and isinstance(dmax, (int, float))
           and 0 < dmin < dmax, f"{code}: 有效直径区间合法", (dmin, dmax))
        ok(meta.get("standard", "").split()[-1].strip("()") in code.upper()
           or code.upper().replace("(", "").replace(")", "") in meta.get("standard", "").upper().replace(" ", ""),
           f"{code}: standard 与牌号对得上", meta.get("standard"))
    # 热处理状态必须区分 1*/2* 两族（不是全都写同一个词）
    tr = {c: md.MATERIAL_METADATA[c]["heat_treatment"] for c in md.MATERIALS}
    ok(len(set(tr.values())) >= 2, "热处理状态至少有 2 档（正火/调质）", sorted(set(tr.values())))
    ok("正火" in tr["1C45"] and "调质" in tr["2C45"],
       "2C45=调质(+QT)、1C22=正火(+N)（前缀语义一致）", (tr["1C45"], tr["2C45"]))

    # ================================================================
    # 3. 强度数值一位没改（金标锚）
    # ================================================================
    ok(set(md.MATERIALS) == set(FROZEN_STRENGTHS), "牌号集合未变")
    for code, tup in FROZEN_STRENGTHS.items():
        p = md.MATERIALS[code]
        got = (p["sigma_B"], p["sigma_S"], p["sigma_zdW"], p["sigma_bW"], p["tau_tW"])
        ok(got == tup, f"{code}: 强度参数逐位不变", (got, tup))

    # ================================================================
    # 4. API：/api/materials 带元数据；/api/materials/meta 给版本
    # ================================================================
    r = client.get("/api/materials")
    items = r.json()
    ok(r.status_code == 200 and len(items) == 17, "/api/materials 200 且 17 条", len(items))
    by_code = {it["code"]: it for it in items}
    ok(all(it.get("db_version") == md.MATERIAL_DB_VERSION for it in items),
       "每条材料带 db_version")
    it45 = by_code.get("2C45") or {}
    ok(it45.get("standard") == "DIN EN 10083-2 C45", "2C45 standard 正确", it45.get("standard"))
    ok(it45.get("heat_treatment") == "调质 (+QT)", "2C45 热处理=调质 (+QT)", it45.get("heat_treatment"))
    ok(it45.get("d_eff_max") == 250.0 and it45.get("d_eff_min") == 16.0,
       "2C45 有效直径区间 [16, 250]", (it45.get("d_eff_min"), it45.get("d_eff_max")))
    ok("DIN 743-3" in (it45.get("source") or ""), "source 写明来源口径", it45.get("source"))
    ok(it45.get("sigma_B") == 700 and it45.get("tau_tW") == 210, "2C45 强度参数经 API 未变")

    r2 = client.get("/api/materials/meta")
    meta_j = r2.json()
    ok(r2.status_code == 200 and meta_j.get("db_version") == md.MATERIAL_DB_VERSION,
       "/api/materials/meta 给出版本", meta_j.get("db_version"))
    ok(meta_j.get("count") == len(md.MATERIALS) and set(meta_j.get("codes") or []) == set(md.MATERIALS),
       "meta.count / meta.codes 与强度表一致", (meta_j.get("count"), len(meta_j.get("codes") or [])))
    ok("DIN" in (meta_j.get("standard_basis") or ""), "meta 写明标准依据", meta_j.get("standard_basis"))

    # ================================================================
    # 5. 有效直径区间 → WARNING（不阻断）；区间内不报
    # ================================================================
    b0 = body()
    b0["shaft"]["material"] = "2C45"
    j0 = post(client, b0).json()
    ok(j0.get("calculation_status") == "complete",
       "区间内（2C45, d=40 < 250）：complete", j0.get("calculation_status"))
    ok(not any(d.get("code") == "MATERIAL_DIA_OUT_OF_RANGE" for d in (j0.get("diagnostics") or [])),
       "区间内：无 MATERIAL_DIA_OUT_OF_RANGE 诊断")

    b1 = body()
    b1["shaft"]["material"] = "42CrMo4"          # d_eff_max = 160
    for seg in b1["shaft"]["segments"]:
        seg["diameter"] = float(seg["diameter"]) * 5.0      # 40 → 200 mm
    j1 = post(client, b1).json()
    codes1 = [(d.get("code"), d.get("severity")) for d in (j1.get("diagnostics") or [])]
    ok(any(c == "MATERIAL_DIA_OUT_OF_RANGE" and s == "WARNING" for c, s in codes1),
       "超区间（42CrMo4, d=200 > 160）→ WARNING MATERIAL_DIA_OUT_OF_RANGE", codes1[:6])
    ok(j1.get("calculation_status") == "complete" and j1.get("ok") is True,
       "超区间只告警、不降级", (j1.get("calculation_status"), j1.get("ok")))
    w1 = " ".join(j1.get("warnings") or [])
    ok("【材料】" in w1 and "160" in w1, "warnings 里带【材料】前缀与区间上限", w1[:160])

    # ================================================================
    # 6. 自定义材料：可带 standard/heat_treatment/source；不参与区间检查
    # ================================================================
    b2 = body()
    b2["shaft"]["material"] = "MY-CUSTOM"          # 仅作标签
    b2["shaft"]["custom_material"] = {
        "name": "MY-CUSTOM", "standard": "企标 Q/XX", "heat_treatment": "调质",
        "source": "厂内拉伸试验 2026-11",
        "sigma_B": 950.0, "sigma_S": 700.0, "sigma_zdW": 400.0, "sigma_bW": 480.0, "tau_tW": 290.0,
    }
    j2 = post(client, b2).json()
    ok(j2.get("calculation_status") == "complete",
       "自定义材料带元数据 → complete", j2.get("calculation_status"))
    ok(not any(d.get("code") == "MATERIAL_DIA_OUT_OF_RANGE" for d in (j2.get("diagnostics") or [])),
       "自定义材料不做区间检查（无区间元数据）")
    # 强度缺失仍 422（SC-002 回归）
    b3 = body()
    b3["shaft"]["custom_material"] = {"name": "X", "sigma_B": 900.0}
    r3 = post(client, b3)
    ok(r3.status_code == 422, "自定义材料缺强度参数 → 422", r3.status_code)

    # ================================================================
    # 7. 金标强度锚：S1 金标里 2C45 的 σ_B/σ_S 仍是 700/490
    # ================================================================
    jg = json.load(open(os.path.join(HERE, "snap",
                                     "S1_single_gear_parallel_key__golden.json"),
                        encoding="utf-8"))["params"]

    ok(jg.get("material") == "1C45", "金标材料代号 1C45 未变", jg.get("material"))
    seg1 = (jg.get("shaft_material_properties") or {}).get("segment_1") or {}
    ok(seg1.get("sigma_B") == 700 and seg1.get("sigma_S") == 490,
       "金标 1C45 σ_B/σ_S = 700/490 未变（强度表锚点）",
       (seg1.get("sigma_B"), seg1.get("sigma_S")))
    ok(abs(float(seg1["K1_d_eff_sigma_B"]["__float__"]) - 0.9116135039594688) < 1e-12,
       "金标 K1_d_eff_sigma_B 逐位未变", seg1.get("K1_d_eff_sigma_B"))

    print(f"\n[材料数据库升级] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
