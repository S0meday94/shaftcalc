# FEM 环境与验证算例

> FEM 校验依赖系统求解器、耗时约 75 s，因此不进 `tests/run_all.sh`，
> 由 `bash tests/run_fem.sh` 单独运行。

## 1. 环境（三样东西，缺一不可）

| 部件 | 基线版本 | 装法 |
|---|---|---|
| Python 运行时 | 3.12.3（后端 venv `/home/ubuntu/shaftcalc/venv`） | `python3.12 -m venv <venv>`；`pip install -r backend/requirements.txt -r backend/requirements-dev.txt`（gmsh==5.0.0 Python API、numpy==2.3.5、pytest==9.2.0） |
| CalculiX 求解器 | `calculix-ccx 2.21-1`（`/usr/bin/ccx`，`ccx -v` → Version 2.21） | `apt-get install -y calculix-ccx` |
| 出图（PyVista） | pyvista 0.49.3 / vtk 9.7.3 / matplotlib 3.11.2 / numpy 2.5.5（独立 venv） | `python3.12 -m venv ~/.hermes/venvs/pyvista && ~/.hermes/venvs/pyvista/bin/pip install -r backend/requirements-viz.txt`；另需 `apt-get install -y xvfb` |

> 为什么 PyVista 单独 venv：它要 numpy 2.5.x，而后端 venv 固定 2.3.5（逐位回归口径）。
> 后端通过 `SHAFTCALC_PVPY`（默认 `~/.hermes/venvs/pyvista/bin/python`）调它，离屏用 `xvfb-run`。
> apt 的 `gmsh 4.12.1` 命令行不是必需（Python API 由 pip `gmsh==5.0.0` 提供）；两者都装没问题。

### 自检（不跑仿真）

```bash
bash tests/run_fem.sh --check
# 逐项打印：python/gmsh/numpy 版本、ccx 版本、PyVista venv、xvfb-run
```

### 运行（约 75 s，4 个用例）

```bash
bash tests/run_fem.sh
# 等价于（有 pytest 时）:
#   /home/ubuntu/shaftcalc/venv/bin/python -m pytest tests/test_fem_shaft.py tests/test_fem_local.py -q
# 没装 pytest 也能跑（两个文件都自带 __main__ 直跑）
```

- 全局串行：`backend/app/fem_lock.py`（flock）保证 ccx 同时只跑一个；**别并发跑两个 FEM 任务**（机器 2 线程/3.6G）。
- 临时目录：`/tmp/shaft3d_*`、`/tmp/pvshaft_*`、`/tmp/pvshape_*`、`/tmp/pvscene_*`、`/tmp/pvfield_*`、`/tmp/femtest_*`
  在调用结束后清理。

## 2. 验证算例（金标锚点，断言全部写在测试里）

### A. 3D 整轴档（`tests/test_fem_shaft.py`，S1 阶梯轴 35/45/55/45）

模型：半周(180°)整轴 C3D10；sym/anti 两工况叠加；退刀槽槽型按 DIN 509（槽底 `d_small−2t1`、圆角 r）。
`S3D_VERSION = v1.2-shaft3d-disp`。

| 锚点 | 期望值 | 容差 | 说明 |
|---|---:|---:|---|
| 网格 | 节点 > 15000、tet > 10000 | — | 实测 18756 节点 / 11360 C3D10 |
| `undercut_2` max von Mises | **223.88 MPa** | ±3% | 半周模型 + 位移边界 |
| `kt_equiv` | **1.64** | ±3% | 3D 缺口区 max vm / 梁名义组合应力 √(σ_b²+3τ²) |
| 挠度 `deflection.max` | **44.39 μm** | ±5% | 梁模型 32.62 μm（3D 含剪切，+36%） |
| undercut_1 / undercut_3 | `kt_equiv = None` | — | 在轴承外侧、弯矩扭矩≈0，名义应力 0 → 不给 kt |
| 响应图 | `image` / `image3d` 为 `data:image/png;base64,` | — | 缺图即失败（防 `except` 静默吞图） |

### B. 局部缺口档（`tests/test_fem_local.py`）

| 用例 | 锚点 | 容差 | 说明 |
|---|---:|---:|---|
| 轴向 Kt（d55→45, r1.6, t1=0.3 → t=5.3, d_notch=44.4） | **2.555** | ±3% | `lc_in=r/5, layers=8`，`.frd` 节点外推应力（`.dat` 积分点 max ±5% 散布） |
| 小台阶 `step/2 < r < t`（step=3, r=1.6, t=1.8） | 1.9 < Kt < 2.3 | — | 旧版（深度=step/2）建不出圆角；能算即通过 |
| `r > t` 退刀槽（D72→D70: step/2=1.0, t1=0.3 → t=1.3 < r=1.6） | 1.8 < Kt < 2.1 | — | 槽底按 t、圆弧与槽底相切并在肩面外缘收口 |

> 已知边界：浅缺口（r/t 大）扭转 Kt 网格不稳，仅作参考；平键、花键、销孔不做 FEM，走 DIN 743 公式法。

### 网格收敛性（`tests/fem_mesh_convergence.py`）

几何同金标肩部（d55→45、r=1.6、t=5.3），轴向工况；`layers=8`、`lc_far=max(4, 0.22·2R)` 固定，
**只改缺口附近 `lc_in = r/div`**。判据先定：**中→细 ≤ 3%**、**粗→中 ≤ 6%**（任一档失败或超判据即非 0）。

| 网格 | lc_in | 节点 | 四面体 | Kt | 相对上一档 |
|:--|:--|--:|--:|--:|--:|
| 粗 | r/3 | 17067 | 10968 | 2.4815 | — |
| 中 | r/5 | 19208 | 12352 | 2.5546 | 2.86% |
| 细 | r/7 | 20960 | 13488 | **2.5658** | **0.44%** |

中→细 0.44%（≤3% 通过）；细网格 vs 金标 2.555 偏差 0.42%。非单调时只提示不判失败（圆角应力常见）。
由 `bash tests/run_fem.sh` 第 3/3 步自动执行。

## 3. 失败分诊

| 症状 | 先查 |
|---|---|
| `No module named gmsh` | 后端 venv 没装 `requirements.txt`（`pip install -r backend/requirements.txt`） |
| `FileNotFoundError: ccx` / `rc != 0` | `apt-get install -y calculix-ccx`；`command -v ccx` |
| 图字段为 `None` / `image` 断言失败 | PyVista venv 或 `xvfb-run` 缺失；`SHAFTCALC_PVPY` 是否指对；手跑 worker 看 stderr |
| 数值偏出容差 | 先看是否改了 `FEM_VERSION` / `S3D_VERSION`（改口径必须 bump 让缓存失效）；再核对网格参数（`LC_DIV`/`LAYERS`/`MESH_LC_IN_DIV`）是否被改 |
| 第二次跑结果不同 | 缓存命中旧结果：FEM 缓存键 = `sha256(FEM_VERSION+req)`，口径改动忘 bump 版本号会拿旧缓存 |
