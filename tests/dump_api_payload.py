# tests/dump_api_payload.py
"""把一份**真实** /api/calculate 响应落盘，供 tests/test_w3_charts.js（Node）
验证「前端图表数值 == API 响应数值」。"""
import json
import os
import sys
import io
import contextlib

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

SCEN = sys.argv[1] if len(sys.argv) > 1 else "S2_gear_plus_ext_load"
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "snap", "_w3_payload.json")

snap_path = os.path.join(HERE, "snap", SCEN + "__before.json")
body, _ = request_body_from_snapshot(snap_path)
client = TestClient(app)
with contextlib.redirect_stdout(io.StringIO()):
    resp = client.post("/api/calculate", json=body)
assert resp.status_code == 200, resp.text[:300]
payload = resp.json()
assert payload.get("ok"), str(payload)[:300]
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False)
print(f"[payload] {SCEN} -> {OUT} ({os.path.getsize(OUT)} B)")
