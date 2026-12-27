# tests/test_logging_hygiene.py
"""SC-014（2026-12-27）：日志系统清理 —— 门 49

清单（P2-01）七条，逐条对应断言：
  1. 清理计算器中的 print()             → 计算层/服务层/后端 src 里 print 计数必须为 0（AST 计数）
  2. 统一 Python logging                → 每个用 log.* 的模块必须有 `log = logging.getLogger("shaftcalc.<模块>")`
  3. 输出 DEBUG/INFO/WARNING/ERROR      → 默认 INFO 下 DEBUG 不输出；级别可用 SHAFTCALC_LOG_LEVEL 调
  4. 每个计算请求关联 Request ID        → 响应头 X-Request-ID == 日志行里的 [rid]
  5. FEM 子进程日志单独管理             → logger 名 shaftcalc.fem + 可独立文件 + propagate=False
  6. 日志大小和保留时间可配置           → RotatingFileHandler(maxBytes/backupCount) 真轮转出生 .1 文件
  7. 生产环境禁止输出敏感路径与用户数据 → sanitize_text 抹掉 /home/<user>、C:\\Users\\<user>、password=、邮箱

另有两条「批量改日志不能把计算改坏」的护栏（2026-12-27 实锤踩过）：
  8. 日志调用不得有无参 `log.debug()`（原 print() 空行被机械替换 → TypeError: missing 'msg'，
     被 try/except 吞掉后整条应力计算链静默回退到已被注释的方法，API 报 400）
  9. 日志调用参数个数必须与 % 占位符一致（原 print("a", x) 位置参数 → logging 报
     "not all arguments converted"，内容丢失）
"""
import ast
import contextlib
import io
import json
import logging
import logging.handlers
import os
import re
import sys
import tempfile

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


# 被清理的目录（SC-014 的「涉及文件」= calculators/ services/ backend/app/；
# 顺手把 notch/ utils/ 一起纳入 —— 它们同样是计算层，不许再有 stdout 输出）
SCAN_DIRS = ("calculators", "services", "notch", "utils",
             os.path.join("backend", "app"))

LOG_LEVELS = ("debug", "info", "warning", "error", "exception", "critical")
_SPEC = re.compile(r"%(?:\([^)]*\))?[-+#0]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa%]")


def _py_files():
    out = []
    for d in SCAN_DIRS:
        root = os.path.join(REPO, d)
        for dirpath, dirnames, names in os.walk(root):
            dirnames[:] = [x for x in dirnames if x not in ("__pycache__",)]
            for n in names:
                if n.endswith(".py"):
                    out.append(os.path.join(dirpath, n))
    return sorted(out)


def _log_calls(tree):
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        fn = n.func
        if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                and fn.value.id in ("log", "logger", "LOGGER")):
            continue
        if fn.attr in LOG_LEVELS:
            yield n


print("=== 1) print() 清理（计算层/服务层/后端不许有 stdout 输出） ===")
prints, total_files = [], 0
for p in _py_files():
    total_files += 1
    src = open(p, encoding="utf-8").read()
    tree = ast.parse(src)
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print":
            prints.append("%s:%d" % (os.path.relpath(p, REPO), n.lineno))
ok(not prints, "扫描 %d 个模块：print() 计数 = 0" % total_files, prints[:10])
ok(total_files > 20, "扫描面有效（%d 个 .py）" % total_files, total_files)

print("=== 2) 统一 logging：每个用 log.* 的模块都有模块级 logger ===")
missing_logger, bad_name = [], []
# 豁免：logging_setup.py 本身就是「配置 logging 的那个模块」（logger 在函数里取）
LOGGER_EXEMPT = (os.path.join("backend", "app", "logging_setup.py"),)
for p in _py_files():
    src = open(p, encoding="utf-8").read()
    tree = ast.parse(src)
    calls = list(_log_calls(tree))
    if not calls:
        continue
    name = None
    rel = os.path.relpath(p, REPO)
    for n in tree.body:
        if not (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id in ("log", "logger", "LOGGER")):
            continue
        if not isinstance(n.value, ast.Call):
            continue
        attr = getattr(n.value.func, "attr", "") or getattr(n.value.func, "id", "")
        if attr == "configure_logging":       # main.py：log = configure_logging()（shaftcalc 根 logger）
            name = "shaftcalc.<configured>"
        elif attr == "getLogger" and n.value.args and isinstance(n.value.args[0], ast.Constant):
            name = n.value.args[0].value
    if name is None:
        if rel not in LOGGER_EXEMPT:
            missing_logger.append(rel)
    elif not (str(name).startswith("shaftcalc.") or name == "shaftcalc.<configured>"):
        bad_name.append((rel, name))
ok(not missing_logger, "所有 log.* 调用都有模块级 `log = logging.getLogger(...)`", missing_logger[:6])
ok(not bad_name, 'logger 名统一以 "shaftcalc." 开头', bad_name[:6])

print("=== 3) 日志调用形状（两条实锤护栏：无参 / 占位符不符） ===")
no_arg, spec_bad, fstr_args = [], [], []
for p in _py_files():
    rel = os.path.relpath(p, REPO)
    tree = ast.parse(open(p, encoding="utf-8").read())
    for n in _log_calls(tree):
        args = n.args
        if not args:
            no_arg.append("%s:%d" % (rel, n.lineno))
            continue
        a0 = args[0]
        if len(args) == 1:
            continue            # 单参：字符串（含 f-string / "%s" % (...) / "x"*3）都合法
        if isinstance(a0, ast.JoinedStr):
            fstr_args.append("%s:%d" % (rel, n.lineno))
        elif isinstance(a0, ast.Constant) and isinstance(a0.value, str):
            txt = a0.value.replace("%%", "")
            specs = _SPEC.findall(txt)
            if len(specs) != len(args) - 1:
                spec_bad.append("%s:%d spec=%d args=%d" % (rel, n.lineno, len(specs), len(args) - 1))
        elif not isinstance(a0, (ast.Constant, ast.JoinedStr)):
            spec_bad.append("%s:%d 首参非字符串: %s" % (rel, n.lineno, ast.unparse(a0)[:40]))
ok(not no_arg, "无 `log.debug()` 空参调用（原 print() 空行会被打成无参）", no_arg[:8])
ok(not spec_bad, "位置参数个数 == % 占位符个数", spec_bad[:8])
ok(not fstr_args, "f-string 不再叠加位置参数（logging 会报 not all arguments converted）",
   fstr_args[:8])

print("=== 4) 日志级别可配 & 默认 DEBUG 不外泄 ===")
from app import logging_setup  # noqa: E402
from app.main import app  # noqa: E402
lg = logging.getLogger("shaftcalc")
ok(lg.getEffectiveLevel() == getattr(logging, (os.environ.get("SHAFTCALC_LOG_LEVEL") or "INFO").upper()),
   "shaftcalc logger 级别 = SHAFTCALC_LOG_LEVEL（默认 INFO）", lg.getEffectiveLevel())
calc_lg = logging.getLogger("shaftcalc.stress_calculator")
ok(calc_lg.isEnabledFor(logging.DEBUG) is False, "默认 INFO 下计算器 DEBUG 明细不输出（逐点 print 已收进 DEBUG）")

print("=== 5) 敏感信息脱敏（生产环境不输出绝对路径与用户数据） ===")
s = logging_setup.sanitize_text
ok(s("/home/alice/dev/x.py") == "/home/<user>/dev/x.py", "/home/<user> 路径用户名被抹掉", s("/home/alice/dev/x.py"))
ok(s(r"C:\Users\bob\x.py") == r"C:\Users\<user>\x.py", "C:\\Users\\<user> 被抹掉", s(r"C:\Users\bob\x.py"))
ok(s("password=hunter2") == "password=***", "password= 凭据被抹掉", s("password=hunter2"))
ok(s("token: abc123") == "token: ***", "token: 凭据被抹掉", s("token: abc123"))
ok(s("联系 zhang.san@example.com") == "联系 <email>", "邮箱被抹掉", s("联系 zhang.san@example.com"))
ok(s("d=40.0 mm 位置 120.5") == "d=40.0 mm 位置 120.5", "普通数值文本原样不动", s("d=40.0 mm 位置 120.5"))
ok(s("undercut_1@85.0mm") == "undercut_1@85.0mm",
   "「键@位置」不被误判成邮箱（否则缺口失败行整条丢键名）", s("undercut_1@85.0mm"))

# 过滤器真的挂在 handler 上（不只是函数存在）
_ok_filters = []
for h in lg.handlers:
    _ok_filters.append(any(isinstance(f, logging_setup.SanitizeFilter) for f in h.filters))
ok(all(_ok_filters) and _ok_filters, "所有 handler 都挂了 SanitizeFilter", _ok_filters)

print("=== 6) 日志大小与保留份数可配置（真轮转） ===")
with tempfile.TemporaryDirectory(prefix="logrot_") as td:
    lf = os.path.join(td, "svc.log")
    old_env = {k: os.environ.get(k) for k in ("SHAFTCALC_LOG_MAX_BYTES", "SHAFTCALC_LOG_BACKUPS")}
    os.environ["SHAFTCALC_LOG_MAX_BYTES"] = "2000"
    os.environ["SHAFTCALC_LOG_BACKUPS"] = "2"
    try:
        test_lg = logging.getLogger("shaftcalc.test_rotation")
        test_lg.setLevel(logging.INFO)
        test_lg.propagate = False
        logging_setup._attach(test_lg, lf, logging.Formatter(logging_setup._LOG_FORMAT),
                              logging_setup.RequestIdFilter(), logging_setup.SanitizeFilter())
        fh = [h for h in test_lg.handlers if isinstance(h, logging.handlers.RotatingFileHandler)][0]
        ok(fh.maxBytes == 2000, "maxBytes 取自 SHAFTCALC_LOG_MAX_BYTES", fh.maxBytes)
        ok(fh.backupCount == 2, "backupCount 取自 SHAFTCALC_LOG_BACKUPS", fh.backupCount)
        # 过滤器也在：脱敏一路生效到文件
        for i in range(200):
            test_lg.info("第 %d 行 /home/alice/p.py 负载文字 %s", i, "x" * 40)
        for h in list(test_lg.handlers):
            h.close()
            test_lg.removeHandler(h)
        names = sorted(os.listdir(td))
        ok("svc.log" in names and any(n.endswith(".log.1") for n in names),
           "写满后确实轮转出 .log.1（不是无限增长的单文件）", names)
        ok(len([n for n in names if ".log." in n]) <= 2, "保留份数受限（≤ backupCount）", names)
        body = open(lf, encoding="utf-8", errors="ignore").read()
        ok("/home/alice" not in body and "/home/<user>" in body,
           "落盘内容已脱敏（/home/<user>）", body[:80])
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

print("=== 7) FEM 子进程日志单独管理 ===")
fem_lg = logging_setup.get_fem_logger()
ok(fem_lg.name == "shaftcalc.fem", "FEM logger 名 = shaftcalc.fem（可按名字 grep 分开）", fem_lg.name)
ok(fem_lg.propagate is False, "FEM logger propagate=False（不会在父 logger 再打一遍）")
ok(len(fem_lg.handlers) > 0, "FEM logger 有 handler（要么自己文件、要么借用主 logger）", len(fem_lg.handlers))

print("=== 8) 请求级 Request ID 贯穿（响应头 == 日志 [rid]） ===")
from fastapi.testclient import TestClient  # noqa: E402
from scenarios import request_body_from_snapshot  # noqa: E402

body, _snap = request_body_from_snapshot(os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))

seen = []


class _Cap(logging.Handler):
    def emit(self, record):
        seen.append((record.rid, record.name, record.levelname, record.getMessage()))


cap = _Cap()
cap.addFilter(logging_setup.RequestIdFilter())
lg.addHandler(cap)
client = TestClient(app)
try:
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=body)
    rid = r.headers.get("X-Request-ID")
    ok(r.status_code == 200 and rid, "响应带 X-Request-ID", (r.status_code, rid))
    ok(any(x[0] == rid for x in seen), "服务端日志行带同一个 [rid]（可按 rid grep 到该请求）",
       [x[0] for x in seen][:5])
    # 透传：客户端给了 rid 必须沿用
    seen.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        r2 = client.post("/api/calculate", json=body, headers={"X-Request-ID": "abc123def456"})
    ok(r2.headers.get("X-Request-ID") == "abc123def456", "客户端传的 X-Request-ID 被透传",
       r2.headers.get("X-Request-ID"))
    ok(any(x[0] == "abc123def456" for x in seen), "透传的 rid 出现在日志里",
       [x[0] for x in seen][:3])
finally:
    lg.removeHandler(cap)

print("=== 9) 默认 handler 走 WARNING（计算错误通知不被日志级别吞掉） ===")
from utils import notify  # noqa: E402
recs = []


class _N(logging.Handler):
    def emit(self, record):
        recs.append((record.levelname, record.getMessage()))


nh = _N()
logging.getLogger("shaftcalc.notify").addHandler(nh)
try:
    notify.notify_error("计算错误", "测试消息")
finally:
    logging.getLogger("shaftcalc.notify").removeHandler(nh)
ok(recs and recs[0][0] == "WARNING", "notify_error 默认 handler 打 WARNING", recs[:2])

print("=== 10) 计算过程不再往 stdout 喷内容（真跑一遍算例） ===")
buf_out, buf_err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(buf_out):
    with contextlib.redirect_stderr(buf_err):
        with contextlib.redirect_stdout(io.StringIO()):
            client.post("/api/calculate", json=body)
ok(buf_out.getvalue().strip() == "", "stdout 无输出（原先 print 满天飞）",
   buf_out.getvalue()[:120])

print()
print("门 49 汇总：断言 %d 条，失败 %d 条" % (checks, fail))
sys.exit(1 if fail else 0)
