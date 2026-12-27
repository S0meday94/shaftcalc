# tests/test_local_launcher.py
"""门 54（2026-12-27）：本地一键启动器（run.sh / run_local.py / run.bat）

方案：docs/本地一键运行_方案v1_20261227.md。
本门**自起被测服务**（随机端口 + 临时数据目录 + 清掉所有 SHAFTCALC_* 重定向 env），
断言的是「一个本地端口上真的能跑出页面 + API」：

  1. run_local.py --check 退出 0，打印版本与功能矩阵；--core-only 不看 FEM 能力
  2. 起服务后 GET /api/health 200 且 version == app.main.SERVICE_VERSION
  3. GET / 返回 index.html（含 <title>）；GET /app.js 200 且是相对路径 api（本地同源成立）
  4. POST /api/calculate 一个迷你工况 ⇒ ok=true，result_id 12 位 hex
  5. 报告落在「--data 指定的临时目录/reports」（证明 env 注入在 import app.main 之前生效），
     日志落在「临时目录/logs/backend.log」
  6. 端口被占用时自动换号，横幅里写明；换号后 /api/health 仍然 200
  7. run.sh 静态：set -euo pipefail / 调 run_local.py / "$@" 有引号 / 无 /home/ubuntu 硬编码 / 可执行
  8. run.bat 静态：chcp 65001 / 装 requirements.txt / 调 run_local.py
  9. .gitignore 覆盖 .venv/ 与 .local/；README 有 `bash run.sh`
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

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


LAUNCHER = os.path.join(REPO, "run_local.py")
# 会被 run_all.sh / 部署脚本 export 出去的 env：本门必须清掉，才能证明 run_local.py 自己注入了本地目录
_STRIP_ENV = ("SHAFTCALC_REPORT_DIR", "SHAFTCALC_REPORT_KEEP", "SHAFTCALC_REPORT_STORE",
              "SHAFTCALC_FEM_CACHE_DIR", "SHAFTCALC_FEM3D_CACHE_DIR", "SHAFTCALC_LOG_FILE",
              "SHAFTCALC_MAX_CONCURRENT_CALC", "SHAFTCALC_RATE_LIMIT_PER_MIN",
              "SHAFTCALC_FRONTEND_DIR", "SHAFTCALC_BASIC_AUTH", "SHAFTCALC_MAX_BODY_BYTES",
              "SHAFTCALC_FEM_MAX_RUNNING", "SHAFTCALC_LOG_LEVEL", "SHAFTCALC_LOG_SANITIZE")


def _clean_env():
    env = os.environ.copy()
    for k in _STRIP_ENV:
        env.pop(k, None)
    return env


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=15 if timeout is None else timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def _post_json(url, body, timeout=120):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:                    # 4xx/5xx 也要能拿到 body
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


class Served:
    """起一个 run_local.py 子进程，把 stdout/stderr 收进 self.lines（横幅要断言）。"""

    def __init__(self, args, data_dir):
        self.lines = []
        self.proc = subprocess.Popen(
            [sys.executable, LAUNCHER] + args, cwd=REPO, env=_clean_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.t = threading.Thread(target=self._pump, daemon=True)
        self.t.start()
        self.data_dir = data_dir

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.append(line.rstrip("\n"))

    def text(self):
        return "\n".join(self.lines)

    def wait_health(self, port, timeout=90):
        url = "http://127.0.0.1:%d/api/health" % port
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:              # 进程已退出 ⇒ 不用再等
                return None
            try:
                st, body = _get(url, timeout=3)
                if st == 200:
                    return json.loads(body)
            except Exception:
                time.sleep(0.4)
        return None

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)


from app.main import SERVICE_VERSION  # noqa: E402
from scenarios import request_body_from_snapshot  # noqa: E402

body, _snap = request_body_from_snapshot(
    os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))
TMP = tempfile.mkdtemp(prefix="shaftcalc_local_")
DATA = os.path.join(TMP, "data")
served = None
served2 = None

try:
    # ------------------------------------------------------------------ 1) --check
    print("=== 1) run_local.py --check（不启动服务，只自检） ===")
    r = subprocess.run([sys.executable, LAUNCHER, "--check"], cwd=REPO, env=_clean_env(),
                       capture_output=True, text=True, timeout=180)
    ok(r.returncode == 0, "--check 退出码 0", r.returncode)
    ok("自检通过" in r.stdout, "--check 打印「自检通过」", r.stdout[-200:])
    ok(SERVICE_VERSION in r.stdout, "--check 打印服务版本 %s" % SERVICE_VERSION)
    ok("功能" in r.stdout and "gmsh" in r.stdout, "--check 打印功能矩阵（gmsh/ccx/PyVista）")
    ok(not os.path.isdir(DATA), "--check 不创建数据目录（纯只读）")

    r2 = subprocess.run([sys.executable, LAUNCHER, "--check", "--core-only"], cwd=REPO,
                        env=_clean_env(), capture_output=True, text=True, timeout=180)
    ok(r2.returncode == 0, "--check --core-only 退出码 0", r2.returncode)
    ok("gmsh" not in r2.stdout, "--core-only 跳过 FEM 探活（不出现 gmsh 行）", r2.stdout[-200:])

    # ------------------------------------------------------------------ 2) 起服务
    print("\n=== 2) 随机端口起服务：/api/health ===")
    port = _free_port()
    served = Served(["--port", str(port), "--data", DATA, "--no-browser"], DATA)
    h = served.wait_health(port)
    ok(h is not None, "服务起来了，GET /api/health 200", served.text()[-600:])
    ok(isinstance(h, dict) and h.get("version") == SERVICE_VERSION,
       "health.version == SERVICE_VERSION（%s）" % SERVICE_VERSION, h)
    ok(isinstance(h, dict) and h.get("ok") is True, "health.ok == true", h)
    ok("页面" in served.text() and ("127.0.0.1:%d" % port) in served.text(),
       "横幅打印页面 URL", served.text()[-600:])
    ok("数据" in served.text() and DATA in served.text(), "横幅打印本地数据目录", served.text()[-600:])

    # ------------------------------------------------------------------ 3) 页面与静态资源
    print("\n=== 3) 同端口出前端（静态挂载 + 相对 api 路径） ===")
    st, html = _get("http://127.0.0.1:%d/" % port)
    ok(st == 200 and "<title>" in html, "GET / 返回 index.html（含 <title>）", st)
    st, js = _get("http://127.0.0.1:%d/app.js" % port)
    ok(st == 200 and 'API = "api"' in js.replace("'", '"'),
       "GET /app.js 200 且 API 是相对路径", st)

    # ------------------------------------------------------------------ 4) 真算一次
    print("\n=== 4) POST /api/calculate（迷你工况 S1） ===")
    st, j = _post_json("http://127.0.0.1:%d/api/calculate" % port, body)
    ok(st == 200 and j.get("ok") is True, "计算 200 / ok=true", (st, str(j)[:200]))
    prov = ((j.get("meta") or {}).get("provenance") or {})
    rid = prov.get("result_id", "")
    ok(bool(re.fullmatch(r"[0-9a-f]{12}", rid or "")), "result_id 12 位 hex", rid)

    # ------------------------------------------------------------------ 5) 落盘位置
    print("\n=== 5) 本地数据落在 --data 目录（隔离 ~/.cache 与线上目录） ===")
    rep = os.path.join(DATA, "reports", (rid or "x") + ".json")
    ok(os.path.isfile(rep), "报告落在 <data>/reports/<result_id>.json", rep)
    if os.path.isfile(rep):
        with open(rep, encoding="utf-8") as f:
            rj = json.load(f)
        ok(rj.get("format") == "shaftcalc-report/1", "报告 format == shaftcalc-report/1",
           rj.get("format"))
    lg = os.path.join(DATA, "logs", "backend.log")
    ok(os.path.isfile(lg) and os.path.getsize(lg) > 0, "日志落在 <data>/logs/backend.log", lg)
    for sub in ("fem_cache", "fem3d_cache"):
        ok(os.path.isdir(os.path.join(DATA, sub)), "创建 <data>/%s" % sub)

    # ------------------------------------------------------------------ 6) 端口占用自动换号
    print("\n=== 6) 端口被占用 → 自动换号 ===")
    base = None
    blocker = None
    for cand in range(18000, 18500):
        try:
            s = socket.socket()
            s.bind(("127.0.0.1", cand))
        except OSError:
            continue
        try:                                # cand 已占；再确认 cand+1 是空的
            s2 = socket.socket()
            s2.bind(("127.0.0.1", cand + 1))
            s2.close()
            base, blocker = cand, s          # s 保持 bind 状态 = 端口被占
            break
        except OSError:
            s.close()
            continue
    ok(base is not None, "找到一对相邻空闲端口用于测试", base)
    if base is not None:
        DATA2 = os.path.join(TMP, "data2")
        served2 = Served(["--port", str(base), "--data", DATA2, "--no-browser"], DATA2)
        h2 = served2.wait_health(base + 1, timeout=90)
        ok(h2 is not None, "被占后服务起在 %d（http 200）" % (base + 1), served2.text()[-500:])
        ok("被占用" in served2.text() and str(base + 1) in served2.text(),
           "横幅写明「%d 被占用 → 自动改用 %d」" % (base, base + 1), served2.text()[-500:])
        served2.stop()
        served2 = None
        if blocker is not None:
            blocker.close()

    # ------------------------------------------------------------------ 7) run.sh 静态
    print("\n=== 7) run.sh 静态检查（可移植 / 引号 / 幂等） ===")
    sh_path = os.path.join(REPO, "run.sh")
    ok(os.path.isfile(sh_path), "run.sh 存在")
    if os.path.isfile(sh_path):
        sh = open(sh_path, encoding="utf-8").read()
        ok(os.access(sh_path, os.X_OK), "run.sh 有可执行位")
        ok("set -euo pipefail" in sh, "run.sh 有 set -euo pipefail")
        ok("run_local.py" in sh, "run.sh 调 run_local.py")
        ok('${ARGS[@]+"${ARGS[@]}"}' in sh,
           "run.sh 把参数带引号透传给 run_local.py（ARGS 数组）")
        ok("FEM_FLAG=1; continue" in sh,
           "--fem 由 run.sh 自己消费，不再透传给 run_local.py")
        ok("/home/ubuntu" not in sh, "run.sh 无 /home/ubuntu 硬编码（可移植）")
        ok("requirements.txt" in sh, "run.sh 装 backend/requirements.txt")
        ok(".venv/bin/python" in sh, "run.sh 用 .venv/bin/python（不依赖 activate）")
        ok("PIP_ARGS" in sh and "tuna" in sh, "run.sh 默认国内镜像（可 PIP_ARGS 覆盖）")
        ok("python3.12" in sh or "3, 12" in sh, "run.sh 检查 Python >= 3.12")
        ok("--fem" in sh and "--core-only" in sh, "run.sh 有 --fem / --core-only 两个依赖范围开关")
        ok("不使用" in sh and "使用" in sh and "read -r" in sh,
           "run.sh 会交互提问「要不要 FEM 功能」（1 不使用 / 2 使用）")
        ok(".venv-viz" in sh and "requirements-viz.txt" in sh,
           "run.sh 在 FEM 分支建云图 venv（.venv-viz + requirements-viz.txt）")
        ok("calculix-ccx" in sh, "run.sh 在 FEM 分支处理 ccx（有 sudo 就装，否则给命令）")
        ok("femchoice" in sh or "write-choice" in sh, "run.sh 记住 FEM 选择（write-choice）")
        # bash 语法自检（不执行）
        syn = subprocess.run(["bash", "-n", sh_path], capture_output=True, text=True)
        ok(syn.returncode == 0, "bash -n 语法检查通过", syn.stderr[-300:])

    # ------------------------------------------------------------------ 7b) 依赖判据（两脚本共用的唯一一份）
    print("\n=== 7b) scripts/local_env.py（run.sh / run.bat 共用依赖判据 + FEM 选择） ===")
    env_py = os.path.join(REPO, "scripts", "local_env.py")
    ok(os.path.isfile(env_py), "scripts/local_env.py 存在")
    if os.path.isfile(env_py):
        stamp = os.path.join(TMP, "reqstamp")
        choice = os.path.join(TMP, "femchoice")
        r0 = subprocess.run([sys.executable, env_py, "need", "--core-only", "--stamp", stamp,
                             "--choice", choice], capture_output=True, text=True, timeout=120)
        ok(r0.returncode == 0 and "stamp" in r0.stdout,
           "没有 stamp ⇒ need 退出 0（要装）", (r0.returncode, r0.stdout.strip()))
        w = subprocess.run([sys.executable, env_py, "write-stamp", "--stamp", stamp],
                           capture_output=True, text=True, timeout=120)
        ok(w.returncode == 0 and os.path.isfile(stamp), "write-stamp 写出 stamp 文件", w.returncode)
        stxt = open(stamp, encoding="utf-8").read() if os.path.isfile(stamp) else ""
        ok("req_sha256=" in stxt and ";py=Python " in stxt,
           "stamp 含 req_sha256 与解释器版本", stxt.strip()[:120])
        ok("fem" not in stxt and "core_only" not in stxt,
           "stamp 不含 FEM 开关（与 .femchoice 分开，切开关不重装核心包）", stxt.strip()[:120])
        r1 = subprocess.run([sys.executable, env_py, "need", "--core-only", "--stamp", stamp,
                             "--choice", choice], capture_output=True, text=True, timeout=120)
        ok(r1.returncode == 1, "stamp 一致且核心可导入 ⇒ need 退出 1（跳过安装）",
           (r1.returncode, r1.stdout.strip()))
        # FEM 选择：单独一份文件，1/0 都要能取回
        c1 = subprocess.run([sys.executable, env_py, "write-choice", "--fem", "--choice", choice],
                            capture_output=True, text=True, timeout=120)
        ok(c1.returncode == 0 and os.path.isfile(choice), "write-choice --fem 写出选择文件", c1.returncode)
        g1 = subprocess.run([sys.executable, env_py, "choice", "--choice", choice],
                            capture_output=True, text=True, timeout=120)
        ok(g1.stdout.strip() == "1", "choice 取回 = 1（使用 FEM）", g1.stdout.strip())
        subprocess.run([sys.executable, env_py, "write-choice", "--core-only", "--choice", choice],
                       capture_output=True, text=True, timeout=120)
        g0 = subprocess.run([sys.executable, env_py, "choice", "--choice", choice],
                            capture_output=True, text=True, timeout=120)
        ok(g0.stdout.strip() == "0", "choice 取回 = 0（不使用 FEM）", g0.stdout.strip())
        r2 = subprocess.run([sys.executable, env_py, "need", "--stamp", stamp,
                             "--choice", choice], capture_output=True, text=True, timeout=120)
        ok(r2.returncode == 1, "不带开关时按已存选择(0)判定 ⇒ 也跳过安装",
           (r2.returncode, r2.stdout.strip()))
        pin = subprocess.run([sys.executable, env_py, "pin"], capture_output=True, text=True, timeout=120)
        # 注释里提到 gmsh 是正常的（requirements.txt 的说明文字）；只要求「gmsh== 那条包行」被去掉
        pin_lines = [l.strip() for l in pin.stdout.splitlines()]
        ok(not any(l.startswith("gmsh") for l in pin_lines)
           and any(l.startswith("fastapi==") for l in pin_lines),
           "pin 输出去掉 gmsh 包行、保留核心包", pin_lines[-8:])
        gp = subprocess.run([sys.executable, env_py, "gmsh-pin"], capture_output=True, text=True, timeout=120)
        ok(gp.stdout.strip().startswith("gmsh=="), "gmsh-pin 给出钉版那一行", gp.stdout.strip())

    # ------------------------------------------------------------------ 8) run.bat 静态
    print("\n=== 8) run.bat 静态检查（Windows） ===")
    bat_path = os.path.join(REPO, "run.bat")
    ok(os.path.isfile(bat_path), "run.bat 存在")
    if os.path.isfile(bat_path):
        bat = open(bat_path, encoding="utf-8", errors="replace").read()
        ok("chcp 65001" in bat, "run.bat 设 UTF-8 代码页")
        ok("run_local.py" in bat, "run.bat 调 run_local.py")
        ok("requirements.txt" in bat, "run.bat 装 requirements.txt")
        ok(r".venv\Scripts\python.exe" in bat, "run.bat 用 .venv\\Scripts\\python.exe")
        ok("--fem" in bat and "--core-only" in bat, "run.bat 有 --fem / --core-only 开关")
        ok("set /p ANS=" in bat and "不使用" in bat, "run.bat 也会问「要不要 FEM 功能」")
        ok(".venv-viz" in bat and "requirements-viz.txt" in bat,
           "run.bat 在 FEM 分支建云图 venv")
        # 2026-12-27 实锤：.bat 存成 LF，Windows cmd 会把行切断 → 'ho' 不是内部或外部命令
        raw = open(bat_path, "rb").read()
        crlf = raw.count(b"\r\n")
        ok(crlf > 0 and raw.count(b"\n") == crlf,
           "run.bat 是 CRLF 行尾（LF-only 会让 cmd 把行切断）", (crlf, raw.count(b"\n")))
        ok(not raw.startswith(b"\xef\xbb\xbf"),
           "run.bat 无 UTF-8 BOM（BOM 会让第一行 @echo off 失效）", raw[:6])
        ga_path = os.path.join(REPO, ".gitattributes")
        ga = open(ga_path, encoding="utf-8").read() if os.path.isfile(ga_path) else ""
        ok("*.bat -text" in ga, ".gitattributes 固定 .bat 为 CRLF（-text 不做换行转换）", ga[:80])

    # ------------------------------------------------------------------ 9) 忽略项与文档
    print("\n=== 9) .gitignore 与 README ===")
    gi = open(os.path.join(REPO, ".gitignore"), encoding="utf-8").read()
    ok(".venv/" in gi, ".gitignore 忽略 .venv/")
    ok(".local/" in gi, ".gitignore 忽略 .local/")
    ok(".venv-viz/" in gi, ".gitignore 忽略 .venv-viz/（云图 venv）")
    rd = open(os.path.join(REPO, "README.md"), encoding="utf-8").read()
    ok("bash run.sh" in rd, "README 写了 `bash run.sh`")
    ok("run_local.py" in rd, "README 提到 run_local.py")
finally:
    if served2 is not None:
        served2.stop()
    if served is not None:
        served.stop()
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("门 54 汇总：断言 %d 条，失败 %d 条" % (checks, fail))
sys.exit(1 if fail else 0)
