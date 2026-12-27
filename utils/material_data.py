# utils/material_data.py
# 材料数据表：键为原始缩写（如 "2C45"），值为力学参数字典
#
# SC-009（2026-12-27）：从"裸字典"升级为结构化材料数据库：
#   · MATERIALS        强度参数（σ_B/σ_S/σ_zdW/σ_bW/τ_tW，MPa）—— **数值一位未改**（金标锚）
#   · MATERIAL_METADATA 每条材料的标准 / 供货状态 / 热处理 / 数据来源 / 有效直径区间
#   · MATERIAL_DB_VERSION 数据库版本（随表内容变化递增，进 /api/materials 与 /api/materials/meta）
# 说明：标准号写的是**牌号所属的产品标准**（DIN EN 10083 系列）；强度数值的出处是
# DIN 743-3 材料表，但仓库里没有标准原文 → 具体表号/条款一律标 📝待核，不凭经验填。
MATERIAL_DB_VERSION = "2026.12.27"

MATERIALS = {
    "1C22": {"sigma_B": 500, "sigma_S": 340, "sigma_zdW": 200, "sigma_bW": 250, "tau_tW": 150},
    "1C25": {"sigma_B": 500, "sigma_S": 370, "sigma_zdW": 220, "sigma_bW": 275, "tau_tW": 165},
    "1C30": {"sigma_B": 600, "sigma_S": 400, "sigma_zdW": 240, "sigma_bW": 300, "tau_tW": 180},
    "1C35": {"sigma_B": 630, "sigma_S": 430, "sigma_zdW": 250, "sigma_bW": 315, "tau_tW": 190},
    "1C40": {"sigma_B": 650, "sigma_S": 460, "sigma_zdW": 260, "sigma_bW": 325, "tau_tW": 200},
    "1C45": {"sigma_B": 700, "sigma_S": 490, "sigma_zdW": 280, "sigma_bW": 350, "tau_tW": 210},
    "2C45": {"sigma_B": 700, "sigma_S": 490, "sigma_zdW": 280, "sigma_bW": 350, "tau_tW": 210},
    "1C50": {"sigma_B": 750, "sigma_S": 520, "sigma_zdW": 300, "sigma_bW": 375, "tau_tW": 220},
    "(1C60)": {"sigma_B": 850, "sigma_S": 580, "sigma_zdW": 340, "sigma_bW": 425, "tau_tW": 250},
    "46Cr2": {"sigma_B": 900, "sigma_S": 650, "sigma_zdW": 360, "sigma_bW": 450, "tau_tW": 270},
    "41Cr4": {"sigma_B": 1000, "sigma_S": 800, "sigma_zdW": 400, "sigma_bW": 500, "tau_tW": 300},
    "34CrMo4": {"sigma_B": 1000, "sigma_S": 800, "sigma_zdW": 400, "sigma_bW": 500, "tau_tW": 300},
    "42CrMo4": {"sigma_B": 1100, "sigma_S": 900, "sigma_zdW": 440, "sigma_bW": 550, "tau_tW": 330},
    "50CrMo4": {"sigma_B": 1100, "sigma_S": 900, "sigma_zdW": 440, "sigma_bW": 550, "tau_tW": 330},
    "36CrNiMo4": {"sigma_B": 1100, "sigma_S": 900, "sigma_zdW": 440, "sigma_bW": 550, "tau_tW": 330},
    "30CrNiMo8": {"sigma_B": 1250, "sigma_S": 1050, "sigma_zdW": 500, "sigma_bW": 625, "tau_tW": 375},
    "34CrNiMo6": {"sigma_B": 1200, "sigma_S": 1000, "sigma_zdW": 480, "sigma_bW": 600, "tau_tW": 360},
}

# 一条材料记录必须齐备的强度参数（MPa），全部要求 > 0
MATERIAL_REQUIRED_KEYS = ("sigma_B", "sigma_S", "sigma_zdW", "sigma_bW", "tau_tW")

# 数据来源说明（所有内置材料共用；不是实测值，是标准表值）
_SRC = "项目内置表：按 DIN 743-3 材料强度表整理（表号/条款 📝待核，见 docs/DIN743公式与代码映射表.md）"

# 结构化元数据：标准 / 供货状态 / 热处理状态 / 数据来源 / 有效直径区间(mm)
#   · d_eff_min / d_eff_max：该组强度数值的**有效直径区间**（DIN 743-3 表格行的适用范围）。
#     超出上限时服务端给 WARNING（MATERIAL_DIA_OUT_OF_RANGE），不阻断。
#   · 前缀 1 = 正火(+N) / 2 = 调质(+QT)，与牌号表的命名习惯一致。
MATERIAL_METADATA = {
    "1C22": {"standard": "DIN EN 10083-2 C22", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "1C25": {"standard": "DIN EN 10083-2 C25", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "1C30": {"standard": "DIN EN 10083-2 C30", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "1C35": {"standard": "DIN EN 10083-2 C35", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "1C40": {"standard": "DIN EN 10083-2 C40", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "1C45": {"standard": "DIN EN 10083-2 C45", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "2C45": {"standard": "DIN EN 10083-2 C45", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "1C50": {"standard": "DIN EN 10083-2 C50", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
             "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC},
    "(1C60)": {"standard": "DIN EN 10083-2 C60", "delivery_state": "热轧/控轧", "heat_treatment": "正火 (+N)",
               "d_eff_min": 16.0, "d_eff_max": 250.0, "source": _SRC,
               "note": "代号带括号 = 该牌号在原表中为条件性给出，选用前请核对标准原文"},
    "46Cr2": {"standard": "DIN EN 10083-2 46Cr2", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
              "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "41Cr4": {"standard": "DIN EN 10083-2 41Cr4", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
              "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "34CrMo4": {"standard": "DIN EN 10083-2 34CrMo4", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
                "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "42CrMo4": {"standard": "DIN EN 10083-2 42CrMo4", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
                "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "50CrMo4": {"standard": "DIN EN 10083-2 50CrMo4", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
                "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "36CrNiMo4": {"standard": "DIN EN 10083-2 36CrNiMo4", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
                  "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "30CrNiMo8": {"standard": "DIN EN 10083-2 30CrNiMo8", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
                  "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
    "34CrNiMo6": {"standard": "DIN EN 10083-2 34CrNiMo6", "delivery_state": "热轧/控轧", "heat_treatment": "调质 (+QT)",
                  "d_eff_min": 16.0, "d_eff_max": 160.0, "source": _SRC},
}

# 元数据必须齐备的字段（值必须是非空字符串 / 合理区间）
MATERIAL_META_KEYS = ("standard", "delivery_state", "heat_treatment", "source")


def get_material_properties(material_code):
    return MATERIALS.get(material_code)


def get_material_metadata(material_code):
    return MATERIAL_METADATA.get(material_code)


def get_all_material_codes():
    return list(MATERIALS.keys())


def get_material_db_info():
    """材料库版本信息（/api/materials/meta 用）。"""
    return {
        "db_version": MATERIAL_DB_VERSION,
        "count": len(MATERIALS),
        "codes": list(MATERIALS.keys()),
        "standard_basis": "DIN EN 10083 系列牌号 + DIN 743-3 强度表（表号/条款📝待核）",
        "source_note": _SRC,
        "d_eff_range_applied": True,
    }


def validate_materials_table():
    """自检内置材料库：每条记录 5 个强度参数都必须存在且 > 0、σ_S ≤ σ_B，
    且**元数据齐备**（标准/供货状态/热处理/来源/有效直径区间），版本号非空。

    返回 [(材料代号, 问题描述)]；空列表 = 材料库自洽。供测试（门 37/44）与
    /api/materials 启动自检使用（见 backend/app/main.py）。
    """
    problems = []
    if not isinstance(MATERIAL_DB_VERSION, str) or not MATERIAL_DB_VERSION.strip():
        problems.append(("<db>", "MATERIAL_DB_VERSION 缺失或为空"))
    for code, props in MATERIALS.items():
        if not isinstance(props, dict):
            problems.append((code, "材料记录不是字典"))
            continue
        for key in MATERIAL_REQUIRED_KEYS:
            val = props.get(key)
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                problems.append((code, f"缺少数值型参数 {key}"))
            elif not val > 0:
                problems.append((code, f"参数 {key}={val} 必须 > 0"))
        sb, ss = props.get("sigma_B"), props.get("sigma_S")
        if isinstance(sb, (int, float)) and isinstance(ss, (int, float)) and ss > sb:
            problems.append((code, f"σ_S={ss} 不得大于 σ_B={sb}"))
        # ---- SC-009：元数据齐备性 ----
        meta = MATERIAL_METADATA.get(code)
        if not isinstance(meta, dict):
            problems.append((code, "缺少 MATERIAL_METADATA 元数据"))
            continue
        for key in MATERIAL_META_KEYS:
            v = meta.get(key)
            if not isinstance(v, str) or not v.strip():
                problems.append((code, f"元数据 {key} 缺失或为空"))
        dmin, dmax = meta.get("d_eff_min"), meta.get("d_eff_max")
        if not isinstance(dmin, (int, float)) or not isinstance(dmax, (int, float)):
            problems.append((code, "元数据 d_eff_min/d_eff_max 缺失"))
        elif not (0 < dmin < dmax):
            problems.append((code, f"有效直径区间非法: [{dmin}, {dmax}]"))
    for code in MATERIAL_METADATA:
        if code not in MATERIALS:
            problems.append((code, "元数据里有、强度表里没有（孤儿条目）"))
    return problems
