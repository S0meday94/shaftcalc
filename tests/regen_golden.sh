#!/usr/bin/env bash
# tests/regen_golden.sh —— 重新生成 __golden 金标（当前代码行为）+ 差异范围审计
#
# __golden 是「当前代码」这一侧的唯一基准：api_regression / api_smoke /
# test_w5_concurrency / test_w2_selfcheck 都拿它当锚。本脚本把两件事一起做掉：
#   1) 逐工况用 API 路径（tests/gen_golden.py → POST /api/calculate）重生成；
#   2) 与旧金标做差异范围审计，**只有事先声明的路径可以变**，否则退出码非 0。
#
# 用法:
#   bash tests/regen_golden.sh diagrams.bending         # 允许变化的路径前缀，可多个
#   bash tests/regen_golden.sh                          # 不声明 → 必须完全一致（干跑校验）
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ="$(dirname "$HERE")"
APIPY="${APIPY:-/home/ubuntu/shaftcalc/venv/bin/python}"
SNAP="$PROJ/tests/snap"
SCENARIOS=(S0_default_shaft_key S1_single_gear_parallel_key S2_gear_plus_ext_load S3_splined_key_notch
           S4_transverse_hole_notch S5_rect_notch)

ALLOW=("$@")
ALLOW_ARG=()
for a in "${ALLOW[@]:-}"; do
  [ -n "$a" ] && ALLOW_ARG+=(--allow "$a")
done

BACKUP="$(mktemp -d)"
trap 'rm -rf "$BACKUP"' EXIT

fail=0
echo "被测代码: $PROJ"
echo "python  : $APIPY"
echo "声明可变的路径: ${ALLOW_ARG[*]:-（无：要求逐位一致）}"
echo
for s in "${SCENARIOS[@]}"; do
  src="$SNAP/${s}__golden.json"
  [ -f "$src" ] && cp "$src" "$BACKUP/${s}.json"
  echo "── $s ──────────────────────────────────────────"
  ( cd "$PROJ/backend" && "$APIPY" "$HERE/gen_golden.py" --scenario "$s" --out "$src" ) \
      > "$SNAP/${s}__golden.log" 2>&1 \
    || { echo "  ❌ 重生成失败，见 $SNAP/${s}__golden.log"; tail -5 "$SNAP/${s}__golden.log" | sed 's/^/     /'; fail=1; continue; }
  if [ ! -f "$BACKUP/${s}.json" ]; then
    echo "  ⚠️  原无金标（首次生成），跳过审计"
    continue
  fi
  "$APIPY" "$HERE/audit_golden_diff.py" --allow-unused-ok --old "$BACKUP/${s}.json" --new "$src" "${ALLOW_ARG[@]}" || fail=1
done

echo
if [ "$fail" -eq 0 ]; then
  echo "✅ 金标重生成完成，差异全在声明范围内"
else
  echo "❌ 金标重生成/审计失败"
fi
exit "$fail"
