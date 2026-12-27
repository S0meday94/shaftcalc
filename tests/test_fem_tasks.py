# tests/test_fem_tasks.py
"""SC-015（2026-12-27）：FEM 临时文件与任务运行机制 —— 门 50

清单（P2-02）八条，逐条对应断言：
  1. tempfile.mktemp() → 安全临时创建   → 全后端 src 里 mktemp 计数 = 0，改用 TemporaryDirectory
  2. 统一 TemporaryDirectory 管理任务文件 → run_pv_jobs / _run_local 都用 with TemporaryDirectory
  3. 子进程失败 → 结构化错误            → rc≠0 且无 @@FEM_JSON@@ ⇒ ok=False + errors[].code=fem_failed
  4. 超时后正确清理子进程                → _run_child(timeout) → reason=timeout 且子进程已被杀（不残留）
  5. 限制同时运行的 FEM 任务数            → 信号量：max_running=1 时第 2 个任务排队（state=queued）
  6. 增加任务等待状态                    → 排队超时 ⇒ fem_busy；任务快照带 waited_s/state
  7. 增加任务取消能力                    → cancel 置标志 + 杀进程组；取消后 code=fem_cancelled
  8. 失败任务不能仍显示完整成功          → 失败不进缓存 + 缺口挂掉 ⇒ ok=False/status=partial|failed
外加：任务表只留最近 50 条；GET /api/fem/tasks、/{id}、/{id}/cancel 三端点。
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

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


def _src(rel):
    return open(os.path.join(REPO, rel), encoding="utf-8").read()


print("=== 1) 不再用 tempfile.mktemp（竞态 / 可预测路径） ===")
import ast  # noqa: E402

hits = []
for dirpath, dirnames, names in os.walk(os.path.join(REPO, "backend")):
    dirnames[:] = [d for d in dirnames if d != "__pycache__"]
    for n in names:
        if not n.endswith(".py"):
            continue
        fp = os.path.join(dirpath, n)
        try:
            tree = ast.parse(open(fp, encoding="utf-8").read())
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            # 只认真正的调用：<x>.mktemp(...) / mktemp(...)；注释与文档字符串不算
            if isinstance(node, ast.Call):
                fn = node.func
                nm = getattr(fn, "attr", None) or getattr(fn, "id", None)
                if nm == "mktemp":
                    hits.append(os.path.relpath(fp, REPO))
ok(not hits, "backend/ 下 mktemp( 计数 = 0", hits)
fs = _src("backend/app/fem_service.py")
ok("TemporaryDirectory" in fs, "fem_service 用 TemporaryDirectory 管理任务文件")
ok(fs.count("TemporaryDirectory") >= 3, "TemporaryDirectory 覆盖 run_pv_jobs / _run_local（≥3 处）",
   fs.count("TemporaryDirectory"))

print("=== 2) 任务表状态机（queued → running → done/failed/cancelled） ===")
from app import fem_tasks  # noqa: E402

t = fem_tasks.new_task("fem")
ok(t.state == "queued", "新任务初始 state=queued", t.state)
ok(fem_tasks.get(t.id)["task_id"] == t.id, "按 id 能查到任务快照")
ok(fem_tasks.get("does-not-exist") is None, "未知 id → None")
ok(fem_tasks.cancel("does-not-exist") is None, "取消未知 id → None")

ok(fem_tasks.acquire(t, timeout=5) is True, "acquire 拿到名额 → state=running", t.state)
ok(t.state == "running" and t.started is not None, "state=running 且记了 started_at")
fem_tasks.finish(t, "done")
fem_tasks.release(t)
ok(t.state == "done" and t.ended is not None, "finish(done) 后 state=done 且记了 ended_at")
snap = fem_tasks.snapshot()
ok(all(k in snap for k in ("max_running", "wait_max_s", "running", "queued", "tasks")),
   "snapshot 字段齐备（max_running/wait_max_s/running/queued/tasks）", sorted(snap))

print("=== 3) 同时运行数上限 + 排队状态 + 排队超时 ===")
t1 = fem_tasks.new_task("fem")
ok(fem_tasks.acquire(t1, timeout=5) is True, "t1 占住唯一名额")
t2 = fem_tasks.new_task("fem")
got = fem_tasks.acquire(t2, timeout=0.4)
ok(got is False, "t2 拿不到名额（max_running=1 时排队）", got)
ok(t2.state == "queued", "拿不到名额的任务 state 仍是 queued（等待状态可见）", t2.state)
ok(t2.started is None, "排队中的任务没有 started_at")

# 排队期间被取消 → 立刻退出等待
res = {}


def _waiter():
    res["ok"] = fem_tasks.acquire(t2, timeout=5)


th = threading.Thread(target=_waiter, daemon=True)
th.start()
time.sleep(0.3)
fem_tasks.cancel(t2.id)
th.join(3.0)
ok(res.get("ok") is False, "取消排队中的任务 → acquire 立即返回 False（不干等 5s）", res)
ok(t2.state == "cancelled", "被取消的排队任务 state=cancelled", t2.state)

fem_tasks.release(t1)

print("=== 4) 取消运行中的任务：杀整个进程组 ===")
t3 = fem_tasks.new_task("fem")
ok(fem_tasks.acquire(t3, timeout=5) is True, "t3 拿到名额")
proc = subprocess.Popen(["/bin/sh", "-c", "sleep 60"], start_new_session=True,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fem_tasks.set_proc(t3, proc)
ok(proc.poll() is None, "休眠子进程在跑")
out = fem_tasks.cancel(t3.id)
time.sleep(0.6)
ok(proc.poll() is not None, "cancel 后子进程组被杀（不残留孤儿继续吃 CPU）", proc.poll())
try:
    proc.wait(timeout=2)
except Exception:  # noqa: BLE001
    pass
fem_tasks.finish(t3, "cancelled", "用户取消")
fem_tasks.release(t3)

print("=== 5) _run_child：超时 / 取消都杀进程组且返回 reason ===")
from app import fem_service  # noqa: E402

t0 = time.time()
rc, so, se, reason = fem_service._run_child(["/bin/sh", "-c", "sleep 60"], "", timeout=0.6)
ok(reason == "timeout", "_run_child 超时 → reason=timeout", reason)
ok(rc is not None, "超时后子进程被终止（returncode 已定）", rc)
ok(time.time() - t0 < 6.0, "超时不干等（0.6s 超时控制在数秒内收尾）", round(time.time() - t0, 2))

t4 = fem_tasks.new_task("fem")
fem_tasks.acquire(t4)
t4.cancel.set()
t0 = time.time()
rc2, so2, se2, reason2 = fem_service._run_child(["/bin/sh", "-c", "sleep 60"], "", timeout=30,
                                                task=t4)
ok(reason2 == "cancelled", "_run_child 取消 → reason=cancelled", reason2)
ok(time.time() - t0 < 6.0, "取消立即生效（不等 30s 超时）", round(time.time() - t0, 2))
fem_tasks.finish(t4, "cancelled")
fem_tasks.release(t4)

rc3, so3, se3, reason3 = fem_service._run_child(["/bin/sh", "-c", "echo hi"], "", timeout=10)
ok(reason3 is None and rc3 == 0 and "hi" in so3, "正常子进程：reason=None/rc=0/拿到输出",
   (reason3, rc3, so3[:20]))

print("=== 6) fem_service.run：失败 → 结构化错误 + 不写缓存 + task=failed ===")
from scenarios import request_body_from_snapshot  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402

_body, _snap = request_body_from_snapshot(
    os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))
req = CalculateRequest(**_body)

_cache_tmp = tempfile.TemporaryDirectory(prefix="femcache_")
old_cache = fem_service.CACHE_DIR
old_run_child = fem_service._run_child
fem_service.CACHE_DIR = _cache_tmp.name
try:
    calls = {"n": 0}


    def _fail_child(cmd, raw, timeout, task=None, cwd=None):
        calls["n"] += 1
        return 2, "", "gmsh: boom (模拟崩溃)", None


    fem_service._run_child = _fail_child
    out = fem_service.run(req)
    ok(out.get("ok") is False, "子进程崩溃 → ok=False（不再假成功）", out.get("ok"))
    codes = [e.get("code") for e in (out.get("errors") or [])]
    ok("fem_failed" in codes, "errors[].code=fem_failed（结构化错误）", codes)
    ok(out.get("task_id") and out.get("task", {}).get("state") == "failed",
       "响应带 task_id 且任务状态=failed", out.get("task", {}).get("state"))
    ok(out["task"].get("error"), "失败任务记了 error 摘要", out["task"].get("error"))
    ok(os.listdir(_cache_tmp.name) == [], "失败结果不进缓存（不许下次直接复用失败结果）",
       os.listdir(_cache_tmp.name))
    ok(fem_tasks.get(out["task_id"])["state"] == "failed", "任务表里也是 failed")

    print("=== 7) fem_service.run：成功 → 写缓存 + task=done；二次调用命中缓存 ===")


    def _ok_child(cmd, raw, timeout, task=None, cwd=None):
        calls["n"] += 1
        payload = {"ok": True, "sections": [], "skipped": [], "meta": {"version": fem_service.FEM_VERSION}}
        return 0, "\n@@FEM_JSON@@" + json.dumps(payload, ensure_ascii=False) + "\n", "", None


    fem_service._run_child = _ok_child
    out2 = fem_service.run(req)
    ok(out2.get("ok") is True, "子进程成功 → ok=True", out2.get("ok"))
    ok(out2.get("task", {}).get("state") == "done", "任务状态=done", out2.get("task", {}).get("state"))
    ok(len(os.listdir(_cache_tmp.name)) == 1, "成功结果写入缓存", os.listdir(_cache_tmp.name))
    n_before = calls["n"]
    out3 = fem_service.run(req)
    ok(out3.get("cached") is True and calls["n"] == n_before,
       "同请求二次调用命中缓存（不再跑子进程）", (out3.get("cached"), calls["n"], n_before))
    ok(out3.get("task", {}).get("state") == "done", "缓存命中时任务也记 done")

    print("=== 8) fem_service.run：超时 / 取消 → fem_timeout / fem_cancelled ===")


    def _timeout_child(cmd, raw, timeout, task=None, cwd=None):
        return -9, "", "", "timeout"


    fem_service._run_child = _timeout_child
    req_t = CalculateRequest(**_body)
    req_t.shaft.power_kW = float(_body["shaft"]["power_kW"]) + 0.123456789  # 换缓存键
    out4 = fem_service.run(req_t)
    ok([e.get("code") for e in out4.get("errors") or []] == ["fem_timeout"],
       "超时 → errors[].code=fem_timeout", out4.get("errors"))
    ok(out4.get("task", {}).get("state") == "failed", "超时任务 state=failed")


    def _cancel_child(cmd, raw, timeout, task=None, cwd=None):
        if task is not None:
            task.cancel.set()
        return -9, "", "", "cancelled"


    fem_service._run_child = _cancel_child
    req_c = CalculateRequest(**_body)
    req_c.shaft.power_kW = float(_body["shaft"]["power_kW"]) + 0.987654321
    out5 = fem_service.run(req_c)
    ok([e.get("code") for e in out5.get("errors") or []] == ["fem_cancelled"],
       "取消 → errors[].code=fem_cancelled", out5.get("errors"))
    ok(out5.get("task", {}).get("state") == "cancelled", "取消任务 state=cancelled")

    print("=== 9) 缺口算挂 → ok=False（partial/failed）+ 结构化 errors ===")
    old_run_section = fem_service._run_section

    def _boom(sec, tmp_root):
        raise RuntimeError("模拟 gmsh 失败")

    fem_service._run_section = _boom
    try:
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            loc = fem_service._run_local(req)
    finally:
        fem_service._run_section = old_run_section
    ok(loc.get("ok") is False, "任一缺口失败 → ok=False（失败任务不显示完整成功）", loc.get("ok"))
    ok(loc.get("status") in ("failed", "partial"), "带 status（failed/partial）", loc.get("status"))
    ok(loc.get("errors") and loc["errors"][0].get("code") == "fem_section_failed",
       "errors[].code=fem_section_failed", loc.get("errors")[:1])
    ok(any(s.get("error") for s in loc.get("sections") or []), "失败缺口在 sections 里带 error 字段")
finally:
    fem_service._run_child = old_run_child
    fem_service.CACHE_DIR = old_cache
    _cache_tmp.cleanup()

print("=== 10) 任务表只留最近 50 条（内存看门狗，不是审计账本） ===")
ids = [fem_tasks.new_task("t").id for _ in range(60)]
ok(len(fem_tasks.snapshot()["tasks"]) <= fem_tasks.MAX_TASKS,
   "任务数受 MAX_TASKS 限制（≤ %d）" % fem_tasks.MAX_TASKS, len(fem_tasks.snapshot()["tasks"]))
ok(fem_tasks.get(ids[0]) is None, "最老的被挤掉", ids[0])
ok(fem_tasks.get(ids[-1]) is not None, "最新的还在")

print("=== 11) API：任务看板三端点 ===")
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
r = client.get("/api/fem/tasks")
j = r.json()
ok(r.status_code == 200 and "tasks" in j and "max_running" in j,
   "GET /api/fem/tasks → 200 且含 tasks/max_running", (r.status_code, list(j)[:5]))
ok(client.get("/api/fem/tasks/nosuchtask").status_code == 404, "GET /api/fem/tasks/{未知} → 404")
ok(client.post("/api/fem/tasks/nosuchtask/cancel").status_code == 404,
   "POST /api/fem/tasks/{未知}/cancel → 404")
tid = fem_tasks.new_task("fem").id
r3 = client.get("/api/fem/tasks/" + tid)
ok(r3.status_code == 200 and r3.json()["task_id"] == tid, "GET /api/fem/tasks/{id} 能查到")
r4 = client.post("/api/fem/tasks/%s/cancel" % tid)
ok(r4.status_code == 200 and r4.json()["task"]["state"] == "cancelled",
   "POST cancel 把 queued 任务置 cancelled", r4.json()["task"]["state"])

print()
print("门 50 汇总：断言 %d 条，失败 %d 条" % (checks, fail))
sys.exit(1 if fail else 0)
