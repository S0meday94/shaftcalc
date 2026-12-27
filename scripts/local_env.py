#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地一键启动的**环境判定**（`run.sh` 与 `run.bat` 共用的唯一一份逻辑）。

为什么要单独抽一个文件：bash 与 cmd 里各写一份「要不要重装依赖」的判据必然漂移，
而这套判据一旦写错，表现是「明明 requirements 变了却跳过安装」——最难发现的那种错。
所以判据只在 Python 里写一次，两个 shell 只负责调它。

子命令（都是「只读 + 打印」，除 write-stamp / write-choice 外不改任何东西）：
    need [--fem|--core-only] [--stamp P] [--choice P]
                                退出码 0 = 需要装依赖，1 = 不用装（stdout 打原因）
    pin                         打印「去掉 gmsh 那一行」的 requirements（给 pip -r 用）
    gmsh-pin                    打印 requirements.txt 里 gmsh 的那一行（含 == 钉版）
    write-stamp [--fem|--core-only] [--stamp P]
                                写 <repo>/.venv/.reqstamp（核心依赖装完后调用）
    write-choice [--fem|--core-only] [--choice P]
                                记住用户选的「是否使用 FEM 功能」（.venv/.femchoice）
    choice [--choice P]         打印已存的 FEM 选择（1 / 0 / 空）

判据（与方案 v1 R3 + 「FEM 依赖由用户选」一致）：
    1) `.venv/.reqstamp` == 期望串（requirements 的 sha256 + 解释器版本）
       —— 刻意**不含** FEM 开关：否则每次切开关都把 7 个包重装一遍
    2) 核心 5 个包能 import（fastapi / uvicorn / pydantic / numpy / scipy）
    3) 用户选了「使用 FEM」(fem=1) 时，gmsh 必须能 import（FEM 网格；装不上只警告不失败）
       FEM 选择存在 `.venv/.femchoice`（`1`/`0`），与 stamp 分开，互不影响。
"""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REQ = REPO / "backend" / "requirements.txt"
DEFAULT_STAMP = REPO / ".venv" / ".reqstamp"
DEFAULT_CHOICE = REPO / ".venv" / ".femchoice"
CORE_IMPORTS = ("fastapi", "uvicorn", "pydantic", "numpy", "scipy")
FEM_IMPORTS = ("gmsh",)


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _arg_path(argv: list[str], flag: str, default: Path) -> Path:
    if flag in argv:
        i = argv.index(flag) + 1
        if i < len(argv):
            return Path(argv[i])
    return default


def _stamp_path(argv: list[str]) -> Path:
    return _arg_path(argv, "--stamp", DEFAULT_STAMP)


def _choice_path(argv: list[str]) -> Path:
    return _arg_path(argv, "--choice", DEFAULT_CHOICE)


def _resolve_fem(argv: list[str], choice_path: Path) -> bool:
    """优先级：命令行开关 > 已存选择 > 不装 FEM。"""
    if "--fem" in argv:
        return True
    if "--core-only" in argv:
        return False
    return _read_choice(choice_path) == "1"


def _read_choice(path: Path) -> str:
    if not path.is_file():
        return ""
    v = path.read_text(encoding="utf-8").strip()
    return v if v in ("0", "1") else ""


def _expect() -> str:
    sha = hashlib.sha256(REQ.read_bytes()).hexdigest()
    ver = "Python %s" % sys.version.split()[0]
    return "req_sha256=%s;py=%s" % (sha, ver)


def _reasons(fem: bool, stamp: Path) -> list[str]:
    out: list[str] = []
    cur = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    if cur != _expect():
        out.append("stamp")
    if not all(_has_module(m) for m in CORE_IMPORTS):
        out.append("core-import")
    if fem and not all(_has_module(m) for m in FEM_IMPORTS):
        out.append("gmsh")
    return out


def _print_pin() -> None:
    """requirements 全文，但去掉 gmsh 那一行（gmsh 单独装，失败可降级）。"""
    for line in REQ.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("gmsh"):
            continue
        print(line)


def _print_gmsh_pin() -> None:
    for line in REQ.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("gmsh"):
            print(line.strip())
            return


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("用法: local_env.py {need|pin|gmsh-pin|write-stamp|write-choice|choice}"
              " [--fem|--core-only] [--stamp P] [--choice P]")
        return 2
    cmd = argv[1]
    stamp = _stamp_path(argv)
    choice = _choice_path(argv)
    fem = _resolve_fem(argv, choice)

    if cmd == "need":
        reasons = _reasons(fem, stamp)
        print("需要安装依赖，原因：" + (", ".join(reasons) if reasons else "无"))
        return 0 if reasons else 1
    if cmd == "pin":
        _print_pin()
        return 0
    if cmd == "gmsh-pin":
        _print_gmsh_pin()
        return 0
    if cmd == "write-stamp":
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(_expect() + "\n", encoding="utf-8")
        return 0
    if cmd == "write-choice":
        choice.parent.mkdir(parents=True, exist_ok=True)
        choice.write_text("1" if fem else "0", encoding="utf-8")
        return 0
    if cmd == "choice":
        print(_read_choice(choice))
        return 0
    print("未知子命令: %s" % cmd)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
