# backend/app/logging_setup.py
"""服务日志规范化（P1 2026-12-27 / SC-014 2026-12-27 扩展）

四条规则：
  1. **对外不泄漏内部信息**：5xx 响应只给「错误编号（rid）」，异常类名 / 异常消息 /
     traceback 一律不写进响应体（见 main._unhandled_handler）；
  2. **服务端有完整堆栈**：用标准 `logging` 记录 `logger.exception(...)`，traceback 只进
     服务端日志（默认 stderr → systemd journal；设置 `SHAFTCALC_LOG_FILE` 时另追加轮转文件）；
  3. **每个请求一个 rid**：中间件生成/透传 `X-Request-ID`，日志行带 `[rid]`，响应头回传
     `X-Request-ID`，用户报错时按 rid 在日志里 grep 就能定位到完整堆栈；
  4. **全项目统一 logging**（SC-014）：计算器/服务层不再用 print()，一律
     `logging.getLogger("shaftcalc.<模块>")` + DEBUG/INFO/WARNING/ERROR；
     日志过滤器对**敏感路径与凭据**脱敏（生产环境不输出绝对路径与用户数据）。

环境变量（SC-014：日志大小与保留可配置）：
  SHAFTCALC_LOG_LEVEL        日志级别，默认 INFO（计算器逐点明细在 DEBUG）
  SHAFTCALC_LOG_FILE         追加写日志文件；不设则只写 stderr
  SHAFTCALC_LOG_MAX_BYTES    单个日志文件上限，默认 5_000_000（5 MB）
  SHAFTCALC_LOG_BACKUPS      轮转保留份数，默认 3
  SHAFTCALC_FEM_LOG_FILE     FEM 子进程日志单独文件（不设则与主日志同去向，logger 名仍是
                             shaftcalc.fem，按名字 grep 即可分开）
  SHAFTCALC_LOG_SANITIZE     1（默认）= 脱敏绝对路径/凭据；0 = 原样（排障时用）
"""
import contextvars
import logging
import os
import re
import uuid
from typing import Optional
from logging.handlers import RotatingFileHandler

# 请求上下文：中间件 set，日志过滤器读
request_id_var: contextvars.ContextVar = contextvars.ContextVar("request_id", default="-")

_LOG_FORMAT = "%(asctime)s %(levelname)s [%(rid)s] %(name)s: %(message)s"

# 默认值（可用环境变量覆盖）
DEFAULT_MAX_BYTES = 5_000_000
DEFAULT_BACKUPS = 3


class RequestIdFilter(logging.Filter):
    """把当前请求号塞进 LogRecord.rid（没有请求上下文时为 '-'）。"""

    def filter(self, record):
        record.rid = request_id_var.get("-")
        return True


# ---------------------------------------------------------------- 脱敏（SC-014）
_POSIX_HOME = re.compile(r"(/(?:home|Users)/)([^/\s\"']+)")
_WIN_HOME = re.compile(r"([A-Za-z]:\\\\?Users\\\\?)([^\\\s\"']+)")
_SECRET = re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|"
                     r"authorization)\b(\s*[=:]\s*)(\S+)")
# 邮箱：TLD 必须是纯字母（≥2）—— 否则 "undercut_1@85.0mm" 这种「键@位置」
# 会被误判成邮箱被抹成 <email>（2026-12-27 实锤：FEM 缺口失败行整条丢了键名）
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")


def sanitize_text(text: str) -> str:
    """把绝对路径里的用户名、凭据、邮箱抹掉；保留 /home/<user> 这种结构（便于排查）。"""
    if not text:
        return text
    text = _POSIX_HOME.sub(r"\1<user>", text)
    text = _WIN_HOME.sub(r"\1<user>", text)
    text = _SECRET.sub(r"\1\2***", text)
    text = _EMAIL.sub("<email>", text)
    return text


class SanitizeFilter(logging.Filter):
    """对每条日志的 msg 做脱敏（生产环境不输出敏感路径与用户数据）。"""

    def filter(self, record):
        try:
            if isinstance(record.msg, str):
                record.msg = sanitize_text(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: (sanitize_text(v) if isinstance(v, str) else v)
                                   for k, v in record.args.items()}
                else:
                    record.args = tuple(sanitize_text(a) if isinstance(a, str) else a
                                        for a in record.args)
        except Exception:  # noqa: BLE001  脱敏失败不能影响日志本身
            pass
        return True


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


def _max_bytes() -> int:
    try:
        return max(1000, int(os.environ.get("SHAFTCALC_LOG_MAX_BYTES") or DEFAULT_MAX_BYTES))
    except ValueError:
        return DEFAULT_MAX_BYTES


def _backups() -> int:
    try:
        return max(0, int(os.environ.get("SHAFTCALC_LOG_BACKUPS") or DEFAULT_BACKUPS))
    except ValueError:
        return DEFAULT_BACKUPS


def _attach(logger: logging.Logger, logfile: Optional[str], fmt: logging.Formatter,
            rid_filter: logging.Filter, san_filter: logging.Filter) -> None:
    sh = logging.StreamHandler()          # 默认 stderr → systemd journal 收
    sh.setFormatter(fmt)
    sh.addFilter(rid_filter)
    sh.addFilter(san_filter)
    logger.addHandler(sh)
    if logfile:
        try:
            d = os.path.dirname(os.path.abspath(logfile))
            if d:
                os.makedirs(d, exist_ok=True)
            fh = RotatingFileHandler(logfile, maxBytes=_max_bytes(),
                                     backupCount=_backups(), encoding="utf-8")
            fh.setFormatter(fmt)
            fh.addFilter(rid_filter)
            fh.addFilter(san_filter)
            logger.addHandler(fh)
        except OSError as e:  # 文件日志不可用不能带崩服务（如只读目录）
            logger.warning("无法打开日志文件 %s：%s（仅写 stderr）", logfile, e)


_configured = False


def configure_logging(level: Optional[str] = None) -> logging.Logger:
    """幂等配置 `shaftcalc` logger（不改 root / uvicorn  handlers）。"""
    global _configured
    logger = logging.getLogger("shaftcalc")
    if _configured:
        return logger
    lvl_name = (level or os.environ.get("SHAFTCALC_LOG_LEVEL") or "INFO").upper()
    lvl = getattr(logging, lvl_name, logging.INFO)

    fmt = logging.Formatter(_LOG_FORMAT)
    rid_filter = RequestIdFilter()
    san_filter = SanitizeFilter() if os.environ.get("SHAFTCALC_LOG_SANITIZE", "1") != "0" \
        else logging.Filter()

    _attach(logger, os.environ.get("SHAFTCALC_LOG_FILE"), fmt, rid_filter, san_filter)
    logger.setLevel(lvl)
    logger.propagate = True               # 保留 pytest caplog / root 订阅
    _configured = True
    return logger


_fem_configured = False


def get_fem_logger(level: Optional[str] = None) -> logging.Logger:
    """FEM 子进程日志（SC-014：单独管理）。

    独立 logger 名 `shaftcalc.fem`（按名字 grep 可与主日志分开）；若设了
    `SHAFTCALC_FEM_LOG_FILE` 则写自己的轮转文件，否则与主日志同去向。
    """
    global _fem_configured
    lg = logging.getLogger("shaftcalc.fem")
    if _fem_configured:
        return lg
    configure_logging()
    fmt = logging.Formatter(_LOG_FORMAT)
    rid_filter = RequestIdFilter()
    san_filter = SanitizeFilter() if os.environ.get("SHAFTCALC_LOG_SANITIZE", "1") != "0" \
        else logging.Filter()
    fem_file = os.environ.get("SHAFTCALC_FEM_LOG_FILE")
    if fem_file:
        _attach(lg, fem_file, fmt, rid_filter, san_filter)
    else:
        # 与主日志同去向：直接借用主 logger 的 handler（不再重复建 StreamHandler）
        for h in logging.getLogger("shaftcalc").handlers:
            lg.addHandler(h)
    lg.setLevel(getattr(logging, (level or os.environ.get("SHAFTCALC_LOG_LEVEL") or "INFO").upper(),
                        logging.INFO))
    lg.propagate = False                  # 避免父 logger 再打一遍
    _fem_configured = True
    return lg
