# tests/gen_golden.py
"""由 API 生成金标快照（tests/snap/<工况>__golden.json）。

金标 = 当前代码行为冻结下来的逐位快照，api_regression / api_smoke / 各回归测试都以它比对。
生成路径与验收路径一致（都走 /api/calculate），所以金标永远是「当前 API 真的会输出什么」。

用法:
    cd backend && $APIPY ../tests/gen_golden.py --scenario S0_default_shaft_key \
        --out ../tests/snap/S0_default_shaft_key__golden.json
"""
import argparse
import contextlib
import io
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.realpath(os.path.dirname(HERE))   # 金标里的 proj 必须稳定：走物理路径，避免软链两种写法漂移
for _p in (REPO, os.path.join(REPO, "backend"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402

SNAP_DIR = os.path.join(HERE, "snap")


def to_jsonable(obj, depth=0):
    """结果字典 → 金标 JSON 结构（浮点用 repr 保精度，非有限值写成 __float__ 记号）。"""
    if depth > 8:
        return f"<max-depth {type(obj).__name__}>"
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        return {"__float__": repr(obj)}
    if isinstance(obj, np.floating):
        return {"__float__": repr(float(obj))}
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return {"__ndarray__": [repr(float(v)) for v in obj.ravel()],
                "shape": list(obj.shape)}
    if isinstance(obj, str):
        low = obj.lower()
        if low in ("inf", "-inf", "nan"):
            return {"__float__": low}
        return obj
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v, depth + 1)
                for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v, depth + 1) for v in obj]
    return f"<{type(obj).__name__}>"


def api_snapshot(client, name):
    """跑一个工况 → 金标快照（与验收同一路径：POST /api/calculate）。"""
    snap_file = os.path.join(SNAP_DIR, f"{name}__before.json")
    if not os.path.isfile(snap_file):
        raise SystemExit(f"缺工况基线（请求体来源）: {snap_file}")
    body, _ = request_body_from_snapshot(snap_file)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        resp = client.post("/api/calculate", json=body)
    if resp.status_code != 200:
        raise SystemExit(f"[{name}] HTTP {resp.status_code}: {resp.text[:300]}")
    payload = resp.json()
    if not payload.get("ok"):
        raise SystemExit(f"[{name}] ok=false: {str(payload)[:300]}")

    results = payload["results"]
    loads = payload.get("loads") or {}

    params = dict(results)
    if "gears" in results or "ext_loads" in results:
        raise SystemExit(f"[{name}] results 里出现 gears/ext_loads，键冲突需先裁")
    if loads.get("gears") is not None:
        params["gears"] = loads["gears"]
    if loads.get("ext_loads") is not None:
        params["ext_loads"] = loads["ext_loads"]

    samples = (results.get("torque_samples") or {}).get("y") or []
    return {
        "scenario": name,
        "proj": REPO,
        "total_length": repr(float(results.get("total_length", 0.0))),
        "params": to_jsonable(params),
        "torque_func_samples": [repr(float(v)) for v in samples],
        "safety_factors": to_jsonable(payload.get("safety_factors") or {}),
        "diagrams": payload.get("diagrams") or {},
        "diagram_warnings": [],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", action="append", default=None,
                    help="只生成指定工况（可多次；默认全部）")
    ap.add_argument("--out", default=None,
                    help="--out 只允许配单个工况；缺省写 tests/snap/<工况>__golden.json")
    args = ap.parse_args()

    names = args.scenario or list(SCENARIOS)
    if args.out and len(names) != 1:
        raise SystemExit("--out 只能配单个工况")

    from fastapi.testclient import TestClient  # noqa: PLC0415
    from app.main import app  # noqa: PLC0415

    client = TestClient(app)
    for name in names:
        snap = api_snapshot(client, name)
        out = args.out or os.path.join(SNAP_DIR, f"{name}__golden.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, ensure_ascii=False, indent=1, sort_keys=True)
        print(f"[golden] {name} -> {out} ({os.path.getsize(out)} B)")


if __name__ == "__main__":
    main()
