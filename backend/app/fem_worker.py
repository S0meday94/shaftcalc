# backend/app/fem_worker.py
"""FEM 子进程入口：stdin 读 CalculateRequest JSON → stdout 最后一行 @@FEM_JSON@@{...}。

为什么用子进程：gmsh Python API 只能在主线程初始化（否则
"ValueError: signal only works in main thread"），而 FastAPI 的同步端点
跑在 threadpool 线程里。子进程顺带隔离 ccx 崩溃。
"""
import contextlib
import io
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))          # .../backend/app
sys.path.insert(0, os.path.dirname(_HERE))                  # .../backend
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))  # repo root（calculators/ services/ …）


def main():
    raw = sys.stdin.read()
    from app.schemas import CalculateRequest
    from app import fem_service
    req = CalculateRequest(**json.loads(raw))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = fem_service._run_local(req)
    sys.stdout.write("\n@@FEM_JSON@@" + json.dumps(res, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
