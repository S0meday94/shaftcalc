# services/safety.py
"""
疲劳安全系数总装

职责（原逻辑逐行搬运，只把 self.* 改为参数传入）：
  1. 用最新轴段几何刷新 notch_calculator 的轴段数据；
  2. 重新接线全部缺口参数（apply_notch_settings）；
  3. 计算各位置截面特性（shaft_calculator.calculate_shaft_section_properties）；
  4. 计算 7 类安全系数（退刀槽 / 平键 / 花键 / U 缺口 / V 缺口 / 横向销孔 / 矩形缺口）；
  5. 合并成一个 dict，并为每个位置补挂最近截面的截面特性。

返回 all_safety_factors（dict[位置键 -> 数据]）。GUI 通过 on_safety_factors 回调渲染，
Web 后端直接序列化返回。
"""

from models.load_model import ConnectionType, get_connections
from services.notch_setup import apply_notch_settings


import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.safety")

def run_safety_factors(params, notch_data, notch_calculator, stress_calculator,
                       shaft_calculator, on_safety_factors=None, on_empty=None,
                       setup_errors=None):
    """计算全部疲劳安全系数。返回 all_safety_factors。"""
    segments = params['shaft_segments']
    notch_calculator.set_axis_geometry(segments)

    # 计算截面属性
    log.debug("\n=== 切换到疲劳系数tab - 截面属性计算 ===")
    # 获取缺口参数
    log.debug(f"[DEBUG] 缺口参数: {notch_data}")

    # 重新设置所有缺口数据（确保在疲劳系数计算前数据是最新的）
    # setup_errors：收集设置失败的缺口（由调用方转成 warnings，不再只 print）
    apply_notch_settings(notch_calculator, notch_data, errors=setup_errors)

    # 检查花键参数
    splined_key_pos = notch_data.get('splined_key_pos', 0.0)
    splined_key_d = notch_data.get('splined_key_d', 0.0)
    splined_key_z = notch_data.get('splined_key_z', 0.0)
    splined_key_b = notch_data.get('splined_key_b', 0.0)
    log.debug(f"[DEBUG] 花键参数检查 - pos: {splined_key_pos}, d: {splined_key_d}, z: {splined_key_z}, b: {splined_key_b}")

    section_properties = shaft_calculator.calculate_shaft_section_properties(segments, notch_data)
    if section_properties:
        log.debug("✅ 截面属性计算成功完成")
        log.debug(f"  共计算 {len(section_properties)} 个位置点的截面属性")

        # 检查是否包含花键截面属性
        splined_sections = [s for s in section_properties if s.get('is_splined_key', False)]
        log.debug(f"  其中花键截面属性数量: {len(splined_sections)}")
        for splined_section in splined_sections:
            log.debug(f"    花键位置: {splined_section['position']}mm, 面积: {splined_section['area']:.2f}mm²")

        params['shaft_section_properties'] = section_properties
    else:
        log.debug("❌ 截面属性计算失败")

    # 调用疲劳系数计算器并打印debug内容
    log.debug("\n=== 切换到疲劳系数tab - 疲劳系数计算结果 ===")

    # 计算undercut安全系数
    undercut_safety_factors = notch_calculator.calculate_undercut_safety_factors(params, stress_calculator)

    # 根据选择的键类型计算相应的安全系数
    # P4b：请求给了 `connections` → 按声明的连接元件类型逐个算（可同时有平键与花键）；
    #      没给 → 沿用旧的"按 key_type 二选一"，行为与改动前逐字一致。
    key_type = notch_data.get('key_type', '平键')
    parallel_key_safety_factors = {}
    splined_key_safety_factors = {}

    if notch_data.get('connections') is not None:
        conns = get_connections(notch_data)
        want_parallel = any(c.conn_type is ConnectionType.PARALLEL_KEY for c in conns)
        want_splined = any(c.conn_type is ConnectionType.SPLINED_KEY for c in conns)
    else:
        want_parallel, want_splined = (key_type == '平键'), (key_type != '平键')

    if want_parallel:
        parallel_key_safety_factors = notch_calculator.calculate_parallel_key_safety_factors(params, stress_calculator)
        log.debug(f"✅ 平键疲劳系数计算成功完成 (用户选择: {key_type})")
    if want_splined:
        splined_key_safety_factors = notch_calculator.calculate_splined_key_safety_factors(params, stress_calculator)
        log.debug(f"✅ 花键疲劳系数计算成功完成 (用户选择: {key_type})")

    # 计算U形缺口安全系数
    u_notch_safety_factors = notch_calculator.calculate_U_notch_safety_factors(params, stress_calculator)

    # 计算V形缺口安全系数
    v_notch_safety_factors = notch_calculator.calculate_V_notch_safety_factors(params, stress_calculator)

    # 计算横向销孔安全系数
    transverse_hole_safety_factors = notch_calculator.calculate_transverse_hole_safety_factors(params, stress_calculator)

    # 计算矩形缺口安全系数
    rect_notch_safety_factors = notch_calculator.calculate_rect_notch_safety_factors(params, stress_calculator)

    # 合并所有安全系数结果
    all_safety_factors = {}
    if undercut_safety_factors:
        all_safety_factors.update(undercut_safety_factors)
        log.debug("✅ Undercut疲劳系数计算成功完成")
        log.debug(f"  共计算 {len(undercut_safety_factors)} 个undercut位置的疲劳系数")
        for key, data in undercut_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if parallel_key_safety_factors:
        all_safety_factors.update(parallel_key_safety_factors)
        log.debug(f"  共计算 {len(parallel_key_safety_factors)} 个平键位置的疲劳系数")
        for key, data in parallel_key_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if splined_key_safety_factors:
        all_safety_factors.update(splined_key_safety_factors)
        log.debug(f"  共计算 {len(splined_key_safety_factors)} 个花键位置的疲劳系数")
        for key, data in splined_key_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if u_notch_safety_factors:
        all_safety_factors.update(u_notch_safety_factors)
        log.debug("✅ U形缺口疲劳系数计算成功完成")
        log.debug(f"  共计算 {len(u_notch_safety_factors)} 个U形缺口位置的疲劳系数")
        for key, data in u_notch_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if v_notch_safety_factors:
        all_safety_factors.update(v_notch_safety_factors)
        log.debug("✅ V形缺口疲劳系数计算成功完成")
        log.debug(f"  共计算 {len(v_notch_safety_factors)} 个V形缺口位置的疲劳系数")
        for key, data in v_notch_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if transverse_hole_safety_factors:
        all_safety_factors.update(transverse_hole_safety_factors)
        log.debug("✅ 横向销孔疲劳系数计算成功完成")
        log.debug(f"  共计算 {len(transverse_hole_safety_factors)} 个横向销孔位置的疲劳系数")
        for key, data in transverse_hole_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if rect_notch_safety_factors:
        all_safety_factors.update(rect_notch_safety_factors)
        log.debug("✅ 矩形缺口疲劳系数计算成功完成")
        log.debug(f"  共计算 {len(rect_notch_safety_factors)} 个矩形缺口位置的疲劳系数")
        for key, data in rect_notch_safety_factors.items():
            log.debug(f"  {key}: SF={data.get('SF', 0):.4f}, SB={data.get('SB', 0):.4f}, 位置={data.get('position', 0):.1f}mm")

    if all_safety_factors:
        log.debug("✅ 所有疲劳系数计算成功完成")
        log.debug(f"  总计 {len(all_safety_factors)} 个位置的疲劳系数")
        log.debug("  疲劳系数已添加到参数字典中，可供其他模块调用")

        # 为每个安全系数位置添加截面属性数据
        for position_key, position_data in all_safety_factors.items():
            position = position_data.get('position', 0.0)

            # 首先检查是否有精确匹配的花键截面属性
            exact_splined_section = None
            closest_section = None          # 退刀槽净截面取值要用（花键分支不会给它赋值）
            for section in section_properties:
                if (section.get('position', 0.0) == position and 
                    section.get('is_splined_key', False)):
                    exact_splined_section = section
                    break

            if exact_splined_section:
                # 使用精确匹配的花键截面属性
                position_data.update({
                    'diameter': exact_splined_section.get('diameter', 0.0),
                    'area': exact_splined_section.get('area', 0.0),
                    'bending_section_modulus': exact_splined_section.get('bending_section_modulus', 0.0),
                    'torsion_section_modulus': exact_splined_section.get('torsion_section_modulus', 0.0),
                    'is_junction': exact_splined_section.get('is_junction', False),
                    'is_splined_key': True,
                    'splined_key_d': exact_splined_section.get('splined_key_d', 0.0),
                    'splined_key_z': exact_splined_section.get('splined_key_z', 0.0),
                    'splined_key_b': exact_splined_section.get('splined_key_b', 0.0)
                })
                log.debug(f"[DEBUG] 为花键位置 {position} 使用花键截面属性")
            else:
                # 找到最接近的截面属性
                closest_section = None
                min_distance = float('inf')

                for section in section_properties:
                    distance = abs(section['position'] - position)
                    if distance < min_distance:
                        min_distance = distance
                        closest_section = section

                if closest_section:
                    # 添加截面属性到安全系数数据中
                    position_data.update({
                        'diameter': closest_section.get('diameter', 0.0),
                        'area': closest_section.get('area', 0.0),
                        'bending_section_modulus': closest_section.get('bending_section_modulus', 0.0),
                        'torsion_section_modulus': closest_section.get('torsion_section_modulus', 0.0),
                        'is_junction': closest_section.get('is_junction', False)
                    })
                    log.debug(f"[DEBUG] 为位置 {position} 使用最接近的截面属性 (距离: {min_distance:.2f}mm)")

            # 退刀槽：报出来的截面必须是**计算实际用的净截面**（槽底直径 d_notch = d_small - 2*t1），
            # 否则就是「算净截面、显示轴段直径」的自相矛盾 —— 实测 @299.57 处"取最近截面"
            # 会按列表顺序命中**大端 D79**（比小端 70 还大），既不守恒也没定义。
            if position_key.startswith("undercut"):
                for _u in notch_calculator.get_undercuts():
                    if _u.get('position') == position:
                        _inner = closest_section.get('inner', 0.0) if closest_section else 0.0
                        _net = shaft_calculator.calculate_undercut_section_properties(
                            _u.get('d_small', 0.0), _u.get('t1', 0.0), _inner or 0.0)
                        position_data.update({
                            'diameter': _net['net_diameter'],
                            'area': _net['area'],
                            'bending_section_modulus': _net['bending_section_modulus'],
                            'torsion_section_modulus': _net['torsion_section_modulus'],
                        })
                        break


        # 结果交付（W0：服务层不认识 widget，由调用方回调处理）
        if on_safety_factors is not None:
            on_safety_factors(all_safety_factors)

    else:
        log.debug("❌ 疲劳系数计算失败 - safety_factors为空")
        log.debug(f"  检查材料属性: {bool(params.get('shaft_material_properties'))}")
        log.debug(f"  检查应力结果: {bool(stress_calculator.get_stress_results())}")
        log.debug(f"  检查undercuts: {bool(notch_calculator.get_undercuts())}")
        log.debug(f"  检查平键数据: {bool(notch_calculator.get_parallel_key())}")
        if on_empty is not None:
            on_empty()

    return all_safety_factors
