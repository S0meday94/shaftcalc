# deflection_calculator.py
# 计算挠度（变形量） 能量法 + 直接积分法（全局积分）
import math
import numpy as np
from scipy.integrate import cumulative_trapezoid
from scipy.linalg import solve

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.deflection_calculator")

class DeflectionCalculator:
    def __init__(self):
        self.shaft_segments = []
        self.bearing_params = {}
        self.load_params = {}
        self.bending_moments = {}
        self.elastic_modulus = 206000  # N/mm² 轴材质的弹性模量
        # 载荷方向相关属性
        self.load_direction = 'down'  # 默认载荷方向向下
        self.force_direction_sign = -1.0  # 向下为负，向上为正
        # 计算结果存储
        self.deflection_results = {}
        self.segment_properties = []
        self.unit_load_moments = {}
        # 新增：用于直接积分法的属性
        self.x_dense = None
        self.Mxy_dense = None
        self.Mxz_dense = None
        self.EI_dense = None
        self.direct_integration_results = {}

    def set_shaft_segments(self, segments):
        """设置轴段参数"""
        self.shaft_segments = segments
        # 重置相关缓存
        self.x_dense = None
        self.Mxy_dense = None
        self.Mxz_dense = None
        self.EI_dense = None
        self.segment_properties = []

    def set_bearing_params(self, params):
        """设置轴承参数"""
        self.bearing_params = params

    def set_load_params(self, params):
        """设置载荷参数，包括所有外力和弯矩的方向"""
        self.load_params = params
        # 从载荷参数中获取所有方向信息
        self.load_direction = params.get('Fr_direction', 'down')
        # 设置各种载荷的方向符号
        self._setup_load_direction_signs(params)

    def _setup_load_direction_signs(self, params):
        """
        设置各种载荷的方向符号
        根据虚功原理，单位载荷方向应与挠度方向相同
        挠度方向由外力方向决定，单位载荷方向应与外力方向一致
        """
        # 齿轮径向力方向符号
        fr_direction = params.get('Fr_direction', 'down')
        self.force_direction_sign = -1.0 if fr_direction == 'down' else 1.0
        # 齿轮切向力方向符号
        ft_direction = params.get('Ft_direction', 'forward')
        self.ft_direction_sign = 1.0 if ft_direction == 'forward' else -1.0
        # 齿轮轴向力方向符号
        fa_direction = params.get('Fa_direction', 'left')
        self.fa_direction_sign = -1.0 if fa_direction == 'left' else 1.0
        # 外部径向力方向符号
        ext_radial_direction = params.get('Ext_force_radial_direction', 'down')
        self.ext_radial_direction_sign = -1.0 if ext_radial_direction == 'down' else 1.0
        # 外部弯矩方向符号
        ext_bending_direction = params.get('Ext_bending_direction', 'clockwise')
        self.ext_bending_direction_sign = 1.0 if ext_bending_direction == 'clockwise' else -1.0

    def set_bending_moments(self, moments):
        """设置弯矩计算结果（来自bending_moments）"""
        self.bending_moments = moments
        # 重置相关缓存
        self.x_dense = None
        self.Mxy_dense = None
        self.Mxz_dense = None
        self.EI_dense = None

    def calculate_bending_moments_from_params(self):
        """
        根据载荷参数重新计算弯矩数据
        调用bending_moments的计算函数来更新弯矩
        """
        try:
            from calculators.bending_moments import calculate_bending_moments
            # 构建bending_moments所需的参数
            params = self._build_bending_params()
            # 计算弯矩
            calculated_moments = calculate_bending_moments(params)
            # 转换为挠度计算器需要的格式
            self.bending_moments = self._convert_bending_moments_format(calculated_moments, params)
            log.debug(f"[DEBUG] 根据载荷参数重新计算弯矩数据完成")
            log.debug(f"[DEBUG] 弯矩数据包含: {list(self.bending_moments.keys())}")
            return self.bending_moments
        except ImportError as e:
            log.debug(f"[ERROR] 无法导入bending_moments模块: {e}")
            return {}
        except Exception as e:
            log.debug(f"[ERROR] 计算弯矩数据时出错: {e}")
            return {}

    def identify_segments(self, deflection_point=None, deflection_type='deflection'):
        """
        根据莫尔积分要求重新设计分段策略
        分段原则：
        1. 在轴段截面形状有变化处分段（确保每个分段内惯性矩I为常数）
        2. 在外载荷（力或力矩）的作用点分段（确保每个分段内弯矩M为线性）
        参数:
        deflection_point: 单位载荷作用位置 (mm)
        deflection_type: 变形类型 ('deflection' 或 'rotation')
        返回: 分段点位置列表
        """
        if not self.shaft_segments:
            return []
        # 计算总长度
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        # 关键位置点集合
        key_positions = set()
        # 1. 添加轴起点和终点
        key_positions.add(0.0)
        key_positions.add(total_length)
        # 2. 添加轴段交界处（轴径变化点）
        current_pos = 0.0
        for seg in self.shaft_segments:
            length = seg.get('length', 0.0)
            if length > 0:
                # 添加轴段起点
                key_positions.add(current_pos)
                # 添加轴段终点（如果不是最后一个轴段）
                if current_pos + length < total_length:
                    key_positions.add(current_pos + length)
            current_pos += length
        # 3. 添加外载荷作用点
        # 从载荷参数中提取载荷位置
        if self.load_params:
            # 径向力位置
            o_Fr = self.load_params.get('o_Fr', None)
            if o_Fr is not None:
                key_positions.add(o_Fr)
            # 切向力位置
            o_Ft = self.load_params.get('o_Ft', None)
            if o_Ft is not None:
                key_positions.add(o_Ft)
            # 轴向力位置
            o_Fa = self.load_params.get('o_Fa', None)
            if o_Fa is not None:
                key_positions.add(o_Fa)
        # 4. 添加轴承位置点
        if self.bearing_params:
            o_DE_bearing_force = self.bearing_params.get('o_DE_bearing_force', None)
            if o_DE_bearing_force is not None:
                key_positions.add(o_DE_bearing_force)
            o_NDE_bearing_force = self.bearing_params.get('o_NDE_bearing_force', None)
            if o_NDE_bearing_force is not None:
                key_positions.add(o_NDE_bearing_force)
        # 5. 添加单位载荷作用点（如果指定）
        if deflection_point is not None:
            key_positions.add(deflection_point)
        # 排序并返回
        sorted_positions = sorted(key_positions)
        return sorted_positions

    def calculate_moment_of_inertia(self, diameter, inner_diameter=0.0):
        """
        计算轴段的惯性矩
        I = π/64 × (D⁴ - d⁴) mm⁴
        """
        if diameter <= 0:
            return 0.0
        D = diameter
        d = inner_diameter
        if d >= D:
            d = 0.0
        I = (math.pi / 64.0) * (D**4 - d**4)
        return I

    def calculate_segment_properties(self):
        """
        计算各轴段的属性：长度、直径、惯性矩
        """
        if not self.shaft_segments:
            return []
        self.segment_properties = []
        current_pos = 0.0
        for i, seg in enumerate(self.shaft_segments):
            length = seg.get('length', 0.0)
            diameter = seg.get('diameter', 0.0)
            inner = seg.get('inner', 0.0)
            if length <= 0 or diameter <= 0:
                current_pos += length
                continue
            # 计算惯性矩
            I = self.calculate_moment_of_inertia(diameter, inner)
            segment_prop = {
                'segment_index': i + 1,
                'start_position': current_pos,
                'end_position': current_pos + length,
                'length': length,
                'diameter': diameter,
                'inner': inner,
                'moment_of_inertia': I
            }
            self.segment_properties.append(segment_prop)
            current_pos += length
        return self.segment_properties

    def _get_diameter_at_position(self, position):
        """
        获取指定位置的轴段直径
        参数:
        position: 位置 (mm)
        返回: 直径 (mm)
        """
        if not self.segment_properties:
            self.calculate_segment_properties()
        for seg_prop in self.segment_properties:
            start_pos = seg_prop['start_position']
            end_pos = seg_prop['end_position']
            if start_pos <= position <= end_pos:
                return seg_prop['diameter']
        # 如果位置不在任何轴段内，返回0
        return 0.0

    def _get_moment_of_inertia_at_position(self, position):
        """
        获取指定位置的惯性矩
        根据轴段属性确定该位置属于哪个轴段，返回该轴段的惯性矩
        参数:
        position: 位置 (mm)
        返回: 惯性矩 (mm⁴)
        """
        if not self.segment_properties:
            self.calculate_segment_properties()
        for seg_prop in self.segment_properties:
            start_pos = seg_prop['start_position']
            end_pos = seg_prop['end_position']
            if start_pos <= position <= end_pos:
                return seg_prop['moment_of_inertia']
        # 如果位置不在任何轴段内，返回0
        return 0.0

    def _get_actual_moments_xy(self):
        """
        获取xy平面的实际弯矩数据
        参考应力计算器的方法，直接从bending_moments获取密集弯矩数据
        """
        moments = {}
        # 获取关键位置点
        key_positions = self.identify_segments()
        # 如果bending_moments为空，尝试从bending_moments直接获取
        if not self.bending_moments:
            log.debug("[DEBUG] bending_moments为空，尝试直接从bending_moments获取弯矩数据")
            # 构建参数进行弯矩计算
            params = self._build_bending_params_for_moment_calculation()
            if params:
                try:
                    from calculators.bending_moments import compute_bending_curves
                    # W3：改用纯算法（原 plot_bending_moments 的计算前半段），值相同但不依赖 Qt
                    _curves = compute_bending_curves(params)
                    x_dense = _curves['x_dense']
                    y_Mxy_Fr_dense = _curves['y_Mxy_Fr_dense']
                    y_Mxz_Fr_dense = _curves['y_Mxz_Fr_dense']
                    y_M_Fr_dense = _curves['y_M_Fr_dense']
                    y_Mxy_ext_radial_dense = _curves['y_Mxy_ext_radial_dense']
                    y_Mxy_B_ext_dense = _curves['y_Mxy_B_ext_dense']
                    # 使用密集数据插值获取各位置的弯矩值
                    for pos in key_positions:
                        # 1. FrMxy - 轴承支反力产生的弯矩 (从y_M_Fr_dense获取，转换为N·mm)
                        fr_moment = np.interp(pos, x_dense, y_M_Fr_dense) * 1000.0
                        # 2. FR_extMxy - 外部径向力产生的弯矩 (从y_Mxy_ext_radial_dense获取，转换为N·mm)
                        fr_ext_moment = np.interp(pos, x_dense, y_Mxy_ext_radial_dense) * 1000.0
                        # 3. B_extMxy - 外部弯矩产生的弯矩 (从y_Mxy_B_ext_dense获取，转换为N·mm)
                        b_ext_moment = np.interp(pos, x_dense, y_Mxy_B_ext_dense) * 1000.0
                        # 总弯矩 = FrMxy + FR_extMxy + B_extMxy
                        total_moment = fr_moment + fr_ext_moment + b_ext_moment
                        moments[pos] = total_moment
                    log.debug(f"[DEBUG] 从bending_moments直接获取的XY平面弯矩数据 (单位: N·mm): {moments}")
                    return moments
                except Exception as e:
                    log.debug(f"[ERROR] 从bending_moments获取弯矩数据失败: {e}")
                    return moments
            else:
                return moments
        # 从bending_moments中提取所有三种弯矩值并叠加
        for pos in key_positions:
            # 初始化总弯矩
            total_moment = 0.0
            # 1. FrMxy - 轴承支反力产生的弯矩
            fr_moment = self._get_specific_moment(pos, 'FrMxy')
            # 2. FR_extMxy - 外部径向力产生的弯矩
            fr_ext_moment = self._get_specific_moment(pos, 'FR_extMxy')
            # 3. B_extMxy - 外部弯矩产生的弯矩
            b_ext_moment = self._get_specific_moment(pos, 'B_extMxy')
            # 总弯矩 = FrMxy + FR_extMxy + B_extMxy
            total_moment = fr_moment + fr_ext_moment + b_ext_moment
            moments[pos] = total_moment
        log.debug(f"[DEBUG] 从bending_moments获取的XY平面弯矩数据 (单位: N·mm): {moments}")
        return moments

    def _get_actual_moments_xz(self):
        """
        获取xz平面的实际弯矩数据
        从bending_moments的计算结果中提取，包含所有弯矩的叠加
        注意：bending_moments返回的是N·m，但在已转换为 N·mm
        """
        moments = {}
        if not self.bending_moments:
            return moments
        # 获取关键位置点
        key_positions = self.identify_segments()
        # 从bending_moments的计算结果中提取弯矩值
        for pos in key_positions:
            # 初始化总弯矩
            total_moment = 0.0
            # 提取XZ平面的弯矩数据
            if 'FrMxz' in self.bending_moments:
                fr_moments = self.bending_moments.get('FrMxz', {})
                if pos in fr_moments:
                    total_moment += fr_moments[pos]  # 已转换为 N·mm，不再重复转换
                else:
                    total_moment += self._interpolate_moment(pos, fr_moments)  # 已转换为 N·mm，不再重复转换
            moments[pos] = total_moment
        return moments

    def _interpolate_moment(self, position, moments_dict):
        """
        在弯矩字典中插值获取指定位置的弯矩值
        """
        if not moments_dict:
            return 0.0
        positions = sorted(moments_dict.keys())
        if not positions:
            return 0.0
        if position <= positions[0]:
            return moments_dict[positions[0]]
        elif position >= positions[-1]:
            return moments_dict[positions[-1]]
        # 找到包围position的两个位置
        for i in range(len(positions) - 1):
            if positions[i] <= position <= positions[i + 1]:
                x1, x2 = positions[i], positions[i + 1]
                y1, y2 = moments_dict[x1], moments_dict[x2]
                # 线性插值
                if x2 == x1:
                    return y1
                else:
                    return y1 + (y2 - y1) * (position - x1) / (x2 - x1)
        return 0.0

    def _get_specific_moment(self, position, moment_type):
        """
        获取指定类型的弯矩值
        """
        if not self.bending_moments or moment_type not in self.bending_moments:
            return 0.0
        moments_dict = self.bending_moments.get(moment_type, {})
        if position in moments_dict:
            return moments_dict[position]
        else:
            return self._interpolate_moment(position, moments_dict)

    def _get_moment_at_position(self, moments_dict, position):
        """
        在弯矩字典中获取指定位置的弯矩值
        如果位置不在字典中，使用线性插值
        """
        if position in moments_dict:
            return moments_dict[position]
        # 找到最近的两个位置进行插值
        positions = sorted(moments_dict.keys())
        if not positions:
            return 0.0
        if position <= positions[0]:
            return moments_dict[positions[0]]
        elif position >= positions[-1]:
            return moments_dict[positions[-1]]
        # 找到包围position的两个位置
        for i in range(len(positions) - 1):
            if positions[i] <= position <= positions[i + 1]:
                x1, x2 = positions[i], positions[i + 1]
                y1, y2 = moments_dict[x1], moments_dict[x2]
                # 线性插值
                if x2 == x1:
                    return y1
                else:
                    return y1 + (y2 - y1) * (position - x1) / (x2 - x1)
        return 0.0

    # --- 能量法相关方法（已注释） ---
    # def _determine_unit_load_direction(self, force_position, deflection_point, o_DE_bearing_force, o_NDE_bearing_force):
    #     """
    #     根据精确规则确定单位载荷方向
    #     规则:
    #     1. 当外力作用在支撑之间，在支撑间的位置求挠度时，单位载荷方向与外力相同
    #     2. 当外力作用在支撑之间，在支撑之外的位置求挠度时，单位载荷方向与外力相反
    #     3. 当外力作用在支撑之外，在支撑间的位置求挠度时，单位载荷方向与外力相反
    #     4. 当外力作用在支撑之外，在支撑之外的位置求挠度时，单位载荷方向与外力相同
    #     参数:
    #     force_position: 外力作用位置 (mm)
    #     deflection_point: 挠度计算位置 (mm)
    #     o_DE_bearing_force: DE轴承位置 (mm)
    #     o_NDE_bearing_force: NDE轴承位置 (mm)
    #     返回: 单位载荷方向符号 (1.0 或 -1.0)
    #     """
    #     # 判断外力作用位置相对于支撑的位置
    #     is_force_between_bearings = o_DE_bearing_force < force_position < o_NDE_bearing_force
    #     is_force_outside_bearings = force_position < o_DE_bearing_force or force_position > o_NDE_bearing_force
    #     # 判断挠度计算位置相对于支撑的位置
    #     is_deflection_between_bearings = o_DE_bearing_force < deflection_point < o_NDE_bearing_force
    #     is_deflection_outside_bearings = deflection_point < o_DE_bearing_force or deflection_point > o_NDE_bearing_force
    #     # 根据精确规则确定单位载荷方向
    #     if is_force_between_bearings:
    #         if is_deflection_between_bearings:
    #             # 情况1: 外力作用在支撑之间，在支撑间的位置求挠度
    #             unit_load_direction = self.force_direction_sign
    #             rule_description = "外力作用在支撑之间，在支撑间的位置求挠度 -> 单位载荷方向与外力相同"
    #         else:
    #             # 情况2: 外力作用在支撑之间，在支撑之外的位置求挠度
    #             unit_load_direction = -self.force_direction_sign
    #             rule_description = "外力作用在支撑之间，在支撑之外的位置求挠度 -> 单位载荷方向与外力相反"
    #     elif is_force_outside_bearings:
    #         if is_deflection_between_bearings:
    #             # 情况3: 外力作用在支撑之外，在支撑间的位置求挠度
    #             unit_load_direction = -self.force_direction_sign
    #             rule_description = "外力作用在支撑之外，在支撑间的位置求挠度 -> 单位载荷方向与外力相反"
    #         else:
    #             # 情况4: 外力作用在支撑之外，在支撑之外的位置求挠度
    #             unit_load_direction = self.force_direction_sign
    #             rule_description = "外力作用在支撑之外，在支撑之外的位置求挠度 -> 单位载荷方向与外力相同"
    #     else:
    #         # 默认情况：使用外力方向
    #         unit_load_direction = self.force_direction_sign
    #         rule_description = "默认情况 -> 使用外力方向"
    #     return unit_load_direction

    # def calculate_unit_load_moment_at_position(self, position, deflection_point, plane='xy'):
    #     """
    #     计算在指定位置施加单位载荷（1N）时，在任意位置产生的弯矩
    #     采用与bending_moments.py中FR_extMxy相同的计算方法
    #     根据虚功原理，单位载荷方向应与挠度方向相同
    #     参数:
    #     position: 需要计算弯矩的位置 (mm)
    #     deflection_point: 单位载荷作用位置 (mm)
    #     plane: 计算平面 ('xy' 或 'xz')
    #     返回: 弯矩值 (N·mm)，正值表示向上弯曲，负值表示向下弯曲
    #     """
    #     if not self.shaft_segments:
    #         return 0.0
    #     total_length = sum(seg['length'] for seg in self.shaft_segments)
    #     # 获取轴承位置参数
    #     o_DE_bearing_force = self.bearing_params.get('o_DE_bearing_force', 0.0)
    #     o_NDE_bearing_force = self.bearing_params.get('o_NDE_bearing_force', total_length)
    #     # 验证轴承位置的有效性
    #     if o_DE_bearing_force >= o_NDE_bearing_force:
    #         print(f"[WARNING] 轴承位置无效: DE={o_DE_bearing_force}, NDE={o_NDE_bearing_force}")
    #         return 0.0
    #     # 获取外力作用位置（假设主要外力是齿轮径向力）
    #     o_Fr = self.load_params.get('o_Fr', 0.0)
    #     # 根据精确规则确定单位载荷方向
    #     unit_load_direction = self._determine_unit_load_direction(o_Fr, deflection_point, o_DE_bearing_force, o_NDE_bearing_force)
    #     # 单位载荷大小和方向
    #     unit_load = unit_load_direction * 1.0  # 考虑精确规则的单位载荷
    #     # 根据单位载荷位置与轴承的相对位置计算弯矩（参考FR_extMxy的计算方法）
    #     # 判断单位载荷位置与轴承的关系
    #     is_unit_before_DE = deflection_point < o_DE_bearing_force
    #     is_unit_between_DE_NDE = o_DE_bearing_force < deflection_point < o_NDE_bearing_force
    #     is_unit_after_NDE = deflection_point > o_NDE_bearing_force
    #     moment = 0.0
    #     # 计算支反力
    #     if is_unit_between_DE_NDE:
    #         # 单位载荷在两轴承之间
    #         R_DE = unit_load * (o_NDE_bearing_force - deflection_point) / (o_NDE_bearing_force - o_DE_bearing_force)
    #         R_NDE = unit_load * (deflection_point - o_DE_bearing_force) / (o_NDE_bearing_force - o_DE_bearing_force)
    #     elif is_unit_before_DE:
    #         # 单位载荷在DE轴承左侧
    #         R_DE = unit_load * (o_NDE_bearing_force - deflection_point) / (o_NDE_bearing_force - o_DE_bearing_force)
    #         R_NDE = unit_load * (deflection_point - o_DE_bearing_force) / (o_NDE_bearing_force - o_DE_bearing_force)
    #     elif is_unit_after_NDE:
    #         # 单位载荷在NDE轴承右侧
    #         R_DE = unit_load * (o_NDE_bearing_force - deflection_point) / (o_NDE_bearing_force - o_DE_bearing_force)
    #         R_NDE = unit_load * (deflection_point - o_DE_bearing_force) / (o_NDE_bearing_force - o_DE_bearing_force)
    #     else:
    #         # 单位载荷正好在轴承位置
    #         R_DE = 0.0
    #         R_NDE = 0.0
    #     # 根据位置计算弯矩
    #     if position < o_DE_bearing_force:
    #         # 在DE轴承左侧
    #         if is_unit_before_DE and position >= deflection_point:
    #             moment = unit_load * (position - deflection_point)
    #         else:
    #             moment = 0.0
    #     elif position == o_DE_bearing_force:
    #         # 在DE轴承位置
    #         moment = 0.0
    #     elif position < deflection_point:
    #         # 在DE轴承和单位载荷之间
    #         if is_unit_between_DE_NDE or is_unit_after_NDE:
    #             moment = R_DE * (position - o_DE_bearing_force)
    #         elif is_unit_before_DE:
    #             moment = unit_load * (position - deflection_point)
    #         else:
    #             moment = 0.0
    #     elif position == deflection_point:
    #         # 在单位载荷作用点
    #         # 弯矩在集中力作用点连续，取左右两侧的平均值
    #         if is_unit_between_DE_NDE:
    #             moment_left = R_DE * (position - o_DE_bearing_force)
    #             moment_right = R_NDE * (o_NDE_bearing_force - position)
    #             moment = (moment_left + moment_right) / 2.0
    #         elif is_unit_before_DE:
    #             moment = unit_load * (position - deflection_point)  # 应为0
    #         elif is_unit_after_NDE:
    #             moment = unit_load * (deflection_point - position)  # 应为0
    #         else:
    #             moment = 0.0
    #     elif position < o_NDE_bearing_force:
    #         # 在单位载荷和NDE轴承之间
    #         if is_unit_between_DE_NDE or is_unit_before_DE:
    #             moment = R_NDE * (o_NDE_bearing_force - position)
    #         elif is_unit_after_NDE:
    #             moment = unit_load * (deflection_point - position)
    #         else:
    #             moment = 0.0
    #     elif position == o_NDE_bearing_force:
    #         # 在NDE轴承位置
    #         moment = 0.0
    #     else:
    #         # 在NDE轴承右侧
    #         if is_unit_after_NDE and position <= deflection_point:
    #             moment = unit_load * (deflection_point - position)
    #         else:
    #             moment = 0.0
    #     # 验证弯矩计算的合理性
    #     if abs(moment) > 10000:  # 如果弯矩值异常大
    #         print(f"[WARNING] 异常弯矩值: position={position}, deflection_point={deflection_point}, moment={moment}")
    #     # 保持 N·mm 单位，不进行转换
    #     return moment  # 保持 N·mm 单位

    def _mohr_integration_exact(self, actual_moments, deflection_point, plane='xy'):
        """
        莫尔积分精确计算方法
        使用分段线性插值的精确积分公式：
        δ = Σ [l_i/(6*E*I_i) * (M1*(2M'1+M'2) + M2*(2M'2+M'1))]
        其中：
        - M1, M2: 分段两端实际载荷弯矩
        - M'1, M'2: 分段两端单位载荷弯矩
        - l_i: 分段长度
        - I_i: 分段惯性矩
        - E: 弹性模量
        参数:
        actual_moments: 实际载荷弯矩字典
        deflection_point: 单位载荷作用位置
        plane: 计算平面
        返回: 挠度值 (mm)
        """
        # 获取莫尔积分分段点
        segment_points = self.identify_segments(deflection_point)
        total_deflection = 0.0
        debug_info = []
        # 遍历每个分段
        for i in range(len(segment_points) - 1):
            start_pos = segment_points[i]
            end_pos = segment_points[i + 1]
            segment_length = end_pos - start_pos
            if segment_length <= 0:
                continue
            # 获取该分段的惯性矩（取分段中点位置的惯性矩）
            mid_pos = (start_pos + end_pos) / 2.0
            I = self._get_moment_of_inertia_at_position(mid_pos)
            if I <= 0:
                continue
            # 获取该分段的直径
            diameter = self._get_diameter_at_position(mid_pos)
            # 获取分段两端的实际弯矩
            M1 = self._get_moment_at_position(actual_moments, start_pos)
            M2 = self._get_moment_at_position(actual_moments, end_pos)
            # 获取分段两端的单位载荷弯矩
            M1_prime = self.calculate_unit_moment_moment_at_position(start_pos, deflection_point, plane)
            M2_prime = self.calculate_unit_moment_moment_at_position(end_pos, deflection_point, plane)
            # 莫尔积分精确公式
            # δ_i = l_i/(6*E*I_i) * [M1*(2M'1+M'2) + M2*(2M'2+M'1)]
            segment_deflection = (segment_length / (6.0 * self.elastic_modulus * I)) * \
                               (M1 * (2 * M1_prime + M2_prime) + M2 * (2 * M2_prime + M1_prime))
            total_deflection += segment_deflection
            # 收集调试信息
            segment_debug = {
                'segment_num': i + 1,
                'start_pos': start_pos,
                'end_pos': end_pos,
                'length': segment_length,
                'diameter': diameter,
                'I': I,
                'M1': M1,
                'M2': M2,
                'M1_prime': M1_prime,
                'M2_prime': M2_prime,
                'segment_deflection': segment_deflection
            }
            debug_info.append(segment_debug)
        # 不再输出详细调试表格
        return total_deflection

    def energy_method_calculation(self, deflection_point, plane='xy'):
        """
        使用能量法计算指定位置在指定平面的挠度
        注意：此方法已被注释，现在默认使用直接积分法
        参数:
        deflection_point: 需要计算挠度的位置 (mm)
        plane: 计算平面 ('xy' 或 'xz')
        返回: 挠度值 (mm)
        """
        log.debug(f"[WARNING] 能量法已被注释，使用直接积分法计算位置 {deflection_point:.1f} mm 的挠度")
        # 使用直接积分法作为替代
        deflection_results = self.calculate_deflection_direct_integration([deflection_point], plane)
        return deflection_results.get(deflection_point, 0.0)

    # --- 直接积分法相关方法 ---
    def _get_dense_moments_and_positions(self, plane='xy', num_points=1000):
        """
        获取密集的弯矩和位置数据，用于积分
        """
        if not self.shaft_segments or not self.bending_moments:
            return np.array([]), np.array([])

        total_length = sum(seg['length'] for seg in self.shaft_segments)
        x_dense = np.linspace(0, total_length, num_points)

        # 获取密集的实际载荷弯矩
        if plane == 'xy':
            actual_moments = self._get_actual_moments_xy()
        else:  # xz平面
            actual_moments = self._get_actual_moments_xz()

        # 使用插值获取密集点的弯矩值
        x_moments = sorted(actual_moments.keys())
        y_moments = [actual_moments[x] for x in x_moments]
        if len(x_moments) == 0:
            M_dense = np.zeros_like(x_dense)
        else:
            M_dense = np.interp(x_dense, x_moments, y_moments)

        return x_dense, M_dense

    def _get_EI_at_positions(self, positions):
        """
        获取指定位置处的EI值
        """
        EI_values = []
        for pos in positions:
            I = self._get_moment_of_inertia_at_position(pos)
            EI_values.append(self.elastic_modulus * I)
        return np.array(EI_values)

    def _identify_supports_and_structure(self):
        """
        识别支撑点和结构类型，用于直接积分法的边界条件
        """
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        o_DE = self.bearing_params.get('o_DE_bearing_force', -1)
        o_NDE = self.bearing_params.get('o_NDE_bearing_force', -1)

        # 确保轴承位置有效且顺序正确
        if o_DE < 0 or o_NDE < 0 or o_DE >= o_NDE or o_DE > total_length or o_NDE > total_length:
             log.debug(f"[WARNING] 轴承位置无效或顺序错误: DE={o_DE}, NDE={o_NDE}, L={total_length}")
             return [], 'unknown'

        # 支撑点列表
        supports = []
        if o_DE >= 0: supports.append(o_DE)
        if o_NDE >= 0: supports.append(o_NDE)
        supports = sorted(list(set(supports)))

        has_left_cantilever = (o_DE > 0) # 轴起点到第一个轴承是悬臂
        has_right_cantilever = (o_NDE < total_length) # 最后一个轴承到轴终点是悬臂

        if has_left_cantilever and has_right_cantilever:
            structure_type = 'cantilever_and_support' # 或者更复杂的类型，如外伸梁
        elif has_left_cantilever:
            structure_type = 'cantilever_and_support'
        elif has_right_cantilever:
            structure_type = 'cantilever_and_support'
        else: # o_DE == 0 and o_NDE == total_length
            structure_type = 'simply_supported'

        return supports, structure_type

    def direct_integration_method_global(self, plane='xy', num_points=1000):
        """
        使用全局直接积分法计算挠度曲线
        d2w/dx2 = M(x) / (E*I(x))
        通过全局边界条件求解积分常数 C1, C2
        """
        log.debug(f"=== 使用全局直接积分法计算挠度曲线 ===")
        log.debug(f"计算平面: {plane}")
        if not self.shaft_segments or not self.bending_moments:
            log.debug("[ERROR] 未设置轴段或弯矩数据")
            return {}

        # 1. 获取密集的 M(x) 和 x, EI(x) 数据
        x_dense, M_dense = self._get_dense_moments_and_positions(plane, num_points)
        if len(x_dense) == 0:
            log.debug(f"[ERROR] 获取密集弯矩数据失败。")
            return {}

        EI_dense = self._get_EI_at_positions(x_dense)

        EI_dense = np.where(EI_dense != 0, EI_dense, 1.0)
        curvature = M_dense / EI_dense

        theta_raw = cumulative_trapezoid(curvature, x_dense, initial=0.0)
        w_raw = cumulative_trapezoid(theta_raw, x_dense, initial=0.0)

        supports, structure_type = self._identify_supports_and_structure()
        log.debug(f"[DEBUG] 识别的支撑点: {supports}, 结构类型: {structure_type}")



        # 支撑点约束方程
        A = [] # 系数矩阵
        b = [] # 常数向量

        for support_pos in supports:
            w_raw_at_support = np.interp(support_pos, x_dense, w_raw)
            # w(support_pos) = w_raw_at_support + C1 * support_pos + C2 = 0
            A.append([support_pos, 1.0]) # [C1_coeff, C2_coeff]
            b.append(-w_raw_at_support)

       
        if len(supports) == 2:

            w_raw_x1 = np.interp(supports[0], x_dense, w_raw)
            w_raw_x2 = np.interp(supports[1], x_dense, w_raw)
            A = [[supports[0], 1.0], [supports[1], 1.0]]
            b = [-w_raw_x1, -w_raw_x2]
            log.debug(f"[DEBUG] 两端简支，建立方程组。")
        elif len(supports) == 1:
    
            w_raw_at_support = np.interp(supports[0], x_dense, w_raw)
            # 方程1: w_raw_at_support + C1*support_pos + C2 = 0
            A.append([supports[0], 1.0])
            b.append(-w_raw_at_support)

            total_length = sum(seg['length'] for seg in self.shaft_segments)
            # 假设固定端在起点 (0) 或终点 (total_length)，且该端不是支撑点
            is_left_fixed = (supports[0] > 0 and structure_type == 'cantilever_and_support')
            is_right_fixed = (supports[0] < total_length and structure_type == 'cantilever_and_support')

            if is_left_fixed:
                
                A = [] # Re-initialize for this specific case
                b = []

                # Assume x=0 is the fixed end for 'cantilever_and_support' if support is not at 0
                if is_left_fixed and supports[0] != 0:
                    
                    A = [[0.0, 1.0], [supports[0], 1.0]] # w(0)=0, w(support)=0
                    b = [-w_raw[0], -np.interp(supports[0], x_dense, w_raw)] # -w_raw(0), -w_raw(support)
                    log.debug(f"[DEBUG] 悬臂+简支 (左固定)，建立方程组 w(0)=0, w({supports[0]:.1f})=0.")
                elif is_right_fixed and supports[0] != total_length: # Assume support is at start, fixed at end
                   
                    C1 = -np.interp(total_length, x_dense, theta_raw) # theta_raw(L)
                    w_raw_L = np.interp(total_length, x_dense, w_raw)
                    theta_raw_L = np.interp(total_length, x_dense, theta_raw)
                    C2 = -w_raw_L + theta_raw_L * total_length
                    log.debug(f"[DEBUG] 悬臂+简支 (右固定)，直接计算 C1, C2.")
                    log.debug(f"[DEBUG] C1 (theta_0) = {C1:.6f}, C2 (w_0) = {C2:.6f}")
                    w_final = w_raw + C1 * x_dense + C2
                    theta_final = theta_raw + C1
                    # Verify BCs
                    log.debug(f"[DEBUG] Verification: w(0)={C2:.6f}, w(L)={w_final[-1]:.6f}, theta(L)={theta_final[-1]:.6f}")
                    # Store results
                    self.direct_integration_results[plane] = {
                        'x': x_dense,
                        'deflection': w_final,
                        'rotation': theta_final,
                        'C1': C1,
                        'C2': C2
                    }
                    return self.direct_integration_results[plane]

        if len(A) == 0 or len(b) == 0:
             log.debug(f"[ERROR] 无法建立边界条件方程组。A={A}, b={b}")
             return {}

        # Solve the linear system A * [C1, C2]^T = b
        try:
            constants = solve(np.array(A), np.array(b))
            C1 = constants[0]
            C2 = constants[1]
            log.debug(f"[DEBUG] 求解积分常数: C1 (theta_0) = {C1:.6f}, C2 (w_0) = {C2:.6f}")
        except np.linalg.LinAlgError as e:
            log.debug(f"[ERROR] 求解边界条件方程组失败: {e}")
            log.debug(f"[DEBUG] A matrix: {A}")
            log.debug(f"[DEBUG] b vector: {b}")
            return {}

        # Apply the constants to get the final deflection and rotation
        w_final = w_raw + C1 * x_dense + C2
        theta_final = theta_raw + C1

        # Verify boundary conditions
        log.debug(f"[DEBUG] Verification:")
        for support_pos in supports:
            w_at_support = np.interp(support_pos, x_dense, w_final)
            log.debug(f"  w({support_pos:.1f}) = {w_at_support:.6f} mm (should be 0)")

        # Store results
        self.direct_integration_results[plane] = {
            'x': x_dense,
            'deflection': w_final,
            'rotation': theta_final,
            'C1': C1,
            'C2': C2
        }
        log.debug(f"[DEBUG] 全局直接积分法计算完成 for {plane} plane")
        return self.direct_integration_results[plane]

    def calculate_deflection_direct_integration(self, deflection_points=None, plane='xy', num_integration_points=1000):
        """
        使用直接积分法计算指定位置点的挠度
        参数:
            deflection_points - 需要计算挠度的位置列表
            plane - 计算平面
            num_integration_points - 用于积分的密集点数
        返回: 挠度结果字典 {位置: 挠度值}
        """
        if deflection_points is None:
            deflection_points = self.identify_segments()

        # 调用全局直接积分法
        integration_result = self.direct_integration_method_global(plane, num_integration_points)
        if not integration_result:
            log.debug(f"[ERROR] 全局直接积分法计算失败，无法计算 {plane} 平面挠度。")
            return {}

        # 从积分结果中插值获取指定点的挠度
        x_integrated = integration_result['x']
        w_integrated = integration_result['deflection']

        deflection_results = {}
        for point in deflection_points:
            if 0 <= point <= x_integrated[-1]: # Ensure point is within range
                w_at_point = np.interp(point, x_integrated, w_integrated)
                deflection_results[point] = w_at_point
            else:
                log.debug(f"[WARNING] 位置 {point:.1f} 超出轴长范围，返回 0.0")
                deflection_results[point] = 0.0

        return deflection_results


    def calculate_deflection(self, deflection_points=None, method='direct_integration'):
        """
        主计算方法：可以选择使用能量法或直接积分法计算指定位置点的挠度
        参数:
        deflection_points: 需要计算挠度的位置列表，如果为None则计算所有关键点
        method: 计算方法 ('energy' 或 'direct_integration')
        返回: 挠度结果字典 {位置: 挠度值}
        """
        if method == 'energy':
            log.debug(f"[INFO] 使用能量法计算挠度...")
            if deflection_points is None:
                deflection_points = self.identify_segments()
            self.deflection_results = {}
            for point in deflection_points:
                log.debug(f"=== 计算位置 {point:.1f} mm 的挠度 (能量法) ===")
                deflection_xy = self.energy_method_calculation(point, 'xy')
                deflection_xz = self.energy_method_calculation(point, 'xz')
                total_deflection_magnitude = math.sqrt(deflection_xy**2 + deflection_xz**2)
                deflection_xy_um = deflection_xy * 1000.0
                deflection_xz_um = deflection_xz * 1000.0
                total_deflection_um = total_deflection_magnitude * 1000.0
                deflection_direction = "向上" if deflection_xy > 0 else "向下"
                if abs(deflection_xy) > 1e-12:
                    deflection_angle = math.degrees(math.atan2(deflection_xz, deflection_xy))
                else:
                    deflection_angle = 90.0 if deflection_xz > 0 else -90.0
                load_direction_info = f"载荷方向: {self.load_direction}"
                self.deflection_results[point] = {
                    'deflection_xy': deflection_xy,
                    'deflection_xz': deflection_xz,
                    'total_deflection': total_deflection_magnitude,
                    'deflection_xy_um': deflection_xy_um,
                    'deflection_xz_um': deflection_xz_um,
                    'total_deflection_um': total_deflection_um,
                    'direction': deflection_direction,
                    'deflection_angle': deflection_angle,
                    'signed_deflection_xy': deflection_xy,
                    'signed_deflection_xz': deflection_xz,
                    'load_direction': self.load_direction,
                    'load_direction_info': load_direction_info
                }
        else: # 默认使用直接积分法
            log.debug(f"[INFO] 使用直接积分法计算挠度...")
            # 计算XY平面
            deflection_xy_dict = self.calculate_deflection_direct_integration(deflection_points, plane='xy')
            # 计算XZ平面
            deflection_xz_dict = self.calculate_deflection_direct_integration(deflection_points, plane='xz')

            # 合并结果
            self.deflection_results = {}
            for point in (deflection_points if deflection_points else deflection_xy_dict.keys()):
                deflection_xy = deflection_xy_dict.get(point, 0.0)
                deflection_xz = deflection_xz_dict.get(point, 0.0)

                total_deflection_magnitude = math.sqrt(deflection_xy**2 + deflection_xz**2)
                deflection_xy_um = deflection_xy * 1000.0
                deflection_xz_um = deflection_xz * 1000.0
                total_deflection_um = total_deflection_magnitude * 1000.0
                deflection_direction = "向上" if deflection_xy > 0 else "向下"
                if abs(deflection_xy) > 1e-12:
                    deflection_angle = math.degrees(math.atan2(deflection_xz, deflection_xy))
                else:
                    deflection_angle = 90.0 if deflection_xz > 0 else -90.0
                load_direction_info = f"载荷方向: {self.load_direction}"

                self.deflection_results[point] = {
                    'deflection_xy': deflection_xy,
                    'deflection_xz': deflection_xz,
                    'total_deflection': total_deflection_magnitude,
                    'deflection_xy_um': deflection_xy_um,
                    'deflection_xz_um': deflection_xz_um,
                    'total_deflection_um': total_deflection_um,
                    'direction': deflection_direction,
                    'deflection_angle': deflection_angle,
                    'signed_deflection_xy': deflection_xy,
                    'signed_deflection_xz': deflection_xz,
                    'load_direction': self.load_direction,
                    'load_direction_info': load_direction_info
                }

        return self.deflection_results

    def get_deflection_results(self):
        """获取挠度计算结果"""
        return self.deflection_results

    # --- 原有辅助方法（已注释） ---
    def calculate_unit_load_moment(self, deflection_point, plane='xy'):
    #     """
    #     计算在指定位置施加单位载荷（1N）时，在各关键点产生的弯矩
    #     采用与bending_moments.py中FR_extMxy相同的计算方法
    #     参数:
    #     deflection_point: 需要计算挠度的位置 (mm)
    #     plane: 计算平面 ('xy' 或 'xz')
    #     返回: 各关键点的弯矩值字典 {位置: 弯矩值}
    #     """
        if not self.shaft_segments:
            return {}
        key_positions = self.identify_segments(deflection_point)
        # 计算各关键点的弯矩
        unit_moments = {}
        for pos in key_positions:
            moment = self.calculate_unit_load_moment_at_position(pos, deflection_point, plane)
            unit_moments[pos] = moment
        return unit_moments

    def calculate_rotation(self, rotation_points=None):
        """
        计算指定位置点的转角 (能量法)
        参数:
        rotation_points: 需要计算转角的位置列表，如果为None则计算所有关键点
        返回: 转角结果字典 {位置: 转角值}
        """
        if rotation_points is None:
            rotation_points = self.identify_segments()
        self.rotation_results = {}
        for point in rotation_points:
            log.debug(f"=== 计算位置 {point:.1f} mm 的转角 ===")
            # 计算xy平面转角
            rotation_xy = self.energy_method_rotation_calculation(point, 'xy')
            # 计算xz平面转角
            rotation_xz = self.energy_method_rotation_calculation(point, 'xz')
            # 合成总转角 - 保持符号信息
            total_rotation_magnitude = math.sqrt(rotation_xy**2 + rotation_xz**2)
            # 转换为弧度
            rotation_xy_rad = rotation_xy
            rotation_xz_rad = rotation_xz
            total_rotation_rad = total_rotation_magnitude
            # 转换为度
            rotation_xy_deg = math.degrees(rotation_xy)
            rotation_xz_deg = math.degrees(rotation_xz)
            total_rotation_deg = math.degrees(total_rotation_magnitude)
            # 确定转角方向
            rotation_direction = "顺时针" if rotation_xy > 0 else "逆时针"
            self.rotation_results[point] = {
                'rotation_xy': rotation_xy,
                'rotation_xz': rotation_xz,
                'total_rotation': total_rotation_magnitude,
                'rotation_xy_rad': rotation_xy_rad,
                'rotation_xz_rad': rotation_xz_rad,
                'total_rotation_rad': total_rotation_rad,
                'rotation_xy_deg': rotation_xy_deg,
                'rotation_xz_deg': rotation_xz_deg,
                'total_rotation_deg': total_rotation_deg,
                'direction': rotation_direction
            }
        return self.rotation_results

    def energy_method_rotation_calculation(self, rotation_point, plane='xy'):
        """
        使用能量法计算指定位置在指定平面的转角
        正确的能量法公式：θ = ∫(M(x) * M'(x)) / (E * I(x)) dx
        其中M'(x)是单位力矩产生的弯矩
        参数:
        rotation_point: 需要计算转角的位置 (mm)
        plane: 计算平面 ('xy' 或 'xz')
        返回: 转角值 (rad)
        """
        if not self.segment_properties:
            self.calculate_segment_properties()
        if not self.bending_moments:
            log.debug("[ERROR] 未设置弯矩数据")
            return 0.0
        # 获取实际载荷弯矩（来自bending_moments）
        if plane == 'xy':
            actual_moments = self._get_actual_moments_xy()
        else:  # xz平面
            actual_moments = self._get_actual_moments_xz()
        # 使用莫尔积分精确计算方法计算转角
        total_rotation = self._mohr_integration_rotation_exact(actual_moments, rotation_point, plane)
        return total_rotation

    def _mohr_integration_rotation_exact(self, actual_moments, rotation_point, plane='xy'):
        """
        莫尔积分精确计算方法（转角）
        使用分段线性插值的精确积分公式：
        θ = Σ [l_i/(6*E*I_i) * (M1*(2M'1+M'2) + M2*(2M'2+M'1))]
        其中：
        - M1, M2: 分段两端实际载荷弯矩
        - M'1, M'2: 分段两端单位力矩产生的弯矩
        - l_i: 分段长度
        - I_i: 分段惯性矩
        - E: 弹性模量
        参数:
        actual_moments: 实际载荷弯矩字典
        rotation_point: 单位力矩作用位置
        plane: 计算平面
        返回: 转角值 (rad)
        """
        log.debug(f"[DEBUG] 使用莫尔积分精确计算方法计算转角")
        # 获取莫尔积分分段点
        segment_points = self.identify_segments(rotation_point, 'rotation')
        total_rotation = 0.0
        # 遍历每个分段
        for i in range(len(segment_points) - 1):
            start_pos = segment_points[i]
            end_pos = segment_points[i + 1]
            segment_length = end_pos - start_pos
            if segment_length <= 0:
                continue
            # 获取该分段的惯性矩（取分段中点位置的惯性矩）
            mid_pos = (start_pos + end_pos) / 2.0
            I = self._get_moment_of_inertia_at_position(mid_pos)
            if I <= 0:
                continue
            # 获取分段两端的实际弯矩
            M1 = self._get_moment_at_position(actual_moments, start_pos)
            M2 = self._get_moment_at_position(actual_moments, end_pos)
            # 获取分段两端的单位力矩产生的弯矩
            M1_prime = self.calculate_unit_moment_moment_at_position(start_pos, rotation_point, plane)
            M2_prime = self.calculate_unit_moment_moment_at_position(end_pos, rotation_point, plane)
            # 莫尔积分精确公式
            # θ_i = l_i/(6*E*I_i) * [M1*(2M'1+M'2) + M2*(2M'2+M'1)]
            segment_rotation = (segment_length / (6.0 * self.elastic_modulus * I)) * \
                             (M1 * (2 * M1_prime + M2_prime) + M2 * (2 * M2_prime + M1_prime))
            total_rotation += segment_rotation
        return total_rotation

    def calculate_unit_moment_moment_at_position(self, position, rotation_point, plane='xy'):
        """
        计算在指定位置施加单位力矩（1N*mm）时，在任意位置产生的弯矩
        转角计算时施加单位力矩
        参数:
        position: 需要计算弯矩的位置 (mm)
        rotation_point: 单位力矩作用位置 (mm)
        plane: 计算平面 ('xy' 或 'xz')
        返回: 弯矩值 (N·mm)，正值表示向上弯曲，负值表示向下弯曲
        """
        if not self.shaft_segments:
            return 0.0
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        # 单位力矩大小
        unit_moment = 1.0  # 1N*mm
        # 获取轴承位置参数
        o_DE_bearing_force = self.bearing_params.get('o_DE_bearing_force', 0.0)
        o_NDE_bearing_force = self.bearing_params.get('o_NDE_bearing_force', total_length)
        # 验证轴承位置的有效性
        if o_DE_bearing_force >= o_NDE_bearing_force:
            log.debug(f"[WARNING] 轴承位置无效: DE={o_DE_bearing_force}, NDE={o_NDE_bearing_force}")
            return 0.0
        # 简化的单位力矩弯矩计算
        # 单位力矩在作用点处产生单位弯矩，在其他位置为0
        moment = 0.0
        # 如果位置正好在单位力矩作用点
        if abs(position - rotation_point) < 1e-6:
            moment = unit_moment  # 1N*mm
        else:
            moment = 0.0
        # 保持 N·mm 单位，不进行转换
        return moment  # 保持 N·mm 单位

    def calculate_dense_deflection(self, num_points=100):
        """
        计算轴上密集点位的挠度，用于绘制挠曲线 (直接积分法)
        参数:
        num_points: 要计算的点位数量
        返回: 密集点位的挠度结果字典 {位置: 挠度值}
        """
        if not self.shaft_segments:
            return {}
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        # 生成密集点位
        dense_points = np.linspace(0, total_length, num_points)
        dense_results = {}
        
        # 使用直接积分法计算XY平面挠度
        xy_results = self.calculate_deflection_direct_integration(dense_points, plane='xy')
        # 使用直接积分法计算XZ平面挠度
        xz_results = self.calculate_deflection_direct_integration(dense_points, plane='xz')
        
        for point in dense_points:
            deflection_xy = xy_results.get(point, 0.0)
            deflection_xz = xz_results.get(point, 0.0)
            # 合成总挠度 - 保持符号信息
            total_deflection_magnitude = math.sqrt(deflection_xy**2 + deflection_xz**2)
            # 转换为微米
            deflection_xy_um = deflection_xy * 1000.0
            deflection_xz_um = deflection_xz * 1000.0
            total_deflection_um = total_deflection_magnitude * 1000.0
            # 确定挠度方向
            deflection_direction = "向上" if deflection_xy > 0 else "向下"
            dense_results[point] = {
                'deflection_xy': deflection_xy,
                'deflection_xz': deflection_xz,
                'total_deflection': total_deflection_magnitude,
                'deflection_xy_um': deflection_xy_um,
                'deflection_xz_um': deflection_xz_um,
                'total_deflection_um': total_deflection_um,
                'direction': deflection_direction
            }
        return dense_results

    def calculate_deflection_curve(self, num_points=100):
        """
        计算挠曲线 - 对从0到total_length的每个点位进行挠度求解 (能量法)
        使用完整的能量法计算
        参数:
        num_points: 要计算的点位数量
        返回: 挠度结果字典 {位置: 挠度值}
        """
        if not self.shaft_segments:
            return {}
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        # 生成密集点位
        positions = np.linspace(0, total_length, num_points)
        deflection_results = {}
        for i, position in enumerate(positions):
            if i % 10 == 0:  # 每10个点打印一次进度
                log.debug(f"  计算进度: {i+1}/{num_points} (位置: {position:.1f} mm)")
            # 使用完整的能量法计算该位置的挠度
            deflection = self.calculate_deflection_at_position_energy_method(position)
            deflection_results[position] = deflection
        return deflection_results

    def calculate_deflection_at_position_energy_method(self, position):
        """
        使用能量法计算指定位置的挠度
        这是完整的能量法实现，不是简化版本
        参数:
        position: 需要计算挠度的位置 (mm)
        返回: 挠度结果字典
        """
        if not self.segment_properties:
            self.calculate_segment_properties()
        if not self.bending_moments:
            log.debug("[ERROR] 未设置弯矩数据")
            return {'deflection_xy': 0.0, 'deflection_xz': 0.0, 'total_deflection': 0.0}
        # 计算xy平面挠度 - 使用完整的能量法
        deflection_xy = self.energy_method_calculation(position, 'xy')
        # 计算xz平面挠度 - 使用完整的能量法
        deflection_xz = self.energy_method_calculation(position, 'xz')
        # 合成总挠度 - 保持符号信息
        total_deflection_magnitude = math.sqrt(deflection_xy**2 + deflection_xz**2)
        # 转换为微米
        deflection_xy_um = deflection_xy * 1000.0
        deflection_xz_um = deflection_xz * 1000.0
        total_deflection_um = total_deflection_magnitude * 1000.0
        # 确定挠度方向
        deflection_direction = "向上" if deflection_xy > 0 else "向下"
        result = {
            'deflection_xy': deflection_xy,
            'deflection_xz': deflection_xz,
            'total_deflection': total_deflection_magnitude,
            'deflection_xy_um': deflection_xy_um,
            'deflection_xz_um': deflection_xz_um,
            'total_deflection_um': total_deflection_um,
            'direction': deflection_direction
        }
        return result

    def validate_unit_load_calculation(self, deflection_point, plane='xy'):
        """
        验证单位载荷弯矩计算的正确性
        通过检查关键位置的弯矩值是否合理来验证计算
        参数:
        deflection_point: 单位载荷作用位置 (mm)
        plane: 计算平面 ('xy' 或 'xz')
        返回: 验证结果字典
        """
        log.debug(f"=== 验证单位载荷弯矩计算 ===")
        log.debug(f"单位载荷位置: {deflection_point:.1f} mm, 平面: {plane}")
        # 获取轴承位置
        o_DE_bearing_force = self.bearing_params.get('o_DE_bearing_force', 0.0)
        o_NDE_bearing_force = self.bearing_params.get('o_NDE_bearing_force', 0.0)
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        log.debug(f"轴承位置: DE={o_DE_bearing_force:.1f}, NDE={o_NDE_bearing_force:.1f}")
        log.debug(f"轴总长度: {total_length:.1f}")
        # 计算单位载荷弯矩
        unit_moments = self.calculate_unit_load_moment(deflection_point, plane)
        # 验证关键位置的弯矩值
        validation_results = {
            'deflection_point': deflection_point,
            'plane': plane,
            'unit_moments': unit_moments,
            'checks': {}
        }
        # 检查1: 单位载荷位置的弯矩应连续（不为0）
        moment_at_load = self.calculate_unit_load_moment_at_position(deflection_point, deflection_point, plane)
        validation_results['checks']['moment_at_load_point'] = {
            'expected': 0.0,
            'actual': moment_at_load,
            'passed': abs(moment_at_load) < 1e-10
        }
        # 检查2: 轴承位置的弯矩应为0
        moment_at_DE = self.calculate_unit_load_moment_at_position(o_DE_bearing_force, deflection_point, plane)
        moment_at_NDE = self.calculate_unit_load_moment_at_position(o_NDE_bearing_force, deflection_point, plane)
        validation_results['checks']['moment_at_bearings'] = {
            'DE_expected': 0.0,
            'DE_actual': moment_at_DE,
            'NDE_expected': 0.0,
            'NDE_actual': moment_at_NDE,
            'passed': abs(moment_at_DE) < 1e-10 and abs(moment_at_NDE) < 1e-10
        }
        # 检查3: 弯矩值的连续性
        key_positions = sorted(unit_moments.keys())
        continuity_issues = []
        for i in range(len(key_positions) - 1):
            pos1, pos2 = key_positions[i], key_positions[i + 1]
            moment1, moment2 = unit_moments[pos1], unit_moments[pos2]
            # 检查弯矩值是否有不合理的跳跃
            if abs(moment2 - moment1) > 10.0 and abs(pos2 - pos1) < 1.0:
                continuity_issues.append(f"位置 {pos1:.1f}-{pos2:.1f}: {moment1:.3f} -> {moment2:.3f}")
        validation_results['checks']['continuity'] = {
            'issues': continuity_issues,
            'passed': len(continuity_issues) == 0
        }
        # 输出验证结果
        log.debug(f"验证结果:")
        for check_name, check_result in validation_results['checks'].items():
            status = "✅ 通过" if check_result['passed'] else "❌ 失败"
            log.debug(f"  {check_name}: {status}")
            if not check_result['passed']:
                log.debug(f"    详细信息: {check_result}")
        # 总结
        all_passed = all(check['passed'] for check in validation_results['checks'].values())
        if all_passed:
            log.debug(f"✅ 单位载荷弯矩计算验证通过")
        else:
            log.debug(f"❌ 单位载荷弯矩计算验证失败，请检查计算逻辑")
        return validation_results

    def _build_bending_params_for_moment_calculation(self):
        """
        构建用于弯矩计算的参数
        这个方法专门用于从bending_moments获取密集弯矩数据
        """
        if not self.shaft_segments:
            return {}
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        # 从载荷参数中提取关键信息
        o_Fr = self.load_params.get('o_Fr', 0.0)
        Fr = self.load_params.get('Fr', 0.0)
        # 从轴承参数中提取信息
        o_DE_bearing_force = self.bearing_params.get('o_DE_bearing_force', 0.0)
        o_NDE_bearing_force = self.bearing_params.get('o_NDE_bearing_force', total_length)
        # 构建bending_moments所需的参数格式
        params = {
            'total_length': total_length,
            'o_DE_bearing_force': o_DE_bearing_force,
            'o_NDE_bearing_force': o_NDE_bearing_force,
            'o_gear_force': o_Fr,
            'o_Ext_force_radial': o_Fr,
            'o_Ext_bending': 0.0,
            'Ext_force_radial': Fr,
            'Ext_bending': 0.0,
            'gear_force_radial': Fr,
            'gear_force_t': 0.0,
            'Fr_xy_DE_bearing': 0.0,
            'Fr_xy_NDE_bearing': 0.0,
            'Fr_xz_DE_bearing': 0.0,
            'Fr_xz_NDE_bearing': 0.0,
            'FR_extFr_xy_DE_bearing': 0.0,
            'FR_extFr_xy_NDE_bearing': 0.0,
            'o_DE_bearing_mid': o_DE_bearing_force,
            'o_NDE_bearing_mid': o_NDE_bearing_force,
            'Ext_force_axial': 0.0
        }
        # 根据载荷位置计算支反力
        if o_DE_bearing_force < o_Fr < o_NDE_bearing_force:
            params['Fr_xy_DE_bearing'] = Fr * (o_NDE_bearing_force - o_Fr) / (o_NDE_bearing_force - o_DE_bearing_force)
            params['Fr_xy_NDE_bearing'] = Fr * (o_Fr - o_DE_bearing_force) / (o_NDE_bearing_force - o_DE_bearing_force)
            params['FR_extFr_xy_DE_bearing'] = params['Fr_xy_DE_bearing']
            params['FR_extFr_xy_NDE_bearing'] = params['Fr_xy_NDE_bearing']
        return params

    def _build_bending_params(self):
        """
        构建bending_moments所需的参数
        """
        if not self.shaft_segments:
            return {}
        total_length = sum(seg['length'] for seg in self.shaft_segments)
        # 从载荷参数中提取关键信息
        o_Fr = self.load_params.get('o_Fr', 0.0)
        Fr = self.load_params.get('Fr', 0.0)
        Fr_direction = self.load_params.get('Fr_direction', 'down')
        # 从轴承参数中提取信息
        o_DE_bearing_force = self.bearing_params.get('o_DE_bearing_force', 0.0)
        o_NDE_bearing_force = self.bearing_params.get('o_NDE_bearing_force', total_length)
        # 构建bending_moments参数
        params = {
            'total_length': total_length,
            'o_DE_bearing_force': o_DE_bearing_force,
            'o_NDE_bearing_force': o_NDE_bearing_force,
            'o_gear_force': o_Fr,  # 假设齿轮力位置就是载荷位置
            'o_Ext_force_radial': o_Fr,  # 假设外部径向力位置就是载荷位置
            'o_Ext_bending': 0.0,  # 假设没有外部弯矩
            'Ext_force_radial': Fr,  # 外部径向力大小
            'Ext_bending': 0.0,  # 外部弯矩大小
            'gear_force_radial': Fr,  # 齿轮径向力
            'gear_force_t': 0.0,  # 齿轮切向力
            'Fr_xy_DE_bearing': 0.0,  # 需要根据载荷位置计算
            'Fr_xy_NDE_bearing': 0.0,  # 需要根据载荷位置计算
            'Fr_xz_DE_bearing': 0.0,  # 需要根据载荷位置计算
            'Fr_xz_NDE_bearing': 0.0,  # 需要根据载荷位置计算
            'FR_extFr_xy_DE_bearing': 0.0,  # 需要根据载荷位置计算
            'FR_extFr_xy_NDE_bearing': 0.0,  # 需要根据载荷位置计算
            'o_DE_bearing_mid': o_DE_bearing_force,  # 简化处理
            'o_NDE_bearing_mid': o_NDE_bearing_force,  # 简化处理
            'Ext_force_axial': 0.0  # 假设没有轴向力
        }
        # 根据载荷位置计算支反力
        if o_DE_bearing_force < o_Fr < o_NDE_bearing_force:
            # 载荷在两轴承之间
            params['Fr_xy_DE_bearing'] = Fr * (o_NDE_bearing_force - o_Fr) / (o_NDE_bearing_force - o_DE_bearing_force)
            params['Fr_xy_NDE_bearing'] = Fr * (o_Fr - o_DE_bearing_force) / (o_NDE_bearing_force - o_DE_bearing_force)
            params['FR_extFr_xy_DE_bearing'] = params['Fr_xy_DE_bearing']
            params['FR_extFr_xy_NDE_bearing'] = params['Fr_xy_NDE_bearing']
        return params

    def _convert_bending_moments_format(self, calculated_moments, params):
        """
        将bending_moments的计算结果转换为挠度计算器需要的格式
        """
        if not calculated_moments:
            return {}
        # 提取关键位置
        total_length = params.get('total_length', 0.0)
        o_DE_bearing_force = params.get('o_DE_bearing_force', 0.0)
        o_NDE_bearing_force = params.get('o_NDE_bearing_force', total_length)
        o_gear_force = params.get('o_gear_force', 0.0)
        # 构建关键位置点
        key_positions = [0.0, o_DE_bearing_force, o_gear_force, o_NDE_bearing_force, total_length]
        # 转换为挠度计算器格式
        bending_moments = {
            'FrMxy': {},
            'FR_extMxy': {},
            'B_extMxy': {},
            'FrMxz': {}
        }
        # 填充关键位置的弯矩值 - 注意：bending_moments返回的是N·m，需要转换为N·mm
        for pos in key_positions:
            # FrMxy - 轴承支反力产生的弯矩 (N·m -> N·mm)
            if pos <= o_DE_bearing_force:
                bending_moments['FrMxy'][pos] = 0.0
            elif pos >= o_NDE_bearing_force:
                bending_moments['FrMxy'][pos] = 0.0
            else:
                # 在两轴承之间，使用线性插值
                if pos <= o_gear_force:
                    # 在载荷位置左侧
                    bending_moments['FrMxy'][pos] = calculated_moments.get('Mxy_gear_force1', 0.0) * 1000.0
                else:
                    # 在载荷位置右侧
                    bending_moments['FrMxy'][pos] = calculated_moments.get('Mxy_gear_force2', 0.0) * 1000.0
            # FR_extMxy - 外部径向力产生的弯矩 (N·m -> N·mm)
            if pos <= o_DE_bearing_force:
                bending_moments['FR_extMxy'][pos] = 0.0
            elif pos >= o_NDE_bearing_force:
                bending_moments['FR_extMxy'][pos] = 0.0
            else:
                # 在两轴承之间
                if pos <= o_gear_force:
                    bending_moments['FR_extMxy'][pos] = calculated_moments.get('FR_Mxy_ext_radial_force', 0.0) * 1000.0
                else:
                    bending_moments['FR_extMxy'][pos] = calculated_moments.get('FR_Mxy_ext_radial_force', 0.0) * 1000.0
            # B_extMxy - 外部弯矩产生的弯矩 (N·m -> N·mm)
            bending_moments['B_extMxy'][pos] = calculated_moments.get('B_extMxy_DE_bearing_force', 0.0) * 1000.0
            # FrMxz - XZ平面弯矩 (N·m -> N·mm)
            if pos <= o_DE_bearing_force:
                bending_moments['FrMxz'][pos] = 0.0
            elif pos >= o_NDE_bearing_force:
                bending_moments['FrMxz'][pos] = 0.0
            else:
                # 在两轴承之间，使用线性插值
                if pos <= o_gear_force:
                    bending_moments['FrMxz'][pos] = calculated_moments.get('Mxz_gear_force1', 0.0) * 1000.0
                else:
                    bending_moments['FrMxz'][pos] = calculated_moments.get('Mxz_gear_force2', 0.0) * 1000.0
        log.debug(f"[DEBUG] 转换后的弯矩数据格式:")
        for moment_type, moments in bending_moments.items():
            log.debug(f"  {moment_type}: {moments}")
        return bending_moments
