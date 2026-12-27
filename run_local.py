#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""shaftcalc 本地一键启动器 —— **一个端口**同时提供前端页面（`frontend/`）与 API（`/api/*`）。

设计见 `docs/本地一键运行_方案v1_20261227.md`：

· **不改 `backend/app/main.py` / `calculators/` 任何一行**：本地跑的就是线上那份计算代码。
  `main.py` 已在根路径挂载 `StaticFiles(frontend, html=True)`，前端 `app.js` 用相对路径
  `API = "api"`，所以本地单端口起 uvicorn 即可，前端零改动。
· **env 必须在 `import app.main` 之前设**：`_FRONTEND_DIR` / FEM 缓存目录 / 报告目录 / 日志
  都是**模块级常量**，导入时读一次，之后再改不生效（与 gear_thermal `jobs.py` 同一个坑）。
· 本地数据（报告 / FEM 缓存 / 日志）默认落在 `<repo>/.local/`（`.gitignore` 已排除），
  不污染 `~/.cache`，也不碰线上 `/home/ubuntu/shaftcalc`。
· 启动前先探一次功能矩阵（gmsh / ccx / PyVista venv），缺哪个就明说哪个页面不可用，
  **照常启动**（核心计算链只需要 7 个纯 Python 包）。

用法::

    python run_local.py                    # → http://127.0.0.1:8010/ ，自动开浏览器
    python run_local.py --port 9000        # 换端口（被占会自动往后找）
    python run_local.py --no-browser       # 不开浏览器
    python run_local.py --host 0.0.0.0     # 允许局域网其它机器访问（默认只本机）
    python run_local.py --check            # 只自检（解释器/依赖/目录/功能矩阵），不启动
    python run_local.py --core-only        # 跳过 FEM 相关探活（不看 gmsh/ccx）
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
DEFAULT_DATA = ROOT / ".local"
DEFAULT_PORT = 8010
PORT_TRIES = 20          # 老端口被占：向后最多找 20 个
DEFAULT_PVPY = "/home/ubuntu/.hermes/venvs/pyvista/bin/python"   # 线上服务器那台的路径（本地找不到就用它兜底）


def _resolve_pvpy() -> str:
    """云图渲染 venv 的解释器：env 显式指定 > 本地 run.sh 建的 .venv-viz > 线上默认路径。"""
    cands = []
    if os.environ.get("SHAFTCALC_PVPY"):
        cands.append(os.environ["SHAFTCALC_PVPY"])
    cands += [str(ROOT / ".venv-viz" / "bin" / "python"),
              str(ROOT / ".venv-viz" / "Scripts" / "python.exe"),
              DEFAULT_PVPY]
    for c in cands:
        if Path(c).exists():
            return c
    return ""


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="DIN 743 轴校核 —— 本地一键启动（前端页面 + HTTP API 同端口）")
    ap.add_argument("--host", default="127.0.0.1",
                    help="监听地址，默认 127.0.0.1（只本机可访问）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT,
                    help="监听端口，默认 %d；被占用则自动往后找" % DEFAULT_PORT)
    ap.add_argument("--data", default=None,
                    help="本地数据目录（reports / fem_cache / logs），默认 <repo>/.local")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    ap.add_argument("--check", action="store_true",
                    help="只自检（依赖 / 目录 / 功能矩阵）并退出，不启动服务")
    ap.add_argument("--core-only", action="store_true",
                    help="跳过 FEM 相关探活（不看 gmsh / ccx / PyVista）")
    return ap.parse_args()


# ---------------------------------------------------------------- 目录与环境变量

def _prepare_env(data_dir: Path, core_only: bool) -> None:
    """把本地数据目录写进 env。

    ⚠️ 必须在 import app.main 之前调用（模块级常量只读一次）。
    用 setdefault：外部已显式指定（比如测试）时不覆盖。
    """
    os.environ.setdefault("SHAFTCALC_REPORT_DIR", str(data_dir / "reports"))
    os.environ.setdefault("SHAFTCALC_FEM_CACHE_DIR", str(data_dir / "fem_cache"))
    os.environ.setdefault("SHAFTCALC_FEM3D_CACHE_DIR", str(data_dir / "fem3d_cache"))
    os.environ.setdefault("SHAFTCALC_LOG_FILE", str(data_dir / "logs" / "backend.log"))
    # 本机 1 核 2 线程：并发与线上一致（deploy 里也是 2），避免压爆本机
    os.environ.setdefault("SHAFTCALC_MAX_CONCURRENT_CALC", "2")
    # 本机免登录、不限流（线上由 systemd/Caddy 管这两件事）
    os.environ.setdefault("SHAFTCALC_RATE_LIMIT_PER_MIN", "0")
    # 云图 venv 由 run.sh 建在 .venv-viz（选「使用 FEM 功能」时）：这里找到就告诉后端
    if not os.environ.get("SHAFTCALC_PVPY"):
        pv = _resolve_pvpy()
        if pv:
            os.environ["SHAFTCALC_PVPY"] = pv


def _ensure_dirs(data_dir: Path) -> list[Path]:
    out = []
    for name in ("reports", "fem_cache", "fem3d_cache", "logs"):
        p = data_dir / name
        p.mkdir(parents=True, exist_ok=True)
        out.append(p)
    return out


# ---------------------------------------------------------------- 端口与功能探活

def _pick_port(host: str, want: int, tries: int = PORT_TRIES) -> tuple[int, bool]:
    """返回 (可用端口, 是否换过端口)。want 可用就用 want。"""
    bind_host = "0.0.0.0" if host in ("0.0.0.0", "") else host
    for p in range(want, want + tries + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((bind_host, p))
                return p, p != want
            except OSError:
                continue
    return -1, True


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _capabilities(core_only: bool) -> list[tuple[str, bool, str]]:
    """(名字, 有/无, 缺了以后哪一行提示)。只看，不安装。"""
    pvpy = os.environ.get("SHAFTCALC_PVPY") or _resolve_pvpy() or DEFAULT_PVPY
    caps: list[tuple[str, bool, str]] = []
    if core_only:
        return caps
    caps.append(("gmsh(Python API)", _has_module("gmsh"),
                 "缺 gmsh：FEM 局部 Kt 页不可用（pip install gmsh）"))
    ccx = shutil.which("ccx")
    caps.append(("ccx(CalculiX 求解器)", bool(ccx),
                 "缺 ccx：FEM 局部 Kt 页不可用（sudo apt install calculix-ccx）"))
    caps.append(("PyVista venv(云图渲染)", Path(pvpy).exists(),
                 "缺 PyVista venv：FEM 3D 云图页不可用（见 backend/requirements-viz.txt）"))
    return caps


# ---------------------------------------------------------------- 浏览器

def _open_browser_when_ready(url: str, health: str) -> None:
    """后端起来之前浏览器会打不开 ⇒ 轮询 /api/health，通了再开（最多等 60 s）。"""
    for _ in range(120):
        try:
            with urllib.request.urlopen(health, timeout=2) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.5)
    else:
        print("  注意：等待 /api/health 超时，浏览器未自动打开，请手动访问 %s" % url)
        return
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception as exc:                       # 无 GUI / 无浏览器：只提示，不影响服务
        print("  注意：自动打开浏览器失败（%s），请手动访问 %s" % (exc, url))


def _print_banner(url: str, health: str, port: int, want_port: int,
                  data_dir: Path, caps: list[tuple[str, bool, str]],
                  version: str) -> None:
    print()
    print("  DIN 743 轴校核（本地版）")
    print("  页面   %s" % url)
    print("  API    %s" % health)
    print("  版本   din743-shaft-calc %s" % version)
    print("  数据   %s" % data_dir)
    if port != want_port:
        print("  端口   %d 被占用 → 自动改用 %d" % (want_port, port))
    for name, have, hint in caps:
        print("  功能   %s %s%s" % (name, "✓" if have else "✗",
                                  "" if have else "（%s）" % hint))
    print("  退出   Ctrl+C")
    print()
    sys.stdout.flush()

def main() -> int:
    args = _parse_args()
    data_dir = Path(os.path.expanduser(args.data)) if args.data else DEFAULT_DATA
    data_dir = data_dir.resolve()

    _prepare_env(data_dir, args.core_only)

    # 自检（--check）：不建目录、不起服务，只把「能不能跑 / 缺什么」摆出来
    caps = _capabilities(args.core_only)

    for p in (str(BACKEND), str(ROOT)):
        if p not in sys.path:
            sys.path.insert(0, p)

    try:
        import uvicorn
        from app.main import app, SERVICE_VERSION
    except ImportError as exc:
        print("✗ 缺少依赖：%s" % exc)
        print("  请先跑 run.sh（建 venv 装依赖），或：")
        print("    python -m pip install -r backend/requirements.txt")
        return 2

    if not (ROOT / "frontend" / "index.html").is_file():
        print("✗ 找不到前端：%s/index.html（仓库不完整？）" % (ROOT / "frontend"))
        return 2

    if args.check:
        print()
        print("  Python  %s" % sys.version.split()[0])
        print("  解释器  %s" % sys.executable)
        print("  仓库    %s" % ROOT)
        print("  版本    din743-shaft-calc %s" % SERVICE_VERSION)
        print("  数据(未建)  %s" % data_dir)
        for name, have, hint in caps:
            print("  功能    %s %s%s" % (name, "✓" if have else "✗",
                                        "" if have else "（%s）" % hint))
        print()
        print("  自检通过：依赖可导入，前端存在")
        return 0

    _ensure_dirs(data_dir)

    port, moved = _pick_port(args.host, args.port)
    if port < 0:
        print("✗ 端口 %d..%d 全部被占用，请用 --port 指定一个空闲端口"
              % (args.port, args.port + PORT_TRIES))
        return 2

    urlhost = "127.0.0.1" if args.host in ("0.0.0.0", "") else args.host
    url = "http://%s:%d/" % (urlhost, port)
    health = url + "api/health"

    _print_banner(url, health, port, args.port, data_dir, caps, SERVICE_VERSION)

    if not args.no_browser:
        threading.Thread(target=_open_browser_when_ready, args=(url, health),
                         daemon=True).start()

    uvicorn.run(app, host=args.host, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
