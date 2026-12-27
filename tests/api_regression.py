# tests/api_regression.py
"""
W2 金标回归：API 响应 vs 桌面版基线快照，**全字段逐路径逐位**比对

与 W1 的 api_smoke.py 区别：
    api_smoke.py       抽样 10 个量 + 安全系数 → 证明「能对上」
    api_regression.py  全字段（反力/弯矩/扭矩/挠度/应力/材料/截面属性/
                       曲线采样/载荷列表/全部安全系数）→ 证明「处处逐位对上」

金标定义:
    桌面版**重构前**快照 tests/snap/<工况>__before.json（由 dump_params.py 在
    baseline worktree 上产出）。API 必须与它逐位一致 —— 这是整条重构链的最终验收。

用法:
    # 进程内（TestClient，默认；用后端 venv，无 PyQt5）
    cd backend && ../../shaftcalc/venv/bin/python ../tests/api_regression.py

    # 打真实 HTTP（W5 部署后可用同一脚本验收线上服务）
    ... api_regression.py --base-url http://127.0.0.1:8010

判据:
    任何一处数值/结构差异即失败（exit 1）。允许项只有两类，且都显式登记 +
    另有独立校验（不盲目放行）：
      · 结构升级：torque_func（函数）→ torque_samples（101 点采样，逐位比对）
      · 新增产物：*_safety_factors 分项 / shaft_section_properties
                  → 分别由校验⑥⑦对「已验证过的顶层结果」做互校
"""
import argparse
import contextlib
import io
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)
if os.path.join(REPO, "backend") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402

SNAP_DIR = os.path.join(HERE, "snap")

# 金标快照后缀。历史脉络（重要，别删）：
#   __before.json  重构前原始桌面版行为（**历史记录**，2026-10-01 的扭矩齿轮带
#                  斜坡语义修正后已不再与之逐位一致；保留用于 before/after 对照）
#   __golden.json  当前金标 = 冻结的 API 输出（由 tests/gen_golden.py 生成一次并冻结，
#                  避免"每次跑都重生成导致金标漂移"）
DEFAULT_BASELINE_SUFFIX = "__golden"

# ---------------------------------------------------------------- 允许项登记
# ① 桌面快照有、API 没有：结构升级，值在别处照样给出（不是丢失）
ALLOW_DESKTOP_ONLY = (
    "torque_func",   # 函数 → torque_samples / diagrams.torque
    "gears",         # 领域对象 → 顶层 loads.gears（校验④ 逐字段比）
    "ext_loads",     # 同上 → loads.ext_loads
)

# ② API 有、桌面快照没有：全部是 notch/安全系数链写回 params 的**分项结果**
#    （原代码就有这种写回，桌面版因为安全系数链在 perform_all_calculations()
#    之后才跑，快照没抓到；两边运行期都存在）。
#    这些不靠"允许"放过 —— 校验⑥⑦ 会拿它们跟已被基线逐位验证过的顶层结果互校。
#    注意：故意**不**包含 safety_factors —— 那个键已从 results 里移除，
#    若哪天又冒出来，本回归会失败，正好当护栏。
ALLOW_API_ONLY = (
    "torque_samples",
    # W3 新增：图表数据（弯矩/挠度曲线 + 危险截面摘要）。不盲目放行 ——
    # 见 tests/test_w3_diagrams.py 的曲线↔已验证标量对拍与桌面版同源校验。
    "diagrams",
    "parallel_key_safety_factors",
    "splined_key_safety_factors",
    "u_notch_safety_factors",
    "v_notch_safety_factors",
    "rect_notch_safety_factors",
    "transverse_hole_safety_factors",
    "shaft_section_properties",
    # SC-018（2026-12-27）：计算追溯块（result_id/computed_at/版本/标准/输入哈希/
    # 危险截面）。内容由门 52 独立校验（版本一致、标准待核、hash 随输入变化、
    # 落盘可读回），此处只登记为「API 新增、桌面快照无」。
    "meta.provenance",
)
# 天然不同：记录被测代码路径
IGNORE_PATHS = ("proj",)

# 分项容器 → 与顶层 safety_factors 互校（校验⑥）
PART_CONTAINERS = (
    "parallel_key_safety_factors", "splined_key_safety_factors",
    "u_notch_safety_factors", "v_notch_safety_factors",
    "rect_notch_safety_factors", "transverse_hole_safety_factors",
)
# 截面属性被回填到每个安全系数条目里的字段（校验⑦）
SECTION_FIELDS = ("diameter", "area", "bending_section_modulus",
                  "torsion_section_modulus", "is_junction")

_SPECIAL = {"nan": "«nan»", "inf": "«inf»", "-inf": "«-inf»",
            "+inf": "«inf»", "infinity": "«inf»", "-infinity": "«-inf»"}
_NUM_WRAP = re.compile(r"^(np\.(?:float|int)\d*)\((.*)\)$")


def _to_number(text):
    """快照里的数值字符串 → float/bool。

    兼容三种写法：'400.0'（Python float）、'np.float64(0.0)'（numpy 标量 repr；
    numpy 2.x 里 np.float64 是 float 子类，会走 repr(float) 分支）、'True'/'False'。
    """
    s = str(text).strip()
    if s in ("True", "False"):
        return s == "True"
    m = _NUM_WRAP.match(s)
    if m:
        s = m.group(2)
    low = s.lower()
    if low in _SPECIAL:
        return _SPECIAL[low]
    try:
        return float(low)
    except ValueError:
        return str(text)


def normalize(obj, depth=0):
    """快照 / 响应 → 同构的普通 JSON 结构（深度解开所有包装）。

    桌面快照用包装表达类型：{"__float__": repr} / {"__ndarray__": [...]} /
    {"__class__": 'X', ...字段}；API 响应是普通数字/数组。归一化后两者可比。
    非有限浮点两侧都收敛到 «inf» / «nan» 记号。
    """
    if depth > 12:
        return f"<max-depth {type(obj).__name__}>"
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj):
            return "«nan»"
        if math.isinf(obj):
            return "«inf»" if obj > 0 else "«-inf»"
        return obj
    if isinstance(obj, str):
        low = obj.lower()
        return _SPECIAL.get(low, obj)
    if isinstance(obj, dict):
        keys = set(obj)
        if "__float__" in keys:
            return _to_number(obj["__float__"])
        if "__ndarray__" in keys:
            return [normalize(v, depth + 1) for v in obj["__ndarray__"]]
        out = {}
        if "__class__" in keys:            # dataclass：保留类名做签名
            out["__class__"] = obj["__class__"]
        for k, v in obj.items():
            if k in ("__class__", "shape"):
                continue
            out[str(k)] = normalize(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [normalize(v, depth + 1) for v in obj]
    return f"<{type(obj).__name__}>"


def flatten(obj, prefix="", out=None):
    """归一化结构 → {路径: 叶子值}。列表按下标展开，便于定位"第几个元素错"。"""
    out = {} if out is None else out
    if isinstance(obj, dict):
        if not obj:
            out[prefix] = {}
            return out
        for k, v in obj.items():
            flatten(v, f"{prefix}.{k}" if prefix else str(k), out)
        return out
    if isinstance(obj, list):
        if not obj:
            out[prefix] = []
            return out
        for i, v in enumerate(obj):
            flatten(v, f"{prefix}.{i}", out)
        return out
    out[prefix] = obj
    return out


def _any_prefix(path, prefixes):
    return any(path == p or path.startswith(p + ".") for p in prefixes)


def count_special(paths):
    """统计非有限值记号（inf/-inf/nan）出现次数 —— 用于专报'无穷安全'没被吞掉。"""
    n = sum(1 for v in paths.values() if v in ("«inf»", "«-inf»", "«nan»"))
    return n


def compare(snap_paths, api_paths, max_show=20, ignore=IGNORE_PATHS):
    """逐路径比对 → (ok, 统计)。"""
    diffs, desktop_only, api_only = [], [], []
    for path in sorted(set(snap_paths) | set(api_paths)):
        if _any_prefix(path, ignore):
            continue
        in_s, in_a = path in snap_paths, path in api_paths
        if in_s and not in_a:
            if not _any_prefix(path, ALLOW_DESKTOP_ONLY):
                desktop_only.append((path, snap_paths[path]))
            continue
        if in_a and not in_s:
            if not _any_prefix(path, ALLOW_API_ONLY):
                api_only.append((path, api_paths[path]))
            continue
        if snap_paths[path] != api_paths[path]:
            diffs.append((path, snap_paths[path], api_paths[path]))

    common = len(set(snap_paths) & set(api_paths))
    ok = not (diffs or desktop_only or api_only)

    print(f"  比对路径 {len(set(snap_paths) | set(api_paths))} 条（共同 {common}）"
          f" → {'✅ 逐位一致' if ok else '❌ 存在差异'}")
    if desktop_only:
        print(f"  ❌ 桌面有 / API 缺 {len(desktop_only)} 处:")
        for p, v in desktop_only[:max_show]:
            print(f"     缺 {p} = {json.dumps(v, ensure_ascii=False)[:110]}")
    if api_only:
        print(f"  ❌ API 多出未登记 {len(api_only)} 处:")
        for p, v in api_only[:max_show]:
            print(f"     +{p} = {json.dumps(v, ensure_ascii=False)[:110]}")
    if diffs:
        print(f"  ❌ 数值/结构差异 {len(diffs)} 处:")
        for p, a, b in diffs[:max_show]:
            print(f"     {p}:")
            print(f"        桌面={json.dumps(a, ensure_ascii=False)[:150]}")
            print(f"        API ={json.dumps(b, ensure_ascii=False)[:150]}")
        if len(diffs) > max_show:
            print(f"     ... 其余 {len(diffs) - max_show} 处")
    return ok, {"total": len(set(snap_paths) | set(api_paths)), "common": common,
                "special": count_special(snap_paths)}


# ---------------------------------------------------------------- 独立校验
def check_part_containers(api_results, api_safety, max_show=8):
    """校验⑥：各缺口类型的**分项容器**必须与顶层合并结果逐字段相同。

    顶层 safety_factors 已被基线快照逐位验证；分项容器是同一批 dict 对象
    （safety.py 里 all_safety_factors.update(...)），所以这条校验把它们
    传递性地纳入验收范围，而不是当作"未知新增"放过。
    """
    merged = normalize(api_safety)
    bad, checked = [], 0
    for name in PART_CONTAINERS:
        part = api_results.get(name)
        if not part:
            continue
        for key, value in normalize(part).items():
            if key not in merged:
                bad.append((f"{name}.{key}", "<顶层无此位置>", "合并结果里缺失"))
                continue
            checked += 1
            if normalize(value) != normalize(merged[key]):
                a, b = flatten(normalize(value)), flatten(normalize(merged[key]))
                for p in sorted(set(a) | set(b)):
                    if a.get(p, "<缺>") != b.get(p, "<缺>"):
                        bad.append((f"{name}.{key}.{p}", b.get(p, "<缺>"), a.get(p, "<缺>")))
                        break
    print(f"  {'✅' if not bad else '❌'} 分项容器 ↔ 顶层合并结果："
          f"互校 {checked} 个位置" + ("" if not bad else f"，{len(bad)} 处不一致"))
    for p, a, b in bad[:max_show]:
        print(f"     {p}: 顶层={a!r} 分项={b!r}")
    return not bad, checked


def check_section_backfill(api_results, api_safety, max_show=8):
    """校验⑦：安全系数条目里回填的截面特性，必须与 shaft_section_properties 自洽。

    复刻 services/safety.py 的回填规则：有精确匹配的花键截面就取它，
    否则取位置最近的那个截面。这条校验覆盖了 shaft_section_properties
    这个基线快照里没有的新字段。

    ⚠️ **退刀槽是例外口径**（2026-10-01 用户拍板）：退刀槽的校核截面是**槽底净截面**
    `d_notch = d_small - 2*t1`（A/W/Wp 三者一起缩放），它**故意不等于**轴段截面表里
    的值（表里存的是轴段截面）。所以 undercut_* 的期望值在这里**独立用 π 公式重算**
    —— 必须独立，若调用被测的 `calculate_undercut_section_properties` 就是自证。
    因表达式次序可能与实现差 1 ULP，这里用相对容差 1e-12（其余位置仍是逐位相等）。
    """
    sections = normalize(api_results.get("shaft_section_properties") or [])
    merged = normalize(api_safety or {})
    if not sections or not merged:
        print("  ⏭  无截面属性或安全系数，跳过")
        return True, 0
    bad, checked = [], 0
    for key, data in merged.items():
        if not isinstance(data, dict):
            continue
        pos = data.get("position")
        if pos is None:
            continue
        if str(key).startswith("undercut"):
            _ds, _dl, _t = (normalize(data.get("d_small")), normalize(data.get("d_large")),
                            normalize(data.get("t")))
            if not all(isinstance(x, (int, float)) for x in (_ds, _dl, _t)):
                continue
            _d_net = _ds - 2.0 * (_t - (_dl - _ds) / 2.0)
            expect = {
                "diameter": _d_net,
                "area": math.pi / 4 * _d_net ** 2,
                "bending_section_modulus": math.pi / 32 * _d_net ** 3,
                "torsion_section_modulus": math.pi / 16 * _d_net ** 3,
            }
            for f, want in expect.items():
                got = normalize(data.get(f))
                if not isinstance(got, (int, float)):
                    continue
                checked += 1
                if want == 0 or abs(got - want) > 1e-12 * abs(want):
                    bad.append((f"{key}.{f}", want, got))
            continue
        exact = next((s for s in sections
                      if s.get("position") == pos and s.get("is_splined_key")), None)
        if exact is None:
            exact = min(sections, key=lambda s: abs(s.get("position", 0.0) - pos))
        for f in SECTION_FIELDS:
            if f not in data or f not in exact:
                continue
            checked += 1
            if normalize(data[f]) != normalize(exact[f]):
                bad.append((f"{key}.{f}", normalize(exact[f]), normalize(data[f])))
    print(f"  {'✅' if not bad else '❌'} 截面特性回填自洽："
          f"核对 {checked} 个字段 / {len(sections)} 个截面"
          + ("" if not bad else f"，{len(bad)} 处不一致"))
    for p, a, b in bad[:max_show]:
        print(f"     {p}: 截面表={a!r} 安全系数条目={b!r}")
    return not bad, checked


# ---------------------------------------------------------------- 图表曲线
def _curve_num(v):
    """金标里的 'inf'/'nan' 字符串与 API 的同口径字符串 → float；普通数字原样返回。"""
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("inf", "+inf", "infinity"):
            return float("inf")
        if low in ("-inf", "-infinity"):
            return float("-inf")
        if low == "nan":
            return float("nan")
        try:
            return float(v)
        except ValueError:
            return v
    return v


def _same_num(a, b):
    a, b = _curve_num(a), _curve_num(b)
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    return a == b


def _describe(v):
    return f"{v['label']}@{v['x']}" if isinstance(v, dict) and "label" in v else repr(v)


def compare_curves(desk_curves, api_diagrams, max_show=6):
    """W4：图表曲线逐位比对。

    金标来源：桌面路径 `dump_params.py --curves`（跑的就是 services.diagrams，
    即桌面与 Web 共用的同一份图表实现）；API 侧是 HTTP 往返后的结果。
    所以这一关查的是**序列化/契约**没把数组数值弄丢或改动 —— 与 W2 对主结果
    字典做的事同类（W2 正是这样抓出 inf→null、字段重名、缺省名漂移）。
    真正的"曲线能不能重建原函数"由 test_w3_torque_curve.py / test_torque_definition_consistency.py
    和 test_w4_curves.py 的独立不变量负责。

    返回 (ok, stats)；stats 计入总路径数（曲线点数）。
    """
    stats = {"total": 0, "common": 0, "special": 0}
    if not desk_curves:
        print("  ⏭  金标无 diagrams（该快照未用 --curves 生成），跳过")
        return True, stats

    ok = True
    for name in ("bending", "torque", "deflection"):
        d = desk_curves.get(name)
        a = (api_diagrams or {}).get(name)
        if not d:
            print(f"  · {name}: 金标无此曲线，跳过")
            continue
        if not a:
            print(f"  ❌ {name}: API 未返回该曲线")
            ok = False
            continue

        extra = sorted(set(a) - set(d))
        if extra:
            print(f"  ⚠️  {name}: API 多出键 {extra}（金标没有 → 契约变了）")
            ok = False

        bad, pts = [], 0
        for key, dv in d.items():
            av = a.get(key)
            if key == "markers":
                dm, am = dv or [], av or []
                if len(dm) != len(am):
                    bad.append(f"markers 条数 金标={len(dm)} API={len(am)}")
                    continue
                for i, (x, y) in enumerate(zip(dm, am)):
                    pts += 1
                    stats["total"] += 1
                    if x.get("label") == y.get("label") and _same_num(x.get("x"), y.get("x")):
                        stats["common"] += 1
                    else:
                        bad.append(f"markers[{i}] 金标={_describe(x)} API={_describe(y)}")
                continue
            if isinstance(dv, list):
                if not isinstance(av, list) or len(av) != len(dv):
                    bad.append(f"{key} 长度 金标={len(dv)} API={'—' if not isinstance(av, list) else len(av)}")
                    continue
                for i, (x, y) in enumerate(zip(dv, av)):
                    pts += 1
                    stats["total"] += 1
                    if _same_num(x, y):
                        stats["common"] += 1
                    elif len(bad) < max_show:
                        bad.append(f"{key}[{i}] 金标={x!r} API={y!r}")
                    yn = _curve_num(y)
                    if isinstance(yn, float) and not math.isfinite(yn):
                        stats["special"] += 1
            else:
                pts += 1
                stats["total"] += 1
                if _same_num(dv, av):
                    stats["common"] += 1
                else:
                    bad.append(f"{key} 金标={dv!r} API={av!r}")

        if bad:
            print(f"  ❌ {name}: {len(bad)} 处不一致")
            for b in bad[:max_show]:
                print(f"     {b}")
            ok = False
        else:
            print(f"  ✅ {name}: {pts} 项逐位一致（x {d.get('x', [None])[0]} → {d.get('x', [None, None])[-1]}）")

    return ok, stats


# ---------------------------------------------------------------- 单工况
def run_scenario(client, name, max_show=20, suffix=DEFAULT_BASELINE_SUFFIX):
    snap_file = os.path.join(SNAP_DIR, f"{name}{suffix}.json")
    if not os.path.exists(snap_file):
        print(f"  ❌ 缺基线快照 {snap_file}（先跑 bash tests/regen_golden.sh）")
        return False, {}

    snap = json.load(open(snap_file, encoding="utf-8"))
    body, _ = request_body_from_snapshot(snap_file)

    # 计算模块内部有大量 print（扭矩插值逐点打印），测试期间吞掉
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        resp = client.post("/api/calculate", json=body)
    if resp.status_code != 200:
        print(f"  ❌ HTTP {resp.status_code}: {resp.text[:300]}")
        return False, {}
    payload = resp.json()
    if not payload.get("ok"):
        print(f"  ❌ ok=false: {str(payload)[:300]}")
        return False, {}

    api_results = payload["results"]
    api_safety = payload["safety_factors"]
    print(f"  请求体 {len(json.dumps(body))} B → 响应 {len(resp.text)} B / "
          f"{payload['meta']['elapsed_ms']:.0f} ms")

    stats = {"total": 0, "common": 0, "special": 0}
    ok = True

    def acc(sub):
        for k in stats:
            stats[k] += sub.get(k, 0)

    print("  ① 主结果字典（反力/弯矩/扭矩/挠度/应力/材料/截面特性…）")
    r, s = compare(flatten(normalize(snap["params"])), flatten(normalize(api_results)),
                   max_show)
    ok &= r
    acc(s)

    print("  ② 扭矩插值曲线（101 点全量逐位）")
    desk_samples = snap.get("torque_func_samples")
    api_samples = api_results.get("torque_samples")
    if desk_samples is None:
        print("  ⏭  桌面快照无扭矩采样（该工况无扭矩函数），跳过")
    elif api_samples is None:
        print("  ❌ API 未返回 torque_samples")
        ok = False
    else:
        d = [normalize(x) if not isinstance(x, str) else _to_number(x) for x in desk_samples]
        a = [normalize(x) for x in api_samples["y"]]
        if d == a:
            print(f"  ✅ {len(d)} 点逐位一致（x: {api_samples['x'][0]} → "
                  f"{api_samples['x'][-1]} mm）")
            stats["total"] += len(d)
            stats["common"] += len(d)
        else:
            bad = [(i, x, y) for i, (x, y) in enumerate(zip(d, a)) if x != y]
            print(f"  ❌ {len(bad)}/{len(d)} 点不一致，前几处:")
            for i, x, y in bad[:max_show]:
                print(f"     [{i}] 桌面={x!r} API={y!r}")
            ok = False

    print("  ③ 安全系数（7 类缺口 → 全部因子逐字段）")
    r, s = compare(flatten(normalize(snap["safety_factors"])), flatten(normalize(api_safety)),
                   max_show)
    ok &= r
    acc(s)

    print("  ④ 载荷列表（gears / ext_loads 领域对象逐字段）")
    ap = snap["params"]
    if "gears" not in ap and "ext_loads" not in ap:
        print("  ⏭  该金标快照无列表模型（早于 P1），跳过")
    else:
        for key in ("gears", "ext_loads"):
            if key not in ap:
                continue
            d = flatten(normalize(ap[key]), key)
            a = flatten(normalize(payload["loads"].get(key)), key)
            print(f"  · {key}: 桌面 {len(d)} 条路径 / API {len(a)} 条")
            r, s = compare(d, a, max_show)
            ok &= r
            acc(s)

    print("  ⑤ 图表曲线（W4：弯矩/挠度/扭矩 + 特征位置标注，逐位）")
    r, s = compare_curves(snap.get("diagrams"), payload.get("diagrams"), max_show)
    ok &= r
    acc(s)

    print("  ⑥ 标量摘要")
    tl_s, tl_a = _to_number(snap["total_length"]), normalize(api_results.get("total_length"))
    if tl_s != tl_a:
        print(f"  ❌ total_length 桌面={tl_s!r} API={tl_a!r}")
        ok = False
    else:
        print(f"  ✅ total_length = {tl_a} mm / "
              f"齿轮 {payload['meta']['gears']} 个 / 外载 {payload['meta']['ext_loads']} 个"
              f" / 安全系数 {payload['meta']['safety_factor_count']} 处")
    if payload["warnings"]:
        print(f"  ⚠️  API warnings: {payload['warnings']}")

    print("  ⑦ 分项容器 ↔ 顶层合并结果互校（覆盖新增的 *_safety_factors）")
    r, _ = check_part_containers(api_results, api_safety, max_show)
    ok &= r

    print("  ⑧ 截面特性回填自洽（覆盖新增的 shaft_section_properties）")
    r, _ = check_section_backfill(api_results, api_safety, max_show)
    ok &= r

    if stats["special"]:
        print(f"  ℹ️  非有限值（inf/nan）{stats['special']} 处，全部按 'inf'/'nan' "
              f"字符串往返一致（Pydantic 默认会把 inf 静默变 null，已修）")
    return ok, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=None, help="打真实 HTTP（默认进程内 TestClient）")
    ap.add_argument("--basic-auth", default=None, metavar="USER:PASS",
                    help="目标需要 basicauth 时提供（如 admin:xxx），走 Authorization 头")
    ap.add_argument("--scenario", action="append", default=None, help="只跑指定工况")
    ap.add_argument("--max-show", type=int, default=20)
    ap.add_argument("--baseline-suffix", default=DEFAULT_BASELINE_SUFFIX,
                    help=f"金标快照后缀（默认 {DEFAULT_BASELINE_SUFFIX}；填 __before 可与"
                         f"重构前原始行为对照）")
    args = ap.parse_args()

    names = args.scenario or list(SCENARIOS)

    if args.base_url:
        client = _HTTPClient(args.base_url, basic_auth=args.basic_auth)
        print(f"目标: {args.base_url}（真实 HTTP）")
    else:
        from fastapi.testclient import TestClient
        from app.main import app
        client = TestClient(app)
        print("目标: 进程内 TestClient（后端 venv，无 PyQt5）")

    all_ok, grand, per = True, {"total": 0, "common": 0, "special": 0}, []
    for name in names:
        print(f"\n{'─' * 72}\n▶ {name}")
        ok, stats = run_scenario(client, name, args.max_show, args.baseline_suffix)
        all_ok &= ok
        per.append((name, ok))
        for k in grand:
            grand[k] += stats.get(k, 0)

    print(f"\n{'═' * 72}")
    print("【W2 金标回归汇总】")
    for name, ok in per:
        print(f"  {'✅' if ok else '❌'} {name}")
    print(f"  比对路径合计: {grand['total']} 条（共同值 {grand['common']} 条逐位相等）")
    if grand["special"]:
        print(f"  非有限值: {grand['special']} 处（inf/nan 按字符串往返，未丢失）")
    if all_ok:
        print("\n🎉 W2 金标回归通过：API 全字段与冻结金标逐位一致")
        return 0
    print("\n❌ W2 金标回归失败：见上方差异明细")
    return 1


class _Resp:
    def __init__(self, status, text):
        self.status_code = status
        self.text = text

    def json(self):
        return json.loads(self.text)


class _HTTPClient:
    """带最少依赖的真实 HTTP 客户端（标准库），便于验收已部署的服务。"""

    def __init__(self, base_url, basic_auth=None):
        self.base = base_url.rstrip("/")
        self.headers = {"Content-Type": "application/json"}
        if basic_auth:
            import base64
            token = base64.b64encode(basic_auth.encode()).decode()
            self.headers["Authorization"] = "Basic " + token
            print("（已启用 basicauth）")

    def post(self, path, json=None):  # noqa: A002
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            self.base + path, data=__import__("json").dumps(json).encode(),
            headers=dict(self.headers))
        try:
            with urllib.request.urlopen(req, timeout=300) as fh:
                return _Resp(fh.status, fh.read().decode())
        except urllib.error.HTTPError as e:
            return _Resp(e.code, e.read().decode())
        except Exception as e:  # noqa: BLE001
            return _Resp(0, f'{{"ok": false, "errors": [{{"message": "{e}"}}]}}')


if __name__ == "__main__":
    sys.exit(main())
