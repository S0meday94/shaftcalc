# tests/test_resource_limits.py
"""SC-016（2026-12-27）：API 请求资源限制 —— 门 51

清单（P2-03）七条，逐条对应断言：
  1. 限制齿轮数量         → gears > 12 → 422（字段定位到 gears），恰好 12 仍合法
  2. 限制外载数量         → ext_loads > 30 → 422；恰好 30 合法
  3. 限制连接元件数量     → connections > 12 → 422
  4. 限制载荷谱分箱数量   → bins > 200 → 422
     （另：轴段上限 50 → 422；缺口是标量字段，无列表可膨胀）
  5. 请求体大小           → 超过 SHAFTCALC_MAX_BODY_BYTES → 413 payload_too_large
  6. 昂贵计算资源限制     → 并发名额（默认 4）排满 → 503 busy（不排队无限等）
  7. 身份认证与频率限制   → Basic 认证 → 401 + WWW-Authenticate；每分钟上限 → 429 + Retry-After
外加：所有被拦的响应同样带 X-Request-ID（否则用户报不上 rid 无法在日志里定位）。
"""
import base64
import contextlib
import copy
import io
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

from scenarios import request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import main as M  # noqa: E402
from app.main import app  # noqa: E402
from app import schemas  # noqa: E402

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))
    else:
        print(f"  ✅ {msg}")


BASE, _snap = request_body_from_snapshot(
    os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))
client = TestClient(app)


def post(body, headers=None):
    with contextlib.redirect_stdout(io.StringIO()):
        return client.post("/api/calculate", json=body, headers=headers or {})


def fields_of(resp):
    """422 的字段路径集合（Pydantic loc → 点号路径）。"""
    out = set()
    for e in (resp.json().get("errors") or []):
        f = e.get("field") or ""
        out.add(f)
    return out


print("=== 1) 数量上限常量已定义（清单要求的四类 + 轴段） ===")
ok(schemas.MAX_GEARS == 12, "MAX_GEARS=12", schemas.MAX_GEARS)
ok(schemas.MAX_EXT_LOADS == 30, "MAX_EXT_LOADS=30", schemas.MAX_EXT_LOADS)
ok(schemas.MAX_CONNECTIONS == 12, "MAX_CONNECTIONS=12", schemas.MAX_CONNECTIONS)
ok(schemas.MAX_SPECTRUM_BINS == 200, "MAX_SPECTRUM_BINS=200", schemas.MAX_SPECTRUM_BINS)
ok(schemas.MAX_SHAFT_SEGMENTS == 50, "MAX_SHAFT_SEGMENTS=50", schemas.MAX_SHAFT_SEGMENTS)

print("=== 2) 齿轮数量上限 ===")
b = copy.deepcopy(BASE)
b["gears"] = [copy.deepcopy(BASE["gears"][0]) for _ in range(schemas.MAX_GEARS + 1)]
r = post(b)
ok(r.status_code == 422, "%d 个齿轮 → 422" % (schemas.MAX_GEARS + 1), r.status_code)
ok(any("gears" in f for f in fields_of(r)), "字段定位到 gears", sorted(fields_of(r))[:3])

b = copy.deepcopy(BASE)
b["gears"] = [copy.deepcopy(BASE["gears"][0]) for _ in range(schemas.MAX_GEARS)]
r = post(b)
ok(r.status_code != 422, "恰好 %d 个齿轮不被长度校验拒（上限不是 off-by-one）" % schemas.MAX_GEARS,
   r.status_code)

print("=== 3) 外载数量上限 ===")
b = copy.deepcopy(BASE)
b["ext_loads"] = [{"type": "radial", "position": 60.0 + i, "magnitude": 100.0, "name": "F%d" % i}
                  for i in range(schemas.MAX_EXT_LOADS + 1)]
r = post(b)
ok(r.status_code == 422, "%d 条外载 → 422" % (schemas.MAX_EXT_LOADS + 1), r.status_code)
ok(any("ext_loads" in f for f in fields_of(r)), "字段定位到 ext_loads", sorted(fields_of(r))[:3])
b["ext_loads"] = b["ext_loads"][:schemas.MAX_EXT_LOADS]
r = post(b)
ok(r.status_code != 422, "恰好 %d 条外载合法" % schemas.MAX_EXT_LOADS, r.status_code)

print("=== 4) 连接元件数量上限 ===")
b = copy.deepcopy(BASE)
b["notch"]["connections"] = [{"type": "parallel_key", "position": 100.0 + i, "length": 20.0}
                             for i in range(schemas.MAX_CONNECTIONS + 1)]
r = post(b)
ok(r.status_code == 422, "%d 条连接元件 → 422" % (schemas.MAX_CONNECTIONS + 1), r.status_code)
ok(any("connections" in f for f in fields_of(r)), "字段定位到 notch.connections",
   sorted(fields_of(r))[:3])

print("=== 5) 载荷谱分箱数量上限 ===")
b = copy.deepcopy(BASE)
b["spectrum"] = {"enabled": True, "total_hours": 1000.0,
                 "bins": [{"label": "b%d" % i, "time_share": 1.0 / (schemas.MAX_SPECTRUM_BINS + 1)}
                          for i in range(schemas.MAX_SPECTRUM_BINS + 1)]}
r = post(b)
ok(r.status_code == 422, "%d 个分箱 → 422" % (schemas.MAX_SPECTRUM_BINS + 1), r.status_code)
ok(any("bins" in f for f in fields_of(r)), "字段定位到 spectrum.bins", sorted(fields_of(r))[:3])

print("=== 6) 轴段数量上限 ===")
b = copy.deepcopy(BASE)
seg = copy.deepcopy(BASE["shaft"]["segments"][0])
b["shaft"]["segments"] = [copy.deepcopy(seg) for _ in range(schemas.MAX_SHAFT_SEGMENTS + 1)]
r = post(b)
ok(r.status_code == 422, "%d 个轴段 → 422" % (schemas.MAX_SHAFT_SEGMENTS + 1), r.status_code)
ok(any("segments" in f for f in fields_of(r)), "字段定位到 shaft.segments", sorted(fields_of(r))[:3])

print("=== 7) 请求体大小上限 → 413 ===")
old_max = M.MAX_BODY_BYTES
try:
    M.MAX_BODY_BYTES = 1000                      # 压低上限，避免真造 2 MB 负载
    r = post(BASE)
    ok(r.status_code == 413, "超过 MAX_BODY_BYTES → 413", r.status_code)
    codes = [e.get("code") for e in r.json().get("errors") or []]
    ok(codes == ["payload_too_large"], "errors[].code=payload_too_large", codes)
    ok(r.headers.get("X-Request-ID"), "被拦响应也带 X-Request-ID", r.headers.get("X-Request-ID"))
    # GET /api/health 不受体积限制影响（只拦写请求）
    ok(client.get("/api/health").status_code == 200, "GET /api/health 不受请求体上限影响")
finally:
    M.MAX_BODY_BYTES = old_max
r = post(BASE)
ok(r.status_code == 200, "恢复上限后正常请求 200", r.status_code)

print("=== 8) 昂贵计算并发上限 → 503 busy ===")
old_sem, old_wait = M._calc_sem, M.CALC_WAIT_S
try:
    M._calc_sem = threading.BoundedSemaphore(1)
    M.CALC_WAIT_S = 0.3
    ok(M._calc_sem.acquire(timeout=1), "（测试占满唯一名额）")
    r = post(BASE)
    ok(r.status_code == 503, "名额占满 → 503（排队超时，不是无限等）", r.status_code)
    codes = [e.get("code") for e in r.json().get("errors") or []]
    ok(codes == ["busy"], "errors[].code=busy", codes)
    ok(r.headers.get("X-Request-ID"), "503 也带 X-Request-ID", r.headers.get("X-Request-ID"))
    M._calc_sem.release()
    r = post(BASE)
    ok(r.status_code == 200, "名额释放后恢复 200", r.status_code)
finally:
    M._calc_sem = old_sem
    M.CALC_WAIT_S = old_wait
ok(M.MAX_CONCURRENT_CALC >= 1, "并发上限可配（SHAFTCALC_MAX_CONCURRENT_CALC，默认 %d）"
   % M.MAX_CONCURRENT_CALC, M.MAX_CONCURRENT_CALC)

print("=== 9) 应用级 Basic 认证 → 401 ===")
old_auth = M.BASIC_AUTH
try:
    M.BASIC_AUTH = "shaft:secret"
    r = client.get("/api/health")
    ok(r.status_code == 401, "未带凭据 → 401", r.status_code)
    ok("Basic" in (r.headers.get("WWW-Authenticate") or ""), "带 WWW-Authenticate 头",
       r.headers.get("WWW-Authenticate"))
    ok(r.json()["errors"][0]["code"] == "unauthorized", "errors[].code=unauthorized")
    ok(r.headers.get("X-Request-ID"), "401 也带 X-Request-ID", r.headers.get("X-Request-ID"))
    bad = base64.b64encode(b"shaft:wrong").decode()
    ok(client.get("/api/health", headers={"Authorization": "Basic " + bad}).status_code == 401,
       "凭据错误 → 401")
    good = base64.b64encode(b"shaft:secret").decode()
    ok(client.get("/api/health", headers={"Authorization": "Basic " + good}).status_code == 200,
       "凭据正确 → 200")
finally:
    M.BASIC_AUTH = old_auth
ok(client.get("/api/health").status_code == 200, "默认不设 SHAFTCALC_BASIC_AUTH = 关闭认证")

print("=== 10) 频率限制 → 429 + Retry-After ===")
old_rate = M.RATE_PER_MIN
_HDR = {"X-Forwarded-For": "10.9.9.9"}
try:
    M._rate_hits.clear()
    M.RATE_PER_MIN = 2
    ok(client.get("/api/health", headers=_HDR).status_code == 200, "第 1 次放行")
    ok(client.get("/api/health", headers=_HDR).status_code == 200, "第 2 次放行")
    r = client.get("/api/health", headers=_HDR)
    ok(r.status_code == 429, "第 3 次 → 429", r.status_code)
    ok(r.json()["errors"][0]["code"] == "rate_limited", "errors[].code=rate_limited")
    ok(int(r.headers.get("Retry-After") or 0) >= 1, "带 Retry-After（秒）", r.headers.get("Retry-After"))
    ok(r.headers.get("X-Request-ID"), "429 也带 X-Request-ID", r.headers.get("X-Request-ID"))
    # 另一个来源 IP 不受影响（限流按来源分桶）
    ok(client.get("/api/health", headers={"X-Forwarded-For": "10.9.9.10"}).status_code == 200,
       "限流按来源 IP 分桶（别的 IP 不受牵连）")
finally:
    M.RATE_PER_MIN = old_rate
    M._rate_hits.clear()
ok(client.get("/api/health").status_code == 200, "默认 SHAFTCALC_RATE_LIMIT_PER_MIN=0 = 关闭限流")

print()
print("门 51 汇总：断言 %d 条，失败 %d 条" % (checks, fail))
sys.exit(1 if fail else 0)
