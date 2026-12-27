#!/usr/bin/env bash
# scripts/bootstrap_server.sh —— 在一台新服务器上复现部署 /shaftcalc（幂等；支持 --dry-run）
#
# 做的事（按顺序，全部可重复执行）：
#   1) 建 venv（若缺）并 pip install -r backend/requirements.txt -r backend/requirements-dev.txt（精确钉版本）
#   2) 建软链 <app-link> -> <repo>（后端以软链指向仓库；前端是 Caddy 静态目录的**副本**，见第 5 步）
#   3) 用 deploy/shaftcalc.service 模板生成 /etc/systemd/system/shaftcalc.service 并 daemon-reload/restart
#   4) （可选）apt 依赖提示：calculix-ccx / xvfb / caddy
#   5) 同步前端到静态目录 <www>（scripts/deploy_shaftcalc.sh，逐文件 md5 校验）
#   6) 探活 http://127.0.0.1:<port>/api/health
#
# 不自动改 Caddyfile（每台机器的站点块不同）：最后打印要并入的片段路径 deploy/Caddyfile.shaftcalc。
#
# 用法：
#   bash scripts/bootstrap_server.sh --dry-run                 # 只打印将执行的命令
#   bash scripts/bootstrap_server.sh                           # 默认：仓库推断、:8010、ubuntu 用户
#   bash scripts/bootstrap_server.sh --port 8010 --venv /opt/shaftcalc/venv \
#        --app-link /opt/shaftcalc/app --www /var/www/shaftcalc
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ_DEFAULT="$(dirname "$HERE")"
PROJ="$PROJ_DEFAULT"
VENV="/home/ubuntu/shaftcalc/venv"
APP_LINK="/home/ubuntu/shaftcalc/app"
PORT="8010"
WWW="/var/www/shaftcalc"
SERVICE_NAME="shaftcalc"
DRY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJ="$2"; shift 2;;
    --venv) VENV="$2"; shift 2;;
    --app-link) APP_LINK="$2"; shift 2;;
    --port) PORT="$2"; shift 2;;
    --www) WWW="$2"; shift 2;;
    --service-name) SERVICE_NAME="$2"; shift 2;;
    --dry-run) DRY=1; shift;;
    -h|--help) sed -n '2,22p' "$0"; exit 0;;
    *) echo "未知参数: $1（--help 看用法）" >&2; exit 2;;
  esac
done

say() { printf '\n── %s ─────────────────────────────────\n' "$*"; }
run() {
  if [ "$DRY" -eq 1 ]; then
    echo "  [dry] $*"
  else
    echo "  + $*"
    eval "$@"
  fi
}

echo "仓库      : $PROJ"
echo "venv      : $VENV"
echo "app 软链  : $APP_LINK -> $PROJ"
echo "静态目录  : $WWW"
echo "端口      : $PORT"
echo "服务名    : $SERVICE_NAME"
[ "$DRY" -eq 1 ] && echo "模式      : --dry-run（不写任何文件/不重启服务）"

# ---------- 0. 前置检查 ----------
say "0/6 前置检查"
PYBIN=""
for cand in python3.12 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    v="$("$cand" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || true)"
    if [ "$v" = "3.12" ]; then PYBIN="$(command -v "$cand")"; break; fi
  fi
done
if [ -z "$PYBIN" ]; then
  echo "❌ 需要 Python 3.12（apt-get install -y python3.12 python3.12-venv）" >&2; exit 1
fi
echo "  python: $PYBIN ($("$PYBIN" --version))"
[ -f "$PROJ/backend/requirements.txt" ] || { echo "❌ $PROJ/backend/requirements.txt 不存在" >&2; exit 1; }
for c in ccx xvfb-run; do
  command -v "$c" >/dev/null 2>&1 && echo "  ✅ $c: $(command -v "$c")" \
    || echo "  ⚠️  缺 $c（FEM 需要：apt-get install -y calculix-ccx xvfb；不影响 /api/calculate）"
done

# ---------- 1. venv + 依赖 ----------
say "1/6 建 venv 并装依赖（精确钉版本）"
if [ ! -x "$VENV/bin/python" ]; then
  run "mkdir -p '$(dirname "$VENV")'"
  run "'$PYBIN' -m venv '$VENV'"
else
  echo "  venv 已存在：$VENV"
fi
run "'$VENV/bin/pip' install -q -r '$PROJ/backend/requirements.txt' -r '$PROJ/backend/requirements-dev.txt'"

# ---------- 2. app 软链（后端读仓库） ----------
say "2/6 app 软链 -> 仓库"
if [ -L "$APP_LINK" ]; then
  cur="$(readlink -f "$APP_LINK" || true)"
  if [ "$cur" != "$(readlink -f "$PROJ")" ]; then
    echo "  ⚠️  已存在软链指向别处：$APP_LINK -> $cur（覆盖为新仓库）"
  fi
  run "ln -sfn '$PROJ' '$APP_LINK'"
elif [ -e "$APP_LINK" ]; then
  echo "❌ $APP_LINK 已存在且不是软链，请先手工处理（不要覆盖真实目录）" >&2; exit 1
else
  run "mkdir -p '$(dirname "$APP_LINK")'"
  run "ln -sfn '$PROJ' '$APP_LINK'"
fi

# ---------- 3. systemd 单元 ----------
say "3/6 安装 systemd 单元 /etc/systemd/system/$SERVICE_NAME.service"
UNIT_TMP="$(mktemp)"
sed -e "s#__PROJ__#$APP_LINK#g" -e "s#__VENV__#$VENV#g" -e "s#__PORT__#$PORT#g" \
    "$PROJ/deploy/shaftcalc.service" > "$UNIT_TMP"
if [ "$DRY" -eq 1 ]; then
  echo "  [dry] 将写入 /etc/systemd/system/$SERVICE_NAME.service："
  sed -n '1,40p' "$UNIT_TMP" | sed 's/^/      /'
else
  sudo install -m 644 "$UNIT_TMP" "/etc/systemd/system/$SERVICE_NAME.service"
fi
rm -f "$UNIT_TMP"
run "sudo systemctl daemon-reload"
run "sudo systemctl enable '$SERVICE_NAME' >/dev/null 2>&1 || true"
run "sudo systemctl restart '$SERVICE_NAME'"

# ---------- 4. 前端静态同步 ----------
say "4/6 前端静态目录同步（$WWW）"
if [ "$DRY" -eq 1 ]; then
  echo "  [dry] DST=$WWW bash '$PROJ/scripts/deploy_shaftcalc.sh'"
else
  DST="$WWW" bash "$PROJ/scripts/deploy_shaftcalc.sh"
fi

# ---------- 5. Caddy 提示 ----------
say "5/6 Caddy 反代（需手工并入站点配置一次）"
echo "  片段：$PROJ/deploy/Caddyfile.shaftcalc（/shaftcalc/* -> 静态 $WWW，/api/* -> 127.0.0.1:$PORT）"
echo "  合并后：sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy"

# ---------- 6. 探活 ----------
say "6/6 探活 http://127.0.0.1:$PORT/api/health"
if [ "$DRY" -eq 1 ]; then
  echo "  [dry] curl -fsS http://127.0.0.1:$PORT/api/health"
else
  ok=0
  for i in $(seq 1 20); do
    if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then ok=1; break; fi
    sleep 0.5
  done
  if [ "$ok" -eq 1 ]; then
    curl -fsS "http://127.0.0.1:$PORT/api/health"; echo
    echo "  ✅ 服务已就绪"
  else
    echo "  ❌ 健康检查失败：journalctl -u $SERVICE_NAME -n 50 --no-pager" >&2
    exit 1
  fi
fi

echo
echo "后续验收："
echo "  bash '$PROJ/tests/run_all.sh'            # 35 道门（本地总验收）"
echo "  bash '$PROJ/tests/run_fem.sh --check'    # FEM 环境自检"
echo "  bash '$PROJ/tests/run_deployed.sh'       # 线上 5 项（需要 basicauth 配置，按现有环境）"
