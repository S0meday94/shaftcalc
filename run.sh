#!/usr/bin/env bash
# shaftcalc 本地一键启动（Linux / macOS / WSL）—— 建 venv + 装依赖 + 起服务 + 自动开浏览器
#
#   bash run.sh                  # 首次：问「要不要 FEM 功能」→ 建 .venv 装依赖 → 启动 → 自动开浏览器
#   bash run.sh --no-browser     # 不自动开浏览器
#   bash run.sh --port 9000      # 换端口（被占会自动往后找）
#   bash run.sh --host 0.0.0.0   # 允许局域网访问（默认只本机）
#   bash run.sh --check          # 只自检（依赖 / 目录 / 功能矩阵），不启动
#   bash run.sh --fem            # 使用 FEM 功能（gmsh + 云图 venv + ccx）
#   bash run.sh --core-only      # 不使用 FEM 功能（不装 gmsh / ccx / PyVista）
#   PYTHON=python3.12 bash run.sh            # 指定解释器
#   PIP_ARGS="-i https://mirrors.aliyun.com/pypi/simple" bash run.sh   # 换镜像
#
# 做的事（幂等，可反复执行）：挑解释器 → 建/复用 .venv → 问一次「要不要 FEM」→ 装依赖
# → exec .venv/bin/python run_local.py。计算逻辑一行都不在这里（见 run_local.py）。
# 「要不要装依赖」的判据与 FEM 选择只存在 scripts/local_env.py 一处（run.bat 共用）。
# 选择会记住（.venv/.femchoice），以后想改：--fem / --core-only。
# Windows 用 run.bat。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  sed -n '2,20p' "$0"
  exit 0
fi

REQ="backend/requirements.txt"
VIZ_REQ="backend/requirements-viz.txt"
PIP_ARGS="${PIP_ARGS:--i https://pypi.tuna.tsinghua.edu.cn/simple}"

FEM_FLAG=""; CORE_FLAG=""
ARGS=()                       # 给 run_local.py 的参数（--fem 是 run.sh 自己消费的，不往下传）
for a in "$@"; do
  if [ "$a" = "--fem" ]; then FEM_FLAG=1; continue; fi
  if [ "$a" = "--core-only" ]; then CORE_FLAG=1; fi
  ARGS+=("$a")
done
if [ -n "$FEM_FLAG" ] && [ -n "$CORE_FLAG" ]; then
  echo "✗ --fem 与 --core-only 只能给一个" >&2
  exit 2
fi

ok_ver() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; }
# 基础解释器（自己不在 venv 里）—— 优先用它建 .venv，避免「venv 里再套 venv」这种容易失效的状态
is_base() { "$1" -c 'import sys; sys.exit(0 if sys.prefix == sys.base_prefix else 1)' >/dev/null 2>&1; }

# ---- 1. 挑一个 >= 3.12 的解释器（优先项目基线 3.12，再新版本）------------------
PY=""
FALLBACK=""
for cand in ${PYTHON:-} /usr/bin/python3.12 /usr/local/bin/python3.12 python3.12 python3.13 python3.14 python3 python; do
  if command -v "$cand" >/dev/null 2>&1 && ok_ver "$cand"; then
    if is_base "$cand"; then PY="$cand"; break; fi
    if [ -z "$FALLBACK" ]; then FALLBACK="$cand"; fi
  fi
done
if [ -z "$PY" ]; then PY="$FALLBACK"; fi
if [ -z "$PY" ]; then
  echo "✗ 没找到可用的 Python >= 3.12" >&2
  echo "  当前默认解释器：$(python3 -V 2>&1 || echo '未安装')" >&2
  echo "  numpy 2.3 / scipy 1.18 要求 Python >= 3.12；也可显式指定：PYTHON=python3.12 bash run.sh" >&2
  exit 1
fi
echo "== 解释器 $("$PY" -V 2>&1) ($(command -v "$PY")) =="

# ---- 2. 虚拟环境（缺了或版本不对就重建）---------------------------------------
if [ ! -x .venv/bin/python ] || ! ok_ver .venv/bin/python; then
  echo "== 创建虚拟环境 .venv =="
  rm -rf .venv
  if ! "$PY" -m venv .venv; then
    echo "✗ 创建虚拟环境失败：Debian/Ubuntu 需先装 python3-venv（sudo apt install python3.12-venv）" >&2
    exit 1
  fi
fi
VPY=".venv/bin/python"

# ---- 2b. FEM 功能要不要装（命令开关 > 已存选择 > 交互提问 > 非交互默认不装）----
FEM=""; PERSIST=0
if [ -n "$FEM_FLAG" ]; then
  FEM=1; PERSIST=1
elif [ -n "$CORE_FLAG" ]; then
  FEM=0; PERSIST=1
else
  STORED="$("$VPY" scripts/local_env.py choice)"
  if [ -n "$STORED" ]; then
    FEM="$STORED"
  elif [ -t 0 ]; then
    echo
    echo "本工具的核心功能（应力/疲劳/安全系数/三图）不需要任何额外组件。"
    echo "FEM 功能（缺口局部 Kt / 3D 整轴云图）另需：gmsh + CalculiX(ccx) + PyVista/VTK（约 500 MB）。"
    printf "是否安装 FEM 功能所需的依赖？  [1] 不使用（默认，快）  [2] 使用（装 gmsh 等）: "
    read -r ANS || ANS=1
    case "$ANS" in
      2|y|Y|yes|是) FEM=1 ;;
      *) FEM=0 ;;
    esac
    PERSIST=1
  else
    FEM=0
    echo "== 非交互环境：默认不安装 FEM 依赖（需要时加 --fem）=="
  fi
fi
if [ "$FEM" = "1" ]; then echo "== FEM 功能：使用（需要 gmsh / ccx / PyVista）==";
else echo "== FEM 功能：不使用（只装核心依赖；以后要装加 --fem）=="; fi

# ---- 3. 装依赖（判据在 scripts/local_env.py：stamp + 核心 import + gmsh）-------
NEED_FEM_FLAG="--core-only"
if [ "$FEM" = "1" ]; then NEED_FEM_FLAG="--fem"; fi

if "$VPY" scripts/local_env.py need $NEED_FEM_FLAG >/dev/null; then
  echo "== 安装依赖（$REQ；已装则秒过）=="
  "$VPY" -m pip install --quiet --upgrade pip
  # ① 纯 Python 核心包（去掉 gmsh 那一行）：装不上就没法算，直接退出
  TMPREQ="$(mktemp)"
  "$VPY" scripts/local_env.py pin > "$TMPREQ"
  if ! "$VPY" -m pip install $PIP_ARGS -r "$TMPREQ"; then
    rm -f "$TMPREQ"
    echo "✗ 依赖安装失败：检查网络，或用 PIP_ARGS 换镜像" >&2
    echo "   例：PIP_ARGS=\"-i https://mirrors.aliyun.com/pypi/simple\" bash run.sh" >&2
    exit 1
  fi
  rm -f "$TMPREQ"
  # ② gmsh（FEM 网格，约 40 MB）：只在选了 FEM 时装；装不上只警告，核心功能照常
  if [ "$FEM" = "1" ] && ! "$VPY" -c 'import gmsh' >/dev/null 2>&1; then
    GMSH_PIN="$("$VPY" scripts/local_env.py gmsh-pin)"
    echo "== 安装 gmsh（${GMSH_PIN:-gmsh}）=="
    if ! "$VPY" -m pip install $PIP_ARGS "$GMSH_PIN"; then
      echo "⚠ gmsh 安装失败：FEM 局部 Kt 页不可用，其余功能正常" >&2
    fi
  fi
  if ! "$VPY" -c 'import fastapi, uvicorn, pydantic, numpy, scipy' >/dev/null 2>&1; then
    echo "✗ 依赖装完了但 import 失败（fastapi/uvicorn/pydantic/numpy/scipy）" >&2
    exit 1
  fi
  "$VPY" scripts/local_env.py write-stamp
else
  echo "== 依赖未变化（跳过安装）=="
fi
if [ "$PERSIST" = "1" ]; then
  "$VPY" scripts/local_env.py write-choice $NEED_FEM_FLAG
fi

# ---- 3b. FEM 附加组件（仅 FEM=1）：云图 venv（PyVista）+ CalculiX(ccx) ----------
if [ "$FEM" = "1" ]; then
  # (a) 云图渲染 venv：独立目录 .venv-viz（PyVista/VTK 体积大，且会拉 numpy 2.5，必须与 .venv 隔离）
  if [ -x .venv-viz/bin/python ]; then
    :
  elif [ -f .venv-viz/.failed ]; then
    echo "⚠ 云图 venv 上次安装失败，本次跳过（删掉 .venv-viz 可重试）：FEM 3D 云图页不可用" >&2
  else
    echo "== 创建云图 venv .venv-viz（PyVista/VTK，约 500 MB，慢；Ctrl+C 可中断，其余功能照常）=="
    rm -rf .venv-viz
    if "$PY" -m venv .venv-viz \
       && .venv-viz/bin/python -m pip install --quiet --upgrade pip \
       && .venv-viz/bin/python -m pip install $PIP_ARGS -r "$VIZ_REQ"; then
      echo "   云图 venv 就绪：$(pwd)/.venv-viz"
    else
      mkdir -p .venv-viz; : > .venv-viz/.failed
      echo "⚠ 云图 venv 安装失败：FEM 3D 云图页不可用（其余功能正常）" >&2
    fi
  fi
  # (b) CalculiX 求解器 ccx（系统包）：有 sudo 就顺手装，没有就只说一句
  if ! command -v ccx >/dev/null 2>&1; then
    if sudo -n true 2>/dev/null; then
      echo "== 安装 CalculiX 求解器（sudo -n apt-get install -y calculix-ccx）=="
      if ! sudo -n apt-get install -y calculix-ccx >/dev/null 2>&1; then
        echo "⚠ ccx 安装失败：FEM 局部 Kt 页不可用。手动：sudo apt install calculix-ccx" >&2
      fi
    else
      echo "⚠ 未找到 CalculiX 求解器 ccx（FEM 局部 Kt 需要）：sudo apt install calculix-ccx" >&2
    fi
  fi
fi

# ---- 4. 启动 -------------------------------------------------------------------
echo "== 启动 =="
exec "$VPY" run_local.py ${ARGS[@]+"${ARGS[@]}"}
