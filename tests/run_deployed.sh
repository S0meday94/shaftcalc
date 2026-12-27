#!/usr/bin/env bash
# tests/run_deployed.sh —— 部署后验收（打**真实 HTTP**，经 Caddy + basicauth）
#
# 与 run_all.sh 的分工：
#   run_all.sh       本机全量回归（进程内 TestClient，不需要服务在跑）
#   run_deployed.sh  线上端点验收（证明"Caddy → 单元 → uvicorn → 计算层"整条链路）
#
# 第 5 项（载荷谱端点）为什么必须有：
#   前 4 项打的**全是不带 spectrum 块的请求**。后端 /home/ubuntu/shaftcalc/app 是软链，
#   但 uvicorn 只在 import 时读一次代码 —— 改了 services/spectrum.py 而忘记
#   `systemctl restart shaftcalc`，线上仍是旧进程。此时：
#       金标回归照样绿（它不比谱块）/ 前端字节门照样绿（前端确实是新的）
#       而页面上第 ⑨ 步永远算不出东西
#   第 5 项打真实带谱请求，是唯一能回答"线上后端到底加载了哪份代码"的检查，
#   并自带变异自检（4 个故障必须全被抓到），防止它退化成"永远通过"的假门。
#
# 用法:
#   AUTH=<user>:<pass> bash tests/run_deployed.sh
#   BASE=http://127.0.0.1/shaftcalc AUTH=... bash tests/run_deployed.sh
#
# 注意：本脚本**必须**让失败传播出来 —— 曾经因为把输出管道给 tail 而吞掉退出码，
# 结果无论成败都打印"🎉 通过"（那种验证器等于没有）。所以：不把带退出码的命令
# 放进管道，改用临时文件 + 显式断言。
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ="$(dirname "$HERE")"
APIPY="${APIPY:-/home/ubuntu/shaftcalc/venv/bin/python}"
BASE="${BASE:-http://127.0.0.1/shaftcalc}"
if [ -z "${AUTH:-}" ]; then
  # 凭据的**唯一来源**是自愈脚本（它也要打 /shaftcalc/api/health）。
  # 这样验收脚本不必手抄口令，也不会出现"从被打码的输出里抄一半"的事故。
  WD="${WATCHDOG:-/home/ubuntu/.hermes/scripts/service_watchdog.sh}"
  if [ -f "$WD" ]; then
    AUTH="$(grep -oE -- '-u [^ "]+' "$WD" | head -1 | cut -d' ' -f2)"
  fi
fi
if [ -z "${AUTH:-}" ]; then
  echo "错误：未设置 AUTH（Caddy basicauth 的 用户名:口令），且未能从 $WATCHDOG 取到" >&2
  exit 2
fi

fail=0
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# run <名称> <期望退出码 0=成功> <命令...>；输出存文件并回显尾部
run() {
  local name="$1" expect="$2"; shift 2
  local out="$TMP/$(echo "$name" | tr -c 'A-Za-z0-9' _).log"
  "$@" >"$out" 2>&1
  local rc=$?
  if [ "$rc" -eq "$expect" ]; then
    echo "  ✅ $name"
  else
    echo "  ❌ $name（退出码 $rc，期望 $expect）"
    tail -12 "$out" | sed 's/^/       /'
    fail=1
  fi
}

echo "════ 1/5 可达性与鉴权（逐项断言，不只看输出）════"
check_code() {  # check_code <期望码> <路径> [额外 curl 参数...]
  local want="$1" path="$2"; shift 2
  local got
  got=$(curl -s -o /dev/null -w '%{http_code}' -m 20 "$@" "$BASE$path")
  if [ "$got" = "$want" ]; then
    printf "  ✅ %-26s %s\n" "$path" "$got"
  else
    printf "  ❌ %-26s %s（期望 %s）\n" "$path" "$got" "$want"
    fail=1
  fi
}
check_code 401 "/"
for p in "/api/health" "/" "/app.js" "/charts.js" "/shaft.js" "/fatigue.js" "/style.css" "/vendor/echarts.min.js"; do
  check_code 200 "$p" -u "$AUTH"
done

echo
echo "════ 2/5 金标回归（线上端点 vs __golden 金标快照）════"
# 后端 venv 跑 api_regression，--base-url 打线上；必须真实反映失败
run "线上金标回归（全字段逐位）" 0 \
    "$APIPY" "$HERE/api_regression.py" --base-url "$BASE" --basic-auth "$AUTH"
tail -6 "$TMP"/*api_regression*.log 2>/dev/null | sed 's/^/     /'

echo
echo "════ 3/5 并发一致性（多工况并发，各自对金标 + warnings 不串线）════"
run "并发一致性（4 工况 × 2 轮）" 0 \
    "$APIPY" "$HERE/test_w5_concurrency.py" --base-url "$BASE" --basic-auth "$AUTH" --rounds 2
tail -4 "$TMP"/*concurrency*.log 2>/dev/null | sed 's/^/     /'

echo
echo "════ 4/5 前端静态与仓库逐文件一致（防「改了仓库、线上还是旧文件」）════"
# 为什么必须有：Caddy 的 /shaftcalc/* 从 /var/www/shaftcalc 提供 —— 那是**拷贝**，
# 只有后端 /home/ubuntu/shaftcalc/app 是软链。于是"仓库改了 → 线上自动是新的"不成立。
# 2026-10-01 实际事故：app.js 缺 fmt 方法（疲劳页整页白屏）、shaft.js 停在几小时前，
# 而本脚本 3/3 全绿 —— 因为前三项都不看前端**字节**。这条门就是补这个盲区。
# 清单**从 deploy 脚本里读**（单一事实来源）：
# 2026-10-01 加 spectrum_preset.js 时暴露：两处清单各自硬编码 → 新文件只进了 deploy 的 FILES，
# 本门会**漏看**它（漏部署照样 5/5 全绿）。这种"清单漂移"只能靠单一来源根治。
FILES_STR="$(sed -n '/^FILES=(/,/)/p' "$PROJ/scripts/deploy_shaftcalc.sh" | tr '\n' ' ' | sed 's/^FILES=(//; s/).*//')"
read -r -a DEPLOY_FILES <<< "$FILES_STR"
if [ "${#DEPLOY_FILES[@]}" -lt 5 ]; then
  echo "  ❌ 没能从 scripts/deploy_shaftcalc.sh 读到 FILES 清单（读到 ${#DEPLOY_FILES[@]} 项）"
  echo "     —— 清单为空会让下面的循环空转、本门假绿，所以这里直接判红。"
  fail=1
fi
for f in "${DEPLOY_FILES[@]}"; do
  src="$PROJ/frontend/$f"
  [ -f "$src" ] || { echo "  ⚠️  仓库缺 frontend/$f（跳过）"; continue; }
  out="$TMP/pub_$(echo "$f" | tr '/' '_')"      # 文件名里的 / 必须换掉，否则写不进去
  code=$(curl -s -o "$out" -w '%{http_code}' -m 30 -u "$AUTH" "$BASE/$f")
  pub=$(md5sum "$out" 2>/dev/null | cut -d' ' -f1)
  if [ "$code" = "200" ] && [ "$pub" = "$(md5sum "$src" | cut -d' ' -f1)" ]; then
    echo "  ✅ $f"
  else
    echo "  ❌ $f（HTTP $code）线上与仓库不一致 → 跑 bash scripts/deploy_shaftcalc.sh 同步"
    fail=1
  fi
done

echo
echo "════ 5/5 载荷谱端点可用性（真实带谱 HTTP；防「改了后端忘重启」）════"
# 名称用 ASCII —— run() 会把非字母数字换成下划线，中文会变成一串 _，
# 导致下面的 tail 通配符匹配不到日志文件。
run "spectrum-gate" 0 \
    "$APIPY" "$HERE/test_deployed_spectrum.py" --base-url "$BASE" --basic-auth "$AUTH"
tail -13 "$TMP"/*spectrum_gate.log 2>/dev/null | sed 's/^/     /'
# 变异自检：证明这道门有判别力（不是「永远通过」的验证器）
run "spectrum-gate-selfcheck" 0 \
    "$APIPY" "$HERE/test_deployed_spectrum.py" --base-url "$BASE" --basic-auth "$AUTH" --selfcheck
tail -6 "$TMP"/*spectrum_gate_selfcheck.log 2>/dev/null | sed 's/^/     /'

echo
if [ "$fail" -eq 0 ]; then
  echo "🎉 线上验收通过（5/5）"
else
  echo "❌ 线上验收失败"
fi
exit "$fail"
