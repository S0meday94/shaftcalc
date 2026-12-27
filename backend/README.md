# backend/ — Web API

FastAPI 服务：把计算层（`services/`、`calculators/`、`notch/`）暴露为 HTTP 接口，
并托管 `frontend/` 静态页面。后端无 Qt 依赖。

## 目录

```
backend/
├── app/
│   ├── main.py            应用入口：路由、静态托管、错误处理、请求编号
│   ├── schemas.py         Pydantic 请求与响应契约
│   ├── service.py         请求 → params → 计算链 → 序列化
│   ├── fem_tasks.py       FEM 任务队列与并发控制
│   ├── fem_service.py     局部缺口 FEM
│   ├── fem_shaft.py       3D 整轴 FEM
│   ├── logging_setup.py   日志与请求编号过滤
│   └── provenance.py      结果来源与版本信息
├── requirements.txt       运行依赖（固定版本）
├── requirements-dev.txt   测试依赖
├── requirements-viz.txt   FEM 云图依赖（PyVista / VTK，独立 venv）
```

## 运行

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8010

# Swagger UI: http://127.0.0.1:8010/docs
```

## 端点

| 端点 | 方法 | 说明 |
|:--|:--|:--|
| `/api/calculate` | POST | 完整计算：反力、弯矩、扭矩、挠度、应力、截面特性、安全系数、曲线、载荷谱 |
| `/api/fem` | POST | 局部缺口 FEM 校核 |
| `/api/fem/tasks` | GET | FEM 任务列表 |
| `/api/fem/tasks/{task_id}` | GET | FEM 任务状态与结果 |
| `/api/fem/tasks/{task_id}/cancel` | POST | 取消 FEM 任务 |
| `/api/fem3d` | POST | 3D 整轴 FEM 校核 |
| `/api/fem3d/scene/{key}.html` | GET | 3D 结果场景页面 |
| `/api/materials` | GET | 内置材料库（σ_B、σ_S、各疲劳极限） |
| `/api/materials/meta` | GET | 材料库版本信息 |
| `/api/report/{result_id}` | GET | 取回历史计算结果 |
| `/api/reports` | GET | 历史结果列表 |
| `/api/health` | GET | 健康检查 |

## 请求结构

```jsonc
{
  "shaft": { "material": "1C45", "power_kW": 7.5, "speed_rpm": 53.7, "direction": "顺时针",
             "segments": [ { "length": 120, "diameter": 60, "inner": 0, "deff": 80, "Rz": 25 } ] },
  "bearings": { "DE": { "position": 164.03, "group": "圆锥滚子轴承" },
                "NDE": { "position": 312.7, "group": "圆锥滚子轴承" } },
  "gears": [ { "name": "齿轮1", "position": 216, "z": 65, "mn": 3.0, "beta_n": 15,
               "b": 52, "hand": "右旋", "power_kW": 7.5 } ],
  "ext_loads": [ { "type": "radial", "position": 80, "magnitude": 1500 } ],
  "notch": { "undercut_standard": "DIN509E",
             "connections": [ { "type": "parallel_key", "position": 140, "length": 40 } ] },
  "stress_types": { "axial": "脉动", "torsion": "脉动", "bending": "交变" },
  "spectrum": { "enabled": false, "bins": [] }
}
```

字段类型与取值范围以 `app/schemas.py` 为准。单位：长度 mm、力 N、弯矩与扭矩 N·m、
功率 kW、转速 r/min。

## 响应约定

- 顶层给 `calculation_status`（`complete` / `partial` / `failed`）与 `diagnostics`
  （`{code, severity, stage, message, field}`）。`ok` 为真当且仅当 `complete`。
- 辅助阶段失败只记 `WARNING`，不影响 `ok`；必需阶段失败时核心结果仍返回，但
  `calculation_status` 为 `partial`，前端以「结果不完整」横幅提示。
- JSON 无法表示非有限浮点，响应把 `inf` / `-inf` / `nan` 写成同名字符串。
  安全系数为 `inf` 表示该截面应力为零，与「未计算」的 `null` 含义不同。
- `safety_factors` 是全部危险截面合并后的权威结果；各缺口类型的原始分项仍以
  `*_safety_factors` 保留在 `results` 内。

## 错误契约

```json
{ "ok": false, "errors": [ { "field": "gears.0.z", "code": "greater_than", "message": "..." } ] }
```

| 场景 | HTTP | code |
|:--|:--|:--|
| 字段类型或范围不合法（Pydantic） | 422 | Pydantic 原始类型名，如 `greater_than`、`missing` |
| 业务与几何规则不满足（位置越界、参数不齐、净截面退化等） | 400 | `business_rule` |
| 计算过程异常 | 500 | `internal_error` |

- 400 可返回多条错误，每条带 `field` 定位到具体输入。
- 500 只在响应里给错误编号，不返回堆栈、异常类名与内部路径；完整堆栈在服务端日志。
- 每个响应带 `X-Request-ID`（可透传请求头），日志行带同一编号，可用
  `journalctl -u shaftcalc` 或 `SHAFTCALC_LOG_FILE` 按编号定位。
- 环境变量：`SHAFTCALC_LOG_LEVEL`（默认 INFO）、`SHAFTCALC_LOG_FILE`（可选，5 MB × 3 轮转）、
  `SHAFTCALC_MAX_BODY_BYTES`、`SHAFTCALC_RATE_LIMIT_PER_MIN`、`SHAFTCALC_MAX_CONCURRENT_CALC`、
  `SHAFTCALC_REPORT_DIR`、`SHAFTCALC_FEM_CACHE_DIR`。

## 验收

```bash
bash tests/run_all.sh                                     # 本地总验收
bash tests/run_deployed.sh                                # 线上服务验收
cd backend && python ../tests/api_smoke.py                # 冒烟
cd backend && python ../tests/api_regression.py           # 金标逐位回归
```
