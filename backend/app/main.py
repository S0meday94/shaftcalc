# backend/app/main.py
"""
DIN743 轴校核 Web API（W1）

端点（《Web化改造设计文档》§4）：
    POST /api/calculate   结构化参数 → 全部计算结果
    GET  /api/materials   内置材料库
    GET  /api/health      健康检查（Caddy 上游探活）

错误契约：**不使用"返回全零 + 弹窗"的旧模式**，一律结构化错误体：
    {"ok": false, "errors": [{"field": "...", "code": "...", "message": "..."}]}

运行（开发）：
    cd <repo>/backend && ../../shaftcalc/venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
"""

import base64
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

# 让 `services/` `calculators/` `models/` 等可直接 import（仓库根目录）
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from app.logging_setup import configure_logging, new_request_id, request_id_var  # noqa: E402
from app.schemas import (  # noqa: E402
    CalculateRequest,
    CalculateResponse,
    ErrorResponse,
    HealthResponse,
    MaterialDbInfo,
    MaterialItem,
)
from app.service import CalcError, run_calculation  # noqa: E402
from utils.material_data import (  # noqa: E402
    MATERIAL_DB_VERSION,
    MATERIAL_METADATA,
    MATERIALS,
    get_material_db_info,
    validate_materials_table,
)

SERVICE_NAME = "din743-shaft-calc"
SERVICE_VERSION = "0.2.0"   # 与 app/provenance.APP_VERSION 同步（门 52 校验）
_STARTED_AT = time.time()

log = configure_logging()

# 材料库启动自检（SC-002）：任一记录强度参数缺失/非正 → 记 ERROR 日志（不让零强度
# 材料静默参与计算；/api/materials 与单次请求的校验见 app/schemas.py ShaftInput）。
_MATERIAL_PROBLEMS = validate_materials_table()
if _MATERIAL_PROBLEMS:
    log.error("材料库自检失败（共 %d 条）: %s", len(_MATERIAL_PROBLEMS), _MATERIAL_PROBLEMS)

app = FastAPI(
    title="DIN743 轴校核 API",
    version=SERVICE_VERSION,
    description=(
        "DIN 743 齿轮箱/减速机轴系校核（缺口与危险截面安全系数）。\n\n"
        "算法层为 services.pipeline，接口与前端页面共用同一份计算结果。"
    ),
)


@app.middleware("http")
async def _request_context(request: Request, call_next):
    """每个请求一个 rid：日志行带 [rid]、响应头回传 X-Request-ID。

    500 响应里只给 rid → 用户报 rid，维护者 `grep '<rid>'` 服务日志即可看到完整堆栈。
    未捕获异常在这里兜住（而不是让 ServerErrorMiddleware 在外面生成响应）——
    这样 500 也带 X-Request-ID、也有访问日志，且响应体不含任何内部细节。
    /api/health 的探活访问日志降为 DEBUG（watchdog 每 10 s 一次，避免刷屏）。
    """
    rid = request.headers.get("x-request-id") or new_request_id()
    request.state.request_id = rid
    token = request_id_var.set(rid)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:  # noqa: BLE001  统一兜底：堆栈只进服务端日志
        log.exception("unhandled exception on %s %s (rid=%s)",
                      request.method, request.url.path, rid)
        response = _error(500, [{"field": None, "code": "internal_error",
                                 "message": f"服务器内部错误（错误编号 {rid}）—— "
                                            f"详细信息已记录在服务日志中，请联系维护人员"}])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    lvl = log.debug if request.url.path == "/api/health" else log.info
    lvl("%s %s -> %d (%.1f ms)", request.method, request.url.path,
        response.status_code, elapsed_ms)
    response.headers["X-Request-ID"] = rid
    request_id_var.reset(token)
    return response


# --------------------------------------------------------------------------
# 资源限制（SC-016 / 2026-12-27）
# --------------------------------------------------------------------------
# 四道闸（都可环境变量配置；默认值面向"本机+ Caddy basicauth 内网"部署）：
#   1) 请求体大小上限   SHAFTCALC_MAX_BODY_BYTES        默认 2_000_000 (2 MB) → 413
#   2) 频率限制（每 IP） SHAFTCALC_RATE_LIMIT_PER_MIN    默认 0 = 关（systemd 单元里设 120）
#   3) 昂贵计算并发上限  SHAFTCALC_MAX_CONCURRENT_CALC   默认 4 → 超出排队，
#                      等待 SHAFTCALC_CALC_WAIT_S 默认 30 s 仍拿不到名额 → 503
#   4) 应用级 Basic 认证 SHAFTCALC_BASIC_AUTH="user:pass" 默认空 = 关（线上由 Caddy basicauth 挡）
# 另：请求体里的数组长度上限在 schemas.py（齿轮 12 / 外载 30 / 连接 12 / 谱箱 200 / 轴段 50）。
MAX_BODY_BYTES = int(os.environ.get("SHAFTCALC_MAX_BODY_BYTES") or 2_000_000)
RATE_PER_MIN = int(os.environ.get("SHAFTCALC_RATE_LIMIT_PER_MIN") or 0)
MAX_CONCURRENT_CALC = int(os.environ.get("SHAFTCALC_MAX_CONCURRENT_CALC") or 4)
CALC_WAIT_S = float(os.environ.get("SHAFTCALC_CALC_WAIT_S") or 30.0)
BASIC_AUTH = os.environ.get("SHAFTCALC_BASIC_AUTH") or ""

_rate_lock = threading.Lock()
_rate_hits: dict = {}
_calc_sem = threading.BoundedSemaphore(max(1, MAX_CONCURRENT_CALC))


def _client_key(request: Request) -> str:
    """限流键：X-Forwarded-For 第一跳（Caddy 反代）或直连地址。"""
    xff = request.headers.get("x-forwarded-for") or ""
    if xff.strip():
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "-"


def _rate_allow(key: str) -> tuple:
    """滑动窗口（60 s）。返回 (allowed, retry_after_s)。"""
    if RATE_PER_MIN <= 0:
        return True, 0
    now = time.time()
    with _rate_lock:
        q = _rate_hits.setdefault(key, deque())
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= RATE_PER_MIN:
            return False, max(1.0, 60.0 - (now - q[0]))
        q.append(now)
        # 防止 key 无限增长（长期运行 + 大量来源 IP）
        if len(_rate_hits) > 5000:
            for k in [k for k, v in list(_rate_hits.items()) if not v][:1000]:
                _rate_hits.pop(k, None)
    return True, 0


def _check_basic(request: Request) -> bool:
    """可选的应用级 Basic 认证（线上默认由 Caddy basicauth 挡；此闸给裸跑用）。"""
    if not BASIC_AUTH:
        return True
    hdr = request.headers.get("authorization") or ""
    if not hdr.lower().startswith("basic "):
        return False
    try:
        got = base64.b64decode(hdr.split(" ", 1)[1]).decode("utf-8")
    except Exception:  # noqa: BLE001
        return False
    # 常量时间比较，避免计时侧信道
    import hmac
    return hmac.compare_digest(got, BASIC_AUTH)


def _blocked(request: Request, status: int, code: str, message: str, headers=None):
    """限流/超限/未认证的响应：同样带 X-Request-ID + 写一行 WARNING 日志（可追溯）。

    注意本中间件在最外层（先于 _request_context），所以 rid 要在这里自己生成。
    """
    from app.logging_setup import new_request_id
    rid = request.headers.get("x-request-id") or new_request_id()
    log.warning("blocked %s %s -> %d rid=%s (%s: %s)",
                request.method, request.url.path, status, rid, code, message)
    resp = JSONResponse(status_code=status,
                        content={"ok": False, "errors": [
                            {"field": None, "code": code, "message": message}]},
                        headers=dict(headers or {}))
    resp.headers["X-Request-ID"] = rid
    return resp


@app.middleware("http")
async def _limits(request: Request, call_next):
    """请求体大小 / 频率 / （可选）Basic 认证。**最外层**：先于业务校验。"""
    path = request.url.path
    if path.startswith("/api/"):
        if not _check_basic(request):
            return _blocked(request, 401, "unauthorized",
                            "需要 Basic 认证（Authorization: Basic ...）",
                            headers={"WWW-Authenticate": 'Basic realm="shaftcalc"'})
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES:
            return _blocked(request, 413, "payload_too_large",
                            "请求体 %s 字节超过上限 %d 字节" % (cl, MAX_BODY_BYTES))
        allowed, retry = _rate_allow(_client_key(request))
        if not allowed:
            return _blocked(request, 429, "rate_limited",
                            "请求过于频繁（上限 %d 次/分钟），请 %.0f s 后重试"
                            % (RATE_PER_MIN, retry),
                            headers={"Retry-After": str(int(retry) + 1)})
        if request.method in ("POST", "PUT", "PATCH"):
            body = await request.body()          # 读一遍（Starlette 会缓存，下游照常解析）
            if len(body) > MAX_BODY_BYTES:
                return _blocked(request, 413, "payload_too_large",
                                "请求体 %d 字节超过上限 %d 字节" % (len(body), MAX_BODY_BYTES))
    return await call_next(request)


def _acquire_calc_slot():
    """拿"昂贵计算"名额；拿不到返回 False（调用方回 503）。"""
    return _calc_sem.acquire(timeout=CALC_WAIT_S)


def _release_calc_slot():
    try:
        _calc_sem.release()
    except ValueError:  # 防御：多释放不抛
        pass


# --------------------------------------------------------------------------
# 错误处理：全部转结构化错误体
# --------------------------------------------------------------------------
def _error(status: int, errors):
    return JSONResponse(status_code=status,
                        content=ErrorResponse(errors=errors).model_dump())


@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError):
    items = []
    for err in exc.errors():
        loc = [str(p) for p in err.get("loc", []) if p != "body"]
        items.append({
            "field": ".".join(loc) or "body",
            "code": err.get("type", "invalid"),
            "message": err.get("msg", "参数不合法"),
        })
    return _error(422, items)


@app.exception_handler(CalcError)
async def _calc_error_handler(request: Request, exc: CalcError):
    return _error(400, exc.errors)


@app.exception_handler(ValueError)
async def _value_error_handler(request: Request, exc: ValueError):
    # 业务校验类 ValueError（校验层/参数收集层）：文案给用户看；不返回堆栈
    return _error(400, [{"field": "params", "code": "invalid_params", "message": str(exc)}])


@app.exception_handler(Exception)
async def _unhandled_handler(request: Request, exc: Exception):
    """未捕获异常：**堆栈只进服务端日志**，响应只给错误编号（rid）。

    改动前响应体直接把异常类名与异常消息拼成 message —— 把内部异常类名/消息（乃至
    路径等细节）透给调用方。现在按 rid 回查日志，见 app/logging_setup.py。
    """
    rid = (getattr(request.state, "request_id", None)
           or request_id_var.get("-") or new_request_id())
    token = request_id_var.set(rid)
    try:
        log.exception("unhandled exception on %s %s (rid=%s)", request.method,
                      request.url.path, rid)
    finally:
        request_id_var.reset(token)
    return _error(500, [{"field": None, "code": "internal_error",
                         "message": f"服务器内部错误（错误编号 {rid}）—— "
                                    f"详细信息已记录在服务日志中，请联系维护人员"}])


# --------------------------------------------------------------------------
# 端点
# --------------------------------------------------------------------------
@app.get("/api/health", response_model=HealthResponse, tags=["system"])
async def health():
    return HealthResponse(
        service=SERVICE_NAME,
        version=SERVICE_VERSION,
        uptime_s=round(time.time() - _STARTED_AT, 1),
        pipeline="services.pipeline.run_core + services.safety",
    )


@app.get("/api/materials", response_model=list[MaterialItem], tags=["data"])
async def materials():
    """内置材料库（σ_B/σ_S/各疲劳极限，MPa）+ 结构化元数据（SC-009）。

    每条含：标准（standard）、供货状态（delivery_state）、热处理（heat_treatment）、
    数据来源（source）、有效直径区间（d_eff_min/d_eff_max, mm）、数据库版本（db_version）。
    强度数值与升级前**逐位相同**（金标锚）。
    """
    out = []
    for code, props in MATERIALS.items():
        meta = dict(MATERIAL_METADATA.get(code) or {})
        out.append(MaterialItem(
            code=code, **props,
            standard=meta.get("standard", ""),
            delivery_state=meta.get("delivery_state", ""),
            heat_treatment=meta.get("heat_treatment", ""),
            source=meta.get("source", ""),
            d_eff_min=meta.get("d_eff_min"),
            d_eff_max=meta.get("d_eff_max"),
            db_version=MATERIAL_DB_VERSION,
        ))
    return out


@app.get("/api/materials/meta", response_model=MaterialDbInfo, tags=["data"])
async def materials_meta():
    """材料数据库版本信息（版本号 / 条数 / 牌号列表 / 标准依据）。"""
    return MaterialDbInfo(**get_material_db_info())


@app.post("/api/calculate", response_model=CalculateResponse,
          responses={400: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
          tags=["calc"])
def calculate(req: CalculateRequest):
    """执行一次完整轴校核计算。

    刻意用 **同步** def（不是 async def）：计算是 CPU 密集的阻塞调用，
    FastAPI 会把同步端点丢进线程池，这样单 worker 也能并发处理请求，
    且不会卡住 /api/health（watchdog 探活）与静态资源。
    并发安全的前提是「每请求一套 CalculatorChain」+ notify 走 contextvars。
    """
    if not _acquire_calc_slot():           # SC-016：昂贵计算并发上限（默认 4）
        return JSONResponse(status_code=503, content={"ok": False, "errors": [
            {"field": None, "code": "busy",
             "message": "计算任务排队超时（同时运行上限 %d，等待上限 %.0f s），请稍后重试"
                        % (MAX_CONCURRENT_CALC, CALC_WAIT_S)}]})
    try:
        payload, warnings, _elapsed = run_calculation(req)
    finally:
        _release_calc_slot()
    status = payload.get("calculation_status", "complete")
    return CalculateResponse(
        ok=(status == "complete"),
        calculation_status=status,
        diagnostics=payload.get("diagnostics") or [],
        results=payload["results"],
        safety_factors=payload["safety_factors"],
        loads=payload["loads"],
        diagrams=payload["diagrams"],
        warnings=warnings,
        spectrum=payload.get("spectrum") or {},
        meta=payload["meta"],
    )


@app.post("/api/fem")
def fem(req: CalculateRequest):
    """局部截面 FEM 校核（独立标签页用）。

    v1 只算回转对称缺口（退刀槽→台阶圆角模型、U 形环槽→环槽模型），
    三工况（轴向/弯曲/扭转）→ Kt_FEM，并附 Kt vs DIN α 对比图。
    """
    if not _acquire_calc_slot():
        return JSONResponse(status_code=503, content={"ok": False, "errors": [
            {"field": None, "code": "busy",
             "message": "FEM 任务排队超时（同时运行上限 %d，等待上限 %.0f s），请稍后重试"
                        % (MAX_CONCURRENT_CALC, CALC_WAIT_S)}]})
    try:
        from app import fem_service
        return fem_service.run(req)
    finally:
        _release_calc_slot()


@app.get("/api/fem/tasks", tags=["fem"])
def fem_tasks_list():
    """FEM 任务看板（SC-015）：运行中/排队中/最近结束的任务（内存最近 50 条）。"""
    from app import fem_tasks
    return fem_tasks.snapshot()


@app.get("/api/fem/tasks/{task_id}", tags=["fem"])
def fem_task_get(task_id: str):
    from fastapi import HTTPException
    from app import fem_tasks
    t = fem_tasks.get(task_id)
    if t is None:
        raise HTTPException(status_code=404, detail="FEM 任务不存在或已过期（只保留最近 50 条）")
    return t


@app.post("/api/fem/tasks/{task_id}/cancel", tags=["fem"])
def fem_task_cancel(task_id: str):
    """取消 FEM 任务（SC-015）：置取消标志 + 杀子进程组（gmsh/ccx）。"""
    from fastapi import HTTPException
    from app import fem_tasks
    t = fem_tasks.cancel(task_id)
    if t is None:
        raise HTTPException(status_code=404, detail="FEM 任务不存在或已过期（只保留最近 50 条）")
    return {"ok": True, "task": t}


@app.post("/api/fem3d")
def fem3d(req: CalculateRequest):
    """3D 整轴 FEM 校核（第二档：整轴半周模型、对称/反对称两工况叠加）。"""
    if not _acquire_calc_slot():
        return JSONResponse(status_code=503, content={"ok": False, "errors": [
            {"field": None, "code": "busy",
             "message": "3D FEM 任务排队超时（同时运行上限 %d，等待上限 %.0f s），请稍后重试"
                        % (MAX_CONCURRENT_CALC, CALC_WAIT_S)}]})
    try:
        from app import fem_shaft
        return fem_shaft.run(req)
    finally:
        _release_calc_slot()


@app.get("/api/fem3d/scene/{key}.html")
def fem3d_scene(key: str):
    """3D 整轴 FEM 交互查看页（自包含 vtk.js HTML，浏览器本地渲染，无需后端算力）。"""
    import os as _os
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from app import fem_shaft
    p = fem_shaft.scene_path(key)
    if not p or not _os.path.exists(p):
        raise HTTPException(status_code=404, detail="交互场景尚未生成，请重新运行 3D FEM")
    return FileResponse(p, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/report/{result_id}", tags=["report"])
def report_get(result_id: str):
    """取回历史计算报告（SC-018）：输入快照 + 追溯信息 + 完整结果。

    报告在每次 /api/calculate 后落盘（只留最近 SHAFTCALC_REPORT_KEEP 份），
    result_id 见响应的 `meta.provenance.result_id`。
    """
    from fastapi import HTTPException
    from app import provenance
    doc = provenance.load(result_id)
    if doc is None:
        raise HTTPException(status_code=404,
                            detail="报告不存在或已过期（只保留最近 %d 份）" % provenance._keep())
    return doc


@app.get("/api/reports", tags=["report"])
def reports_list(limit: int = 20):
    """最近的计算报告摘要（result_id / 时间 / input_hash / 输入摘要），按时间倒序。"""
    from fastapi import HTTPException
    from app import provenance
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=400, detail="limit 须在 1..200 之间")
    return provenance.recent(limit)


# ---------------------------------------------------------------------------
# 前端静态托管（W3）
# 挂在根路径、放在所有 API 路由之后：/api/* 仍然优先匹配。
# 前端用相对路径 "api/..." 调接口，所以：
#   dev  : http://127.0.0.1:8010/           → /api/calculate
#   W5   : https://host/shaftcalc/          → /shaftcalc/api/calculate（Caddy 去前缀）
# 两条路径都成立，无需改前端配置。
# ---------------------------------------------------------------------------
# 静态目录默认取仓库 frontend/；SHAFTCALC_FRONTEND_DIR 可覆盖
# （门 53 的反向自检要拿一份**改坏的前端副本**起服务，证明端到端测试抓得住）
_FRONTEND_DIR = Path(os.environ.get("SHAFTCALC_FRONTEND_DIR") or (REPO_ROOT / "frontend"))
if _FRONTEND_DIR.is_dir():
    from fastapi.staticfiles import StaticFiles  # noqa: E402
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="ui")
