# calculators/force_calculator.py
import math

from models.load_model import ConnectionType, get_connections, get_gears
from utils.notify import notify_error


# ==================================================================
# 传递元件的「带 → 合并 → 角色」——单一来源（P4d）
# ==================================================================
# torque_diagram 与入口校验（service.validate_torque_roles）都用这一份，
# 免得"校验时算的合并结果"和"计算时算的合并结果"分家。
import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.force_calculator")

ROLE_AUTO, ROLE_IN, ROLE_OUT = "自动", "输入", "输出"


def merge_transfer_bands(gears_info, valid_keys):
    """把齿轮带与键带合并成传递元件清单（位置升序）+ 角色冲突清单。

    返回 (elements, conflicts)：
      · elements[i] 带 `declared_role`（自动/输入/输出，合并后已按"自动让位于显式"
        归一）、`merged`（被并入的元件名）、`_field`（对应输入字段，供 400 定位）；
      · conflicts = [{'a','b','role_a','role_b','field'}]：同一处传递（键在齿轮毂内）
        两个元件都显式声明且角色不同 —— 物理上不可能，入口按 400 拒绝。
    """
    raw = []
    for g in gears_info:
        raw.append({'kind': 'gear', 'name': g['name'], 'pos': g['pos'],
                    'len': g['width'], 'start': g['start'], 'end': g['end'],
                    'power': g['power'],
                    'declared_role': g.get('role') or ROLE_AUTO,
                    '_field': g.get('_field') or 'gears[0].role'})
    for k in valid_keys:
        raw.append({'kind': k['type'], 'name': k['label'], 'pos': k['pos'],
                    'len': k['len'], 'start': k['start'], 'end': k['end'],
                    'power': 0.0,
                    'declared_role': k.get('role') or ROLE_AUTO,
                    '_field': k.get('_field') or 'notch.connections.role'})
    # 同起点时**带长的排前**（容器先出现），否则包含关系判不出来
    raw.sort(key=lambda e: (e['start'], -e['end']))
    merged, conflicts = [], []
    for e in raw:
        m = merged[-1] if merged else None
        # **只有"一个带包含另一个带"才合并**（键在齿轮毂下、两把键同位）：
        # 那是同一处传递的两种描述，齿轮带是容器。**部分重叠不合并** ——
        # 多半是输入自相矛盾（键比齿轮毂还长/两个齿轮齿宽叠在一起），
        # 合并会把两个元件并成一个、扭矩卸一半就收工（实测门 19 因此红过），
        # 留给"带重叠未合并"的告警如实说明，计算走叠加式兜底。
        if m is not None and m['start'] <= e['start'] + 1e-9 and e['end'] <= m['end'] + 1e-9:
            m.setdefault('merged', [m['name']])
            if e['name'] not in m['merged']:
                m['merged'].append(e['name'])
            m['end'] = max(m['end'], e['end'])
            m['pos'] = (m['start'] + m['end']) / 2.0
            m['len'] = m['end'] - m['start']
            m['power'] = (m['power'] or 0.0) + (e['power'] or 0.0)
            # 角色合并（P4d）：自动让位于显式；两个显式且不同 → 冲突（入口 400）
            mr, er = (m.get('declared_role') or ROLE_AUTO), (e.get('declared_role') or ROLE_AUTO)
            if mr == ROLE_AUTO:
                if er != ROLE_AUTO:
                    m['declared_role'] = er
                    m['_field'] = e.get('_field') or m.get('_field')
            elif er != ROLE_AUTO and er != mr:
                conflicts.append({'a': m['name'], 'b': e['name'],
                                  'role_a': mr, 'role_b': er,
                                  'field': e.get('_field') or m.get('_field')})
            # 名字与类型优先用**齿轮**（用户认的是齿轮，不是它座上的键）
            if m['kind'] != 'gear' and e['kind'] == 'gear':
                m['name'], m['kind'] = e['name'], 'gear'
        else:
            merged.append(dict(e))
    return merged, conflicts


def collect_transfer_bands(params):
    """从 params 取 (齿轮带, 键带) —— 与 torque_diagram 同一份构造（入口校验复用）。"""
    valid_keys = (ForceCalculator._legacy_key_bands(params)
                  if params.get('connections') is None
                  else ForceCalculator._declared_key_bands(params))
    return ForceCalculator._torque_gear_bands(params), valid_keys


class ForceCalculator:
    def __init__(self):
        pass

    def calculate_gear_params(self, params):
        """按载荷列表逐个推导齿轮几何量（建议① P2：由"算一个"改为"逐个算"）。

        单齿轮时返回值与重构前逐位一致（gear_dm / o_gear_force），
        因此下游（弯矩图/应力/疲劳/轴图）拿到的是同一组数。

        口径（2026-10-01 用户拍板"乙"）：**用户输入的 position 就是齿轮中点**，
        齿轮体 = [position − 0.5·b, position + 0.5·b]，合力点 = position。
        改动前口径是"输入 = 齿轮右端面、合力点 = position − 0.5·b"，两种口径
        对同一个数字会让齿轮整体相差 b/2 —— 且旧口径下"隐藏的 −b/2"曾导致
        扭矩图齿轮带与轴图方块各错一半（见 docs/齿轮位置口径_输入即中点_实施记录.md）。
        """
        gears = get_gears(params)
        for gear in gears:
            gear.dm = gear.z * gear.mn / math.cos(math.radians(gear.beta_n))
            # 齿轮必须有位置（推荐① §9.4：显式错误传播，不静默给 0）
            if gear.position is None:
                raise ValueError(f"齿轮载荷 {gear.name!r} 缺少位置 position（齿轮中点，mm）")
            gear.o_gear_force = float(gear.position)
        if not gears:
            return {'gear_dm': 0.0, 'o_gear_force': 0.0, 'gears': gears}
        # 兼容字段：主齿轮（列表首个）的几何量，供仍按旧接口读取的模块使用
        primary = gears[0]
        return {
            'gear_dm': primary.dm,
            'o_gear_force': primary.o_gear_force,
            'gears': gears,
        }

    def calculate_external_force_positions(self, params):
        """外部载荷作用点（建议① P2：改从载荷列表读取）。

        已无调用方（MainWindow 直接填 o_Ext_* 位置键），保留方法仅为接口稳定。
        返回键与旧实现一致。
        """
        ext_loads = params.get('ext_loads') or []
        radial = next((l for l in ext_loads if l.load_type.value == 'radial'), None)
        moment = next((l for l in ext_loads if l.load_type.value == 'moment'), None)

        def _pos(load, fallback_key):
            if load is not None and load.position is not None:
                return load.position
            return params.get(fallback_key, 0.0)

        return {
            'o_Ext_force_radial': _pos(radial, 'Ext_force_radial_pos'),
            'o_Ext_bending': _pos(moment, 'Ext_bending_pos'),
        }

    # ==================================================================
    # 扭矩图（P4c / 建议②）：多段扭矩 = 各"传递元件"分段贡献的叠加
    # ==================================================================
    # 传递元件 = 齿轮带（[中点 ∓ b/2]）+ 键连接带（[中心 ∓ 长度/2]）。
    #
    # 符号约定：**轴向位置最左的元件是"输入"**（扭矩 +T），其余是"输出"（−T_j），
    # 且 Σ T_j = T（轴额定扭矩）。这条约定在三种典型轴系上都与物理一致：
    #     输入轴  联轴器键（左，常在外伸段）→ 小齿轮
    #     中间轴  大齿轮（左）→ 小齿轮（右）
    #     输出轴  大齿轮（左）→ 联轴器键（右）
    # 它也**逐位复现**旧实现的两条分支（键在齿轮左 / 右）——因为元件带内的取值
    # 沿用旧的"融合式"写法，而不是 T − T·ramp：
    #     输入带内  T(x) = (进入前的承载值 + T_元件) · (x − s) / (e − s)
    #     输出带内  T(x) =  进入前的承载值          · (e − x) / (e − s)
    # 单键单齿轮时它们与旧代码的 torque_max·(x − s)/(e − s)、
    # torque_max·(e − x)/(e − s) **乘除次序一致** → 逐位不变（W2 金标回归是护栏）。
    #
    # 扭矩分配（写进结果 torque_split，供后端出告警）：
    #   · 只有一个输出元件 → 它承担全部额定扭矩（**单键单齿轮即此情形**）；
    #   · 多个输出元件、各自功率齐备且自洽 → 按功率分配；
    #   · 否则 → 等分，标记 'equal'（后端提示用户显式给出各元件功率）。
    def torque_diagram(self, params):
        """
        计算扭矩沿轴的分布。
        返回：包含扭矩值、插值函数与传递元件清单的字典
        """
        power = params['Load_power']  # kW
        rev = params['Load_rev']      # rpm

        # 键带：未声明 connections → 旧字段直读（逐字搬运旧构造）；
        #       声明了 connections（P4b 起）→ 以声明列表为准（只取平键/花键）
        valid_keys = (self._legacy_key_bands(params)
                      if params.get('connections') is None
                      else self._declared_key_bands(params))

        # 计算最大扭矩
        torque_max = 0.0
        if power > 0 and rev > 0:
            torque_max = power * 9550.0 / rev  # N·m

        # 若无有效键，则无扭矩传递（沿用旧的全零结构；P4b 起由告警显式说明）
        if not valid_keys:
            return {
                'torque_value': 0.0,
                'torque_start': 0.0,
                'torque_end': 0.0,
                'torque_func': lambda pos: 0.0,
                'segments': []
            }

        # 齿轮带（第 1 个沿用旧标量口径 → 单齿轮与旧实现同值）
        gears_info = self._torque_gear_bands(params)
        elements, torque_split = self._torque_transfer_elements(
            gears_info, valid_keys, torque_max, rev)
        # 轴端带入的扭矩：只有在"合并后只剩一个元件、它被当作输出"时非零
        carried0 = (torque_max if (torque_split.get('mode') == 'from_end'
                                   or torque_split.get('from_shaft_end')) else 0.0)
        # 元件带部分重叠（输入自相矛盾）→ 改用叠加式，曲线仍保证闭环
        additive = self._has_band_overlap(elements)
        torque_split['overlap'] = additive

        # 兼容字段：主齿轮（第 1 个）的几何量
        o_gear = params.get('o_gear_force')
        if o_gear is None:
            o_gear = gears_info[0]['pos'] if gears_info else 0.0
        gear_b = params.get('gear_b', 0.0) or 0.0
        # 齿轮体区间 [gear_start, gear_end]（2026-10-01 口径：o_gear 是**中点**）
        gear_start = o_gear - gear_b / 2.0
        gear_end = o_gear + gear_b / 2.0

        # 齿轮体超出轴长时给出告警（不抛错，避免打断计算；仅提示参数可能填错）
        try:
            segs = params.get('shaft_segments') or []
            total_length = float(params.get('total_length')
                                 or sum(s['length'] for s in segs) or 0.0)
            if total_length > 0:
                for i, g in enumerate(gears_info or [{'start': gear_start, 'end': gear_end,
                                                      'name': '', 'pos': o_gear}], 1):
                    if g['start'] < 0.0 or g['end'] > total_length:
                        notify_error(
                            "齿轮位置越界",
                            f"齿轮体 [{g['start']:.2f}, {g['end']:.2f}] mm 超出轴长 [0, "
                            f"{total_length:.2f}] mm —— 请检查装配位置与齿宽")
        except Exception:  # noqa: BLE001  告警本身绝不能影响计算
            pass

        # 分段（断点 = {0} ∪ 各元件起止；末段到 ∞，与旧实现同形）
        all_segments = self._torque_segments(elements, carried0)

        # 计算整体的扭矩起始和结束位置（保持向后兼容）
        if all_segments:
            non_zero_starts = [s['start'] for s in all_segments if s['type'] != 'zero']
            non_zero_ends = [s['end'] for s in all_segments if s['type'] != 'zero']
            torque_start = min(non_zero_starts) if non_zero_starts else 0.0
            torque_end = max(non_zero_ends) if non_zero_ends else 0.0
        else:
            torque_start = 0.0
            torque_end = 0.0

        # 插值函数（融合式，见上方注释）
        def torque_at_position(pos):
            return self._torque_at(elements, pos, carried0, additive=additive)

        result = {
            'torque_value': torque_max,  # 保持向后兼容：最大扭矩值
            'torque_start': torque_start,  # 保持向后兼容：扭矩起始位置
            'torque_end': torque_end,  # 保持向后兼容：扭矩结束位置
            'torque_func': torque_at_position,  # 新增：插值函数
            'segments': all_segments,  # 新增：分段信息（用于调试）
            'valid_keys': [{'type': k['type'], 'pos': k['pos'], 'len': k['len']}
                           for k in valid_keys],  # 新增：有效键信息
            'gear_info': {'pos': o_gear, 'width': gear_b,
                          'start': gear_start, 'end': gear_end},  # 新增：主齿轮信息
        }

        # 多元件才追加的键（单键单齿轮**一个字节都不动** → 桌面/金标逐位不变）：
        # 旧的 gear_info / valid_keys 只装得下"一个齿轮 + 一串键"，当轴上元件多于
        # 一个齿轮、或多于一条键时，轴图与曲线标注需要逐元件的清单。
        # 判据：**元件清单不再是"一个齿轮 + 一把键"那个老形状**（合并过、或元件
        # 更多）就给出逐元件清单。老形状下 gear_info / valid_keys 已经装得下，
        # 于是单齿轮+单键的响应**一个字节都不动**（桌面/金标逐位不变的前提）。
        if (len(elements) != 2 or len(gears_info) > 1 or len(valid_keys) > 1
                or additive or any(e.get('merged') for e in elements)
                or torque_split.get('role_source') == 'declared'):
            result['gears_info'] = [{k: v for k, v in g.items()
                                     if not str(k).startswith('_')} for g in gears_info]
            # 内部字段（_field 等）不进结果/响应
            result['torque_elements'] = [{k: v for k, v in e.items()
                                          if not str(k).startswith('_')} for e in elements]
            result['torque_split'] = dict(torque_split)

        # 输出调试信息 - 显示分段函数
        log.debug(f"[DEBUG] 扭矩分布计算完成:")
        log.debug(f"  最大扭矩: {torque_max:.2f} N·m")
        log.debug(f"  扭矩范围: {torque_start:.1f} - {torque_end:.1f} mm")
        log.debug(f"  有效键数量: {len(valid_keys)}  齿轮数量: {len(gears_info)}")
        log.debug(f"  传递元件（{torque_split.get('mode', '?')}）:")
        for i, e in enumerate(elements, 1):
            log.debug(f"    元件 {i}: {e['name']} ({e['kind']}, {e['role']}) "
                  f"位置={e['pos']:.1f}mm, 范围={e['start']:.1f}-{e['end']:.1f}mm, "
                  f"扭矩={e['torque']:.2f} N·m")

        # 显示分段函数信息
        log.debug(f"\n  分段函数:")
        if all_segments:
            for i, segment in enumerate(all_segments):
                seg_type = segment['type']
                start_pos = segment['start']
                end_pos = segment['end']

                if seg_type == 'zero':
                    torque_info = "扭矩 = 0 N·m"
                elif seg_type == 'ramp_up':
                    from_val = segment['from']
                    to_val = segment['to']
                    torque_info = f"扭矩从 {from_val:.2f} N·m 线性增加到 {to_val:.2f} N·m"
                elif seg_type == 'ramp_down':
                    from_val = segment['from']
                    to_val = segment['to']
                    torque_info = f"扭矩从 {from_val:.2f} N·m 线性减少到 {to_val:.2f} N·m"
                elif seg_type == 'constant':
                    value = segment['value']
                    torque_info = f"扭矩 = {value:.2f} N·m (恒定)"
                else:
                    torque_info = "未知分段类型"

                # 处理无穷大的结束位置
                if end_pos == float('inf'):
                    end_display = "∞"
                else:
                    end_display = f"{end_pos:.1f}"

                log.debug(f"    分段 {i+1}: {seg_type} - 位置 {start_pos:.1f} mm 到 {end_display} mm, {torque_info}")
        else:
            log.debug(f"    无分段信息")

        # 显示键和齿轮信息
        log.debug(f"\n  键和齿轮信息:")
        for key in valid_keys:
            log.debug(f"    {key['type']}键: 位置={key['pos']:.1f}mm, 长度={key['len']:.1f}mm, 范围={key['start']:.1f}-{key['end']:.1f}mm")
        log.debug(f"    齿轮: 位置={o_gear:.1f}mm, 宽度={gear_b:.1f}mm, 范围={gear_start:.1f}-{gear_end:.1f}mm")

        return result

    # ------------------------------------------------------------ 传递元件
    @staticmethod
    def _legacy_key_bands(params):
        """旧版"全局键"→ 键带列表（**逐字搬运**改动前的构造）。

        旧实现允许平行键与花键**同时**非零（两个字段各一条），所以这里也各读各的，
        不走 `get_connections()` 的"按 key_type 二选一"归一化 —— 那个口径是给缺口
        校核用的，与扭矩带无关。
        """
        out = []
        p_pos = params.get('parallel_key_pos', 0.0)
        p_len = params.get('parallel_key_len', 0.0)
        s_pos = params.get('splined_key_pos', 0.0)
        s_len = params.get('splined_key_len', 0.0)
        if p_len > 0 and p_pos > 0:
            out.append({'type': 'parallel', 'label': '平键1', 'pos': p_pos, 'len': p_len,
                        'start': p_pos - p_len / 2.0, 'end': p_pos + p_len / 2.0,
                        'role': '自动', '_field': 'notch.parallel_key_pos'})
        if s_len > 0 and s_pos > 0:
            out.append({'type': 'splined', 'label': '花键1', 'pos': s_pos, 'len': s_len,
                        'start': s_pos - s_len / 2.0, 'end': s_pos + s_len / 2.0,
                        'role': '自动', '_field': 'notch.splined_key_pos'})
        return out

    @staticmethod
    def _declared_key_bands(params):
        """声明的连接元件（P4b）→ 键带列表（只取平键/花键；过盈配合不传递扭矩带）。"""
        out = []
        n_p = n_s = 0
        for _i, c in enumerate(get_connections(params)):
            if c.conn_type is ConnectionType.PARALLEL_KEY:
                n_p += 1
                kind, label = 'parallel', c.name or f'平键{n_p}'
            elif c.conn_type is ConnectionType.SPLINED_KEY:
                n_s += 1
                kind, label = 'splined', c.name or f'花键{n_s}'
            else:
                continue
            if c.position is None or c.position <= 0 or c.length is None or c.length <= 0:
                continue
            pos, length = float(c.position), float(c.length)
            out.append({'type': kind, 'label': label, 'pos': pos, 'len': length,
                        'start': pos - length / 2.0, 'end': pos + length / 2.0,
                        'role': getattr(c, 'role', None) or '自动',
                        '_field': f'notch.connections[{_i}].role'})
        return out

    @staticmethod
    def _torque_gear_bands(params):
        """齿轮带列表 [{pos, width, start, end, name, power, role, field}]。

        第 1 个齿轮沿用旧标量口径（`o_gear_force` / `gear_b`），第 i≥2 个取载荷列表
        各自的中点与齿宽 —— 单齿轮时与旧实现**完全同值**（"逐位不变"的前提）。
        """
        gears = get_gears(params)
        o_gear = params.get('o_gear_force')
        gear_b = params.get('gear_b', 0.0) or 0.0

        def band(pos, width, name, power, role='自动', field=None):
            pos, width = float(pos), float(width)
            return {'pos': pos, 'width': width, 'start': pos - width / 2.0,
                    'end': pos + width / 2.0, 'name': name,
                    'power': float(power or 0.0),
                    'role': role or '自动', '_field': field or 'gears.0.role'}

        if len(gears) <= 1:
            if o_gear is None:
                if not gears:
                    return []
                g = gears[0]
                return [band(g.o_gear_force or g.position or 0.0, g.b,
                             g.name or '齿轮1', g.power,
                             getattr(g, 'role', '自动'), 'gears[0].role')]
            g = gears[0] if gears else None
            return [band(o_gear, gear_b, (getattr(g, 'name', '') or '齿轮1') if g else '齿轮1',
                         getattr(g, 'power', 0.0) if g else 0.0,
                         getattr(g, 'role', '自动') if g else '自动',
                         'gears[0].role' if g else None)]
        out = []
        for i, g in enumerate(gears, 1):
            if i == 1 and o_gear is not None:
                out.append(band(o_gear, gear_b, g.name or '齿轮1', g.power,
                                getattr(g, 'role', '自动'), f'gears[{i - 1}].role'))
            else:
                out.append(band(g.o_gear_force or g.position or 0.0, g.b,
                                g.name or f'齿轮{i}', g.power,
                                getattr(g, 'role', '自动'), f'gears[{i - 1}].role'))
        return out

    def _torque_transfer_elements(self, gears_info, valid_keys, torque_max, rev):
        """传递元件清单（位置升序）+ 扭矩分配口径（见 torque_diagram 注释）。

        **重叠的带要合并成一个元件**：齿轮座上的平键带通常就在齿轮带内（甚至完全
        重合），那是同一处扭矩传递的两种描述，各自算一次会凭空多出一个"输出元件"
        ——扭矩会在齿轮带里被卸两遍，曲线末端不归零。合并取带的并集，名字取容器
        元件（先出现的那个），被并入的元件名记在 `merged` 里备查。

        角色（P4d / 2026-12-27）：每个元件带 `declared_role`（自动/输入/输出）。
          · 全部「自动」→ **现状口径**：合并后位置最左 = 输入，其余 = 输出
            （`role_source='auto'`，数值与改动前逐位相同）；
          · 任一元件显式选了「输入」或「输出」→ **显式口径**（`role_source='declared'`）：
            不再按位置推断，未声明的（自动）按**输出**处理；
            输入取 T，输出按功率**归一化**分配 T_j = T·P_j/ΣP（都没给功率则等分）；
            0 个输入 = 扭矩从轴端进入（`from_shaft_end`）。
        """
        raw, conflicts = merge_transfer_bands(gears_info, valid_keys)
        tol = 1e-9 * max(1.0, abs(torque_max))
        if not raw:
            return [], {'mode': 'none', 'source_torque': torque_max, 'sink_total': 0.0,
                        'residual': torque_max, 'balanced': False,
                        'role_source': 'auto', 'conflicts': conflicts}
        explicit = any((e.get('declared_role') or '自动') in ('输入', '输出') for e in raw)

        # ---------------------------------------------------- 现状口径（角色全自动）
        if not explicit:
            # 合并后只剩**一个**元件：扭矩没有第二个元件可交接 → 按"扭矩从轴端进入、
            # 在该元件处卸出"处理（该元件视为**输出**）。这正对应"只声明了齿轮座那
            # 把键"这种常见工况：扭矩是沿轴传过来、在齿轮座交给齿轮毂的。
            # 若不这样处理，它会被当成输入（最左=输入），曲线末端不闭环。
            if len(raw) == 1:
                el = raw[0]
                el['role'], el['torque'] = 'out', torque_max
                return raw, {'mode': 'from_end', 'source_torque': torque_max,
                             'sink_total': torque_max, 'residual': 0.0, 'balanced': True,
                             'role_source': 'auto', 'conflicts': conflicts}
            raw[0]['role'], raw[0]['torque'] = 'in', torque_max
            sinks = raw[1:]
            mode = 'single'
            if len(sinks) == 1:
                sinks[0]['role'], sinks[0]['torque'] = 'out', torque_max
            elif sinks:
                declared = [self._element_torque(e, rev) for e in sinks]
                total = sum(declared)
                if (all(t > 0.0 for t in declared) and total > 0.0
                        and abs(total - torque_max) <= 1e-6 * max(1.0, abs(torque_max))):
                    for e, t in zip(sinks, declared):
                        e['role'], e['torque'] = 'out', t
                    mode = 'by_power'
                else:
                    for e in sinks:
                        e['role'], e['torque'] = 'out', torque_max / len(sinks)
                    mode = 'equal'
            sink_total = sum(e['torque'] for e in sinks)
            residual = torque_max - sink_total     # 输入 − 输出；理想 = 0（扭矩闭环）
            return raw, {'mode': mode, 'source_torque': torque_max,
                         'sink_total': sink_total, 'residual': residual,
                         'balanced': abs(residual) <= tol,
                         'role_source': 'auto', 'conflicts': conflicts}

        # -------------------------------------------------- 显式口径（P4d，用户说了算）
        ins = [e for e in raw if (e.get('declared_role') or '自动') == '输入']
        outs = [e for e in raw if (e.get('declared_role') or '自动') != '输入']
        # 入口已按 400 拦掉 ≥2 个输入；这里做确定性兜底（多余的输入当输出，按位置排）
        if len(ins) > 1:
            for e in ins[1:]:
                e['declared_role'] = '输出'
                outs.append(e)
            ins = ins[:1]
            outs.sort(key=lambda e: e['start'])
        info = {'role_source': 'declared', 'conflicts': conflicts,
                'from_shaft_end': not ins, 'input_count': len(ins)}
        if ins:
            ins[0]['role'], ins[0]['torque'] = 'in', torque_max
        for e in outs:
            e['role'] = 'out'
        mode = 'from_end' if (not ins and len(outs) == 1) else 'single'
        if outs:
            declared = [self._element_torque(e, rev) for e in outs]
            total = sum(declared)
            info['power_torque_declared_Nm'] = total
            if all(t > 0.0 for t in declared) and total > 0.0 and len(outs) >= 1:
                # B 裁定（2026-12-27）：显式口径一律按功率**归一化** T_j = T·P_j/ΣP
                for e, t in zip(outs, declared):
                    e['torque'] = torque_max * (t / total)
                mode = 'by_power_norm'
                info['power_norm_factor'] = torque_max / total
            else:
                for e in outs:
                    e['torque'] = torque_max / len(outs)
                if mode != 'from_end':
                    mode = 'equal'
        sink_total = sum(e['torque'] for e in outs)
        residual = torque_max - sink_total
        return raw, {'mode': mode, 'source_torque': torque_max,
                     'sink_total': sink_total, 'residual': residual,
                     'balanced': abs(residual) <= tol, **info}


    @staticmethod
    def _element_torque(element, rev):
        """元件自己声明的传递扭矩（N·m）；键带没有功率 → 0（走等分）。"""
        try:
            power = float(element.get('power') or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if power <= 0.0 or not rev or rev <= 0:
            return 0.0
        return power * 9550.0 / rev

    @staticmethod
    def _has_band_overlap(elements):
        """元件带是否**部分重叠**（相邻带交错）。包含关系已在合并阶段消化掉。"""
        return any(elements[i]['end'] > elements[i + 1]['start'] + 1e-9
                   for i in range(len(elements) - 1))

    @staticmethod
    def _torque_at(elements, x, carried0=0.0, additive=False):
        """位置 → 扭矩。

        `additive=False`（默认，各元件带互不重叠）：融合式逐元件扫描，与旧实现
        **逐位同形** —— `x < 元件起点` 返回"进入前已承载的扭矩"，落在带内（含两端）
        用该带的融合式（乘除次序与旧代码一致），跨越整个元件后计入其有符号扭矩。
        `carried0` 是"轴端带入的扭矩"（只声明一个元件且它被当作输出时非零）。

        `additive=True`：元件带**有重叠**（部分重叠是输入自相矛盾）时改用
        分段贡献的叠加式 —— 每条带各自贡献 ±share·clamp01((x−s)/(e−s))。
        这样曲线一定闭环（Σ 有符号扭矩 = 0），不会出现"先匹配到哪条带就返回"的
        假象（那会让第二条带的卸载凭空消失）。
        """
        if additive:
            total = carried0
            for el in elements:
                span = el['end'] - el['start']
                if span <= 0.0:
                    continue
                t = (x - el['start']) / span
                t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
                total += (el['torque'] if el['role'] == 'in' else -el['torque']) * t
            return total
        carried = carried0
        for el in elements:
            if x < el['start']:
                return carried
            span = el['end'] - el['start']
            if span > 0.0 and x <= el['end']:
                share = el['torque']
                # 输入带：进入前的承载值 + 本元件贡献的爬升（0 → share）
                # 输出带：走完后的承载值   + 本元件尚未卸掉的部分（share → 0）
                # 写法与旧实现同源：单键单齿轮时另一项恰为 0.0，浮点结果逐位相同。
                base = carried if el['role'] == 'in' else carried - share
                ramp = (x - el['start']) if el['role'] == 'in' else (el['end'] - x)
                return base + share * ramp / span
            carried = carried + (el['torque'] if el['role'] == 'in' else -el['torque'])
        return carried

    @classmethod
    def _torque_segments(cls, elements, carried0=0.0):
        """分段列表：断点 = {0} ∪ 各元件起止；末段到 ∞（与旧实现同形）。

        段类型按**位置**判定（不按数值），这样 T=0 的退化输入也能给出与旧实现
        相同的类型序列（ramp_up / constant / ramp_down / zero）。
        段值取自**精确的承载值累加**（不用 _torque_at 在边界处的取值）——旧实现
        的分段是硬编码构造的（源带 0→T、汇带 T→0），两者必须逐位一致。
        `carried0` = 轴端带入的扭矩（单元件当作输出时非零 → 首段是 constant 而非 zero）。

        带**部分重叠**时改用 _torque_at 取每段两端的值：这时一条带会跨多个子区间，
        再用"整带的 (进,出) 值"会写出 `from 0` 之类的假斜坡（实测过）。
        """
        if not elements:
            return []
        bounds = sorted({0.0} | {e['start'] for e in elements}
                        | {e['end'] for e in elements})
        first_start, last_end = elements[0]['start'], elements[-1]['end']
        overlap = any(elements[i]['end'] > elements[i + 1]['start'] + 1e-9
                      for i in range(len(elements) - 1))
        # 每个元件带的值对 (进入前的承载值, 走完该元件后的承载值)
        band_vals, carried = [], carried0
        for el in elements:
            before = carried
            carried = carried + (el['torque'] if el['role'] == 'in' else -el['torque'])
            band_vals.append((before, carried))
        out = []
        final = band_vals[-1][1]
        tol = 1e-9 * max(1.0, max(abs(e['torque']) for e in elements))
        for i, a in enumerate(bounds):
            b = bounds[i + 1] if i + 1 < len(bounds) else float('inf')
            hit = next((j for j, e in enumerate(elements)
                        if a >= e['start'] and a < e['end']), None)
            if hit is not None:
                if overlap:
                    v0 = cls._torque_at(elements, a, carried0, additive=True)
                    v1 = cls._torque_at(elements, b, carried0, additive=True)
                else:
                    v0, v1 = band_vals[hit]
                # 段类型按 |T| 增减判定（P4d）：显式角色下输入可能在最右，此时数值
                # 从 0 爬到**负值**（|T| 增大）——只看 role 会把类型名写反。|T| 相等
                # （T=0 退化）退回按 role，保证与改动前逐位一致。
                if abs(v1) > abs(v0):
                    seg_type = 'ramp_up'
                elif abs(v1) < abs(v0):
                    seg_type = 'ramp_down'
                else:
                    seg_type = 'ramp_up' if elements[hit]['role'] == 'in' else 'ramp_down'
                out.append({
                    'type': seg_type,
                    'start': float(a), 'end': float(b), 'from': v0, 'to': v1})
            elif a >= last_end:
                # 末段：扭矩**没卸完**时不能写成 'zero'（那会让分段表与插值函数
                # 互相矛盾：段说 0、函数给 T）。传递元件不足以把扭矩全部带走，
                # 属"扭矩不闭环"，由后端按 torque_split 如实告警。
                if abs(final) <= tol:
                    out.append({'type': 'zero', 'start': float(a), 'end': float(b)})
                else:
                    out.append({'type': 'constant', 'start': float(a), 'end': float(b),
                                'value': final})
            elif a < first_start:
                # 首段：轴端带入的扭矩为 0 → zero；非 0（单元件按输出处理）→ constant
                if carried0 == 0.0:
                    out.append({'type': 'zero', 'start': float(a), 'end': float(b)})
                else:
                    out.append({'type': 'constant', 'start': float(a), 'end': float(b),
                                'value': carried0})
            else:
                done = max((j for j, e in enumerate(elements) if e['end'] <= a),
                           default=None)
                out.append({'type': 'constant', 'start': float(a), 'end': float(b),
                            'value': band_vals[done][1] if done is not None else 0.0})
        return out

        

    def tension_and_compression_forces(self, params):
        """
        计算轴向力（拉/压）沿轴的分布。
        返回：列表 of {'start': float, 'end': float, 'force': float}

        **多齿轮口径（P4a，用户拍板：代数叠加、以 DE 侧为正）**
          分段边界 = o_DE → 各齿轮合力点（升序）→ o_NDE；
          中间段：N(x) = Fa_DE − Σ_{x_i<x} F_i（用 |F_i| 配 Fa_DE 的符号）；
          **最后一段仍取 Fa_NDE**（现状语义，保住单齿轮逐位不变）。
          单齿轮时边界恰好是 [o_DE, o_gear, o_NDE]，两段的表达式与改动前**逐位一致**。
        """
        

        o_DE = params['o_DE_bearing_mid']
        o_NDE = params['o_NDE_bearing_mid']
        o_gear = params['o_gear_force']
        Fa_DE = params.get('Fa_DE_bearing', 0.0)
        Fa_NDE = params.get('Fa_NDE_bearing', 0.0)
        Fa_gear = params.get('gear_force_axial', 0.0)
        DE_style = params['DE_bearing_mountingstyle']
        NDE_style = params['NDE_bearing_mountingstyle']

        # 落在两轴承之间的齿轮（升序）；单齿轮时退化为原口径
        gear_terms = self._gear_axial_terms(params, o_DE, o_NDE)
        inside = [x for x, _ in gear_terms]

        # 判断齿轮位置（沿用原口径：按主齿轮 o_gear_force 判断，决定走哪条分支）
        if o_DE < o_gear < o_NDE:
            gear_pos_case = 'between'
        else:
            gear_pos_case = 'beyond_NDE'

        # 判断固定方式
        if DE_style == '单侧固定' and NDE_style == '单侧固定':
            mounting_case = 'single-single'
        elif DE_style == '双侧固定' and NDE_style == '浮动':
            mounting_case = 'double-floating'
        elif DE_style == '浮动' and NDE_style == '双侧固定':
            mounting_case = 'floating-double'
        else:
            # 其他情况视为无轴向力传递
            return []

        segments = []

        if gear_pos_case == 'between':
            if mounting_case == 'single-single':
                if len(inside) <= 1:
                    # 单齿轮：与改动前逐位一致的两段
                    segments.append({'start': o_DE, 'end': o_gear, 'force': Fa_DE})
                    segments.append({'start': o_gear, 'end': o_NDE, 'force': Fa_NDE})
                else:
                    # 多齿轮：逐齿轮切分 + 代数叠加（首段 Fa_DE、末段 Fa_NDE 保持不变）
                    bounds = [o_DE] + inside + [o_NDE]
                    sgn = 1.0 if Fa_DE >= 0 else -1.0
                    crossed = 0.0                      # 已越过的齿轮轴向力绝对值和
                    for k in range(len(bounds) - 1):
                        if k == 0:
                            force = Fa_DE
                        elif k == len(bounds) - 2:
                            force = Fa_NDE
                        else:
                            force = Fa_DE - sgn * crossed
                        segments.append({'start': bounds[k], 'end': bounds[k + 1],
                                         'force': force})
                        if k < len(gear_terms):
                            crossed += abs(gear_terms[k][1])
            elif mounting_case == 'double-floating':
                segments.append({'start': o_DE, 'end': o_gear, 'force': Fa_DE})
                self._warn_axial_multigear(mounting_case, len(inside))
            elif mounting_case == 'floating-double':
                segments.append({'start': o_gear, 'end': o_NDE, 'force': Fa_NDE})
                self._warn_axial_multigear(mounting_case, len(inside))
        else:  # beyond_NDE
            if mounting_case == 'single-single':
                segments.append({'start': o_DE, 'end': o_NDE, 'force': Fa_DE})
                segments.append({'start': o_NDE, 'end': o_gear, 'force': Fa_gear})
            elif mounting_case == 'double-floating':
                segments.append({'start': o_DE, 'end': o_gear, 'force': Fa_DE})
            elif mounting_case == 'floating-double':
                segments.append({'start': o_NDE, 'end': o_gear, 'force': Fa_NDE})

        # 过滤无效段（长度 <= 0）
        valid_segments = []
        for seg in segments:
            if seg['end'] > seg['start']:
                valid_segments.append(seg)
       
        return valid_segments

    # ------------------------------------------------------------------
    # P4a：多齿轮轴向力的辅助
    # ------------------------------------------------------------------
    @staticmethod
    def _gear_axial_terms(params, o_DE, o_NDE):
        """落在两轴承之间的齿轮 [(合力点, 轴向力), ...]，按位置升序。

        单齿轮（或没有 `gears` 列表）时**只读旧字段** `o_gear_force` /
        `gear_force_axial`，保证与改动前逐位一致；多齿轮取各齿轮自己的
        `o_gear_force` / `force_axial`。
        """
        gears = params.get('gears') or []
        if len(gears) <= 1:
            o_gear = params['o_gear_force']
            if o_DE < o_gear < o_NDE:
                return [(o_gear, params.get('gear_force_axial', 0.0))]
            return []
        terms = []
        for g in gears:
            try:
                x = float(getattr(g, 'o_gear_force', 0.0) or 0.0)
                if not x:
                    x = float(getattr(g, 'position', 0.0) or 0.0)
                f = float(getattr(g, 'force_axial', 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if o_DE < x < o_NDE:
                terms.append((x, f))
        terms.sort(key=lambda t: t[0])
        return terms

    @staticmethod
    def _warn_axial_multigear(mounting_case, n_inside):
        """多齿轮 + 非"两侧单侧固定"的装配方式：轴向力只按最远齿轮单段处理，必须说出来。"""
        if n_inside <= 1:
            return
        try:
            from utils.notify import notify_error  # noqa: PLC0415
        except ImportError:
            return
        notify_error(
            "多齿轮轴向力（装配方式受限）",
            f"装配方式为「{mounting_case}」时，轴向力目前只按最远齿轮切一段；"
            f"本次有 {n_inside} 个齿轮落在两轴承之间，轴向力分布**不完整**。"
            "若需要逐齿轮分段，请把两轴承都设为「单侧固定」。")

