"""FEM 求解并发闸：同一时刻只允许 1 个 gmsh+ccx 子进程，其余排队（跨线程/跨请求）。

2 核 / 3.6 GB 机器上两个 FEM 同时跑会 OOM；用文件锁做全局串行。
"""
from __future__ import annotations

import contextlib
import fcntl
import os

LOCK_PATH = os.path.join(os.path.sep, "tmp", "shaftcalc_fem.lock")


@contextlib.contextmanager
def single_solver():
    """阻塞等待，直到拿到全局 FEM 锁。退出时释放。"""
    fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
