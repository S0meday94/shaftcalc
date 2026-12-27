# services/notch_setup.py
"""
缺口参数接线

职责：把缺口参数字典（API 请求体的 notch 段）翻译成
`NotchAndConcentrationCalculator` 的一串 setter 调用，含"仅当参数齐备才设置"的判决。

所有 setter 异常会同时记进 `errors` 列表（返回值 + 可选入参），由调用方转成
API warnings（service.run_calculation）—— 否则用户会拿到"计算结果"，
而对应位置的疲劳校核截面其实根本没建立。
"""

from models.load_model import ConnectionType, get_connections


import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.notch_setup")

def apply_notch_settings(notch_calculator, notch_data, log_prefix="[缺口]", errors=None):
    """按 key_type 与各缺口参数是否齐备，逐项设置缺口几何。

    P4b：连接元件（平键/花键）改为**按声明列表**逐条设置 ——
      - 请求里给了 `connections`（含空列表）→ 以它为准，**只校核声明了的连接**；
        空列表表示"没有连接"，不产生任何连接类校核截面（**绝不默认平键**）；
      - 请求里没有 `connections` → 走旧字段归一化，行为与改动前逐字一致。
    其余缺口（U/V/矩形/横向销孔）不受影响。

    errors: 可选 list；每个设置失败的缺口会追加一条中文说明（返回同一个 list）。
    """
    if errors is None:
        errors = []
    log.debug("[DEBUG] 设置缺口数据用于计算")

    def _fail(what, exc):
        msg = f"{what}设置失败: {exc}"
        log.debug(f"{log_prefix} {msg}")
        errors.append(msg)

    # ---- 退刀槽标准（DIN509E / DIN509F / "-" = 不查表、r=0）----
    # 与下面各项不同，这一项**此前整条网页版路径都没接线**：标准只被
    # NotchAndConcentrationCalculator.__init__ 设过一次（恒为 DIN509E），
    # 于是请求里给 "-" 或 "DIN509F" 结果完全一样 —— 下拉形同虚设。
    # 桌面 GUI 只在"改下拉"的回调里设过一次，冷启动同样不同步。
    # 门见 tests/test_undercut_standard.py。
    undercut_standard = notch_data.get('undercut_standard')
    if undercut_standard:
        notch_calculator.set_undercut_standard(undercut_standard)
        log.debug(f"{log_prefix} 退刀槽标准: {undercut_standard}")

    if notch_data.get('connections') is not None:
        # ---- 新路径：按连接元件列表设置（整体替换，幂等）----
        conns = get_connections(notch_data)
        parallel = [c for c in conns if c.conn_type is ConnectionType.PARALLEL_KEY]
        splined = [c for c in conns if c.conn_type is ConnectionType.SPLINED_KEY]
        interference = [c for c in conns if c.conn_type is ConnectionType.INTERFERENCE]
        try:
            notch_calculator.set_parallel_keys([
                {'position': c.position, 'length': c.length, 'name': c.name} for c in parallel])
            if parallel:
                log.debug(f"{log_prefix} 平键设置成功: {len(parallel)} 条 "
                      + "；".join(f"{c.name or '平键'}@{c.position}mm(长{c.length}mm)" for c in parallel))
        except Exception as e:
            _fail("平键", e)
        try:
            notch_calculator.set_splined_keys([
                {'position': c.position, 'length': c.length, 'dBK': c.dBK, 'z': c.z,
                 'b': c.b, 'name': c.name} for c in splined])
            if splined:
                log.debug(f"{log_prefix} 花键设置成功: {len(splined)} 条 "
                      + "；".join(f"{c.name or '花键'}@{c.position}mm(长{c.length}mm)" for c in splined))
        except Exception as e:
            _fail("花键", e)
        if interference:
            # 告警统一由 backend/app/service.py::connection_warning 发出（本函数一次请求会被
            # 调用两次：service 与 run_safety_factors，在这里报会重复、且桌面路径无此告警通道）
            log.debug(f"{log_prefix} 过盈配合暂不支持（不出校核截面）: "
                  + "、".join(f"{c.name or '过盈'}@{c.position}mm" for c in interference))
    else:
        # ---- 旧路径：全局一把键（与改动前逐字一致）----
        key_type = notch_data.get('key_type', '平键')

        if key_type == '平键':
            # 设置平键数据
            parallel_key_pos = notch_data.get('parallel_key_pos', 0.0)
            parallel_key_len = notch_data.get('parallel_key_len', 0.0)

            if parallel_key_pos > 0 and parallel_key_len > 0:
                try:
                    notch_calculator.set_parallel_key(parallel_key_pos, parallel_key_len)
                    log.debug(f"{log_prefix} 平键设置成功: 位置={parallel_key_pos}mm, 长度={parallel_key_len}mm")
                except Exception as e:
                    _fail("平键", e)
            elif parallel_key_pos != 0 or parallel_key_len != 0:
                _fail("平键", f"参数不齐（位置={parallel_key_pos}mm, 长度={parallel_key_len}mm）")
        else:  # 花键
            # 设置花键数据
            splined_key_pos = notch_data.get('splined_key_pos', 0.0)
            splined_key_len = notch_data.get('splined_key_len', 0.0)
            splined_key_dBK = notch_data.get('splined_key_d', 0.0)
            splined_key_z = notch_data.get('splined_key_z', 0.0)
            splined_key_b = notch_data.get('splined_key_b', 0.0)

            if splined_key_pos > 0 and splined_key_len > 0 and splined_key_dBK > 0:
                try:
                    notch_calculator.set_splined_key(splined_key_pos, splined_key_len, splined_key_dBK, splined_key_z, splined_key_b)
                    log.debug(f"{log_prefix} 花键设置成功: 位置={splined_key_pos}mm, 长度={splined_key_len}mm, 小径={splined_key_dBK}mm, 齿数={splined_key_z}, 齿宽={splined_key_b}mm")
                except Exception as e:
                    _fail("花键", e)
            elif splined_key_pos != 0 or splined_key_len != 0 or splined_key_dBK != 0:
                _fail("花键", f"参数不齐（位置={splined_key_pos}mm, 长度={splined_key_len}mm, 小径={splined_key_dBK}mm）")

    # 设置U形缺口数据
    u_notch_pos = notch_data.get('u_notch_pos', 0.0)
    u_notch_t = notch_data.get('u_notch_t', 0.0)
    u_notch_r = notch_data.get('u_notch_r', 0.0)

    if u_notch_pos > 0 and u_notch_t > 0 and u_notch_r > 0:
        try:
            notch_calculator.set_u_notch(u_notch_pos, u_notch_t, u_notch_r)
            log.debug(f"{log_prefix} U形缺口设置成功: 位置={u_notch_pos}mm, 深度={u_notch_t}mm, 圆角半径={u_notch_r}mm")
        except Exception as e:
            _fail("U形缺口", e)
    elif u_notch_pos != 0 or u_notch_t != 0 or u_notch_r != 0:
        _fail("U形缺口", f"参数不齐（位置={u_notch_pos}mm, 深度={u_notch_t}mm, 半径={u_notch_r}mm）")

    # 设置V形缺口数据
    v_notch_pos = notch_data.get('v_notch_pos', 0.0)
    v_notch_t = notch_data.get('v_notch_t', 0.0)

    if v_notch_pos > 0 and v_notch_t > 0:
        try:
            notch_calculator.set_v_notch(v_notch_pos, v_notch_t)
            log.debug(f"{log_prefix} V形缺口设置成功: 位置={v_notch_pos}mm, 深度={v_notch_t}mm")
        except Exception as e:
            _fail("V形缺口", e)
    elif v_notch_pos != 0 or v_notch_t != 0:
        _fail("V形缺口", f"参数不齐（位置={v_notch_pos}mm, 深度={v_notch_t}mm）")

    # 设置矩形缺口数据
    rect_notch_pos = notch_data.get('rect_notch_pos', 0.0)
    rect_notch_t = notch_data.get('rect_notch_t', 0.0)
    rect_notch_m = notch_data.get('rect_notch_m', 0.0)
    rect_notch_r = notch_data.get('rect_notch_r', 0.0)

    if rect_notch_pos > 0 and rect_notch_t > 0 and rect_notch_m > 0 and rect_notch_r > 0:
        try:
            notch_calculator.set_rectangle_notch(rect_notch_pos, rect_notch_t, rect_notch_m)
            log.debug(f"{log_prefix} 矩形缺口设置成功: 位置={rect_notch_pos}mm, 深度={rect_notch_t}mm, 宽度={rect_notch_m}mm, 圆角半径={rect_notch_r}mm")
        except Exception as e:
            _fail("矩形缺口", e)
    elif rect_notch_pos != 0 or rect_notch_t != 0 or rect_notch_m != 0 or rect_notch_r != 0:
        _fail("矩形缺口", f"参数不齐（位置={rect_notch_pos}mm, 深度={rect_notch_t}mm, 宽度={rect_notch_m}mm, 半径={rect_notch_r}mm）")

    # 设置横向销孔数据
    trans_hole_pos = notch_data.get('trans_hole_pos', 0.0)
    trans_hole_r = notch_data.get('trans_hole_r', 0.0)

    if trans_hole_pos > 0 and trans_hole_r > 0:
        try:
            notch_calculator.set_transverse_hole(trans_hole_pos, trans_hole_r)
            log.debug(f"{log_prefix} 横向销孔设置成功: 位置={trans_hole_pos}mm, 半径={trans_hole_r}mm")
        except Exception as e:
            _fail("横向销孔", e)
    elif trans_hole_pos != 0 or trans_hole_r != 0:
        _fail("横向销孔", f"参数不齐（位置={trans_hole_pos}mm, 半径={trans_hole_r}mm）")
    return errors
