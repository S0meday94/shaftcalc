#!/usr/bin/env bash
# tests/run_fem.sh —— FEM 回归（独立运行；不进 run_all.sh 32 门，约 75 s）
#
# 为什么单独一个 runner：
#   · 需要系统级求解器 calculix-ccx + Python gmsh API + xvfb（+ PyVista venv 出图），
#     新机器/CI 上常常没装 —— 缺料要**大声说清缺什么、怎么装**，不能静默跳过；
#   · 单个 FEM 用例 15~30 s，4 个用例约 75 s，不该拖慢日常 32 门（后者 ~3 min）。
#
# 覆盖的验证算例（金标锚点见 docs/FEM环境与验证算例.md）：
#   1. test_fem_shaft.py  3D 整轴 S1：mesh>15000 节点、undercut_2 max_vm 223.88 (±3%)、
#                         kt_equiv 1.64 (±3%)、挠度 44.39 μm (±5%)、无载荷带内缺口不给 kt
#   2. test_fem_local.py  局部缺口 Kt：轴向 2.555 (±3%)；小台阶 step/2<r<t 可算 (1.9~2.3)；
#                         r>t（D72→D70, t=1.3 < r=1.6）可算 (1.8~2.1)
#
# 用法：
#   bash tests/run_fem.sh              # 环境自检 + 跑全部 FEM 用例
#   bash tests/run_fem.sh --check      # 只做环境自检（不跑仿真）
#   PY=/path/to/venv/bin/python bash tests/run_fem.sh
#
# 环境变量：
#   PY                后端 venv 的 python（默认 /home/ubuntu/shaftcalc/venv/bin/python）
#   SHAFTCALC_PVPY    FEM 出图用 PyVista venv 的 python（默认 ~/.hermes/venvs/pyvista/bin/python）
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ="$(dirname "$HERE")"
PY="${PY:-/home/ubuntu/shaftcalc/venv/bin/python}"
PVPY="${SHAFTCALC_PVPY:-$HOME/.hermes/venvs/pyvista/bin/python}"
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

fail=0
echo "被测项目: $PROJ"
echo "python  : $PY"
echo

echo "── 1/2 环境自检 ─────────────────────────────────────────"
if [ ! -x "$PY" ]; then
  echo "  ❌ 找不到 python: $PY"
  echo "     建 venv: python3.12 -m venv <venv> && <venv>/bin/pip install -r backend/requirements.txt -r backend/requirements-dev.txt"
  exit 2
fi
"$PY" --version
"$PY" - <<'EOF' || fail=1
import importlib, sys
ok = True
for mod in ("numpy", "gmsh"):
    try:
        m = importlib.import_module(mod)
        print(f"  ✅ {mod} {getattr(m, '__version__', '?')}")
    except Exception as e:
        ok = False
        print(f"  ❌ 缺 python 模块 {mod}: {e}  → pip install -r backend/requirements.txt")
print(f"  {'✅' if sys.version_info[:2] == (3, 12) else '⚠️ '} python {sys.version_info.major}.{sys.version_info.minor}（基线 3.12）")
raise SystemExit(0 if ok else 1)
EOF
if command -v ccx >/dev/null 2>&1; then
  echo "  ✅ ccx: $(command -v ccx) ($(ccx -v 2>&1 | grep -i version | head -1 | tr -d '\r'))"
else
  echo "  ❌ 缺 CalculiX 求解器 ccx → apt-get install -y calculix-ccx"; fail=1
fi
if [ -x "$PVPY" ] && "$PVPY" -c "import pyvista, vtk" >/dev/null 2>&1; then
  echo "  ✅ PyVista venv: $PVPY ($("$PVPY" -c "import pyvista,vtk;print('pyvista',pyvista.__version__,'vtk',vtk.__version__)"))"
else
  echo "  ❌ PyVista venv 不可用: $PVPY（FEM 云图/3D 渲染需要；见 backend/requirements-viz.txt）"; fail=1
fi
if command -v xvfb-run >/dev/null 2>&1; then
  echo "  ✅ xvfb-run: $(command -v xvfb-run)"
else
  echo "  ❌ 缺 xvfb-run → apt-get install -y xvfb"; fail=1
fi
echo
if [ "$fail" -ne 0 ]; then
  echo "❌ FEM 环境不满足 —— 按上面提示装齐后再跑（详见 docs/FEM环境与验证算例.md）"
  exit 1
fi
echo "✅ FEM 环境自检通过"
[ "$CHECK_ONLY" -eq 1 ] && exit 0

echo
echo "── 2/2 运行 FEM 验证算例（约 75 s；ccx 全局串行锁）────────"
if "$PY" -c "import pytest" >/dev/null 2>&1; then
  ( cd "$PROJ" && "$PY" -m pytest tests/test_fem_shaft.py tests/test_fem_local.py -q )
  rc=$?
else
  # 没装 pytest 也能跑：两个文件都自带 __main__
  echo "  ⚠️  未安装 pytest，改用脚本直跑（pip install -r backend/requirements-dev.txt 可启用 pytest）"
  ( cd "$PROJ" && "$PY" tests/test_fem_shaft.py && "$PY" tests/test_fem_local.py )
  rc=$?
fi
echo
echo "── 3/3 网格收敛性（SC-012；粗/中/细三档，判据 中→细 ≤ 3%）────────"
"$PY" "$HERE/fem_mesh_convergence.py"
rc_mesh=$?
if [ "$rc" -eq 0 ] && [ "$rc_mesh" -ne 0 ]; then rc="$rc_mesh"; fi

if [ "$rc" -eq 0 ]; then
  echo
  echo "🎉 FEM 回归通过（4 个用例：3D 整轴 golden + 局部 Kt golden / 小台阶 / r>t + 网格收敛）"
else
  echo
  echo "❌ FEM 回归失败（rc=$rc）—— 看上面失败用例的 AssertionError，对照 docs/FEM环境与验证算例.md"
fi
exit "$rc"
