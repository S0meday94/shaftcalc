# tests/dump_payloads_all.py
"""把 4 个工况的**真实** /api/calculate 响应各落一份盘，供 W4 的
Node 测试（tests/test_w4_shaft.js / tests/test_w4_fatigue.js）读取。

输出：tests/snap/_payload_<SCENARIO>.json   （已 .gitignore，每次运行重新生成）
"""
import contextlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

OUTDIR = os.path.join(HERE, "snap")


def main():
    client = TestClient(app)
    total = 0
    for scen in SCENARIOS:
        snap_path = os.path.join(OUTDIR, scen + "__before.json")
        body, _ = request_body_from_snapshot(snap_path)
        with contextlib.redirect_stdout(io.StringIO()):
            resp = client.post("/api/calculate", json=body)
        assert resp.status_code == 200, f"{scen}: {resp.status_code} {resp.text[:200]}"
        payload = resp.json()
        assert payload.get("ok"), f"{scen}: {str(payload)[:200]}"
        out = os.path.join(OUTDIR, "_payload_" + scen + ".json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        total += 1
    # 工况清单也落盘：Node 测试直接读它，避免 Python/JS 两边各写一份工况名单而漂移
    with open(os.path.join(OUTDIR, "_payload_index.json"), "w", encoding="utf-8") as fh:
        json.dump({"scenarios": list(SCENARIOS), "count": total}, fh, ensure_ascii=False, indent=1)
    print(f"[payloads] {total} 个工况 -> {OUTDIR}/_payload_<SCEN>.json")


if __name__ == "__main__":
    main()
