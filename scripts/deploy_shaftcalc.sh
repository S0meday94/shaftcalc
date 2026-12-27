#!/usr/bin/env bash
# scripts/deploy_shaftcalc.sh —— 把仓库 frontend/ 同步到 Caddy 的静态目录，并**校验**
#
# 为什么必须有这个脚本：Caddy 的 /shaftcalc/* 是从 /var/www/shaftcalc 提供服务的
# ——那是一份**拷贝**，不是指向仓库的软链（后端 /home/ubuntu/shaftcalc/app 才是软链）。
# 所以"改了仓库前端 → 线上自动就是新的"**不成立**。
#
# 2026-10-01 实际事故：app.js 缺 `fmt` 方法（疲劳页整页白屏）、shaft.js 停在几小时前
# （P4c 的键带/多齿轮没上线），而 Caddyfile 里注释写着"跑 scripts/deploy_shaftcalc.sh
# 同步"——**这个脚本当时根本不存在**，同步一直是手工做的，于是手工漏掉了两个文件。
#
# 用法：
#   bash scripts/deploy_shaftcalc.sh          # 同步 + 校验（不一致即非 0 退出）
#   bash scripts/deploy_shaftcalc.sh --dry    # 只看差异，不写
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ="$(dirname "$HERE")"
SRC="$PROJ/frontend"
DST="${DST:-/var/www/shaftcalc}"
DRY=0
[ "${1:-}" = "--dry" ] && DRY=1

FILES=(index.html app.js shaft.js fatigue.js charts.js style.css spectrum_preset.js
       vendor/vue.global.prod.js vendor/echarts.min.js
       img/U_notch.png img/v_notch.png img/rect_notch.png img/transverse_hole.png img/splined_key.png
       img/stress_ratio.png img/stress_ratio2.png)

echo "仓库 : $SRC"
echo "静态 : $DST"
changed=0
for f in "${FILES[@]}"; do
  [ -f "$SRC/$f" ] || { echo "  ⚠️  仓库缺 frontend/$f（跳过）"; continue; }
  a="$(md5sum "$SRC/$f" | cut -d' ' -f1)"
  b="$(md5sum "$DST/$f" 2>/dev/null | cut -d' ' -f1)"
  if [ "$a" = "$b" ]; then
    echo "  = $f"
  else
    echo "  → $f  ${b:0:8}… → ${a:0:8}…"
    changed=$((changed + 1))
    [ "$DRY" -eq 1 ] || { mkdir -p "$DST/$(dirname "$f")"; cp -a "$SRC/$f" "$DST/$f"; }
  fi
done
# 权限必须显式修：仓库里这些文件可能是 600（工具写出来的就是这个模式），
# `cp -a` 会把 600 带过去 —— 而 Caddy 以 caddy 用户运行 → **403 Forbidden**，
# 线上直接打不开。2026-10-01 实测踩过：同步完 6 个文件全变 403。
if [ "$DRY" -eq 0 ]; then
  chmod 755 "$DST" "$DST/vendor" 2>/dev/null || true
  chmod 644 "$DST"/*.js "$DST"/*.css "$DST"/*.html 2>/dev/null || true
  chmod 644 "$DST"/vendor/* 2>/dev/null || true
  chmod 644 "$DST"/img/*.png 2>/dev/null || true
fi
[ "$DRY" -eq 1 ] && { echo "（--dry：未写入，差异 $changed 个）"; exit 0; }
echo "已同步 $changed 个文件"

# 校验：同步后必须逐文件一致（copy 失败/权限问题不许静默通过）
fail=0
for f in "${FILES[@]}"; do
  [ -f "$SRC/$f" ] || continue
  a="$(md5sum "$SRC/$f" | cut -d' ' -f1)"
  b="$(md5sum "$DST/$f" 2>/dev/null | cut -d' ' -f1)"
  [ "$a" = "$b" ] || { echo "  ❌ $f 同步后仍不一致"; fail=1; }
done
[ "$fail" -eq 0 ] && echo "✅ 静态目录与仓库逐文件一致（$DST）" || echo "❌ 同步失败"
echo "提示：前端改动**不需要**重启 shaftcalc 服务（静态文件），刷新页面即可；"
echo "      改 services/*.py 或 app/*.py 才要 sudo systemctl restart shaftcalc。"
exit "$fail"
