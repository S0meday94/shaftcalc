# services/pipeline.py
"""
计算流水线

设计要点（对应《Web化改造设计文档》§3.1）：
  - 计算器是**有状态类**（setter 设输入、内部缓存中间结果），因此
    `CalculatorChain` 表示"一整套计算器实例"，Web 后端**每个请求新建一个**，绝不共享。
  - 本模块不导入 PyQt5 / matplotlib（由 tests/test_backend_purity.py 自动校验）。

流水线（与重构前 MainWindow.perform_all_calculations 步骤逐一对应）：
    normalize_loads → 补 o_* 位置 → 轴承受力点 → 齿轮参数 → 轴总长 →
    力与弯矩 → 轴向力 → 弯矩 → 扭矩图 → 轴向拉压分布 → 应力 → 材料属性
"""

from calculators.shaft_calculator import ShaftCalculator
from calculators.bearing_calculator import BearingCalculator
from calculators.force_calculator import ForceCalculator
from calculators.axial_force_calculator import AxialForceCalculator
from calculators.bending_calculator import calculate_forces_and_moments
from calculators.bending_moments import calculate_bending_moments
from calculators.stress_calculator import StressCalculator
from calculators.deflection_calculator import DeflectionCalculator
from notch.notch_and_concentration_calculator import NotchAndConcentrationCalculator
from models.load_model import normalize_loads
from utils.numeric import to_float


class CalculatorChain:
    """一整套计算器实例（一份链 = 一份可安全用于单个请求的状态）。"""

    def __init__(self):
        self.shaft_calculator = ShaftCalculator()
        self.bearing_calculator = BearingCalculator()
        self.force_calculator = ForceCalculator()
        self.axial_calculator = AxialForceCalculator()
        self.notch_calculator = NotchAndConcentrationCalculator()
        self.stress_calculator = StressCalculator()
        self.deflection_calculator = DeflectionCalculator()


def attach_legacy_positions(params):
    """补充中间位置变量（统一命名 o_XXX）。"""
    try:
        params['o_DE_bearing_mid'] = to_float(params['DE_bearing_pos'])
        params['o_NDE_bearing_mid'] = to_float(params['NDE_bearing_pos'])
        params['o_gear_force'] = to_float(params['gear_pos'])
        params['o_Ext_force_radial'] = to_float(params['Ext_force_radial_pos'])
        params['o_Ext_bending'] = to_float(params['Ext_bending_pos'])
    except (KeyError, ValueError) as e:
        raise ValueError(f"缺少或无效的位置参数: {e}")
    return params


def run_core(params, chain=None, diagnostics=None):
    """跑核心计算链，返回 (params, chain)。异常时抛 ValueError（不静默返回零值）。

    diagnostics（可选）：services.diagnostics.CalculationDiagnostics —— 每一步记录
    阶段状态（ok / error），供 P0-05 计算完整性契约使用；不传时行为与改动前一致。
    """
    chain = chain or CalculatorChain()

    def _stage(name, status):
        if diagnostics is not None:
            diagnostics.stage(name, status)

    # 1. 载荷列表归一化（建议① P1：只增加键，不改旧字段）
    params = normalize_loads(params)
    _stage("load_normalization", "ok")

    # 2. 补充中间位置变量
    params = attach_legacy_positions(params)
    _stage("legacy_positions", "ok")

    # 3. 计算轴承受力点
    try:
        bearing_force_pos = chain.bearing_calculator.calculate_bearing_force_positions(params)
        params.update(bearing_force_pos)  # 添加 o_DE_bearing_force 等
    except Exception as e:
        _stage("bearing_reaction", "error")
        raise ValueError(f"轴承受力点计算失败: {e}")
    _stage("bearing_reaction", "ok")

    # 4. 执行其他计算步骤（顺序必须与桌面版一致，否则浮点累加次序改变）
    steps = [
        (chain.force_calculator.calculate_gear_params, "齿轮参数", "gear_params"),
        (lambda p: {'total_length': chain.shaft_calculator.calculate_total_length_from_segments(p['shaft_segments'])}, "轴总长度", "total_length"),
        (calculate_forces_and_moments, "力和弯矩", "forces_and_moments"),
        (chain.axial_calculator.calculate_axial_forces, "轴向力", "axial_force"),
        (calculate_bending_moments, "弯矩计算", "bending_moments"),
        (chain.force_calculator.torque_diagram, "扭矩图", "torque_diagram"),
        (chain.force_calculator.tension_and_compression_forces, "轴向拉压力分布", "axial_stress_distribution"),
        (chain.stress_calculator.calculate_stresses, "应力计算", "stress"),
        (chain.shaft_calculator.shaft_material_properties, "材料属性计算", "material_properties"),
    ]

    for func, name, stage in steps:
        try:
            result = func(params)
            if isinstance(result, dict):
                params.update(result)
            else:
                # 如果函数不返回 dict（如 plot_bending_moments），跳过
                pass
        except Exception as e:
            _stage(stage, "error")
            raise ValueError(f"{name} 计算失败: {str(e)}")
        _stage(stage, "ok")

    return params, chain
