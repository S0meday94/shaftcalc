# deploy/ — 部署配置

本目录是部署配置的来源：systemd unit、Caddy 片段与复现步骤；
`scripts/bootstrap_server.sh` 按这些模板自动部署，`scripts/deploy_shaftcalc.sh` 同步前端静态文件。

## 前提

Ubuntu 22.04 / 24.04。

| 依赖 | 安装 | 用途 | 必需 |
|:--|:--|:--|:--|
| Python 3.12 | `apt-get install -y python3.12 python3.12-venv` | 后端、测试 | 是 |
| Caddy | 官方源 | `/shaftcalc/*` 静态托管与 `/api/*` 反代 | 是 |
| calculix-ccx | `apt-get install -y calculix-ccx` | FEM 求解 | 仅 FEM |
| xvfb | `apt-get install -y xvfb` | PyVista 离屏渲染 | 仅 FEM |
| PyVista venv | `backend/requirements-viz.txt` | FEM 云图与 3D 输出 | 仅 FEM |

Python 依赖均为固定版本（`backend/requirements.txt`、`backend/requirements-dev.txt`），
说明见 `docs/数值比较规则.md`。

## 部署

```bash
# 干跑：只打印将要执行的步骤
bash scripts/bootstrap_server.sh --project /opt/shaftcalc-src --dry-run

# 实际执行：建 venv、装依赖、软链、systemd、同步前端、探活
bash scripts/bootstrap_server.sh \
     --project /opt/shaftcalc-src --port 8010 \
     --venv /home/ubuntu/shaftcalc/venv --app-link /home/ubuntu/shaftcalc/app \
     --www /var/www/shaftcalc
```

脚本幂等，可重复执行。它不修改 Caddyfile，执行结束会打印需要并入站点块的片段。

## Caddy

把 `deploy/Caddyfile.shaftcalc` 中的 `handle_path /shaftcalc/*` 段并入站点块，然后：

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

- 前端静态根为 `/var/www/shaftcalc`，是一份副本而不是软链；改动 `frontend/` 后须执行
  `bash scripts/deploy_shaftcalc.sh` 同步（逐文件 md5 校验，并显式设 644 权限，
  否则 Caddy 以 caddy 用户读取会 403）。
- 改动 `services/`、`calculators/`、`backend/app/` 后须 `sudo systemctl restart shaftcalc`。

## 目录约定

```
仓库                 /opt/shaftcalc-src
后端软链             /home/ubuntu/shaftcalc/app -> 仓库      uvicorn 由此读取代码
后端 venv            /home/ubuntu/shaftcalc/venv             backend/requirements.txt
前端静态副本         /var/www/shaftcalc                      Caddy 读取，deploy_shaftcalc.sh 同步
systemd              /etc/systemd/system/shaftcalc.service   deploy/shaftcalc.service 渲染
FEM 渲染 venv        ~/.hermes/venvs/pyvista                 可选，SHAFTCALC_PVPY 指向它
```

## 日志与缓存

| 项 | 位置 | 说明 |
|:--|:--|:--|
| 服务日志 | `journalctl -u shaftcalc -n 200 --no-pager` | 默认输出到 stderr，每行含请求编号 `[rid]` |
| 结构化日志 | `SHAFTCALC_LOG_FILE=/var/log/shaftcalc/shaftcalc.log` | 可选，5 MB × 3 轮转，写不了会退回 stderr |
| 日志级别 | `SHAFTCALC_LOG_LEVEL=INFO` | 默认 INFO，`/api/health` 访问日志按 DEBUG |
| 报障定位 | 响应头 `X-Request-ID` 或 500 文案里的错误编号 | 在日志中按编号检索即可得到完整堆栈 |
| 临时目录 | `/tmp/shaft3d_*`、`/tmp/pv*`、`/tmp/shaftfem_*` | 每次调用后清理 |
| 结果缓存 | `~/.cache/shaftcalc_fem`、`~/.cache/shaftcalc_fem3d_scene` | 键为 `sha256(版本 + 请求)` |

## 验收

```bash
bash scripts/deploy_shaftcalc.sh --dry     # 静态目录与仓库逐文件一致
bash tests/run_all.sh                      # 本地总验收
bash tests/run_fem.sh --check              # FEM 环境自检
bash tests/run_deployed.sh                 # 线上服务验收
```

## 常见问题

- 页面 403 或打不开：静态目录权限不足或未同步，执行 `bash scripts/deploy_shaftcalc.sh`。
- 改了代码线上没变化：前端未同步或后端未重启。
- `/shaftcalc/api/...` 404：Caddy 中缺少 `handle_path` 前缀处理，或反代端口不对。
- FEM 报错或缺图：`bash tests/run_fem.sh --check` 检查缺哪一项。
- 内存打满被杀：unit 里设置了 `MemoryMax`，FEM 请求为串行执行，不要并发两个。
