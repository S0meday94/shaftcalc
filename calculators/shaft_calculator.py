# calculators/shaft_calculator.py
import math

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.shaft_calculator")

class ShaftCalculator:
    def __init__(self):
        self.shaft_section_properties = []  # 存储每段的计算属性

    def calculate_total_length_from_segments(self, segments):
        """根据轴段列表计算总长度"""
        total_length = sum(seg['length'] for seg in segments if seg.get('length', 0) > 0)
        return total_length if total_length > 0 else 200.0

    def _calculate_transverse_hole_section_properties(self, d, hole_diameter):
        """
        计算带横向销孔的截面属性
        
        参数:
        d: 轴直径 (mm)
        hole_diameter: 销孔直径 (mm)
        
        返回:
        包含截面属性的字典
        """
        if d <= 0 or hole_diameter <= 0 or hole_diameter >= d:
            # 无效参数，返回空截面属性
            return {
                'area': 0.0,
                'bending_section_modulus': 0.0,
                'torsion_section_modulus': 0.0,
                'has_hole': False
            }
        
        # 计算净面积 (考虑销孔)
        A_net = (math.pi / 4.0) * (d**2) - (d * hole_diameter)
        
        # 计算带销孔的弯曲截面系数
        W_net = (math.pi / 32.0) * (d**3) - (hole_diameter*0.5 * d**2 / 3)
        
        # 计算带销孔的扭转截面系数
        Wp_net = (math.pi / 16.0) * (d**3) - (hole_diameter*0.5 * d**2/ 3)
        
        return {
            'area': A_net,
            'bending_section_modulus': W_net,
            'torsion_section_modulus': Wp_net,
            'has_hole': True,
            'hole_diameter': hole_diameter
        }

    def calculate_shaft_section_properties(self, segments, notch_params=None):
        """
        计算每个轴段的截面属性，包含所有轴段端点：
        - 面积 A (mm²)
        - 抗弯截面系数 W (mm³)
        - 抗扭截面系数 Wp (mm³)
        
        参数:
        segments: 轴段列表
        notch_params: 缺口参数，包含横向销孔等信息
        
        返回一个包含所有位置点的截面属性列表，确保包含每个轴段端点的属性计算
        """
        self.shaft_section_properties.clear()
        properties_list = []

        # 几何校验：内径必须严格小于外径（0 ≤ inner < diameter）。
        # 旧实现在 di >= d 时把 di 静默置 0（把写错的空心轴当实心轴继续算 → 截面偏大、
        # 应力偏小、结果不可信）。2026-12-27 起直接报错，桌面/Web 共用这份计算器都不回退。
        for i, seg in enumerate(segments):
            _d = float(seg.get('diameter', 0.0) or 0.0)
            _di = float(seg.get('inner', 0.0) or 0.0)
            if _d > 0 and (_di >= _d or _di < 0):
                raise ValueError(
                    f"第 {i + 1} 段轴段内径 inner={_di:g} mm 必须满足 "
                    f"0 ≤ inner < diameter={_d:g} mm（实心轴 inner=0）")

        # 首先计算每个轴段的属性
        segment_properties = []
        current_pos = 0.0
        
        for i, seg in enumerate(segments):
            try:
                d = seg.get('diameter', 0.0)
                di = seg.get('inner', 0.0)
                length = seg.get('length', 0.0)
                
                if length <= 0 or d <= 0:
                    # 跳过无效轴段，但继续累计位置
                    current_pos += length
                    continue
                
                # 计算截面属性
                A = (math.pi / 4.0) * (d**2 - di**2)
                d4_diff = d**4 - di**4
                W = (math.pi / 32.0) * d4_diff / d if d != 0 else 0.0
                Wp = (math.pi / 16.0) * d4_diff / d if d != 0 else 0.0
                
                segment_prop = {
                    'segment_index': i + 1,
                    'start_position': current_pos,
                    'end_position': current_pos + length,
                    'diameter': d,
                    'inner': di,
                    'length': length,
                    'area': A,
                    'bending_section_modulus': W,
                    'torsion_section_modulus': Wp,
                }
                segment_properties.append(segment_prop)
                
                current_pos += length
                
            except Exception as e:
                log.debug(f"[ERROR] 计算轴段 {i+1} 截面属性时出错: {e}")
                current_pos += seg.get('length', 0.0)
                continue
        
        # 生成包含所有轴段端点的属性列表
        # 每个轴段的起点和终点都需要计算
        for seg_prop in segment_properties:
            start_pos = seg_prop['start_position']
            end_pos = seg_prop['end_position']
            d = seg_prop['diameter']
            di = seg_prop['inner']
            
            # 计算截面属性（重复计算以确保准确性）
            A = (math.pi / 4.0) * (d**2 - di**2)
            d4_diff = d**4 - di**4
            W = (math.pi / 32.0) * d4_diff / d if d != 0 else 0.0
            Wp = (math.pi / 16.0) * d4_diff / d if d != 0 else 0.0
            
            # 添加轴段起点属性
            properties_list.append({
                'position': start_pos,
                'segment_index': seg_prop['segment_index'],
                'diameter': d,
                'inner': di,
                'area': A,
                'bending_section_modulus': W,
                'torsion_section_modulus': Wp,
                'is_junction': True if start_pos > 0 else False  # 标记是否为轴段连接点
            })
            
            # 添加轴段终点属性（如果终点不是最后一个轴段的终点）
            if end_pos < current_pos:  # 不是最后一个轴段
                properties_list.append({
                    'position': end_pos,
                    'segment_index': seg_prop['segment_index'],
                    'diameter': d,
                    'inner': di,
                    'area': A,
                    'bending_section_modulus': W,
                    'torsion_section_modulus': Wp,
                    'is_junction': True  # 轴段连接点
                })
        
        # 添加最后一个轴段的终点（总长度位置）
        if segment_properties:
            last_seg = segment_properties[-1]
            properties_list.append({
                'position': last_seg['end_position'],
                'segment_index': last_seg['segment_index'],
                'diameter': last_seg['diameter'],
                'inner': last_seg['inner'],
                'area': last_seg['area'],
                'bending_section_modulus': last_seg['bending_section_modulus'],
                'torsion_section_modulus': last_seg['torsion_section_modulus'],
                'is_junction': False  # 轴末端，不是连接点
            })
        
        # 添加横向销孔位置的截面属性（如果提供了缺口参数）
        if notch_params:
            # 使用正确的字段名：trans_hole_pos 和 trans_hole_r
            transverse_hole_pos = notch_params.get('trans_hole_pos', 0.0)
            transverse_hole_r = notch_params.get('trans_hole_r', 0.0)
            
            if transverse_hole_pos > 0 and transverse_hole_r > 0:
                # 找到销孔位置所在的轴段
                hole_segment = None
                segment_start = 0.0
                for seg in segments:
                    segment_end = segment_start + seg['length']
                    if segment_start <= transverse_hole_pos <= segment_end:
                        hole_segment = seg
                        break
                    segment_start = segment_end
                
                if hole_segment:
                    d = hole_segment['diameter']
                    hole_diameter = transverse_hole_r * 2  # 半径转直径
                    
                    # 计算带销孔的截面属性
                    hole_props = self._calculate_transverse_hole_section_properties(d, hole_diameter)
                    
                    # 添加销孔位置的截面属性
                    properties_list.append({
                        'position': transverse_hole_pos,
                        'segment_index': hole_segment.get('segment_index', 0),
                        'diameter': d,
                        'inner': hole_segment.get('inner', 0.0),
                        'area': hole_props['area'],
                        'bending_section_modulus': hole_props['bending_section_modulus'],
                        'torsion_section_modulus': hole_props['torsion_section_modulus'],
                        'is_junction': False,  # 销孔位置不是轴段连接点
                        'has_hole': True,
                        'hole_diameter': hole_diameter
                    })
                    log.debug(f"[INFO] 添加横向销孔截面属性: 位置={transverse_hole_pos}mm, 直径={d}mm, 销孔直径={hole_diameter}mm")
            
            # 添加花键位置的截面属性（如果提供了花键参数）
            splined_key_pos = notch_params.get('splined_key_pos', 0.0)
            splined_key_d = notch_params.get('splined_key_d', 0.0)
            splined_key_z = notch_params.get('splined_key_z', 0.0)
            splined_key_b = notch_params.get('splined_key_b', 0.0)
            splined_key_len = notch_params.get('splined_key_len', 0.0)  # 获取花键长度
            
       
            
            if splined_key_pos > 0 and splined_key_d > 0 and splined_key_z > 0 and splined_key_b > 0 and splined_key_len > 0:

                # 找到花键位置所在的轴段
                splined_segment = None
                segment_start = 0.0
                for seg in segments:
                    segment_end = segment_start + seg['length']
                    if segment_start <= splined_key_pos <= segment_end:
                        splined_segment = seg
                        break
                    segment_start = segment_end
                
                if splined_segment:
                    shaft_diameter = splined_segment['diameter']
                   
                    
                    # 计算花键截面属性
                    splined_props = self._calculate_splined_key_section_properties(
                        splined_key_d, splined_key_z, splined_key_b, shaft_diameter
                    )
                    
                  
                    # 在整个花键长度范围内添加多个截面属性点
                    # 计算花键起始和结束位置
                    splined_start_pos = splined_key_pos - splined_key_len / 2
                    splined_end_pos = splined_key_pos + splined_key_len / 2
                    
             
                    
                    # 在花键范围内添加多个截面属性点（包括起点、中点、终点）
                    splined_positions = [
                        splined_start_pos,  # 花键起始位置
                        splined_key_pos,    # 花键中点位置
                        splined_end_pos     # 花键结束位置
                    ]
                    
                    # 在花键范围内每10mm添加一个截面属性点
                    step = 10.0  # 每10mm一个点
                    current_pos = splined_start_pos + step
                    while current_pos < splined_end_pos:
                        if current_pos != splined_key_pos:  # 避免重复中点
                            splined_positions.append(current_pos)
                        current_pos += step
                    
                    # 对位置进行排序
                    splined_positions.sort()
                    
              
                    
                    for pos in splined_positions:
                        # 确保位置在花键范围内
                        if splined_start_pos <= pos <= splined_end_pos:
                            properties_list.append({
                                'position': pos,
                                'segment_index': splined_segment.get('segment_index', 0),
                                'diameter': shaft_diameter,
                                'inner': splined_segment.get('inner', 0.0),
                                'area': splined_props['area'],
                                'bending_section_modulus': splined_props['bending_section_modulus'],
                                'torsion_section_modulus': splined_props['torsion_section_modulus'],
                                'is_junction': False,  # 花键位置不是轴段连接点
                                'is_splined_key': True,
                                'splined_key_d': splined_key_d,
                                'splined_key_z': splined_key_z,
                                'splined_key_b': splined_key_b,
                                'splined_key_len': splined_key_len
                            })
            
            # 添加U形缺口位置的截面属性（如果提供了U形缺口参数）
            u_notch_pos = notch_params.get('u_notch_pos', 0.0)
            u_notch_t = notch_params.get('u_notch_t', 0.0)
            u_notch_r = notch_params.get('u_notch_r', 0.0)
            
            if u_notch_pos > 0 and u_notch_t > 0 and u_notch_r > 0:
                # 找到U形缺口位置所在的轴段
                u_notch_segment = None
                segment_start = 0.0
                for seg in segments:
                    segment_end = segment_start + seg['length']
                    if segment_start <= u_notch_pos <= segment_end:
                        u_notch_segment = seg
                        break
                    segment_start = segment_end
                
                if u_notch_segment:
                    d = u_notch_segment['diameter']
                    
                    # 计算带U形缺口的截面属性
                    u_notch_props = self._calculate_u_notch_section_properties(d, u_notch_t, u_notch_r)
                    
                    # 添加U形缺口位置的截面属性
                    properties_list.append({
                        'position': u_notch_pos,
                        'segment_index': u_notch_segment.get('segment_index', 0),
                        'diameter': d,
                        'inner': u_notch_segment.get('inner', 0.0),
                        'area': u_notch_props['area'],
                        'bending_section_modulus': u_notch_props['bending_section_modulus'],
                        'torsion_section_modulus': u_notch_props['torsion_section_modulus'],
                        'is_junction': False,  # U形缺口位置不是轴段连接点
                        'has_u_notch': True,
                        'notch_depth': u_notch_t,
                        'notch_radius': u_notch_r,
                        'net_diameter': u_notch_props['net_diameter']
                    })
                    log.debug(f"[INFO] 添加U形缺口截面属性: 位置={u_notch_pos}mm, 直径={d}mm, 缺口深度={u_notch_t}mm, 圆角半径={u_notch_r}mm")
            
            # 添加V形缺口位置的截面属性（如果提供了V形缺口参数）
            v_notch_pos = notch_params.get('v_notch_pos', 0.0)
            v_notch_t = notch_params.get('v_notch_t', 0.0)
            
            if v_notch_pos > 0 and v_notch_t > 0:
                # 找到V形缺口位置所在的轴段
                v_notch_segment = None
                segment_start = 0.0
                for seg in segments:
                    segment_end = segment_start + seg['length']
                    if segment_start <= v_notch_pos <= segment_end:
                        v_notch_segment = seg
                        break
                    segment_start = segment_end
                
                if v_notch_segment:
                    d = v_notch_segment['diameter']
                    
                    # 计算带V形缺口的截面属性
                    v_notch_props = self._calculate_v_notch_section_properties(d, v_notch_t)
                    
                    # 添加V形缺口位置的截面属性
                    properties_list.append({
                        'position': v_notch_pos,
                        'segment_index': v_notch_segment.get('segment_index', 0),
                        'diameter': d,
                        'inner': v_notch_segment.get('inner', 0.0),
                        'area': v_notch_props['area'],
                        'bending_section_modulus': v_notch_props['bending_section_modulus'],
                        'torsion_section_modulus': v_notch_props['torsion_section_modulus'],
                        'is_junction': False,  # V形缺口位置不是轴段连接点
                        'has_v_notch': True,
                        'notch_depth': v_notch_t,
                        'net_diameter': v_notch_props['net_diameter']
                    })
                    log.debug(f"[INFO] 添加V形缺口截面属性: 位置={v_notch_pos}mm, 直径={d}mm, 缺口深度={v_notch_t}mm")
            
            # 添加矩形缺口位置的截面属性（如果提供了矩形缺口参数）
            rect_notch_pos = notch_params.get('rect_notch_pos', 0.0)
            rect_notch_t = notch_params.get('rect_notch_t', 0.0)
            rect_notch_m = notch_params.get('rect_notch_m', 0.0)
            
            if rect_notch_pos > 0 and rect_notch_t > 0 and rect_notch_m > 0:
                # 找到矩形缺口位置所在的轴段
                rect_notch_segment = None
                segment_start = 0.0
                for seg in segments:
                    segment_end = segment_start + seg['length']
                    if segment_start <= rect_notch_pos <= segment_end:
                        rect_notch_segment = seg
                        break
                    segment_start = segment_end
                
                if rect_notch_segment:
                    d = rect_notch_segment['diameter']
                    
                    # 计算带矩形缺口的截面属性
                    rect_notch_props = self._calculate_rect_notch_section_properties(d, rect_notch_t, rect_notch_m)
                    
                    # 添加矩形缺口位置的截面属性
                    properties_list.append({
                        'position': rect_notch_pos,
                        'segment_index': rect_notch_segment.get('segment_index', 0),
                        'diameter': d,
                        'inner': rect_notch_segment.get('inner', 0.0),
                        'area': rect_notch_props['area'],
                        'bending_section_modulus': rect_notch_props['bending_section_modulus'],
                        'torsion_section_modulus': rect_notch_props['torsion_section_modulus'],
                        'is_junction': False,  # 矩形缺口位置不是轴段连接点
                        'has_rect_notch': True,
                        'notch_depth': rect_notch_t,
                        'notch_width': rect_notch_m,
                        'net_diameter': rect_notch_props['net_diameter']
                    })
                    log.debug(f"[INFO] 添加矩形缺口截面属性: 位置={rect_notch_pos}mm, 直径={d}mm, 缺口深度={rect_notch_t}mm, 缺口宽度={rect_notch_m}mm")
        
        # 按位置排序
        properties_list.sort(key=lambda x: x['position'])
        
        # 打印debug信息
        log.debug(f"\n=== 轴段截面属性计算结果 ===")
        log.debug(f"共计算 {len(properties_list)} 个位置点的截面属性")
        log.debug(f"轴段数量: {len(segment_properties)}")
        log.debug(f"位置点列表:")
        for prop in properties_list:
            junction_mark = "[连接点]" if prop['is_junction'] else ""
            hole_mark = "[销孔]" if prop.get('has_hole', False) else ""
            splined_mark = "[花键]" if prop.get('is_splined_key', False) else ""
            u_notch_mark = "[U形缺口]" if prop.get('has_u_notch', False) else ""
            v_notch_mark = "[V形缺口]" if prop.get('has_v_notch', False) else ""
            rect_notch_mark = "[矩形缺口]" if prop.get('has_rect_notch', False) else ""
            log.debug(f"  位置 {prop['position']:.1f} mm - 轴段 {prop['segment_index']} - 直径 {prop['diameter']:.1f} mm {junction_mark}{hole_mark}{splined_mark}{u_notch_mark}{v_notch_mark}{rect_notch_mark}")
        
        self.shaft_section_properties = properties_list
        return self.shaft_section_properties
    
    
    def get_shaft_section_properties(self):
        return self.shaft_section_properties

    def set_shaft_segments(self, segments):
        """供外部设置轴段数据（用于更新截面属性）"""
        self.calculate_shaft_section_properties(segments)

    def _calculate_splined_key_section_properties(self, splined_key_d, splined_key_z, splined_key_b, shaft_diameter):
        """
        计算花键的截面属性
        
        参数:
        splined_key_d: 花键小径 (mm)
        splined_key_b: 花键齿宽 (mm)
        splined_key_z: 花键齿数
        shaft_diameter: 轴段直径 (mm)
        
        返回:
        包含花键截面属性的字典
        """

        
        if splined_key_d <= 0 or shaft_diameter <= 0:
            log.debug(f"[WARNING] 花键参数无效，返回默认值")
            return {
                'area': 0.0,
                'bending_section_modulus': 0.0,
                'torsion_section_modulus': 0.0,
                'is_splined_key': False
            }
        
        # 计算花键截面属性
        # 面积 = 花键小径圆面积 + 花键齿面积
        # 正确的花键截面面积计算公式：
        # A = π/4 * d² + z * b * (D - d)/2
        # 其中：d = 花键小径，z = 齿数，b = 齿宽，D = 轴直径
        area_base = (math.pi / 4.0) * splined_key_d ** 2
        A = area_base

        
        # 花键的弯曲截面系数和扭转截面系数
        # 对于花键，通常使用小径计算截面系数
        W = (math.pi / 32.0) * splined_key_d ** 3
        Wp = (math.pi / 16.0) * splined_key_d ** 3
        

        
        result = {
            'area': A,
            'bending_section_modulus': W,
            'torsion_section_modulus': Wp,
            'is_splined_key': True,
            'splined_key_d': splined_key_d,
            'splined_key_z': splined_key_z,
            'splined_key_b': splined_key_b
        }
        

        return result

    def calculate_undercut_section_properties(self, d_small, t1, inner=0.0):
        """
        计算退刀槽处**净截面**属性。

        口径（2026-10-01 用户拍板）：净直径 = 槽底直径
            d_notch = d_small - 2 * t1        （等价于 d_large - 2 * t，t = step/2 + t1）
        A / W / Wp 三者都按 d_notch 算 —— 与同族缺口（U/V/矩形，`d_net = d - 2t`）同约定。

        参数:
        d_small: 退刀槽所在台阶的**小端**直径 (mm)
        t1:      该标准下的槽深 (mm)（DIN509E/F 表值；'-' 时为 0 → 净直径 == d_small）
        inner:   轴内孔直径 (mm)，实心传 0

        返回:
        包含净截面属性的字典
        """
        d_net = d_small - 2.0 * t1
        if d_small <= 0 or t1 < 0 or d_net <= 0 or inner >= d_net:
            return {
                'area': 0.0,
                'bending_section_modulus': 0.0,
                'torsion_section_modulus': 0.0,
                'has_undercut': False,
                'notch_depth': t1,
                'net_diameter': d_net
            }

        # 与 calculate_shaft_section_properties 同式（实心时 di=0 退化为 π/32·d³、π/16·d³）
        d4_diff = d_net ** 4 - inner ** 4
        A_net = (math.pi / 4.0) * (d_net ** 2 - inner ** 2)
        W_net = (math.pi / 32.0) * d4_diff / d_net
        Wp_net = (math.pi / 16.0) * d4_diff / d_net

        return {
            'area': A_net,
            'bending_section_modulus': W_net,
            'torsion_section_modulus': Wp_net,
            'has_undercut': True,
            'notch_depth': t1,
            'net_diameter': d_net
        }

    def _calculate_u_notch_section_properties(self, d, t, r):
        """
        计算U形缺口的截面属性
        
        参数:
        d: 轴直径 (mm)
        t: 缺口深度 (mm)
        r: 缺口圆角半径 (mm)
        
        返回:
        包含U形缺口截面属性的字典
        """
        if d <= 0 or t <= 0 or r <= 0 or t >= d/2:
            # 无效参数，返回空截面属性
            return {
                'area': 0.0,
                'bending_section_modulus': 0.0,
                'torsion_section_modulus': 0.0,
                'has_u_notch': False
            }
        
        # 计算净直径
        d_net = d - 2 * t
        
        # 计算净面积 (考虑U形缺口)
        A_net = (math.pi / 4.0) * d_net**2
        
        # 计算带U形缺口的弯曲截面系数
        W_net = (math.pi / 32.0) * d_net**3
        
        # 计算带U形缺口的扭转截面系数
        Wp_net = (math.pi / 16.0) * d_net**3
        
        return {
            'area': A_net,
            'bending_section_modulus': W_net,
            'torsion_section_modulus': Wp_net,
            'has_u_notch': True,
            'notch_depth': t,
            'notch_radius': r,
            'net_diameter': d_net
        }

    def _calculate_v_notch_section_properties(self, d, t):
        """
        计算V形缺口的截面属性
        
        参数:
        d: 轴直径 (mm)
        t: 缺口深度 (mm)
        
        返回:
        包含V形缺口截面属性的字典
        """
        if d <= 0 or t <= 0 or t >= d/2:
            # 无效参数，返回空截面属性
            return {
                'area': 0.0,
                'bending_section_modulus': 0.0,
                'torsion_section_modulus': 0.0,
                'has_v_notch': False
            }
        
        # 计算净直径 (V形缺口假设为尖锐缺口)
        d_net = d - 2 * t
        
        # 计算净面积
        A_net = (math.pi / 4.0) * d_net**2
        
        # 计算带V形缺口的弯曲截面系数
        W_net = (math.pi / 32.0) * d_net**3
        
        # 计算带V形缺口的扭转截面系数
        Wp_net = (math.pi / 16.0) * d_net**3
        
        return {
            'area': A_net,
            'bending_section_modulus': W_net,
            'torsion_section_modulus': Wp_net,
            'has_v_notch': True,
            'notch_depth': t,
            'net_diameter': d_net
        }

    def _calculate_rect_notch_section_properties(self, d, t, m):
        """
        计算矩形缺口的截面属性
        
        参数:
        d: 轴直径 (mm)
        t: 缺口深度 (mm)
        m: 缺口宽度 (mm)
        
        返回:
        包含矩形缺口截面属性的字典
        """
        if d <= 0 or t <= 0 or m <= 0 or t >= d/2:
            # 无效参数，返回空截面属性
            return {
                'area': 0.0,
                'bending_section_modulus': 0.0,
                'torsion_section_modulus': 0.0,
                'has_rect_notch': False
            }
        
        # 计算净直径
        d_net = d - 2 * t
        
        # 计算净面积 (考虑矩形缺口)
        # 矩形缺口会减少截面面积，这里使用简化计算
        A_net = (math.pi / 4.0) * d_net**2
        
        # 计算带矩形缺口的弯曲截面系数 (简化计算)
        W_net = (math.pi / 32.0) * d_net**3
        
        # 计算带矩形缺口的扭转截面系数 (简化计算)
        Wp_net = (math.pi / 16.0) * d_net**3
        
        return {
            'area': A_net,
            'bending_section_modulus': W_net,
            'torsion_section_modulus': Wp_net,
            'has_rect_notch': True,
            'notch_depth': t,
            'notch_width': m,
            'net_diameter': d_net
        }

    def shaft_material_properties(self, material_params):
        """
        根据材料参数计算轴段的相关属性
        sigma_B, sigma_S, sigma_zdW, sigma_bW, tau_tW
        
        参数:
        material_params: 包含材料参数和轴段信息的字典
        """
        # 获取轴段信息
        shaft_segments = material_params.get('shaft_segments', [])
        if not shaft_segments:
            return {}
        
        # 自定义材料（独立输入模型，SC-002）优先；否则查内置材料库。
        # 改动前：未知材料代号会被静默换成"全零强度"默认值并继续算（安全系数 0/除零）。
        material_code = material_params.get('material', '1C45')
        custom = material_params.get('custom_material')
        if custom:
            material_props = dict(custom)
            material_code = material_code or custom.get('name') or '自定义'
        else:
            from utils.material_data import get_material_properties
            material_props = get_material_properties(material_code)
            if not material_props:
                raise ValueError(
                    f"未知材料代号: {material_code}（不在内置材料库中；"
                    f"自定义材料请用 custom_material 输入强度参数）")

        # 必需强度参数必须齐备且 > 0（零强度算不出有意义的疲劳强度）
        missing = [k for k in ('sigma_B', 'sigma_S', 'sigma_zdW', 'sigma_bW', 'tau_tW')
                   if not float(material_props.get(k, 0.0) or 0.0) > 0]
        if missing:
            raise ValueError(
                f"材料「{material_code}」强度参数缺失或非正: {', '.join(missing)}")

        # 从材料属性中获取基础材料属性
        sigma_B = material_props.get('sigma_B', 0.0)  # 抗拉强度
        sigma_S = material_props.get('sigma_S', 0.0)  # 屈服强度
        sigma_zdW = material_props.get('sigma_zdW', 0.0)  # 拉压疲劳极限
        sigma_bW = material_props.get('sigma_bW', 0.0)  # 弯曲疲劳极限
        tau_tW = material_props.get('tau_tW', 0.0)  # 扭转疲劳极限
        
        # 为每个轴段创建材料属性
        material_properties = {}
        current_pos = 0.0
        
        for i, seg in enumerate(shaft_segments):
            segment_length = seg.get('length', 0.0)
            segment_diameter = seg.get('diameter', 0.0)
            
            # 为每个轴段单独获取热处理直径和表面粗糙度参数
            d_eff = seg.get('deff', 0.0)  # 热处理直径
            surface_roughness = seg.get('Rz', 0.0)  # 表面粗糙度
            
            # 为每个轴段单独计算尺寸效应系数 K1_d_eff_sigma_B
            if d_eff <= 16:
                K1_d_eff_sigma_B = 1.0
            elif 16 < d_eff <= 300:
                K1_d_eff_sigma_B = 1 - 0.26 * math.log10(d_eff / 16)
            else:
                K1_d_eff_sigma_B = 0.67
            
            # 为每个轴段单独计算尺寸效应系数 K1_d_eff_sigma_S
            if d_eff <= 16:
                K1_d_eff_sigma_S = 1.0
            elif 16 < d_eff <= 300:
                K1_d_eff_sigma_S = 1 - 0.34 * math.log10(d_eff / 16)
            else:
                K1_d_eff_sigma_S = 0.57
            
            # 为每个轴段单独计算考虑尺寸效应的材料强度
            sigma_B_d = sigma_B * K1_d_eff_sigma_B
            sigma_S_d = sigma_S * K1_d_eff_sigma_S
            sigma_zdWK_dB = sigma_zdW * K1_d_eff_sigma_B
            sigma_bWK_dB = sigma_bW * K1_d_eff_sigma_B
            tau_tWK_dB = tau_tW * K1_d_eff_sigma_B
            
            # 为轴段创建材料属性
            segment_props = {
                'segment_index': i + 1,
                'start_position': current_pos,
                'end_position': current_pos + segment_length,
                'diameter': segment_diameter,
                'length': segment_length,
                'sigma_B': sigma_B,
                'sigma_S': sigma_S,
                'sigma_zdW': sigma_zdW,
                'sigma_bW': sigma_bW,
                'tau_tW': tau_tW,
                'd_eff': d_eff,
                'surface_roughness': surface_roughness,
                'K1_d_eff_sigma_B': K1_d_eff_sigma_B,
                'K1_d_eff_sigma_S': K1_d_eff_sigma_S,
                'sigma_B_d': sigma_B_d,
                'sigma_S_d': sigma_S_d,
                'sigma_zdWK_dB': sigma_zdWK_dB,
                'sigma_bWK_dB': sigma_bWK_dB,
                'tau_tWK_dB': tau_tWK_dB
            }
            
            # 将材料属性与轴段位置关联
            material_properties[f'segment_{i+1}'] = segment_props
            
            # 更新当前位置
            current_pos += segment_length
        
        # 将材料属性添加到参数中，供其他模块调用
        material_params['shaft_material_properties'] = material_properties
        
        # 打印debug信息
        log.debug(f"\n=== 轴段材料属性计算结果 ===")
        log.debug(f"基础材料参数:")
        log.debug(f"  材料代码: {material_code}")
        log.debug(f"  sigma_B = {sigma_B:.1f} MPa, sigma_S = {sigma_S:.1f} MPa")
        log.debug(f"  sigma_zdW = {sigma_zdW:.1f} MPa, sigma_bW = {sigma_bW:.1f} MPa, tau_tW = {tau_tW:.1f} MPa")
        
        log.debug(f"\n各轴段独立材料属性:")
        for seg_key, seg_props in material_properties.items():
            log.debug(f"  {seg_key}:")
            log.debug(f"    位置范围: {seg_props['start_position']:.1f}-{seg_props['end_position']:.1f} mm")
            log.debug(f"    直径: {seg_props['diameter']:.1f} mm, 热处理直径: {seg_props['d_eff']:.1f} mm, 表面粗糙度: {seg_props['surface_roughness']:.1f} μm")
            log.debug(f"    尺寸效应系数: K1_d_eff_sigma_B={seg_props['K1_d_eff_sigma_B']:.4f}, K1_d_eff_sigma_S={seg_props['K1_d_eff_sigma_S']:.4f}")
            log.debug(f"    考虑尺寸效应的材料强度:")
            log.debug(f"      sigma_B_d = {seg_props['sigma_B_d']:.1f} MPa, sigma_S_d = {seg_props['sigma_S_d']:.1f} MPa")
            log.debug(f"      sigma_zdWK_dB = {seg_props['sigma_zdWK_dB']:.1f} MPa, sigma_bWK_dB = {seg_props['sigma_bWK_dB']:.1f} MPa, tau_tWK_dB = {seg_props['tau_tWK_dB']:.1f} MPa")
        
        return material_properties
