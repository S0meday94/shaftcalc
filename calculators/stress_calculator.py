# stress calculator.py

import numpy as np
import math
from calculators.shaft_calculator import ShaftCalculator
from calculators.force_calculator import ForceCalculator
from calculators.axial_force_calculator import AxialForceCalculator
from calculators.bending_moments import calculate_bending_moments, compute_bending_curves
from notch.notch_and_concentration_calculator import compute_undercut_geometry


import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.stress_calculator")

def combined_mean_stress(sigma_sum, tau_tm):
    """组合平均应力（拉压+弯曲平均正应力 σ_sum、扭转平均剪应力 τ_tm）→ (H, sigma_mv, tau_mv)。

    口径（2026-12-27 用户裁定「改」）：**带符号 von Mises**
        sigma_mv = sign(σ_sum) · sqrt(σ_sum² + 3·τ_tm²)     （σ_sum < 0 取负；σ_sum = 0 取正）
        tau_mv   = sigma_mv / √3 （σ_mv ≥ 0），否则 0（沿用原下游约定）

    作废旧式（仅留档，勿恢复）：原来 σ_sum<0 时用
        H = σ³/|σ| + 3τ²  →  σ_mv = sign(H)·sqrt(|H|)
    即 |H| = σ² − 3τ²、幅值 √(σ²−3τ²) —— 扭转反而**减小**压缩等效应力，
    且 3τ²>σ² 时把压缩状态算成正的；τ=0 时还得 √(σ²)=|σ| 只在纯压缩巧合正确。
    H 仍按原式算出，只作为诊断字段回显（不再参与 σ_mv 取值）。
    """
    if sigma_sum != 0:
        H = (sigma_sum**3) / abs(sigma_sum) + 3 * tau_tm**2
    else:
        H = 0.0
    sigma_vm = math.sqrt(sigma_sum**2 + 3 * tau_tm**2)
    sigma_mv = -sigma_vm if sigma_sum < 0 else sigma_vm
    if sigma_mv < 0:
        tau_mv = 0.0
    else:
        tau_mv = sigma_mv / math.sqrt(3)
    return H, sigma_mv, tau_mv

class StressCalculator:
    def __init__(self):
        self.stress_results = []
        self.shaft_calculator = ShaftCalculator()
        self.force_calculator = ForceCalculator()
        
        # 新增：密集弯矩数据缓存
        self.dense_bending_data = None
        self.last_params_hash = None  # 用于检测参数变化
        
    def _get_transverse_hole_at_position(self, position, params):
        """
        检查指定位置是否有横向销孔
        
        参数:
        position: 位置 (mm)
        params: 参数字典
        
        返回:
        如果有销孔，返回销孔直径；否则返回0
        """
        # 从参数中获取横向销孔信息
        # ⚠️ 统一字段名：全项目（schemas/service/notch_setup/shaft_calculator/前端）都是
        #    `trans_hole_pos` / `trans_hole_r`；这里原写作 transverse_hole_*，于是
        #    结构化 API 传了销孔参数、应力计算却永远读到 0 → 销孔处从不用净截面属性。
        #    旧参数名保留为回退（legacy_params 里的历史工程文件用 transverse_hole_*）。
        trans_hole_pos = params.get('trans_hole_pos', params.get('transverse_hole_pos', 0.0))
        trans_hole_r = params.get('trans_hole_r', params.get('transverse_hole_r', 0.0))
        
        # 检查位置是否在销孔位置附近（容差1mm）
        if abs(position - trans_hole_pos) <= 1.0 and trans_hole_r > 0:
            return trans_hole_r * 2  # 返回销孔直径
        else:
            return 0.0

    def _get_splined_key_at_position(self, position, params):
        """
        检查指定位置是否有花键
        
        参数:
        position: 位置 (mm)
        params: 参数字典
        
        返回:
        如果有花键，返回花键小径；否则返回0
        """
        # 从参数中获取花键信息
        splined_key_pos = params.get('splined_key_pos', 0.0)
        splined_key_d = params.get('splined_key_d', 0.0)
        splined_key_len = params.get('splined_key_len', 0.0)
        
        # 检查花键参数是否有效
        if splined_key_d <= 0 or splined_key_len <= 0:
            return 0.0
        
        # 计算花键的起始和结束位置
        splined_start = splined_key_pos - splined_key_len / 2.0
        splined_end = splined_key_pos + splined_key_len / 2.0
        
        # 检查位置是否在花键长度范围内（包含容差1mm）
        if splined_start - 1.0 <= position <= splined_end + 1.0:
            # 输出debug信息
            log.debug(f"[DEBUG] 花键位置检测: 位置={position:.2f}mm, 花键范围={splined_start:.2f}-{splined_end:.2f}mm, 小径={splined_key_d}mm")
            return splined_key_d  # 返回花键小径
        else:
            return 0.0

    def _get_u_notch_at_position(self, position, params):
        """
        检查指定位置是否有U型缺口
        
        参数:
        position: 位置 (mm)
        params: 参数字典
        
        返回:
        如果有U型缺口，返回缺口参数元组 (t, r)；否则返回 (0, 0)
        """
        # 从参数中获取U型缺口信息
        u_notch_pos = params.get('u_notch_pos', 0.0)
        u_notch_t = params.get('u_notch_t', 0.0)
        u_notch_r = params.get('u_notch_r', 0.0)
        
        # 检查位置是否在U型缺口位置附近（容差1mm）
        if abs(position - u_notch_pos) <= 1.0 and u_notch_t > 0 and u_notch_r > 0:
            return (u_notch_t, u_notch_r)
        else:
            return (0.0, 0.0)

    def _get_v_notch_at_position(self, position, params):
        """
        检查指定位置是否有V型缺口
        
        参数:
        position: 位置 (mm)
        params: 参数字典
        
        返回:
        如果有V型缺口，返回缺口深度t；否则返回0
        """
        # 从参数中获取V型缺口信息
        v_notch_pos = params.get('v_notch_pos', 0.0)
        v_notch_t = params.get('v_notch_t', 0.0)
        
        # 检查位置是否在V型缺口位置附近（容差1mm）
        if abs(position - v_notch_pos) <= 1.0 and v_notch_t > 0:
            return v_notch_t
        else:
            return 0.0

    def _get_rect_notch_at_position(self, position, params):
        """
        检查指定位置是否有矩形缺口
        
        参数:
        position: 位置 (mm)
        params: 参数字典
        
        返回:
        如果有矩形缺口，返回缺口参数元组 (t, m)；否则返回 (0, 0)
        """
        # 从参数中获取矩形缺口信息
        rect_notch_pos = params.get('rect_notch_pos', 0.0)
        rect_notch_t = params.get('rect_notch_t', 0.0)
        rect_notch_m = params.get('rect_notch_m', 0.0)
        
        # 检查位置是否在矩形缺口位置附近（容差1mm）
        if abs(position - rect_notch_pos) <= 1.0 and rect_notch_t > 0 and rect_notch_m > 0:
            return (rect_notch_t, rect_notch_m)
        else:
            return (0.0, 0.0)

    def calculate_stresses(self, params):
        """
        计算轴各位置的应力分布
        """
        self.stress_results = []
        self.last_params = params  # 保存参数供get_stress_summary使用
        
        # 新增：获取密集弯矩数据
        self._load_dense_bending_data(params)
        
        # 获取轴段信息
        shaft_segments = params.get('shaft_segments', [])
        if not shaft_segments:
            return self.stress_results
            
        # 计算轴段截面属性（传缺口参数：销孔/花键/缺口位置也要有净截面条目）
        section_properties = self.shaft_calculator.calculate_shaft_section_properties(shaft_segments, params)
        
        # 退刀槽净截面：净直径 = 槽底直径 d_notch = d_small - 2*t1
        # （几何口径的唯一事实来源在 notch.compute_undercut_geometry，别在此复制查表逻辑）
        undercut_by_pos = {}
        for _u in compute_undercut_geometry(shaft_segments, params.get('undercut_standard', 'DIN509E')):
            undercut_by_pos[float(_u['position'])] = _u
        
        # 获取弯矩计算结果（如果参数不完整，使用默认值）
        try:
            bending_moments = calculate_bending_moments(params)
        except (KeyError, ValueError) as e:
            log.debug(f"[WARNING] 弯矩计算失败: {e}，使用默认值")
            bending_moments = {}
        
        # 获取扭矩分布
        try:
            torque_result = self.force_calculator.torque_diagram(params)
            torque_value = torque_result.get('torque_value', 0.0)
            torque_start = torque_result.get('torque_start', 0.0)
            torque_end = torque_result.get('torque_end', 0.0)
            torque_func = torque_result.get('torque_func', None)
            
            # 输出调试信息
            log.debug(f"[DEBUG] 扭矩计算结果:")
            log.debug(f"  最大扭矩值: {torque_value:.2f} N·m")
            log.debug(f"  扭矩范围: {torque_start:.1f} - {torque_end:.1f} mm")
            log.debug(f"  是否包含插值函数: {'是' if torque_func else '否'}")
            
        except (KeyError, ValueError) as e:
            log.debug(f"[WARNING] 扭矩计算失败: {e}，使用默认值")
            torque_value = 0.0
            torque_start = 0.0
            torque_end = 0.0
            torque_func = None
        
        # 获取轴向力分布
        try:
            axial_force_segments = self.force_calculator.tension_and_compression_forces(params)
        except (KeyError, ValueError) as e:
            log.debug(f"[WARNING] 轴向力计算失败: {e}，使用默认值")
            axial_force_segments = []
        
        # 计算总长度
        total_length = sum(seg['length'] for seg in shaft_segments)
        
        # 生成密集位置点用于计算，确保包含所有轴段端点
        # 首先收集所有轴段端点位置
        junction_positions = [0.0]  # 起点
        current_pos = 0.0
        for seg in shaft_segments:
            current_pos += seg['length']
            junction_positions.append(current_pos)
        
        # 生成密集点，并确保包含所有轴段端点
        base_positions = np.linspace(0, total_length, 10000)
        
        # 合并基础位置点和轴段端点，并去重排序
        all_positions = np.unique(np.concatenate([base_positions, junction_positions]))
        
        # 确保位置点按顺序排列
        positions = np.sort(all_positions)
        
        for pos in positions:
            # 确定当前轴段
            current_segment = None
            segment_start = 0.0
            for seg in shaft_segments:
                segment_end = segment_start + seg['length']
                if segment_start <= pos <= segment_end:
                    current_segment = seg
                    break
                segment_start = segment_end
                
            if not current_segment:
                continue
                
            # 获取截面属性
            section_prop = None
            for prop in section_properties:
                if prop['diameter'] == current_segment['diameter']:
                    section_prop = prop
                    break
                    
            if not section_prop:
                continue

            # 本位置实际使用的直径：默认取所在轴段直径；退刀槽位置改取**槽底净直径**
            d_entry = current_segment['diameter']

            # 检查是否有横向销孔
            hole_diameter = self._get_transverse_hole_at_position(pos, params)
            has_hole = hole_diameter > 0
            
            # 检查是否有花键
            splined_key_d = self._get_splined_key_at_position(pos, params)
            has_splined_key = splined_key_d > 0
            
            # 检查是否有U型缺口
            u_notch_params = self._get_u_notch_at_position(pos, params)
            has_u_notch = u_notch_params[0] > 0
            
            # 检查是否有V型缺口
            v_notch_t = self._get_v_notch_at_position(pos, params)
            has_v_notch = v_notch_t > 0
            
            # 检查是否有矩形缺口
            rect_notch_params = self._get_rect_notch_at_position(pos, params)
            has_rect_notch = rect_notch_params[0] > 0
            
            # 截面参数
            if has_hole:
                # 使用带销孔的截面属性
                hole_props = self.shaft_calculator._calculate_transverse_hole_section_properties(
                    section_prop['diameter'], hole_diameter
                )
                A = hole_props['area']
                W = hole_props['bending_section_modulus']
                Wp = hole_props['torsion_section_modulus']
                log.debug(f"[INFO] 在横向销孔位置 {pos} mm 使用销孔截面属性: 轴直径={section_prop['diameter']}mm, 销孔直径={hole_diameter}mm")
            elif has_splined_key:
                # 使用花键的截面属性
                # 获取花键的其他参数
                splined_key_z = params.get('splined_key_z', 0.0)
                splined_key_b = params.get('splined_key_b', 0.0)
                splined_key_len = params.get('splined_key_len', 0.0)
                splined_key_pos = params.get('splined_key_pos', 0.0)
                shaft_diameter = section_prop['diameter']
                
                # 输出详细的debug信息
                log.debug(f"[DEBUG] 花键参数检测 - 位置={pos:.2f}mm:")
                log.debug(f"  splined_key_pos={splined_key_pos}mm, splined_key_d={splined_key_d}mm")
                log.debug(f"  splined_key_z={splined_key_z}, splined_key_b={splined_key_b}mm")
                log.debug(f"  splined_key_len={splined_key_len}mm, shaft_diameter={shaft_diameter}mm")
                
                splined_props = self.shaft_calculator._calculate_splined_key_section_properties(
                    splined_key_d, splined_key_z, splined_key_b, shaft_diameter
                )
                A = splined_props['area']
                W = splined_props['bending_section_modulus']
                Wp = splined_props['torsion_section_modulus']
                log.debug(f"[INFO] 在花键位置 {pos} mm 使用花键截面属性: 花键小径={splined_key_d} mm, 齿数={splined_key_z}, 齿宽={splined_key_b} mm")
                log.debug(f"[DEBUG] 花键截面属性: A={A:.2f} mm², W={W:.2f} mm³, Wp={Wp:.2f} mm³")
            elif has_u_notch:
                # 使用U型缺口的截面属性
                u_notch_t, u_notch_r = u_notch_params
                u_notch_props = self.shaft_calculator._calculate_u_notch_section_properties(
                    section_prop['diameter'], u_notch_t, u_notch_r
                )
                A = u_notch_props['area']
                W = u_notch_props['bending_section_modulus']
                Wp = u_notch_props['torsion_section_modulus']
                log.debug(f"[INFO] 在U型缺口位置 {pos} mm 使用缺口截面属性: 轴直径={section_prop['diameter']}mm, 缺口深度={u_notch_t}mm, 圆角半径={u_notch_r}mm, 净直径={u_notch_props['net_diameter']:.2f}mm")
            elif has_v_notch:
                # 使用V型缺口的截面属性
                v_notch_props = self.shaft_calculator._calculate_v_notch_section_properties(
                    section_prop['diameter'], v_notch_t
                )
                A = v_notch_props['area']
                W = v_notch_props['bending_section_modulus']
                Wp = v_notch_props['torsion_section_modulus']
                log.debug(f"[INFO] 在V型缺口位置 {pos} mm 使用缺口截面属性: 轴直径={section_prop['diameter']}mm, 缺口深度={v_notch_t}mm, 净直径={v_notch_props['net_diameter']:.2f}mm")
            elif has_rect_notch:
                # 使用矩形缺口的截面属性
                rect_notch_t, rect_notch_m = rect_notch_params
                rect_notch_props = self.shaft_calculator._calculate_rect_notch_section_properties(
                    section_prop['diameter'], rect_notch_t, rect_notch_m
                )
                A = rect_notch_props['area']
                W = rect_notch_props['bending_section_modulus']
                Wp = rect_notch_props['torsion_section_modulus']
                log.debug(f"[INFO] 在矩形缺口位置 {pos} mm 使用缺口截面属性: 轴直径={section_prop['diameter']}mm, 缺口深度={rect_notch_t}mm, 缺口宽度={rect_notch_m}mm, 净直径={rect_notch_props['net_diameter']:.2f}mm")
            elif float(pos) in undercut_by_pos and undercut_by_pos[float(pos)]['d_notch'] > 0:
                # 退刀槽净截面：A/W/Wp 全部按槽底直径 d_notch = d_small - 2*t1 算
                # （与 U/V/矩形缺口的 d_net = d - 2t 同约定）
                _u = undercut_by_pos[float(pos)]
                _props = self.shaft_calculator.calculate_undercut_section_properties(
                    _u['d_small'], _u['t1'], current_segment.get('inner', 0.0) or 0.0)
                A = _props['area']
                W = _props['bending_section_modulus']
                Wp = _props['torsion_section_modulus']
                d_entry = _props['net_diameter']
                log.debug(f"[INFO] 在退刀槽位置 {pos} mm 使用净截面属性: 轴段直径={current_segment['diameter']}mm, "
                      f"小端={_u['d_small']}mm, 槽深 t1={_u['t1']}mm, 净直径={d_entry:.2f}mm")

            else:
                # 使用标准截面属性
                A = section_prop['area']  # 面积 (mm²)
                W = section_prop['bending_section_modulus']  # 抗弯截面系数 (mm³)
                Wp = section_prop['torsion_section_modulus']  # 抗扭截面系数 (mm³)

            
            
            # 计算弯矩分量
            # 从bending_moments.py获取各弯矩分量
            MFr = self._get_bending_moment_at_position(pos, bending_moments, params, 'FrM') * 1000.0  # 转换为N·mm
            B_extMxy = self._get_bending_moment_at_position(pos, bending_moments, params, 'B_extMxy') * 1000.0  # 转换为N·mm
            FR_extMxy = self._get_bending_moment_at_position(pos, bending_moments, params, 'FR_extMxy') * 1000.0  # 转换为N·mm
            
            # 计算总弯矩 (绝对值求和)
            M_total = abs(MFr) + abs(B_extMxy) + abs(FR_extMxy)
            
            # 计算扭矩
            if torque_func:
                # 使用插值函数计算扭矩（返回的是N·m，需要转换为N·mm）
                T = torque_func(pos) * 1000.0
                # 输出调试信息（仅在关键位置）
                if has_splined_key or abs(pos - torque_start) < 1.0 or abs(pos - torque_end) < 1.0:
                    log.debug(f"[DEBUG] 扭矩插值: 位置={pos:.2f}mm, 扭矩={torque_func(pos):.2f} N·m, 转换后={T:.1f} N·mm")
            else:
                # 回退到旧的矩形分布逻辑
                T = torque_value * 1000.0 if torque_start <= pos <= torque_end else 0.0 #转换为N·mm
            
            # 计算轴向力
            Fzd = self._get_axial_force_at_position(pos, axial_force_segments)
            
            # 获取应力类型和载荷系数参数
            axial_stress_type = params.get('axial_stress_type', '常量')
            torsion_stress_type = params.get('torsion_stress_type', '常量')
            bending_stress_type = params.get('bending_stress_type', '常量')
            Kzd = params.get('Kzd', 1.0)
            Kt = params.get('Kt', 1.0)
            Kb = params.get('Kb', 1.0)
            
            # 计算应力分量
            # 拉压应力 - 根据应力类型使用不同的计算公式
            if axial_stress_type == '常量':
                # 常量应力计算公式（默认）
                sigma_zdm = Fzd / A * Kzd if A > 0 else 0.0
                sigma_zda = 0 * 0.5 / A * Kzd if A > 0 else 0.0
                sigma_zdmax = Fzd / A * Kzd if A > 0 else 0.0
            elif axial_stress_type == '交变':
                # 交变应力计算公式（用户可手动修改）
                # 默认使用与常量相同的公式，用户可手动修改
                sigma_zdm = 0 / A * Kzd if A > 0 else 0.0
                sigma_zda = abs(Fzd) / A * Kzd if A > 0 else 0.0
                sigma_zdmax = Fzd / A * Kzd if A > 0 else 0.0
            elif axial_stress_type == '脉动':
                # 脉动应力计算公式（用户可手动修改）
                # 默认使用与常量相同的公式，用户可手动修改
                sigma_zdm = Fzd * 0.5 / A * Kzd if A > 0 else 0.0
                sigma_zda = abs(Fzd) * 0.5 / A * Kzd if A > 0 else 0.0
                sigma_zdmax = Fzd / A * Kzd if A > 0 else 0.0
            else:
                # 默认使用脉动应力计算公式
                sigma_zdm = Fzd * 0.5 / A * Kzd if A > 0 else 0.0
                sigma_zda = abs(Fzd) * 0.5 / A * Kzd if A > 0 else 0.0
                sigma_zdmax = Fzd / A * Kzd if A > 0 else 0.0
            
            # 扭转应力 - 根据应力类型使用不同的计算公式
            if torsion_stress_type == '常量':
                # 常量应力计算公式（默认）
                tau_tm = T / Wp * Kt if Wp > 0 else 0.0
                tau_ta = 0 * 0.5 / Wp * Kt if Wp > 0 else 0.0
                tau_tmax = T / Wp * Kt if Wp > 0 else 0.0
            elif torsion_stress_type == '交变':
                # 交变应力计算公式（用户可手动修改）
                # 默认使用与常量相同的公式，用户可手动修改
                tau_tm = 0 / Wp * Kt if Wp > 0 else 0.0
                tau_ta = abs(T) / Wp * Kt if Wp > 0 else 0.0
                tau_tmax = T / Wp * Kt if Wp > 0 else 0.0
            elif torsion_stress_type == '脉动':
                # 脉动应力计算公式（用户可手动修改）
                # 默认使用与常量相同的公式，用户可手动修改
                tau_tm = T * 0.5 / Wp * Kt if Wp > 0 else 0.0
                tau_ta = abs(T) * 0.5 / Wp * Kt if Wp > 0 else 0.0
                tau_tmax = T / Wp * Kt if Wp > 0 else 0.0
            else:
                # 默认使用脉动应力计算公式
                tau_tm = T * 0.5 / Wp * Kt if Wp > 0 else 0.0
                tau_ta = abs(T) * 0.5 / Wp * Kt if Wp > 0 else 0.0
                tau_tmax = T / Wp * Kt if Wp > 0 else 0.0
            
            # 弯曲应力 - 根据应力类型使用不同的计算公式
            if bending_stress_type == '常量':
                # 常量应力计算公式（默认）
                sigma_bm = M_total / W * Kb
                sigma_ba = 0 * 0.5 / W * Kb if W > 0 else 0.0
                sigma_bmax = M_total / W * Kb if W > 0 else 0.0
            elif bending_stress_type == '交变':
                # 交变应力计算公式（用户可手动修改）
                # 默认使用与常量相同的公式，用户可手动修改
                sigma_bm = 0.0 * Kb
                sigma_ba = abs(M_total) / W * Kb if W > 0 else 0.0
                sigma_bmax = M_total / W * Kb if W > 0 else 0.0
            elif bending_stress_type == '脉动':
                # 脉动应力计算公式（用户可手动修改）
                # 默认使用与常量相同的公式，用户可手动修改
                sigma_bm = M_total * 0.5 / W * Kb if W > 0 else 0.0
                sigma_ba = abs(M_total) * 0.5 / W * Kb if W > 0 else 0.0
                sigma_bmax = M_total / W * Kb if W > 0 else 0.0
            else:
                # 默认使用交变应力计算公式
                sigma_bm = 0.0 * Kb
                sigma_ba = abs(M_total) / W * Kb if W > 0 else 0.0
                sigma_bmax = M_total / W * Kb if W > 0 else 0.0

            # 计算组合有效应力
            # 辅助因子（负平均应力）—— 仅作诊断回显；σ_mv 已改带符号 von Mises（见函数注释）
            sigma_sum = sigma_zdm + sigma_bm
            H, sigma_mv, tau_mv = combined_mean_stress(sigma_sum, tau_tm)
            
            # 存储结果
            stress_result = {
                'position': pos,
                'diameter': d_entry,
                'area': A,
                'bending_section_modulus': W,
                'torsion_section_modulus': Wp,
                'axial_force': Fzd,
                'torque': T,
                'bending_moment_total': M_total,
                'bending_moment_Fr': MFr,
                'bending_moment_B_ext': B_extMxy,
                'bending_moment_FR_ext': FR_extMxy,
                # 拉压力
                'sigma_zdm': sigma_zdm,
                'sigma_zda': sigma_zda,
                'sigma_zdmax': sigma_zdmax,
                # 扭转应力
                'tau_tm': tau_tm,
                'tau_ta': tau_ta,
                'tau_tmax': tau_tmax,
                # 弯曲应力
                'sigma_bm': sigma_bm,
                'sigma_ba': sigma_ba,
                'sigma_bmax': sigma_bmax,
                # 组合有效应力
                'H': H,
                'sigma_mv': sigma_mv,
                'tau_mv': tau_mv
            }
            
            self.stress_results.append(stress_result)
            
        return self.stress_results
    
    def _load_dense_bending_data(self, params):
        """
        加载密集弯矩数据，如果参数变化则重新计算
        """
        # 生成参数哈希来检测变化
        import hashlib
        params_str = str(sorted(params.items()))
        current_hash = hashlib.md5(params_str.encode()).hexdigest()
        
        # 如果参数未变化且已有数据，直接使用缓存
        if (self.dense_bending_data is not None and 
            self.last_params_hash == current_hash):
            return
            
        try:
            # 调用弯矩图函数获取密集数据
            # W0：改用纯算法取密集曲线（原来调用绘图函数只为拿数组，会连带拉入 Qt/matplotlib）
            _curves = compute_bending_curves(params)
            x_dense = _curves['x_dense']
            y_Mxy_Fr_dense = _curves['y_Mxy_Fr_dense']
            y_Mxz_Fr_dense = _curves['y_Mxz_Fr_dense']
            y_M_Fr_dense = _curves['y_M_Fr_dense']
            y_Mxy_ext_radial_dense = _curves['y_Mxy_ext_radial_dense']
            y_Mxy_B_ext_dense = _curves['y_Mxy_B_ext_dense']
            
            # 存储密集数据
            self.dense_bending_data = {
                'x_dense': x_dense,
                'y_Mxy_Fr_dense': y_Mxy_Fr_dense,
                'y_Mxz_Fr_dense': y_Mxz_Fr_dense,
                'y_M_Fr_dense': y_M_Fr_dense,
                'y_Mxy_ext_radial_dense': y_Mxy_ext_radial_dense,
                'y_Mxy_B_ext_dense': y_Mxy_B_ext_dense
            }
            self.last_params_hash = current_hash
            
            log.debug(f"[INFO] 加载密集弯矩数据成功，包含 {len(x_dense)} 个数据点")
            
        except Exception as e:
            log.debug(f"[WARNING] 密集弯矩数据加载失败: {e}，将使用简化插值")
            self.dense_bending_data = None
    
    def _get_bending_moment_at_position(self, position, bending_moments, params, moment_type):
        """
        根据位置获取对应的弯矩值
        优先使用密集数据插值，失败时回退到简化插值
        """
        # 优先使用密集数据插值
        if self.dense_bending_data is not None:
            try:
                return self._get_bending_moment_from_dense_data(position, moment_type)
            except Exception as e:
                log.debug(f"[WARNING] 密集数据插值失败: {e}，使用简化插值")
        
        # 回退到简化插值逻辑
        return self._get_bending_moment_simplified(position, bending_moments, params, moment_type)

    def _get_bending_moment_from_dense_data(self, position, moment_type):
        """
        从密集数据中精确插值获取弯矩值
        """
        x_dense = self.dense_bending_data['x_dense']
        
        if moment_type == 'FrM':
            # 使用合成弯矩
            y_dense = self.dense_bending_data['y_M_Fr_dense']
        elif moment_type == 'B_extMxy':
            # 使用外部弯矩
            y_dense = self.dense_bending_data['y_Mxy_B_ext_dense']
        elif moment_type == 'FR_extMxy':
            # 使用外部径向力弯矩
            y_dense = self.dense_bending_data['y_Mxy_ext_radial_dense']
        else:
            return 0.0
        
        # 使用numpy.interp进行精确插值
        return np.interp(position, x_dense, y_dense)

    # def _get_bending_moment_simplified(self, position, bending_moments, params, moment_type):
        """
        原有的简化插值逻辑（作为回退方案）
        """
        total_length = params.get('total_length', 0.0)
        
        # 关键位置
        o_DE_f = params.get('o_DE_bearing_force', 0.0)
        o_NDE_f = params.get('o_NDE_bearing_force', 0.0)
        o_gear = params.get('o_gear_force', 0.0)
        
        if moment_type == 'FrM':
            # 轴承支反力产生的弯矩
            if position <= o_DE_f or position >= o_NDE_f:
                return 0.0
            elif position <= o_gear:
                # 线性插值
                return bending_moments.get('FrM_gear_force1', 0.0) * (position - o_DE_f) / (o_gear - o_DE_f)
            else:
                return bending_moments.get('FrM_gear_force2', 0.0) * (o_NDE_f - position) / (o_NDE_f - o_gear)
                
        elif moment_type == 'B_extMxy':
            # 外部弯矩产生的弯矩
            o_ext_m = params.get('o_Ext_bending', 0.0)
            if position <= o_ext_m:
                return 0.0
            elif position <= o_DE_f:
                return bending_moments.get('B_extMxy_DE_bearing_force', 0.0)
            elif position <= o_NDE_f:
                # 线性衰减
                return bending_moments.get('B_extMxy_DE_bearing_force', 0.0) * (o_NDE_f - position) / (o_NDE_f - o_DE_f)
            else:
                return 0.0
                
        elif moment_type == 'FR_extMxy':
            # 外部径向力产生的弯矩
            o_ext_f = params.get('o_Ext_force_radial', 0.0)
            if position <= o_ext_f:
                return 0.0
            elif position <= o_DE_f:
                return bending_moments.get('FR_extMxy_DE_bearing_force', 0.0)
            else:
                return 0.0
                
        return 0.0
    ## 
    
    def _get_axial_force_at_position(self, position, axial_force_segments):
        """
        根据位置获取轴向力值
        """
        for seg in axial_force_segments:
            if seg['start'] <= position <= seg['end']:
                return seg['force']
        return 0.0
    
    def get_stress_results(self):
        """
        返回应力计算结果
        """
        return self.stress_results
    
    def get_stress_summary(self):
        """
        返回应力计算的汇总结果
        """
        if not self.stress_results:
            return {}
            
        # 找到最大应力位置
        max_bending_stress = max(result['sigma_bmax'] for result in self.stress_results)
        max_torsion_stress = max(result['tau_tmax'] for result in self.stress_results)
        max_axial_stress = max(result['sigma_zdmax'] for result in self.stress_results)
        
        # 找到最大应力对应的位置
        max_bending_pos = next(result['position'] for result in self.stress_results 
                              if result['sigma_bmax'] == max_bending_stress)
        max_torsion_pos = next(result['position'] for result in self.stress_results 
                              if result['tau_tmax'] == max_torsion_stress)
        max_axial_pos = next(result['position'] for result in self.stress_results 
                            if result['sigma_zdmax'] == max_axial_stress)
        
        summary = {
            'max_bending_stress': max_bending_stress,
            'max_bending_position': max_bending_pos,
            'max_torsion_stress': max_torsion_stress,
            'max_torsion_position': max_torsion_pos,
            'max_axial_stress': max_axial_stress,
            'max_axial_position': max_axial_pos,
            'total_positions': len(self.stress_results)
        }
        
        # 打印应力计算的汇总结果（debug信息）
        log.debug("\n=== 应力计算汇总结果 ===")
        log.debug(f"计算位置总数: {summary['total_positions']}")
        log.debug(f"最大弯曲应力: {summary['max_bending_stress']:.4f} MPa (位置: {summary['max_bending_position']:.2f} mm)")
        log.debug(f"最大扭转应力: {summary['max_torsion_stress']:.4f} MPa (位置: {summary['max_torsion_position']:.2f} mm)")
        log.debug(f"最大拉压应力: {summary['max_axial_stress']:.4f} MPa (位置: {summary['max_axial_position']:.2f} mm)")
        
        # 打印各轴段交界点处的应力结果
        log.debug("\n=== 轴段交界点应力结果 ===")
        log.debug("位置 (mm) | 直径 (mm) | Fzd (N) | T (N·mm) | M_total (N·mm) | 拉压应力 (MPa) | 扭转应力 (MPa) | 弯曲应力 (MPa) | H (MPa³) | sigma_mv (MPa) | tau_mv (MPa)")
        log.debug("拉压应力: m={均值}, a={幅值}, max={最大值}")
        log.debug("扭转应力: m={均值}, a={幅值}, max={最大值}")
        log.debug("弯曲应力: m={均值}, a={幅值}, max={最大值}")
        log.debug("-" * 150)
        
        # 计算交界点位置（包括0和总长度）
        if self.stress_results:
            # 从轴段信息计算交界点位置
            junction_positions = [0.0]  # 起点
            current_pos = 0.0
            
            # 获取轴段信息（从calculate_stresses方法的参数中获取）
            shaft_segments = []
            if hasattr(self, 'last_params') and self.last_params:
                shaft_segments = self.last_params.get('shaft_segments', [])
            
            # 如果无法获取轴段信息，则从应力结果中推断
            if not shaft_segments:
                # 从应力结果中提取轴段信息
                total_length = max(result['position'] for result in self.stress_results)
                current_diameter = self.stress_results[0]['diameter']
                
                for result in self.stress_results:
                    if result['diameter'] != current_diameter:
                        junction_positions.append(result['position'])
                        current_diameter = result['diameter']
                
                # 添加终点
                junction_positions.append(total_length)
            else:
                # 根据轴段长度计算交界点
                for seg in shaft_segments:
                    current_pos += seg['length']
                    junction_positions.append(current_pos)
            
            # 打印每个交界点的应力
            for pos in junction_positions:
                # 找到最接近的位置
                closest_result = min(self.stress_results, key=lambda r: abs(r['position'] - pos))
                log.debug(f"{closest_result['position']:8.2f} | {closest_result['diameter']:9.1f} | "
                      f"{closest_result['axial_force']:7.1f} | {closest_result['torque']:8.1f} | "
                      f"{closest_result['bending_moment_total']:13.1f} | "
                      f"m={closest_result['sigma_zdm']:6.4f} a={closest_result['sigma_zda']:6.4f} max={closest_result['sigma_zdmax']:6.4f} | "
                      f"m={closest_result['tau_tm']:6.4f} a={closest_result['tau_ta']:6.4f} max={closest_result['tau_tmax']:6.4f} | "
                      f"m={closest_result['sigma_bm']:6.4f} a={closest_result['sigma_ba']:6.4f} max={closest_result['sigma_bmax']:6.4f} | "
                      f"{closest_result['H']:8.4f} | {closest_result['sigma_mv']:12.4f} | {closest_result['tau_mv']:11.4f}")
        
        log.debug("=" * 150)
        
        return summary
