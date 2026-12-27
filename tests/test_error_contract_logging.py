# tests/test_error_contract_logging.py
"""P1 异常信息处理与服务日志规范化（2026-12-27，门 33）

验收标准（用户评审 P1）：**用户不能获得内部堆栈信息**。
  · 500 响应只给「错误编号 rid」：不含异常类名 / 异常消息 / traceback / 文件路径；
  · 服务端日志（logger "shaftcalc"）里有完整 traceback，且日志行带同一个 [rid]；
  · 每个响应带 X-Request-ID（可透传请求头），日志行带 [rid]，可按 rid 反查；
  · 4xx（422/400）仍保持既有结构化错误契约，且不含 traceback；
  · 正常请求 200 有访问日志（方法/路径/状态/耗时）。
"""
import contextlib
import io
import json
import logging
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

from fastapi.testclient import TestClient  # noqa: E402
from scenarios import request_body_from_snapshot  # noqa: E402
import app.main as M  # noqa: E402

SNAP = os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def text(self):
        out = []
        for r in self.records:
            msg = r.getMessage()
            if r.exc_info and r.exc_info[0] is not None:
                import traceback
                msg += "\n" + "".join(traceback.format_exception(*r.exc_info))
            out.append(f"{r.levelname} [{getattr(r, 'rid', '-')}] {r.name}: {msg}")
        return "\n".join(out)


def _has_leak(s: str) -> bool:
    s = str(s)
    return ("Traceback" in s or "RuntimeError" in s or "SECRET_INTERNAL" in s
            or "/home/ubuntu/" in s or "File \"" in s or "ZeroDivisionError" in s)


def main():
    body, _ = request_body_from_snapshot(SNAP)
    client = TestClient(M.app, raise_server_exceptions=False)
    cap = _Capture()
    lg = logging.getLogger("shaftcalc")
    lg.addHandler(cap)
    old_level = lg.level
    lg.setLevel(logging.INFO)

    try:
        # ---------- 1. 正常请求：200 + X-Request-ID + 访问日志 ----------
        cap.records.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            r = client.post("/api/calculate", json=body)
        ok(r.status_code == 200 and r.json().get("ok") is True, "正常请求 200", r.status_code)
        rid0 = r.headers.get("x-request-id")
        ok(bool(rid0) and re.fullmatch(r"[0-9a-f]{12}", rid0 or "") is not None,
           "200 响应带 X-Request-ID（12 位 hex）", rid0)
        txt = cap.text()
        ok("POST /api/calculate -> 200" in txt, "访问日志记录 方法/路径/状态", txt[-160:])
        ok(f"[{rid0}]" in txt, "访问日志行带同一个 [rid]", txt[-160:])

        # 透传请求头 X-Request-ID
        r2 = client.post("/api/calculate", json=body, headers={"X-Request-ID": "abc123deadbe"})
        ok(r2.headers.get("x-request-id") == "abc123deadbe", "请求头 X-Request-ID 可透传", r2.headers.get("x-request-id"))

        # ---------- 2. 内部异常：500 不得泄漏堆栈/内部细节，日志里必须有完整堆栈 ----------
        orig = M.run_calculation

        def _boom(req):
            raise RuntimeError("SECRET_INTERNAL_DETAIL /home/ubuntu/secret_path.py line 42")

        M.run_calculation = _boom
        cap.records.clear()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                r = client.post("/api/calculate", json=body)
        finally:
            M.run_calculation = orig

        ok(r.status_code == 500, "内部异常 → 500", r.status_code)
        j = r.json()
        ok(j.get("ok") is False, "500 响应 ok=false", str(j)[:120])
        errs = j.get("errors") or []
        ok(len(errs) == 1 and errs[0].get("code") == "internal_error",
           "500 响应 errors[0].code=internal_error", errs[:1])
        msg = errs[0].get("message", "") if errs else ""
        ok("错误编号" in msg, "500 文案给错误编号", msg[:80])
        ok(not _has_leak(r.text), "500 响应体不含 堆栈/异常类名/内部路径", r.text[:200])
        rid1 = r.headers.get("x-request-id")
        ok(bool(rid1) and rid1 in msg, "500 错误编号 == X-Request-ID", (rid1, msg[:80]))

        logtxt = cap.text()
        ok("unhandled exception" in logtxt, "服务端日志有 unhandled exception 记录", logtxt[-200:])
        ok("Traceback (most recent call last)" in logtxt, "服务端日志带完整 traceback", logtxt[-200:])
        ok("SECRET_INTERNAL_DETAIL" in logtxt, "服务端日志保留内部异常详情（供排查）", logtxt[-200:])
        ok(f"[{rid1}]" in logtxt, "服务端日志行带同一个 [rid]（可按 rid 反查）", logtxt[-200:])

        # 传了 X-Request-ID 时 500 用透传的编号
        M.run_calculation = _boom
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                r3 = client.post("/api/calculate", json=body, headers={"X-Request-ID": "userrid0001"})
        finally:
            M.run_calculation = orig
        ok(r3.status_code == 500 and r3.headers.get("x-request-id") == "userrid0001"
           and "userrid0001" in r3.text,
           "500 沿用请求头 X-Request-ID（报障可对应）", (r3.status_code, r3.text[:100]))

        # ---------- 3. 4xx 契约不变、无 traceback ----------
        b = json.loads(json.dumps(body)); b["gears"][0]["z"] = 0
        r4 = client.post("/api/calculate", json=b)
        ok(r4.status_code == 422 and r4.json()["errors"][0]["field"] == "gears.0.z",
           "422 字段契约不变", (r4.status_code, r4.text[:120]))
        ok(not _has_leak(r4.text), "422 响应无 traceback")

        b = json.loads(json.dumps(body)); b["bearings"]["NDE"]["position"] = 999.0
        r5 = client.post("/api/calculate", json=b)
        ok(r5.status_code == 400 and r5.json()["errors"][0]["field"] == "bearings.NDE.position",
           "400 字段契约不变", (r5.status_code, r5.text[:120]))
        ok(not _has_leak(r5.text), "400 响应无 traceback")
        ok(bool(r4.headers.get("x-request-id")) and bool(r5.headers.get("x-request-id")),
           "4xx 响应也带 X-Request-ID")

        # ---------- 4. 未知路由仍是 404（结构化/JSON），不吐 HTML 堆栈 ----------
        r6 = client.get("/api/no-such-endpoint")
        ok(r6.status_code == 404 and "Traceback" not in r6.text, "未知接口 404 无堆栈", r6.status_code)
    finally:
        lg.removeHandler(cap)
        lg.setLevel(old_level)

    print(f"\n[异常信息/服务日志] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
