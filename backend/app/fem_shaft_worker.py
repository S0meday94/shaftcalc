# backend/app/fem_shaft_worker.py
"""3D 整轴 FEM 子进程入口：stdin 读 CalculateRequest JSON → stdout 末行 @@FEM3D_JSON@@{...}。"""
import contextlib
import io
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))


def main():
    raw = sys.stdin.read()
    from app.schemas import CalculateRequest
    from app import fem_shaft
    req = CalculateRequest(**json.loads(raw))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = fem_shaft._run_local(req)
    sys.stdout.write("\n@@FEM3D_JSON@@" + json.dumps(res, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
