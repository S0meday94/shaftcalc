#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_deployed_spectrum.py —— 线上端点「载荷谱可用性」验收（run_deployed.sh 第 5 项）

为什么必须有这道门
------------------
run_deployed.sh 原有的 4 项打的全是**不带 spectrum 块**的请求。于是出现一个静默盲区：

    改了 services/spectrum.py / calculators/load_spectrum_calculator.py /
    backend/app/main.py 之后**忘记重启 systemd**（后端是软链，不重启就还是旧进程，
    uvicorn 只在 import 时加载一次代码）——

    → 线上金标回归照样全绿（它不比谱块）
    → 前端字节门照样全绿（前端确实是新的）
    → 但页面上第 ⑨ 步永远算出空谱 / 报错

用户看到的症状是「页面打开了、按钮点了、没结果」，而所有验收器都说"通过"。

这道门打的是**真实带谱 HTTP 请求**，因此能唯一地回答那个问题：
    线上的后端进程，到底加载的是不是仓库里这份新代码？

断言设计（刻意**不硬编码任何数值**）
------------------------------------
硬编码 v=0.6109 这类值会让门在参数微调时假红，且无法判别"链路走歪但数差不多"。
这里改用**关系断言**（与门 25 同源的口径搬到线上）：

  ① 谱块返回且非空          → 证明线上后端有谱代码（本门的存在意义）
  ② 单箱恒等谱（k=1）的复合 S **逐位等于**无谱时的 SF
     → 线上谱层只读、且物理链路自洽（这才是真正的判别力）
  ③ 谱块不得改动 results / safety_factors 一个字节
  ④ 5 箱谱：箱数/截面数回显正确、每截面复合 S 有值、D_M 双档都在

自检（--selfcheck）
-------------------
一道**永远通过**的验证器等于没有。所以本脚本带变异自检：
把真实响应人为注入 3 类故障（剥掉谱块 = 模拟后端没重启 / 单箱 S 乘 1.01 /
results 改一个字节），断言每一类都**必须报红**。

用法：
    python3 tests/test_deployed_spectrum.py --base-url http://127.0.0.1:8010
    python3 tests/test_deployed_spectrum.py --base-url http://127.0.0.1/shaftcalc --selfcheck
    # 不传 --basic-auth 时从自愈脚本取凭据（与 run_deployed.sh 同源，避免手抄口令）
"""
import argparse
import copy
import json
import math
import os
import sys
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
# scenarios.py 依赖仓库根的 models / calculators 包（与 api_regression.py 同样的处理）
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
if os.path.join(_REPO, "backend") not in sys.path:
    sys.path.insert(0, os.path.join(_REPO, "backend"))

from scenarios import request_body_from_snapshot  # noqa: E402

SNAP = os.path.join(_HERE, "snap")
SCENARIO = "S1_single_gear_parallel_key"   # 带平键 → 既有弯曲又有扭转，两个方向都能成谱
TOTAL_HOURS = 48000.0
TOTAL_EVENTS = 7.2e6

FAIL = []
NCHECK = [0]


def check(name, cond, detail=""):
    NCHECK[0] += 1
    if cond:
        print(f"  ✅ {name}")
    else:
        print(f"  ❌ {name}" + (f" — {detail}" if detail else ""))
        FAIL.append(f"{name}{(' — ' + detail) if detail else ''}")


def _num(x):
    """SF 可能是 'inf'/'-inf'/'nan' 字符串（serialize.plain 的口径）或数字。"""
    if x is None:
        return None
    if isinstance(x, str):
        try:
            return float(x)
        except ValueError:
            return None
    return float(x)


def _same(a, b, rel=1e-9):
    fa, fb = _num(a), _num(b)
    if fa is None or fb is None:
        return a == b
    if math.isinf(fa) or math.isinf(fb):
        return fa == fb
    return abs(fa - fb) <= rel * max(1.0, abs(fa), abs(fb))


def auth_from_watchdog():
    """凭据的唯一来源是自愈脚本（它也要打 /shaftcalc/api/health）。"""
    wd = os.environ.get("WATCHDOG", "/home/ubuntu/.hermes/scripts/service_watchdog.sh")
    try:
        with open(wd, encoding="utf-8") as fh:
            for line in fh:
                if "-u " in line:
                    seg = line.split("-u ", 1)[1].strip().split()[0].strip("'\"")
                    if seg:
                        return seg
    except OSError:
        pass
    return None


def post(base_url, path, body, auth=None, timeout=300) -> "tuple[int, dict]":
    """POST 一个 JSON 请求，返回 (HTTP 状态码, 解析后的响应 dict)。

    失败时也返回 dict（原始报文在 _raw 里）—— 调用处类型单一。
    """
    import base64
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base_url.rstrip("/") + path, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    if auth:
        tok = base64.b64encode(auth.encode("utf-8")).decode("ascii")
        req.add_header("Authorization", "Basic " + tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as fh:
            return fh.status, json.loads(fh.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 错误时也返回 dict —— 保证调用处静态类型单一（不会是 str），
        # 原始报文放在 _raw 里，报错信息照样能看到。
        return e.code, {"_raw": e.read().decode("utf-8", "replace")}


def single_bin_body(base_body, k=1.0):
    """单箱恒等谱：k=1 且循环数给足 → 谱退化，复合 S 必须等于既有 SF。"""
    b = copy.deepcopy(base_body)
    b["spectrum"] = {
        "enabled": True,
        "total_hours": TOTAL_HOURS,
        "total_events": TOTAL_EVENTS,
        "bins": [{
            "label": "基准工况（恒等谱）",
            "trigger": "线上验收",
            "k_torque": k, "k_force": k, "k_axial": k,
            "speed_rpm": b["shaft"]["speed_rpm"],
            "time_share": 1.0,
            "event_share": 1.0,
        }],
    }
    return b


def five_bin_body(base_body):
    """5 箱典型工况谱（与前端「按典型工况填 5 箱」同一组比例）。"""
    presets = [
        ("满载启动峰值", "每次启停", 1.0, 0.05, 0.20),
        ("满载匀速", "每次行程", 0.405, 0.35, 0.20),
        ("空载启动", "每次启停", 0.619, 0.05, 0.133),
        ("空载匀速", "每次行程", 0.25, 0.35, 0.133),
        ("制动减速（反向）", "每次制动", 0.667, 0.20, 0.333),
    ]
    b = copy.deepcopy(base_body)
    b["spectrum"] = {
        "enabled": True,
        "total_hours": TOTAL_HOURS,
        "total_events": TOTAL_EVENTS,
        "bins": [{"label": lb, "trigger": tg, "k_torque": k, "k_force": k, "k_axial": k,
                  "speed_rpm": None, "time_share": ts, "event_share": es}
                 for lb, tg, k, ts, es in presets],
    }
    return b


def run_assertions(base, spec1, spec5):
    """① ② ③ ④ 全部断言（故障注入自检复用本函数）。返回 ① 是否通过。"""
    # ---------- ① 线上后端有没有谱代码 ----------
    sp = spec1.get("spectrum")
    check("① 响应含非空 spectrum 块（证明线上后端加载了新代码）",
          isinstance(sp, dict) and bool(sp.get("sections")),
          f"spectrum={type(sp).__name__}，sections={len((sp or {}).get('sections') or [])} "
          f"→ 线上后端可能是旧进程，执行 sudo systemctl restart shaftcalc")
    if not isinstance(sp, dict) or not sp.get("sections"):
        return False          # 谱块都没有，后面的断言无意义

    # ---------- ③ 谱层只读 ----------
    check("③ 谱块不改动 results（逐字节）",
          json.dumps(base.get("results"), sort_keys=True) ==
          json.dumps(spec1.get("results"), sort_keys=True), "results 被谱层改动了")
    check("③ 谱块不改动 safety_factors（逐字节）",
          json.dumps(base.get("safety_factors"), sort_keys=True) ==
          json.dumps(spec1.get("safety_factors"), sort_keys=True),
          "safety_factors 被谱层改动了")

    # ---------- ② 单箱恒等 → 复合 S ≡ 既有 SF（真正的判别力）----------
    # 注意计数必须拆开：零应力截面两侧都是 ∞（序列化后是字符串 'inf'），
    # 「∞ == ∞」恒真、**没有判别力**。只有有限值截面才真正在比数，
    # 所以这里单独数 nfin，并要求 nfin > 0 —— 否则这道门会被 ∞ 撑成假的。
    nfin, ninf, diffs = 0, 0, []
    for sec in sp.get("sections") or []:
        key = sec.get("key")
        comp = sec.get("composite") or {}
        base_sf = (base.get("safety_factors") or {}).get(key, {}).get("SF")
        sv, bv = _num(comp.get("S")), _num(base_sf)
        if sv is None:
            if bv is not None and math.isinf(bv):
                continue           # 两侧都无有限值（零应力截面）→ 跳过
            diffs.append(f"{key}: 谱未给 S，既有 SF={base_sf!r}")
            continue
        if math.isinf(sv):
            if bv is not None and math.isinf(bv):
                ninf += 1          # ∞ vs ∞：形式通过，但无判别力，单独计数
                continue
            diffs.append(f"{key}: 谱 S=∞ 而既有 SF={base_sf!r}")
            continue
        nfin += 1
        if not _same(sv, bv):
            diffs.append(f"{key}: 谱 S={sv!r} 既有 SF={bv!r}")
    check(f"② 单箱恒等谱的复合 S ≡ 既有 SF（有限值比对 {nfin} 个 · 双方∞ {ninf} 个）",
          not diffs and nfin > 0,
          "；".join(diffs[:4]) if diffs else "没有有限值截面参与比对 —— 本门在此工况下无判别力")

    # ---------- ④ 5 箱谱可用 ----------
    if spec5.get("_http") not in (None, 200):
        check("④ 5 箱谱请求 HTTP 200", False, f"HTTP {spec5.get('_http')}")
    else:
        sp5 = spec5.get("spectrum") or {}
        meta = sp5.get("meta") or {}
        bins = sp5.get("bins") or []
        secs = sp5.get("sections") or []
        check("④ 5 箱谱请求 HTTP 200", True)
        check(f"④ 分箱回显 5 箱（实际 {len(bins)}）", len(bins) == 5)
        check("④ meta.bin_count=5 / section_count>0",
              meta.get("bin_count") == 5 and meta.get("section_count", 0) > 0,
              f"meta={meta}")
        has_v = sum(1 for s in secs
                    if ((s.get("bending") or {}).get("v") is not None
                        or (s.get("torsion") or {}).get("v") is not None))
        check(f"④ 至少一个截面给出谱形状系数 v（{has_v}/{len(secs)}）", has_v > 0)
        both_dm = all((s.get("composite") or {}).get("S") is not None
                      and (s.get("composite") or {}).get("S_alt") is not None
                      for s in secs) if secs else False
        check("④ D_M 双档（0.3 与 1.0）都给出复合 S", bool(both_dm))
        errs = [s.get("key") for s in secs
                if (s.get("bending") or {}).get("status") == "error"
                or (s.get("torsion") or {}).get("status") == "error"]
        check("④ 无截面落在 error 状态", not errs, f"error 截面：{errs}")
    return True


# --------------------------------------------------------------------------
# 变异自检：注入故障后，断言必须报红
# --------------------------------------------------------------------------
def _mut_strip_spectrum(spec1, spec5):
    """模拟「改了代码但没重启」—— 线上旧进程不会返回谱块。"""
    m = copy.deepcopy(spec1)
    m.pop("spectrum", None)          # 旧代码的 main.py 根本不构造这个字段
    return m, spec5


def _mut_scale_single_bin_S(spec1, spec5):
    """把单箱恒等谱里**有限值**截面的复合 S 乘 1.01 —— 谱层物理链路走歪。

    坑：零应力截面的 S 在序列化后是**字符串** 'inf'，直接 * 1.01 会 TypeError。
    必须先用 _num 取数、只缩放有限值（∞ 乘任何数还是 ∞，本来也验不出来）。
    """
    m = copy.deepcopy(spec1)
    scaled = 0
    for s in (m.get("spectrum") or {}).get("sections") or []:
        c = s.get("composite") or {}
        v = _num(c.get("S"))
        if v is not None and not math.isinf(v):
            c["S"] = v * 1.01
            scaled += 1
    if scaled == 0:
        raise AssertionError("无可缩放的有限值截面 —— 变异无效（工况选错了）")
    return m, spec5


def _mut_touch_results(spec1, spec5):
    """篡改主结果一个字节 —— 谱层动了不该动的东西。"""
    m = copy.deepcopy(spec1)
    res = m.get("results")
    if isinstance(res, dict) and res:
        res[sorted(res)[0]] = {"_变异_": True}
    else:
        m["results"] = {"_变异_": True}
    return m, spec5


def _mut_blank_spectrum(spec1, spec5):
    """谱块存在但为空（enabled 但 sections 空）—— 最阴的一种：200 但没数。"""
    m = copy.deepcopy(spec1)
    m["spectrum"] = {"enabled": True, "sections": [], "bins": []}
    return m, spec5


def selftest(base, spec1, spec5):
    """每个变异都必须让断言报红；否则本门是「永远通过」的假门。"""
    mutations = [
        ("剥掉谱块（模拟后端没重启）", _mut_strip_spectrum),
        ("单箱恒等谱 S 乘 1.01", _mut_scale_single_bin_S),
        ("篡改 results 一个字节", _mut_touch_results),
        ("谱块存在但 sections 为空", _mut_blank_spectrum),
    ]
    print("════ 变异自检：注入故障后本门必须报红 ════")
    bad = 0
    for name, fn in mutations:
        saved_fail, saved_n = list(FAIL), NCHECK[0]
        FAIL.clear()
        NCHECK[0] = 0
        err = ""
        try:
            m1, m5 = fn(copy.deepcopy(spec1), copy.deepcopy(spec5))
            run_assertions(base, m1, m5)
            caught = len(FAIL)
            first = FAIL[0][:110] if FAIL else ""
        except Exception as exc:                      # noqa: BLE001
            caught, first = 0, ""
            err = f"{type(exc).__name__}: {exc}"
        finally:
            FAIL[:] = saved_fail
            NCHECK[0] = saved_n
        if err:
            # 关键区分：变异函数**自己崩了** ≠ 门没判别力。
            # 曾经把 'inf'(字符串) * 1.01 的 TypeError 误报成「门对该故障无判别力」，
            # 白白往错方向查了三轮 —— 诊断工具崩溃必须单独说清楚。
            bad += 1
            print(f"  ❌ 「{name}」变异函数自身异常，无法判定判别力"
                  f"（这是**自检的缺陷**，不是门的结论）：{err}")
        elif caught > 0:
            print(f"  ✅ 「{name}」被抓到（报红 {caught} 条）　例：{first}")
        else:
            bad += 1
            print(f"  ❌ 「{name}」没被抓到 —— 本门对该故障无判别力！")
    print()
    if bad:
        print(f"❌ 变异自检失败（{bad}/{len(mutations)} 个故障逃过）—— 这道门不可信")
        return 1
    print(f"🎉 变异自检通过（{len(mutations)}/{len(mutations)} 个故障全部被抓到）"
          f" → 断言有判别力，不是「永远通过」的验证器")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1/shaftcalc")
    ap.add_argument("--basic-auth", default=None, metavar="USER:PASS")
    ap.add_argument("--selfcheck", action="store_true",
                    help="变异自检：注入故障，断言必须报红")
    args = ap.parse_args()

    auth = args.basic_auth or os.environ.get("AUTH") or auth_from_watchdog()

    scenario = os.environ.get("SCENARIO", SCENARIO)
    snap = os.path.join(SNAP, scenario + "__golden.json")
    if not os.path.exists(snap):
        print(f"错误：缺金标快照 {snap}", file=sys.stderr)
        return 2
    base_body, _ = request_body_from_snapshot(snap)

    print(f"════ 线上载荷谱验收（{args.base_url}）════")
    print(f"  基准工况：{scenario}")

    # ---------- 无谱基准 ----------
    st, base = post(args.base_url, "/api/calculate", base_body, auth)
    if st != 200:
        print(f"  ❌ 无谱基准请求失败 HTTP {st}: {str(base)[:400]}")
        return 1
    print(f"  ✅ 无谱基准请求 HTTP 200（{len(base.get('safety_factors') or {})} 个截面）")

    st, spec1 = post(args.base_url, "/api/calculate", single_bin_body(base_body), auth)
    if st != 200:
        print(f"  ❌ 带谱请求失败 HTTP {st}: {str(spec1)[:600]}")
        print("     → 线上后端很可能**没重启**（仍是旧进程）。"
              "执行：sudo systemctl restart shaftcalc")
        return 1

    st5, spec5 = post(args.base_url, "/api/calculate", five_bin_body(base_body), auth)
    if st5 != 200:
        spec5 = {"_http": st5, "_raw": str(spec5)[:400]}
    else:
        spec5["_http"] = 200

    if args.selfcheck:
        return selftest(base, spec1, spec5)

    run_assertions(base, spec1, spec5)

    print()
    if FAIL:
        print(f"❌ 线上载荷谱验收失败（{len(FAIL)}/{NCHECK[0]}）")
        for f in FAIL:
            print(f"   - {f}")
        return 1
    print(f"🎉 线上载荷谱验收通过（{NCHECK[0]}/{NCHECK[0]}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
