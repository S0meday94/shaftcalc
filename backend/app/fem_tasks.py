# backend/app/fem_tasks.py
"""FEM 任务管理（SC-015 / 2026-12-27）

清单一共 8 条，这里管其中 4 条：
  · 限制同时运行的 FEM 任务数（信号量，默认 1：2 核 / 3.6 GB 机器跑两个会 OOM）；
  · 任务**等待状态**（排队中的任务 state='queued'，拿到名额才 'running'）；
  · **取消**能力（POST /api/fem/tasks/{id}/cancel → 置取消标志 + 杀子进程组）；
  · 失败任务不能仍显示完整成功（state='failed'，调用方按 ok=False 返回）。

内存里只保留最近 MAX_TASKS 条（进程重启即清空 —— 这是运行期看门狗，不是审计账本；
审计见 SC-018 的 report 文件）。
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from collections import OrderedDict

MAX_TASKS = 50

# 同时运行的 FEM 上限（默认 1）。并发超出 → 排队（queued），排队等太久 → fem_busy。
def _max_running() -> int:
    try:
        return max(1, int(os.environ.get("SHAFTCALC_FEM_MAX_RUNNING") or 1))
    except ValueError:
        return 1


WAIT_MAX_S = float(os.environ.get("SHAFTCALC_FEM_WAIT_MAX_S") or 900.0)

_lock = threading.Lock()
_tasks: "OrderedDict[str, 'FemTask']" = OrderedDict()
_sem = threading.BoundedSemaphore(_max_running())


class FemTask:
    __slots__ = ("id", "kind", "state", "created", "started", "ended", "error",
                 "cancel", "proc", "note")
    id: str
    kind: str
    state: str
    created: float
    started: "float | None"
    ended: "float | None"
    error: "str | None"
    cancel: threading.Event
    proc: object
    note: str

    def __init__(self, kind: str = "fem"):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.state = "queued"          # queued / running / done / failed / cancelled
        self.created = time.time()
        self.started = None
        self.ended = None
        self.error = None
        self.cancel = threading.Event()
        self.proc = None               # subprocess.Popen（取消时杀进程组）
        self.note = ""

    def as_dict(self) -> dict:
        return {
            "task_id": self.id, "kind": self.kind, "state": self.state,
            "created_at": round(self.created, 3), "started_at": self.started,
            "ended_at": self.ended,
            "waited_s": round((self.started - self.created), 2) if self.started else None,
            "elapsed_s": round((self.ended - self.started), 2) if (self.ended and self.started) else None,
            "error": self.error, "note": self.note,
        }


def new_task(kind: str = "fem") -> FemTask:
    t = FemTask(kind)
    with _lock:
        _tasks[t.id] = t
        while len(_tasks) > MAX_TASKS:
            _tasks.popitem(last=False)
    return t


def acquire(task: FemTask, timeout: float | None = None) -> bool:
    """拿运行名额（排队时 state 保持 queued）。返回 False = 超时或被取消。"""
    wait = WAIT_MAX_S if timeout is None else timeout
    deadline = time.time() + wait
    while True:
        if task.cancel.is_set():
            return False
        remain = deadline - time.time()
        if remain <= 0:
            return False
        got = _sem.acquire(timeout=min(0.25, remain))
        if got:
            if task.cancel.is_set():   # 刚拿到就被取消 → 立刻还回去
                _sem.release()
                return False
            task.state = "running"
            task.started = time.time()
            return True


def release(task: FemTask) -> None:
    task.ended = time.time()
    task.proc = None
    _sem.release()


def finish(task: FemTask, state: str, error: str | None = None) -> None:
    """结束状态：done / failed / cancelled。失败任务必须标 failed（不许显示完整成功）。"""
    task.state = state
    task.error = error
    if task.ended is None:
        task.ended = time.time()


def set_proc(task: FemTask, proc) -> None:
    task.proc = proc
    if task.cancel.is_set() and proc is not None:
        _kill(proc)


def _kill(proc) -> None:
    """杀整个进程组（gmsh/ccx 是子进程，只杀父进程会留下孤儿继续吃 CPU）。"""
    try:
        import signal
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def cancel(task_id: str):
    """请求取消。返回该任务的快照（找不到返回 None）。"""
    with _lock:
        t = _tasks.get(task_id)
    if t is None:
        return None
    t.cancel.set()
    if t.proc is not None:
        _kill(t.proc)
    if t.state == "queued":
        t.state = "cancelled"
        t.ended = time.time()
    return t.as_dict()


def get(task_id: str):
    with _lock:
        t = _tasks.get(task_id)
    return t.as_dict() if t else None


def snapshot() -> dict:
    with _lock:
        items = [t.as_dict() for t in _tasks.values()]
    return {
        "max_running": _max_running(),
        "wait_max_s": WAIT_MAX_S,
        "running": sum(1 for i in items if i["state"] == "running"),
        "queued": sum(1 for i in items if i["state"] == "queued"),
        "tasks": items[::-1],
    }
