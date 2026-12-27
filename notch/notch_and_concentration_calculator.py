# notch/notch_and_concentration_calculator.py
# 内建 DIN509-E 退刀槽标准表（serie, d_min, d_max, r, t1）
import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.notch_and_concentration_calculator")

DIN509_E_TABLE = [
    {"serie": "R1",   "d_min": 18,  "d_max": 50,  "r": 1.0,   "t1": 0.3},
    {"serie": "R1.2", "d_min": 18,  "d_max": 50,  "r": 1.2,   "t1": 0.2},
    {"serie": "R1.6", "d_min": 50,  "d_max": 80,  "r": 1.6,   "t1": 0.3},
    {"serie": "R2.5", "d_min": 80,  "d_max": 125, "r": 2.5,   "t1": 0.4},
    {"serie": "R4",   "d_min": 125, "d_max": 500, "r": 4.0,   "t1": 0.5},
]
DIN509_F_TABLE = [
    {"serie": "R1",   "d_min": 18,  "d_max": 50,  "r": 1.2,   "t1": 0.3},
    {"serie": "R1.6", "d_min": 50,  "d_max": 80,  "r": 1.6,   "t1": 0.3},
    {"serie": "R2.5", "d_min": 80,  "d_max": 125, "r": 2.5,   "t1": 0.4},
    {"serie": "R4",   "d_min": 125, "d_max": 500, "r": 4.0,   "t1": 0.5},
]

import math


def lookup_din509_t(standard_name, d_large):
    """按退刀槽标准查表（用**大端直径** d_large），返回 (r, t1)。

    '-' 或未知标准 → (0.0, 0.0)：不设退刀槽（r=0、t1=0 → t=step/2、无应力集中）。
    区间判定左闭右开 `d_min <= d_large < d_max`；超出表尾取最后一行。
    """
    if standard_name == "DIN509E":
        table = DIN509_E_TABLE
    elif standard_name == "DIN509F":
        table = DIN509_F_TABLE
    else:
        return 0.0, 0.0
    for row in table:
        if row["d_min"] <= d_large < row["d_max"]:
            return row["r"], row["t1"]
    return table[-1]["r"], table[-1]["t1"]


def compute_undercut_geometry(segments, standard_name):
    """由轴段列表 + 退刀槽标准算出全部退刀槽几何（**单一事实来源**）。

    生成规则：相邻两轴段之间必有一个台阶 → 一个退刀槽，位置取该台阶处（前一段末端）。

    每个退刀槽的字段：
        position / d_large / d_small / step / r / t1 / t(= step/2 + t1) /
        **d_notch = d_small - 2*t1**  ← 槽底直径，净截面用，等价于 `d_large - 2*t`
        r_over_t / d_small_over_d_large / r_over_d_small / phi

    ⚠️ `stress_calculator` 与 `services/safety.py` 都依赖本函数 —— 退刀槽的净截面口径
    （A/W/Wp 按 d_notch 算）只在这里定义一次，**别在别处复制这段查表逻辑**。
    """
    undercuts = []
    current_pos = 0.0
    diameters = [seg['diameter'] for seg in segments]
    lengths = [seg['length'] for seg in segments]

    for i in range(len(segments) - 1):
        current_pos += lengths[i]
        d1 = diameters[i]
        d2 = diameters[i + 1]
        larger_d = max(d1, d2)
        smaller_d = min(d1, d2)
        step = larger_d - smaller_d
        r, t1 = lookup_din509_t(standard_name, larger_d)
        total_t = step * 0.5 + t1

        # 计算额外的参数
        r_over_t = r / total_t if total_t > 0 else 0.0
        d_small_over_d_large = smaller_d / larger_d if larger_d > 0 else 0.0
        r_over_d_small = r / smaller_d if smaller_d > 0 else 0.0

        # 计算 phi = (4*sqrt(t/r)+2)^(-1)
        if r > 0 and d_small_over_d_large > 0.67:
            phi_denominator = 4 * math.sqrt(total_t / r) + 2
            phi = 1 / phi_denominator if phi_denominator != 0 else 0.0
        else:
            phi = 0.0

        undercuts.append({
            'position': current_pos,
            'd_large': larger_d,
            'd_small': smaller_d,
            'step': step,
            'r': r,
            't1': t1,
            't': total_t,
            'd_notch': smaller_d - 2.0 * t1,
            'r_over_t': r_over_t,
            'd_small_over_d_large': d_small_over_d_large,
            'r_over_d_small': r_over_d_small,
            'phi': phi
        })
    return undercuts


class NotchAndConcentrationCalculator:
    def __init__(self):
        self._axis_segments = []
        self._total_length = 0.0
        self.current_undercut_standard = "DIN509E"  # 默认
        self._notches = {
            'parallel_key': None,
            'splined_key': None,
            # P4b：连接元件列表（平键/花键各可多条）。`*_key` 保留为"第一条"，
            # 供 get_parallel_key() 等旧调用方与桌面 GUI 继续使用。
            'parallel_keys': [],
            'splined_keys': [],
            'v_notch': None,
            'rectangle_notch': None,
            'u_notch': None,
            'transverse_hole': None,
            'undercut': []
        }

    def set_undercut_standard(self, standard_name: str):
        """设置退刀槽标准（DIN509E / DIN509F / '-'）。

        ⚠️ 几何已知时必须**立即重算退刀槽**：本项目的调用序是
        `set_axis_geometry()`（内部会算退刀槽）在前、标准往往在其后才被设置，
        不重算就会让标准「滞后一拍」—— 旧缺陷正源于此：网页版整条路径从未
        调用过本函数（退刀槽标准下拉形同虚设，见 tests/test_undercut_standard.py）。
        """
        self.current_undercut_standard = standard_name
        if self._axis_segments:
            self._calculate_undercuts()

    def set_axis_geometry(self, segments):
        self._axis_segments = segments
        self._total_length = sum(seg['length'] for seg in segments)
        self._calculate_undercuts()

    def get_total_length(self):
        return self._total_length

    def _validate_position(self, position, name="缺口"):
        if not (0.0 <= position <= self._total_length):
            raise ValueError(f"{name}位置 {position} 超出轴范围 [0, {self._total_length:.2f}]")

    def _lookup_din509_t(self, d_large, step):
        """兼容旧调用方：转发到模块级 `lookup_din509_t`（单一事实来源）。"""
        return lookup_din509_t(self.current_undercut_standard, d_large)

    def _calculate_undercuts(self):
        """由轴段 + 当前标准算退刀槽（委托到模块级 `compute_undercut_geometry`）。"""
        self._notches['undercut'] = compute_undercut_geometry(
            self._axis_segments, self.current_undercut_standard)

    def get_undercuts(self):
        return self._notches['undercut']

    # === 用户可设置的缺口接口 ===
    def set_parallel_key(self, central_position, length):
        self._validate_position(central_position, "平键中心")
        if length <= 0:
            raise ValueError("平键长度必须 > 0")
        
        # 计算平键两个端部位置
        start_position = central_position - length / 2
        end_position = central_position + length / 2
        
        # 验证端部位置是否在轴范围内
        self._validate_position(start_position, "平键起始")
        self._validate_position(end_position, "平键结束")
        
        self._notches['parallel_key'] = {
            'central_position': central_position, 
            'length': length,
            'start_position': start_position,
            'end_position': end_position
        }
        # P4b：整体替换连接列表（重复调用幂等 —— apply_notch_settings 一次请求会被调用两次）
        self._notches['parallel_keys'] = [dict(self._notches['parallel_key'])]
        


    def set_splined_key(self, central_position, length, dBK, z, b):
        self._validate_position(central_position, "花键中心")
        if length <= 0 or dBK <= 0 or z <= 0 or b <= 0:
            raise ValueError("花键长度、小径、齿数和齿宽必须 > 0")
        
        # 计算花键两个端部位置
        start_position = central_position - length / 2
        end_position = central_position + length / 2
        
        # 验证端部位置是否在轴范围内
        self._validate_position(start_position, "花键起始")
        self._validate_position(end_position, "花键结束")
        
        self._notches['splined_key'] = {
            'central_position': central_position, 
            'length': length, 
            'dBK': dBK,
            'z': z,
            'b': b,
            'start_position': start_position,
            'end_position': end_position
        }
        # P4b：整体替换连接列表（幂等）
        self._notches['splined_keys'] = [dict(self._notches['splined_key'])]
        
        log.debug(f"[INFO] 花键设置完成: 中心位置={central_position:.2f}mm, 长度={length:.2f}mm, 小径={dBK:.2f}mm, 齿数={z}, 齿宽={b:.2f}mm")
        log.debug(f"[INFO] 花键端部位置: 起始={start_position:.2f}mm, 结束={end_position:.2f}mm")

    def set_v_notch(self, pos, t):
        self._validate_position(pos, "V形缺口")
        if t <= 0:
            raise ValueError("V形缺口深度 t 必须 > 0")
        self._notches['v_notch'] = {'pos': pos, 't': t}

    def set_rectangle_notch(self, pos, t, m, r=0.0):
        self._validate_position(pos, "矩形缺口")
        if t <= 0 or m <= 0:
            raise ValueError("t 和 m 必须 > 0")
        self._notches['rectangle_notch'] = {'pos': pos, 't': t, 'm': m, 'r': r}

    def set_u_notch(self, pos, t, r):
        self._validate_position(pos, "U形缺口")
        if t <= 0 or r <= 0:
            raise ValueError("t 和 r 必须 > 0")
        self._notches['u_notch'] = {'pos': pos, 't': t, 'r': r}

    def set_transverse_hole(self, pos, r):
        self._validate_position(pos, "横向销孔")
        if r <= 0:
            raise ValueError("孔半径 r 必须 > 0")
        self._notches['transverse_hole'] = {'pos': pos, 'r': r}

    def get_parallel_key(self):
        return self._notches['parallel_key']

    def get_parallel_keys(self):
        """全部平键连接（P4b）。旧路径只设过一条时返回该一条。"""
        keys = self._notches.get('parallel_keys') or []
        if keys:
            return list(keys)
        one = self._notches.get('parallel_key')
        return [one] if one else []

    def get_splined_keys(self):
        """全部花键连接（P4b）。"""
        keys = self._notches.get('splined_keys') or []
        if keys:
            return list(keys)
        one = self._notches.get('splined_key')
        return [one] if one else []

    def set_parallel_keys(self, keys):
        """按连接元件列表设置全部平键（整体替换，幂等）。

        keys: [{'position': 中心, 'length': 长度, 'name': 显示名(可选)}, ...]
        只声明了才校核 —— 空列表表示"无平键连接"，不产生任何平键校核截面。
        """
        norm = []
        for k in keys or ():
            pos = float(k['position'])
            length = float(k['length'])
            self._validate_position(pos, "平键中心")
            if length <= 0:
                raise ValueError("平键长度必须 > 0")
            start_position = pos - length / 2
            end_position = pos + length / 2
            self._validate_position(start_position, "平键起始")
            self._validate_position(end_position, "平键结束")
            item = {'central_position': pos, 'length': length,
                    'start_position': start_position, 'end_position': end_position}
            if k.get('name'):
                item['name'] = k['name']
            norm.append(item)
        self._notches['parallel_keys'] = norm
        self._notches['parallel_key'] = norm[0] if norm else None

    def set_splined_keys(self, keys):
        """按连接元件列表设置全部花键（整体替换，幂等）。"""
        norm = []
        for k in keys or ():
            pos = float(k['position'])
            length = float(k['length'])
            dBK = float(k['dBK'])
            z = int(k['z'])
            b = float(k['b'])
            self._validate_position(pos, "花键中心")
            if length <= 0 or dBK <= 0 or z <= 0 or b <= 0:
                raise ValueError("花键长度、小径、齿数和齿宽必须 > 0")
            item = {'central_position': pos, 'length': length,
                    'start_position': pos - length / 2, 'end_position': pos + length / 2,
                    'dBK': dBK, 'z': z, 'b': b}
            if k.get('name'):
                item['name'] = k['name']
            norm.append(item)
        self._notches['splined_keys'] = norm
        self._notches['splined_key'] = norm[0] if norm else None

    def get_splined_key(self):
        return self._notches['splined_key']

    def get_v_notch(self):
        return self._notches['v_notch']

    def get_rectangle_notch(self):
        return self._notches['rectangle_notch']

    def get_u_notch(self):
        return self._notches['u_notch']

    def get_transverse_hole(self):
        return self._notches['transverse_hole']

    def get_all_notches(self):
        return {k: v for k, v in self._notches.items() if v is not None and v != []}

    def _get_stress_at_position(self, stress_results, target_position, tolerance=1.0):
        """
        从应力结果中获取最接近目标位置的应力值
        
        参数:
        stress_results: 应力计算结果列表
        target_position: 目标位置 (mm)
        tolerance: 位置容差 (mm)
        
        返回:
        最接近位置的应力字典，如果没有找到则返回None
        """
        if not stress_results:
            return None
            
        # 找到最接近目标位置的结果
        closest_result = None
        min_distance = float('inf')
        
        for result in stress_results:
            distance = abs(result['position'] - target_position)
            if distance < min_distance and distance <= tolerance:
                min_distance = distance
                closest_result = result
        
        if closest_result:
            # 返回需要的应力值 - 添加缺失的平均应力值
            return {
                'sigma_zdm': closest_result['sigma_zdm'],    # 新增：拉压平均应力
                'sigma_zda': closest_result['sigma_zda'],
                'sigma_zdmax': closest_result['sigma_zdmax'],
                'sigma_bm': closest_result['sigma_bm'],      # 新增：弯曲平均应力
                'sigma_ba': closest_result['sigma_ba'],
                'sigma_bmax': closest_result['sigma_bmax'],
                'tau_tm': closest_result['tau_tm'],          # 新增：扭转平均应力
                'tau_ta': closest_result['tau_ta'],
                'tau_tmax': closest_result['tau_tmax'],
                'sigma_mv': closest_result['sigma_mv'],      # 保留：组合有效应力
                'tau_mv': closest_result['tau_mv']           # 保留：组合有效扭转应力
            }
        else:
            return None

    def _calculate_safety_factors_common(self, material_props, stress_at_position, 
                                       alpha_sigma_zd, alpha_sigma_b, alpha_tau,
                                       G_prime_sigma_zd, G_prime_sigma_b, G_prime_tau, 
                                       n_sigma_zd, n_sigma_b, n_tau,
                                       beta_sigma_zd, beta_sigma_b, beta_tau,
                                       K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                                       K_sigma_zd, K_sigma_b, K_tau,
                                       sigma_zdWK, sigma_bWK, tau_tWK,
                                       psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                                       K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                                       sigma_zdFK, sigma_bFK, tau_tFK):
        """
        通用的安全系数计算方法
        
        参数:
        material_props: 材料属性字典
        stress_at_position: 应力计算结果字典
        alpha_sigma_zd, alpha_sigma_b, alpha_tau: 应力集中系数
        G_prime_sigma_zd, G_prime_sigma_b, G_prime_tau: 应力梯度参数
        n_sigma_zd, n_sigma_b, n_tau: 缺口敏感度
        beta_sigma_zd, beta_sigma_b, beta_tau: 有效应力集中系数
        K2_d_zd, K2_d_b, K2_d_tau: 尺寸系数
        KF_sigma, KF_tau: 表面粗糙度系数
        K_sigma_zd, K_sigma_b, K_tau: 综合影响系数
        sigma_zdWK, sigma_bWK, tau_tWK: 疲劳极限
        psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K: 应力敏感性
        K2F_zd, K2F_b, K2F_tau: 屈服极限系数
        gamaF_zd, gamaF_b, gamaF_tau: 缺口系数
        sigma_zdFK, sigma_bFK, tau_tFK: 屈服极限
        
        返回:
        SF, SB, sigma_zdADK, sigma_bADK, tau_tADK
        """
        # 获取应力计算结果
        if stress_at_position:
            sigma_zda = stress_at_position['sigma_zda']  # 拉压应力幅值
            sigma_ba = stress_at_position['sigma_ba']    # 弯曲应力幅值
            tau_ta = stress_at_position['tau_ta']        # 扭转应力幅值
            sigma_mv = stress_at_position['sigma_mv']    # 平均应力
            tau_mv = stress_at_position['tau_mv']        # 平均扭转应力
            sigma_zdmax = stress_at_position['sigma_zdmax']  # 最大拉压应力
            sigma_bmax = stress_at_position['sigma_bmax']    # 最大弯曲应力
            tau_tmax = stress_at_position['tau_tmax']        # 最大扭转应力
        else:
            sigma_zda = 0.0
            sigma_ba = 0.0
            tau_ta = 0.0
            sigma_mv = 0.0
            tau_mv = 0.0
            sigma_zdmax = 0.0
            sigma_bmax = 0.0
            tau_tmax = 0.0
        
        # 判断和计算sigma_zdADK,sigma_bADK,tau_tADK
        if sigma_zda != 0:
            denominator_condition_zd = sigma_zdWK - sigma_zdFK * psi_zd_sigma_K
            condition_zd = sigma_mv / sigma_zda <= (sigma_zdFK - sigma_zdWK) / denominator_condition_zd if denominator_condition_zd != 0 else False
            if condition_zd:
                denominator_adk_zd = 1 + psi_zd_sigma_K * sigma_mv / sigma_zda
                if denominator_adk_zd != 0:
                    sigma_zdADK = sigma_zdWK / denominator_adk_zd
                else:
                    sigma_zdADK = 0.0
            else:
                denominator_adk_zd_alt = 1 + sigma_mv / sigma_zda
                if denominator_adk_zd_alt != 0:
                    sigma_zdADK = sigma_zdFK / denominator_adk_zd_alt
                else:
                    sigma_zdADK = 0.0
        else:
            sigma_zdADK = 0.0
        
        if sigma_ba != 0:
            denominator_condition_b = sigma_bWK - sigma_bFK * psi_b_sigma_K
            condition_b = sigma_mv / sigma_ba <= (sigma_bFK - sigma_bWK) / denominator_condition_b if denominator_condition_b != 0 else False
            if condition_b:
                denominator_adk_b = 1 + psi_b_sigma_K * sigma_mv / sigma_ba
                if denominator_adk_b != 0:
                    sigma_bADK = sigma_bWK / denominator_adk_b
                else:
                    sigma_bADK = 0.0
            else:
                denominator_adk_b_alt = 1 + sigma_mv / sigma_ba
                if denominator_adk_b_alt != 0:
                    sigma_bADK = sigma_bFK / denominator_adk_b_alt
                else:
                    sigma_bADK = 0.0
        else:
            sigma_bADK = 0.0
        
        if tau_ta != 0:
            denominator_condition_tau = tau_tWK - tau_tFK * psi_tau_t_K
            condition_tau = tau_mv / tau_ta <= (tau_tFK - tau_tWK) / denominator_condition_tau if denominator_condition_tau != 0 else False
            if condition_tau:
                denominator_adk_tau = 1 + psi_tau_t_K * tau_mv / tau_ta
                if denominator_adk_tau != 0:
                    tau_tADK = tau_tWK / denominator_adk_tau
                else:
                    tau_tADK = 0.0
            else:
                denominator_adk_tau_alt = 1 + tau_mv / tau_ta
                if denominator_adk_tau_alt != 0:
                    tau_tADK = tau_tFK / denominator_adk_tau_alt
                else:
                    tau_tADK = 0.0
        else:
            tau_tADK = 0.0
        
        # 计算疲劳失效安全系数和屈服失效安全系数
        term_zd = sigma_zda / sigma_zdADK if sigma_zda != 0 and sigma_zdADK != 0 else 0.0
        term_b = sigma_ba / sigma_bADK if sigma_ba != 0 and sigma_bADK != 0 else 0.0
        term_tau = tau_ta / tau_tADK if tau_ta != 0 and tau_tADK != 0 else 0.0
        
        # 疲劳失效安全系数 SF：三项都是幅值（恒非负）→ 守卫改用范数判零（与旧式等价，且显式覆盖除零）
        sf_norm = math.sqrt((term_zd + term_b) ** 2 + term_tau ** 2)
        SF = 1 / sf_norm if sf_norm > 0 else float('inf')
        
        term_zd_max = sigma_zdmax / sigma_zdFK if sigma_zdmax != 0 and sigma_zdFK != 0 else 0.0
        term_b_max = sigma_bmax / sigma_bFK if sigma_bmax != 0 and sigma_bFK != 0 else 0.0
        term_tau_max = tau_tmax / tau_tFK if tau_tmax != 0 and tau_tFK != 0 else 0.0
        
        # 屈服失效安全系数 SB：σ_zdmax（轴向）与 τ_tmax（扭矩）带符号，静强度只看幅值 →
        # 归一化项取绝对值；轴向与弯曲按最危险纤维「幅值同号叠加」：|t_zd| + |t_b|，再与扭转合成。
        # 守卫按范数判零：旧写法拿带符号代数和 (t_zd + t_b + t_tau) 作守卫，压应力或负扭矩
        # 主导时和 < 0 → 误报 inf（与公式平方自相矛盾）。
        sb_norm = math.sqrt((abs(term_zd_max) + abs(term_b_max)) ** 2 + term_tau_max ** 2)
        SB = 1 / sb_norm if sb_norm > 0 else float('inf')
        
        return SF, SB, sigma_zdADK, sigma_bADK, tau_tADK

    def _calculate_parallel_key_material_properties(self, shaft_material_properties, parallel_key_data):
        """
        计算平键区域的材料属性
        
        参数:
        shaft_material_properties: 轴段材料属性字典
        parallel_key_data: 平键数据
        
        返回:
        平键区域材料属性字典
        """
        if not parallel_key_data:
            return None
            
        # 获取平键中心位置
        central_position = parallel_key_data['central_position']
        
        # 找到平键所在轴段的材料属性
        segment_key = None
        for seg_key, seg_props in shaft_material_properties.items():
            if seg_props['start_position'] <= central_position <= seg_props['end_position']:
                segment_key = seg_key
                break
        
        if not segment_key:
            log.debug(f"[WARNING] 在平键位置 {central_position} 未找到对应的轴段材料属性")
            return None
        
        # 获取轴段材料属性
        segment_props = shaft_material_properties[segment_key]
        # 获取平键所在轴段的热处理有效直径和实际直径
        shaft_diameter_eff = segment_props.get('d_eff', segment_props.get('diameter', 0.0)) # 热处理直径
        shaft_diameter = segment_props.get('diameter', 0.0) # 实际直径
        
        # 验证直径数据
        if shaft_diameter <= 0:
            log.debug(f"[WARNING] 在平键位置 {central_position} 获取的轴直径无效: {shaft_diameter}")
            return None
        
   
        # 计算 K1_d_eff_sigma_B
        K1_d_eff_sigma_B = 1 - 0.26 * math.log10(shaft_diameter_eff/16)
        # 计算 K1_d_eff_sigma_S
        K1_d_eff_sigma_S = 1 - 0.34 * math.log10(shaft_diameter_eff/16)
        
        
        
        # 计算考虑尺寸效应的材料强度
        sigma_B_d = segment_props['sigma_B'] * K1_d_eff_sigma_B
        sigma_S_d = segment_props['sigma_S'] * K1_d_eff_sigma_S
        sigma_zdWK_dB = segment_props['sigma_zdW'] * K1_d_eff_sigma_B
        sigma_bWK_dB = segment_props['sigma_bW'] * K1_d_eff_sigma_B
        tau_tWK_dB = segment_props['tau_tW'] * K1_d_eff_sigma_B
        
        # 平键区域的表面粗糙度可能比轴段更高
        # 假设表面粗糙度为轴段与轴段相同
        surface_roughness = segment_props['surface_roughness'] 
        
        parallel_key_props = {
            'segment_key': segment_key,
            'start_position': parallel_key_data['start_position'],
            'end_position': parallel_key_data['end_position'],
            'central_position': central_position,
            'shaft_diameter': shaft_diameter,  # 添加实际直径字段
            'shaft_diameter_eff': shaft_diameter_eff,
            'K1_d_eff_sigma_B': K1_d_eff_sigma_B,
            'K1_d_eff_sigma_S': K1_d_eff_sigma_S,
            'sigma_B_d': sigma_B_d,
            'sigma_S_d': sigma_S_d,
            'sigma_zdWK_dB': sigma_zdWK_dB,
            'sigma_bWK_dB': sigma_bWK_dB,
            'tau_tWK_dB': tau_tWK_dB,
            'surface_roughness': surface_roughness,
            'sigma_B': segment_props['sigma_B'],
            'sigma_S': segment_props['sigma_S'],
            'sigma_zdW': segment_props['sigma_zdW'],
            'sigma_bW': segment_props['sigma_bW'],
            'tau_tW': segment_props['tau_tW']
        }
        
        log.debug(f"[INFO] 平键区域材料属性计算完成:")
        log.debug(f"  轴段直径: {shaft_diameter:.1f} mm")
        log.debug(f"  尺寸效应系数: K1_d_eff_sigma_B={K1_d_eff_sigma_B:.4f}, K1_d_eff_sigma_S={K1_d_eff_sigma_S:.4f}")
        log.debug(f"  考虑尺寸效应的材料强度:")
        log.debug(f"    sigma_B_d = {sigma_B_d:.1f} MPa, sigma_S_d = {sigma_S_d:.1f} MPa")
        log.debug(f"    sigma_zdWK_dB = {sigma_zdWK_dB:.1f} MPa, sigma_bWK_dB = {sigma_bWK_dB:.1f} MPa, tau_tWK_dB = {tau_tWK_dB:.1f} MPa")
        
        return parallel_key_props
    def _calculate_splined_key_material_properties(self, shaft_material_properties, splined_key_data):
        """
        计算花键区域的材料属性
        
        参数:
        shaft_material_properties: 轴段材料属性字典
        splined_key_data: 花键数据
        
        返回:
        花键区域材料属性字典
        """
        if not splined_key_data:
            return None
            
        # 获取花键中心位置
        central_position = splined_key_data['central_position']
        
        # 找到花键所在轴段的材料属性
        segment_key = None
        for seg_key, seg_props in shaft_material_properties.items():
            if seg_props['start_position'] <= central_position <= seg_props['end_position']:
                segment_key = seg_key
                break
        
        if not segment_key:
            log.debug(f"[WARNING] 在花键位置 {central_position} 未找到对应的轴段材料属性")
            return None
        
        # 获取轴段材料属性
        segment_props = shaft_material_properties[segment_key]
        # 获取花键所在轴段的热处理直径和实际直径
        shaft_diameter_eff = segment_props.get('d_eff', segment_props.get('diameter', 0.0)) # 热处理直径
        shaft_diameter = segment_props.get('diameter', 0.0) # 实际直径
        
        # 验证直径数据
        if shaft_diameter <= 0:
            log.debug(f"[WARNING] 在花键位置 {central_position} 获取的轴直径无效: {shaft_diameter}")
            return None
        
       
        # 计算 K1_d_eff_sigma_B
        K1_d_eff_sigma_B = 1 - 0.26 * math.log10(shaft_diameter_eff/16)
        # 计算 K1_d_eff_sigma_S
        K1_d_eff_sigma_S = 1 - 0.34 * math.log10(shaft_diameter_eff/16)
        
        # 计算考虑尺寸效应的材料强度
        sigma_B_d = segment_props['sigma_B'] * K1_d_eff_sigma_B
        sigma_S_d = segment_props['sigma_S'] * K1_d_eff_sigma_S
        sigma_zdWK_dB = segment_props['sigma_zdW'] * K1_d_eff_sigma_B
        sigma_bWK_dB = segment_props['sigma_bW'] * K1_d_eff_sigma_B
        tau_tWK_dB = segment_props['tau_tW'] * K1_d_eff_sigma_B
        
        # 花键区域的表面粗糙度可能比轴段更高
        # 假设表面粗糙度为轴段与轴段相同
        surface_roughness = segment_props['surface_roughness'] 
        
        splined_key_props = {
            'segment_key': segment_key,
            'start_position': splined_key_data['start_position'],
            'end_position': splined_key_data['end_position'],
            'central_position': central_position,
            'shaft_diameter': shaft_diameter,
            'K1_d_eff_sigma_B': K1_d_eff_sigma_B,
            'K1_d_eff_sigma_S': K1_d_eff_sigma_S,
            'sigma_B_d': sigma_B_d,
            'sigma_S_d': sigma_S_d,
            'sigma_zdWK_dB': sigma_zdWK_dB,
            'sigma_bWK_dB': sigma_bWK_dB,
            'tau_tWK_dB': tau_tWK_dB,
            'surface_roughness': surface_roughness,
            'sigma_B': segment_props['sigma_B'],
            'sigma_S': segment_props['sigma_S'],
            'sigma_zdW': segment_props['sigma_zdW'],
            'sigma_bW': segment_props['sigma_bW'],
            'tau_tW': segment_props['tau_tW']
        }
        
        log.debug(f"[INFO] 花键区域材料属性计算完成:")
        log.debug(f"  轴段直径: {shaft_diameter:.1f} mm")
        log.debug(f"  尺寸效应系数: K1_d_eff_sigma_B={K1_d_eff_sigma_B:.4f}, K1_d_eff_sigma_S={K1_d_eff_sigma_S:.4f}")
        log.debug(f"  考虑尺寸效应的材料强度:")
        log.debug(f"    sigma_B_d = {sigma_B_d:.1f} MPa, sigma_S_d = {sigma_S_d:.1f} MPa")
        log.debug(f"    sigma_zdWK_dB = {sigma_zdWK_dB:.1f} MPa, sigma_bWK_dB = {sigma_bWK_dB:.1f} MPa, tau_tWK_dB = {tau_tWK_dB:.1f} MPa")
        
        return splined_key_props
    
    
    def calculate_parallel_key_safety_factors(self, params, stress_calculator=None):
        """遍历全部平键连接，逐个算安全系数并合并（P4b）。

        单条连接时，产出的位置键与改动前**完全一致**（`parallel_key_平键起始_1` …），
        第 2 条起用 `parallel_key2_平键起始_1` …。
        """
        safety_factors = {}
        for idx, key_data in enumerate(self.get_parallel_keys()):
            prefix = 'parallel_key' if idx == 0 else f'parallel_key{idx + 1}'
            safety_factors.update(
                self._parallel_key_safety_one(params, stress_calculator, key_data, prefix))
        return safety_factors

    def _parallel_key_safety_one(self, params, stress_calculator, parallel_key_data,
                                 name_prefix='parallel_key'):
        """
        计算**一条**平键处的安全系数SF和SB（P4b：由上面的遍历方法逐条调用）
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        parallel_key_data: 该平键的几何（central_position/length/start_position/end_position）
        name_prefix: 结果位置键前缀（第 1 条沿用旧名 `parallel_key`）
        """
        safety_factors = {}
        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors

    
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 平键数据由调用方传入（P4b：由 calculate_parallel_key_safety_factors 遍历连接）
        if not parallel_key_data:
            log.debug("[WARNING] 未设置平键数据，无法计算安全系数")
            return safety_factors
        
        # 获取平键数量参数
        parallel_key_count = params.get('parallel_key_count', '单键')
        
        # 计算平键区域材料属性
        parallel_key_props = self._calculate_parallel_key_material_properties(shaft_material_properties, parallel_key_data)
        if not parallel_key_props:
            log.debug("[WARNING] 无法计算平键区域材料属性")
            return safety_factors
        
        # 平键有两个关键位置：起始位置和结束位置
        key_positions = [
            {'position': parallel_key_data['start_position'], 'name': '平键起始'},
            {'position': parallel_key_data['end_position'], 'name': '平键结束'}
        ]
        
        for i, pos_data in enumerate(key_positions):
            try:
                position = pos_data['position']
                name = pos_data['name']

                # 使用平键区域材料属性
                sigma_B_d = parallel_key_props['sigma_B_d']
                sigma_S_d = parallel_key_props['sigma_S_d']
                sigma_zdWK_dB = parallel_key_props['sigma_zdWK_dB']
                sigma_bWK_dB = parallel_key_props['sigma_bWK_dB']
                tau_tWK_dB = parallel_key_props['tau_tWK_dB']
                #使用轴段的粗糙度
                surface_roughness = parallel_key_props['surface_roughness']

                # 使用平键所在轴段的实际直径
                shaft_diameter = parallel_key_props['shaft_diameter']

                #计算beta_sigma_dBK，根据平键数量调整
                if parallel_key_count == "双键":
                    beta_sigma_dBK = 3.0*(sigma_B_d/1000.0)**0.38 * 1.15
                else:  # 单键
                    beta_sigma_dBK = 3.0*(sigma_B_d/1000.0)**0.38

                #计算beta_tau_dBK
                beta_tau_dBK = beta_sigma_dBK * 0.56 + 0.10
                #计算K3_dBK_zd,K3_dBK_b,K3_dBK_t
                #使用40mm参考直径
                K3_dBK_zd = 1- 0.2 * math.log10(beta_sigma_dBK)* math.log10(40/7.5)/math.log10(20)
                K3_dBK_b = K3_dBK_zd
                K3_dBK_t = 1-0.2*math.log10(beta_tau_dBK)*math.log10(40/7.5)/math.log10(20)
                
                #计算K3_d_zd,K3_d_b,K3_d_t
                if shaft_diameter>=7.5 and shaft_diameter<=150:
                    K3_d_zd = 1.0 - 0.2*math.log10(beta_sigma_dBK)*math.log10(shaft_diameter/7.5)/math.log10(20)
                else:
                    K3_d_zd = 1.0 - 0.2*math.log10(beta_sigma_dBK)
                
                K3_d_b = K3_d_zd

                if shaft_diameter>=7.5 and shaft_diameter<150:
                    K3_d_t = 1-0.2*math.log10(beta_tau_dBK)*math.log10(shaft_diameter/7.5)/math.log10(20)
                else:
                    K3_d_t = 1-0.2*math.log10(beta_tau_dBK)
             
                # 计算beta_sigma_zd/b/t
                beta_sigma_zd = K3_dBK_zd/K3_d_zd*beta_sigma_dBK
                beta_sigma_b = beta_sigma_zd
                beta_tau = K3_dBK_t/K3_d_t*beta_tau_dBK

                # 赋值K2_d_zd
                K2_d_zd = 1.0

                # 使用平键所在轴段的实际直径
                # 计算K2_d_b
                if 7.5 <= shaft_diameter < 150:
                    K2_d_b = 1 - 0.2 * math.log10(shaft_diameter / 7.5) / math.log10(20)
                elif shaft_diameter >= 150:
                    K2_d_b = 0.8
                
                # 赋值K2_d_tau
                K2_d_tau = K2_d_b
                
                # 赋值KF_sigma_zd/b/t
                KF_sigma = 1.0
                KF_tau = 1.0
                
                # 赋值KV（表面状态影响系数）
                KV = 1.0
                
                # 计算K_sigma_zd
                term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
                K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
                
                # 计算K_sigma_b
                term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
                K_sigma_b = term_k_b / KV if KV > 0 else 0.0
                
                # 计算K_tau
                term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
                K_tau = term_k_tau / KV if KV > 0 else 0.0
                
                # 计算sigma_zdWK
                sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
                
                # 计算sigma_bWK
                sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
                
                # 计算tau_tWK
                tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
                
                # 计算psi_zd_sigma_K
                denominator_zd = 2 * sigma_B_d - sigma_zdWK
                if denominator_zd > 0:
                    psi_zd_sigma_K = sigma_zdWK / denominator_zd
                else:
                    psi_zd_sigma_K = 0.0
                
                # 计算psi_b_sigma_K
                denominator_b = 2 * sigma_B_d - sigma_bWK
                if denominator_b > 0:
                    psi_b_sigma_K = sigma_bWK / denominator_b
                else:
                    psi_b_sigma_K = 0.0
                
                # 计算psi_tau_t_K
                denominator_tau = 2 * sigma_B_d - tau_tWK
                if denominator_tau > 0:
                    psi_tau_t_K = tau_tWK / denominator_tau
                else:
                    psi_tau_t_K = 0.0
                
                # 赋值K2F_zd,K2F_b,K2F_tau
                K2F_zd = 1.0
                K2F_b = 1.2
                K2F_tau = 1.2
                
                # 平键是非周向缺口，gamaF=1.0
                gamaF_zd = gamaF_b = gamaF_tau = 1.0
                
                # 计算sigma_zdFK,sigma_bFK,tau_tFK
                sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
                sigma_bFK = sigma_S_d * K2F_b * gamaF_b
                tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
                
                # 获取应力计算结果
                stress_at_position = self._get_stress_at_position(stress_results, position)
                if not stress_at_position:
                    log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
                
                # 使用通用方法计算安全系数
                # 对于平键，使用统一的参数
                SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                    parallel_key_props, stress_at_position,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                    K_sigma_zd, K_sigma_b, K_tau,
                    sigma_zdWK, sigma_bWK, tau_tWK,
                    psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                    K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                    sigma_zdFK, sigma_bFK, tau_tFK
                )
                
                # 存储计算结果 - 包含所有计算参数
                safety_factors[f'{name_prefix}_{name}_{i+1}'] = {
                    'position': position,
                    'name': name,
                    'shaft_diameter': shaft_diameter,
                    'sigma_B_d': sigma_B_d,
                    'sigma_S_d': sigma_S_d,
                    'sigma_zdWK_dB': sigma_zdWK_dB,
                    'sigma_bWK_dB': sigma_bWK_dB,
                    'tau_tWK_dB': tau_tWK_dB,
                    'surface_roughness': surface_roughness,
                    'K1_d_eff_sigma_B': parallel_key_props['K1_d_eff_sigma_B'],
                    'K1_d_eff_sigma_S': parallel_key_props['K1_d_eff_sigma_S'],
                    'beta_sigma_dBK': beta_sigma_dBK,
                    'beta_tau_dBK': beta_tau_dBK,
                    'K3_dBK_zd': K3_dBK_zd,
                    'K3_dBK_b': K3_dBK_b,
                    'K3_dBK_t': K3_dBK_t,
                    'K3_d_zd': K3_d_zd,
                    'K3_d_b': K3_d_b,
                    'K3_d_t': K3_d_t,
                    'beta_sigma_zd': beta_sigma_zd,
                    'beta_sigma_b': beta_sigma_b,
                    'beta_tau': beta_tau,
                    'K2_d_zd': K2_d_zd,
                    'K2_d_tau': K2_d_tau,
                    'K2_d_b': K2_d_b,
                    'KF_tau': KF_tau,
                    'KF_sigma': KF_sigma,
                    'KV': KV,
                    'K_sigma_zd': K_sigma_zd,
                    'K_sigma_b': K_sigma_b,
                    'K_tau': K_tau,
                    'sigma_zdWK': sigma_zdWK,
                    'sigma_bWK': sigma_bWK,
                    'tau_tWK': tau_tWK,
                    'psi_zd_sigma_K': psi_zd_sigma_K,
                    'psi_b_sigma_K': psi_b_sigma_K,
                    'psi_tau_t_K': psi_tau_t_K,
                    'K2F_zd': K2F_zd,
                    'K2F_b': K2F_b,
                    'K2F_tau': K2F_tau,
                    'gamaF_zd': gamaF_zd,
                    'gamaF_b': gamaF_b,
                    'gamaF_tau': gamaF_tau,
                    'sigma_zdFK': sigma_zdFK,
                    'sigma_bFK': sigma_bFK,
                    'tau_tFK': tau_tFK,
                    'stress_at_position': stress_at_position,
                    'SF': SF,
                    'SB': SB,
                    'sigma_zdADK': sigma_zdADK,
                    'sigma_bADK': sigma_bADK,
                    'tau_tADK': tau_tADK
                }
                
            except Exception as e:
                log.debug(f"[ERROR] 处理 {name} 时出现异常: {str(e)}")
                continue
        
        # 将安全系数计算结果添加到params中
        params['parallel_key_safety_factors'] = safety_factors
        
        return safety_factors
    
    def calculate_undercut_safety_factors(self, params, stress_calculator=None):
        """
        计算Undercut处的安全系数SF和SB
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        """
        safety_factors = {}
        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 确保undercuts是最新的（重新计算）
        if len(self._notches['undercut']) != len(self._axis_segments) - 1:
            self._calculate_undercuts()
        
        for i, undercut in enumerate(self._notches['undercut']):
            try:
                position = undercut['position']
                r = undercut['r']
                total_t = undercut['t']
                smaller_d = undercut['d_small']
                larger_d = undercut['d_large']
                phi = undercut['phi']
                
                # 找到对应轴段的材料属性
                segment_key = None
                for seg_key, seg_props in shaft_material_properties.items():
                    if seg_props['start_position'] <= position <= seg_props['end_position']:
                        segment_key = seg_key
                        break
                
                if not segment_key:
                    log.debug(f"[WARNING] 在位置 {position} 未找到对应的轴段材料属性")
                    continue
                
                material_props = shaft_material_properties[segment_key]
                sigma_B_d = material_props['sigma_B_d']
                sigma_S_d = material_props['sigma_S_d']
                sigma_zdWK_dB = material_props['sigma_zdWK_dB']
                sigma_bWK_dB = material_props['sigma_bWK_dB']
                tau_tWK_dB = material_props['tau_tWK_dB']
                surface_roughness = material_props['surface_roughness']
                
                # 计算应力集中系数
                # 计算alpha_sigma_zd
                term1_zd = 0.62 * r / total_t if total_t > 0 else 0.0
                term2_zd = 7 * r / smaller_d * (1 + 2 * r / smaller_d) ** 2 if smaller_d > 0 else 0.0
                
                if (term1_zd + term2_zd) > 0:
                    alpha_sigma_zd = 1 / math.sqrt(term1_zd + term2_zd) + 1
                else:
                    alpha_sigma_zd = 1.0
                
                # 计算alpha_sigma_b
                term1_b = 0.62 * r / total_t if total_t > 0 else 0.0
                term2_b = 11.6 * r / smaller_d * (1 + 2 * r / smaller_d) ** 2 if smaller_d > 0 else 0.0
                term3_b = 0.2 * (r/ total_t) ** 3 * smaller_d / larger_d if total_t > 0 and larger_d > 0 else 0.0
                alpha_sigma_b = 1 + 1 / math.sqrt(term1_b + term2_b + term3_b) if (term1_b + term2_b + term3_b) > 0 else 1.0
                
                
                # 计算alpha_tau
                term1_tau = 3.4 * r / total_t if total_t > 0 else 0.0
                term2_tau = 38 * r / smaller_d * (1 + 2 * r / smaller_d) ** 2 if smaller_d > 0 else 0.0
                term3_tau = (r / total_t) ** 2 * smaller_d / larger_d if total_t > 0 and larger_d > 0 else 0.0
                alpha_tau = 1 + 1 / math.sqrt(term1_tau + term2_tau + term3_tau) if (term1_tau + term2_tau + term3_tau) > 0 else 1.0
                
                # 计算G'_sigma (zd and b)
                G_prime_sigma_zd = G_prime_sigma_b = 2.3 * (1 + phi) / r if r > 0 else 0.0
                
                # 计算G'_tau
                G_prime_tau = 1.15 / r if r > 0 else 0.0
                
                # 计算n_sigma(zd and b)
                n_sigma_zd = 1 + math.sqrt(G_prime_sigma_zd) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_sigma_zd > 0 else 1.0
                n_sigma_b = 1 + math.sqrt(G_prime_sigma_b) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_sigma_b > 0 else 1.0
                
                # 计算n_tau
                n_tau = 1 + math.sqrt(G_prime_tau) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_tau > 0 else 1.0
                
                # 计算beta_sigma_zd
                beta_sigma_zd = alpha_sigma_zd / n_sigma_zd if n_sigma_zd > 0 else alpha_sigma_zd
                
                # 计算beta_sigma_b
                beta_sigma_b = alpha_sigma_b / n_sigma_b if n_sigma_b > 0 else alpha_sigma_b
                
                # 计算beta_tau
                beta_tau = alpha_tau / n_tau if n_tau > 0 else alpha_tau
                
                # 赋值K2_d_zd
                K2_d_zd = 1.0
                
                # 计算K2_d_b
                if 7.5 <= smaller_d < 150:
                    K2_d_b = 1 - 0.2 * math.log10(smaller_d / 7.5) / math.log10(20)
                elif smaller_d >= 150:
                    K2_d_b = 0.8
                else:
                    K2_d_b = 1.0
                
                # 赋值K2_d_tau
                K2_d_tau = K2_d_b
                
                # 计算KF_sigma(zd and b)(表面粗糙度影响系数)
                if surface_roughness > 0 and sigma_B_d > 0:
                    KF_sigma = 1 - 0.22 * math.log10(surface_roughness) * (math.log10(sigma_B_d / 20) - 1)
                else:
                    KF_sigma = 1.0
                
                # 计算KF_tau
                KF_tau = 0.575 * KF_sigma + 0.425
                
                # 赋值KV（表面状态影响系数）
                KV = 1.0
                
                # 计算K_sigma_zd
                term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
                K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
                
                # 计算K_sigma_b
                term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
                K_sigma_b = term_k_b / KV if KV > 0 else 0.0
                
                # 计算K_tau
                term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
                K_tau = term_k_tau / KV if KV > 0 else 0.0
                
                # 计算sigma_zdWK
                sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
                
                # 计算sigma_bWK
                sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
                
                # 计算tau_tWK
                tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
                
                # 计算psi_zd_sigma_K
                denominator_zd = 2 * sigma_B_d - sigma_zdWK
                if denominator_zd > 0:
                    psi_zd_sigma_K = sigma_zdWK / denominator_zd
                else:
                    psi_zd_sigma_K = 0.0
                
                # 计算psi_b_sigma_K
                denominator_b = 2 * sigma_B_d - sigma_bWK
                if denominator_b > 0:
                    psi_b_sigma_K = sigma_bWK / denominator_b
                else:
                    psi_b_sigma_K = 0.0
                
                # 计算psi_tau_t_K
                denominator_tau = 2 * sigma_B_d - tau_tWK
                if denominator_tau > 0:
                    psi_tau_t_K = tau_tWK / denominator_tau
                else:
                    psi_tau_t_K = 0.0
                
                # 赋值K2F_zd,K2F_b,K2F_tau
                K2F_zd = 1.0
                K2F_b = 1.2
                K2F_tau = 1.2
                
                # 计算gamaF_zd,gamaF_b,gamaF_tau
                if alpha_sigma_zd <= 1.5:
                    gamaF_zd = gamaF_b = 1.0
                elif 1.5 < alpha_sigma_zd <= 2.0:
                    gamaF_zd = gamaF_b = 1.05
                elif 2.0 < alpha_sigma_zd <= 3.0:
                    gamaF_zd = gamaF_b = 1.1
                else:
                    gamaF_zd = gamaF_b = 1.15
                gamaF_tau = 1.0
                
                # 计算sigma_zdFK,sigma_bFK,tau_tFK
                sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
                sigma_bFK = sigma_S_d * K2F_b * gamaF_b
                tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
                
                # 获取应力计算结果
                stress_at_position = self._get_stress_at_position(stress_results, position)
                if not stress_at_position:
                    log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
                
                # 使用通用方法计算安全系数
                SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                    material_props, stress_at_position,
                    alpha_sigma_zd, alpha_sigma_b, alpha_tau,
                    G_prime_sigma_zd, G_prime_sigma_b,G_prime_tau, n_sigma_zd, n_sigma_b,n_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                    K_sigma_zd, K_sigma_b, K_tau,
                    sigma_zdWK, sigma_bWK, tau_tWK,
                    psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                    K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                    sigma_zdFK, sigma_bFK, tau_tFK
                )
                
                # 存储计算结果 - 包含所有计算参数
                safety_factors[f'undercut_{i+1}'] = {
                    'position': position,
                    'd_large': larger_d,
                    'd_small': smaller_d,
                    'r': r,
                    't': total_t,
                    'sigma_B_d': material_props['sigma_B_d'],
                    'sigma_S_d': material_props['sigma_S_d'],
                    'sigma_zdWK_dB': material_props['sigma_zdWK_dB'],
                    'sigma_bWK_dB': material_props['sigma_bWK_dB'],
                    'tau_tWK_dB': material_props['tau_tWK_dB'],
                    'surface_roughness': material_props['surface_roughness'],
                    'K1_d_eff_sigma_B': material_props.get('K1_d_eff_sigma_B', 1.0),
                    'K1_d_eff_sigma_S': material_props.get('K1_d_eff_sigma_S', 1.0),
                    'alpha_sigma_zd': alpha_sigma_zd,
                    'alpha_sigma_b': alpha_sigma_b,
                    'alpha_tau': alpha_tau,
                    'G_prime_sigma_zd': G_prime_sigma_zd,
                    'G_prime_sigma_b': G_prime_sigma_b,
                    'G_prime_tau': G_prime_tau,
                    'n_sigma_zd': n_sigma_zd,
                    'n_sigma_b': n_sigma_b,
                    'n_tau': n_tau,
                    'beta_sigma_zd': beta_sigma_zd,
                    'beta_sigma_b': beta_sigma_b,
                    'beta_tau': beta_tau,
                    'K2_d_zd': K2_d_zd,
                    'K2_d_tau': K2_d_tau,
                    'K2_d_b': K2_d_b,
                    'KF_tau': KF_tau,
                    'KF_sigma': KF_sigma,
                    'KV': KV,
                    'K_sigma_zd': K_sigma_zd,
                    'K_sigma_b': K_sigma_b,
                    'K_tau': K_tau,
                    'sigma_zdWK': sigma_zdWK,
                    'sigma_bWK': sigma_bWK,
                    'tau_tWK': tau_tWK,
                    'psi_zd_sigma_K': psi_zd_sigma_K,
                    'psi_b_sigma_K': psi_b_sigma_K,
                    'psi_tau_t_K': psi_tau_t_K,
                    'K2F_zd': K2F_zd,
                    'K2F_b': K2F_b,
                    'K2F_tau': K2F_tau,
                    'gamaF_zd': gamaF_zd,
                    'gamaF_b': gamaF_b,
                    'gamaF_tau': gamaF_tau,
                    'sigma_zdFK': sigma_zdFK,
                    'sigma_bFK': sigma_bFK,
                    'tau_tFK': tau_tFK,
                    'stress_at_position': stress_at_position,
                    'SF': SF,
                    'SB': SB,
                    'sigma_zdADK': sigma_zdADK,
                    'sigma_bADK': sigma_bADK,
                    'tau_tADK': tau_tADK
                }
                
            except Exception as e:
                log.debug(f"[ERROR] 处理 undercut_{i+1} 时出现异常: {str(e)}")
                continue
        
        # 将安全系数计算结果添加到params中
        params['safety_factors'] = safety_factors
        
        return safety_factors

    
    
    def calculate_splined_key_safety_factors(self, params, stress_calculator=None):
        """遍历全部花键连接，逐个算安全系数并合并（P4b）。

        单条连接时位置键与改动前完全一致（`splined_key_花键起始_1` …），
        第 2 条起用 `splined_key2_花键起始_1` …。
        """
        safety_factors = {}
        for idx, key_data in enumerate(self.get_splined_keys()):
            prefix = 'splined_key' if idx == 0 else f'splined_key{idx + 1}'
            safety_factors.update(
                self._splined_key_safety_one(params, stress_calculator, key_data, prefix))
        return safety_factors

    def _splined_key_safety_one(self, params, stress_calculator, splined_key_data,
                                name_prefix='splined_key'):
        """
        计算**一条**花键处的安全系数SF和SB（P4b：由上面的遍历方法逐条调用）
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        splined_key_data: 该花键的几何
        name_prefix: 结果位置键前缀（第 1 条沿用旧名 `splined_key`）
        """
        safety_factors = {}
        

        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 花键数据由调用方传入（P4b）
        if not splined_key_data:
            log.debug("[WARNING] 未设置花键数据，无法计算安全系数")
            return safety_factors
        

        
        # 检查截面属性参数
        shaft_section_properties = params.get('shaft_section_properties', [])

        
        # 检查花键位置的截面属性
        splined_sections = [s for s in shaft_section_properties if s.get('is_splined_key', False)]

        # 计算花键区域材料属性
        splined_key_props = self._calculate_splined_key_material_properties(shaft_material_properties, splined_key_data)
        if not splined_key_props:
            return safety_factors
        
        # 花键有两个关键位置：起始位置和结束位置
        key_positions = [
            {'position': splined_key_data['start_position'], 'name': '花键起始'},
            {'position': splined_key_data['end_position'], 'name': '花键结束'}
        ]
        
        for i, pos_data in enumerate(key_positions):
            try:
                position = pos_data['position']
                name = pos_data['name']

                # 使用花键区域材料属性
                sigma_B_d = splined_key_props['sigma_B_d']
                sigma_S_d = splined_key_props['sigma_S_d']
                sigma_zdWK_dB = splined_key_props['sigma_zdWK_dB']
                sigma_bWK_dB = splined_key_props['sigma_bWK_dB']
                tau_tWK_dB = splined_key_props['tau_tWK_dB']
                #使用轴段的粗糙度
                surface_roughness = splined_key_props['surface_roughness']

                # 使用花键所在轴段的实际直径
                shaft_diameter = splined_key_props['shaft_diameter']

                #计算beta_tau_dBK
                beta_tau_dBK = math.exp(4.2*10**(-7)*sigma_B_d**2)

                #计算beta_sigma_dBK
                beta_sigma_dBK = 1.0 + 0.45*(beta_tau_dBK - 1.0)

               
                #计算K3_dBK_zd,K3_dBK_b,K3_dBK_t
                #使用花键的dBK=29mm的参考直径
                K3_dBK_zd = 1- 0.2 * math.log10(beta_sigma_dBK)* math.log10(29/7.5)/math.log10(20)
                K3_dBK_b = K3_dBK_zd
                K3_dBK_t = 1-0.2*math.log10(beta_tau_dBK)*math.log10(29/7.5)/math.log10(20)
                
                #计算K3_d_zd,K3_d_b,K3_d_t
                if shaft_diameter>=7.5 and shaft_diameter<=150:
                    K3_d_zd = 1.0 - 0.2*math.log10(beta_sigma_dBK)*math.log10(shaft_diameter/7.5)/math.log10(20)
                else:
                    K3_d_zd = 1.0 - 0.2*math.log10(beta_sigma_dBK)
                
                K3_d_b = K3_d_zd

                if shaft_diameter>=7.5 and shaft_diameter<150:
                    K3_d_t = 1-0.2*math.log10(beta_tau_dBK)*math.log10(shaft_diameter/7.5)/math.log10(20)
                else:
                    K3_d_t = 1-0.2*math.log10(beta_tau_dBK)
             
                # 计算beta_sigma_zd/b/t
                beta_sigma_zd = K3_dBK_zd/K3_d_zd*beta_sigma_dBK
                beta_sigma_b = beta_sigma_zd
                beta_tau = K3_dBK_t/K3_d_t*beta_tau_dBK

                # 赋值K2_d_zd
                K2_d_zd = 1.0
                
                # 计算K2_d_b
                if 7.5 <= shaft_diameter < 150:
                    K2_d_b = 1 - 0.2 * math.log10(shaft_diameter / 7.5) / math.log10(20)
                elif shaft_diameter >= 150:
                    K2_d_b = 0.8
                
                # 赋值K2_d_tau
                K2_d_tau = K2_d_b
                
                # 赋值KF_sigma_zd/b/t
                KF_sigma = 1.0
                KF_tau = 1.0
                
                # 赋值KV（表面状态影响系数）
                KV = 1.0
                
                # 计算K_sigma_zd
                term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
                K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
                
                # 计算K_sigma_b
                term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
                K_sigma_b = term_k_b / KV if KV > 0 else 0.0
                
                # 计算K_tau
                term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
                K_tau = term_k_tau / KV if KV > 0 else 0.0
                
                # 计算sigma_zdWK
                sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
                
                # 计算sigma_bWK
                sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
                
                # 计算tau_tWK
                tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
                
                # 计算psi_zd_sigma_K
                denominator_zd = 2 * sigma_B_d - sigma_zdWK
                if denominator_zd > 0:
                    psi_zd_sigma_K = sigma_zdWK / denominator_zd
                else:
                    psi_zd_sigma_K = 0.0
                
                # 计算psi_b_sigma_K
                denominator_b = 2 * sigma_B_d - sigma_bWK
                if denominator_b > 0:
                    psi_b_sigma_K = sigma_bWK / denominator_b
                else:
                    psi_b_sigma_K = 0.0
                
                # 计算psi_tau_t_K
                denominator_tau = 2 * sigma_B_d - tau_tWK
                if denominator_tau > 0:
                    psi_tau_t_K = tau_tWK / denominator_tau
                else:
                    psi_tau_t_K = 0.0
                
                # 赋值K2F_zd,K2F_b,K2F_tau
                K2F_zd = 1.0
                K2F_b = 1.2
                K2F_tau = 1.2
                
                # 花键是非轴向缺口，gamaF=1.0
                gamaF_zd = gamaF_b = gamaF_tau = 1.0
                
                # 计算sigma_zdFK,sigma_bFK,tau_tFK
                sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
                sigma_bFK = sigma_S_d * K2F_b * gamaF_b
                tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
                
                # 获取应力计算结果
                stress_at_position = self._get_stress_at_position(stress_results, position)
                if not stress_at_position:
                    log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
                
                # 使用通用方法计算安全系数
                # 对于花键，使用统一的参数
                SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                    splined_key_props, stress_at_position,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    beta_sigma_zd, beta_sigma_b, beta_tau,
                    K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                    K_sigma_zd, K_sigma_b, K_tau,
                    sigma_zdWK, sigma_bWK, tau_tWK,
                    psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                    K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                    sigma_zdFK, sigma_bFK, tau_tFK
                )
                
                # 存储计算结果 - 包含所有计算参数
                safety_factors[f'{name_prefix}_{name}_{i+1}'] = {
                    'position': position,
                    'name': name,
                    'splined_key_d': splined_key_data['dBK'],  # 修正：使用用户输入的花键小径，而不是轴段直径
                    'splined_key_z': splined_key_data['z'],    # 添加花键齿数
                    'splined_key_b': splined_key_data['b'],    # 添加花键齿宽
                    'shaft_diameter_eff': splined_key_props.get('shaft_diameter_eff', 0.0),
                    'sigma_B_d': sigma_B_d,
                    'sigma_S_d': sigma_S_d,
                    'sigma_zdWK_dB': sigma_zdWK_dB,
                    'sigma_bWK_dB': sigma_bWK_dB,
                    'tau_tWK_dB': tau_tWK_dB,
                    'surface_roughness': surface_roughness,
                    'K1_d_eff_sigma_B': splined_key_props['K1_d_eff_sigma_B'],
                    'K1_d_eff_sigma_S': splined_key_props['K1_d_eff_sigma_S'],
                    'beta_sigma_dBK': beta_sigma_dBK,
                    'beta_tau_dBK': beta_tau_dBK,
                    'K3_dBK_zd': K3_dBK_zd,
                    'K3_dBK_b': K3_dBK_b,
                    'K3_dBK_t': K3_dBK_t,
                    'K3_d_zd': K3_d_zd,
                    'K3_d_b': K3_d_b,
                    'K3_d_t': K3_d_t,
                    'beta_sigma_zd': beta_sigma_zd,
                    'beta_sigma_b': beta_sigma_b,
                    'beta_tau': beta_tau,
                    'K2_d_zd': K2_d_zd,
                    'K2_d_tau': K2_d_tau,
                    'K2_d_b': K2_d_b,
                    'KF_tau': KF_tau,
                    'KF_sigma': KF_sigma,
                    'KV': KV,
                    'K_sigma_zd': K_sigma_zd,
                    'K_sigma_b': K_sigma_b,
                    'K_tau': K_tau,
                    'sigma_zdWK': sigma_zdWK,
                    'sigma_bWK': sigma_bWK,
                    'tau_tWK': tau_tWK,
                    'psi_zd_sigma_K': psi_zd_sigma_K,
                    'psi_b_sigma_K': psi_b_sigma_K,
                    'psi_tau_t_K': psi_tau_t_K,
                    'K2F_zd': K2F_zd,
                    'K2F_b': K2F_b,
                    'K2F_tau': K2F_tau,
                    'gamaF_zd': gamaF_zd,
                    'gamaF_b': gamaF_b,
                    'gamaF_tau': gamaF_tau,
                    'sigma_zdFK': sigma_zdFK,
                    'sigma_bFK': sigma_bFK,
                    'tau_tFK': tau_tFK,
                    'stress_at_position': stress_at_position,
                    'SF': SF,
                    'SB': SB,
                    'sigma_zdADK': sigma_zdADK,
                    'sigma_bADK': sigma_bADK,
                    'tau_tADK': tau_tADK,
                    # 添加更多计算参数用于显示
                    'sigma_B': splined_key_props.get('sigma_B', 0.0),
                    'sigma_S': splined_key_props.get('sigma_S', 0.0),
                    'sigma_zdW': splined_key_props.get('sigma_zdW', 0.0),
                    'sigma_bW': splined_key_props.get('sigma_bW', 0.0),
                    'tau_tW': splined_key_props.get('tau_tW', 0.0),
                    'central_position': splined_key_data['central_position'],
                    'start_position': splined_key_data['start_position'],
                    'end_position': splined_key_data['end_position'],
                    'length': splined_key_data['length'],
                    'dBK': splined_key_data['dBK']
                }
                
            except Exception as e:
                log.debug(f"[ERROR] 处理 {name} 时出现异常: {str(e)}")
                continue
        
        # 将安全系数计算结果添加到params中
        params['splined_key_safety_factors'] = safety_factors
        
        return safety_factors

    def calculate_U_notch_safety_factors(self, params, stress_calculator=None):
        """
        计算U形缺口处的安全系数SF和SB
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        """
        safety_factors = {}
        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 检查是否有U形缺口数据
        u_notch_data = self._notches['u_notch']
        if not u_notch_data:
            log.debug("[WARNING] 未设置U形缺口数据，无法计算安全系数")
            return safety_factors
        
        try:
            position = u_notch_data['pos']
            r = u_notch_data['r']
            total_t = u_notch_data['t']
            
            # 找到对应轴段的材料属性
            segment_key = None
            for seg_key, seg_props in shaft_material_properties.items():
                if seg_props['start_position'] <= position <= seg_props['end_position']:
                    segment_key = seg_key
                    break
            
            if not segment_key:
                log.debug(f"[WARNING] 在位置 {position} 未找到对应的轴段材料属性")
                return safety_factors
            
            material_props = shaft_material_properties[segment_key]
            sigma_B_d = material_props['sigma_B_d']
            sigma_S_d = material_props['sigma_S_d']
            sigma_zdWK_dB = material_props['sigma_zdWK_dB']
            sigma_bWK_dB = material_props['sigma_bWK_dB']
            tau_tWK_dB = material_props['tau_tWK_dB']
            surface_roughness = material_props['surface_roughness']
            
            # 获取轴段直径
            shaft_diameter = material_props['diameter']
            smaller_d = shaft_diameter - 2 * total_t  # 假设U形缺口在轴表面
            larger_d = shaft_diameter
            
            # 计算phi值（与undercut相同逻辑）
            if r > 0 and smaller_d / larger_d > 0.67:
                phi_denominator = 4 * math.sqrt(total_t / r) + 2
                phi = 1 / phi_denominator if phi_denominator != 0 else 0.0
            else:
                phi = 0.0
            
            # 计算应力集中系数
            # 计算alpha_sigma_zd
            term1_zd = 0.22 * r / total_t if total_t > 0 else 0.0
            term2_zd = 2.74 * r / smaller_d * (1 + 2 * r / smaller_d) ** 2 if smaller_d > 0 else 0.0
            
            if (term1_zd + term2_zd) > 0:
                alpha_sigma_zd = 1 / math.sqrt(term1_zd + term2_zd) + 1
            else:
                alpha_sigma_zd = 1.0
            
            # 计算alpha_sigma_b
            term1_b = 0.2 * r / total_t if total_t > 0 else 0.0
            term2_b = 5.5 * r / smaller_d * (1 + 2 * r / smaller_d) ** 2 if smaller_d > 0 else 0.0
            alpha_sigma_b = 1 + 1 / math.sqrt(term1_b + term2_b) if (term1_b + term2_b) > 0 else 1.0
            
            
            # 计算alpha_tau
            term1_tau = 0.7 * r / total_t if total_t > 0 else 0.0
            term2_tau = 20.6 * r / smaller_d * (1 + 2 * r / smaller_d) ** 2 if smaller_d > 0 else 0.0
            alpha_tau = 1 + 1 / math.sqrt(term1_tau + term2_tau) if (term1_tau + term2_tau) > 0 else 1.0
            
            # 计算G'_sigma (zd and b)
            G_prime_sigma_zd = G_prime_sigma_b = 2.0 * (1 + phi) / r if r > 0 else 0.0
            
            # 计算G'_tau
            G_prime_tau = 1.0 / r if r > 0 else 0.0
            
            # 计算n_sigma(zd and b)
            n_sigma_zd = 1 + math.sqrt(G_prime_sigma_zd) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_sigma_zd > 0 else 1.0
            n_sigma_b = 1 + math.sqrt(G_prime_sigma_b) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_sigma_b > 0 else 1.0
            
            # 计算n_tau
            n_tau = 1 + math.sqrt(G_prime_tau) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_tau > 0 else 1.0
            
            # 计算beta_sigma_zd
            beta_sigma_zd = alpha_sigma_zd / n_sigma_zd if n_sigma_zd > 0 else alpha_sigma_zd
            
            # 计算beta_sigma_b
            beta_sigma_b = alpha_sigma_b / n_sigma_b if n_sigma_b > 0 else alpha_sigma_b
            
            # 计算beta_tau
            beta_tau = alpha_tau / n_tau if n_tau > 0 else alpha_tau
            
            # 赋值K2_d_zd
            K2_d_zd = 1.0
            
            # 计算K2_d_b
            if 7.5 <= smaller_d < 150:
                K2_d_b = 1 - 0.2 * math.log10(smaller_d / 7.5) / math.log10(20)
            elif smaller_d >= 150:
                K2_d_b = 0.8
            else:
                K2_d_b = 1.0
            
            # 赋值K2_d_tau
            K2_d_tau = K2_d_b
            
            # 计算KF_sigma(zd and b)(表面粗糙度影响系数)
            if surface_roughness > 0 and sigma_B_d > 0:
                KF_sigma = 1 - 0.22 * math.log10(surface_roughness) * (math.log10(sigma_B_d / 20) - 1)
            else:
                KF_sigma = 1.0
            
            # 计算KF_tau
            KF_tau = 0.575 * KF_sigma + 0.425
            
            # 赋值KV（表面状态影响系数）
            KV = 1.0
            
            # 计算K_sigma_zd
            term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
            K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
            
            # 计算K_sigma_b
            term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
            K_sigma_b = term_k_b / KV if KV > 0 else 0.0
            
            # 计算K_tau
            term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
            K_tau = term_k_tau / KV if KV > 0 else 0.0
            
            # 计算sigma_zdWK
            sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
            
            # 计算sigma_bWK
            sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
            
            # 计算tau_tWK
            tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
            
            # 计算psi_zd_sigma_K
            denominator_zd = 2 * sigma_B_d - sigma_zdWK
            if denominator_zd > 0:
                psi_zd_sigma_K = sigma_zdWK / denominator_zd
            else:
                psi_zd_sigma_K = 0.0
            
            # 计算psi_b_sigma_K
            denominator_b = 2 * sigma_B_d - sigma_bWK
            if denominator_b > 0:
                psi_b_sigma_K = sigma_bWK / denominator_b
            else:
                psi_b_sigma_K = 0.0
            
            # 计算psi_tau_t_K
            denominator_tau = 2 * sigma_B_d - tau_tWK
            if denominator_tau > 0:
                psi_tau_t_K = tau_tWK / denominator_tau
            else:
                psi_tau_t_K = 0.0
            
            # 赋值K2F_zd,K2F_b,K2F_tau
            K2F_zd = 1.0
            K2F_b = 1.2
            K2F_tau = 1.2
            
            # 计算gamaF_zd,gamaF_b,gamaF_tau
            if alpha_sigma_zd <= 1.5:
                gamaF_zd = gamaF_b = 1.0
            elif 1.5 < alpha_sigma_zd <= 2.0:
                gamaF_zd = gamaF_b = 1.05
            elif 2.0 < alpha_sigma_zd <= 3.0:
                gamaF_zd = gamaF_b = 1.1
            else:
                gamaF_zd = gamaF_b = 1.15
            gamaF_tau = 1.0
            
            # 计算sigma_zdFK,sigma_bFK,tau_tFK
            sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
            sigma_bFK = sigma_S_d * K2F_b * gamaF_b
            tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
            
            # 获取应力计算结果
            stress_at_position = self._get_stress_at_position(stress_results, position)
            if not stress_at_position:
                log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
            
            # 使用通用方法计算安全系数
            SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                material_props, stress_at_position,
                alpha_sigma_zd, alpha_sigma_b, alpha_tau,
                G_prime_sigma_zd,G_prime_sigma_b, G_prime_tau, n_sigma_zd, n_sigma_b,n_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                K_sigma_zd, K_sigma_b, K_tau,
                sigma_zdWK, sigma_bWK, tau_tWK,
                psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                sigma_zdFK, sigma_bFK, tau_tFK
            )
            
            # 存储计算结果 - 包含所有计算参数
            safety_factors['u_notch'] = {
                'position': position,
                'd_large': larger_d,
                'd_small': smaller_d,
                'r': r,
                't': total_t,
                'sigma_B_d': material_props['sigma_B_d'],
                'sigma_S_d': material_props['sigma_S_d'],
                'sigma_zdWK_dB': material_props['sigma_zdWK_dB'],
                'sigma_bWK_dB': material_props['sigma_bWK_dB'],
                'tau_tWK_dB': material_props['tau_tWK_dB'],
                'surface_roughness': material_props['surface_roughness'],
                'alpha_sigma_zd': alpha_sigma_zd,
                'alpha_sigma_b': alpha_sigma_b,
                'alpha_tau': alpha_tau,
                'G_prime_sigma_zd': G_prime_sigma_zd,
                'G_prime_sigma_b': G_prime_sigma_b,
                'G_prime_tau': G_prime_tau,
                'n_sigma_zd': n_sigma_zd,
                'n_sigma_b': n_sigma_b,
                'n_tau': n_tau,
                'beta_sigma_zd': beta_sigma_zd,
                'beta_sigma_b': beta_sigma_b,
                'beta_tau': beta_tau,
                'K2_d_zd': K2_d_zd,
                'K2_d_tau': K2_d_tau,
                'K2_d_b': K2_d_b,
                'KF_tau': KF_tau,
                    'KF_sigma': KF_sigma,
                    'KV': KV,
                    'K_sigma_zd': K_sigma_zd,
                    'K_sigma_b': K_sigma_b,
                    'K_tau': K_tau,
                'sigma_zdWK': sigma_zdWK,
                'sigma_bWK': sigma_bWK,
                'tau_tWK': tau_tWK,
                'psi_zd_sigma_K': psi_zd_sigma_K,
                'psi_b_sigma_K': psi_b_sigma_K,
                'psi_tau_t_K': psi_tau_t_K,
                'K2F_zd': K2F_zd,
                'K2F_b': K2F_b,
                'K2F_tau': K2F_tau,
                'gamaF_zd': gamaF_zd,
                'gamaF_b': gamaF_b,
                'gamaF_tau': gamaF_tau,
                'sigma_zdFK': sigma_zdFK,
                'sigma_bFK': sigma_bFK,
                'tau_tFK': tau_tFK,
                'stress_at_position': stress_at_position,
                'SF': SF,
                'SB': SB,
                'sigma_zdADK': sigma_zdADK,
                'sigma_bADK': sigma_bADK,
                'tau_tADK': tau_tADK
            }
            
        except Exception as e:
            log.debug(f"[ERROR] 处理U形缺口时出现异常: {str(e)}")
        
        # 将安全系数计算结果添加到params中
        params['u_notch_safety_factors'] = safety_factors
        
        return safety_factors
    
    def calculate_transverse_hole_safety_factors(self, params, stress_calculator=None):
        """
        计算横向销孔处的安全系数SF和SB
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        """
        safety_factors = {}
        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 检查是否有横向销孔数据
        transverse_hole_data = self._notches['transverse_hole']
        if not transverse_hole_data:
            log.debug("[WARNING] 未设置横向销孔数据，无法计算安全系数")
            return safety_factors
        
        try:
            position = transverse_hole_data['pos']
            r = transverse_hole_data['r']
            
            # 找到对应轴段的材料属性
            segment_key = None
            for seg_key, seg_props in shaft_material_properties.items():
                if seg_props['start_position'] <= position <= seg_props['end_position']:
                    segment_key = seg_key
                    break
            
            if not segment_key:
                log.debug(f"[WARNING] 在位置 {position} 未找到对应的轴段材料属性")
                return safety_factors
            
            material_props = shaft_material_properties[segment_key]
            sigma_B_d = material_props['sigma_B_d']
            sigma_S_d = material_props['sigma_S_d']
            sigma_zdWK_dB = material_props['sigma_zdWK_dB']
            sigma_bWK_dB = material_props['sigma_bWK_dB']
            tau_tWK_dB = material_props['tau_tWK_dB']
            surface_roughness = material_props['surface_roughness']
            
            # 获取轴段直径
            shaft_diameter = material_props['diameter']

            # 计算应力集中系数
            # 计算alpha_sigma_zd
            alpha_sigma_zd = 3.0 - 2.0 * r / shaft_diameter
                
            # 计算alpha_sigma_b
                
            alpha_sigma_b = 3.0 + 1.4 * (2 * r / shaft_diameter) - 2.8 * math.sqrt(2.0 * r / shaft_diameter)
                
                
            # 计算alpha_tau
                
            alpha_tau = 2.023 - 1.125*math.sqrt(2.0*r/shaft_diameter)
                
            # 计算G'_sigma (zd and b)
            G_prime_sigma_zd = 2.3 / r if r > 0 else 0.0
            G_prime_sigma_b = 2.3/r +2/shaft_diameter
                
            # 计算G'_tau
            G_prime_tau = 1.15 / r + 2/ shaft_diameter if r > 0 else 0.0
                
            # 计算n_sigma(zd and b)
            n_sigma_zd = 1 + math.sqrt(G_prime_sigma_zd) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_sigma_zd > 0 else 1.0
            n_sigma_b = 1 + math.sqrt(G_prime_sigma_b) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_sigma_b > 0 else 1.0

                
            # 计算n_tau
            n_tau = 1 + math.sqrt(G_prime_tau) * 10 ** (-(0.33 + sigma_S_d / 712)) if G_prime_tau > 0 else 1.0
                
            # 计算beta_sigma_zd
            beta_sigma_zd = alpha_sigma_zd / n_sigma_zd if n_sigma_zd > 0 else alpha_sigma_zd
                
            # 计算beta_sigma_b
            beta_sigma_b = alpha_sigma_b / n_sigma_b if n_sigma_b > 0 else alpha_sigma_b
                
            # 计算beta_tau
            beta_tau = alpha_tau / n_tau if n_tau > 0 else alpha_tau
                
            # 赋值K2_d_zd
            K2_d_zd = 1.0
                
            # 计算K2_d_b
            if 7.5 <= shaft_diameter < 150:
                K2_d_b = 1 - 0.2 * math.log10(shaft_diameter / 7.5) / math.log10(20)
            elif shaft_diameter >= 150:
                K2_d_b = 0.8
            else:
                K2_d_b = 1.0
                
            # 赋值K2_d_tau
            K2_d_tau = K2_d_b
                
            # 计算KF_sigma(zd and b)(表面粗糙度影响系数)
            if surface_roughness > 0 and sigma_B_d > 0:
                KF_sigma = 1 - 0.22 * math.log10(surface_roughness) * (math.log10(sigma_B_d / 20) - 1)
            else:
                KF_sigma = 1.0
                
            # 计算KF_tau
            KF_tau = 0.575 * KF_sigma + 0.425
                
            # 赋值KV（表面状态影响系数）
            KV = 1.0
                
            # 计算K_sigma_zd
            term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
            K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
                
            # 计算K_sigma_b
            term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
            K_sigma_b = term_k_b / KV if KV > 0 else 0.0
            
            # 计算K_tau
            term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
            K_tau = term_k_tau / KV if KV > 0 else 0.0
            
            # 计算sigma_zdWK
            sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
            
            # 计算sigma_bWK
            sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
            
            # 计算tau_tWK
            tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
            
            # 计算psi_zd_sigma_K
            denominator_zd = 2 * sigma_B_d - sigma_zdWK
            if denominator_zd > 0:
                psi_zd_sigma_K = sigma_zdWK / denominator_zd
            else:
                psi_zd_sigma_K = 0.0
            
            # 计算psi_b_sigma_K
            denominator_b = 2 * sigma_B_d - sigma_bWK
            if denominator_b > 0:
                psi_b_sigma_K = sigma_bWK / denominator_b
            else:
                psi_b_sigma_K = 0.0
            
            # 计算psi_tau_t_K
            denominator_tau = 2 * sigma_B_d - tau_tWK
            if denominator_tau > 0:
                psi_tau_t_K = tau_tWK / denominator_tau
            else:
                psi_tau_t_K = 0.0
            
            # 赋值K2F_zd,K2F_b,K2F_tau
            K2F_zd = 1.0
            K2F_b = 1.2
            K2F_tau = 1.2
            
            # 计算gamaF_zd,gamaF_b,gamaF_tau
            if alpha_sigma_zd <= 1.5:
                gamaF_zd = gamaF_b = 1.0
            elif 1.5 < alpha_sigma_zd <= 2.0:
                gamaF_zd = gamaF_b = 1.05
            elif 2.0 < alpha_sigma_zd <= 3.0:
                gamaF_zd = gamaF_b = 1.1
            else:
                gamaF_zd = gamaF_b = 1.15
            gamaF_tau = 1.0
            
            # 计算sigma_zdFK,sigma_bFK,tau_tFK
            sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
            sigma_bFK = sigma_S_d * K2F_b * gamaF_b
            tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
            
            # 获取应力计算结果
            stress_at_position = self._get_stress_at_position(stress_results, position)
            if not stress_at_position:
                log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
            
            # 使用通用方法计算安全系数
            # 对于横向销孔，使用统一的G_prime_sigma和n_sigma参数
            # 这里使用G_prime_sigma_b和n_sigma_b作为统一参数
            SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                material_props, stress_at_position,
                alpha_sigma_zd, alpha_sigma_b, alpha_tau,
                G_prime_sigma_zd, G_prime_sigma_b, G_prime_tau,
                n_sigma_b, n_sigma_b, n_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                K_sigma_zd, K_sigma_b, K_tau,
                sigma_zdWK, sigma_bWK, tau_tWK,
                psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                sigma_zdFK, sigma_bFK, tau_tFK
            )
            
            # 存储计算结果 - 包含所有计算参数
            safety_factors[f'transverse_hole'] = {
                'position': position,
                'd': shaft_diameter,
                'r': r,
                'sigma_B_d': material_props['sigma_B_d'],
                'sigma_S_d': material_props['sigma_S_d'],
                'sigma_zdWK_dB': material_props['sigma_zdWK_dB'],
                'sigma_bWK_dB': material_props['sigma_bWK_dB'],
                'tau_tWK_dB': material_props['tau_tWK_dB'],
                'surface_roughness': material_props['surface_roughness'],
                'alpha_sigma_zd': alpha_sigma_zd,
                'alpha_sigma_b': alpha_sigma_b,
                'alpha_tau': alpha_tau,
                'G_prime_sigma_zd': G_prime_sigma_zd,
                'G_prime_sigma_b':G_prime_sigma_b,
                'G_prime_tau': G_prime_tau,
                'n_sigma_zd': n_sigma_zd,
                'n_sigma_b':n_sigma_b,
                'n_tau': n_tau,
                'beta_sigma_zd': beta_sigma_zd,
                'beta_sigma_b': beta_sigma_b,
                'beta_tau': beta_tau,
                'K2_d_zd': K2_d_zd,
                'K2_d_tau': K2_d_tau,
                'K2_d_b': K2_d_b,
                'KF_tau': KF_tau,
                'KF_sigma': KF_sigma,
                'KV': KV,
                'K_sigma_zd': K_sigma_zd,
                'K_sigma_b': K_sigma_b,
                'K_tau': K_tau,
                'sigma_zdWK': sigma_zdWK,
                'sigma_bWK': sigma_bWK,
                'tau_tWK': tau_tWK,
                'psi_zd_sigma_K': psi_zd_sigma_K,
                'psi_b_sigma_K': psi_b_sigma_K,
                'psi_tau_t_K': psi_tau_t_K,
                'K2F_zd': K2F_zd,
                'K2F_b': K2F_b,
                'K2F_tau': K2F_tau,
                'gamaF_zd': gamaF_zd,
                'gamaF_b': gamaF_b,
                'gamaF_tau': gamaF_tau,
                'sigma_zdFK': sigma_zdFK,
                'sigma_bFK': sigma_bFK,
                'tau_tFK': tau_tFK,
                'stress_at_position': stress_at_position,
                'SF': SF,
                'SB': SB,
                'sigma_zdADK': sigma_zdADK,
                'sigma_bADK': sigma_bADK,
                'tau_tADK': tau_tADK
            }
            
        except Exception as e:
            log.debug(f"[ERROR] 处理 transverse_hole 时出现异常: {str(e)}")
            
        # 将安全系数计算结果添加到params中
        params['safety_factors'] = safety_factors
        
        return safety_factors
    
    def calculate_V_notch_safety_factors(self, params, stress_calculator=None):
        """
        计算V形缺口处的安全系数SF和SB
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        """
        safety_factors = {}
        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 检查是否有V形缺口数据
        v_notch_data = self._notches['v_notch']
        if not v_notch_data:
            log.debug("[WARNING] 未设置V形缺口数据，无法计算安全系数")
            return safety_factors
        
        try:
            position = v_notch_data['pos']
            total_t = v_notch_data['t']
            
            # 找到对应轴段的材料属性
            segment_key = None
            for seg_key, seg_props in shaft_material_properties.items():
                if seg_props['start_position'] <= position <= seg_props['end_position']:
                    segment_key = seg_key
                    break
            
            if not segment_key:
                log.debug(f"[WARNING] 在位置 {position} 未找到对应的轴段材料属性")
                return safety_factors
            
            material_props = shaft_material_properties[segment_key]
            sigma_B_d = material_props['sigma_B_d']
            sigma_S_d = material_props['sigma_S_d']
            sigma_zdWK_dB = material_props['sigma_zdWK_dB']
            sigma_bWK_dB = material_props['sigma_bWK_dB']
            tau_tWK_dB = material_props['tau_tWK_dB']

            # V形缺口表面粗糙度按20um计算
            surface_roughness = 20.0
            
            # 获取轴段直径
            shaft_diameter = material_props['diameter']
            smaller_d = shaft_diameter - 2 * total_t  # 假设V形缺口在轴表面
            larger_d = shaft_diameter
            
            # 对于V形缺口，假设半径r为0.1（尖锐缺口）
            r = 0.1
            
            # 计算应力集中系数
            # 计算beta_sigma_dBK_zd
            beta_sigma_dBK_zd = 0.109 * sigma_B_d / 100.0 + 1.074
            
            # 计算beta_sigma_dBK_b
            beta_sigma_dBK_b = 0.0923 * sigma_B_d / 100.0 + 0.985
            
            # 计算beta_tau_dBK
            beta_tau_dBK = 0.80 * beta_sigma_dBK_b

            #计算K3_dBK_zd,K3_dBK_b,K3_dBK_t
            #使用V形缺口的dBK=15mm的参考直径
            K3_dBK_zd = 1- 0.2 * math.log10(beta_sigma_dBK_zd)* math.log10(15/7.5)/math.log10(20)
            K3_dBK_b = 1- 0.2 * math.log10(beta_sigma_dBK_b)* math.log10(15/7.5)/math.log10(20)
            K3_dBK_t = 1-0.2*math.log10(beta_tau_dBK)*math.log10(15/7.5)/math.log10(20)

            # 计算K3_d_zd/b/t
            #使用轴段实际直径
            K3_d_zd = 1- 0.2 * math.log10(beta_sigma_dBK_zd)* math.log10(smaller_d/7.5)/math.log10(20)
            K3_d_b = 1- 0.2 * math.log10(beta_sigma_dBK_b)* math.log10(smaller_d/7.5)/math.log10(20)
            K3_d_t = 1-0.2*math.log10(beta_tau_dBK)*math.log10(smaller_d/7.5)/math.log10(20)

            #计算beta_sigma_zd/b,beta_tau
            beta_sigma_zd = beta_sigma_dBK_zd * K3_dBK_zd / K3_d_zd
            beta_sigma_b = beta_sigma_dBK_b * K3_dBK_b / K3_d_b
            beta_tau = beta_tau_dBK * K3_dBK_t / K3_d_t
            
            # 赋值K2_d_zd
            K2_d_zd = 1.0
            
            # 计算K2_d_b
            if 7.5 <= smaller_d < 150:
                K2_d_b = 1 - 0.2 * math.log10(smaller_d / 7.5) / math.log10(20)
            elif smaller_d >= 150:
                K2_d_b = 0.8
            else:
                K2_d_b = 1.0
            
            # 赋值K2_d_tau
            K2_d_tau = K2_d_b

           
            # 计算KF_sigma(zd and b)(表面粗糙度影响系数)
            if surface_roughness > 0 and sigma_B_d > 0:
                KF_sigma = 1 - 0.22 * math.log10(surface_roughness) * (math.log10(sigma_B_d / 20) - 1)
            else:
                KF_sigma = 1.0
            
            # 计算KF_tau
            KF_tau = 0.575 * KF_sigma + 0.425
            
            # 赋值KV（表面状态影响系数）
            KV = 1.0
            
            # 计算K_sigma_zd
            term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
            K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
            
            # 计算K_sigma_b
            term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
            K_sigma_b = term_k_b / KV if KV > 0 else 0.0
            
            # 计算K_tau
            term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
            K_tau = term_k_tau / KV if KV > 0 else 0.0
            
            # 计算sigma_zdWK
            sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
            
            # 计算sigma_bWK
            sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
            
            # 计算tau_tWK
            tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
            
            # 计算psi_zd_sigma_K
            denominator_zd = 2 * sigma_B_d - sigma_zdWK
            if denominator_zd > 0:
                psi_zd_sigma_K = sigma_zdWK / denominator_zd
            else:
                psi_zd_sigma_K = 0.0
            
            # 计算psi_b_sigma_K
            denominator_b = 2 * sigma_B_d - sigma_bWK
            if denominator_b > 0:
                psi_b_sigma_K = sigma_bWK / denominator_b
            else:
                psi_b_sigma_K = 0.0
            
            # 计算psi_tau_t_K
            denominator_tau = 2 * sigma_B_d - tau_tWK
            if denominator_tau > 0:
                psi_tau_t_K = tau_tWK / denominator_tau
            else:
                psi_tau_t_K = 0.0
            
            # 赋值K2F_zd,K2F_b,K2F_tau
            K2F_zd = 1.0
            K2F_b = 1.2
            K2F_tau = 1.2
            
            # 计算gamaF_zd,gamaF_b,gamaF_tau
            if beta_sigma_zd <= 1.5:
                gamaF_zd = gamaF_b = 1.0
            elif 1.5 < beta_sigma_zd <= 2.0:
                gamaF_zd = gamaF_b = 1.05
            elif 2.0 < beta_sigma_zd <= 3.0:
                gamaF_zd = gamaF_b = 1.1
            else:
                gamaF_zd = gamaF_b = 1.15
            gamaF_tau = 1.0
            
            # 计算sigma_zdFK,sigma_bFK,tau_tFK
            sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
            sigma_bFK = sigma_S_d * K2F_b * gamaF_b
            tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
            
            # 获取应力计算结果
            stress_at_position = self._get_stress_at_position(stress_results, position)
            if not stress_at_position:
                log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
            
            # 使用通用方法计算安全系数
            SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                material_props, stress_at_position,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                K_sigma_zd, K_sigma_b, K_tau,
                sigma_zdWK, sigma_bWK, tau_tWK,
                psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                sigma_zdFK, sigma_bFK, tau_tFK
            )
            
            # 存储计算结果 - 包含所有计算参数
            safety_factors['v_notch'] = {
                'position': position,
                'd_large': larger_d,
                'd_small': smaller_d,
                'r': r,
                't': total_t,
                'sigma_B_d': material_props['sigma_B_d'],
                'sigma_S_d': material_props['sigma_S_d'],
                'sigma_zdWK_dB': material_props['sigma_zdWK_dB'],
                'sigma_bWK_dB': material_props['sigma_bWK_dB'],
                'tau_tWK_dB': material_props['tau_tWK_dB'],
                'surface_roughness': material_props['surface_roughness'],
                'beta_sigma_dBK_zd': beta_sigma_dBK_zd,
                'beta_sigma_dBK_b': beta_sigma_dBK_b,
                'beta_tau_dBK': beta_tau_dBK,
                'K3_dBK_zd': K3_dBK_zd,
                'K3_dBK_b': K3_dBK_b,
                'K3_dBK_t': K3_dBK_t,
                'K3_d_zd': K3_d_zd,
                'K3_d_b': K3_d_b,
                'K3_d_t': K3_d_t,
                'beta_sigma_zd': beta_sigma_zd,
                'beta_sigma_b': beta_sigma_b,
                'beta_tau': beta_tau,
                'K2_d_zd': K2_d_zd,
                'K2_d_tau': K2_d_tau,
                'K2_d_b': K2_d_b,
                'KF_tau': KF_tau,
                'KF_sigma': KF_sigma,
                'KV': KV,
                'K_sigma_zd': K_sigma_zd,
                'K_sigma_b': K_sigma_b,
                'K_tau': K_tau,
                'sigma_zdWK': sigma_zdWK,
                'sigma_bWK': sigma_bWK,
                'tau_tWK': tau_tWK,
                'psi_zd_sigma_K': psi_zd_sigma_K,
                'psi_b_sigma_K': psi_b_sigma_K,
                'psi_tau_t_K': psi_tau_t_K,
                'K2F_zd': K2F_zd,
                'K2F_b': K2F_b,
                'K2F_tau': K2F_tau,
                'gamaF_zd': gamaF_zd,
                'gamaF_b': gamaF_b,
                'gamaF_tau': gamaF_tau,
                'sigma_zdFK': sigma_zdFK,
                'sigma_bFK': sigma_bFK,
                'tau_tFK': tau_tFK,
                'stress_at_position': stress_at_position,
                'SF': SF,
                'SB': SB,
                'sigma_zdADK': sigma_zdADK,
                'sigma_bADK': sigma_bADK,
                'tau_tADK': tau_tADK
            }
            
        except Exception as e:
            log.debug(f"[ERROR] 处理V形缺口时出现异常: {str(e)}")
        
        # 将安全系数计算结果添加到params中
        params['v_notch_safety_factors'] = safety_factors
        
        return safety_factors
    def calculate_rect_notch_safety_factors(self, params, stress_calculator=None):
        """
        计算矩形缺口处的安全系数SF和SB
        
        参数:
        params: 包含材料属性等参数的字典
        stress_calculator: StressCalculator实例，用于获取应力计算结果
        """
        safety_factors = {}
        
        # 获取材料属性
        shaft_material_properties = params.get('shaft_material_properties', {})
        if not shaft_material_properties:
            log.debug("[WARNING] 未找到材料属性，无法计算安全系数")
            return safety_factors
        
        # 获取应力计算结果
        if stress_calculator is None:
            log.debug("[WARNING] 未提供应力计算器，无法计算安全系数")
            return safety_factors
            
        stress_results = stress_calculator.get_stress_results()
        if not stress_results:
            log.debug("[WARNING] 未找到应力计算结果，无法计算安全系数")
            return safety_factors
        
        # 检查是否有矩形缺口数据
        rect_notch_data = self._notches['rectangle_notch']
        if not rect_notch_data:
            log.debug("[WARNING] 未设置矩形缺口数据，无法计算安全系数")
            return safety_factors
        
        try:
            position = rect_notch_data['pos']
            total_t = rect_notch_data['t']
            
            # 找到对应轴段的材料属性
            segment_key = None
            for seg_key, seg_props in shaft_material_properties.items():
                if seg_props['start_position'] <= position <= seg_props['end_position']:
                    segment_key = seg_key
                    break
            
            if not segment_key:
                log.debug(f"[WARNING] 在位置 {position} 未找到对应的轴段材料属性")
                return safety_factors
            
            material_props = shaft_material_properties[segment_key]
            sigma_B_d = material_props['sigma_B_d']
            sigma_S_d = material_props['sigma_S_d']
            sigma_zdWK_dB = material_props['sigma_zdWK_dB']
            sigma_bWK_dB = material_props['sigma_bWK_dB']
            tau_tWK_dB = material_props['tau_tWK_dB']

            # 矩形缺口参考表面粗糙度按20um计算
            surface_roughness = material_props['surface_roughness']
            surface_roughness_ref = 20.0
            
            
            # 获取轴段直径
            shaft_diameter = material_props['diameter']
            smaller_d = shaft_diameter - 2 * total_t  # 假设矩形缺口在轴表面
            larger_d = shaft_diameter
            # 获取矩形缺口尺寸
            m = rect_notch_data['m']
            r = rect_notch_data['r']  # 使用用户输入的圆角半径

            # 计算系数
            rho = 10**(-( 0.514 + 0.00152 * sigma_S_d ))
            r_f_zd = r_f_b = r + 2.9 * rho
            r_f_t = r + rho
            
            
            # 计算应力集中系数
            # 计算beta_sigma_dBK_zd
            beta_prime_sigma_dBK_zd = 0.9*(1.27+1.17 * math.sqrt(total_t / r_f_zd)) if 0.9*(1.27+1.17 * math.sqrt(total_t / r_f_zd)) <= 4 else 4.0
            # 计算beta_sigma_dBK_b
            beta_prime_sigma_dBK_b = 0.9*(1.14+1.08 * math.sqrt(total_t / r_f_b)) if 0.9*(1.14+1.08 * math.sqrt(total_t / r_f_b)) <= 4 else 4.0
            # 计算beta_tau_dBK
            beta_prime_tau_dBK =  1.48 + 0.45 * math.sqrt(total_t / r_f_t) if 1.48 + 0.45 * math.sqrt(total_t / r_f_t) <=2.5 else 2.5

            # 根据m/total_t判断beta_sigma_dBK_zd/b，beta_tau_dBK
            if m/total_t >= 1.4:
                beta_sigma_dBK_zd = beta_prime_sigma_dBK_zd
                beta_sigma_dBK_b = beta_prime_sigma_dBK_b
                beta_tau_dBK = beta_prime_tau_dBK
            else:
                beta_sigma_dBK_zd = beta_prime_sigma_dBK_zd * 1.08 * ( m / total_t )**(-0.2) if beta_prime_sigma_dBK_zd * 1.08 * ( m / total_t )**(-0.2) <=4 else 4.0
                beta_sigma_dBK_b = beta_prime_sigma_dBK_b * 1.08 * ( m / total_t )**(-0.2) if beta_prime_sigma_dBK_b * 1.08 * ( m / total_t )**(-0.2)<= 4.0 else 4.0
                beta_tau_dBK = beta_prime_tau_dBK * 1.08 * ( m / total_t )**(-0.2) if beta_prime_tau_dBK * 1.08 * ( m / total_t )**(-0.2)<=2.5 else 2.5

            #计算K3_dBK_zd,K3_dBK_b,K3_dBK_t
            #使用矩形缺口的dBK=30mm的参考直径
            K3_dBK_zd = 1 - 0.2 * math.log10(beta_sigma_dBK_zd)* math.log10(30/7.5)/math.log10(20)
            K3_dBK_b = 1 - 0.2 * math.log10(beta_sigma_dBK_b)* math.log10(30/7.5)/math.log10(20)
            K3_dBK_t = 1 - 0.2*math.log10(beta_tau_dBK)*math.log10(30/7.5)/math.log10(20)

            # 计算K3_d_zd/b/t
            #使用轴段实际直径
            K3_d_zd = 1 - 0.2 * math.log10(beta_sigma_dBK_zd)* math.log10(smaller_d/7.5)/math.log10(20)
            K3_d_b = 1 - 0.2 * math.log10(beta_sigma_dBK_b)* math.log10(smaller_d/7.5)/math.log10(20)
            K3_d_t = 1 - 0.2*math.log10(beta_tau_dBK)*math.log10(smaller_d/7.5)/math.log10(20)

            #计算beta_sigma_zd/b,beta_tau
            beta_sigma_zd = beta_sigma_dBK_zd * K3_dBK_zd / K3_d_zd
            beta_sigma_b = beta_sigma_dBK_b * K3_dBK_b / K3_d_b
            beta_tau = beta_tau_dBK * K3_dBK_t / K3_d_t
            
            # 赋值K2_d_zd
            K2_d_zd = 1.0
            
            # 计算K2_d_b
            if 7.5 <= smaller_d < 150:
                K2_d_b = 1 - 0.2 * math.log10(smaller_d / 7.5) / math.log10(20)
            elif smaller_d >= 150:
                K2_d_b = 0.8
            else:
                K2_d_b = 1.0
            
            # 赋值K2_d_tau
            K2_d_tau = K2_d_b

           
            # 计算KF_sigma_Rz(zd and b)(表面粗糙度影响系数,轴段粗糙度)
            if surface_roughness > 0 and sigma_B_d > 0:
                KF_sigma_Rz = 1 - 0.22 * math.log10(surface_roughness) * (math.log10(sigma_B_d / 20) - 1)
            else:
                KF_sigma_Rz = 1.0
            # 计算KF_tau_Rz
            KF_tau_Rz = 0.575 * KF_sigma_Rz + 0.425

            # 计算KF_sigma_RzB(zd/b)和KF_tau_RzB（参考粗糙度）
            if surface_roughness_ref > 0 and sigma_B_d > 0:
                KF_sigma_RzB = 1 - 0.22 * math.log10(surface_roughness_ref) * (math.log10(sigma_B_d / 20) - 1)
            else:
                KF_sigma_RzB = 1.0
            # 计算KF_tau
            KF_tau_RzB = 0.575 * KF_sigma_RzB + 0.425

            KF_sigma = KF_sigma_Rz / KF_sigma_RzB
            KF_tau = KF_tau_Rz / KF_tau_RzB


            
            # 赋值KV（表面状态影响系数）
            KV = 1.0
            
            # 计算K_sigma_zd
            term_k_zd = (beta_sigma_zd / K2_d_zd + 1 / KF_sigma - 1) if K2_d_zd > 0 and KF_sigma > 0 else 0.0
            K_sigma_zd = term_k_zd / KV if KV > 0 else 0.0
            
            # 计算K_sigma_b
            term_k_b = (beta_sigma_b / K2_d_b + 1 / KF_sigma - 1) if K2_d_b > 0 and KF_sigma > 0 else 0.0
            K_sigma_b = term_k_b / KV if KV > 0 else 0.0
            
            # 计算K_tau
            term_k_tau = (beta_tau / K2_d_tau + 1 / KF_tau - 1) if K2_d_tau > 0 and KF_tau > 0 else 0.0
            K_tau = term_k_tau / KV if KV > 0 else 0.0
            
            # 计算sigma_zdWK
            sigma_zdWK = sigma_zdWK_dB / K_sigma_zd if K_sigma_zd > 0 else 0.0
            
            # 计算sigma_bWK
            sigma_bWK = sigma_bWK_dB / K_sigma_b if K_sigma_b > 0 else 0.0
            
            # 计算tau_tWK
            tau_tWK = tau_tWK_dB / K_tau if K_tau > 0 else 0.0
            
            # 计算psi_zd_sigma_K
            denominator_zd = 2 * sigma_B_d - sigma_zdWK
            if denominator_zd > 0:
                psi_zd_sigma_K = sigma_zdWK / denominator_zd
            else:
                psi_zd_sigma_K = 0.0
            
            # 计算psi_b_sigma_K
            denominator_b = 2 * sigma_B_d - sigma_bWK
            if denominator_b > 0:
                psi_b_sigma_K = sigma_bWK / denominator_b
            else:
                psi_b_sigma_K = 0.0
            
            # 计算psi_tau_t_K
            denominator_tau = 2 * sigma_B_d - tau_tWK
            if denominator_tau > 0:
                psi_tau_t_K = tau_tWK / denominator_tau
            else:
                psi_tau_t_K = 0.0
            
            # 赋值K2F_zd,K2F_b,K2F_tau
            K2F_zd = 1.0
            K2F_b = 1.2
            K2F_tau = 1.2
            
            # 计算gamaF_zd,gamaF_b,gamaF_tau
            if beta_sigma_zd <= 1.5:
                gamaF_zd = gamaF_b = 1.0
            elif 1.5 < beta_sigma_zd <= 2.0:
                gamaF_zd = gamaF_b = 1.05
            elif 2.0 < beta_sigma_zd <= 3.0:
                gamaF_zd = gamaF_b = 1.1
            else:
                gamaF_zd = gamaF_b = 1.15
            gamaF_tau = 1.0
            
            # 计算sigma_zdFK,sigma_bFK,tau_tFK
            sigma_zdFK = sigma_S_d * K2F_zd * gamaF_zd
            sigma_bFK = sigma_S_d * K2F_b * gamaF_b
            tau_tFK = sigma_S_d * K2F_tau * gamaF_tau / math.sqrt(3)
            
            # 获取应力计算结果
            stress_at_position = self._get_stress_at_position(stress_results, position)
            if not stress_at_position:
                log.debug(f"[WARNING] 在位置 {position} 未找到应力结果，使用默认值")
                
            # 使用通用方法计算安全系数
            SF, SB, sigma_zdADK, sigma_bADK, tau_tADK = self._calculate_safety_factors_common(
                material_props, stress_at_position,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                beta_sigma_zd, beta_sigma_b, beta_tau,
                K2_d_zd, K2_d_b, K2_d_tau, KF_sigma, KF_tau,
                K_sigma_zd, K_sigma_b, K_tau,
                sigma_zdWK, sigma_bWK, tau_tWK,
                psi_zd_sigma_K, psi_b_sigma_K, psi_tau_t_K,
                K2F_zd, K2F_b, K2F_tau, gamaF_zd, gamaF_b, gamaF_tau,
                sigma_zdFK, sigma_bFK, tau_tFK
            )
                
            # 存储计算结果 - 包含所有计算参数
            safety_factors['rect_notch'] = {
                    'position': position,
                    'd_large': larger_d,
                    'd_small': smaller_d,
                    'r': r,
                    't': total_t,
                    'm': m,  # 添加缺口宽度参数
                    'sigma_B_d': material_props['sigma_B_d'],
                    'sigma_S_d': material_props['sigma_S_d'],
                    'sigma_zdWK_dB': material_props['sigma_zdWK_dB'],
                    'sigma_bWK_dB': material_props['sigma_bWK_dB'],
                    'tau_tWK_dB': material_props['tau_tWK_dB'],
                    'surface_roughness': material_props['surface_roughness'],
                    'K1_d_eff_sigma_B': material_props.get('K1_d_eff_sigma_B', 1.0),
                    'K1_d_eff_sigma_S': material_props.get('K1_d_eff_sigma_S', 1.0),
                    'rho': rho,
                    'r_f_zd': r_f_zd,
                    'r_f_b': r_f_b,
                    'r_f_t': r_f_t,
                    'beta_prime_sigma_dBK_zd': beta_prime_sigma_dBK_zd,
                    'beta_prime_sigma_dBK_b': beta_prime_sigma_dBK_b,
                    'beta_prime_tau_dBK': beta_prime_tau_dBK,
                    'beta_sigma_dBK_zd': beta_sigma_dBK_zd,
                    'beta_sigma_dBK_b': beta_sigma_dBK_b,
                    'beta_tau_dBK': beta_tau_dBK,
                    'K3_dBK_zd': K3_dBK_zd,
                    'K3_dBK_b': K3_dBK_b,
                    'K3_dBK_t': K3_dBK_t,
                    'K3_d_zd': K3_d_zd,
                    'K3_d_b': K3_d_b,
                    'K3_d_t': K3_d_t,
                    'beta_sigma_zd': beta_sigma_zd,
                    'beta_sigma_b': beta_sigma_b,
                    'beta_tau': beta_tau,
                    'K2_d_zd': K2_d_zd,
                    'K2_d_tau': K2_d_tau,
                    'K2_d_b': K2_d_b,
                    'KF_tau': KF_tau,
                    'KF_sigma': KF_sigma,
                    'KV': KV,
                    'K_sigma_zd': K_sigma_zd,
                    'K_sigma_b': K_sigma_b,
                    'K_tau': K_tau,
                    'sigma_zdWK': sigma_zdWK,
                    'sigma_bWK': sigma_bWK,
                    'tau_tWK': tau_tWK,
                    'psi_zd_sigma_K': psi_zd_sigma_K,
                    'psi_b_sigma_K': psi_b_sigma_K,
                    'psi_tau_t_K': psi_tau_t_K,
                    'K2F_zd': K2F_zd,
                    'K2F_b': K2F_b,
                    'K2F_tau': K2F_tau,
                    'gamaF_zd': gamaF_zd,
                    'gamaF_b': gamaF_b,
                    'gamaF_tau': gamaF_tau,
                    'sigma_zdFK': sigma_zdFK,
                    'sigma_bFK': sigma_bFK,
                    'tau_tFK': tau_tFK,
                    'stress_at_position': stress_at_position,
                    'SF': SF,
                    'SB': SB,
                    'sigma_zdADK': sigma_zdADK,
                    'sigma_bADK': sigma_bADK,
                    'tau_tADK': tau_tADK,
                    # 添加更多计算参数用于显示
                    'sigma_B': material_props.get('sigma_B', 0.0),
                    'sigma_S': material_props.get('sigma_S', 0.0),
                    'sigma_zdW': material_props.get('sigma_zdW', 0.0),
                    'sigma_bW': material_props.get('sigma_bW', 0.0),
                    'tau_tW': material_props.get('tau_tW', 0.0),
                    'diameter': material_props.get('diameter', 0.0),
                    'd_eff': material_props.get('d_eff', 0.0),
                    'rect_notch_t': total_t,  # 明确标注为矩形缺口深度
                    'rect_notch_m': m,        # 明确标注为矩形缺口宽度
                    'rect_notch_r': r         # 明确标注为矩形缺口圆角半径
                }
                
        except Exception as e:
            log.debug(f"[ERROR] 处理矩形缺口时出现异常: {str(e)}")
        
        # 将安全系数计算结果添加到params中
        params['rect_notch_safety_factors'] = safety_factors
        
        return safety_factors
