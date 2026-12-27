# backend/app/provenance.py
"""计算追溯信息（SC-018 / 2026-12-27）

每次计算返回 `meta.provenance`，并落一份完整报告文件（输入快照 + 追溯信息 +
结果），使"将来用同一版本的计算核心重现历史结果"成为可能：

  · 版本：软件版本 / 计算核心版本 / 材料数据库版本 / FEM 版本 / DIN 标准（**未核对的
    版本号一律写 📝待核**——仓库里没有标准原文，不凭经验填）；
  · 追溯：result_id（唯一）+ computed_at（UTC ISO）+ request_id（与日志 rid 对齐）+
    input_hash（输入 JSON 的 sha256）；
  · 结果：warnings / diagnostics / 危险截面（按 SF 升序）都随报告存盘；
  · 报告文件：`$SHAFTCALC_REPORT_DIR/<result_id>.json`（默认 ~/.cache/shaftcalc/reports），
    只留最近 `SHAFTCALC_REPORT_KEEP`（默认 200）份；`GET /api/report/{id}` 可取回。

环境变量：
  SHAFTCALC_REPORT_DIR    报告目录（默认 ~/.cache/shaftcalc/reports）
  SHAFTCALC_REPORT_KEEP   保留份数（默认 200；0 = 不落盘，只在响应里给追溯块）
  SHAFTCALC_REPORT_STORE  0 = 关闭落盘（默认 1）
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import uuid

APP_VERSION = "0.2.0"                    # 与 main.SERVICE_VERSION 同步（门 52 校验一致）
CORE_VERSION = "din743-core-2026.12.27"
FEM_VERSION_FALLBACK = "v3.3-din509-nett-pv"

# DIN 标准依据：**版本号/表号一律待核**（仓库没有标准原文；见 docs/DIN743公式与代码映射表.md）
DIN_STANDARDS = [
    {"code": "DIN 743-1", "edition": "📝待核", "scope": "轴强度计算：总则/安全系数口径"},
    {"code": "DIN 743-2", "edition": "📝待核", "scope": "缺口效应与疲劳极限（α、Kσ/τ）"},
    {"code": "DIN 743-3", "edition": "📝待核", "scope": "材料强度（σ_B、σ_S、疲劳极限表）"},
    {"code": "DIN 743-4", "edition": "📝待核", "scope": "载荷谱 / 损伤累积"},
    {"code": "DIN 509-E/F", "edition": "📝待核", "scope": "退刀槽（undercut）尺寸"},
]


def report_dir() -> str:
    return os.path.expanduser(os.environ.get("SHAFTCALC_REPORT_DIR")
                              or "~/.cache/shaftcalc/reports")


def _keep() -> int:
    try:
        return int(os.environ.get("SHAFTCALC_REPORT_KEEP") or 200)
    except ValueError:
        return 200


def _store_enabled() -> bool:
    return os.environ.get("SHAFTCALC_REPORT_STORE", "1") != "0" and _keep() > 0


def input_hash(req) -> str:
    """输入 JSON 的 sha256（键排序、不依赖字段顺序）。legacy_params 原样纳入。"""
    try:
        data = req.model_dump(mode="json")
    except Exception:  # noqa: BLE001
        data = {}
    blob = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _fem_version() -> str:
    try:
        from app import fem_service
        return fem_service.FEM_VERSION
    except Exception:  # noqa: BLE001
        return FEM_VERSION_FALLBACK


def _fem_mesh() -> dict:
    """FEM 网格设置（SC-018 清单「FEM 版本及网格设置」）。

    数值取自 fem_service 的常量（单一来源）；取不到时给 None —— 不猜。
    """
    try:
        from app import fem_service
        return {"lc_in_div": float(fem_service.MESH_LC_IN_DIV), "layers": 8,
                "lc_far_rule": "max(4.0, 0.22 * 2R)",
                "element": "C3D10（十节点四面体）",
                "model": "半周(180°)回转局部 3D（fem_local.build_mesh）"}
    except Exception:  # noqa: BLE001
        return {"lc_in_div": None, "layers": None, "lc_far_rule": None,
                "element": None, "model": None}


def critical_sections(safety: dict, top: int = 5) -> list:
    """危险截面 = 安全系数最小的前 N 个（按 SF 升序；SF 为 inf 的排最后）。"""
    rows = []
    for key, v in (safety or {}).items():
        if not isinstance(v, dict):
            continue
        sf = v.get("SF")
        try:
            sf_f = float(sf)
        except (TypeError, ValueError):
            sf_f = float("inf")
        rows.append({
            "key": key, "position": v.get("position"), "diameter": v.get("diameter"),
            "SF": sf, "SB": v.get("SB"), "type": v.get("type") or v.get("notch_type"),
            "sf_sort": sf_f,
        })
    rows.sort(key=lambda r: r["sf_sort"])
    for r in rows:
        r.pop("sf_sort", None)
    # SF/SB 可能是 inf（零应力截面）—— 必须与响应同一口径转成 "inf" 字符串，
    # 否则报告文件里落的是 JSON 非法的 Infinity，GET /api/report 读回会 500/400
    # （2026-12-27 实锤："Out of range float values are not JSON compliant: inf"）
    from services.serialize import plain
    return [plain(r) for r in rows[:top]]


def build(req, params, safety, warnings, diagnostics) -> dict:
    """构造追溯块（不含落盘）。"""
    from app.logging_setup import request_id_var
    from utils.material_data import MATERIAL_DB_VERSION
    rid = uuid.uuid4().hex[:12]
    return {
        "result_id": rid,
        "computed_at": datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds").replace("+00:00", "Z"),
        "software_version": APP_VERSION,
        "core_version": CORE_VERSION,
        "material_db_version": MATERIAL_DB_VERSION,
        "fem_version": _fem_version(),
        "fem_mesh": _fem_mesh(),
        "din_standards": DIN_STANDARDS,
        "input_hash": input_hash(req),
        "request_id": request_id_var.get("-"),
        "safety_factor_count": len(safety or {}),
        "warnings": warnings or [],
        "diagnostics": [d for d in (diagnostics or [])
                        if d.get("severity") in ("ERROR", "FATAL")],
        "critical_sections": critical_sections(safety or {}),
    }


def store(req, payload: dict, prov: dict) -> str:
    """把「输入快照 + 追溯信息 + 结果」写成报告文件；返回路径（失败返回 ""，不影响计算）。"""
    if not _store_enabled():
        return ""
    try:
        d = report_dir()
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "%s.json" % prov["result_id"])
        doc = {
            "format": "shaftcalc-report/1",
            "provenance": prov,
            "input": req.model_dump(mode="json"),
            "response": payload,
        }
        with open(path, "w", encoding="utf-8") as f:
            # allow_nan=False：宁可落盘失败（返回 "" + 告警）也不要写非法 JSON 的报告
            json.dump(doc, f, ensure_ascii=False, allow_nan=False)
        # 保留最近 KEEP 份（按 mtime 删最旧）
        keep = _keep()
        files = [os.path.join(d, x) for x in os.listdir(d) if x.endswith(".json")]
        if len(files) > keep:
            files.sort(key=lambda p: os.path.getmtime(p))
            for p in files[:len(files) - keep]:
                try:
                    os.remove(p)
                except OSError:
                    pass
        return path
    except Exception:  # noqa: BLE001  落盘失败不能影响计算结果
        return ""


def load(result_id: str):
    """按 result_id 读回报告（防路径穿越：只接受 12 位 hex）。"""
    import re
    if not re.fullmatch(r"[0-9a-f]{12}", result_id or ""):
        return None
    p = os.path.join(report_dir(), "%s.json" % result_id)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def recent(limit: int = 20) -> list:
    """最近 limit 份报告摘要（按 mtime 倒序）。只读文件头部信息，不返回完整结果。"""
    d = report_dir()
    if not os.path.isdir(d):
        return []
    files = [os.path.join(d, x) for x in os.listdir(d) if x.endswith(".json")]
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    out = []
    for p in files[:limit]:
        try:
            with open(p, encoding="utf-8") as f:
                doc = json.load(f)
        except Exception:  # noqa: BLE001
            continue
        prov = doc.get("provenance") or {}
        inp = doc.get("input") or {}
        shaft = inp.get("shaft") or {}
        out.append({
            "result_id": prov.get("result_id") or os.path.basename(p)[:-5],
            "computed_at": prov.get("computed_at"),
            "software_version": prov.get("software_version"),
            "core_version": prov.get("core_version"),
            "input_hash": prov.get("input_hash"),
            "power_kW": shaft.get("power_kW"),
            "speed_rpm": shaft.get("speed_rpm"),
            "segments": len(shaft.get("segments") or []),
            "warnings": len(prov.get("warnings") or []),
            "critical_sections": len(prov.get("critical_sections") or []),
            "file": os.path.basename(p),
        })
    return out
