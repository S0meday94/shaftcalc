# utils/notify.py
"""
平台无关的错误通知钩子（W0 去 GUI 化，W1 改为按请求隔离）

问题：`bending_calculator` / `bearing_calculator` / `axial_force_calculator` 原本在
异常分支里直接弹 `QMessageBox`，导致这几个计算模块在**模块级**依赖 PyQt5，
后端（FastAPI）无法零 Qt 导入。

做法：计算模块只调用 `notify_error(title, message)`；由调用方注入 handler：
  - 桌面版：`lambda title, msg: QMessageBox.critical(self, title, msg)`
  - Web 后端：把消息收集进**当前请求**的 warnings 列表

W1 改用 `contextvars` 保存 handler：并发请求各自隔离，互不串消息
（进程内多 worker / 多线程都安全）。默认 handler 只打印。
"""

from contextvars import ContextVar
from typing import Callable, Optional

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.notify")

ErrorHandler = Callable[[str, str], None]


def _default_handler(title: str, message: str) -> None:
    # 默认 handler（没注入时）：走 WARNING —— 这是"计算错误通知"，不该因日志级别被吞掉
    log.warning("[NOTIFY][%s] %s", title, message)


_handler: ContextVar[Optional[ErrorHandler]] = ContextVar("notify_handler", default=None)


def set_error_handler(handler: Optional[ErrorHandler]) -> None:
    """注入错误处理回调（传 None 恢复默认打印）。按 context 隔离。"""
    _handler.set(handler)


def get_error_handler() -> ErrorHandler:
    return _handler.get() or _default_handler


def notify_error(title: str, message: str) -> None:
    """通知一个计算错误。永不抛异常 —— 调用方（计算模块）随后仍按原逻辑返回。"""
    try:
        get_error_handler()(title, message)
    except Exception as exc:  # noqa: BLE001  通知失败绝不能影响计算流程
        log.error("[NOTIFY-FAILED] %s: %s (%s)", title, message, exc)
