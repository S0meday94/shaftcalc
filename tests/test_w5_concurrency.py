# tests/test_w5_concurrency.py
"""W5 并发一致性：多请求同时跑不同工况，结果必须各自与金标逐位一致。

为什么要单独测：
  W5 把 /api/calculate 从 async def 改成同步 def（走 FastAPI 线程池），
  单 worker 也能并发。代价是同一个进程里多条计算链同时跑，
  任何"共享状态"都会串线 —— 计算器实例（每请求一套）与告警收集（contextvars）
  都必须严格按请求隔离。这个测试就是拿证据。

做法：4 个工况 × 3 轮，每轮同时发 4 个请求（共 12 请求，8 线程），
逐个核对各自的金标值（取自桌面版金标快照）以及 warnings 与**串行基线**逐条一致
（不再断言"warnings 必须为空"：SC-006 起 S0 会合法地带上【安装空间】WARNING，
"为空"会把合法告警误判成串线；与串行基线比对才是真正的隔离性检验）。

用法:
    python tests/test_w5_concurrency.py --base-url http://127.0.0.1/shaftcalc \
        --basic-auth admin:xxx
    python tests/test_w5_concurrency.py          # 进程内 TestClient
"""
import argparse
import base64
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402

SNAP = os.path.join(HERE, "snap")
# 每个工况取几个有代表性的标量做指纹（均已由 W2 金标回归逐位验证）
FINGERPRINT = ("total_length", "torque_value", "Fr_DE_bearing", "o_gear_force")


def golden(scen):
    # 用**当前**桌面金标（__golden）。曾经用 __before（重构前历史快照），
    # 于是每次有意口径变更（如 2026-10-01"输入即中点"）这条测试都会误报失败
    # —— 它检验的是"并发下各请求互不串线"，不是"结果永远等于重构前"。
    p = json.load(open(os.path.join(SNAP, f"{scen}__golden.json"), encoding="utf-8"))["params"]

    def v(x):
        return float(x["__float__"]) if isinstance(x, dict) else x

    return {k: v(p[k]) for k in FINGERPRINT}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--basic-auth", default=None, metavar="USER:PASS")
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args()

    bodies = {s: request_body_from_snapshot(os.path.join(SNAP, f"{s}__before.json"))[0]
              for s in SCENARIOS}
    gold = {s: golden(s) for s in SCENARIOS}

    headers = {"Content-Type": "application/json"}
    if args.basic_auth:
        headers["Authorization"] = "Basic " + base64.b64encode(
            args.basic_auth.encode()).decode()

    if args.base_url:
        import urllib.request
        url = args.base_url.rstrip("/") + "/api/calculate"

        def post(body):
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
            with urllib.request.urlopen(req, timeout=180) as fh:
                return json.loads(fh.read().decode())
    else:
        from fastapi.testclient import TestClient
        from app.main import app
        client = TestClient(app)

        def post(body):
            return client.post("/api/calculate", json=body).json()

    # 各工况的 warnings 串行基线（并发下必须与之一致 → 才算不串线）
    base_warn = {s: (post(bodies[s]).get("warnings") or []) for s in SCENARIOS}

    print(f"目标: {args.base_url or '进程内 TestClient'}；"
          f"{len(SCENARIOS)} 工况 × {args.rounds} 轮并发")
    fails, done = [], 0
    for rnd in range(args.rounds):
        jobs = [(s, first) for s in SCENARIOS
                for first in (True, False)]   # 每工况 2 个并发，制造真正的重叠
        with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
            futs = {ex.submit(post, bodies[s]): s for s, _ in jobs}
            for fut in futs:
                s = futs[fut]
                res = fut.result()
                done += 1
                if not res.get("ok"):
                    fails.append(f"{s} r{rnd}: ok=false {str(res)[:120]}")
                    continue
                for k, want in gold[s].items():
                    got = res["results"].get(k)
                    if got != want:
                        fails.append(f"{s} r{rnd}.{k}: API={got!r} 金标={want!r}")
                got_w = res.get("warnings") or []
                if got_w != base_warn[s]:
                    fails.append(f"{s} r{rnd}: warnings 与串行基线不一致（疑似串线）→ "
                                 f"{got_w} ≠ 基线 {base_warn[s]}")
        print(f"  第 {rnd + 1}/{args.rounds} 轮：{len(jobs)} 个并发请求完成")

    print(f"\n共 {done} 个并发请求，核对 {done * len(FINGERPRINT)} 个指纹值")
    if fails:
        print(f"❌ 失败 {len(fails)} 处：")
        for f in fails[:10]:
            print(f"   {f}")
        return 1
    print("🎉 并发一致性通过：每个请求结果各自与金标逐位一致，warnings 无串线")
    return 0


if __name__ == "__main__":
    sys.exit(main())
