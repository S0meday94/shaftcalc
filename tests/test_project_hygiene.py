# tests/test_project_hygiene.py
"""P2 项目卫生：部署配置 / 安装文档 / 脚本语法（2026-12-27，门 35）

验收标准（用户评审 P2）：
  · 项目可以在新服务器复现部署 → deploy/ 模板（systemd/Caddy）+ bootstrap_server.sh（可干跑）；
  · 新开发者可以独立搭建 → 根 README（环境/依赖/运行/测试/部署/口径/文档索引）+ deploy/README；
  · 日志/临时文件整理 → .gitignore 覆盖日志与缓存；文档写明日志/临时目录/缓存位置。
本门只做**静态 + 干跑**（不装包、不改 systemd、不跑仿真）。
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def read(rel):
    p = os.path.join(REPO, rel)
    return open(p, encoding="utf-8").read() if os.path.isfile(p) else ""


def main():
    # ---------- 1. 必备文件 ----------
    for rel in ("README.md", "deploy/README.md", "deploy/shaftcalc.service",
                "deploy/Caddyfile.shaftcalc", "scripts/bootstrap_server.sh",
                "scripts/deploy_shaftcalc.sh", "tests/run_all.sh", "tests/run_fem.sh",
                "docs/数值比较规则.md", "docs/FEM环境与验证算例.md",
                "docs/DIN743公式与代码映射表.md",
                "backend/app/logging_setup.py"):
        ok(os.path.isfile(os.path.join(REPO, rel)), f"存在 {rel}")

    # ---------- 2. 部署模板关键指令 ----------
    unit = read("deploy/shaftcalc.service")
    for kw in ("WorkingDirectory=__PROJ__/backend", "ExecStart=__VENV__/bin/python",
               "uvicorn app.main:app", "Restart=always", "MemoryMax=", "User=ubuntu",
               "--workers 1", "__PORT__"):
        ok(kw in unit, f"systemd 模板含 {kw}")
    caddy = read("deploy/Caddyfile.shaftcalc")
    for kw in ("handle_path /shaftcalc/*", "path /api/*", "reverse_proxy 127.0.0.1:8010",
               "root * /var/www/shaftcalc", "file_server"):
        ok(kw in caddy, f"Caddy 片段含 {kw}")

    # ---------- 3. 脚本语法（bash -n） ----------
    for rel in ("scripts/bootstrap_server.sh", "scripts/deploy_shaftcalc.sh",
                "tests/run_all.sh", "tests/run_fem.sh",
                "tests/regen_golden.sh"):
        p = os.path.join(REPO, rel)
        r = subprocess.run(["bash", "-n", p], capture_output=True, text=True)
        ok(r.returncode == 0, f"bash -n {rel} 语法通过", (r.stderr or "")[:120])

    # ---------- 4. bootstrap 干跑（不写任何东西） ----------
    r = subprocess.run(["bash", os.path.join(REPO, "scripts/bootstrap_server.sh"), "--dry-run"],
                       capture_output=True, text=True, cwd=REPO, timeout=60)
    out = (r.stdout or "") + (r.stderr or "")
    ok(r.returncode == 0, "bootstrap_server.sh --dry-run 退出码 0", out[-160:])
    for kw in ("[dry]", "systemd", "deploy_shaftcalc.sh", "curl -fsS"):
        ok(kw in out, f"bootstrap 干跑输出含 {kw}")

    # ---------- 5. README 可让新开发者独立搭建 ----------
    rd = read("README.md")
    ok(len(rd) > 2500, "README 有实质内容（>2500 字符）", len(rd))
    for kw in ("DIN 743", "requirements.txt", "run_all.sh", "run_fem.sh",
               "X-Request-ID", "deploy/README.md", "Python 3.12", "docs/数值比较规则.md",
               "journalctl"):
        ok(kw in rd, f"README 含 {kw}")
    dep = read("deploy/README.md")
    for kw in ("python3.12", "calculix-ccx", "xvfb", "Caddyfile.shaftcalc",
               "deploy_shaftcalc.sh", "journalctl", "SHAFTCALC_LOG_FILE"):
        ok(kw in dep, f"deploy/README 含 {kw}")

    # ---------- 6. 日志/临时文件整理 ----------
    gi = read(".gitignore")
    for kw in ("__pycache__/", ".pytest_cache/", "*.log", "logs/"):
        ok(kw in gi, f".gitignore 覆盖 {kw}")
    # 临时目录清理：FEM 相关函数不再裸 mkdtemp 后无清理（有 TemporaryDirectory 或 rmtree/finally）
    for rel in ("backend/app/fem_service.py", "backend/app/fem_shaft.py"):
        t = read(rel)
        ok(("shutil.rmtree" in t) or ("TemporaryDirectory" in t),
           f"{rel} 有临时目录清理（rmtree/TemporaryDirectory）")
    hz = read("backend/app/fem_shaft.py")
    ok("TemporaryDirectory(prefix=\"shaft3d_\")" in hz, "fem_shaft._run_local 用 TemporaryDirectory 管临时目录")
    # 日志配置：request_id + 轮转
    lg = read("backend/app/logging_setup.py")
    for kw in ("request_id_var", "RotatingFileHandler", "SHAFTCALC_LOG_FILE",
               "SHAFTCALC_LOG_LEVEL", "RequestIdFilter"):
        ok(kw in lg, f"logging_setup 含 {kw}")
    m = read("backend/app/main.py")
    ok("X-Request-ID" in m and "log.exception" in m, "main.py 注入 X-Request-ID 且异常走 log.exception")
    ok("type(exc).__name__" not in m, "main.py 不再把异常类名写进响应体")

    print(f"\n[项目卫生/部署文档] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
