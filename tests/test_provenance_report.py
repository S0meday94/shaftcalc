# tests/test_provenance_report.py
"""SC-018（2026-12-27）：工程报告与计算追溯 —— 门 52

清单（P2-05）「每次计算至少记录」十一条，逐条对应断言：
   1. 软件版本            → meta.provenance.software_version == main.SERVICE_VERSION == prov.APP_VERSION
   2. 计算核心版本         → core_version 非空且含年份/日期口径
   3. 材料数据库版本       → material_db_version == utils.material_data.MATERIAL_DB_VERSION
   4. DIN 标准版本         → din_standards 五条齐全，edition **一律 📝待核**（不凭经验填版本号）
   5. 输入参数快照         → 报告文件里 input 与请求体逐位相同；另有 input_hash（sha256）
   6. 计算时间             → computed_at（UTC ISO，带 Z）
   7. 所有 warning 与 diagnostics → warnings 与响应一致；diagnostics 只放 ERROR/FATAL
   8. 危险截面位置         → critical_sections[].position（按 SF 升序，≤5）
   9. 各危险截面安全系数   → critical_sections[].SF/SB 与 safety_factors 逐位一致
  10. FEM 版本及网格设置   → fem_version + fem_mesh（lc_in_div/layers 取自 fem_service 常量）
  11. 结果文件唯一 ID      → result_id（12 位 hex，两次调用不同）
外加：report 落盘 + GET /api/report/{id} 读回 + GET /api/reports 列表 + 保留份数上限
      + 追溯/落盘失败不得影响计算结果（降级为 warning）。
"""
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))
    else:
        print(f"  ✅ {msg}")


TMPDIR = tempfile.mkdtemp(prefix="provenance_")
old_env = {k: os.environ.get(k) for k in ("SHAFTCALC_REPORT_DIR", "SHAFTCALC_REPORT_KEEP",
                                          "SHAFTCALC_REPORT_STORE")}
os.environ["SHAFTCALC_REPORT_DIR"] = TMPDIR
os.environ["SHAFTCALC_REPORT_KEEP"] = "200"
os.environ["SHAFTCALC_REPORT_STORE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app import main as main_mod, provenance  # noqa: E402
from scenarios import request_body_from_snapshot  # noqa: E402
from utils.material_data import MATERIAL_DB_VERSION  # noqa: E402

body, _snap = request_body_from_snapshot(
    os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))
client = TestClient(app)


def calc(b=None):
    with contextlib.redirect_stdout(io.StringIO()):
        return client.post("/api/calculate", json=b if b is not None else body)


try:
    r = calc()
    j = r.json()
    meta = j.get("meta") or {}
    prov = meta.get("provenance") or {}

    print("=== 1) 追溯块字段齐备（版本 / 标准 / 时间 / ID） ===")
    ok(r.status_code == 200 and j.get("ok") is True, "S1 算例 200 / ok=true", r.status_code)
    ok(isinstance(prov, dict) and prov, "响应带 meta.provenance")
    for k in ("result_id", "computed_at", "software_version", "core_version",
              "material_db_version", "fem_version", "fem_mesh", "din_standards",
              "input_hash", "request_id", "warnings", "diagnostics",
              "critical_sections", "safety_factor_count"):
        ok(k in prov, "provenance.%s 存在" % k)
    ok(re.fullmatch(r"[0-9a-f]{12}", prov.get("result_id") or "") is not None,
       "result_id = 12 位 hex（唯一 ID）", prov.get("result_id"))
    ok(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", prov.get("computed_at") or "") is not None,
       "computed_at = UTC ISO（带 Z）", prov.get("computed_at"))
    d = time.time() - time.mktime(time.strptime(prov["computed_at"], "%Y-%m-%dT%H:%M:%SZ")) + time.timezone
    ok(abs(d) < 300, "computed_at 是当前时间（±5 min）", round(d, 1))

    print("=== 2) 版本一致性（软件 / 核心 / 材料库 / FEM） ===")
    ok(prov.get("software_version") == main_mod.SERVICE_VERSION == provenance.APP_VERSION,
       "software_version == SERVICE_VERSION == provenance.APP_VERSION",
       (prov.get("software_version"), main_mod.SERVICE_VERSION, provenance.APP_VERSION))
    ok(prov.get("software_version") == "0.2.0", "软件版本已升到 0.2.0（SC-014..018 这批）",
       prov.get("software_version"))
    ok(bool(prov.get("core_version")), "core_version 非空", prov.get("core_version"))
    ok(prov.get("material_db_version") == MATERIAL_DB_VERSION,
       "material_db_version == utils.material_data.MATERIAL_DB_VERSION",
       (prov.get("material_db_version"), MATERIAL_DB_VERSION))
    ok(prov.get("fem_version") and prov["fem_version"] == "v3.3-din509-nett-pv",
       "fem_version 取 fem_service.FEM_VERSION", prov.get("fem_version"))
    fm = prov.get("fem_mesh") or {}
    ok(fm.get("lc_in_div") == 5.0 and fm.get("layers") == 8,
       "fem_mesh 网格设置取自 fem_service 常量（lc_in_div=5.0 / layers=8）", fm)

    print("=== 3) DIN 标准版本一律待核（不凭经验填版本号） ===")
    stds = prov.get("din_standards") or []
    codes = [s.get("code") for s in stds]
    ok(len(stds) >= 4 and "DIN 743-1" in codes and "DIN 743-3" in codes,
       "din_standards 覆盖 DIN 743-1/-2/-3/-4 等", codes)
    ok(all(s.get("edition") == "📝待核" for s in stds),
       "所有标准 edition 一律 📝待核（仓库无标准原文）",
       [(s.get("code"), s.get("edition")) for s in stds])
    ok(all(s.get("scope") for s in stds), "每条标准带 scope 说明")

    print("=== 4) 输入快照 + 哈希 ===")
    ok(re.fullmatch(r"[0-9a-f]{64}", prov.get("input_hash") or "") is not None,
       "input_hash = sha256（64 位 hex）", prov.get("input_hash"))
    b2 = json.loads(json.dumps(body))
    b2["shaft"]["power_kW"] = float(b2["shaft"]["power_kW"]) + 1.0
    prov2 = (calc(b2).json().get("meta") or {}).get("provenance") or {}
    ok(prov2.get("input_hash") != prov.get("input_hash"),
       "改输入 → input_hash 变化（可当输入指纹用）")
    prov2b = (calc(b2).json().get("meta") or {}).get("provenance") or {}
    ok(prov2b.get("input_hash") == prov2.get("input_hash"),
       "同输入 → input_hash 相同（与字段顺序无关）")
    ok(prov2b.get("result_id") != prov2.get("result_id"),
       "同输入两次调用 result_id 不同（每次计算一份报告）")

    print("=== 5) warnings / diagnostics 与响应一致 ===")
    ok(prov.get("warnings") == j.get("warnings"),
       "provenance.warnings == 响应 warnings", (len(prov.get("warnings") or []), len(j.get("warnings") or [])))
    dg = j.get("diagnostics") or []
    ok(all(x.get("severity") in ("ERROR", "FATAL") for x in prov.get("diagnostics") or []),
       "provenance.diagnostics 只放 ERROR/FATAL", [x.get("severity") for x in prov.get("diagnostics") or []])
    ok(len(prov.get("diagnostics") or []) <= len(dg), "diagnostics 条数 ≤ 响应全部诊断条数")

    print("=== 6) 危险截面：按 SF 升序、≤5 条、数值与 safety_factors 逐位一致 ===")
    cs = prov.get("critical_sections") or []
    sf = j.get("safety_factors") or {}
    ok(prov.get("safety_factor_count") == len(sf),
       "safety_factor_count == len(safety_factors)", (prov.get("safety_factor_count"), len(sf)))
    ok(len(cs) == min(5, len(sf)), "危险截面 5 条（不足则全给）", len(cs))
    ok(all(c.get("key") in sf for c in cs), "危险截面 key 都能在 safety_factors 里找到")
    ok(all(c.get("SF") == sf[c["key"]].get("SF") for c in cs),
       "危险截面 SF 与 safety_factors 逐位一致")


    def _sf_num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return float("inf")

    sfs = [_sf_num(c.get("SF")) for c in cs]
    ok(sfs == sorted(sfs), "危险截面按 SF 升序（最小的排第一）", sfs)
    ok(all(c.get("position") is not None for c in cs), "危险截面带位置 position",
       [c.get("position") for c in cs])
    ok(len(cs) == 0 or _sf_num(cs[0]["SF"]) == min(_sf_num(v.get("SF")) for v in sf.values()),
       "第一条就是全局最小 SF")

    print("=== 7) 报告落盘 + 读回（输入快照 + 追溯 + 结果） ===")
    rf = prov.get("report_file")
    ok(bool(rf) and os.path.exists(rf), "provenance.report_file 指向真实文件", rf)
    ok(os.path.basename(rf or "") == prov["result_id"] + ".json", "报告文件名 = <result_id>.json", rf)
    doc = json.loads(open(rf, encoding="utf-8").read())
    ok(doc.get("format") == "shaftcalc-report/1", "报告带格式标识", doc.get("format"))
    from app.schemas import CalculateRequest
    ok(doc.get("input") == CalculateRequest(**body).model_dump(mode="json"),
       "报告里的 input == 请求体（含补全后的默认值，可原样重放）")
    ok((doc.get("provenance") or {}).get("result_id") == prov.get("result_id"),
       "报告内 provenance 与响应一致")
    ok(len(doc.get("response", {}).get("safety_factors") or {}) == len(sf),
       "报告内保存完整响应（含 safety_factors）")

    print("=== 8) GET /api/report/{id} 与 /api/reports ===")
    r2 = client.get("/api/report/" + prov["result_id"])
    ok(r2.status_code == 200, "GET /api/report/{id} → 200", r2.status_code)
    j2 = r2.json()
    ok((j2.get("provenance") or {}).get("result_id") == prov["result_id"], "读回的 report_id 对得上")
    ok((j2.get("input") or {}).get("shaft", {}).get("power_kW") == body["shaft"]["power_kW"],
       "读回报告里是原始输入（功率）")
    ok(client.get("/api/report/000000000000").status_code == 404, "未知 id → 404")
    ok(client.get("/api/report/..%2F..%2Fetc%2Fpasswd").status_code == 404,
       "带路径穿越的 id → 404（只接受 12 位 hex）")
    rl = client.get("/api/reports?limit=5")
    ok(rl.status_code == 200 and isinstance(rl.json(), list) and rl.json(),
       "GET /api/reports → 报告摘要列表", rl.status_code)
    ok(rl.json()[0].get("result_id") == prov.get("result_id") or
       any(x.get("result_id") == prov["result_id"] for x in rl.json()),
       "最近报告列表里能找到刚才那份")
    ok(client.get("/api/reports?limit=0").status_code == 400, "limit=0 → 400（越界）")
    ok(client.get("/api/reports?limit=999").status_code == 400, "limit=999 → 400（越界）")

    print("=== 9) 保留份数上限（默认 200） ===")
    os.environ["SHAFTCALC_REPORT_KEEP"] = "2"
    for i in range(3):
        calc()
    left = [x for x in os.listdir(TMPDIR) if x.endswith(".json")]
    ok(len(left) == 2, "KEEP=2 时只留最近 2 份报告", len(left))
    os.environ["SHAFTCALC_REPORT_KEEP"] = "200"
    os.environ["SHAFTCALC_REPORT_STORE"] = "0"
    prov_off = (calc().json().get("meta") or {}).get("provenance") or {}
    ok("report_file" not in prov_off or not prov_off.get("report_file"),
       "SHAFTCALC_REPORT_STORE=0 → 不落盘（追溯块照给）", prov_off.get("report_file"))
    ok(prov_off.get("result_id"), "关闭落盘后 result_id / 版本等追溯信息仍在")
    os.environ["SHAFTCALC_REPORT_STORE"] = "1"

    print("=== 10) 追溯/落盘失败不得影响计算结果（降级为 warning） ===")
    _old_build = provenance.build

    def _boom_build(*a, **k):
        raise RuntimeError("模拟追溯失败")

    provenance.build = _boom_build
    try:
        r3 = calc()
    finally:
        provenance.build = _old_build
    j3 = r3.json()
    ok(r3.status_code == 200 and j3.get("ok") is True,
       "追溯失败仍 200/ok=true（计算不受影响）", (r3.status_code, j3.get("ok")))
    ok(any("追溯" in w for w in (j3.get("warnings") or [])),
       "追溯失败降级为 warning（不静默）", [w for w in j3.get("warnings") or [] if "追溯" in w][:2])
    ok((j3.get("meta") or {}).get("provenance", {}).get("error"),
       "meta.provenance 带 error 说明", (j3.get("meta") or {}).get("provenance"))

    _old_store = provenance.store

    def _boom_store(*a, **k):
        raise RuntimeError("模拟落盘失败")

    provenance.store = _boom_store
    try:
        r4 = calc()
    finally:
        provenance.store = _old_store
    j4 = r4.json()
    ok(r4.status_code == 200 and j4.get("ok") is True,
       "落盘失败仍 200/ok=true", (r4.status_code, j4.get("ok")))
    ok(any("报告" in w for w in (j4.get("warnings") or [])),
       "落盘失败降级为 warning", [w for w in j4.get("warnings") or [] if "报告" in w][:2])
finally:
    for k, v in old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(TMPDIR, ignore_errors=True)

print()
print("门 52 汇总：断言 %d 条，失败 %d 条" % (checks, fail))
sys.exit(1 if fail else 0)
