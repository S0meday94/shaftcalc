# shaftcalc — DIN 743 轴强度校核

按 DIN 743 做阶梯轴强度与疲劳校核的工具：FastAPI 后端 + Vue 单页前端，
计算核心在 `calculators/`、`notch/`、`services/`。

## 功能

- **静力计算**：轴承支反力、弯矩与扭矩图、轴的挠度与转角、轴向力
- **应力**：拉压 / 弯曲 / 扭转的均值、幅值、最大值，带符号 von Mises 等效应力
- **DIN 743 安全系数**：疲劳安全系数 SF 与屈服安全系数 SB，覆盖七类危险截面 ——
  退刀槽、平键、花键、U 形缺口、V 形缺口、矩形缺口、横向销孔
- **载荷谱（DIN 743-4）**：多工况分箱、Miner 累积损伤
- **FEM 并列校核**：局部缺口应力集中系数 Kt 子模型、3D 整轴 von Mises 与挠度
- **输入校验**：几何、位置、材料、连接元件的交叉校验，错误按字段定位返回

## 目录结构

```
calculators/              计算核心：支反力、弯矩、扭矩、应力、挠度、载荷谱
notch/                    缺口与应力集中（α / β / K）与安全系数
services/                 计算编排：pipeline / safety / notch_setup / spectrum / serialize
models/                   载荷与连接领域模型
backend/app/              FastAPI 服务：请求契约、计算入口、FEM 任务、日志
frontend/                 Web 单页（index.html + app.js / shaft.js / fatigue.js / charts.js）
tests/                    回归与验收脚本、金标快照
scripts/                  deploy_shaftcalc.sh（前端同步）、bootstrap_server.sh（新机部署）
deploy/                   systemd unit 模板、Caddy 片段、部署说明（见 deploy/README.md）
docs/                     数值比较规则、FEM 环境与验证算例、DIN 743 公式与代码映射表
```

## 环境要求

- Python 3.12
- 后端与测试：`backend/requirements.txt`、`backend/requirements-dev.txt`
- FEM（可选）：`gmsh`、系统 `calculix-ccx` 与 `xvfb`、PyVista venv（`backend/requirements-viz.txt`）

依赖全部固定版本，理由与比较规则见 `docs/数值比较规则.md`。

## 运行

### 一键运行

```bash
bash run.sh                 # Linux / macOS / WSL
run.bat                     # Windows
bash run.sh --check         # 只做环境自检，不启动服务
bash run.sh --no-browser    # 不自动打开浏览器
bash run.sh --port 9000     # 指定端口（被占用时自动顺延）
bash run.sh --fem           # 启用 FEM 功能
bash run.sh --core-only     # 不启用 FEM 功能
```

`run.sh` / `run.bat` 是环境封装，实际逻辑在 `run_local.py`：创建 `.venv`、按
`backend/requirements.txt` 安装依赖、启动服务（前端页面与 `/api/*` 同端口）、
等 `/api/health` 就绪后打开浏览器。脚本幂等；首次运行会询问是否需要 FEM 功能并记住选择。
运行数据（报告、FEM 缓存、日志）写在 `<repo>/.local/`。

### Web（手动启动）

```bash
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
# 浏览器打开 http://127.0.0.1:8010/
```

## API

| 端点 | 方法 | 说明 |
|:--|:--|:--|
| `/api/calculate` | POST | 完整计算：反力、弯矩、扭矩、挠度、应力、截面特性、安全系数、曲线、载荷谱 |
| `/api/fem` | POST | 局部缺口 FEM 校核 |
| `/api/fem3d` | POST | 3D 整轴 FEM 校核 |
| `/api/materials` | GET | 内置材料库（σ_B、σ_S、各疲劳极限） |
| `/api/health` | GET | 健康检查 |

单位：长度 mm、力 N、弯矩与扭矩 N·m、功率 kW、转速 r/min。
请求体分层结构化，字段定义见 `backend/app/schemas.py`；错误契约与验收命令见 `backend/README.md`。

错误一律结构化返回：字段约束不满足为 422，业务与几何规则为 400，内部异常为 500；
每个响应带 `X-Request-ID`，服务端日志行带同一编号，可用 `journalctl -u shaftcalc`
按编号定位完整堆栈（响应体不返回堆栈与异常类名）。

## 测试

```bash
bash tests/run_all.sh          # 本地总验收：金标逐位、前端、输入校验、日志、部署文档
bash tests/run_fem.sh --check  # FEM 环境自检（ccx / xvfb / PyVista venv）
bash tests/run_fem.sh          # FEM 验证算例
bash tests/run_deployed.sh     # 线上服务验收
```

`tests/snap/*__golden.json` 是逐位金标快照，API 输出需与之一致。
改动计算语义时须在 `tests/expected_semantic_changes.json` 登记，再用
`tests/regen_golden.sh` 重新生成。

## 约定

- 齿轮 `position` 指齿轮中点（合力点），齿轮体占 `[中点 ∓ b/2]`；键与缺口位置同为中点。
- 只校核用户声明的连接元件（`notch.connections`），不设默认平键。
- 支承按 DE / NDE 刚性点支承处理，不做超静定与支承刚度；齿宽按集中力处理。
- `sigma_mv` 为带符号 von Mises：`sign(σ)·√(σ²+3τ²)`。
- FEM 是并列校核，正式设计仍以 DIN 743 结果为准；平键、花键、横向销孔只走 DIN 743 公式法。

## 文档

| 文档 | 内容 |
|:--|:--|
| `deploy/README.md` | 新服务器部署、Caddy / systemd 配置、日志与缓存位置 |
| `backend/README.md` | API 契约、错误码、验收命令 |
| `docs/数值比较规则.md` | 数值比较规则、依赖固定、升级流程 |
| `docs/FEM环境与验证算例.md` | FEM 环境安装与验证算例 |
| `docs/DIN743公式与代码映射表.md` | DIN 743 公式与实现位置对应表 |

## 许可

Copyright (C) 2026 S0meday94

以 Apache License 2.0 发布，全文见 `LICENSE`。

### 第三方组件

下列组件不随本仓库分发，由使用者按各自许可自行安装；`frontend/vendor/` 下的两个库随仓库提供，
各自保留文件头的许可声明。

| 组件 | 用途 | 许可 |
|:--|:--|:--|
| Gmsh（`gmsh` pip 包） | FEM 网格，Python 进程内调用 | AGPLv3+ |
| CalculiX `ccx` | FEM 求解，子进程调用 | GPL-2.0 |
| PyVista / VTK / Matplotlib | FEM 云图渲染 | MIT / BSD-3-Clause / PSF-based |
| NumPy / SciPy | 数值计算 | BSD-3-Clause |
| FastAPI / Pydantic | Web 服务 | MIT |
| Starlette / Uvicorn | Web 服务 | BSD-3-Clause |
| ECharts（`frontend/vendor/echarts.min.js`） | 曲线图 | Apache-2.0 |
| Vue（`frontend/vendor/vue.global.prod.js`） | 前端框架 | MIT |

Gmsh 是 AGPLv3+ 组件：启用 FEM 功能时由使用者自行安装，本仓库不包含其代码。
再分发含 Gmsh 的整包时须按 AGPLv3 履行其义务；本仓库源码已公开，可直接作为对应源代码引用。
`ccx` 以子进程方式调用，属独立程序，不影响本仓库的许可。

### 免责声明

本程序按「现状」提供，不附任何明示或默示担保。计算结果仅供设计参考，不替代 DIN 743 标准原文、
第三方校核或签核，使用者对采用本程序所得结果自负其责。本仓库不包含 DIN 743 标准文本，
公式与代码的对应关系及验证状态见 `docs/DIN743公式与代码映射表.md`。
