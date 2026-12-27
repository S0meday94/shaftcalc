# tests/test_calculation_diagnostics.py
"""P0-05 / SC-005：计算完整性与失败等级机制 —— 门 40

改动前：安全系数链抛异常、缺口设置失败、载荷谱/图表失败都只往 warnings 里塞一条字符串，
接口照样返回 `ok: true` —— 用户以为整份计算成功。

改动后契约：
  · 响应带 `calculation_status`（complete / partial / failed）与 `diagnostics`（
    [{code, severity, stage, message[, field]}]），`meta.stages` 记录各阶段状态；
  · `ok == (calculation_status == "complete")`；partial 时 HTTP 仍 200（核心结果还在）
    但 ok=false，前端显示"结果不完整"横幅并列出 ERROR 诊断；
  · 等级：必需阶段失败 → ERROR（→ partial）；辅助阶段/口径提示 → WARNING（不降级）；
  · 核心计算链本身失败 → 400（不会产出"failed"响应体）。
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
import app.service as service  # noqa: E402
import services.safety as safety_mod  # noqa: E402
from services.diagnostics import CalculationDiagnostics  # noqa: E402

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


def codes(j, severity=None):
    return [d.get("code") for d in (j.get("diagnostics") or [])
            if severity is None or d.get("severity") == severity]


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    # ================================================================
    # 0. 诊断容器自身的语义（纯单元）
    # ================================================================
    d = CalculationDiagnostics()
    ok(d.status == "complete" and d.ok is True, "空诊断 → complete")
    d.add("INFO_X", "INFO", "s1", "只是说明")
    d.add("WARN_X", "WARNING", "s2", "只是提示")
    ok(d.status == "complete", "只有 INFO/WARNING → 仍 complete（不降级）", d.status)
    d.add("ERR_X", "ERROR", "s3", "阶段失败")
    ok(d.status == "partial" and d.ok is False, "出现 ERROR → partial / ok=false", d.status)
    ok(d.stages().get("s3") == "error", "ERROR 把该阶段标成 error", d.stages())
    d.add("FATAL_X", "FATAL", "s4", "不可用")
    ok(d.status == "failed" and d.stages().get("s4") == "failed", "FATAL → failed", d.status)
    try:
        d.add("BAD", "CRITICAL", "s5", "x")
        raised = False
    except ValueError:
        raised = True
    ok(raised, "未知 severity 拒绝（只允许 INFO/WARNING/ERROR/FATAL）")

    # ================================================================
    # 1. 完整结果：S1 基准 → complete / ok=true / 无 ERROR
    # ================================================================
    r = post(client, body())
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is True and j.get("calculation_status") == "complete",
       "S1 → complete / ok=true", (r.status_code, j.get("calculation_status"), j.get("ok")))
    ok((j.get("diagnostics") or []) == [d for d in (j.get("diagnostics") or [])
                                        if d.get("severity") == "INFO"]
       and not [d for d in (j.get("diagnostics") or [])
                if d.get("severity") in ("WARNING", "ERROR", "FATAL")],
       "S1 无 WARNING/ERROR 诊断（只允许 INFO：力学平衡残差等）",
       [d.get("code") for d in (j.get("diagnostics") or []) if d.get("severity") != "INFO"])
    stg = (j.get("meta") or {}).get("stages") or {}
    for need in ("input_validation", "bearing_reaction", "torque_diagram", "stress",
                 "material_properties", "safety_factors", "notch_setup", "diagrams"):
        ok(stg.get(need) == "ok", f"meta.stages.{need} == ok", stg.get(need))
    ok(stg.get("spectrum") == "skipped", "未启用载荷谱 → stages.spectrum=skipped", stg.get("spectrum"))
    ok((j.get("meta") or {}).get("diagnostic_errors") == 0, "meta.diagnostic_errors=0",
       (j.get("meta") or {}).get("diagnostic_errors"))

    # ================================================================
    # 2. 必需阶段失败：安全系数链抛异常 → partial（不再 ok=true）
    # ================================================================
    orig_sf = service.run_safety_factors

    def boom_sf(**kwargs):
        raise RuntimeError("模拟安全系数链异常")

    service.run_safety_factors = boom_sf
    try:
        r = post(client, body())
    finally:
        service.run_safety_factors = orig_sf
    j = r.json()
    ok(r.status_code == 200, "安全系数失败仍返回 200（核心结果保留）", r.status_code)
    ok(j.get("ok") is False and j.get("calculation_status") == "partial",
       "安全系数失败 → ok=false / partial", (j.get("ok"), j.get("calculation_status")))
    ok("SAFETY_FACTORS_FAILED" in codes(j, "ERROR"), "diagnostics 含 SAFETY_FACTORS_FAILED/ERROR",
       j.get("diagnostics"))
    ent = next((x for x in (j.get("diagnostics") or []) if x.get("code") == "SAFETY_FACTORS_FAILED"), {})
    ok(ent.get("stage") == "safety_factors", "诊断 stage=safety_factors", ent)
    ok("模拟安全系数链异常" in (ent.get("message") or ""), "诊断 message 带上原始原因",
       ent.get("message"))
    ok(any("安全系数计算失败" in w for w in (j.get("warnings") or [])),
       "warnings 仍保留人类可读文本", (j.get("warnings") or [])[:2])
    ok(isinstance(j.get("results"), dict) and len(j["results"]) > 50,
       "核心 results 仍在（没有整份丢弃）", len(j.get("results") or {}))
    ok((j.get("safety_factors") or {}) == {}, "本次 safety_factors 为空（没有可信疲劳结果）",
       len(j.get("safety_factors") or {}))
    ok((j.get("meta") or {}).get("stages", {}).get("safety_factors") == "error",
       "meta.stages.safety_factors=error", (j.get("meta") or {}).get("stages", {}).get("safety_factors"))

    # ================================================================
    # 3. 缺口设置失败 → NOTCH_SETUP_FAILED（明确标注校核截面未参与计算）
    # ================================================================
    orig_apply = safety_mod.apply_notch_settings

    def fake_apply(calc, data, errors=None):
        if errors is not None:
            errors.append("平键设置失败: 模拟越界（测试注入）")
        return orig_apply(calc, data, errors=errors)

    safety_mod.apply_notch_settings = fake_apply
    try:
        r = post(client, body())
    finally:
        safety_mod.apply_notch_settings = orig_apply
    j = r.json()
    ok(j.get("ok") is False and j.get("calculation_status") == "partial",
       "缺口设置失败 → partial", (j.get("ok"), j.get("calculation_status")))
    ok("NOTCH_SETUP_FAILED" in codes(j, "ERROR"), "diagnostics 含 NOTCH_SETUP_FAILED/ERROR",
       j.get("diagnostics"))
    ent = next((x for x in (j.get("diagnostics") or []) if x.get("code") == "NOTCH_SETUP_FAILED"), {})
    ok(ent.get("stage") == "notch_setup", "诊断 stage=notch_setup", ent.get("stage"))
    ok("未参与本次安全系数计算" in (ent.get("message") or ""),
       "诊断明确标注该校核截面未参与计算", (ent.get("message") or "")[-40:])
    ok(any("缺口/连接设置失败" in w for w in (j.get("warnings") or [])),
       "warnings 保留【结果不完整】缺口设置失败文本", (j.get("warnings") or [])[:2])

    # ================================================================
    # 4. 齿轮带重叠（几何上不可能）→ ERROR → partial
    # ================================================================
    b = body()
    g2 = dict(b["gears"][0]); g2["name"] = "齿轮2"; g2["position"] = b["gears"][0]["position"]
    b["gears"] = b["gears"] + [g2]
    r = post(client, b)
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is False and j.get("calculation_status") == "partial",
       "齿轮带重叠 → partial", (r.status_code, j.get("calculation_status")))
    ok("GEAR_BAND_OVERLAP" in codes(j, "ERROR"), "diagnostics 含 GEAR_BAND_OVERLAP/ERROR",
       codes(j))
    ok(any("齿轮带重叠" in w for w in (j.get("warnings") or [])), "warnings 含齿轮带重叠", "")

    # ================================================================
    # 5. 载荷谱失败 → 请求的校核没做出来 → ERROR / partial
    # ================================================================
    orig_sp = service.run_spectrum

    def boom_sp(*a, **k):
        raise RuntimeError("模拟谱异常")

    b = body()
    b["spectrum"] = {"enabled": True, "bins": [
        {"label": "满载", "k_torque": 1.0, "k_force": 1.0, "k_axial": 1.0}]}
    service.run_spectrum = boom_sp
    try:
        r = post(client, b)
    finally:
        service.run_spectrum = orig_sp
    j = r.json()
    ok(j.get("ok") is False and j.get("calculation_status") == "partial",
       "载荷谱失败 → partial", (j.get("ok"), j.get("calculation_status")))
    ok("SPECTRUM_FAILED" in codes(j, "ERROR"), "diagnostics 含 SPECTRUM_FAILED/ERROR", codes(j))
    ok((j.get("spectrum") or {}) == {}, "spectrum 结果为空（没有伪装成已算）",
       list((j.get("spectrum") or {}))[:3])

    # ================================================================
    # 6. 图表失败 → 辅助阶段 → WARNING，不降级
    # ================================================================
    orig_dg = service.build_diagrams

    def boom_dg(*a, **k):
        raise RuntimeError("模拟图表异常")

    service.build_diagrams = boom_dg
    try:
        r = post(client, body())
    finally:
        service.build_diagrams = orig_dg
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is True and j.get("calculation_status") == "complete",
       "图表失败不降级（辅助阶段 → 仍 complete）", (j.get("ok"), j.get("calculation_status")))
    ok("DIAGRAMS_FAILED" in codes(j, "WARNING"), "diagnostics 含 DIAGRAMS_FAILED/WARNING", codes(j))
    ok(any("图表数据计算失败" in w for w in (j.get("warnings") or [])), "warnings 含图表失败", "")

    # ================================================================
    # 7. 用户口径提示（WARNING，不降级）：未声明键 / 齿轮座未声明连接
    # ================================================================
    b = body()
    b["notch"]["connections"] = []
    r = post(client, b)
    j = r.json()
    ok(j.get("calculation_status") == "complete" and j.get("ok") is True,
       "未声明任何键（connections=[]）→ 仍 complete（口径选择，不降级）",
       (j.get("calculation_status"), j.get("ok")))
    ok("NO_KEY_DECLARED" in codes(j, "WARNING"), "diagnostics 含 NO_KEY_DECLARED/WARNING",
       codes(j))
    ent = next((x for x in (j.get("diagnostics") or []) if x.get("code") == "NO_KEY_DECLARED"), {})
    ok("扭转" in (ent.get("message") or ""), "NO_KEY_DECLARED 说明扭转校核不具意义",
       ent.get("message"))

    b = body()
    g2 = dict(b["gears"][0]); g2["name"] = "齿轮2"; g2["position"] = 80.0
    b["gears"] = b["gears"] + [g2]
    r = post(client, b)
    j = r.json()
    ok("GEAR_SEAT_NO_CONNECTION" in codes(j, "WARNING"),
       "双齿轮未声明齿轮座连接 → GEAR_SEAT_NO_CONNECTION/WARNING", codes(j))
    ok(j.get("calculation_status") == "complete",
       "双齿轮（各自 7.5kW 超输入只有 WARNING）仍 complete", j.get("calculation_status"))

    # ================================================================
    # 8. 核心计算链失败 → 400（不返回"failed"结果体）
    # ================================================================
    orig_core = service.run_core

    def boom_core(*a, **k):
        raise ValueError("扭矩图 计算失败: 模拟核心异常")

    service.run_core = boom_core
    try:
        r = post(client, body())
    finally:
        service.run_core = orig_core
    j = r.json()
    ok(r.status_code == 400 and j.get("ok") is False and "errors" in j,
       "核心链失败 → 400 结构化错误（不是 200/partial 结果体）", (r.status_code, str(j)[:120]))
    ok("模拟核心异常" in json.dumps(j, ensure_ascii=False), "400 文案带失败原因", str(j)[:160])

    # ================================================================
    # 9. 前端必须显著标注不完整结果（静态检查模板/脚本接线）
    # ================================================================
    html = open(os.path.join(REPO, "frontend", "index.html"), encoding="utf-8").read()
    appjs = open(os.path.join(REPO, "frontend", "app.js"), encoding="utf-8").read()
    ok("calculation_status === 'partial'" in html and "partialErrors" in html,
       "index.html 有 partial 横幅（绑定 partialErrors）")
    ok("partialErrors: function" in appjs, "app.js 定义 partialErrors 计算属性")
    ok('calculation_status === "partial"' in appjs, "app.js calculate() 识别 partial（不当成硬错误）")

    print(f"\n[计算完整性诊断] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
